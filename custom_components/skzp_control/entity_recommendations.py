"""Domyślny wybór encji w profilu „Zalecane”."""

from collections.abc import Mapping
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass

from .entity_layout import (
    FIELD_AIR,
    FIELD_BOILER_POWER,
    FIELD_BUFFER,
    FIELD_BURNER,
    FIELD_EXHAUST,
    FIELD_INTERVAL,
    FIELD_MIXER,
    FIELD_MODULATION,
    FIELD_RETURN,
    FIELD_ROOM,
    FIELD_STANDBY,
    FIELD_TEMPERATURES,
    FIELD_WEATHER,
    PAGE_CH1,
    PAGE_CH2,
    PAGE_CH3,
    SECTION_CONFIGURATION,
    SECTION_SENSORS,
    EntityChoice,
)
from .parameter_resolver import get_parameter_value
from .sensors_map import SENSOR_MAP
from .value_decoder import is_unavailable_oxygen, is_unavailable_temperature


def recommended_disabled_entities(
    choices: list[EntityChoice], device_data: Mapping[str, Any]
) -> set[str]:
    """Wyłącza domyślnie zbędne encje i grupy niewykryte w ramce."""
    entries = [(choice, choice.layout_id) for choice in choices]
    parameter_keys: dict[str, str] = {}
    for choice, identifier in entries:
        parameter_keys.setdefault(identifier, choice.key)

    def reading(identifier: str) -> Any:
        key = parameter_keys.get(identifier)
        return get_parameter_value(device_data, key) if key is not None else None

    unavailable_temperatures = {
        identifier
        for choice, identifier in entries
        if choice.platform == "sensor"
        and SENSOR_MAP.get(choice.key, {}).get("device_class") == SensorDeviceClass.TEMPERATURE
        and is_unavailable_temperature(reading(identifier))
    }
    disabled_groups = {
        (SECTION_CONFIGURATION, FIELD_BURNER),
        (SECTION_CONFIGURATION, FIELD_EXHAUST),
        (SECTION_CONFIGURATION, FIELD_STANDBY),
        (SECTION_CONFIGURATION, FIELD_BOILER_POWER),
    }
    disabled_identifiers = {
        "boiler_reduced_setpoint",
        "boiler_mode",
        "boiler_temp_reduction",
        "overtemp_time",
        "feed_air_boost",
    }

    if is_unavailable_oxygen(reading("oxygen")):
        disabled_identifiers.add("oxygen")

    return_protection = str(reading("ch1_return_protection")).strip().casefold()
    if return_protection in {"0", "off"} or "boiler_return_temp" in unavailable_temperatures:
        disabled_groups.add((SECTION_CONFIGURATION, FIELD_RETURN))

    if {"buffer_temp_top", "buffer_temp_bottom"} <= unavailable_temperatures:
        disabled_groups.update({
            (SECTION_SENSORS, FIELD_BUFFER),
            (SECTION_CONFIGURATION, FIELD_BUFFER),
        })

    if "outdoor_temp" in unavailable_temperatures:
        disabled_groups.add((SECTION_CONFIGURATION, FIELD_WEATHER))

    burner_mode = str(reading("burner_mode")).strip().casefold()
    if burner_mode == "auto":
        disabled_groups.add((SECTION_CONFIGURATION, FIELD_INTERVAL))
    elif burner_mode == "interwal":
        disabled_groups.update({
            (SECTION_CONFIGURATION, FIELD_MODULATION),
            (SECTION_CONFIGURATION, FIELD_AIR),
        })
        disabled_identifiers.add("max_feed_time")

    disabled_circuit_groups: set[tuple[str, str]] = set()
    for circuit in (PAGE_CH1, PAGE_CH2, PAGE_CH3):
        if f"{circuit}_mixer_supply_temp" in unavailable_temperatures:
            disabled_circuit_groups.update({
                (circuit, FIELD_MIXER),
                (circuit, FIELD_TEMPERATURES),
            })
            disabled_identifiers.add(f"{circuit}_mixer_target_temp")
        if f"{circuit}_room_temp" in unavailable_temperatures:
            disabled_circuit_groups.add((circuit, FIELD_ROOM))

    if "dhw_temp_current" in unavailable_temperatures:
        disabled_identifiers.update({
            "dhw_temp_setpoint",
            "dhw_hysteresis",
            "dhw_overshoot",
            "dhw_priority",
            "dhwc_temp_on",
            "dhwc_work_time",
            "dhwc_break_time",
            "dhwc_always_on",
        })

    return {
        choice.selection_id
        for choice, identifier in entries
        if identifier in disabled_identifiers
        or (choice.platform == "sensor" and identifier in unavailable_temperatures)
        or (choice.section, choice.field) in disabled_groups
        or (choice.page, choice.field) in disabled_circuit_groups
    }
