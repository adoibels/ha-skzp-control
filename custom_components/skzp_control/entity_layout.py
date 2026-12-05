"""Układ formularza i identyfikatory wyboru encji."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import CONF_DISABLED_ENTITIES, CONF_KNOWN_ENTITIES, DOMAIN
from .device import BUFFER_SETTING_KEYS
from .localization import entity_translation, selection_translation_key

PAGE_BOILER_BURNER = "boiler_burner"
PAGE_DHW_BUFFER = "dhw_buffer"
PAGE_CH1 = "ch1"
PAGE_CH2 = "ch2"
PAGE_CH3 = "ch3"

PAGE_ORDER = (
    PAGE_BOILER_BURNER,
    PAGE_DHW_BUFFER,
    PAGE_CH1,
    PAGE_CH2,
    PAGE_CH3,
)

SECTION_SENSORS = "sensors"
SECTION_CONFIGURATION = "configuration"
SECTION_ORDER = (SECTION_SENSORS, SECTION_CONFIGURATION)

FIELD_BOILER = "boiler"
FIELD_BURNER = "burner"
FIELD_MODULATION = "modulation"
FIELD_FUEL = "fuel"
FIELD_EXHAUST = "exhaust"
FIELD_STANDBY = "standby"
FIELD_AIR = "air"
FIELD_INTERVAL = "interval"
FIELD_BURNER_WORK = "burner_work"
FIELD_FEEDER = "feeder"
FIELD_BOILER_POWER = "boiler_power"
FIELD_BUFFER = "buffer"
FIELD_DHW = "dhw"
FIELD_DHWC = "dhwc"
FIELD_CIRCUIT = "circuit"
FIELD_WORK_MODE = "work_mode"
FIELD_RETURN = "return"
FIELD_MIXER = "mixer"
FIELD_TEMPERATURES = "temperatures"
FIELD_ROOM = "room"
FIELD_WEATHER = "weather"

# Kolejność encji w formularzu według identyfikatorów z ich definicji.
ENTITY_LAYOUT = (
    # Kocioł / Palnik — sensory i stany
    (
        PAGE_BOILER_BURNER,
        SECTION_SENSORS,
        FIELD_BOILER,
        (
            "boiler_temp_current",
            "boiler_return_temp",
            "burner_temp",
            "exhaust_temp",
            "oxygen",
            "flame_sensor",
            "outdoor_temp",
            "boiler_reduced_setpoint",
            "boiler_power_current",
            "fuel_input_power",
            "fan_power",
            "heater",
            "feeder",
        ),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_SENSORS,
        FIELD_FUEL,
        (
            "fuel_caloric",
            "fuel_capacity",
            "fuel_remaining",
            "fuel_time_remaining",
            "fuel_consumption_total",
            "fuel_consumption_daily",
            "fuel_consumption_rate",
        ),
    ),
    # Kocioł / Palnik — konfiguracja
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_BOILER,
        ("boiler_mode", "boiler_temp_setpoint", "boiler_hysteresis", "boiler_temp_reduction"),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_BURNER,
        ("burner_mode", "no_fire_time", "clean_period", "clean_time"),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_MODULATION,
        ("modulation_min", "modulation_max", "modulation_dynamics", "overtemp_time"),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_FUEL,
        ("fuel_caloric", "fuel_correction"),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_EXHAUST,
        ("exhaust_temp_max",),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_STANDBY,
        (
            "standby_feed_time",
            "standby_period",
            "standby_air",
            "standby_air_time",
            "standby_exit_time",
        ),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_AIR,
        ("air_min", "air_max", "feed_air_boost"),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_INTERVAL,
        ("interval_feed_time", "interval_break_time", "interval_air"),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_BURNER_WORK,
        (
            "work_feed_time",
            "work_break_time",
            "work_air_min",
            "work_air_max",
        ),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_FEEDER,
        ("feeder_efficiency", "max_feed_time"),
    ),
    (
        PAGE_BOILER_BURNER,
        SECTION_CONFIGURATION,
        FIELD_BOILER_POWER,
        ("boiler_power",),
    ),
    # CWU / Bufor — sensory i stany
    (
        PAGE_DHW_BUFFER,
        SECTION_SENSORS,
        FIELD_BUFFER,
        (
            "buffer_pump",
            "buffer_temp_top",
            "buffer_temp_bottom",
            "buffer_temp_setpoint",
            "buffer_hysteresis",
        ),
    ),
    (
        PAGE_DHW_BUFFER,
        SECTION_SENSORS,
        FIELD_DHW,
        ("dhw_pump", "dhw_temp_current"),
    ),
    (PAGE_DHW_BUFFER, SECTION_SENSORS, FIELD_DHWC, ("dhwc_pump",)),
    # CWU / Bufor — konfiguracja
    (
        PAGE_DHW_BUFFER,
        SECTION_CONFIGURATION,
        FIELD_BUFFER,
        ("buffer", "buffer_temp_setpoint", "buffer_hysteresis"),
    ),
    (
        PAGE_DHW_BUFFER,
        SECTION_CONFIGURATION,
        FIELD_DHW,
        ("dhw_mode", "dhw_temp_setpoint", "dhw_hysteresis", "dhw_overshoot", "dhw_priority"),
    ),
    (
        PAGE_DHW_BUFFER,
        SECTION_CONFIGURATION,
        FIELD_DHWC,
        ("dhwc_mode", "dhwc_temp_on", "dhwc_work_time", "dhwc_break_time", "dhwc_always_on"),
    ),
    # Obieg CO1 — sensory i stany
    (
        PAGE_CH1,
        SECTION_SENSORS,
        FIELD_CIRCUIT,
        ("ch1_pump", "ch1_mixer_supply_temp", "ch1_mixer_target_temp"),
    ),
    (PAGE_CH1, SECTION_SENSORS, FIELD_MIXER, ("ch1_mixer_opening",)),
    (
        PAGE_CH1,
        SECTION_SENSORS,
        FIELD_ROOM,
        ("ch1_room_temp", "ch1_room_target_temp"),
    ),
    # Obieg CO1 — konfiguracja
    (PAGE_CH1, SECTION_CONFIGURATION, FIELD_WORK_MODE, ("ch1_mode",)),
    (
        PAGE_CH1,
        SECTION_CONFIGURATION,
        FIELD_MIXER,
        (
            "ch1_mixer",
            "ch1_mixer_opening_min",
            "ch1_mixer_opening_max",
            "ch1_mixer_gain",
            "ch1_mixer_stabilization_time",
        ),
    ),
    (
        PAGE_CH1,
        SECTION_CONFIGURATION,
        FIELD_TEMPERATURES,
        (
            "ch1_mixer_temp_setpoint",
            "ch1_mixer_temp_min",
            "ch1_mixer_temp_max",
            "ch1_mixer_temp_reduction",
        ),
    ),
    (
        PAGE_CH1,
        SECTION_CONFIGURATION,
        FIELD_ROOM,
        ("ch1_room_mode", "ch1_room_comfort_temp", "ch1_room_eco_temp", "ch1_room_hysteresis"),
    ),
    (
        PAGE_CH1,
        SECTION_CONFIGURATION,
        FIELD_WEATHER,
        ("ch1_weather_correction", "weather_correction", "ch1_weather_stop_temp"),
    ),
    (
        PAGE_CH1,
        SECTION_CONFIGURATION,
        FIELD_RETURN,
        ("ch1_return_protection", "ch1_return_temp_min"),
    ),
    # Obieg CO2 — sensory i stany
    (
        PAGE_CH2,
        SECTION_SENSORS,
        FIELD_CIRCUIT,
        ("ch2_pump", "ch2_mixer_supply_temp", "ch2_mixer_target_temp"),
    ),
    (PAGE_CH2, SECTION_SENSORS, FIELD_MIXER, ("ch2_mixer_opening",)),
    (PAGE_CH2, SECTION_SENSORS, FIELD_ROOM, ("ch2_room_temp", "ch2_room_target_temp")),
    # Obieg CO2 — konfiguracja
    (PAGE_CH2, SECTION_CONFIGURATION, FIELD_WORK_MODE, ("ch2_mode",)),
    (
        PAGE_CH2,
        SECTION_CONFIGURATION,
        FIELD_MIXER,
        (
            "ch2_mixer",
            "ch2_mixer_opening_min",
            "ch2_mixer_opening_max",
            "ch2_mixer_gain",
            "ch2_mixer_stabilization_time",
        ),
    ),
    (
        PAGE_CH2,
        SECTION_CONFIGURATION,
        FIELD_TEMPERATURES,
        (
            "ch2_mixer_temp_setpoint",
            "ch2_mixer_temp_min",
            "ch2_mixer_temp_max",
            "ch2_mixer_temp_reduction",
        ),
    ),
    (
        PAGE_CH2,
        SECTION_CONFIGURATION,
        FIELD_ROOM,
        ("ch2_room_mode", "ch2_room_comfort_temp", "ch2_room_eco_temp", "ch2_room_hysteresis"),
    ),
    (
        PAGE_CH2,
        SECTION_CONFIGURATION,
        FIELD_WEATHER,
        ("ch2_weather_correction", "ch2_weather_stop_temp"),
    ),
    # Obieg CO3 — sensory i stany
    (
        PAGE_CH3,
        SECTION_SENSORS,
        FIELD_CIRCUIT,
        ("ch3_pump", "ch3_mixer_supply_temp", "ch3_mixer_target_temp"),
    ),
    (PAGE_CH3, SECTION_SENSORS, FIELD_MIXER, ("ch3_mixer_opening",)),
    (PAGE_CH3, SECTION_SENSORS, FIELD_ROOM, ("ch3_room_temp", "ch3_room_target_temp")),
    # Obieg CO3 — konfiguracja
    (PAGE_CH3, SECTION_CONFIGURATION, FIELD_WORK_MODE, ("ch3_mode",)),
    (
        PAGE_CH3,
        SECTION_CONFIGURATION,
        FIELD_MIXER,
        (
            "ch3_mixer",
            "ch3_mixer_opening_min",
            "ch3_mixer_opening_max",
            "ch3_mixer_gain",
            "ch3_mixer_stabilization_time",
        ),
    ),
    (
        PAGE_CH3,
        SECTION_CONFIGURATION,
        FIELD_TEMPERATURES,
        (
            "ch3_mixer_temp_setpoint",
            "ch3_mixer_temp_min",
            "ch3_mixer_temp_max",
            "ch3_mixer_temp_reduction",
        ),
    ),
    (
        PAGE_CH3,
        SECTION_CONFIGURATION,
        FIELD_ROOM,
        ("ch3_room_mode", "ch3_room_comfort_temp", "ch3_room_eco_temp", "ch3_room_hysteresis"),
    ),
    (
        PAGE_CH3,
        SECTION_CONFIGURATION,
        FIELD_WEATHER,
        ("ch3_weather_correction", "ch3_weather_stop_temp"),
    ),
)

_KEY_LAYOUT = {
    (section_name, key): (page, section_name, field, layout_index, key_index)
    for layout_index, (page, section_name, field, keys) in enumerate(ENTITY_LAYOUT)
    for key_index, key in enumerate(keys)
}

def _layout_identifier(identifier: str) -> str:
    """Uzupełnia opisowy identyfikator o numer obiegu."""
    key, placeholders = entity_translation(identifier)
    if number := placeholders.get("number"):
        return f"ch{number}_{key.removeprefix('ch_')}"
    return key


@dataclass(frozen=True)
class EntityChoice:
    """Encja dostępna w formularzu wyboru."""

    platform: str
    key: str
    unique_suffix: str
    page: str
    section: str
    field: str
    order: tuple[int, int]
    translation_key: str | None = None

    @property
    def selection_id(self) -> str:
        """Zwraca identyfikator encji używany w opcjach."""
        return make_selection_id(self.platform, self.key)

    @property
    def layout_id(self) -> str:
        """Zwraca opisowy identyfikator encji używany w układzie formularza."""
        return _layout_identifier(self.translation_key or self.unique_suffix)

    @property
    def option_id(self) -> str:
        """Zwraca wspólny klucz etykiety opcji formularza."""
        return selection_translation_key(self.translation_key or self.unique_suffix)


def make_selection_id(platform: str, key: str) -> str:
    """Tworzy identyfikator encji używany w opcjach."""
    return f"{platform}:{key}"


def existing_buffer_sensor_keys(
    hass: HomeAssistant, entry_id: str
) -> frozenset[str]:
    """Zwraca istniejące sensory ustawień bufora danego wpisu."""
    registry = er.async_get(hass)
    return frozenset(
        key
        for key in BUFFER_SETTING_KEYS
        if registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{entry_id}_{key.lower()}",
        )
        is not None
    )


def is_entity_enabled(config_entry: ConfigEntry, platform: str, key: str) -> bool:
    """Sprawdza, czy encja jest włączona w opcjach integracji."""
    selection_id = make_selection_id(platform, key)
    disabled = config_entry.options.get(CONF_DISABLED_ENTITIES, [])
    known = config_entry.options.get(CONF_KNOWN_ENTITIES, [])
    return selection_id in known and selection_id not in disabled


def disabled_entity_ids(
    options: Mapping[str, Any], choices: list[EntityChoice]
) -> set[str]:
    """Zachowuje odznaczone encje i odznacza pozycje jeszcze nieznane."""
    known = set(options.get(CONF_KNOWN_ENTITIES, []))
    available = {choice.selection_id for choice in choices}
    return set(options.get(CONF_DISABLED_ENTITIES, [])) | (available - known)


def entity_selection_options(
    options: Mapping[str, Any],
    choices: list[EntityChoice],
    disabled: set[str],
) -> dict[str, Any]:
    """Zapisuje wybór, zachowując także chwilowo niedostępne pozycje."""
    known = set(options.get(CONF_KNOWN_ENTITIES, []))
    known.update(choice.selection_id for choice in choices)
    return {
        **options,
        CONF_KNOWN_ENTITIES: sorted(known),
        CONF_DISABLED_ENTITIES: sorted(disabled),
    }


def initialize_entity_selection(
    hass: HomeAssistant, config_entry: ConfigEntry, choices: list[EntityChoice]
) -> None:
    """Odtwarza pierwszy zapis wyboru na podstawie rejestru encji HA."""
    if CONF_KNOWN_ENTITIES in config_entry.options:
        return
    known: set[str] = set()
    registry = er.async_get(hass)
    for choice in choices:
        if registry.async_get_entity_id(
            choice.platform, DOMAIN,
            f"{config_entry.entry_id}_{choice.unique_suffix}",
        ) is not None:
            known.add(choice.selection_id)
    disabled = disabled_entity_ids(
        {**config_entry.options, CONF_KNOWN_ENTITIES: known}, choices
    )
    hass.config_entries.async_update_entry(
        config_entry,
        options=entity_selection_options(config_entry.options, choices, disabled),
    )


def entity_location(
    platform: str, identifier: str
) -> tuple[str, str, str, tuple[int, int]] | None:
    """Zwraca położenie encji na podstawie jej identyfikatora opisowego."""
    platform_section = (
        SECTION_SENSORS
        if platform in {"sensor", "binary_sensor"}
        else SECTION_CONFIGURATION
    )
    layout = _KEY_LAYOUT.get((platform_section, _layout_identifier(identifier)))
    if layout is None:
        return None
    page, section_name, field, layout_index, key_index = layout
    return page, section_name, field, (layout_index, key_index)
