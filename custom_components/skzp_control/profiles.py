"""Walidacja, eksport i potwierdzany zapis profili nastaw."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, DecimalException
import json
import logging
from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.core import callback

from .const import (
    CONF_BOILER_TEMP_MAX, DEFAULT_BOILER_TEMP_MAX, DOMAIN, MIN_BOILER_TEMP_MAX,
    MAX_BOILER_TEMP_MAX,
)
from .device import SUPPORTED_DEVICE_MODELS, detect_device_model
from .parameter_resolver import (
    get_parameter_value, is_parameter_definition_supported, parameter_candidates,
    resolve_parameter_key, resolve_parameter_write_key, resolve_parameter_write_value,
)
from .schedule_write import ScheduleWriteError, async_write_schedule_fields
from .schedules import (
    PROGRAM_COUNT, SCHEDULE_CIRCUITS, ScheduleFields, expand_schedule_params,
    get_schedule_fields, parse_schedule_value, program_summary, schedule_field,
    schedule_profile_fields, schedule_profile_value,
)

MAX_PROFILE_BYTES = 65536
MAX_PROFILES = 50
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Setting:
    """Opis nastawy w jednostkach sterownika i interfejsu."""

    platform: str
    suffix: str
    meta: dict[str, Any]

    def decode(self, raw: Any) -> Decimal | str | ScheduleFields:
        if self.platform == "schedule":
            return parse_schedule_value(self.meta["key"], raw)
        if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
            raise ValueError("invalid_value")
        if self.platform == "number":
            try:
                value = Decimal(str(raw)) / Decimal(str(self.meta.get("divider", 1)))
            except (DecimalException, ValueError, ZeroDivisionError):
                raise ValueError("invalid_value") from None
            if not value.is_finite():
                raise ValueError("invalid_value")
            return value
        text = str(raw).strip()
        for option, wire in self.meta["modes"].items():
            if text.casefold() == wire.casefold():
                return option
        # Inny model zapisuje ten sam tryb tekstem albo liczbą (np. CH1Mode „Active” i C012 „1”).
        for modes in self.meta.get("alias_modes", ()):
            for option, wire in modes.items():
                if text.casefold() == wire.casefold() and option in self.meta["modes"]:
                    return option
        raise ValueError("invalid_value")

    def validate(self, raw: Any) -> Decimal | str | ScheduleFields:
        value = self.decode(raw)
        if self.platform == "number":
            low, high = (Decimal(str(self.meta[k])) for k in ("min", "max"))
            if not low <= value <= high:
                raise ValueError("out_of_range")
            # Odczyt może być dokładniejszy niż krok suwaka (np. pozostałe paliwo).
            divider = Decimal(str(self.meta.get("divider", 1)))
            if divider != 1 and value * divider != (value * divider).to_integral_value():
                raise ValueError("invalid_value")
            if divider == 1:
                precision = Decimal(str(self.meta["step"])).normalize().as_tuple().exponent
                quantum = Decimal(1).scaleb(precision)
                if value != value.quantize(quantum):
                    raise ValueError("invalid_value")
        return value

    def encode(self, value: Decimal | str | ScheduleFields) -> str:
        if self.platform == "schedule":
            return value.profile_value
        if self.platform != "number":
            return self.meta["modes"][value]
        raw = value * Decimal(str(self.meta.get("divider", 1)))
        return format(raw.normalize(), "f")

    def display(self, client, raw: Any, *, language=None) -> str:
        try:
            value = self.decode(raw)
        except ValueError:
            return "?"
        if self.platform == "schedule":
            return "; ".join(
                f"{label}: {summary}"
                for label, summary in self.programs(client, raw, language=language)
            )
        if self.platform == "number":
            unit = self.meta.get("unit") or ""
            return f"{format(value.normalize(), 'f')} {unit}".strip()
        if self.platform == "switch":
            return client.translate(f"common.profile_{value}", language=language)
        return client.translate(f"entity.select.{self.suffix}.state.{value}", language=language)

    def programs(self, client, raw: Any, *, language=None, capitalize=True) -> list[tuple[str, str]]:
        """Nazwy i opisy programów P1–P4 zapisanych w wartości nastawy."""
        fields = self.decode(raw)

        def text(name, **placeholders):
            return client.translate(f"common.{name}", language=language, **placeholders)

        return [(text("schedule_program", number=index + 1),
                 program_summary(fields.program(index), text, capitalize=capitalize))
                for index in range(PROGRAM_COUNT)]

    def circuit_name(self, client, *, language=None) -> str:
        return client.translate(f"common.schedule_circuit_{self.meta['circuit']}", language=language)

    def name(self, client, *, language=None) -> str:
        if self.platform == "schedule":
            return client.translate("common.profile_schedule_name", language=language,
                                    circuit=self.circuit_name(client, language=language))
        translation_key = self.meta.get("translation_key", self.suffix)
        return client.translate(f"entity.{self.platform}.{translation_key}.name", language=language)


def setting_catalog(client) -> dict[str, Setting]:
    """Korzysta z tych samych definicji i ograniczeń firmware co encje."""
    from .number import get_number_descriptions
    from .select import get_select_descriptions, SELECT_KEYS, _modes_for_value, _MODES_BY_KEY
    from .switch import get_switch_descriptions, SWITCH_KEYS

    data = client.data
    numbers = get_number_descriptions(client.model, data)
    result = {}
    for key, source in numbers.items():
        if not is_parameter_definition_supported(data, key, numbers):
            continue
        meta = dict(source)
        result[key] = Setting("number", meta["unique_suffix"], meta)
    for desc in get_select_descriptions(client.model, data):
        key = desc.data_key
        if is_parameter_definition_supported(data, key, SELECT_KEYS):
            modes = _modes_for_value(key, resolve_parameter_key(data, key),
                                     get_parameter_value(data, key), desc.modes)
            alias_modes = tuple(_MODES_BY_KEY[item] for item in parameter_candidates(key)
                                if item in _MODES_BY_KEY and _MODES_BY_KEY[item] is not modes)
            result[key] = Setting("select", desc.unique_suffix, {"modes": modes, "alias_modes": alias_modes})
    for desc in get_switch_descriptions(client.model, data):
        key = desc.data_key
        if is_parameter_definition_supported(data, key, SWITCH_KEYS):
            result[key] = Setting("switch", desc.unique_suffix,
                                  {"modes": {"on": desc.on_value, "off": desc.off_value}})
    for circuit in SCHEDULE_CIRCUITS:
        if fields := get_schedule_fields(data, circuit):
            result[fields.profile_key] = Setting(
                "schedule", f"schedule_{circuit}", {"circuit": circuit, "key": fields.profile_key})
    return result


def known_settings(client, keys) -> dict[str, Setting]:
    """Szuka definicji nastaw w innych modelach, aby pominięte parametry miały nazwy.

    Najpierw sprawdza model podłączonego sterownika, potem pozostałe obsługiwane modele.
    """
    from types import SimpleNamespace

    result = {}
    remaining = set(keys)
    models = [client.model, *(model for model in SUPPORTED_DEVICE_MODELS if model != client.model)]
    for model in models:
        if not remaining:
            break
        if model not in SUPPORTED_DEVICE_MODELS:
            continue
        probe = SimpleNamespace(model=model, data={**dict.fromkeys(remaining, "0"), "DevType": model})
        try:
            catalog = setting_catalog(probe)
        except (KeyError, TypeError, ValueError):
            continue
        for key in list(remaining):
            setting = next((catalog[item] for item in parameter_candidates(key) if item in catalog), None)
            if setting is not None and setting.platform != "schedule":
                result[key] = setting
                remaining.discard(key)
    return result


def profile_value(data, key: str) -> Any:
    """Odczytuje nastawę z ramki lub profilu, łącząc pola programu czasowego."""
    field = schedule_field(key)
    if field is None or field[1] != "pair":
        return get_parameter_value(data, key)
    if key in data:
        return data[key]
    days_key, hours_key = schedule_profile_fields(key)
    days, hours = data.get(days_key), data.get(hours_key)
    if not isinstance(days, str) or not isinstance(hours, str):
        return None
    return schedule_profile_value(days, hours)


def profile_storage_key(entry_id: str) -> str:
    """Nazwa pliku HA z profilami danego wpisu."""
    return f"{DOMAIN}.profiles.{entry_id}"


def is_schedule_setting(setting: Setting) -> bool:
    return setting.platform == "schedule"


def parse_profile(payload: str) -> dict:
    """Przyjmuje własny format lub eksport Timel, odrzucając wadliwy JSON."""
    if len(payload.encode("utf-8")) > MAX_PROFILE_BYTES:
        raise ValueError("invalid_profile")

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("invalid_profile")
            result[key] = value
        return result

    try:
        profile = json.loads(payload, object_pairs_hook=unique_pairs,
                             parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        meta, params = profile["_meta"], profile["params"]
        if not isinstance(meta, dict) or not isinstance(params, dict) or not 1 <= len(params) <= 256:
            raise ValueError
        if meta.get("format") not in (None, "skzp_control"):
            raise ValueError
        if meta.get("format") == "skzp_control" and meta.get("version") != 1:
            raise ValueError
        identity = meta.get("devType")
        if not isinstance(identity, str) or len(identity) > 120:
            raise ValueError
        if detect_device_model(identity) not in SUPPORTED_DEVICE_MODELS:
            raise ValueError
        if any(len(key) > 80 for key in params):
            raise ValueError
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ValueError("invalid_profile") from None
    return profile


def create_profile(client, name: str, params: dict) -> dict:
    """Tworzy przenośny profil bez danych autoryzacji i ustawień HA."""
    return {"_meta": {"format": "skzp_control", "version": 1,
                      "name": name.strip(), "devType": client.data["DevType"],
                      "date": datetime.now(timezone.utc).isoformat()},
            "params": dict(params)}


def order_profile_parameters(params: dict[str, Any]) -> dict[str, Any]:
    """Porządkuje nastawy według formularza, a nieznane klucze na końcu."""
    from .entity_layout import entity_location
    from .number import NUMBER_DESCRIPTIONS
    from .select import SELECT_DESCRIPTIONS
    from .switch import SWITCH_DESCRIPTIONS

    identifiers = {
        key: ("number", metadata["unique_suffix"])
        for key, metadata in NUMBER_DESCRIPTIONS.items()
    }
    identifiers.update(
        (description.data_key, ("select", description.unique_suffix))
        for description in SELECT_DESCRIPTIONS
    )
    identifiers.update(
        (description.data_key, ("switch", description.unique_suffix))
        for description in SWITCH_DESCRIPTIONS
    )

    def order_key(key: str) -> tuple[bool, tuple[int, int], str]:
        if (identifier := identifiers.get(key)) and (location := entity_location(*identifier)):
            return False, location[3], key
        return True, (0, 0), key

    return {key: params[key] for key in sorted(params, key=order_key)}


def export_parameters(client) -> tuple[dict, dict]:
    """Eksportuje wyłącznie odczytane i poprawne nastawy z białej listy."""
    params, skipped = {}, {}
    for key, setting in setting_catalog(client).items():
        raw = profile_value(client.data, key)
        try:
            params[key] = setting.encode(setting.validate(raw))
        except ValueError as err:
            skipped[key] = str(err)
    # Programy zapisujemy w polach sterownika, tak jak eksport Timel.
    return expand_schedule_params(params), skipped


def is_other_model(client, profile: dict) -> bool:
    """Sprawdza, czy profil pochodzi z innego modelu niż podłączony sterownik."""
    return detect_device_model(profile["_meta"]["devType"]) != client.model


def prepare_profile(client, profile: dict, *, other_model: bool = False) -> tuple[dict, dict, dict]:
    """Zwraca katalog, poprawne nastawy i powody pominięcia pozostałych.

    Profil z innego modelu jest odrzucany, chyba że other_model zezwala na jego
    użycie. Nastawy są wtedy dopasowane do katalogu podłączonego sterownika.
    """
    if not other_model and is_other_model(client, profile):
        raise ValueError("profile_model_mismatch")
    catalog = setting_catalog(client)
    from .sensors_map import SENSOR_MAP
    from .select import ROOM_MODES_NUMERIC, ROOM_MODES_TEXT
    params, skipped, seen = {}, {}, set()
    schedules: dict[str, dict[str, list[tuple[str, Any]]]] = {}
    for source, raw in profile["params"].items():
        if (field := schedule_field(source)) is not None:
            circuit, part = field
            schedules.setdefault(circuit, {}).setdefault(part, []).append((source, raw))
            continue
        key = next((candidate for candidate in parameter_candidates(source) if candidate in catalog), None)
        if key is None:
            skipped[source] = "read_only" if source in SENSOR_MAP else "unsupported"
            continue
        if key in seen:
            params.pop(key, None)
            skipped[source] = "duplicate"
            skipped[key] = "duplicate"
            continue
        seen.add(key)
        try:
            # Dla aliasu przełącznika dopuszczamy odpowiednik tekstowy 0/1.
            if catalog[key].platform == "switch":
                normalized = str(raw).strip().casefold()
                if normalized in ("on", "off", "1", "0"):
                    option = "on" if normalized in ("on", "1") else "off"
                    raw = catalog[key].meta["modes"][option]
            elif (catalog[key].platform == "select" and
                  catalog[key].suffix in {"ch1_room_mode", "ch2_room_mode", "ch3_room_mode"}):
                normalized = str(raw).strip().casefold()
                for modes in (ROOM_MODES_NUMERIC, ROOM_MODES_TEXT):
                    option = next((name for name, wire in modes.items() if wire.casefold() == normalized), None)
                    if option is not None:
                        raw = catalog[key].meta["modes"][option]
                        break
            params[key] = catalog[key].encode(catalog[key].validate(raw))
        except ValueError as err:
            skipped[source] = str(err)
    for circuit, parts in schedules.items():
        _prepare_schedule(catalog, circuit, parts, params, skipped)
    return catalog, params, skipped


def _prepare_schedule(catalog, circuit, parts, params, skipped) -> None:
    """Łączy dni i godziny jednego programu czasowego w nastawę profilu."""
    sources = [source for entries in parts.values() for source, _ in entries]
    key = next((key for key, setting in catalog.items()
                if setting.platform == "schedule" and setting.meta["circuit"] == circuit), None)
    if key is None:
        skipped.update(dict.fromkeys(sources, "schedule"))
        return
    pairs = parts.get("pair", [])
    days, hours = parts.get("days", []), parts.get("hours", [])
    if len(pairs) + max(len(days), len(hours)) > 1:
        skipped.update(dict.fromkeys(sources, "duplicate"))
        return
    if pairs:
        raw = pairs[0][1]
    elif days and hours:
        raw = schedule_profile_value(days[0][1], hours[0][1])
    else:
        skipped.update(dict.fromkeys(sources, "schedule_incomplete"))
        return
    try:
        params[key] = catalog[key].encode(catalog[key].validate(raw))
    except ValueError:
        skipped.update(dict.fromkeys(sources, "invalid_value"))


def profile_boiler_limit(catalog, options, selected) -> tuple[str, int] | None:
    """Zwraca wartość i limit wymagające osobnej zgody przed wysłaniem."""
    if "BoilerTempCmd" not in selected:
        return None
    setting = catalog["BoilerTempCmd"]
    value = setting.validate(selected["BoilerTempCmd"])
    limit = max(MIN_BOILER_TEMP_MAX, min(int(options.get(
        CONF_BOILER_TEMP_MAX, DEFAULT_BOILER_TEMP_MAX)), MAX_BOILER_TEMP_MAX))
    return (setting.encode(value), limit) if value > limit else None


def validate_profile_limit(catalog, options, selected, boiler_limit_override=None):
    """Nie pozwala wykorzystać jednorazowej zgody dla innej wartości lub limitu."""
    exceeded = profile_boiler_limit(catalog, options, selected)
    if exceeded is not None and exceeded != boiler_limit_override:
        raise ValueError("profile_boiler_limit")


def changed_parameters(catalog, params, baseline) -> dict:
    """Porównuje nastawy z profilem lub odczytem, uwzględniając aliasy i jednostki."""
    result = {}
    for key, raw in params.items():
        try:
            equal = catalog[key].decode(profile_value(baseline, key)) == catalog[key].decode(raw)
        except ValueError:
            equal = False
        if not equal:
            result[key] = raw
    return result


def order_changes(client, catalog, params) -> list[str]:
    """Sprawdza docelowe pary min/max i ustala bezpieczną kolejność zapisu."""
    from .number import MIN_MAX_PAIRS

    values = {}
    for key, setting in catalog.items():
        if setting.platform != "number":
            continue
        try:
            values[key] = setting.decode(get_parameter_value(client.data, key))
        except ValueError:
            pass
    schedules = [key for key in params if catalog[key].platform == "schedule"]
    params = {key: raw for key, raw in params.items() if key not in schedules}
    target = {**values, **{k: catalog[k].decode(v) for k, v in params.items()}}
    pairs = [(low, high) for low, high in MIN_MAX_PAIRS
             if low in catalog and high in catalog and (low in params or high in params)]
    for low, high in pairs:
        if low not in target or high not in target or target[low] > target[high]:
            raise ValueError("profile_invalid_pair")
    pending, ordered = list(params), []
    while pending:
        for key in pending:
            candidate = {**values, key: target[key]}
            if any(key in (low, high) and (
                low not in candidate or high not in candidate or candidate[low] > candidate[high]
            ) for low, high in pairs):
                continue
            values[key] = target[key]
            pending.remove(key)
            ordered.append(key)
            break
        else:
            raise ValueError("profile_invalid_pair")
    # Programy czasowe wysyłamy po nastawach, w kolejności menu programów.
    return ordered + sorted(schedules, key=lambda key: SCHEDULE_CIRCUITS.index(catalog[key].meta["circuit"]))


def _log_profile_not_confirmed(client, name: str, value: str) -> None:
    _LOGGER.warning("[SKZP Control] %s:%s — Profile change not confirmed: %s = %s.",
                    client.host, client.port, name, value)


async def apply_profile(client, options, profile: dict, selected: dict,
                        *, boiler_limit_override: tuple[str, int] | None = None,
                        other_model: bool = False) -> dict:
    """Wysyła pojedynczo, zatrzymując import po pierwszym niepotwierdzonym zapisie."""
    result = {"saved": [], "failed": [], "remaining": list(selected), "error": ""}
    if (getattr(client, "profile_import_active", False)
            or getattr(client, "pending_entities", set())
            or client.command_manager.active_count
            or (getattr(client, "_command_lock", None) is not None and client._command_lock.locked())):
        result["error"] = "profile_busy"
        _LOGGER.debug("[SKZP Control] %s:%s — Profile sending not started: another change is pending.",
                      client.host, client.port)
        return result
    client.profile_import_active = True
    in_flight = None
    cancelled = False
    _LOGGER.debug("[SKZP Control] %s:%s — Profile sending started: selected=%s.",
                  client.host, client.port, len(selected))
    try:
        if not client.available:
            raise ValueError("profile_offline")
        catalog, valid, _ = prepare_profile(client, profile, other_model=other_model)
        if any(valid.get(key) != raw for key, raw in selected.items()):
            raise ValueError("profile_changed")
        validate_profile_limit(catalog, options, selected, boiler_limit_override)
        ordered = order_changes(client, catalog, selected)
        identity = client.data.get("DevType")
        for index, key in enumerate(ordered):
            if not client.available or client.data.get("DevType") != identity:
                raise ValueError("profile_offline")
            # Po każdej ramce sprawdzamy ponownie zależności pozostałych nastaw.
            order_changes(client, catalog, {k: selected[k] for k in ordered[index:]})
            setting, raw = catalog[key], selected[key]
            log_name = setting.name(client, language="en")
            log_value = setting.display(client, raw, language="en")
            if setting.platform == "schedule":
                in_flight = key
                confirmed = await _apply_schedule(client, setting, key, raw, identity)
                if not confirmed:
                    _log_profile_not_confirmed(client, log_name, log_value)
                    result["failed"].append(key)
                    result["remaining"].remove(key)
                    result["error"] = "profile_not_confirmed"
                    break
                result["saved"].append(key)
                result["remaining"].remove(key)
                in_flight = None
                _LOGGER.debug("[SKZP Control] %s:%s — Profile change confirmed: %s = %s.",
                              client.host, client.port, log_name, log_value)
                continue
            event = asyncio.Event()
            sent = False

            def matches():
                try:
                    return (client.available and client.data.get("DevType") == identity
                            and setting.decode(get_parameter_value(client.data, key)) == setting.decode(raw))
                except ValueError:
                    return False

            @callback
            def update():
                if sent and matches():
                    event.set()

            remove = client.async_add_listener(update)
            try:
                async def send(retry_number):
                    nonlocal sent, in_flight
                    if not client.available or client.data.get("DevType") != identity:
                        raise ValueError("profile_offline")
                    validate_profile_limit(catalog, options, selected, boiler_limit_override)
                    sent = True
                    in_flight = key
                    write_key = resolve_parameter_write_key(client.data, key)
                    await client.send_command(
                        {write_key: resolve_parameter_write_value(write_key, raw)}, profile=True
                    )
                    client.log_command_sent(log_name, log_value, retry_number)

                confirmed = await client.command_manager.execute(
                    send=send,
                    wait=lambda: client.command_manager.wait_for_confirmation(
                        event, client.command_confirmation_timeout, matches),
                    is_current=lambda: True,
                    retry_count=client.command_retry_count,
                    retry_delay=client.command_retry_delay,
                    is_confirmed=lambda: event.is_set() and matches(),
                )
            finally:
                remove()
            if not confirmed:
                _log_profile_not_confirmed(client, log_name, log_value)
                result["failed"].append(key)
                result["remaining"].remove(key)
                result["error"] = "profile_not_confirmed"
                break
            result["saved"].append(key)
            result["remaining"].remove(key)
            in_flight = None
            _LOGGER.debug("[SKZP Control] %s:%s — Profile change confirmed: %s = %s.",
                          client.host, client.port, log_name, log_value)
            if (index + 1) % 20 == 0 and index + 1 < len(ordered):
                await asyncio.sleep(5)
    except asyncio.CancelledError:
        cancelled = True
        raise
    except ValueError as err:
        result["error"] = str(err)
        # Wysłana nastawa mogła dotrzeć do sterownika mimo przerwania.
        if in_flight is not None and in_flight in result["remaining"]:
            result["failed"].append(in_flight)
            result["remaining"].remove(in_flight)
    except HomeAssistantError:
        result["error"] = "profile_send_failed"
        if in_flight is not None:
            result["failed"].append(in_flight)
            result["remaining"].remove(in_flight)
    except Exception:
        _LOGGER.exception("[SKZP Control] %s:%s — Unexpected error while sending profile settings.",
                          client.host, client.port)
        result["error"] = "profile_send_failed"
        if in_flight is not None and in_flight in result["remaining"]:
            result["failed"].append(in_flight)
            result["remaining"].remove(in_flight)
    finally:
        client.profile_import_active = False
        pending_confirmation = int(in_flight is not None and in_flight in result["remaining"])
        status = "cancelled" if cancelled else "stopped" if result["error"] else "finished"
        _LOGGER.debug("[SKZP Control] %s:%s — Profile sending %s: confirmed=%s, unconfirmed=%s, not_sent=%s.",
                      client.host, client.port, status, len(result["saved"]),
                      len(result["failed"]) + pending_confirmation,
                      len(result["remaining"]) - pending_confirmation)
    return result


_SCHEDULE_ERRORS = {
    "schedule_unavailable": "profile_offline",
    "schedule_conflict": "profile_changed",
    "schedule_busy": "profile_busy",
}


async def _apply_schedule(client, setting, key, raw, identity) -> bool:
    """Zapisuje cały program czasowy; zwraca False, gdy sterownik go nie potwierdził."""
    current = get_schedule_fields(client.data, setting.meta["circuit"])
    if current is None or current.profile_key != key or client.data.get("DevType") != identity:
        raise ValueError("profile_offline")
    try:
        await async_write_schedule_fields(
            client, setting.meta["circuit"], current, setting.decode(raw), profile=True)
    except ScheduleWriteError as err:
        if str(err) in _SCHEDULE_ERRORS:
            raise ValueError(_SCHEDULE_ERRORS[str(err)]) from None
        return False
    return True
