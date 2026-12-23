"""Konfiguracja integracji i jej opcji."""

import asyncio
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    ALERT_MARKUP,
    CONF_BOILER_TEMP_MAX,
    DEFAULT_BOILER_TEMP_MAX,
    MIN_BOILER_TEMP_MAX,
    MAX_BOILER_TEMP_MAX,
    CONF_COMMAND_CONFIRM_TIMEOUT,
    CONF_COMMAND_RETRY_COUNT,
    CONF_COMMAND_RETRY_DELAY,
    CONF_DEVICE_MODEL,
    CONF_DISABLED_ENTITIES,
    CONF_KNOWN_ENTITIES,
    CONF_NO_DATA_TIMEOUT,
    CONF_NOTIFY_CONNECTION_LOST,
    CONF_NOTIFY_CONNECTION_RESTORED,
    CONF_CLOCK_ISSUE,
    CONF_PANEL_PING,
    CONF_NUMBER_SEND_DELAY,
    CONF_RECONNECT_DELAY,
    DEFAULT_COMMAND_CONFIRM_TIMEOUT,
    DEFAULT_COMMAND_RETRY_COUNT,
    DEFAULT_COMMAND_RETRY_DELAY,
    DEFAULT_NO_DATA_TIMEOUT,
    DEFAULT_NOTIFY_CONNECTION_LOST,
    DEFAULT_NOTIFY_CONNECTION_RESTORED,
    DEFAULT_CLOCK_ISSUE,
    DEFAULT_PANEL_PING,
    DEFAULT_NUMBER_SEND_DELAY,
    DEFAULT_RECONNECT_DELAY,
    DOMAIN,
    MAX_COMMAND_CONFIRM_TIMEOUT,
    MAX_COMMAND_RETRY_COUNT,
    MAX_COMMAND_RETRY_DELAY,
    MAX_NO_DATA_TIMEOUT,
    MAX_NUMBER_SEND_DELAY,
    MAX_RECONNECT_DELAY,
    MAX_FRAME_BYTES,
    MIN_COMMAND_CONFIRM_TIMEOUT,
    MIN_COMMAND_RETRY_COUNT,
    MIN_COMMAND_RETRY_DELAY,
    MIN_NO_DATA_TIMEOUT,
    MIN_NUMBER_SEND_DELAY,
    MIN_RECONNECT_DELAY,
    MODULE_GUIDE_URL,
)
from .config_entity_selection import (
    PAGE_DHW_ONLY,
    available_menu_pages,
    build_entity_choices,
    build_entity_page_schema,
    disabled_entities_from_page,
    selectable_entity_ids,
    selection_count_placeholders,
)
from .coordinator import format_communication_error
from .device import (
    DEFAULT_DEVICE_MODEL,
    SUPPORTED_DEVICE_MODELS,
    detect_firmware_version,
    detect_supported_device_model,
    device_model_label,
    entry_title,
    format_address,
    legacy_entry_titles,
)
from .entity_layout import (
    PAGE_BOILER_BURNER,
    PAGE_CH1,
    PAGE_CH2,
    PAGE_CH3,
    PAGE_DHW_BUFFER,
    EntityChoice,
    disabled_entity_ids,
    entity_selection_options,
    existing_buffer_sensor_keys,
    initialize_entity_selection,
)
from .entity_recommendations import recommended_disabled_entities
from .frame_parser import FrameParser, FrameTooLargeError
from .frame_download import async_create_frame_download
from .localization import translate
from .profile_flow import ProfileFlowMixin
from .schedule_flow import ScheduleFlowMixin

_LOGGER = logging.getLogger(__name__)

CONNECTION_TIMEOUT_SECONDS = 5.0
DEVICE_DATA_TIMEOUT_SECONDS = 10.0


class CannotConnectError(Exception):
    """Nie udało się połączyć ze sterownikiem."""


class CannotReadDeviceError(Exception):
    """Sterownik nie przesłał modelu i kompletnej ramki danych."""


class UnsupportedDeviceError(Exception):
    """Odebrano dane nieobsługiwanego modelu lub wersji oprogramowania."""

    def __init__(self, dev_type: str, frame: dict[str, Any]) -> None:
        super().__init__("Unsupported controller model or firmware version")
        self.dev_type = dev_type
        self.frame = dict(frame)


def _build_connection_schema() -> vol.Schema:
    """Wspólny formularz adresu i tekstowego portu TCP."""
    return vol.Schema(
        {
            vol.Required(CONF_HOST): str,
            vol.Required(CONF_PORT): TextSelector(
                TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="off")
            ),
        }
    )


