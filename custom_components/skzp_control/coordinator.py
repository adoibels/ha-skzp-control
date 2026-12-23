"""Obsługa integracji i komunikacji TCP."""

import asyncio
import errno
import logging
import socket
import time
from collections.abc import Callable

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.util import dt as dt_util
from homeassistant.exceptions import (
    HomeAssistantError,
)

from .const import (
    COMMAND_WRITE_TIMEOUT_SECONDS,
    CONNECTION_CLOSE_TIMEOUT_SECONDS,
    CONF_COMMAND_CONFIRM_TIMEOUT,
    CONF_COMMAND_RETRY_COUNT,
    CONF_COMMAND_RETRY_DELAY,
    CONF_NO_DATA_TIMEOUT,
    CONF_NOTIFY_CONNECTION_LOST,
    CONF_NOTIFY_CONNECTION_RESTORED,
    CONF_CLOCK_ISSUE,
    CONF_PANEL_PING,
    CONF_RECONNECT_DELAY,
    DEFAULT_COMMAND_CONFIRM_TIMEOUT,
    DEFAULT_COMMAND_RETRY_COUNT,
    DEFAULT_COMMAND_RETRY_DELAY,
    DEFAULT_NO_DATA_TIMEOUT,
    DEFAULT_NOTIFY_CONNECTION_LOST,
    DEFAULT_NOTIFY_CONNECTION_RESTORED,
    DEFAULT_CLOCK_ISSUE,
    DEFAULT_PANEL_PING,
    DEFAULT_RECONNECT_DELAY,
    DOMAIN,
    MAX_COMMAND_CONFIRM_TIMEOUT,
    MAX_COMMAND_RETRY_COUNT,
    MAX_COMMAND_RETRY_DELAY,
    MAX_NO_DATA_TIMEOUT,
    MAX_FRAME_BYTES,
    MAX_RECONNECT_DELAY,
    MIN_COMMAND_CONFIRM_TIMEOUT,
    MIN_COMMAND_RETRY_COUNT,
    MIN_COMMAND_RETRY_DELAY,
    MIN_NO_DATA_TIMEOUT,
    MIN_RECONNECT_DELAY,
    PING_INTERVAL_SECONDS,
    PING_RETRY_SECONDS,
    WATCHDOG_INTERVAL_SECONDS,
)
from .device import (
    SKZP05T_MODEL,
    detect_device_model,
    detect_firmware_version,
    detect_supported_device_model,
    device_model_label,
    get_technix_write_keys,
)

from .localization import async_load_localizations, translate
from .clock_check import (
    ClockDriftMonitor,
    clock_issue_id,
    clock_offset_seconds,
    weekday_key,
)
from .value_decoder import get_active_alarms, read_controller_time
from .frame_parser import FrameTooLargeError
from .client.client import SkzpClient
from .client.exceptions import ConnectionClosedError, MissingCredentialsError, NotConnectedError

_LOGGER = logging.getLogger(__name__)

_NETWORK_ERROR_MESSAGES = {
    errno.ECONNREFUSED: "Connection refused",
    errno.ECONNRESET: "Connection reset by peer",
    errno.ECONNABORTED: "Connection aborted",
    errno.ENETUNREACH: "Network unreachable",
    errno.EHOSTUNREACH: "Host unreachable",
    errno.ENETDOWN: "Network unavailable",
    errno.ETIMEDOUT: "Operation timed out",
    errno.EPIPE: "Connection closed while sending data",
    10061: "Connection refused",
    10054: "Connection reset by peer",
    10053: "Connection aborted",
    10051: "Network unreachable",
    10065: "Host unreachable",
    10050: "Network unavailable",
    10060: "Operation timed out",
}


