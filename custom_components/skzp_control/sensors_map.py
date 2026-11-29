"""Definicje sensorów i ich metadanych."""

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import (
    PERCENTAGE,
    UnitOfMass,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)

from .value_decoder import (
    DEV_STATUS_MODES,
    decode_alarms,
    decode_devstatus_fan,
    decode_devstatus_mode,
    decode_devstatus_power,
)


def _temperature_sensor(
    *controller_keys: str, icon: str = "mdi:thermometer"
) -> dict[str, Any]:
    """Tworzy definicję sensora temperatury."""
    return {
        "controller_keys": controller_keys,
        "icon": icon,
        "unit": UnitOfTemperature.CELSIUS,
        "divider": 100,
        "device_class": SensorDeviceClass.TEMPERATURE,
        "state_class": SensorStateClass.MEASUREMENT,
    }


def _position_sensor(*controller_keys: str) -> dict[str, Any]:
    """Tworzy definicję sensora położenia w procentach."""
    return {
        "controller_keys": controller_keys,
        "icon": "mdi:valve",
        "unit": PERCENTAGE,
        "state_class": SensorStateClass.MEASUREMENT,
    }


_DIAGNOSTIC_SENSOR_DEFINITIONS = {
    "alarms": {
        "controller_keys": ("Alarms",),
        "decoder": decode_alarms,
        "icon": "mdi:alert-outline",
        "state_class": SensorStateClass.MEASUREMENT,
    },
    "active_alarms": {
        "controller_keys": ("AlarmsList",),
        "source_keys": ("Alarms",),
        "icon": "mdi:alert-outline",
    },
    "controller_status": {
        "controller_keys": ("DevStatus_Mode",),
        "decoder": decode_devstatus_mode,
        "icon": "mdi:state-machine",
        "device_class": SensorDeviceClass.ENUM,
        "options": list(DEV_STATUS_MODES.values()),
    },
    "timestamp": {
        "controller_keys": ("TimeStamp",),
        "icon": "mdi:clock-outline",
    },
    "uptime": {
        "controller_keys": ("UpTime",),
        "icon": "mdi:history",
    },
}