def _validate_host(host: str) -> None:
    """Sprawdza format adresu IP lub nazwy hosta bez połączenia z siecią."""
    if not host or any(character.isspace() for character in host):
        raise ValueError
    try:
        ip_address(host)
        return
    except ValueError:
        pass

    try:
        hostname = host.removesuffix(".").encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError from None
    if (
        len(hostname) > 253
        or re.fullmatch(r"[0-9.]+", hostname)
        or any(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label) is None
            for label in hostname.split(".")
        )
    ):
        raise ValueError


def _parse_port(value: Any) -> int:
    """Zwraca poprawny port TCP albo zgłasza błąd walidacji."""
    raw_value = str(value).strip()
    if not raw_value.isascii() or not raw_value.isdigit():
        raise ValueError

    port = int(raw_value)
    if not 1 <= port <= 65535:
        raise ValueError
    return port


def _address_key(host: Any, port: Any) -> str:
    """Zwraca adres do porównań; wielkość liter w nazwie hosta nie ma znaczenia."""
    return f"{str(host).strip().removesuffix('.').lower()}:{int(port)}"


async def _async_get_device_info(
    host: str, port: int
) -> tuple[str, dict[str, Any]]:
    """Odczytuje model i dane potrzebne do przygotowania formularza."""
    writer = None
    try:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=CONNECTION_TIMEOUT_SECONDS,
            )
        except (OSError, asyncio.TimeoutError) as err:
            _LOGGER.debug(
                "[SKZP Control] %s:%s — Connection error during setup (%g s limit): %s",
                host,
                port,
                CONNECTION_TIMEOUT_SECONDS,
                format_communication_error(err),
            )
            raise CannotConnectError from err

        parser = FrameParser(MAX_FRAME_BYTES, log_context=f"[SKZP Control] {host}:{port} — ")
        device_data: dict[str, Any] = {}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + DEVICE_DATA_TIMEOUT_SECONDS

        while loop.time() < deadline:
            remaining = deadline - loop.time()
            try:
                chunk = await asyncio.wait_for(reader.read(4096), timeout=remaining)
            except (OSError, asyncio.TimeoutError) as err:
                _LOGGER.debug(
                    "[SKZP Control] %s:%s — Error receiving setup data (%g s limit): %s",
                    host,
                    port,
                    DEVICE_DATA_TIMEOUT_SECONDS,
                    format_communication_error(err),
                )
                raise CannotReadDeviceError from err

            if not chunk:
                _LOGGER.debug(
                    "[SKZP Control] %s:%s — TCP connection closed before receiving complete "
                    "setup data.",
                    host,
                    port,
                )
                raise CannotReadDeviceError

            try:
                for frame in parser.feed(chunk):
                    device_data.update(frame)
                    dev_type = device_data.get("DevType")
                    if (
                        frame.get("FrameType") != "SkzpData"
                        or not isinstance(dev_type, str)
                        or not dev_type.strip()
                    ):
                        continue

                    model = detect_supported_device_model(dev_type)
                    if model not in SUPPORTED_DEVICE_MODELS:
                        _LOGGER.debug(
                            "[SKZP Control] %s:%s — Unsupported controller model or firmware (%s).",
                            host,
                            port,
                            dev_type,
                        )
                        raise UnsupportedDeviceError(dev_type, frame)
                    return model, device_data
            except FrameTooLargeError as err:
                _LOGGER.debug(
                    "[SKZP Control] %s:%s — Invalid setup data: %s",
                    host,
                    port,
                    format_communication_error(err),
                )
                raise CannotReadDeviceError from err

        _LOGGER.debug(
            "[SKZP Control] %s:%s — Timed out waiting for complete setup data (%g s limit).",
            host,
            port,
            DEVICE_DATA_TIMEOUT_SECONDS,
        )
        raise CannotReadDeviceError
    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass


@dataclass(frozen=True)
class _NumberOption:
    """Wspólna definicja normalizacji i suwaka ustawienia."""

    default: int | float
    minimum: int | float
    maximum: int | float
    step: int | float
    unit: str | None = None


