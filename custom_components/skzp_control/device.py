"""Rozpoznawanie modelu i informacje o urządzeniu."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .parameter_resolver import resolve_parameter_write_key
from .schedules import SCHEDULE_KEYS

if TYPE_CHECKING:
    from .coordinator import SkzpCoordinator

SKZP05S_MODEL = "SKZP-05S"
SKZP05PW_MODEL = "SKZP-05PW"
SKZP05T_MODEL = "SKZP-05T"
SKZP04P_MODEL = "SKZP-04P"
SKZP02S_MODEL = "SKZP-02S"
SKZP02T_MODEL = "SKZP-02T"
SUPPORTED_DEVICE_MODELS = (
    SKZP02S_MODEL,
    SKZP02T_MODEL,
    SKZP04P_MODEL,
    SKZP05S_MODEL,
    SKZP05PW_MODEL,
    SKZP05T_MODEL,
)
DEFAULT_DEVICE_MODEL = "SKZP"

_FIRMWARE_MAJOR_BY_MODEL = {
    SKZP02S_MODEL: 2,
    SKZP02T_MODEL: 2,
    SKZP04P_MODEL: 3,
    SKZP05S_MODEL: 5,
    SKZP05PW_MODEL: 6,
    SKZP05T_MODEL: 7,
}

_FIRMWARE_RE = re.compile(
    r"[_\s](?:V|(?=\d+\.))(?P<version>\d+(?:\.\d+)*[A-Z]?)[_\s]"
    r"(?P<date>\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)
_FIRMWARE_VERSION_RE = re.compile(
    r"(?:^|[_\s])V?(?P<version>(?P<numeric>\d+(?:\.\d+)+)[A-Z]?)(?=$|[_\s])",
    re.IGNORECASE,
)

BUFFER_SETTING_KEYS = frozenset({"D203", "D204"})
BUFFER_ENABLE_KEY = "D200"
BUFFER_CONTROL_KEYS = BUFFER_SETTING_KEYS | {BUFFER_ENABLE_KEY}

_BUFFER_WRITE_MIN_MINOR = {
    SKZP05S_MODEL: 70,
    SKZP05PW_MODEL: 8,
    SKZP05T_MODEL: 5,
}

_TECHNIX_WRITABLE_ENTITIES = frozenset({
    # Kocioł
    "boiler_temp_setpoint", "boiler_hysteresis", "boiler_mode",
    "boiler_temp_reduction", "modulation_min", "modulation_max",
    # Palnik: praca, czuwanie i czas wygaszania
    "interval_feed_time", "interval_break_time", "air_min", "air_max",
    "standby_feed_time", "standby_period", "standby_air", "standby_air_time",
    "no_fire_time",
    # CWU i cyrkulacja
    "dhw_mode", "dhw_temp_setpoint", "dhw_hysteresis", "dhw_priority", "dhw_overshoot",
    "dhwc_mode", "dhwc_temp_on", "dhwc_work_time", "dhwc_break_time", "dhwc_always_on",
    # Ochrona powrotu CO1
    "ch1_return_temp_min", "ch1_return_protection",
    # Obiegi CO1–CO3
    *(
        f"ch{circuit}_{suffix}"
        for circuit in (1, 2, 3)
        for suffix in (
            "mode",
            "mixer", "mixer_opening_min", "mixer_opening_max",
            "mixer_gain", "mixer_stabilization_time",
            "mixer_temp_setpoint", "mixer_temp_min", "mixer_temp_max", "mixer_temp_reduction",
            "room_comfort_temp", "room_eco_temp", "room_hysteresis", "room_mode",
            "weather_correction", "weather_stop_temp",
        )
    ),
})


def detect_device_model(dev_type: Any) -> str:
    """Rozpoznaje model po identyfikatorze w DevType."""
    normalized = str(dev_type).strip().upper()
    name = re.split(r"[_\s]+", normalized, maxsplit=1)[0]
    if name == "BAZA":
        version = _firmware_version_parts(normalized)
        if version and version[0] == _FIRMWARE_MAJOR_BY_MODEL[SKZP05T_MODEL]:
            return SKZP05T_MODEL
    return name if name in SUPPORTED_DEVICE_MODELS else DEFAULT_DEVICE_MODEL


def device_model_label(model: str) -> str:
    """Zwraca nazwę modelu wyświetlaną w Home Assistant."""
    return "SKZP-05 Technix" if model == SKZP05T_MODEL else model


def format_address(host: Any, port: Any) -> str:
    """Zapisuje adres sterownika jako host:port, adres IPv6 w nawiasach."""
    host = str(host or "").strip()
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def entry_title(model: str, host: Any, port: Any) -> str:
    """Zwraca automatyczny tytuł wpisu integracji."""
    return f"{device_model_label(model)} ({format_address(host, port)})"


def legacy_entry_titles(host: Any) -> set[str]:
    """Zwraca automatyczne tytuły wpisu sprzed dodania portu."""
    host = str(host or "").strip()
    models = (*SUPPORTED_DEVICE_MODELS, DEFAULT_DEVICE_MODEL)
    return {f"{device_model_label(model)} ({host})" for model in models}


def detect_firmware_version(dev_type: Any, *, include_date: bool = True) -> str | None:
    """Zwraca wersję oprogramowania z DevType, opcjonalnie z datą."""
    match = _FIRMWARE_RE.search(str(dev_type))
    if match and include_date:
        return f"{match['version']} ({match['date']})"
    match = match or _FIRMWARE_VERSION_RE.search(str(dev_type))
    if not match:
        return None

    version = match["version"]
    if include_date and version == "7.05" and detect_device_model(dev_type) == SKZP05T_MODEL:
        # Data modyfikacji pliku bazy w archiwum firmware Technix.
        return f"{version} (2026-03-31)"
    return version


def _firmware_version_parts(dev_type: Any) -> tuple[int, ...] | None:
    """Zwraca numeryczne części wersji oprogramowania."""
    match = _FIRMWARE_VERSION_RE.search(str(dev_type))
    if not match:
        return None
    return tuple(int(part) for part in match["numeric"].split("."))


def detect_supported_device_model(dev_type: Any) -> str:
    """Rozpoznaje podłączony sterownik i wymaga zgodnej wersji oprogramowania."""
    model = detect_device_model(dev_type)
    if model == DEFAULT_DEVICE_MODEL:
        return model
    version = _firmware_version_parts(dev_type)
    expected_major = _FIRMWARE_MAJOR_BY_MODEL.get(model)
    if version is None or version[0] != expected_major:
        return DEFAULT_DEVICE_MODEL
    return model


def supports_fuel_caloric_write(dev_type: Any) -> bool:
    """Sprawdza, czy kaloryczność paliwa jest parametrem zapisywalnym."""
    model = detect_device_model(dev_type)
    return model in {SKZP04P_MODEL, SKZP05PW_MODEL}


def supports_buffer_setting_reads(dev_type: Any) -> bool:
    """Sprawdza, czy wersja udostępnia ustawienia bufora do odczytu."""
    return detect_supported_device_model(dev_type) in (
        SKZP05S_MODEL,
        SKZP05PW_MODEL,
        SKZP05T_MODEL,
    )


def supports_buffer_setting_writes(dev_type: Any) -> bool:
    """Sprawdza, czy wersja pozwala zmieniać ustawienia bufora."""
    model = detect_supported_device_model(dev_type)
    minimum_minor = _BUFFER_WRITE_MIN_MINOR.get(model)
    if minimum_minor is None:
        return False

    version = _firmware_version_parts(dev_type)
    return version is not None and minimum_minor <= version[1] <= 99


def get_technix_write_keys(dev_type: Any) -> frozenset[str]:
    """Zwraca klucze zapisu dla rozpoznanego Technixa z serii 7.xx."""
    if detect_supported_device_model(dev_type) != SKZP05T_MODEL:
        return frozenset()
    # Platformy korzystają z funkcji tego modułu przy wyborze encji.
    from .number import NUMBER_DESCRIPTIONS
    from .select import SELECT_DESCRIPTIONS
    from .switch import SWITCH_DESCRIPTIONS

    # Podstawowa definicja encji występuje przed definicjami jej aliasów.
    keys_by_entity = {}
    for key, metadata in NUMBER_DESCRIPTIONS.items():
        keys_by_entity.setdefault(metadata["unique_suffix"], key)
    for description in (*SELECT_DESCRIPTIONS, *SWITCH_DESCRIPTIONS):
        keys_by_entity.setdefault(description.unique_suffix, description.data_key)

    # Firmware 7.xx przyjmuje programy czasowe tak samo jak SKZP-05.
    write_keys = frozenset(
        resolve_parameter_write_key({}, keys_by_entity[name])
        for name in _TECHNIX_WRITABLE_ENTITIES
    ) | SCHEDULE_KEYS
    if supports_buffer_setting_writes(dev_type):
        return write_keys | BUFFER_CONTROL_KEYS
    return write_keys


def build_device_info(client: SkzpCoordinator) -> DeviceInfo:
    """Zwraca informacje o urządzeniu dla encji."""
    dev_type = client.data.get("DevType", DEFAULT_DEVICE_MODEL)
    model = detect_device_model(dev_type)
    model_label = device_model_label(model)
    displayed_model = model_label
    if model != SKZP05T_MODEL:
        displayed_model = client.translate("common.controller_name", model=model_label)

    firmware_version = detect_firmware_version(dev_type)
    return DeviceInfo(
        identifiers={(DOMAIN, client.entry_id)},
        name=displayed_model,
        manufacturer="Timel",
        # Model nie zależy od języka i nie powtarza słowa z nazwy urządzenia.
        model=model_label,
        **({"sw_version": firmware_version} if firmware_version else {}),
    )
