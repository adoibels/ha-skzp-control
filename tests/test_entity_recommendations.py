"""Regresje domyślnego wyboru encji na podstawie danych sterownika."""

import unittest
from types import SimpleNamespace

import support  # noqa: F401  # Udostępnia ścieżkę integracji i atrapy HA.
from helpers import definition_modules, load_functions
from skzp_control import entity_layout
from skzp_control.entity_layout import EntityChoice, disabled_entity_ids, entity_location
from skzp_control.parameter_resolver import get_parameter_value
from skzp_control.value_decoder import (
    is_unavailable_oxygen,
    is_unavailable_temperature,
)

_DEFINITIONS = definition_modules()
_SENSOR_MAP = _DEFINITIONS["skzp_control.sensors_map"].SENSOR_MAP


def load_recommendations():
    """Ładuje rzeczywiste reguły bez zależności od interfejsu HA."""
    scope = {
        **{name: value for name, value in vars(entity_layout).items()
           if name.startswith(("FIELD_", "PAGE_", "SECTION_"))},
        "SensorDeviceClass": SimpleNamespace(TEMPERATURE="temperature"),
        "SENSOR_MAP": _SENSOR_MAP,
        "get_parameter_value": get_parameter_value,
        "is_unavailable_oxygen": is_unavailable_oxygen,
        "is_unavailable_temperature": is_unavailable_temperature,
    }
    load_functions(
        "entity_recommendations.py",
        {"recommended_disabled_entities"},
        scope,
    )
    return scope["recommended_disabled_entities"]


def choice(platform, key):
    suffix = key.lower()
    translation_key = None
    if platform == "sensor":
        translation_key = _SENSOR_MAP[key].get("translation_key")
    elif platform == "number":
        suffix = _DEFINITIONS["skzp_control.number"].NUMBER_DESCRIPTIONS[key]["unique_suffix"]
    elif platform == "select":
        suffix = next(desc.unique_suffix for desc in _DEFINITIONS["skzp_control.select"].SELECT_DESCRIPTIONS
                      if desc.data_key == key)
    elif platform == "switch":
        suffix = next(desc.unique_suffix for desc in _DEFINITIONS["skzp_control.switch"].SWITCH_DESCRIPTIONS
                      if desc.data_key == key)
    page, section, field, order = entity_location(platform, translation_key or suffix)
    return EntityChoice(platform, key, suffix, page, section, field, order, translation_key)


class RecommendationTests(unittest.TestCase):
    def test_return_protection_recommendations(self):
        recommend = load_recommendations()
        choices = [
            choice("number", "C030"),
            choice("switch", "C031"),
            choice("number", "CH1ReturnTempCmd"),
            choice("switch", "CH1ReturnProtAct"),
        ]
        expected = {item.selection_id for item in choices}
        choices.append(choice("sensor", "CH1ReturnTempAct"))
        for data in (
            {"C031": "0", "CH1ReturnTempAct": "3000"},
            {"CH1ReturnProtAct": "Off", "CH1ReturnTempAct": "3000"},
            {"CH1ReturnProtAct": "off"},
            {"C031": "1", "CH1ReturnTempAct": "30000"},
            {"CH1ReturnProtAct": "On", "CH1ReturnTempAct": 30000},
        ):
            with self.subTest(data=data):
                disabled = expected.copy()
                if is_unavailable_temperature(data.get("CH1ReturnTempAct")):
                    disabled.add("sensor:CH1ReturnTempAct")
                self.assertEqual(recommend(choices, data), disabled)
        for data in (
            {"C031": "1", "CH1ReturnTempAct": "3000"},
            {"CH1ReturnProtAct": "On", "CH1ReturnTempAct": "3000"},
            {},
        ):
            with self.subTest(data=data):
                self.assertEqual(recommend(choices, data), set())

    def test_missing_temperatures_disable_related_entities(self):
        recommend = load_recommendations()
        choices = [
            choice("sensor", "BoilerTempAct"),
            choice("binary_sensor", "DevStatus_outBuffer"),
            choice("sensor", "D201"),
            choice("sensor", "D202"),
            choice("switch", "D200"),
            choice("number", "D203"),
            choice("sensor", "DHWTempAct"),
            choice("number", "DHWTempCmd"),
            choice("select", "DHWMode"),
        ]
        data = {
            "BoilerTempAct": 30000,
            "D201": 30000,
            "D202": 30000,
            "DHWTempAct": 30000,
        }
        disabled = recommend(choices, data)
        self.assertIn("sensor:BoilerTempAct", disabled)
        self.assertIn("binary_sensor:DevStatus_outBuffer", disabled)
        self.assertIn("number:D203", disabled)
        self.assertIn("switch:D200", disabled)
        self.assertIn("number:DHWTempCmd", disabled)
        self.assertNotIn("select:DHWMode", disabled)

    def test_burner_mode_selects_matching_parameter_group(self):
        recommend = load_recommendations()
        choices = [
            choice("select", "BuMode"),
            choice("number", "BuIntFeedTime"),
            choice("number", "BuModulMin"),
            choice("number", "BuOptFdrFTime"),
        ]
        automatic = recommend(choices, {"BuMode": "Auto"})
        interval = recommend(choices, {"BuMode": "Interwal"})
        self.assertIn("number:BuIntFeedTime", automatic)
        self.assertNotIn("number:BuModulMin", automatic)
        self.assertNotIn("number:BuIntFeedTime", interval)
        self.assertIn("number:BuModulMin", interval)
        self.assertIn("number:BuOptFdrFTime", interval)

    def test_missing_supply_and_room_temperature_follow_the_circuit_for_both_models(self):
        recommend = load_recommendations()
        for supply, room, gain, setpoint, comfort in (
            ("C006", "C008", "C024", "C027", "C013"),
            ("CH1MixTempAct", "CH1RoomTempAct", "CH1MixGain", "CH1MixTempBase", "CH1RoomTempCom"),
        ):
            with self.subTest(supply=supply):
                affected = [
                    choice("sensor", supply),
                    choice("sensor", "C007"),
                    choice("sensor", room),
                    choice("number", gain),
                    choice("number", setpoint),
                    choice("number", comfort),
                ]
                choices = affected + [
                    choice("binary_sensor", "DevStatus_outCH1"),
                    choice("number", "C124"),
                ]
                self.assertEqual(
                    recommend(choices, {supply: 30000, room: 30000}),
                    {item.selection_id for item in affected},
                )

    def test_fuel_time_and_power_are_recommended_but_need_selection_on_upgrade(self):
        choices = [choice("sensor", "fuel_time_remaining"), choice("sensor", "fuel_input_power")]
        data = {"B062": "783", "Bu24hFuel": "2385", "BuActualFuel": "200", "BuFuelCaloric": "49"}
        self.assertEqual(load_recommendations()(choices, data), set())
        self.assertEqual(
            disabled_entity_ids({"known_entities": ["sensor:BoilerTempAct"]}, choices),
            {item.selection_id for item in choices},
        )