def format_communication_error(error: Exception) -> str:
    """Zwraca bezpieczny opis i kod błędu, bez treści odebranych danych."""
    if isinstance(error, FrameTooLargeError):
        return "Received data exceeds the size limit"
    if isinstance(error, ConnectionClosedError):
        return "TCP connection closed by peer"
    if isinstance(error, NotConnectedError):
        return "Connection unavailable or interrupted"
    if isinstance(error, OSError):
        code = getattr(error, "winerror", None)
        if not isinstance(code, int):
            code = error.errno
        description = "Network operation failed"
        for error_type, text in (
            (TimeoutError, "Operation timed out"),
            (ConnectionRefusedError, "Connection refused"),
            (ConnectionResetError, "Connection reset by peer"),
            (ConnectionAbortedError, "Connection aborted"),
            (BrokenPipeError, "Connection closed while sending data"),
            (socket.gaierror, "Address lookup failed"),
        ):
            if isinstance(error, error_type):
                description = text
                break
        description = _NETWORK_ERROR_MESSAGES.get(code, description)
        return f"{description} (error {code})" if isinstance(code, int) else description
    if isinstance(error, ValueError):
        return "Invalid value or data format"
    return type(error).__name__


def _bounded_float(options, key, default, minimum, maximum) -> float:
    """Odczytuje liczbę z opcji i ogranicza ją do obsługiwanego zakresu."""
    try:
        value = float(options.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(value, maximum))


def _bounded_int(options, key, default, minimum, maximum) -> int:
    """Odczytuje liczbę całkowitą z opcji i ogranicza jej zakres."""
    try:
        value = int(options.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(value, maximum))


def no_data_notification_id(entry_id: str) -> str:
    """Stały identyfikator zapobiegający duplikowaniu powiadomień."""
    return f"{DOMAIN}_no_data_{entry_id}"


