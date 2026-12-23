"""Formularze zapisu, importu i wczytywania profili nastaw."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, DecimalException
from html import escape

import voluptuous as vol
from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import (
    FileSelector, FileSelectorConfig, TextSelector, TextSelectorConfig,
    NumberSelector, NumberSelectorConfig, NumberSelectorMode,
    SelectSelector, SelectSelectorConfig, SelectSelectorMode,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import ALERT_MARKUP, DOMAIN, PROFILE_STORAGE_VERSION, PROFILE_STORES
from .device import BUFFER_CONTROL_KEYS, detect_device_model, device_model_label
from .entity_layout import PAGE_DHW_BUFFER, PAGE_ORDER, entity_location
from .frame_download import async_create_frame_download
from .profiles import (
    MAX_PROFILE_BYTES, MAX_PROFILES, PROGRAM_COUNT, SCHEDULE_CIRCUITS, apply_profile, changed_parameters,
    create_profile, expand_schedule_params, export_parameters, is_other_model, known_settings, order_changes,
    order_profile_parameters, parse_profile, prepare_profile, profile_storage_key, profile_value,
    schedule_field, setting_catalog, profile_boiler_limit,
)
from .parameter_resolver import parameter_candidates
from .localization import profile_page_title, translate
from .schedules import (
    SCHEDULE_DAYS, decode_schedules, get_schedule_fields, ranges_to_slots, schedule_range_placeholders,
    slots_to_ranges,
)

_LOGGER = logging.getLogger(__name__)


def _safe_text(text) -> str:
    """Neutralizuje formatowanie w nazwach pochodzących z pliku."""
    return re.sub(r"([\\`*_{}\[\]()#+.!|<>~-])", r"\\\1", str(text).replace("\n", " "))


def _title_name(profile) -> str:
    """Nazwa profilu do tytułu formularza: zwykły tekst w jednej linii."""
    return " ".join(str(profile["_meta"]["name"]).split())


def _read_upload(hass, file_id):
    """Czyta i usuwa plik tymczasowy w wątku roboczym HA."""
    with process_uploaded_file(hass, file_id) as path:
        with path.open("rb") as stream:
            payload = stream.read(MAX_PROFILE_BYTES + 1)
        if len(payload) > MAX_PROFILE_BYTES:
            raise ValueError("invalid_profile")
        return parse_profile(payload.decode("utf-8-sig"))


def _log_store_error(action: str, err: Exception) -> None:
    """Przyczyna z systemu bez ścieżki pliku i treści profili."""
    # HA opakowuje błąd odczytu we własny wyjątek.
    cause = err.__cause__ if isinstance(err.__cause__, OSError) else err
    reason = (f"{cause.strerror} (error {cause.errno})" if isinstance(cause, OSError) and cause.strerror
              and cause.errno else type(cause).__name__)
    _LOGGER.warning("[SKZP Control] Could not %s profiles: %s.", action, reason)


class ProfileStore:
    """Przechowuje profile poza opcjami, bez przeładowywania integracji."""

    def __init__(self, hass, entry_id):
        self.store = Store(hass, PROFILE_STORAGE_VERSION, profile_storage_key(entry_id))
        self.lock = asyncio.Lock()

    async def list(self):
        try:
            return deepcopy(await self.store.async_load() or {})
        except (OSError, HomeAssistantError) as err:
            _log_store_error("read", err)
            raise OSError from err

    async def _save(self, profiles):
        try:
            await self.store.async_save(profiles)
        except OSError as err:
            _log_store_error("save", err)
            raise
        # Store tylko loguje nieudany zapis, więc sprawdzamy plik.
        if await self.list() != profiles:
            _LOGGER.warning("[SKZP Control] Could not save profiles: the file was not updated.")
            raise OSError

    async def add(self, profile):
        async with self.lock:
            profiles = await self.list()
            if len(profiles) >= MAX_PROFILES:
                raise ValueError("profile_count_limit")
            profile_id = uuid.uuid4().hex
            profiles[profile_id] = deepcopy(profile)
            profiles[profile_id]["params"] = expand_schedule_params(profile["params"])
            await self._save(profiles)
            _LOGGER.debug("[SKZP Control] Profile %s created in Home Assistant (settings=%s).",
                          profile_id, len(profile["params"]))
            return profile_id

    async def update(self, profile_id, profile, expected):
        """Chroni profil przed nadpisaniem zmian z innego formularza."""
        async with self.lock:
            profiles = await self.list()
            if profile_id not in profiles or profiles[profile_id] != expected:
                raise ValueError("profile_changed")
            replacement = deepcopy(profile)
            replacement["params"] = expand_schedule_params(profile["params"])
            replacement["_meta"]["updated_at"] = datetime.now(timezone.utc).isoformat()
            profiles[profile_id] = replacement
            await self._save(profiles)
            _LOGGER.debug("[SKZP Control] Profile %s updated in Home Assistant (settings=%s).",
                          profile_id, len(replacement["params"]))

    async def delete(self, profile_id):
        async with self.lock:
            profiles = await self.list()
            removed = profiles.pop(profile_id, None)
            await self._save(profiles)
            if removed is not None:
                _LOGGER.debug("[SKZP Control] Profile %s deleted from Home Assistant.", profile_id)


class ProfileFlowMixin:
    """Dodaje profile do formularza opcji istniejącego sterownika."""

    _profile_task = None
    _profile_download_remove = None

    def _profile_client(self):
        client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if client is None or not client.available:
            raise ValueError("profile_offline")
        return client

    def _profile_store(self):
        stores = self.hass.data.setdefault(PROFILE_STORES, {})
        entry_id = self.config_entry.entry_id
        if entry_id not in stores:
            stores[entry_id] = ProfileStore(self.hass, entry_id)
        return stores[entry_id]

    def _profile_notes(self, skipped, values=None):
        """Pominięte parametry w zwijanych grupach według powodu.

        Przy złej wartości lub zakresie pokazuje też surową wartość z pliku albo ze sterownika.
        """
        if not skipped:
            return ""
        from .sensors_map import SENSOR_MAP
        client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        catalog = setting_catalog(client) if client else {}
        missing = [key for key in skipped
                   if not any(item in catalog for item in parameter_candidates(key))]
        known = known_settings(client, missing) if client and missing else {}
        groups = {}
        for key, reason in skipped.items():
            if reason not in {"schedule", "schedule_incomplete", "read_only", "unsupported",
                              "invalid_value", "out_of_range", "invalid_pair", "duplicate"}:
                reason = "unsupported"
            setting = next((catalog[item] for item in parameter_candidates(key) if item in catalog),
                           known.get(key))
            name = setting.name(client) if setting else key
            if setting is None and (field := schedule_field(key)) is not None:
                name = translate(self.hass, "common.profile_schedule_name", circuit=translate(
                    self.hass, f"common.schedule_circuit_{field[0]}"))
            if setting is None and key in SENSOR_MAP:
                suffix = SENSOR_MAP[key].get("translation_key", key.lower())
                translated = translate(self.hass, f"entity.sensor.{suffix}.name")
                if translated != f"entity.sensor.{suffix}.name":
                    name = translated
            label = name if name == key else f"{name} ({key})"
            raw = (values or {}).get(key)
            if reason in {"invalid_value", "out_of_range", "invalid_pair"} and isinstance(raw, (str, int, float)) \
                    and not isinstance(raw, bool):
                label += ": " + str(raw)[:40]
            groups.setdefault(reason, []).append("<li>" + escape(label) + "</li>")
        sections = ["<details><summary>" + escape(translate(
            self.hass, "common.profile_skip_group_" + reason, count=len(items))) + "</summary><ul>"
            + "".join(items) + "</ul></details>" for reason, items in groups.items()]
        # Ramka u góry okna, pod ostrzeżeniem o modelu; grupy bez dodatkowych odstępów.
        # Znaczniki ramki stoją w osobnych liniach: Markdown traktuje wtedy całość jako blok HTML.
        # W jednej linii z treścią byłaby akapitem, a <details> zamyka akapit razem z ramką.
        return ('<ha-alert alert-type="info">\n<b>' + escape(translate(self.hass, "common.profile_skipped"))
                + "</b>" + "".join(sections) + "\n</ha-alert>\n\n")

    async def async_step_profiles(self, user_input=None):
        self._profile_update_from_menu = False
        self._profile_edit_active = False
        try:
            profiles = await self._profile_store().list()
        except OSError:
            return self._profile_error("profile_write_error", "profile_storage_error")
        choices = ["profile_save", "profile_import"]
        if profiles:
            choices += ["profile_manage"]
        return self.async_show_menu(step_id="profiles", menu_options=[*choices, "init"],
            description_placeholders={"notice": self._profile_take_notice()})

    async def _profile_capture(self, mode):
        client = self._profile_client()
        params, skipped = export_parameters(client)
        if not params:
            raise ValueError("profile_empty")
        self._profile_write_mode = mode
        self._profile_source_kind = "controller"
        self._profile_source = create_profile(client, "", params)
        self._profile_message = self._profile_notes(skipped, client.data)
        self._profile_write_checked = None
        self._profile_name_values = {}

    async def _profile_limit_reached(self):
        """Przy pełnej liście profili pokazuje ramkę, zanim użytkownik zacznie wypełniać formularze."""
        if len(await self._profile_store().list()) < MAX_PROFILES:
            return False
        self._profile_set_notice("warning", "profile_notice_count_limit")
        return True

    async def async_step_profile_save(self, user_input=None):
        """Tworzy nowy profil z nastaw sterownika; aktualizacja jest w menu profilu."""
        self._profile_update_from_menu = False
        if await self._profile_limit_reached():
            return await self.async_step_profiles()
        try:
            await self._profile_capture("new")
            return await self.async_step_profile_write_select()
        except ValueError as err:
            return self._profile_error("profile_save_error", str(err))

    async def async_step_profile_update_current(self, user_input=None):
        """Aktualizuje otwarty profil nastawami sterownika, bez wybierania go z listy."""
        self._profile_update_from_menu = True
        try:
            await self._profile_capture("update")
        except ValueError as err:
            return self._profile_error("profile_save_error", str(err))
        return await self._profile_update_target(self._profile_id)

    def _profile_error(self, step, reason):
        return self.async_show_form(step_id=step, data_schema=vol.Schema({}),
                                    errors={"base": reason},
                                    description_placeholders={"pair": getattr(self, "_profile_pair_text", "")})

    async def async_step_profile_save_error(self, user_input=None):
        if getattr(self, "_profile_update_from_menu", False):
            return await self.async_step_profile_menu()
        return await self.async_step_profiles()

    def _profile_fields(self, values):
        return {
            vol.Required("name", default=values.get("name", "")): str,
            # Z default wyczyszczony opis wracałby po zapisaniu.
            vol.Optional("description", description={"suggested_value": values.get("description", "")}):
                TextSelector(TextSelectorConfig(multiline=True)),
        }

    @staticmethod
    def _profile_description(value):
        if not isinstance(value, str) or len(value) > 1000:
            raise ValueError("profile_invalid_description")
        if any(ord(ch) < 32 and ch not in "\n\r\t" for ch in value):
            raise ValueError("profile_invalid_description")
        return value.strip()

    @staticmethod
    def _profile_name(value):
        name = str(value).strip()
        if not name or len(name) > 80 or any(ord(ch) < 32 for ch in name):
            raise ValueError("profile_invalid_name")
        return name

    async def _profile_name_exists(self, name, exclude=None):
        return any(
            key != exclude and profile["_meta"]["name"].strip().casefold() == name.strip().casefold()
            for key, profile in (await self._profile_store().list()).items()
        )

    async def _profile_unique_name(self, name):
        """Wolna nazwa: przy zajętej dopisuje numer, np. „Zima (2)”."""
        name = name.strip()
        if not name or not await self._profile_name_exists(name):
            return name
        number = 2
        while True:
            suffix = f" ({number})"
            candidate = name[:80 - len(suffix)].rstrip() + suffix
            if not await self._profile_name_exists(candidate):
                return candidate
            number += 1

    async def _profile_set_name(self, user_input):
        """Sprawdza nazwę i opis nowego profilu i zapisuje je w źródle."""
        self._profile_name_values = {"name": user_input.get("name", ""),
                                     "description": user_input.get("description", "")}
        name = self._profile_name(self._profile_name_values["name"])
        description = self._profile_description(self._profile_name_values["description"])
        if await self._profile_name_exists(name):
            raise ValueError("profile_name_exists")
        self._profile_source["_meta"].update(name=name, description=description)

    async def async_step_profile_import(self, user_input=None):
        """Import zawsze tworzy nowy profil; aktualizacja z pliku jest w menu profilu."""
        return await self.async_step_profile_import_new()

    async def _profile_start_import(self, mode):
        self._profile_write_mode = mode
        self._profile_source_kind = "file"
        self._profile_write_checked = None
        return await self.async_step_profile_file()

    async def async_step_profile_import_new(self, user_input=None):
        self._profile_update_from_menu = False
        if await self._profile_limit_reached():
            return await self.async_step_profiles()
        return await self._profile_start_import("new")

    async def async_step_profile_update_file(self, user_input=None):
        """Aktualizuje otwarty profil nastawami z pliku, bez wybierania go z listy."""
        self._profile_update_from_menu = True
        return await self._profile_start_import("update")

    async def async_step_profile_file(self, user_input=None):
        errors = {}
        if user_input is not None and not user_input.get("file"):
            # Formularz nie ma przycisku powrotu: zatwierdzenie bez pliku wraca do menu.
            if self._profile_write_mode == "update":
                return await self.async_step_profile_menu()
            return await self.async_step_profiles()
        if user_input is not None:
            try:
                client = self._profile_client()
                profile = await self.hass.async_add_executor_job(
                    _read_upload, self.hass, user_input["file"])
                catalog, params, skipped = prepare_profile(
                    client, profile, other_model=self._profile_write_mode == "new")
                if self._profile_write_mode == "new":
                    # Sprzecznej pary nie da się poprawić na ekranie przeglądu, więc ją pomijamy.
                    for pair in self._profile_conflicting_pairs(catalog, params):
                        for key in pair:
                            params.pop(key, None)
                            source = next((item for item in parameter_candidates(key)
                                           if item in profile["params"]), key)
                            skipped[source] = "invalid_pair"
                if not params:
                    raise ValueError("profile_empty")
                self._profile_source = create_profile(client, "", params)
                self._profile_source["_meta"]["devType"] = profile["_meta"]["devType"]
                self._profile_name_values = {
                    # Przy zajętej nazwie od razu podpowiadamy wolną, np. „Zima (2)”.
                    "name": await self._profile_unique_name(str(profile["_meta"].get("name", ""))[:80]),
                    "description": self._profile_description(profile["_meta"].get("description", "")),
                }
                self._profile_message = self._profile_notes(skipped, profile["params"])
                if self._profile_write_mode == "update":
                    return await self._profile_update_target(self._profile_id)
                return await self.async_step_profile_import_review()
            except (ValueError, UnicodeError) as err:
                reason = str(err)
                errors["base"] = reason if reason in {
                    "profile_offline", "profile_empty", "profile_model_mismatch",
                    "profile_invalid_description",
                } else "invalid_profile"
            except OSError:
                errors["base"] = "profile_storage_error"
        if self._profile_write_mode == "update":
            # Aktualizacja z pliku zmienia otwarty profil, jak kolejny ekran tego kroku.
            heading = (translate(self.hass, "common.profile_select_update")
                       + " · " + _title_name(self._profile))
        else:
            heading = translate(self.hass, "common.profile_import_title")
        return self.async_show_form(step_id="profile_file", errors=errors,
            data_schema=vol.Schema({
                vol.Optional("file"): FileSelector(FileSelectorConfig(accept=".json"))}),
            description_placeholders={"heading": heading})

    async def async_step_profile_import_review(self, user_input=None):
        """Pokazuje nastawy z pliku i zapisuje profil pod podaną nazwą."""
        errors = {}
        if user_input is not None:
            try:
                await self._profile_set_name(user_input)
                return await self._profile_import_commit()
            except ValueError as err:
                errors["base"] = str(err)
        try:
            client = self._profile_client()
            catalog, params, _ = prepare_profile(client, self._profile_source, other_model=True)
        except ValueError as err:
            return self._profile_error("profile_write_error", str(err))
        return self.async_show_form(step_id="profile_import_review", errors=errors,
            data_schema=vol.Schema(self._profile_fields(self._profile_name_values)),
            description_placeholders={
                "skipped": self._profile_message,
                "model": self._profile_model_note(client, self._profile_source),
                "settings": self._profile_tables(client, catalog, params)})

    async def _profile_import_commit(self):
        """Zapisuje importowany profil od razu: ekran przeglądu pokazał już wszystkie nastawy."""
        client = self._profile_client()
        catalog, params, _ = prepare_profile(client, self._profile_source, other_model=True)
        if not params:
            raise ValueError("profile_empty")
        self._profile_validate_pairs(catalog, params)
        self._profile_write_selected = params
        self._profile_write_catalog = catalog
        self._profile_write_baseline = None
        self._profile_removed = {}
        return await self.async_step_profile_write_commit()

    async def async_step_profile_manage(self, user_input=None):
        return await self._profile_picker("profile_manage", self._profile_open, "profiles")

    async def _profile_open(self, profile_id):
        self._profile_id = profile_id
        return await self.async_step_profile_menu()

    async def _profile_picker(self, step_id, on_pick, back):
        profiles = await self._profile_store().list()
        if not profiles:
            return await self.async_step_profiles()
        for step in getattr(self, "_profile_choice_steps", ()):
            delattr(self, "async_step_" + step)
        self._profile_choice_steps = []
        choices = {}
        placeholders = {}
        ordered = sorted(profiles.items(), key=lambda item: item[1]["_meta"]["name"].casefold())
        for index, (profile_id, profile) in enumerate(ordered):
            step = f"profile_pick_{index}"

            async def pick(user_input=None, selected=profile_id):
                return await on_pick(selected)

            setattr(self, "async_step_" + step, pick)
            self._profile_choice_steps.append(step)
            choices[step] = profile["_meta"]["name"]
            description = " ".join(profile["_meta"].get("description", "").split())
            placeholders[f"profile_description_{index}"] = (
                description[:30] + "…" if len(description) > 30 else description)
        choices[back] = translate(self.hass, "common.profile_back")
        placeholders["notice"] = self._profile_take_notice()
        return self.async_show_menu(step_id=step_id, menu_options=choices,
                                    description_placeholders=placeholders)

    def _profile_set_notice(self, kind, key, *, details="", **placeholders):
        """Zapamiętuje ramkę pokazywaną raz, na następnym ekranie menu profili."""
        self._profile_notice = (f'<ha-alert alert-type="{kind}">'
                                + escape(translate(self.hass, "common." + key, **placeholders))
                                + "</ha-alert>\n\n" + details)

    def _profile_take_notice(self):
        notice, self._profile_notice = getattr(self, "_profile_notice", ""), ""
        return notice

    async def async_step_profile_menu(self, user_input=None):
        profiles = await self._profile_store().list()
        if getattr(self, "_profile_id", None) not in profiles:
            return await self.async_step_profile_manage()
        self._profile = profiles[self._profile_id]
        self._profile_update_from_menu = False
        self._profile_edit_active = False
        self._profile_rename_values = None
        return self.async_show_menu(step_id="profile_menu",
            description_placeholders={
                "notice": self._profile_take_notice(),
                "name": _safe_text(self._profile["_meta"]["name"]),
                "description": ("\n\n" + "\n\n".join(_safe_text(line) for line in
                    self._profile["_meta"].get("description", "").splitlines())
                    if self._profile["_meta"].get("description", "").strip() else ""),
                "warning": self._profile_model_warning(self._profile),
                "details": self._profile_details_text(self._profile)},
            # Profilu z innego modelu nie można aktualizować ze sterownika, więc tej pozycji nie ma.
            menu_options=["profile_load", "profile_edit_settings",
                          *(("profile_schedules",) if decode_schedules(self._profile["params"]) else ()),
                          *(() if self._profile_other_model(self._profile)
                            else ("profile_update_current", "profile_update_file")),
                          "profile_rename",
                          "profile_copy", "profile_export", "profile_delete", "profile_manage"])

    def _profile_model_placeholders(self, client, profile):
        return {"profile_model": device_model_label(detect_device_model(profile["_meta"].get("devType"))),
                "controller_model": device_model_label(client.model)}

    def _profile_other_model(self, profile):
        client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if client is None or not client.data.get("DevType") or not is_other_model(client, profile):
            return None
        return client

    def _profile_model_warning(self, profile):
        """Ostrzega w menu profilu, gdy profil pochodzi z innego modelu niż sterownik."""
        client = self._profile_other_model(profile)
        if client is None:
            return ""
        return self._profile_model_note(client, profile, "profile_model_warning")

    def _profile_model_note(self, client, profile, extra_key=None):
        """Krótka uwaga o profilu z innego modelu; dodatkowe zdania w nowej linii ramki."""
        if not is_other_model(client, profile):
            return ""
        lines = [translate(self.hass, "common.profile_model_note",
                           **self._profile_model_placeholders(client, profile))]
        if extra_key:
            lines.append(translate(self.hass, "common." + extra_key))
        return self._warning_alert(*lines) + "\n\n"

    @staticmethod
    def _warning_alert(*lines):
        return '<ha-alert alert-type="warning">' + "<br>".join(map(escape, lines)) + "</ha-alert>"

    def _profile_details_text(self, profile):
        """Drobny tekst: zawartość profilu, a w osobnej linii data ostatniej aktualizacji."""
        lines = []
        if parts := self._profile_contents_parts(profile):
            lines.append(escape(" · ".join(parts)))
        if updated := self._profile_updated_text(profile):
            lines.append(escape(updated))
        return "\n\n<small>" + "<br>".join(lines) + "</small>" if lines else ""

    def _profile_contents_parts(self, profile):
        """Liczba nastaw i obiegi zapisanych programów czasowych."""
        settings, circuits = 0, set()
        for key in profile.get("params", {}):
            if (field := schedule_field(key)) is not None:
                circuits.add(field[0])
            else:
                settings += 1
        parts = []
        if settings:
            parts.append(translate(self.hass, "common.profile_contents_settings", count=settings))
        if circuits:
            parts.append(translate(self.hass, "common.profile_contents_schedules", circuits=", ".join(
                translate(self.hass, f"common.schedule_circuit_{circuit}")
                for circuit in SCHEDULE_CIRCUITS if circuit in circuits)))
        return parts

    def _profile_updated_text(self, profile):
        value = profile["_meta"].get("updated_at", profile["_meta"].get("date"))
        try:
            date = dt_util.parse_datetime(value) if isinstance(value, str) else None
            if date:
                formatted = dt_util.as_local(date).strftime("%d.%m.%Y, %H:%M")
                return translate(self.hass, "common.profile_updated", date=formatted)
        except (ValueError, TypeError, OverflowError):
            pass
        return ""

    async def async_step_profile_rename(self, user_input=None):
        errors = {}
        if self._profile_rename_values is None:
            self._profile_metadata_snapshot = deepcopy(self._profile)
        if user_input is not None:
            self._profile_rename_values = user_input
            try:
                name = self._profile_name(user_input.get("name", ""))
                description = self._profile_description(user_input.get("description", ""))
                self._profile_name_values = {"name": name, "description": description}
                if await self._profile_name_exists(name, self._profile_id):
                    raise ValueError("profile_name_exists")
                return await self._profile_commit_metadata()
            except ValueError as err:
                errors["base"] = str(err)
            except OSError:
                errors["base"] = "profile_storage_error"
        return self.async_show_form(step_id="profile_rename", errors=errors,
            data_schema=vol.Schema(self._profile_fields(
                self._profile_rename_values or self._profile["_meta"])),
            description_placeholders={"profile": _title_name(self._profile)})

    async def async_step_profile_copy(self, user_input=None):
        """Tworzy kopię otwartego profilu i od razu ją otwiera."""
        if await self._profile_limit_reached():
            return await self.async_step_profile_menu()
        record = deepcopy(self._profile)
        meta = record["_meta"]
        meta.pop("updated_at", None)
        meta["date"] = datetime.now(timezone.utc).isoformat()
        number = 1
        while True:
            key = "profile_copy_name" if number == 1 else "profile_copy_name_number"
            suffix = translate(self.hass, "common." + key, name="", number=number)
            meta["name"] = self._profile["_meta"]["name"][:80 - len(suffix)].rstrip() + suffix
            if not await self._profile_name_exists(meta["name"]):
                break
            number += 1
        try:
            self._profile_id = await self._profile_store().add(record)
        except ValueError as err:
            return self._profile_error("profile_write_error", str(err))
        except OSError:
            return self._profile_error("profile_write_error", "profile_storage_error")
        self._profile_set_notice("success", "profile_notice_copied")
        return await self.async_step_profile_menu()

    async def _profile_commit_metadata(self):
        try:
            updated = deepcopy(self._profile_metadata_snapshot)
            updated["_meta"].update(self._profile_name_values)
            if updated["_meta"] == self._profile_metadata_snapshot["_meta"]:
                self._profile_set_notice("info", "profile_no_changes")
                return await self.async_step_profile_menu()
            await self._profile_store().update(self._profile_id, updated,
                                                self._profile_metadata_snapshot)
            self._profile_set_notice("success", "profile_notice_renamed")
            return await self.async_step_profile_menu()
        except ValueError as err:
            return self._profile_error("profile_write_error", str(err))
        except OSError:
            return self._profile_error("profile_write_error", "profile_storage_error")

    # Programy czasowe w profilu: ten sam formularz co w menu „Programy czasowe”,
    # ale zmiana trafia tylko do profilu, bez wysyłania do sterownika.
    async def async_step_profile_schedules(self, user_input=None):
        """Wybór obiegu, którego programy są zapisane w profilu."""
        self._profile_schedule_index = None
        schedules = decode_schedules(self._profile["params"])
        if not schedules:
            return await self.async_step_profile_menu()
        if len(schedules) == 1:
            return await self._profile_open_schedule_circuit(next(iter(schedules)))
        self._profile_schedule_circuit = None
        return self.async_show_menu(step_id="profile_schedules",
            menu_options=[f"profile_schedule_{circuit}" for circuit in schedules] + ["profile_menu"],
            description_placeholders={**self._schedule_circuit_summaries(self._profile["params"]),
                                      "notice": self._profile_take_notice(),
                                      "name": _safe_text(self._profile["_meta"]["name"])})

    async def _profile_open_schedule_circuit(self, circuit):
        self._profile_schedule_circuit = circuit
        return await self.async_step_profile_schedule_programs()

    async def async_step_profile_schedule_programs(self, user_input=None):
        """P1–P4 wybranego obiegu z podglądem każdego programu."""
        self._profile_schedule_index = None
        schedules = decode_schedules(self._profile["params"])
        circuit = getattr(self, "_profile_schedule_circuit", None)
        if circuit not in schedules:
            return await self.async_step_profile_schedules()
        placeholders = {"notice": self._profile_take_notice(),
                        "name": _safe_text(self._profile["_meta"]["name"]),
                        "circuit": self._schedule_circuit_label(circuit),
                        "control": self._schedule_control(circuit, self._profile["params"])[1],
                        "mode_warning": self._schedule_mode_warning(
                            circuit, self._profile["params"], profile=True,
                            dev_type=self._profile["_meta"].get("devType"),
                        ),
                        "days_warning": self._schedule_days_warning(
                            circuit, self._profile["params"], schedules[circuit])}
        for index, program in enumerate(schedules[circuit]):
            placeholders[f"p{index + 1}"] = self._schedule_program_summary(program)
        back = "profile_menu" if len(schedules) == 1 else "profile_schedules"
        return self.async_show_menu(step_id="profile_schedule_programs",
            menu_options=[f"profile_schedule_p{index + 1}" for index in range(PROGRAM_COUNT)] + [back],
            description_placeholders=placeholders)

    async def _profile_open_schedule_program(self, index):
        self._profile_schedule_index = index
        return await self.async_step_profile_schedule_edit()

    async def async_step_profile_schedule_edit(self, user_input=None):
        """Edytuje dni i przedziały jednego programu i zapisuje je w profilu."""
        circuit = getattr(self, "_profile_schedule_circuit", None)
        index = getattr(self, "_profile_schedule_index", None)
        fields = get_schedule_fields(self._profile["params"], circuit) if circuit else None
        if fields is None or index is None:
            return await self.async_step_profile_schedules()
        original = fields.program(index)
        errors = {}
        range_placeholders = {}
        if user_input is not None:
            days = user_input.get("days", [])
            try:
                slots = ranges_to_slots(user_input.get("ranges", []))
            except ValueError as err:
                errors["ranges"] = str(err)
                range_placeholders = schedule_range_placeholders(err)
            else:
                program = {"days": [day in days for day in SCHEDULE_DAYS], "slots": slots}
                if program == original:
                    self._profile_set_notice("info", "profile_no_changes")
                    return await self.async_step_profile_schedule_programs()
                changed = fields.with_program(index, program)
                updated = deepcopy(self._profile)
                updated["params"][fields.days_key] = changed.days
                updated["params"][fields.hours_key] = changed.hours
                try:
                    await self._profile_store().update(self._profile_id, updated, self._profile)
                except ValueError as err:
                    return self._profile_error("profile_write_error", str(err))
                except OSError:
                    return self._profile_error("profile_write_error", "profile_storage_error")
                self._profile = (await self._profile_store().list())[self._profile_id]
                text = translate(self.hass, "common.profile_notice_schedule_saved",
                                 circuit=self._schedule_circuit_label(circuit),
                                 program=self._schedule_program_label(index))
                self._profile_notice = ('<ha-alert alert-type="success">' + escape(text)
                    + self._schedule_merged_notice(user_input.get("ranges", []), slots)
                    + "</ha-alert>\n\n")
                return await self.async_step_profile_schedule_programs()
        suggested = user_input if user_input is not None else {
            "days": [day for day, enabled in zip(SCHEDULE_DAYS, original["days"]) if enabled],
            "ranges": slots_to_ranges(original["slots"])}
        hint = self._schedule_hint(circuit, self._profile["params"])
        return self.async_show_form(step_id="profile_schedule_edit", errors=errors,
            data_schema=self.add_suggested_values_to_schema(self._schedule_edit_schema(), suggested),
            description_placeholders={"circuit": self._schedule_circuit_label(circuit),
                                      "program": self._schedule_program_label(index),
                                      "name": _safe_text(self._profile["_meta"]["name"]),
                                      "hint": "\n\n" + hint if hint else "",
                                      **range_placeholders},
            last_step=True)

    async def _profile_update_target(self, profile_id):
        profiles = await self._profile_store().list()
        if profile_id not in profiles:
            return await self.async_step_profile_menu()
        if client := self._profile_other_model(profiles[profile_id]):
            # Menu ukrywa aktualizację takiego profilu; ramka chroni przed starym ekranem.
            self._profile_set_notice("warning", "profile_notice_update_other_model",
                                     name=_title_name(profiles[profile_id]),
                                     **self._profile_model_placeholders(client, profiles[profile_id]))
            return await self.async_step_profile_menu()
        self._profile_target_id = profile_id
        self._profile_target = profiles[profile_id]
        self._profile_write_checked = None
        return await self.async_step_profile_write_select()

    @staticmethod
    def _profile_merge(original, selected, removed=()):
        """Zmienia wybrane klucze, zachowując pozostałe i usuwając ich stare aliasy."""
        def same(previous, key):
            if previous in parameter_candidates(key) or key in parameter_candidates(previous):
                return True
            # Program czasowy zastępuje wszystkie pola tego obiegu, także starsze nazwy.
            fields = schedule_field(previous), schedule_field(key)
            return None not in fields and fields[0][0] == fields[1][0]

        merged = deepcopy(original)
        for key in removed:
            for previous in tuple(merged):
                if same(previous, key):
                    merged.pop(previous)
        for key, value in selected.items():
            for previous in tuple(merged):
                if same(previous, key):
                    merged.pop(previous)
            merged[key] = value
        return merged

    @staticmethod
    def _profile_conflicting_pairs(catalog, params):
        """Pary min./maks., w których minimum jest wyższe od maksimum."""
        from .number import MIN_MAX_PAIRS
        return [(low, high) for low, high in MIN_MAX_PAIRS
                if low in catalog and high in catalog and low in params and high in params
                and catalog[low].decode(params[low]) > catalog[high].decode(params[high])]

    def _profile_validate_pairs(self, catalog, params):
        """Zgłasza pierwszą sprzeczną parę, podając w komunikacie nazwy i wartości."""
        for low, high in self._profile_conflicting_pairs(catalog, params):
            client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
            if client is None:
                raise ValueError("profile_invalid_pair")
            self._profile_pair_text = translate(
                self.hass, "common.profile_invalid_pair_detail",
                low=catalog[low].name(client), low_value=catalog[low].display(client, params[low]),
                high=catalog[high].name(client), high_value=catalog[high].display(client, params[high]))
            raise ValueError("profile_invalid_pair_named")

    async def async_step_profile_write_select(self, user_input=None):
        errors = {}
        try:
            client = self._profile_client()
            mode = self._profile_write_mode
            new = mode == "new"
            catalog, params, skipped = prepare_profile(client, self._profile_source, other_model=new)
            if new:
                baseline = None
                changes = params
            else:
                _, baseline, _ = prepare_profile(client, self._profile_target)
                changes = changed_parameters(catalog, params, baseline)
                if not changes:
                    self._profile_message += self._profile_notes(skipped, self._profile_source["params"])
                    return await self.async_step_profile_write_unchanged()
                params = changes
            checked = self._profile_write_checked
            if checked is None:
                # Przy aktualizacji nowe pozycje trzeba zaznaczyć ręcznie.
                checked = [key for key in changes if baseline is None or key in baseline]
            if user_input is not None:
                user_input = dict(user_input)
                names = {field: user_input.pop(field) for field in ("name", "description")
                         if field in user_input}
                if new:
                    # Przed sprawdzeniem nastaw, aby błąd nie kasował wpisanego tekstu.
                    self._profile_name_values = {"name": names.get("name", ""),
                                                 "description": names.get("description", "")}
                selected = self._profile_selected_fields(user_input)
                if any(key not in params for key in selected):
                    raise ValueError("profile_changed")
                checked = selected
                self._profile_write_checked = checked
                if not checked:
                    raise ValueError("profile_no_selection")
                self._profile_write_selected = {key: params[key] for key in checked}
                self._profile_write_catalog = catalog
                self._profile_write_baseline = baseline
                candidate = self._profile_write_selected if baseline is None else self._profile_merge(
                    self._profile_target["params"], self._profile_write_selected)
                _, valid, _ = prepare_profile(client,
                    {**self._profile_source, "params": candidate}, other_model=new)
                self._profile_validate_pairs(catalog, valid)
                if new:
                    # Nowy profil niczego nie nadpisuje: zapis bez osobnego potwierdzenia.
                    await self._profile_set_name(names)
                    return await self.async_step_profile_write_commit()
                return await self.async_step_profile_write_confirm()
            self._profile_write_checked = checked
            schema, placeholders = self._profile_preview_schema(
                client, catalog, params, checked, baseline=baseline,
                comparison="new" if baseline is None else self._profile_source_kind)
            if new:
                schema = vol.Schema({**self._profile_fields(self._profile_name_values), **schema.schema})
                # Wspólny formularz ma etykiety tylko w symbolach zastępczych, jak pola nastaw.
                placeholders["label_name"] = translate(self.hass, "common.profile_label_name")
                placeholders["label_description"] = translate(self.hass, "common.profile_label_description")
            return self._show_profile_settings("write", schema, {
                    **placeholders, "skipped": self._profile_message + self._profile_notes(skipped, self._profile_source["params"]),
                    "form_title": translate(self.hass, "common.profile_select_" + ("new" if new else "update")),
                    "profile": "" if new else _title_name(self._profile_target)}, errors,
                description=None if new else "update")
        except ValueError as err:
            if user_input is not None:
                result = await self.async_step_profile_write_select()
                result["errors"] = {"base": str(err)}
                return result
            return self._profile_error("profile_write_error", str(err))

    async def async_step_profile_write_confirm(self, user_input=None):
        try:
            client = self._profile_client()
        except ValueError as err:
            return self._profile_error("profile_write_error", str(err))
        edit = self._profile_write_mode == "edit"
        added = self._profile_edit_added if edit else set()
        removed = self._profile_removed if edit else {}
        selected = {key: raw for key, raw in self._profile_write_selected.items() if key not in added}
        new = {key: raw for key, raw in self._profile_write_selected.items() if key in added}
        catalog = self._profile_write_catalog
        profile = self._profile_target
        # Ostrzeżenie o innym modelu na górze, jak w formularzu wyboru nastaw.
        tables = self._profile_model_note(client, profile) + self._profile_name_heading(profile)
        tables += self._profile_confirmation_section(client, catalog, selected, "profile_settings_to_update",
                                                     baseline=self._profile_write_baseline,
                                                     previous_key="profile_table_profile")
        tables += self._profile_confirmation_section(client, catalog, new, "profile_added_settings")
        tables += self._profile_confirmation_section(client, catalog, removed, "profile_removed_settings")
        return self.async_show_menu(
            step_id="profile_edit_confirm" if edit else "profile_update_confirm",
            menu_options=["profile_write_commit", "profile_write_back", "profile_write_cancel"],
            description_placeholders={"changes": tables})

    async def async_step_profile_update_confirm(self, user_input=None):
        return await self.async_step_profile_write_confirm()

    async def async_step_profile_edit_confirm(self, user_input=None):
        return await self.async_step_profile_write_confirm()

    async def async_step_profile_write_back(self, user_input=None):
        if self._profile_write_mode == "edit":
            return await self.async_step_profile_edit_settings()
        return await self.async_step_profile_write_select()

    async def async_step_profile_write_cancel(self, user_input=None):
        self._profile_write_selected = {}
        self._profile_removed = {}
        self._profile_edit_active = False
        if self._profile_write_mode == "edit" or (
                self._profile_write_mode == "update" and getattr(self, "_profile_update_from_menu", False)):
            self._profile_id = self._profile_target_id
            return await self.async_step_profile_menu()
        return await self.async_step_profiles()

    async def async_step_profile_write_unchanged(self, user_input=None):
        """Brak różnic: niebieska ramka w menu profilu zamiast osobnego okna."""
        kind = self._profile_source_kind
        message = "profile_matches_" + kind if kind in ("controller", "file") else "profile_no_changes"
        if self._profile_message:
            message = "profile_no_changes"
        self._profile_set_notice("info", message, details=self._profile_message)
        if self._profile_write_mode == "new":
            return await self.async_step_profiles()
        self._profile_id = self._profile_target_id
        return await self.async_step_profile_menu()

    async def async_step_profile_write_error(self, user_input=None):
        return await self.async_step_profiles()

    async def async_step_profile_write_commit(self, user_input=None):
        try:
            client = self._profile_client()
            selected = self._profile_write_selected
            removed = self._profile_removed if self._profile_write_mode == "edit" else {}
            if not selected and not removed:
                raise ValueError("profile_no_selection")
            # Profil z innego modelu można zapisać jako nowy i edytować;
            # aktualizacja z bieżącego sterownika pozostaje zablokowana.
            other_model = self._profile_write_mode != "update"
            catalog, valid, skipped = prepare_profile(client,
                {**self._profile_source, "params": selected}, other_model=other_model)
            if skipped or set(valid) != set(selected):
                raise ValueError("profile_changed")
            if self._profile_write_mode == "new":
                name = self._profile_source["_meta"]["name"]
                # Nazwa mogła zostać zajęta w innym oknie po jej wpisaniu.
                if await self._profile_name_exists(name):
                    raise ValueError("profile_name_exists")
                record = deepcopy(self._profile_source)
                record["params"] = valid
                record["_meta"]["date"] = datetime.now(timezone.utc).isoformat()
                self._profile_validate_pairs(catalog, valid)
                self._profile_id = await self._profile_store().add(record)
            else:
                record = deepcopy(self._profile_target)
                if any(key not in self._profile_write_baseline for key in removed):
                    raise ValueError("profile_changed")
                record["params"] = self._profile_merge(record["params"], valid, removed)
                if not record["params"]:
                    raise ValueError("profile_empty")
                _, final_valid, _ = prepare_profile(client, record, other_model=other_model)
                self._profile_validate_pairs(catalog, final_valid)
                await self._profile_store().update(
                    self._profile_target_id, record, self._profile_target)
                self._profile_id = self._profile_target_id
            self._profile = (await self._profile_store().list())[self._profile_id]
            if self._profile_download_remove is not None:
                self._profile_download_remove()
                self._profile_download_remove = None
            mode = self._profile_write_mode
            if mode == "new":
                self._profile_set_notice("success", "profile_notice_imported"
                                         if self._profile_source_kind == "file" else "profile_notice_created")
            elif mode == "edit":
                added = len(self._profile_edit_added & set(valid))
                parts = [translate(self.hass, f"common.profile_edit_{kind}", count=count) for kind, count in (
                    ("changed", len(valid) - added), ("added", added), ("removed", len(removed))) if count]
                self._profile_set_notice("success", "profile_notice_edit", summary=", ".join(parts))
            else:
                self._profile_set_notice("success", f"profile_notice_{mode}", count=len(valid))
            return await self.async_step_profile_menu()
        except ValueError as err:
            return self._profile_error("profile_write_error", str(err))
        except OSError:
            return self._profile_error("profile_write_error", "profile_storage_error")

    async def async_step_profile_load(self, user_input=None):
        self._profile_checked = None
        self._profile_limit_request = None
        return await self.async_step_profile_preview()

    def _profile_groups(self, catalog, params):
        """Grupuje i sortuje nastawy tak samo w wyborze, edycji i podsumowaniu."""
        groups = {}
        for key in params:
            setting = catalog[key]
            location = entity_location(setting.platform, setting.suffix)
            if location is not None:
                page, _, _, order = location
                groups.setdefault(page, []).append((order, key))
        for page in PAGE_ORDER:
            entries = sorted(groups.get(page, []))
            if not entries:
                continue
            title_page = page
            if page == PAGE_DHW_BUFFER and BUFFER_CONTROL_KEYS.isdisjoint(params):
                title_page = "dhw"
            yield page, profile_page_title(self.hass, title_page), [key for _, key in entries]
        schedules = sorted((key for key in params if catalog[key].platform == "schedule"),
                           key=lambda key: SCHEDULE_CIRCUITS.index(catalog[key].meta["circuit"]))
        if schedules:
            yield "schedules", profile_page_title(self.hass, "schedules"), schedules

    @staticmethod
    def _profile_setting_name(client, setting, page):
        if setting.platform == "schedule":
            return setting.circuit_name(client)
        name = setting.name(client)
        return re.sub(r"^(?:CO|CH)[123]\s+", "", name) if page.startswith("ch") else name

    def _profile_preview_schema(self, client, catalog, params, checked,
                                *, baseline=None, comparison="send", editable=False,
                                values=None, added=()):
        """Buduje pojedyncze pola z opisami w kolejności wyboru encji."""
        schema, placeholders, fields = {}, {}, {}
        for page, title, keys in self._profile_groups(catalog, params):
            fields[page] = {}
            page_schema = {}
            placeholders[f"group_{page}"] = title
            for key in keys:
                setting = catalog[key]
                field = setting.suffix
                if editable and setting.platform == "schedule":
                    continue
                fields[page][field] = key
                placeholders[f"label_{field}"] = self._profile_setting_name(client, setting, page)
                previous = profile_value(
                    client.data if comparison == "send" else (baseline or {}), key)
                if setting.platform == "schedule":
                    # Nowy profil: źródło wartości jak w edycji („Sterownik: …”).
                    placeholders[f"value_{field}"] = (
                        self._profile_edit_value(client, setting, None, params[key])
                        if comparison == "new" else self._profile_schedule_value(
                            client, setting, params[key], previous, comparison))
                    page_schema[vol.Optional(field, default=key in checked)] = bool
                    continue
                if editable:
                    # Te same etykiety co w kroku wyboru nastaw.
                    value = translate(self.hass, "common.profile_table_controller" if key in added
                                      else "common.profile_table_profile",
                                      value="**" + _safe_text(setting.display(client, params[key])) + "**")
                    if setting.platform == "number":
                        low, high = (format(Decimal(str(setting.meta[bound])).normalize(), "f")
                                     for bound in ("min", "max"))
                        bounds = f"{low}–{high} {setting.meta.get('unit') or ''}".strip()
                        value += " · " + translate(self.hass, "common.profile_value_range",
                                                  value="**" + _safe_text(bounds) + "**")
                elif comparison == "new":
                    value = self._profile_edit_value(client, setting, None, params[key])
                else:
                    old = _safe_text(setting.display(client, previous) if previous is not None else
                                     translate(self.hass, "common.profile_value_new"))
                    incoming = _safe_text(setting.display(client, params[key]))
                    old, incoming = "**" + old + "**", "**" + incoming + "**"
                    if comparison == "send":
                        value = translate(self.hass, "common.profile_value_difference",
                                          current=old, profile=incoming)
                    else:
                        value = translate(self.hass, f"common.profile_compare_{comparison}",
                                          saved=old, incoming=incoming)
                placeholders[f"value_{field}"] = value
                if editable:
                    native = setting.decode(params[key])
                    default = float(native) if setting.platform == "number" else native
                    if values is not None:
                        default = values.get(page, {}).get(field, default)
                    if setting.platform == "number":
                        config = NumberSelectorConfig(
                            min=setting.meta["min"], max=setting.meta["max"],
                            step=setting.meta["step"], mode=NumberSelectorMode.BOX)
                        if setting.meta.get("unit"):
                            config["unit_of_measurement"] = setting.meta["unit"]
                        selector = NumberSelector(config)
                    else:
                        selector = SelectSelector(SelectSelectorConfig(
                            options=[{"value": option, "label": setting.display(client, raw)}
                                     for option, raw in setting.meta["modes"].items()],
                            mode=SelectSelectorMode.DROPDOWN))
                    page_schema[vol.Optional(field, default=default)] = selector
                else:
                    page_schema[vol.Optional(field, default=key in checked)] = bool
            if not page_schema:
                del fields[page]
                continue
            schema[vol.Required(page)] = section(vol.Schema(page_schema), {"collapsed": True})
        self._profile_fields_by_page = fields
        return vol.Schema(schema), placeholders

    def _profile_schedule_value(self, client, setting, raw, previous, comparison):
        """Opis programu czasowego: osobny blok dla każdego zmienionego programu."""
        incoming = setting.programs(client, raw, capitalize=False)

        def bold(text):
            return "**" + _safe_text(text) + "**"

        if comparison == "new":
            if len({summary for _, summary in incoming}) == 1:
                summary = incoming[0][1]
                return summary[:1].upper() + summary[1:]
            # Kropki jak przy programach w oknach porównania.
            return "<br>".join("• " + _safe_text(label) + ": " + bold(summary) for label, summary in incoming)

        try:
            current = (setting.programs(client, previous, capitalize=False)
                       if previous is not None else None)
        except ValueError:
            current = None
        missing = translate(self.hass, "common.profile_value_new")
        changes = [(label, current[index][1] if current is not None else missing, summary)
                   for index, (label, summary) in enumerate(incoming)
                   if current is None or current[index][1] != summary]
        if not changes:
            return ""

        # Nazwy i kolejność stron („Profil”, „Sterownik”, „Plik”) z szablonu porównania.
        if comparison == "send":
            template = translate(self.hass, "common.profile_value_difference", current="\0", profile="\1")
        else:
            template = translate(self.hass, f"common.profile_compare_{comparison}", saved="\0", incoming="\1")
        first, second = sorted(("\0", "\1"), key=template.index)
        start, end = template.index(first), template.index(second)
        names = {first: template[:start].strip(" ·"), second: template[start + 1:end].strip(" ·")}
        sides = [(names[marker], 1 if marker == "\0" else 2) for marker in (first, second)]

        # Każdy zmieniony program ma własny blok: nazwa, a pod nią obie wartości.
        return "<br><br>".join(
            "<br>".join(["• " + _safe_text(change[0])] +
                        [name + " " + bold(change[slot]) for name, slot in sides])
            for change in changes)

    def _show_profile_settings(self, operation, schema, placeholders, errors=None, description=None):
        """Wyświetla wspólne pola wyboru lub edycji nastaw."""
        self._profile_settings_operation = operation
        # Ostrzeżenie o innym modelu stoi nad opisem, na samej górze okna.
        model = placeholders.pop("model", "") + placeholders.get("skipped", "")
        # Nowy profil nie ma jeszcze nazwy, więc tytuł jest wtedy bez niej.
        heading = placeholders["form_title"] + (" · " + placeholders["profile"]
                                                if placeholders.get("profile") else "")
        placeholders = {**placeholders, "form_heading": heading,
                        "pair": getattr(self, "_profile_pair_text", ""),
                        "form_description": model + translate(
            self.hass, f"common.profile_{description or operation}_description", **placeholders)}
        return self.async_show_form(step_id="profile_settings", data_schema=schema,
            errors=errors or {}, description_placeholders=placeholders)

    async def async_step_profile_settings(self, user_input=None):
        """Kieruje zapis wspólnego formularza do właściwej operacji."""
        handler = {
            "send": self.async_step_profile_preview,
            "write": self.async_step_profile_write_select,
            "edit": self.async_step_profile_edit_values,
            "edit_select": self.async_step_profile_edit_settings,
        }.get(getattr(self, "_profile_settings_operation", None))
        if handler is None:
            return await self.async_step_profiles()
        return await handler(user_input)

    def _profile_edit_offer(self, client):
        """Nastawy profilu oraz te, które można dodać z wartościami sterownika.

        Do profilu z innego modelu nie dodajemy nastaw obecnego sterownika.
        """
        catalog, params, skipped = prepare_profile(client, self._profile_target, other_model=True)
        available = {}
        if not is_other_model(client, self._profile_target):
            exported, _ = export_parameters(client)
            # Programy czasowe sterownika mają osobne pola dni i godzin; katalog łączy je w jeden klucz.
            _, current, _ = prepare_profile(client, create_profile(client, "", exported))
            available = {key: raw for key, raw in current.items() if key not in params}
        return catalog, params, skipped, available

    def _profile_edit_value(self, client, setting, saved, current):
        """Druga linia pozycji: wartość z profilu albo, dla nowej nastawy, ze sterownika."""
        source, raw = ("profile_table_profile", saved) if saved is not None else (
            "profile_table_controller", current)
        if setting.platform == "schedule":
            label = translate(self.hass, "common." + source, value="").strip()
            incoming = setting.programs(client, raw, capitalize=False)
            if len({summary for _, summary in incoming}) == 1:
                # Po etykiecie mała litera, jak w porównaniach („Sterownik: **brak ustawień**”).
                return label + " **" + _safe_text(incoming[0][1]) + "**"
            return label + "<br>" + self._profile_schedule_value(client, setting, raw, None, "new")
        return translate(self.hass, "common." + source,
                         value="**" + _safe_text(setting.display(client, raw)) + "**")

    async def async_step_profile_edit_settings(self, user_input=None):
        """Edycja, krok 1: zaznaczone nastawy są w profilu.

        Odznaczenie usuwa nastawę z profilu, zaznaczenie nowej dodaje ją z wartością sterownika.
        """
        try:
            client = self._profile_client()
            if not getattr(self, "_profile_edit_active", False):
                stored = await self._profile_store().list()
                if self._profile_id not in stored:
                    raise ValueError("profile_required")
                self._profile_target_id = self._profile_id
                self._profile_target = stored[self._profile_id]
                self._profile_write_mode = "edit"
                self._profile_source_kind = "edit"
                self._profile_source = deepcopy(self._profile_target)
                self._profile_edit_checked = None
                self._profile_edit_input = None
                self._profile_edit_added = set()
                self._profile_removed = {}
                self._profile_write_selected = {}
                self._profile_message = ""
                self._profile_edit_active = True
            catalog, params, skipped, available = self._profile_edit_offer(client)
            if not params:
                raise ValueError("profile_empty")
            if user_input is not None:
                selected = set(self._profile_selected_fields(user_input))
                # Sekcja bez danych zachowuje wcześniejszy wybór, a nie usuwa nastaw.
                for page, fields in self._profile_fields_by_page.items():
                    if page not in user_input:
                        selected.update(key for key in fields.values() if key in self._profile_edit_checked)
                if any(key not in params and key not in available for key in selected):
                    raise ValueError("profile_changed")
                removed = {key: raw for key, raw in params.items() if key not in selected}
                if not selected and not self._profile_merge(self._profile_target["params"], {}, removed):
                    raise ValueError("profile_no_selection")
                self._profile_edit_checked = selected
                return await self.async_step_profile_edit_values()

            if self._profile_edit_checked is None:
                self._profile_edit_checked = set(params)
            offered = {**params, **available}
            schema, placeholders, fields = {}, {}, {}
            for page, title, keys in self._profile_groups(catalog, offered):
                placeholders["group_" + page] = title
                fields[page] = {}
                page_schema = {}
                for key in keys:
                    setting = catalog[key]
                    fields[page][setting.suffix] = key
                    placeholders["label_" + setting.suffix] = self._profile_setting_name(client, setting, page)
                    placeholders["value_" + setting.suffix] = self._profile_edit_value(
                        client, setting, params.get(key), available.get(key))
                    page_schema[vol.Optional(setting.suffix, default=key in self._profile_edit_checked)] = bool
                schema[vol.Required(page)] = section(vol.Schema(page_schema), {"collapsed": True})
            self._profile_fields_by_page = fields
            return self._show_profile_settings("edit_select", vol.Schema(schema), {**placeholders,
                    "form_title": translate(self.hass, "common.profile_edit_title"),
                    "profile": _title_name(self._profile_target),
                    "model": self._profile_model_note(client, self._profile_target),
                    "skipped": self._profile_notes(skipped, self._profile_target["params"])})
        except (ValueError, TypeError, KeyError) as err:
            reason = str(err)
            if reason not in {"profile_offline", "profile_required", "profile_empty",
                              "profile_changed", "profile_no_selection", "invalid_value",
                              "profile_model_mismatch"}:
                reason = "invalid_value"
            if user_input is not None:
                result = await self.async_step_profile_edit_settings()
                result["errors"] = {"base": reason}
                return result
            return self._profile_error("profile_write_error", reason)

    async def async_step_profile_edit_values(self, user_input=None):
        """Edycja, krok 2: wartości zaznaczonych nastaw; nowe mają wartości ze sterownika."""
        try:
            client = self._profile_client()
            catalog, params, skipped, available = self._profile_edit_offer(client)
            keys = [key for key in {**params, **available} if key in (self._profile_edit_checked or ())]
            if any(key not in params and key not in available for key in keys):
                raise ValueError("profile_changed")
            added = {key for key in keys if key not in params}
            values = {key: params[key] if key in params else available[key] for key in keys}
            editable = any(catalog[key].platform != "schedule" for key in keys)
            if user_input is None and not editable:
                # Same programy czasowe albo same usunięcia: nie ma czego wpisywać.
                self._profile_fields_by_page = {}
                user_input = {}
            if user_input is not None:
                if editable:
                    self._profile_edit_input = user_input
                candidate = dict(values)
                for page, fields in user_input.items():
                    offered = getattr(self, "_profile_fields_by_page", {}).get(page, {})
                    if not offered or not isinstance(fields, dict):
                        raise ValueError("profile_changed")
                    for field, value in fields.items():
                        if field not in offered or offered[field] not in values:
                            raise ValueError("profile_changed")
                        key = offered[field]
                        setting = catalog[key]
                        if setting.platform == "number":
                            if isinstance(value, bool):
                                raise ValueError("invalid_value")
                            native = Decimal(str(value))
                            if not native.is_finite():
                                raise ValueError("invalid_value")
                        else:
                            if not isinstance(value, str) or value not in setting.meta["modes"]:
                                raise ValueError("invalid_value")
                            native = value
                        raw = setting.encode(native)
                        setting.validate(raw)
                        if setting.platform == "number" and native != setting.decode(values[key]):
                            steps = (native - Decimal(str(setting.meta["min"]))) / Decimal(
                                str(setting.meta["step"]))
                            if steps != steps.to_integral_value():
                                raise ValueError("invalid_value")
                        candidate[key] = raw
                self._profile_validate_pairs(catalog, candidate)
                changes = changed_parameters(
                    catalog, {key: raw for key, raw in candidate.items() if key not in added}, params)
                new = {key: candidate[key] for key in keys if key in added}
                removed = {key: raw for key, raw in params.items() if key not in values}
                if not changes and not new and not removed:
                    return await self.async_step_profile_write_unchanged()
                self._profile_write_catalog = catalog
                self._profile_write_baseline = params
                self._profile_write_selected = {**changes, **new}
                self._profile_edit_added = set(new)
                self._profile_removed = removed
                self._profile_message = self._profile_notes(skipped, self._profile_target["params"])
                return await self.async_step_profile_write_confirm()
            schema, placeholders = self._profile_preview_schema(
                client, catalog, values, [], comparison="new", editable=True,
                values=self._profile_edit_input, added=added)
            schedules_note = ""
            if any(catalog[key].platform == "schedule" for key in values):
                schedules_note = "\n\n" + translate(self.hass, "common.profile_schedules_not_editable")
            return self._show_profile_settings("edit", schema, {**placeholders,
                    "form_title": translate(self.hass, "common.profile_edit_title"),
                    "profile": _title_name(self._profile_target),
                    "model": self._profile_model_note(client, self._profile_target),
                    "schedules": schedules_note,
                    "skipped": self._profile_notes(skipped, self._profile_target["params"])})
        except (ValueError, DecimalException, TypeError, KeyError) as err:
            reason = str(err)
            if reason not in {"profile_offline", "profile_required", "profile_empty",
                              "profile_changed", "profile_invalid_pair", "profile_invalid_pair_named",
                              "out_of_range",
                              "profile_model_mismatch"}:
                reason = "invalid_value"
            if user_input:
                result = await self.async_step_profile_edit_values()
                result["errors"] = {"base": reason}
                return result
            return self._profile_error("profile_write_error", reason)

    def _profile_confirmation_section(self, client, catalog, params, title_key, *, baseline=None,
                                      previous_key="profile_table_controller"):
        """Grupuje nastawy pod wspólnym nagłówkiem z licznikiem."""
        if not params:
            return ""
        title = escape(translate(self.hass, "common." + title_key))
        return ("<p>" + title + f" ({len(params)})</p>" +
                self._profile_tables(client, catalog, params, baseline=baseline, previous_key=previous_key))

    def _profile_tables(self, client, catalog, params, *, baseline=None, previous_key="profile_table_controller"):
        """Pokazuje pełne nazwy i wartości docelowe w grupach formularza.

        Z baseline pod nową wartością pojawia się drobna linia z dotychczasową.
        """
        def text(setting, raw):
            if setting.platform == "switch":
                return translate(self.hass, "common.profile_table_" + setting.decode(raw))
            return setting.display(client, raw)

        def cell(value, previous):
            if baseline is None:
                return escape(value)
            if previous is None:
                previous = translate(self.hass, "common.profile_value_new")
            return ("<b>" + escape(value) + "</b><br><small>" +
                    escape(translate(self.hass, "common." + previous_key, value=previous)) + "</small>")

        tables = []
        for page, title, keys in self._profile_groups(catalog, params):
            header = [translate(self.hass, "common." + key)
                      for key in ("profile_table_setting", "profile_table_value")]
            rows = []
            for key in keys:
                setting = catalog[key]
                name = self._profile_setting_name(client, setting, page)
                if setting.platform == "schedule":
                    programs = setting.programs(client, params[key])
                    try:
                        previous = profile_value(baseline, key) if baseline is not None else None
                        compared = setting.programs(client, previous) if previous is not None else None
                    except ValueError:
                        compared = None
                    if compared is not None:
                        # Przy aktualizacji i wysyłaniu pokazujemy tylko zmieniane programy.
                        programs = [program for program, old in zip(programs, compared) if program != old]
                    old = dict(compared) if compared is not None else {}
                    # Jeden wiersz, gdy wszystkie programy 1–4 mają ten sam opis.
                    if len(programs) == PROGRAM_COUNT and len({summary for _, summary in programs}) == 1:
                        same = len(set(old.values())) == 1
                        entries = [(name, programs[0][1], next(iter(old.values())) if same else None)]
                    else:
                        entries = [(name + " · " + label, summary, old.get(label)) for label, summary in programs]
                else:
                    try:
                        previous = profile_value(baseline, key) if baseline is not None else None
                        previous = text(setting, previous) if previous is not None else None
                    except ValueError:
                        previous = "?"
                    entries = [(name, text(setting, params[key]), previous)]
                for label, value, previous in entries:
                    content = [escape(label), cell(value, previous)]
                    rows.append("<tr>" + "".join("<td>" + cell + "</td>" for cell in content) + "</tr>")
            widths = ("60%", "40%")
            headings = "".join('<th width="' + width + '" align="left">' + escape(label) + "</th>"
                               for width, label in zip(widths, header))
            columns = "".join('<col width="' + width + '">' for width in widths)
            tables.append(
                "<details><summary>" + escape(title) + f" ({len(keys)})</summary>"
                '<div><table width="100%"><colgroup>' + columns + '</colgroup><thead><tr>' +
                headings + "</tr></thead><tbody>" +
                "".join(rows) + "</tbody></table></div></details>")
        # Pusta linia między grupami: zwinięte nagłówki łatwiej trafić palcem.
        return "<br>".join(tables)

    @staticmethod
    def _profile_name_heading(profile):
        return "<p><b>" + escape(_title_name(profile)) + "</b></p>"

    def _profile_selected_fields(self, user_input):
        """Odczytuje wyłącznie pola pokazane w poprzednim podglądzie."""
        selected = []
        for page, values in user_input.items():
            fields = getattr(self, "_profile_fields_by_page", {}).get(page)
            if fields is None or not isinstance(values, dict):
                raise ValueError("profile_changed")
            for field, value in values.items():
                if field not in fields or not isinstance(value, bool):
                    raise ValueError("profile_changed")
                if value:
                    selected.append(fields[field])
        return selected

    @staticmethod
    def _profile_readable(client, setting, key):
        """Sprawdza, czy znamy wartość sterownika; np. SKZP-02 wysyła pusty CH1Mode."""
        try:
            setting.decode(profile_value(client.data, key))
        except ValueError:
            return False
        return True

    async def async_step_profile_preview(self, user_input=None):
        """Pokazuje różnice i wysyła wyłącznie zaznaczone nastawy."""
        self._profile_limit_request = None
        errors = {}
        try:
            client = self._profile_client()
            catalog, params, skipped = prepare_profile(client, self._profile, other_model=True)
            if not params:
                raise ValueError("profile_comparison_unavailable")
            changes = changed_parameters(catalog, params, client.data)
            if not changes:
                self._profile_message = self._profile_notes(skipped, self._profile["params"])
                return await self.async_step_profile_unchanged()
        except ValueError as err:
            return self._show_profile_settings("send", vol.Schema({}), {
                "form_title": translate(self.hass, "common.profile_select_send"),
                "profile": _title_name(self._profile), "skipped": ""},
                {"base": str(err)})

        checked = getattr(self, "_profile_checked", None)
        if checked is None:
            # Nieczytelnej nastawy nie zaznaczamy: mogłoby to nadpisać tryb, którego nie widać.
            checked = [key for key in changes if self._profile_readable(client, catalog[key], key)]
        if user_input is not None:
            try:
                selected = self._profile_selected_fields(user_input)
                checked = [key for key in selected if key in params]
                if not selected:
                    raise ValueError("profile_no_selection")
                offered = getattr(self, "_profile_offered", {})
                if any(key not in offered or key not in params for key in selected):
                    raise ValueError("profile_changed")
                if (client.data.get("DevType") != self._profile_view_identity
                        or any(profile_value(client.data, key) != self._profile_view_values[key]
                               for key in selected)):
                    raise ValueError("profile_changed")
                self._profile_checked = checked
                self._profile_selected = {key: changes[key] for key in checked if key in changes}
                self._profile_limit_request = None
                if not self._profile_selected:
                    self._profile_message = self._profile_notes(skipped, self._profile["params"])
                    return await self.async_step_profile_unchanged()
                order_changes(client, catalog, self._profile_selected)
                self._profile_baseline = {
                    key: profile_value(client.data, key) for key in self._profile_selected
                }
                self._profile_identity = client.data.get("DevType")
                return await self.async_step_profile_confirm()
            except ValueError as err:
                errors["base"] = str(err)

        self._profile_checked = [key for key in checked if key in changes]
        self._profile_offered = changes
        self._profile_view_identity = client.data.get("DevType")
        self._profile_view_values = {key: profile_value(client.data, key) for key in params}
        schema, placeholders = self._profile_preview_schema(
            client, catalog, changes, self._profile_checked)
        return self._show_profile_settings("send", schema, {
                                      **placeholders, "model": self._profile_model_note(client, self._profile),
                                      "skipped": self._profile_notes(skipped, self._profile["params"]),
                                      "form_title": translate(self.hass, "common.profile_select_send"),
                                      "profile": _title_name(self._profile)},
                                      errors)

    async def async_step_profile_confirm(self, user_input=None):
        try:
            client = self._profile_client()
        except ValueError:
            return await self.async_step_profile_preview()
        catalog = setting_catalog(client)
        return self.async_show_menu(step_id="profile_confirm",
            menu_options=["profile_send", "profile_preview", "profile_menu"],
            description_placeholders={"changes": self._profile_model_note(
                client, self._profile, "profile_model_send_note")
                + self._profile_name_heading(self._profile)
                + self._profile_confirmation_section(
                client, catalog, self._profile_selected, "profile_settings_to_send",
                baseline=client.data)})

    async def async_step_profile_send(self, user_input=None):
        return await self._profile_start_send()

    async def _profile_start_send(self, approved_request=None):
        try:
            client = self._profile_client()
            if (client.data.get("DevType") != self._profile_identity
                    or any(profile_value(client.data, k) != v
                           for k, v in self._profile_baseline.items())):
                result = await self.async_step_profile_preview()
                if result["type"] == "form" and not result["errors"]:
                    result["errors"] = {"base": "profile_changed"}
                return result
            options = dict(self.config_entry.options)
            catalog = setting_catalog(client)
            exceeded = profile_boiler_limit(catalog, options, self._profile_selected)
            request = {"selected": dict(self._profile_selected), "baseline": dict(self._profile_baseline),
                       "identity": self._profile_identity, "limit": exceeded}
            # Ostrzeżenie o innym modelu jest na ekranie potwierdzenia, więc bez osobnej zgody.
            other_model = is_other_model(client, self._profile)
            if exceeded is not None and request != approved_request:
                self._profile_limit_request = request
                return await self.async_step_profile_temperature_limit()
        except ValueError:
            return await self.async_step_profile_preview()
        self._profile_limit_request = None
        self._profile_task = self.hass.async_create_task(apply_profile(
            client, options, self._profile, dict(self._profile_selected),
            boiler_limit_override=exceeded if approved_request is not None else None,
            other_model=other_model))
        return await self.async_step_profile_apply()

    async def async_step_profile_temperature_limit(self, user_input=None):
        request = getattr(self, "_profile_limit_request", None)
        if request is None:
            return await self.async_step_profile_preview()
        client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if client is None:
            return await self.async_step_profile_preview()
        setting = setting_catalog(client)["BoilerTempCmd"]
        raw, limit = request["limit"]
        return self.async_show_menu(step_id="profile_temperature_limit",
            # Kolejność i nazwy jak na ekranie potwierdzenia wysłania.
            menu_options=["profile_send_override", "profile_preview", "profile_menu"],
            description_placeholders={**ALERT_MARKUP, "value": setting.display(client, raw),
                "limit": setting.display(client, setting.encode(Decimal(limit)))})

    async def async_step_profile_send_override(self, user_input=None):
        request = getattr(self, "_profile_limit_request", None)
        self._profile_limit_request = None
        if request is None:
            return await self.async_step_profile_preview()
        return await self._profile_start_send(request)

    async def async_step_profile_unchanged(self, user_input=None):
        """Profil zgodny ze sterownikiem: nic nie wysyłamy, informacja w menu profilu."""
        self._profile_set_notice("info", "profile_notice_send_unchanged", details=self._profile_message)
        return await self.async_step_profile_menu()

    async def async_step_profile_apply(self, user_input=None):
        if not self._profile_task.done():
            return self.async_show_progress(step_id="profile_apply", progress_action="profile_apply",
                                             progress_task=self._profile_task)
        try:
            self._profile_result = self._profile_task.result()
        except asyncio.CancelledError:
            self._profile_result = {"saved": [], "failed": [],
                                    "remaining": list(self._profile_selected), "error": "profile_cancelled"}
        except Exception:
            client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
            connection = self.config_entry.data
            _LOGGER.exception("[SKZP Control] %s:%s — Unexpected error while sending profile settings.",
                              client.host if client else connection.get("host", "unknown"),
                              client.port if client else connection.get("port", "unknown"))
            self._profile_result = {"saved": [], "failed": [],
                                    "remaining": list(self._profile_selected), "error": "profile_send_failed"}
        return self.async_show_progress_done(next_step_id="profile_result")

    async def async_step_profile_result(self, user_input=None):
        """Pełny sukces kończy się ramką w menu; inny wynik pokazuje osobne okno."""
        if user_input is not None:
            self._profile_task = None
            return await self.async_step_profile_menu()
        result = self._profile_result
        total = sum(len(result[key]) for key in ("saved", "failed", "remaining"))
        if not result["error"] and len(result["saved"]) == total:
            self._profile_task = None
            self._profile_set_notice("success", "profile_notice_sent", count=total)
            return await self.async_step_profile_menu()
        client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        catalog = setting_catalog(client) if client else {}
        selected = getattr(self, "_profile_selected", None) or {}

        def label(item):
            if item not in catalog:
                return escape(item)
            text = catalog[item].name(client)
            try:
                if item in selected:
                    text += ": " + catalog[item].display(client, selected[item])
            except (ValueError, TypeError, KeyError):
                pass
            return escape(text)

        # Liczba nastaw i powód tworzą jedną ramkę, więc zdania nie mogą się powtarzać.
        if result["saved"]:
            kind, key = "warning", "profile_result_partial"
        elif not result["failed"]:
            kind, key = "error", "profile_result_not_sent"
        elif result["error"] == "profile_not_confirmed":
            kind, key = "error", None
        else:
            kind, key = "error", "profile_result_none"
        parts = []
        if key:
            parts.append(translate(self.hass, "common." + key, count=len(result["saved"]), total=total))
        if result["error"]:
            parts.append(translate(self.hass, "options.error." + result["error"]))
        message = escape(" ".join(parts))
        lines = [f'<ha-alert alert-type="{kind}">{message}</ha-alert>']
        sections = []
        # Do sprawdzenia są nastawy niepotwierdzone i niewysłane, więc te listy są rozwinięte.
        for key in ("failed", "remaining", "saved"):
            if not result[key]:
                continue
            title = escape(translate(self.hass, "common.profile_result_" + key))
            opened = "" if key == "saved" else " open"
            sections.append(f"<details{opened}><summary>" + title + f" ({len(result[key])})</summary><ul>" +
                            "".join("<li>" + label(item) + "</li>" for item in result[key]) + "</ul></details>")
        # Pusta linia między listami, jak w tabelach potwierdzenia.
        if sections:
            lines.append("<br>".join(sections))
        return self.async_show_form(step_id="profile_result", data_schema=vol.Schema({}),
            description_placeholders={"summary": "\n\n".join(lines), "profile": _title_name(
                getattr(self, "_profile", None) or {"_meta": {"name": ""}})})

    async def async_step_profile_export(self, user_input=None):
        if self._profile_download_remove is not None:
            self._profile_download_remove()
        profile = {**self._profile,
                   "params": order_profile_parameters(self._profile["params"])}
        self._profile_url, self._profile_download_remove = async_create_frame_download(
            self.hass, profile, profile=True)
        return await self.async_step_profile_download()

    async def async_step_profile_download(self, user_input=None):
        if user_input is not None:
            return await self.async_step_profile_menu()
        # HTML przekazujemy jako wartość, nie jako składnię tłumaczenia ICU.
        label = escape(translate(self.hass, "common.profile_download_label"))
        link = f'<a href="{escape(self._profile_url, quote=True)}" target="_blank">{label}</a>'
        return self.async_show_form(step_id="profile_download", data_schema=vol.Schema({}),
                                    description_placeholders={"download_link": link,
                                                              "profile": _title_name(self._profile)})

    async def async_step_profile_delete(self, user_input=None):
        return self.async_show_menu(step_id="profile_delete",
            menu_options=["profile_delete_confirm", "profile_menu"],
            description_placeholders={**ALERT_MARKUP, "name": _safe_text(self._profile["_meta"]["name"])})

    async def async_step_profile_delete_confirm(self, user_input=None):
        try:
            await self._profile_store().delete(self._profile_id)
        except OSError:
            return self.async_show_form(step_id="profile_delete_error",
                data_schema=vol.Schema({}), errors={"base": "profile_storage_error"},
                description_placeholders={"profile": _title_name(self._profile)})
        if self._profile_download_remove is not None:
            self._profile_download_remove()
            self._profile_download_remove = None
        self._profile_set_notice("success", "profile_notice_deleted", name=_title_name(self._profile))
        self._profile_id = None
        self._profile = None
        return await self.async_step_profile_manage()

    async def async_step_profile_delete_error(self, user_input=None):
        return await self.async_step_profile_menu()

    @callback
    def async_remove(self):
        """Kończy zapis przy zamknięciu formularza i unieważnia pobieranie."""
        if self._profile_task is not None and not self._profile_task.done():
            self._profile_task.cancel()
        if self._profile_download_remove is not None:
            self._profile_download_remove()
        super().async_remove()


def _profile_circuit_step(circuit):
    async def step(self, user_input=None):
        return await self._profile_open_schedule_circuit(circuit)

    step.__doc__ = f"Otwórz programy obiegu {circuit} w profilu."
    return step


def _profile_program_step(index):
    async def step(self, user_input=None):
        return await self._profile_open_schedule_program(index)

    step.__doc__ = f"Otwórz program P{index + 1} w profilu."
    return step


# Kroki menu HA muszą istnieć jako metody async_step_<opcja>.
for _circuit in SCHEDULE_CIRCUITS:
    setattr(ProfileFlowMixin, f"async_step_profile_schedule_{_circuit}", _profile_circuit_step(_circuit))
for _index in range(PROGRAM_COUNT):
    setattr(ProfileFlowMixin, f"async_step_profile_schedule_p{_index + 1}", _profile_program_step(_index))