_NUMBER_OPTIONS = {
    CONF_BOILER_TEMP_MAX: _NumberOption(
        DEFAULT_BOILER_TEMP_MAX, MIN_BOILER_TEMP_MAX, MAX_BOILER_TEMP_MAX, 1, "°C"
    ),
    CONF_NUMBER_SEND_DELAY: _NumberOption(
        DEFAULT_NUMBER_SEND_DELAY, MIN_NUMBER_SEND_DELAY, MAX_NUMBER_SEND_DELAY, 0.1, "s"
    ),
    CONF_COMMAND_RETRY_COUNT: _NumberOption(
        DEFAULT_COMMAND_RETRY_COUNT, MIN_COMMAND_RETRY_COUNT, MAX_COMMAND_RETRY_COUNT, 1
    ),
    CONF_COMMAND_RETRY_DELAY: _NumberOption(
        DEFAULT_COMMAND_RETRY_DELAY, MIN_COMMAND_RETRY_DELAY, MAX_COMMAND_RETRY_DELAY,
        0.5, "s",
    ),
    CONF_COMMAND_CONFIRM_TIMEOUT: _NumberOption(
        DEFAULT_COMMAND_CONFIRM_TIMEOUT, MIN_COMMAND_CONFIRM_TIMEOUT,
        MAX_COMMAND_CONFIRM_TIMEOUT, 1, "s",
    ),
    CONF_NO_DATA_TIMEOUT: _NumberOption(
        DEFAULT_NO_DATA_TIMEOUT, MIN_NO_DATA_TIMEOUT, MAX_NO_DATA_TIMEOUT, 5, "s"
    ),
    CONF_RECONNECT_DELAY: _NumberOption(
        DEFAULT_RECONNECT_DELAY, MIN_RECONNECT_DELAY, MAX_RECONNECT_DELAY, 1, "s"
    ),
}
_BOOLEAN_OPTIONS = {
    CONF_NOTIFY_CONNECTION_LOST: DEFAULT_NOTIFY_CONNECTION_LOST,
    CONF_NOTIFY_CONNECTION_RESTORED: DEFAULT_NOTIFY_CONNECTION_RESTORED,
    CONF_CLOCK_ISSUE: DEFAULT_CLOCK_ISSUE,
    CONF_PANEL_PING: DEFAULT_PANEL_PING,
}
# Sekcje formularza: nazwa, czy zwinięta, pola w kolejności wyświetlania.
_SETTINGS_SECTIONS: tuple[tuple[str, bool, tuple[str, ...]], ...] = (
    ("control", False, (CONF_BOILER_TEMP_MAX, CONF_NUMBER_SEND_DELAY)),
    ("command_confirmation", True, (
        CONF_COMMAND_CONFIRM_TIMEOUT, CONF_COMMAND_RETRY_COUNT, CONF_COMMAND_RETRY_DELAY,
    )),
    ("connection", True, (CONF_NO_DATA_TIMEOUT, CONF_RECONNECT_DELAY, CONF_PANEL_PING)),
    ("notifications", False, (
        CONF_NOTIFY_CONNECTION_LOST, CONF_NOTIFY_CONNECTION_RESTORED, CONF_CLOCK_ISSUE,
    )),
)


def _default_advanced_options() -> dict[str, Any]:
    """Zwraca domyślne ustawienia komunikacji i potwierdzania poleceń."""
    return {
        **{key: option.default for key, option in _NUMBER_OPTIONS.items()},
        **_BOOLEAN_OPTIONS,
    }


def _normalize_advanced_options(values: Mapping[str, Any]) -> dict[str, Any]:
    """Normalizuje typy i zakresy; typ liczbowy wynika z wartości domyślnej."""
    normalized: dict[str, Any] = {}
    for key, option in _NUMBER_OPTIONS.items():
        try:
            value = type(option.default)(values.get(key, option.default))
        except (TypeError, ValueError):
            value = option.default
        normalized[key] = max(option.minimum, min(value, option.maximum))
    for key, default in _BOOLEAN_OPTIONS.items():
        value = values.get(key, default)
        normalized[key] = value if isinstance(value, bool) else default
    return normalized


def _settings_selector(key: str) -> NumberSelector | BooleanSelector:
    """Zwraca suwak albo przełącznik z tych samych definicji co normalizator."""
    if key in _BOOLEAN_OPTIONS:
        return BooleanSelector()
    option = _NUMBER_OPTIONS[key]
    config = NumberSelectorConfig(
        min=option.minimum,
        max=option.maximum,
        step=option.step,
        mode=NumberSelectorMode.SLIDER,
    )
    if option.unit is not None:
        config["unit_of_measurement"] = option.unit
    return NumberSelector(config)