_SENSOR_DEFINITIONS = {
    # Kocioł / Palnik
    "boiler_temp_current": _temperature_sensor("BoilerTempAct"),
    "boiler_return_temp": _temperature_sensor("CH1ReturnTempAct"),
    "burner_temp": _temperature_sensor("BuTempAct"),
    "exhaust_temp": _temperature_sensor("ExhaustTempAct"),
    "oxygen": {
        "controller_keys": ("AN01",),
        "icon": "mdi:molecule",
        "unit": PERCENTAGE,
        "divider": 100,
        "state_class": SensorStateClass.MEASUREMENT,
        "precision": 1,
        "suggested_display_precision": 1,
    },
    "flame_sensor": {
        "controller_keys": ("BuPhotoAct",),
        "icon": "mdi:brightness-percent",
        "unit": PERCENTAGE,
        "state_class": SensorStateClass.MEASUREMENT,
    },
    "boiler_reduced_setpoint": _temperature_sensor("K003", icon="mdi:thermometer-minus"),
    "boiler_power_current": {
        "controller_keys": ("DevStatus_Power",),
        "decoder": decode_devstatus_power,
        "icon": "mdi:gauge",
        "unit": PERCENTAGE,
        "state_class": SensorStateClass.MEASUREMENT,
    },
    "fuel_input_power": {
        "source_keys": ("BuActualFuel", "BuFuelCaloric"),
        "icon": "mdi:fire",
        "unit": UnitOfPower.KILO_WATT,
        "device_class": SensorDeviceClass.POWER,
        "state_class": SensorStateClass.MEASUREMENT,
        "suggested_display_precision": 1,
    },
    "fan_power": {
        "controller_keys": ("DevStatus_Fan",),
        "decoder": decode_devstatus_fan,
        "icon": "mdi:fan",
        "unit": PERCENTAGE,
        "state_class": SensorStateClass.MEASUREMENT,
    },

    # Paliwo
    "fuel_capacity": {
        "controller_keys": ("B060",),
        "icon": "mdi:tray-full",
        "unit": UnitOfMass.KILOGRAMS,
        "divider": 1,
        "device_class": SensorDeviceClass.WEIGHT,
        "suggested_display_precision": 0,
    },
    "fuel_remaining": {
        "controller_keys": ("B062",),
        "icon": "mdi:tray",
        "unit": UnitOfMass.KILOGRAMS,
        "divider": 10,
        "device_class": SensorDeviceClass.WEIGHT,
        "state_class": SensorStateClass.MEASUREMENT,
        "suggested_display_precision": 1,
    },
    "fuel_time_remaining": {
        "source_keys": ("B062", "Bu24hFuel"),
        "icon": "mdi:clock-outline",
        "unit": UnitOfTime.DAYS,
        "device_class": SensorDeviceClass.DURATION,
    },
    "fuel_consumption_total": {
        "controller_keys": ("BuTotalFuel",),
        "icon": "mdi:sack",
        "unit": UnitOfMass.KILOGRAMS,
        "divider": 100,
        "device_class": SensorDeviceClass.WEIGHT,
        "state_class": SensorStateClass.TOTAL_INCREASING,
    },
    "fuel_consumption_daily": {
        "controller_keys": ("Bu24hFuel",),
        "icon": "mdi:sack",
        "unit": UnitOfMass.KILOGRAMS,
        "divider": 100,
        "device_class": SensorDeviceClass.WEIGHT,
        "state_class": SensorStateClass.MEASUREMENT,
    },
    "fuel_consumption_rate": {
        "controller_keys": ("BuActualFuel",),
        "icon": "mdi:sack",
        "unit": "kg/h",
        "divider": 100,
        "state_class": SensorStateClass.MEASUREMENT,
    },
    "fuel_caloric": {
        "controller_keys": ("BuFuelCaloric",),
        "icon": "mdi:fire",
        "unit": "kWh/kg",
        "state_class": SensorStateClass.MEASUREMENT,
        "precision": 1,
        "suggested_display_precision": 1,
    },

    # CWU
    "dhw_temp_current": _temperature_sensor("DHWTempAct", icon="mdi:water-thermometer"),

    # Regulator pogodowy
    "outdoor_temp": _temperature_sensor("WeaTempAct", icon="mdi:sun-thermometer-outline"),

    # Bufor
    "buffer_temp_top": _temperature_sensor("D201"),
    "buffer_temp_bottom": _temperature_sensor("D202"),
    "buffer_temp_setpoint": {
        **_temperature_sensor("D203", icon="mdi:thermometer-check"),
        "suggested_display_precision": 0,
    },
    "buffer_hysteresis": {
        **_temperature_sensor("D204", icon="mdi:thermometer-lines"),
        "suggested_display_precision": 0,
    },

    # Obieg CO1
    "ch1_mixer_supply_temp": _temperature_sensor("C006", "CH1MixTempAct"),
    "ch1_mixer_target_temp": _temperature_sensor("C007", icon="mdi:thermometer-check"),
    "ch1_mixer_opening": _position_sensor("C001", "CH1MixValueAct"),
    "ch1_room_temp": _temperature_sensor(
        "C008", "CH1RoomTempAct", icon="mdi:home-thermometer-outline"
    ),
    "ch1_room_target_temp": _temperature_sensor(
        "C009", "CH1RoomTempCmd", icon="mdi:thermometer-check"
    ),

    # Obieg CO2
    "ch2_mixer_supply_temp": _temperature_sensor("C106"),
    "ch2_mixer_target_temp": _temperature_sensor("C107", icon="mdi:thermometer-check"),
    "ch2_mixer_opening": _position_sensor("C101"),
    "ch2_room_temp": _temperature_sensor("C108", icon="mdi:home-thermometer-outline"),
    "ch2_room_target_temp": _temperature_sensor("C109", icon="mdi:thermometer-check"),

    # Obieg CO3
    "ch3_mixer_supply_temp": _temperature_sensor("C206"),
    "ch3_mixer_target_temp": _temperature_sensor("C207", icon="mdi:thermometer-check"),
    "ch3_mixer_opening": _position_sensor("C201"),
    "ch3_room_temp": _temperature_sensor("C208", icon="mdi:home-thermometer-outline"),
    "ch3_room_target_temp": _temperature_sensor("C209", icon="mdi:thermometer-check"),
}


def _build_sensor_map(
    definitions: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Tworzy wpis dla każdego klucza odczytu."""
    sensors = {}
    for name, definition in definitions.items():
        metadata = dict(definition, translation_key=name)
        controller_keys = metadata.pop("controller_keys", (name,))
        for key in controller_keys:
            sensors[key] = metadata.copy()
    return sensors


DIAGNOSTIC_SENSORS = _build_sensor_map(_DIAGNOSTIC_SENSOR_DEFINITIONS)
SENSOR_MAP = {**DIAGNOSTIC_SENSORS, **_build_sensor_map(_SENSOR_DEFINITIONS)}