class SkzpCoordinator(SkzpClient):
    """Odbiera ramki JSON przez TCP i przekazuje aktualizacje encjom HA."""

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        port: int,
        entry_id: str,
        options: dict,
        *,
        outage_active: bool = False,
    ) -> None:
        super().__init__(host, port, max_frame_bytes=MAX_FRAME_BYTES)
        self.transport.write_timeout = COMMAND_WRITE_TIMEOUT_SECONDS
        self.transport.close_timeout = CONNECTION_CLOSE_TIMEOUT_SECONDS
        self.hass = hass
        self.host = host
        self.port = port
        self.entry_id = entry_id
        self.platform_device_type: str | None = None
        self._logged_device_type: str | None = None
        self._registered_firmware_version: str | None = None
        self._logged_alarms: set[str] = set()
        self._update_signal = f"{DOMAIN}_{entry_id}_data_update"
        self.schedule_write_lock = asyncio.Lock()
        self.command_retry_count = _bounded_int(
            options,
            CONF_COMMAND_RETRY_COUNT,
            DEFAULT_COMMAND_RETRY_COUNT,
            MIN_COMMAND_RETRY_COUNT,
            MAX_COMMAND_RETRY_COUNT,
        )
        self.command_retry_delay = _bounded_float(
            options,
            CONF_COMMAND_RETRY_DELAY,
            DEFAULT_COMMAND_RETRY_DELAY,
            MIN_COMMAND_RETRY_DELAY,
            MAX_COMMAND_RETRY_DELAY,
        )
        self.command_confirmation_timeout = _bounded_float(
            options,
            CONF_COMMAND_CONFIRM_TIMEOUT,
            DEFAULT_COMMAND_CONFIRM_TIMEOUT,
            MIN_COMMAND_CONFIRM_TIMEOUT,
            MAX_COMMAND_CONFIRM_TIMEOUT,
        )
        self.no_data_timeout = _bounded_float(
            options,
            CONF_NO_DATA_TIMEOUT,
            DEFAULT_NO_DATA_TIMEOUT,
            MIN_NO_DATA_TIMEOUT,
            MAX_NO_DATA_TIMEOUT,
        )
        self.reconnect_delay = _bounded_float(
            options,
            CONF_RECONNECT_DELAY,
            DEFAULT_RECONNECT_DELAY,
            MIN_RECONNECT_DELAY,
            MAX_RECONNECT_DELAY,
        )
        self.notify_connection_lost = bool(
            options.get(
                CONF_NOTIFY_CONNECTION_LOST,
                DEFAULT_NOTIFY_CONNECTION_LOST,
            )
        )
        self.notify_connection_restored = bool(
            options.get(
                CONF_NOTIFY_CONNECTION_RESTORED,
                DEFAULT_NOTIFY_CONNECTION_RESTORED,
            )
        )
        self.clock_issue_enabled = bool(
            options.get(CONF_CLOCK_ISSUE, DEFAULT_CLOCK_ISSUE)
        )
        self.panel_ping_enabled = bool(
            options.get(CONF_PANEL_PING, DEFAULT_PANEL_PING)
        )
        self._task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._connected = False
        self._connected_at: float | None = None
        self._data_ready_event = asyncio.Event()
        self._last_data_received: float | None = None
        self._no_data_notification_active = False
        self._recovery_notification_active = False
        self._notification_cleanup_pending = True
        # Awaria mogła zacząć się przy poprzedniej próbie uruchomienia.
        self._outage_active = outage_active
        self._failed_steps: set[str] = set()
        self._connection_issue_logged = False
        self._clock_monitor = ClockDriftMonitor()
        self._clock_issue_placeholders: dict[str, str] | None = None

    def translate(
        self,
        key: str,
        *,
        language: str | None = None,
        **placeholders: object,
    ) -> str:
        """Tłumaczy tekst dla głównego języka HA lub wskazanego języka."""
        return translate(self.hass, key, language=language, **placeholders)

    @property
    def connected(self) -> bool:
        """Czy klient ma aktualnie aktywne połączenie TCP ze sterownikiem."""
        return self._connected and self.transport.connected

    @property
    def last_data_age(self) -> float | None:
        """Sekundy od ostatniej prawidłowej ramki danych."""
        if self._last_data_received is None:
            return None
        return time.monotonic() - self._last_data_received

    @property
    def available(self) -> bool:
        """Czy połączenie działa i sterownik przesłał aktualne dane."""
        if (
            not self.connected
            or not self._data_ready_event.is_set()
            or self._last_data_received is None
        ):
            return False
        return (
            time.monotonic() - self._last_data_received
            < self.no_data_timeout
        )

    @property
    def command_pending_timeout(self) -> float:
        """Łączny czas ochrony wartości podczas wysyłania i ponowień."""
        attempts = self.command_retry_count + 1
        # Każda próba może czekać na odstęp od poprzedniego polecenia.
        return (
            (self.command_confirmation_timeout + self.command_gap) * attempts
            + self.command_retry_delay * self.command_retry_count
        )

    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Rejestruje odbiorcę zmian danych i zwraca funkcję, która go usuwa."""
        return async_dispatcher_connect(self.hass, self._update_signal, listener)

    def _notify_entities(self) -> None:
        """Powiadamia encje o zmianie danych lub dostępności sterownika."""
        # Zdarzenia z hass.bus trafiałyby do bazy danych HA przy każdej ramce.
        async_dispatcher_send(self.hass, self._update_signal)

    def _set_connected(self, connected: bool) -> None:
        """Aktualizuje stan TCP i natychmiast odświeża encje."""
        state_changed = self._connected != connected
        self._connected = connected

        if connected:
            if state_changed:
                self._connected_at = time.monotonic()
        else:
            self._connected_at = None
            self._data_ready_event.clear()

        if state_changed:
            self._notify_entities()

    def _log_connection_issue(self, message: str, *args, outage: bool = True) -> None:
        """Loguje pierwszą awarię jako warning, a kolejne próby jako debug.

        Tylko przerwa w odbiorze (outage) kończy się wpisem o przywróceniu komunikacji.
        """
        level = logging.DEBUG if self._connection_issue_logged else logging.WARNING
        _LOGGER.log(
            level,
            "[SKZP Control] %s:%s — " + message,
            self.host, self.port,
            *args,
        )
        if outage:
            self._connection_issue_logged = True

    def log_command_sent(
        self, parameter: str, value: str, retry_number: int = 0
    ) -> None:
        """Loguje jedno faktyczne wysłanie lub ponowienie komendy."""
        if retry_number:
            _LOGGER.debug(
                "[SKZP Control] %s:%s — Command resent: %s = %s (retry %d/%d).",
                self.host, self.port, parameter, value,
                retry_number, self.command_retry_count,
            )
        else:
            _LOGGER.debug(
                "[SKZP Control] %s:%s — Command sent: %s = %s.",
                self.host, self.port, parameter, value,
            )

    @property
    def model(self) -> str:
        """Zwraca model sterownika z obsługiwanym oprogramowaniem."""
        return detect_supported_device_model(self.data.get("DevType"))

    async def wait_for_data(self, timeout: float = 5.0) -> bool:
        """Oczekuje na pełną ramkę danych i informację o modelu."""
        try:
            await asyncio.wait_for(self._data_ready_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
        return True

    async def start(self) -> None:
        await async_load_localizations(self.hass)
        self._task = asyncio.create_task(self._read_loop())
        self._watchdog_task = asyncio.create_task(self._watchdog_loop())
        if self.panel_ping_enabled:
            self._ping_task = asyncio.create_task(self._ping_loop())

    async def _ping_loop(self) -> None:
        """Podtrzymuje kontrolkę połączenia na panelu (I001) poleceniem Ping."""
        while True:
            await asyncio.sleep(PING_INTERVAL_SECONDS)
            # Ping czeka na koniec wysyłania polecenia zamiast przepadać.
            while self.available and not await self._try_ping():
                await asyncio.sleep(PING_RETRY_SECONDS)

    async def _try_ping(self) -> bool:
        """Wysyła Ping; True kończy próby w tym cyklu, także po błędzie."""
        try:
            return await self.send_ping()
        except MissingCredentialsError:
            return True
        except asyncio.CancelledError:
            if not self.transport.connected:
                self._set_connected(False)
            raise
        except Exception as err:
            if not self.transport.connected:
                self._set_connected(False)
            self._log_connection_issue("Error sending Ping: %s", format_communication_error(err),
                                       outage=False)
            return True

    async def stop(self, *, dismiss_notification: bool = True) -> None:
        self._set_connected(False)
        tasks = [task for task in (self._task, self._watchdog_task, self._ping_task) if task]
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as err:
                _LOGGER.debug(
                    "[SKZP Control] %s:%s — Error stopping task: %s",
                    self.host, self.port,
                    format_communication_error(err),
                )

        self._task = None
        self._watchdog_task = None
        self._ping_task = None

        await self._close_connection()

        if dismiss_notification:
            self._dismiss_no_data_notification(force=True)
            self._dismiss_recovery_notification()

    @property
    def _notification_id(self) -> str:
        """Identyfikator powiadomienia o utracie komunikacji."""
        return no_data_notification_id(self.entry_id)

    @property
    def _recovery_notification_id(self) -> str:
        """Identyfikator powiadomienia o odzyskaniu komunikacji."""
        return f"{DOMAIN}_connection_restored_{self.entry_id}"

    def _mark_data_received(self) -> None:
        """Zeruje licznik braku danych i zgłasza odzyskanie komunikacji."""
        recovered = self._outage_active
        first_data = self._last_data_received is None
        self._last_data_received = time.monotonic()
        self._outage_active = False
        self._dismiss_no_data_notification()

        if recovered or self._connection_issue_logged:
            _LOGGER.info(
                "[SKZP Control] %s:%s — Communication restored. The controller is sending data "
                "again.",
                self.host, self.port,
            )
        elif first_data:
            dev_type = self.data.get("DevType")
            version = detect_firmware_version(dev_type, include_date=False)
            if version:
                _LOGGER.info(
                    "[SKZP Control] %s:%s — Received the first controller data frame: %s, "
                    "firmware %s.",
                    self.host, self.port,
                    device_model_label(detect_device_model(dev_type)), version,
                )
            else:
                _LOGGER.info(
                    "[SKZP Control] %s:%s — Received the first controller data frame.",
                    self.host, self.port,
                )
        self._connection_issue_logged = False

        if recovered and self.notify_connection_restored:
            persistent_notification.async_create(
                self.hass,
                self.translate(
                    "common.connection_restored_message",
                    host=self.host,
                    port=self.port,
                ),
                self.translate("common.connection_restored_title"),
                self._recovery_notification_id,
            )
            self._recovery_notification_active = True

    def _dismiss_no_data_notification(self, *, force: bool = False) -> None:
        """Usuwa ostrzeżenie po odzyskaniu komunikacji lub wyłączeniu integracji."""
        if not (
            force
            or self._no_data_notification_active
            or self._notification_cleanup_pending
        ):
            return
        persistent_notification.async_dismiss(self.hass, self._notification_id)
        self._no_data_notification_active = False
        self._notification_cleanup_pending = False

    def _dismiss_recovery_notification(self) -> None:
        """Usuwa poprzednią informację o odzyskaniu po rozpoczęciu nowej awarii."""
        if not self._recovery_notification_active:
            return
        persistent_notification.async_dismiss(
            self.hass, self._recovery_notification_id
        )
        self._recovery_notification_active = False

    def create_no_data_notification(self) -> None:
        """Oznacza awarię i opcjonalnie tworzy jedno powiadomienie."""
        if self._outage_active:
            return

        self._outage_active = True
        self._dismiss_recovery_notification()
        self._notify_entities()

        if not self.notify_connection_lost:
            return

        persistent_notification.async_create(
            self.hass,
            self.translate(
                "common.connection_lost_message",
                seconds=f"{self.no_data_timeout:g}",
                host=self.host,
                port=self.port,
            ),
            self.translate("common.connection_lost_title"),
            self._notification_id,
        )
        self._no_data_notification_active = True
        self._notification_cleanup_pending = False

    async def _watchdog_loop(self) -> None:
        """Oznacza awarię, gdy przez ustawiony czas nie odebrano danych."""
        while True:
            await asyncio.sleep(WATCHDOG_INTERVAL_SECONDS)

            if not self.connected:
                # Ponownym łączeniem zajmuje się pętla odbioru; tu tylko powiadomienie.
                data_age = self.last_data_age
                if data_age is not None and data_age >= self.no_data_timeout:
                    self.create_no_data_notification()
                continue

            activity_times = [
                value
                for value in (self._last_data_received, self._connected_at)
                if value is not None
            ]
            if not activity_times:
                continue
            activity_time = max(activity_times)

            silence_time = time.monotonic() - activity_time
            if silence_time < self.no_data_timeout:
                continue

            self.create_no_data_notification()
            self._log_connection_issue(
                "No data for at least %s s. Restarting the connection.",
                f"{self.no_data_timeout:g}",
            )
            self._set_connected(False)
            self.transport.abort()

    async def _close_connection(self) -> None:
        """Zamyka strumień w ograniczonym czasie, także podczas anulowania."""
        await self.disconnect()

    async def _reconnect(self, reason: str, *args) -> None:
        self._log_connection_issue(reason, *args)
        self._set_connected(False)
        await self._close_connection()
        await asyncio.sleep(self.reconnect_delay)
        await self._connect()

    async def _connect(self) -> None:
        _LOGGER.debug(
            "[SKZP Control] %s:%s — Connecting via TCP.",
            self.host, self.port,
        )
        while True:
            try:
                await self.connect()
                self._data_ready_event.clear()
                self._set_connected(True)
                _LOGGER.debug(
                    "[SKZP Control] %s:%s — TCP connection established. Waiting for controller "
                    "data.",
                    self.host, self.port,
                )
                return
            except asyncio.CancelledError:
                raise
            except Exception as err:
                self._log_connection_issue(
                    "TCP connection error: %s. Retrying in %s s.",
                    format_communication_error(err),
                    f"{self.reconnect_delay:g}",
                )
                await asyncio.sleep(self.reconnect_delay)

    def _log_alarm_changes(self, fields: dict) -> None:
        """Loguje pojawienie i ustąpienie alarmów bez powtarzania wpisów."""
        raw = fields.get("Alarms")
        if raw is None or not str(raw).strip():
            return
        alarms = set(get_active_alarms(raw))
        if alarms == self._logged_alarms:
            return
        for key in sorted(alarms - self._logged_alarms):
            _LOGGER.warning(
                "[SKZP Control] %s:%s — Alarm active: %s.",
                self.host, self.port,
                self.translate(f"common.alarm_{key}", language="en"),
            )
        for key in sorted(self._logged_alarms - alarms):
            _LOGGER.info(
                "[SKZP Control] %s:%s — Alarm cleared: %s.",
                self.host, self.port,
                self.translate(f"common.alarm_{key}", language="en"),
            )
        self._logged_alarms = alarms

    @property
    def requires_platform_reload(self) -> bool:
        """Sprawdza, czy encje uruchomiono dla innej wersji sterownika."""
        dev_type = self.data.get("DevType")
        return (
            self.platform_device_type is not None
            and isinstance(dev_type, str)
            and bool(dev_type.strip())
            and dev_type != self.platform_device_type
        )

    def _log_device_type_change(self, fields: dict) -> None:
        """Jeden wpis, gdy sterownik zgłasza inny DevType niż przy tworzeniu encji."""
        dev_type = fields.get("DevType")
        if (
            self.platform_device_type is None
            or not isinstance(dev_type, str)
            or not dev_type.strip()
            or dev_type in (self.platform_device_type, self._logged_device_type)
        ):
            return
        _LOGGER.info(
            "[SKZP Control] %s:%s — Controller firmware changed: %s → %s. "
            "Reload the integration to update entities.",
            self.host, self.port, self.platform_device_type, dev_type,
        )
        self._logged_device_type = dev_type

    def _update_device_firmware(self, fields: dict) -> None:
        """Aktualizuje wersję urządzenia po odebraniu nowego DevType."""
        version = detect_firmware_version(fields.get("DevType"))
        if version is None or version == self._registered_firmware_version:
            return
        registry = dr.async_get(self.hass)
        identifier = (DOMAIN, self.entry_id)
        if hasattr(registry, "async_get_device_by_identifier"):
            device = registry.async_get_device_by_identifier(identifier, self.entry_id)
        else:
            # HA starszy niż 2026.8 nie ma async_get_device_by_identifier.
            device = registry.async_get_device(identifiers={identifier})
        if device is None:
            return
        if device.sw_version != version:
            registry.async_update_device(device.id, sw_version=version)
        self._registered_firmware_version = version

    def _check_controller_clock(self, fields: dict) -> None:
        """Zgłasza w Naprawach trwałą różnicę zegara sterownika i HA."""
        if not self.clock_issue_enabled:
            # Po wyłączeniu opcji usuwamy zgłoszenie z poprzedniego działania.
            if self._clock_monitor.active is not False:
                ir.async_delete_issue(self.hass, DOMAIN, clock_issue_id(self.entry_id))
                self._clock_monitor.active = False
            return
        controller = read_controller_time(fields.get("TimeStamp"))
        if controller is None:
            return
        now = dt_util.now()
        offset = clock_offset_seconds(controller, now)
        changed = self._clock_monitor.update(offset, time.monotonic())
        if not self._clock_monitor.active:
            if changed:
                ir.async_delete_issue(self.hass, DOMAIN, clock_issue_id(self.entry_id))
                # Wpis tylko wtedy, gdy zgłoszenie powstało w tym działaniu integracji.
                if self._clock_issue_placeholders is not None:
                    _LOGGER.debug(
                        "[SKZP Control] %s:%s — Controller clock matches Home Assistant. "
                        "Repair issue removed.",
                        self.host, self.port,
                    )
                self._clock_issue_placeholders = None
            return
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        placeholders = {
            "name": entry.title if entry else f"{self.host}:{self.port}",
            "controller": controller[:5],
            "home_assistant": now.strftime("%H:%M"),
            "weekday": self.translate(weekday_key(now)),
        }
        # Godziny w opisie zmieniają się co minutę; odświeżamy tylko wtedy.
        if placeholders == self._clock_issue_placeholders:
            return
        if self._clock_issue_placeholders is None:
            _LOGGER.debug(
                "[SKZP Control] %s:%s — Controller clock differs from Home Assistant: %s vs %s. "
                "Repair issue created.",
                self.host, self.port, placeholders["controller"], placeholders["home_assistant"],
            )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            clock_issue_id(self.entry_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="clock_drift",
            translation_placeholders=placeholders,
        )
        self._clock_issue_placeholders = placeholders

    def _run_step(self, step: Callable[..., None], *args) -> None:
        """Wykonuje dodatkową czynność; jej błąd nie przerywa odbioru danych."""
        try:
            step(*args)
        except Exception:
            # Ramki przychodzą stale, więc pełny opis błędu trafia do logu tylko raz.
            if step.__name__ in self._failed_steps:
                return
            self._failed_steps.add(step.__name__)
            _LOGGER.exception(
                "[SKZP Control] %s:%s — Integration error while processing data (%s).",
                self.host, self.port, step.__name__,
            )

    async def _read_loop(self) -> None:
        await self._connect()
        while True:
            try:
                messages = await asyncio.wait_for(
                    self.receive(), timeout=self.no_data_timeout)
                for message in messages:
                    parsed = message.fields
                    if message.is_data:
                        self._run_step(self._update_device_firmware, parsed)
                        self._run_step(self._log_device_type_change, parsed)
                        # Najpierw wpis o pierwszej ramce lub przywróceniu, potem alarmy z tej ramki.
                        self._run_step(self._mark_data_received)
                        self._run_step(self._log_alarm_changes, parsed)
                        self._run_step(self._check_controller_clock, parsed)
                        if "DevType" in self.data:
                            self._data_ready_event.set()
                    self._notify_entities()

            except asyncio.TimeoutError:
                self.create_no_data_notification()
                await self._reconnect(
                    "No data for at least %s s. Reconnecting in %s s.",
                    f"{self.no_data_timeout:g}",
                    f"{self.reconnect_delay:g}",
                )
            except asyncio.CancelledError:
                break
            except Exception as err:
                await self._reconnect(
                    "Error receiving data: %s. Reconnecting in %s s.",
                    format_communication_error(err),
                    f"{self.reconnect_delay:g}",
                )

    async def send_command(self, parameters: dict, *, profile: bool = False) -> None:
        """Wysyła komendę i tłumaczy błędy komunikacji na błędy Home Assistant."""
        dev_type = self.data.get("DevType")
        if detect_device_model(dev_type) == SKZP05T_MODEL and not (
            parameters
            and parameters.keys() <= get_technix_write_keys(dev_type)
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unsupported_controller_command",
            )
        if getattr(self, "profile_import_active", False) and not profile:
            raise HomeAssistantError(translation_domain=DOMAIN,
                translation_key="profile_busy")
        try:
            await super().send_command(parameters)
        except NotConnectedError as err:
            raise HomeAssistantError(translation_domain=DOMAIN,
                translation_key="not_connected") from err
        except MissingCredentialsError as err:
            raise HomeAssistantError(translation_domain=DOMAIN,
                translation_key="missing_command_credentials",
                translation_placeholders={"fields": ", ".join(err.fields)}) from err
        except asyncio.CancelledError:
            if not self.transport.connected:
                self._set_connected(False)
            raise
        except Exception as err:
            if not self.transport.connected:
                self._set_connected(False)
            # Odbiór ramek może działać dalej; zerwane połączenie zgłosi pętla odbioru.
            self._log_connection_issue("Error sending command: %s", format_communication_error(err),
                                       outage=False)
            # Szczegóły błędu są po angielsku, więc trafiają tylko do dziennika.
            raise HomeAssistantError(translation_domain=DOMAIN,
                translation_key="command_send_timeout" if isinstance(err, TimeoutError) else "command_send_failed",
            ) from err