def _build_advanced_settings_schema(values: Mapping[str, Any]) -> vol.Schema:
    """Buduje formularz pogrupowany w sekcje."""
    return vol.Schema({
        vol.Required(name): section(
            vol.Schema({
                vol.Optional(key, default=values[key]): _settings_selector(key)
                for key in keys
            }),
            {"collapsed": collapsed},
        )
        for name, collapsed, keys in _SETTINGS_SECTIONS
    })


def _advanced_options_from_form(
    user_input: Mapping[str, Any],
    previous_options: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Spłaszcza sekcje i normalizuje zapis, zachowując pominięte ustawienia."""
    section_names = {name for name, _collapsed, _keys in _SETTINGS_SECTIONS}
    values = dict(previous_options or {})
    for key, value in user_input.items():
        if key in section_names and isinstance(value, Mapping):
            values.update(value)
        else:
            values[key] = value
    return _normalize_advanced_options(values)


def _sync_entity_registry_selection(
    hass: HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    choices: list[EntityChoice],
    disabled_entities: set[str],
) -> None:
    """Synchronizuje wybór encji bez usuwania ich z rejestru."""
    selectable_registry_keys = {
        (choice.platform, f"{config_entry.entry_id}_{choice.unique_suffix}")
        for choice in choices
    }
    disabled_registry_keys = {
        (choice.platform, f"{config_entry.entry_id}_{choice.unique_suffix}")
        for choice in choices
        if choice.selection_id in disabled_entities
    }

    registry = er.async_get(hass)
    for registry_entry in er.async_entries_for_config_entry(
        registry, config_entry.entry_id
    ):
        domain = registry_entry.entity_id.split(".", 1)[0]
        registry_key = (domain, registry_entry.unique_id)
        if registry_key not in selectable_registry_keys:
            continue

        should_disable = registry_key in disabled_registry_keys
        if should_disable and registry_entry.disabled_by is None:
            registry.async_update_entity(
                registry_entry.entity_id,
                disabled_by=er.RegistryEntryDisabler.INTEGRATION,
            )
        elif (
            not should_disable
            and registry_entry.disabled_by
            == er.RegistryEntryDisabler.INTEGRATION
        ):
            registry.async_update_entity(
                registry_entry.entity_id,
                disabled_by=None,
            )


def _options_for_model(
    hass: HomeAssistant,
    entry: config_entries.ConfigEntry,
    model: str,
    device_data: Mapping[str, Any],
) -> dict[str, Any]:
    """Po zmianie modelu dobiera zalecane encje, których poprzedni model nie miał."""
    options = dict(entry.options)
    if (
        entry.data.get(CONF_DEVICE_MODEL) in (None, model)
        or CONF_KNOWN_ENTITIES not in options
    ):
        return options
    choices = build_entity_choices(
        model, device_data, existing_buffer_sensor_keys(hass, entry.entry_id)
    )
    new_entities = selectable_entity_ids(choices) - set(options[CONF_KNOWN_ENTITIES])
    disabled = set(options.get(CONF_DISABLED_ENTITIES, [])) | (
        recommended_disabled_entities(choices, device_data) & new_entities
    )
    _sync_entity_registry_selection(hass, entry, choices, disabled)
    return entity_selection_options(options, choices, disabled)


async def _async_controller_placeholders(
    hass: HomeAssistant,
    model: str | None,
    host: Any,
    port: Any,
    firmware: str | None,
    *,
    line_break: str = "  \n",
) -> dict[str, str]:
    """Opisuje sterownik w nagłówku menu: model, adres i wersja oprogramowania.

    W ramce ha-alert Markdown nie działa, dlatego tam łamiemy linię przez <br>.
    """
    address = format_address(host, port)
    controller = f"{device_model_label(model)} · {address}" if model else address
    firmware_line = ""
    if firmware:
        await async_get_translations(hass, hass.config.language, "common", {DOMAIN})
        firmware_line = line_break + translate(hass, "common.firmware_version", version=firmware)
    return {"controller": controller, "firmware": firmware_line}


def _reconfigured_title(entry, model: str, host: str, port: int) -> str:
    """Aktualizuje tylko automatyczny tytuł; nazwa nadana przez użytkownika zostaje."""
    current_model = str(entry.data.get(CONF_DEVICE_MODEL, DEFAULT_DEVICE_MODEL))
    automatic = legacy_entry_titles(entry.data[CONF_HOST]) | {
        entry_title(current_model, entry.data[CONF_HOST], entry.data[CONF_PORT])
    }
    return entry_title(model, host, port) if entry.title in automatic else entry.title


class _EntitySelectionFlowMixin:
    """Wspólne kroki wyboru encji i ustawień dla obu formularzy."""

    async def _async_prepare_selection(self) -> dict[str, Any] | None:
        """Przygotowuje stan lub zwraca wynik przerywający krok."""
        raise NotImplementedError

    async def _async_selection_menu(self) -> dict[str, Any]:
        """Wraca do menu wyboru encji."""
        return await self.async_step_entities()

    async def _async_main_menu(self) -> dict[str, Any]:
        """Wraca do ustawień formularza po edycji komunikacji."""
        return await self.async_step_init()

    async def async_step_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Grupuje ekrany i działania wyboru encji bez zapisywania opcji."""
        if (result := await self._async_prepare_selection()) is not None:
            return result
        menu_options = [*available_menu_pages(self._choices)]
        if self._choices:
            menu_options.extend(
                ["select_all", "deselect_all", "restore_recommended"]
            )
        menu_options.append("init")
        return self.async_show_menu(
            step_id="entities",
            menu_options=menu_options,
            description_placeholders=selection_count_placeholders(
                self._choices, self._disabled_entities
            ),
        )

    async def _async_step_entity_page(
        self,
        page: str,
        user_input: dict[str, Any] | None,
        step_id: str | None = None,
    ) -> dict[str, Any]:
        """Wyświetla i zapisuje jeden ekran wyboru encji."""
        if (result := await self._async_prepare_selection()) is not None:
            return result
        if user_input is not None:
            self._disabled_entities = disabled_entities_from_page(
                user_input,
                page,
                self._choices,
                self._disabled_entities,
            )
            return await self._async_selection_menu()
        return self.async_show_form(
            step_id=step_id or page,
            data_schema=build_entity_page_schema(
                self._choices,
                page,
                self._disabled_entities,
            ),
            description_placeholders={"number": page[-1]} if step_id == "circuit" else None,
        )

    async def async_step_boiler_burner(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Konfiguruje encje kotła i palnika."""
        return await self._async_step_entity_page(PAGE_BOILER_BURNER, user_input)

    async def async_step_dhw_buffer(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Konfiguruje encje CWU i bufora."""
        return await self._async_step_entity_page(PAGE_DHW_BUFFER, user_input)

    async def async_step_dhw(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Konfiguruje encje CWU w modelu bez obsługi bufora."""
        return await self._async_step_entity_page(
            PAGE_DHW_BUFFER,
            user_input,
            PAGE_DHW_ONLY,
        )

    async def async_step_ch1(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self._entity_circuit = PAGE_CH1
        return await self.async_step_circuit(user_input)

    async def async_step_ch2(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self._entity_circuit = PAGE_CH2
        return await self.async_step_circuit(user_input)

    async def async_step_ch3(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self._entity_circuit = PAGE_CH3
        return await self.async_step_circuit(user_input)

    async def async_step_circuit(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Używa wspólnych tłumaczeń dla wybranego obiegu."""
        page = getattr(self, "_entity_circuit", None)
        if page not in {PAGE_CH1, PAGE_CH2, PAGE_CH3}:
            return await self.async_step_entities()
        return await self._async_step_entity_page(page, user_input, "circuit")

    async def async_step_select_all(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Zaznacza wszystkie encje dostępne w formularzu."""
        if (result := await self._async_prepare_selection()) is not None:
            return result
        self._disabled_entities.difference_update(
            selectable_entity_ids(self._choices)
        )
        return await self._async_selection_menu()

    async def async_step_deselect_all(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Odznacza wszystkie opcjonalne encje w formularzu."""
        if (result := await self._async_prepare_selection()) is not None:
            return result
        self._disabled_entities.update(selectable_entity_ids(self._choices))
        return await self._async_selection_menu()

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Konfiguruje czasy komunikacji, ponawianie i powiadomienia."""
        if (result := await self._async_prepare_selection()) is not None:
            return result
        if user_input is not None:
            self._advanced_options = _advanced_options_from_form(
                user_input,
                self._advanced_options,
            )
            return await self._async_main_menu()
        return self.async_show_form(
            step_id="settings",
            data_schema=_build_advanced_settings_schema(self._advanced_options),
        )


class SkzpConfigFlow(_EntitySelectionFlowMixin, config_entries.ConfigFlow, domain=DOMAIN):
    """Obsługuje formularz konfiguracji integracji SKZP Control."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        super().__init__()
        self._connection_data: dict[str, Any] | None = None
        self._connection_input: dict[str, Any] | None = None
        self._device_model: str | None = None
        self._device_firmware: str | None = None
        self._choices: list[EntityChoice] = []
        self._disabled_entities: set[str] = set()
        self._recommended_disabled: set[str] = set()
        self._advanced_options = _default_advanced_options()
        self._unsupported_placeholders: dict[str, str] = {}
        self._remove_frame_download: Callable[[], None] | None = None

    async def _async_prepare_selection(self) -> dict[str, Any] | None:
        """Wymaga poprawnego odczytu sterownika przed edycją wyboru."""
        if self._connection_data is None or self._device_model is None:
            return self.async_abort(reason="cannot_read_device")
        return None

    @callback
    def _address_in_use(self, host: str, port: int) -> bool:
        """Sprawdza, czy adresu używa inny wpis integracji."""
        return any(
            entry.entry_id != self.context.get("entry_id")
            and _address_key(entry.data[CONF_HOST], entry.data[CONF_PORT])
            == _address_key(host, port)
            for entry in self._async_current_entries(include_ignore=False)
        )

    @callback
    def _clear_frame_download(self) -> None:
        """Usuwa tymczasową ramkę i jej odnośnik."""
        if self._remove_frame_download is not None:
            self._remove_frame_download()
            self._remove_frame_download = None
        self._unsupported_placeholders = {}

    @callback
    def async_remove(self) -> None:
        """Zwalnia tymczasowe dane po zamknięciu formularza."""
        self._clear_frame_download()
        super().async_remove()

    @callback
    def _prepare_unsupported_device(self, error: UnsupportedDeviceError) -> None:
        """Przygotowuje pobranie ramki bez tworzenia wpisu integracji."""
        self._clear_frame_download()
        download_url, self._remove_frame_download = async_create_frame_download(
            self.hass, error.frame
        )
        self._unsupported_placeholders = {
            "dev_type": re.sub(r"([\\`*_{}\[\]()#+.!|<>~-])", r"\\\1", error.dev_type),
            "download_url": download_url,
        }

    async def async_step_unsupported_device(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Pokazuje nieobsługiwany model i odnośnik do pobrania ramki."""
        if not self._unsupported_placeholders:
            return self.async_abort(reason="cannot_read_device")
        return self.async_show_menu(
            step_id="unsupported_device",
            menu_options=["retry_connection"],
            description_placeholders={**self._unsupported_placeholders, **ALERT_MARKUP},
        )

    async def async_step_retry_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Wraca do formularza adresu IP i portu TCP."""
        self._clear_frame_download()
        if self.source == config_entries.SOURCE_RECONFIGURE:
            return await self.async_step_reconfigure()
        return await self.async_step_user()

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Zwraca formularz opcji integracji."""
        return SkzpOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Pobiera połączenie, wykrywa model i przechodzi do wyboru encji."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host = str(user_input[CONF_HOST]).strip()
            try:
                _validate_host(host)
            except ValueError:
                errors[CONF_HOST] = "invalid_host"
            try:
                port = _parse_port(user_input[CONF_PORT])
            except ValueError:
                errors[CONF_PORT] = "invalid_port"
            if not errors:
                # Przed połączeniem, bo moduł może przyjmować tylko jedno.
                if self._address_in_use(host, port):
                    return self.async_abort(reason="already_configured")
                try:
                    model, device_data = await _async_get_device_info(host, port)
                except CannotConnectError:
                    errors["base"] = "cannot_connect"
                except CannotReadDeviceError:
                    errors["base"] = "cannot_read_device"
                except UnsupportedDeviceError as err:
                    self._connection_input = dict(user_input)
                    self._prepare_unsupported_device(err)
                    return await self.async_step_unsupported_device()
                else:
                    # Identyfikator ustawiamy po prawidłowym wykryciu sterownika.
                    await self.async_set_unique_id(_address_key(host, port))
                    self._abort_if_unique_id_configured()
                    self._device_model = model
                    self._device_firmware = detect_firmware_version(
                        device_data.get("DevType"), include_date=False
                    )
                    self._connection_data = {
                        CONF_HOST: host,
                        CONF_PORT: port,
                        CONF_DEVICE_MODEL: model,
                    }
                    self._choices = build_entity_choices(model, device_data)
                    self._recommended_disabled = recommended_disabled_entities(
                        self._choices, device_data
                    )
                    return await self.async_step_selection_method()

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                _build_connection_schema(),
                user_input or self._connection_input or {},
            ),
            description_placeholders={"guide_url": MODULE_GUIDE_URL},
            errors=errors,
        )

    async def async_step_selection_method(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Pozwala wybrać konfigurację szybką lub zaawansowaną."""
        if self._connection_data is None or self._device_model is None:
            return self.async_abort(reason="cannot_read_device")
        return self.async_show_menu(
            step_id="selection_method",
            menu_options=["quick", "advanced"],
            description_placeholders={**ALERT_MARKUP, **await _async_controller_placeholders(
                self.hass,
                self._device_model,
                self._connection_data[CONF_HOST],
                self._connection_data[CONF_PORT],
                self._device_firmware,
                line_break="<br>",
            )},
        )

    async def async_step_quick(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Stosuje wykryte ustawienia zalecane i domyślną komunikację."""
        self._disabled_entities = set(self._recommended_disabled)
        self._advanced_options = _default_advanced_options()
        return self._create_config_entry()

    async def async_step_advanced(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Otwiera zaawansowaną konfigurację wykrytego sterownika."""
        if self._connection_data is None or self._device_model is None:
            return self.async_abort(reason="cannot_read_device")

        self._disabled_entities = set(self._recommended_disabled)
        self._advanced_options = _default_advanced_options()
        return await self.async_step_init()

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Wyświetla główne menu zaawansowanej konfiguracji urządzenia."""
        if (result := await self._async_prepare_selection()) is not None:
            return result
        connection = self._connection_data or {}
        return self.async_show_menu(
            step_id="init",
            menu_options=["entities", "settings", "finish"],
            description_placeholders=await _async_controller_placeholders(
                self.hass,
                self._device_model,
                connection.get(CONF_HOST),
                connection.get(CONF_PORT),
                self._device_firmware,
            ),
        )

    async def async_step_restore_recommended(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Przywraca automatyczny wybór encji dla wykrytego sterownika."""
        self._disabled_entities = set(self._recommended_disabled)
        return await self.async_step_entities()

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Zapisuje konfigurację bez dodatkowego ekranu potwierdzenia."""
        return self._create_config_entry()

    def _create_config_entry(self) -> dict[str, Any]:
        """Zapisuje konfigurację bez dodatkowego ekranu potwierdzenia."""
        if self._connection_data is None:
            return self.async_abort(reason="cannot_read_device")
        model = self._device_model or DEFAULT_DEVICE_MODEL
        return self.async_create_entry(
            title=entry_title(
                model, self._connection_data[CONF_HOST], self._connection_data[CONF_PORT]
            ),
            data=self._connection_data,
            options=entity_selection_options(
                self._advanced_options, self._choices, self._disabled_entities
            ),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Zmienia adres IP i port istniejącego wpisu integracji."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            host = str(user_input[CONF_HOST]).strip()
            try:
                _validate_host(host)
            except ValueError:
                errors[CONF_HOST] = "invalid_host"
            try:
                port = _parse_port(user_input[CONF_PORT])
            except ValueError:
                errors[CONF_PORT] = "invalid_port"
            if not errors:
                if _address_key(host, port) == _address_key(
                    entry.data[CONF_HOST], entry.data[CONF_PORT]
                ):
                    model = str(
                        entry.data.get(CONF_DEVICE_MODEL, DEFAULT_DEVICE_MODEL)
                    )
                    return self.async_update_reload_and_abort(
                        entry,
                        unique_id=_address_key(host, port),
                        title=_reconfigured_title(entry, model, host, port),
                        data_updates={},
                        reload_even_if_entry_is_unchanged=False,
                        # Jawny powód: bez niego HA pokazuje własny tekst
                        # zamiast tłumaczenia integracji.
                        reason="reconfigure_unchanged",
                    )

                if self._address_in_use(host, port):
                    return self.async_abort(reason="already_configured")
                try:
                    model, device_data = await _async_get_device_info(host, port)
                except CannotConnectError:
                    errors["base"] = "cannot_connect"
                except CannotReadDeviceError:
                    errors["base"] = "cannot_read_device"
                except UnsupportedDeviceError as err:
                    self._connection_input = dict(user_input)
                    self._prepare_unsupported_device(err)
                    return await self.async_step_unsupported_device()
                else:
                    updated_data = {
                        CONF_HOST: host,
                        CONF_PORT: port,
                        CONF_DEVICE_MODEL: model,
                    }
                    return self.async_update_reload_and_abort(
                        entry,
                        unique_id=_address_key(host, port),
                        title=_reconfigured_title(entry, model, host, port),
                        data_updates=updated_data,
                        options=_options_for_model(self.hass, entry, model, device_data),
                        reload_even_if_entry_is_unchanged=False,
                        reason="reconfigure_successful",
                    )

        suggested_values = dict(user_input or self._connection_input or entry.data)
        if CONF_PORT in suggested_values:
            suggested_values[CONF_PORT] = str(suggested_values[CONF_PORT])
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                _build_connection_schema(),
                suggested_values,
            ),
            errors=errors,
        )


class SkzpOptionsFlow(
    ProfileFlowMixin, ScheduleFlowMixin, _EntitySelectionFlowMixin,
    config_entries.OptionsFlowWithReload,
):
    """Obsługuje zmianę encji i ustawień komunikacji integracji."""

    def __init__(self) -> None:
        super().__init__()
        self._model: str | None = None
        self._firmware: str | None = None
        self._choices: list[EntityChoice] | None = None
        self._disabled_entities: set[str] = set()
        self._advanced_options = _default_advanced_options()

    async def _async_prepare_selection(self) -> None:
        """Ładuje zapisane opcje przed edycją wyboru."""
        await self._async_ensure_state()

    async def _async_get_device_context(
        self,
    ) -> tuple[str, Mapping[str, Any] | None]:
        """Pobiera model i dane używane do filtrowania formularza."""
        client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if client is not None and client.data:
            model = str(client.model)
            if model in SUPPORTED_DEVICE_MODELS:
                return model, dict(client.data)
            return model, None

        try:
            return await _async_get_device_info(
                self.config_entry.data[CONF_HOST],
                self.config_entry.data[CONF_PORT],
            )
        except (
            CannotConnectError,
            CannotReadDeviceError,
            UnsupportedDeviceError,
        ):
            model = self.config_entry.data.get(
                CONF_DEVICE_MODEL,
                DEFAULT_DEVICE_MODEL,
            )
            return str(model), None

    async def _async_ensure_state(self) -> None:
        """Ładuje bieżące opcje przy pierwszym otwarciu formularza."""
        if self._choices is not None:
            return
        self._model, device_data = await self._async_get_device_context()
        self._firmware = detect_firmware_version(
            (device_data or {}).get("DevType"), include_date=False
        )
        retained_buffer_sensors = existing_buffer_sensor_keys(
            self.hass,
            self.config_entry.entry_id,
        )
        self._choices = build_entity_choices(
            self._model,
            device_data,
            retained_buffer_sensors,
        )
        if self._choices:
            initialize_entity_selection(self.hass, self.config_entry, self._choices)
        self._disabled_entities = disabled_entity_ids(
            self.config_entry.options, self._choices
        )
        self._advanced_options = _normalize_advanced_options(
            self.config_entry.options
        )

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Wyświetla menu ekranów opcji integracji."""
        await self._async_ensure_state()
        return self.async_show_menu(
            step_id="init",
            menu_options=["entities", "profiles", "schedule_select", "settings", "finish"],
            description_placeholders=await _async_controller_placeholders(
                self.hass,
                self._model,
                self.config_entry.data.get(CONF_HOST),
                self.config_entry.data.get(CONF_PORT),
                self._firmware,
            ),
        )

    async def async_step_restore_recommended(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Przywraca automatyczny wybór na podstawie aktualnych danych."""
        await self._async_ensure_state()
        _model, device_data = await self._async_get_device_context()
        if device_data is None:
            # Nieudany odczyt nie zmienia bieżącego wyboru.
            return await self.async_step_entities()
        self._disabled_entities.difference_update(selectable_entity_ids(self._choices))
        self._disabled_entities.update(
            recommended_disabled_entities(self._choices, device_data)
        )
        return await self.async_step_entities()

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Zapisuje wszystkie opcje bez dodatkowego potwierdzenia."""
        await self._async_ensure_state()
        _sync_entity_registry_selection(
            self.hass,
            self.config_entry,
            self._choices,
            self._disabled_entities,
        )
        options = entity_selection_options(
            {**self.config_entry.options, **self._advanced_options},
            self._choices,
            self._disabled_entities,
        )
        if not self._choices and CONF_KNOWN_ENTITIES not in self.config_entry.options:
            # Bez danych nie utrwalamy pustego katalogu starszego wpisu.
            options.pop(CONF_KNOWN_ENTITIES)
        client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if options == self.config_entry.options and getattr(
            client, "requires_platform_reload", False
        ):
            # HA przeładowuje automatycznie tylko zmienione opcje.
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        return self.async_create_entry(data=options)
