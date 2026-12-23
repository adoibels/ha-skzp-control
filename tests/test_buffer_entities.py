import ast
import asyncio
import logging
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch
from types import SimpleNamespace
from collections.abc import Mapping
from typing import Any
import support
from support import ROOT
from skzp_control.entity_layout import existing_buffer_sensor_keys
from skzp_control.device import SUPPORTED_DEVICE_MODELS, BUFFER_SETTING_KEYS, supports_buffer_setting_reads, supports_buffer_setting_writes, supports_fuel_caloric_write
from skzp_control.entity_layout import EntityChoice, entity_location, is_entity_enabled
from skzp_control.entity_support import (
    EntitySupportContext,
    should_create_sensor,
)


from helpers import definition_modules, load_functions, load_function, load_flow
from dataclasses import dataclass
from unittest import TestCase
from skzp_control import device, entity_layout, parameter_resolver, profiles
from skzp_control.parameter_resolver import is_parameter_definition_supported, resolve_parameter_write_key, resolve_parameter_write_value


class BufferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.registry=Mock()
        self.registered=set()
        self.registry.async_get_entity_id.side_effect=lambda domain,platform,uid: ('sensor.renamed' if (domain,platform,uid) in self.registered else None)
        self.patch=patch('skzp_control.entity_layout.er.async_get',return_value=self.registry,create=True)
        self.patch.start();self.addCleanup(self.patch.stop)
        self.env=dict(__package__='skzp_control',SUPPORTED_DEVICE_MODELS=SUPPORTED_DEVICE_MODELS,BUFFER_SETTING_KEYS=BUFFER_SETTING_KEYS,
            supports_buffer_setting_reads=supports_buffer_setting_reads,
            supports_buffer_setting_writes=supports_buffer_setting_writes,
            supports_fuel_caloric_write=supports_fuel_caloric_write,
            existing_buffer_sensor_keys=existing_buffer_sensor_keys,
            DOMAIN='skzp_control',DIAGNOSTIC_KEYS=set(),
            get_sensor_descriptions=lambda _: {
                'D203': {'translation_key': 'buffer_temp_setpoint'},
                'D204': {'translation_key': 'buffer_hysteresis'},
            },
            is_sensor_supported=lambda data,key:key in data,
            is_entity_enabled=is_entity_enabled,
            SkzpSensor=lambda client,entry,key,meta:key,
            _LOGGER=logging.getLogger('buffer-test'),EntityChoice=EntityChoice,
            entity_location=entity_location,Mapping=Mapping,Any=Any,
            EntitySupportContext=EntitySupportContext,
            should_create_sensor=should_create_sensor,
            is_parameter_definition_supported=lambda data,key,descriptions:key in data)
        load_functions('sensor.py',{'async_setup_entry'},self.env)
        load_functions('config_entity_selection.py',{'build_entity_choices'},self.env)
        modules = definition_modules()
        attrs = {
            'sensor':{name:self.env[name] for name in ('DIAGNOSTIC_KEYS','get_sensor_descriptions','is_sensor_supported')},
            'binary_sensor':dict(get_output_descriptions=lambda _: {},is_output_supported=lambda *_:False),
        }
        for name,values in attrs.items():
            mod=types.ModuleType('skzp_control.'+name);mod.__dict__.update(values);modules[mod.__name__]=mod
        self.modules=modules

    async def check(self, identity, retained, expected_sensors, expected_numbers, disabled=()):
        self.registered.update(('sensor','skzp_control',f'entry_{key.lower()}') for key in retained)
        model = device.detect_device_model(identity)
        data=dict(DevType=identity,D203=60,D204=5)
        client=SimpleNamespace(data=data,model=model,host='host',port=1)
        hass=SimpleNamespace(data={'skzp_control':{'entry':client}})
        entry=SimpleNamespace(entry_id='entry',options={
            'disabled_entities':list(disabled),
            'known_entities':[f'{platform}:{key}' for platform,keys in (
                ('sensor',expected_sensors),('number',expected_numbers)) for key in keys],
        })
        kept=existing_buffer_sensor_keys(hass,'entry')
        entities=[]
        await self.env['async_setup_entry'](hass,entry,entities.extend)
        self.assertEqual(set(entities),set(expected_sensors)-{s.split(':')[1] for s in disabled if s.startswith('sensor:')})
        with patch.dict(sys.modules,self.modules):
            choices=self.env['build_entity_choices'](model,data,kept)
        self.assertEqual({c.key for c in choices if c.platform=='sensor'},set(expected_sensors))
        self.assertEqual({c.key for c in choices if c.platform=='number'},set(expected_numbers))
        for c in choices:
            self.assertEqual(c.section,'sensors' if c.platform=='sensor' else 'configuration')
        self.registry.async_remove.assert_not_called()

    async def test_sensor_and_number_variants(self):
        cases = (
            ("nowy wpis", "SKZP-05S_V5.70", [], [], ["D203", "D204"], [], []),
            ("zachowane oba sensory", "SKZP-05S_V5.70", ["D203", "D204"], ["D203", "D204"], ["D203", "D204"], [], []),
            ("zachowany jeden sensor", "SKZP-05S_V5.70", ["D203"], ["D203"], ["D203", "D204"], [], []),
            ("starsze oprogramowanie", "SKZP-05S_V5.65", [], ["D203", "D204"], [], [], []),
            ("wyłączony sensor", "SKZP-05S_V5.70", ["D203"], ["D203"], ["D203", "D204"], ["sensor:D203"], []),
            ("sensor innego wpisu", "SKZP-05S_V5.70", [], [], ["D203", "D204"], [], [("sensor", "skzp_control", "other_d203")]),
            ("odczyt bufora 05PW", "SKZP-05PW_V6.07", [], ["D203", "D204"], [], [], []),
            ("zapis bufora 05PW", "SKZP-05PW_V6.08", [], [], ["D203", "D204"], [], []),
            ("zachowany sensor 05PW", "SKZP-05PW_V6.08", ["D203"], ["D203"], ["D203", "D204"], [], []),
            ("odczyt bufora Technix", "BAZA_V7.04E_TECHNIX", [], ["D203", "D204"], [], [], []),
            ("zapis bufora Technix", "BAZA_V7.05_TECHNIX", [], [], ["D203", "D204"], [], []),
            ("zachowany sensor Technix", "BAZA_V7.05_TECHNIX", ["D203"], ["D203"], ["D203", "D204"], [], []),
        )
        for name, identity, retained, sensors, numbers, disabled, other_entries in cases:
            with self.subTest(case=name):
                self.registered.clear()
                self.registered.update(other_entries)
                self.registry.reset_mock()
                await self.check(identity, retained, sensors, numbers, disabled)

    async def test_technix_shows_supported_controls_and_hides_fuel_sensors(self):
        modules = definition_modules()
        sensor_map = modules["skzp_control.sensors_map"]
        sensor = types.ModuleType("skzp_control.sensor")
        sensor.__dict__.update(
            self.env,
            DEFAULT_DEVICE_MODEL=device.DEFAULT_DEVICE_MODEL,
            SKZP05T_MODEL=device.SKZP05T_MODEL,
            FIELD_FUEL=entity_layout.FIELD_FUEL,
            SENSOR_MAP=sensor_map.SENSOR_MAP,
            DIAGNOSTIC_SENSORS=sensor_map.DIAGNOSTIC_SENSORS,
            DEV_STATUS_MIN_LENGTHS={},
            is_parameter_supported=parameter_resolver.is_parameter_supported,
            is_parameter_definition_supported=is_parameter_definition_supported,
        )
        load_functions("sensor.py", {
            "get_sensor_descriptions", "_raw_data_source_key",
            "is_sensor_supported", "async_setup_entry",
        }, sensor.__dict__)
        modules[sensor.__name__] = sensor
        modules["skzp_control.binary_sensor"] = self.modules["skzp_control.binary_sensor"]
        switch = modules["skzp_control.switch"]
        switch.is_entity_enabled = is_entity_enabled
        switch.SkzpDevicePowerSwitch = Mock(return_value="controller")
        switch.SkzpToggleSwitch = lambda client, entry_id, description: description.data_key

        data = {
            "D200": "1", "D201": "6500", "D202": "4500", "D203": "6000", "D204": "500",
            "BoilerTempAct": "6200", "BoilerTempCmd": "6500", "K006": "1",
            "BuModulMin": "20", "BuModulMax": "100", "BuIntFeedTime": "20", "BuIntBreakTime": "300",
            "BuAirMin": "10", "BuAirMax": "70",
            "BuSbyAirPwr": "30", "BuOptNoFireTime": "5", "DHWPriority": "On",
            "DHWCMode": "Active", "DHWCTempON": "4000", "C012": "1", "C116": "0",
            "C240": "2500", "C220": "1", "C030": "4500", "C031": "1",
            "BuMode": "Interwal", "B060": "100", "B062": "400", "BuTotalFuel": "200",
            "Bu24hFuel": "80", "BuActualFuel": "125", "B026": "1",
            "BuOptPwr": "15", "BuOptFdrEff": "400", "BuFuelCaloric": "49", "BuFuelCorr": "0",
            "BuTimeAboveMax": "10", "BuOptClrPeriod": "5", "BuOptClrTime": "2",
            "ExhaustTempMax": "25000", "B059": "50", "BuAditAir": "10",
            "BuIntAirPwr": "20", "BuOptFdrFTime": "10",
        }
        base_controls = {
            "number:BoilerTempCmd", "select:K006", "number:BuModulMin", "number:BuModulMax",
            "number:BuIntFeedTime", "number:BuIntBreakTime", "number:BuAirMin", "number:BuAirMax",
            "number:BuSbyAirPwr", "number:BuOptNoFireTime",
            "switch:DHWPriority", "select:DHWCMode", "number:DHWCTempON",
            "select:C012", "select:C116", "number:C240", "switch:C220", "number:C030", "switch:C031",
        }
        client = SimpleNamespace(data=data, model="SKZP-05T", host="host", port=1)
        hass = SimpleNamespace(data={"skzp_control": {"entry": client}})
        for version, buffer_writable in (("7.04E", False), ("7.05", True)):
            with self.subTest(version=version):
                data["DevType"] = f"BAZA_V{version}_TECHNIX"
                expected_sensors = {"BoilerTempAct", "D201", "D202"}
                expected_controls = base_controls.copy()
                if buffer_writable:
                    expected_controls.update(("number:D203", "number:D204", "switch:D200"))
                else:
                    expected_sensors.update(("D203", "D204"))
                with patch.dict(sys.modules, modules):
                    choices = self.env["build_entity_choices"](client.model, data)
                self.assertEqual(
                    {choice.selection_id for choice in choices},
                    expected_controls | {f"sensor:{key}" for key in expected_sensors},
                )
                work = [choice for choice in choices if choice.field == entity_layout.FIELD_BURNER_WORK]
                self.assertEqual(
                    [(choice.key, choice.option_id) for choice in work],
                    [
                        ("BuIntFeedTime", "feed_time"),
                        ("BuIntBreakTime", "break_time"),
                        ("BuAirMin", "work_air_min"),
                        ("BuAirMax", "work_air_max"),
                    ],
                )

                # Wcześniejsze zaznaczenie paliwa nie tworzy odfiltrowanych sensorów.
                entry = SimpleNamespace(entry_id="entry", options={
                    "known_entities": list(
                        expected_controls | {f"sensor:{key}" for key in sensor_map.SENSOR_MAP}
                    ),
                })
                sensor_entities = []
                await sensor.async_setup_entry(hass, entry, sensor_entities.extend)
                self.assertEqual(set(sensor_entities), expected_sensors)
                switch_entities = []
                with patch.dict(sys.modules, modules):
                    await switch.async_setup_entry(hass, entry, switch_entities.extend)
                self.assertEqual(set(switch_entities), {
                    key.split(":")[1] for key in expected_controls if key.startswith("switch:")
                })
        switch.SkzpDevicePowerSwitch.assert_not_called()

    async def test_technix_hides_aliases_that_would_be_rejected_at_write(self):
        self.env["is_parameter_definition_supported"] = is_parameter_definition_supported
        number = self.modules["skzp_control.number"]
        number.SkzpNumber = lambda client, entry, key, meta: key
        number.is_entity_enabled = is_entity_enabled
        aliases = {
            "CH1MixValueMin": "10", "CH1MixValueMax": "90",
            "CH1Mode": "Active", "CH1MixActive": "On",
        }
        codes = {"C022": "10", "C023": "90", "C012": "1", "C020": "1"}
        entry = SimpleNamespace(entry_id="entry", options={"known_entities": [
            "number:C022", "number:C023", "number:CH1MixValueMin", "number:CH1MixValueMax",
        ]})
        for identity, settings, expected in (
            ("BAZA_V7.04E_TECHNIX", aliases, set()),
            ("BAZA_V7.05_TECHNIX", aliases, set()),
            ("BAZA_V7.05_TECHNIX", codes, codes.keys()),
            ("BAZA_V7.05_TECHNIX", {**codes, **aliases}, codes.keys()),
            ("BAZA_V7.04E_TECHNIX", {"C012": "Active"}, set()),
            ("SKZP-05S_V5.71", aliases, aliases.keys()),
        ):
            with self.subTest(identity=identity, settings=settings):
                model = device.detect_supported_device_model(identity)
                data = {"DevType": identity, **settings}
                client = SimpleNamespace(model=model, data=data, host="host", port=1)
                hass = SimpleNamespace(data={"skzp_control": {"entry": client}})
                entities = []
                with patch.dict(sys.modules, self.modules):
                    choices = self.env["build_entity_choices"](model, data)
                    catalog = profiles.setting_catalog(client)
                    await number.async_setup_entry(hass, entry, entities.extend)
                self.assertEqual({choice.key for choice in choices}, expected)
                self.assertEqual(catalog.keys(), expected)
                self.assertEqual(
                    set(entities),
                    {choice.key for choice in choices if choice.platform == "number"},
                )

    async def test_setup_does_not_delete_registry_entries(self):
        for version in ("5.65", "5.70"):
            with self.subTest(version=version):
                client = SimpleNamespace(
                    start=AsyncMock(), wait_for_data=AsyncMock(return_value=True), stop=AsyncMock(),
                    no_data_timeout=30, model="SKZP-05S",
                    data={"DevType": f"SKZP-05S_V{version}", "D203": "6000", "D204": "500"})
                env = {**vars(device), "asyncio": asyncio, "DOMAIN": "skzp_control",
                       "CONF_HOST": "host", "CONF_PORT": "port", "CONF_KNOWN_ENTITIES": "known_entities",
                       "DATA_OUTAGES": "skzp_control_outages",
                       "SkzpCoordinator": Mock(return_value=client)}
                load_functions("__init__.py", {"async_setup_entry", "_migrate_entry_title"}, env)
                setup = env["async_setup_entry"]
                hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(
                    async_forward_entry_setups=AsyncMock(), async_update_entry=Mock()))
                entry = SimpleNamespace(entry_id="entry", title="Kotłownia", data={"host": "host", "port": 1},
                    options={"known_entities": ["sensor:D203", "sensor:D204"]})
                env["PLATFORMS"] = ["sensor", "number", "switch"]
                registry_entries = {"sensor.buffer": SimpleNamespace(unique_id="entry_d203")}
                self.registry.entities = registry_entries.copy()
                with patch("homeassistant.helpers.entity_registry.async_get", return_value=self.registry, create=True):
                    self.assertTrue(await setup(hass, entry))
                self.registry.async_remove.assert_not_called()
                self.assertEqual(self.registry.entities, registry_entries)
                hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(entry, env["PLATFORMS"])
                self.assertIs(hass.data["skzp_control"]["entry"], client)
                client.stop.assert_not_awaited()
                hass.config_entries.async_update_entry.assert_not_called()

    def test_setup_adds_port_only_to_automatic_entry_title(self):
        env = {**vars(device), "CONF_HOST": "host", "CONF_PORT": "port"}
        load_functions("__init__.py", {"_migrate_entry_title"}, env)
        for title, host, expected in (
            ("SKZP-05S (172.25.25.10)", "172.25.25.10", "SKZP-05S (172.25.25.10:8899)"),
            ("SKZP-05 Technix (kociol.local)", "kociol.local", "SKZP-05 Technix (kociol.local:8899)"),
            ("SKZP-05S (fd00::10)", "fd00::10", "SKZP-05S ([fd00::10]:8899)"),
            ("SKZP-05S (172.25.25.10:8899)", "172.25.25.10", None),
            ("Kotłownia", "172.25.25.10", None),
        ):
            with self.subTest(title=title):
                hass = SimpleNamespace(config_entries=SimpleNamespace(async_update_entry=Mock()))
                entry = SimpleNamespace(title=title, data={"host": host, "port": 8899})
                env["_migrate_entry_title"](hass, entry)
                if expected is None:
                    hass.config_entries.async_update_entry.assert_not_called()
                else:
                    hass.config_entries.async_update_entry.assert_called_once_with(entry, title=expected)

    async def test_options_pass_existing_registry_sensors(self):
        module, env = load_flow()
        retained = frozenset({"D203"})
        env["existing_buffer_sensor_keys"] = existing = Mock(return_value=retained)
        env["build_entity_choices"] = choices = Mock(return_value=[])
        flow = module.SkzpOptionsFlow()
        flow.hass = SimpleNamespace(data={}, config=SimpleNamespace(language="pl"))
        flow.config_entry = SimpleNamespace(entry_id="entry", options={},
                                            data={"host": "controller", "port": 80})
        data = {"DevType": "SKZP-05S_V5.70", "D203": "6000", "D204": "500"}
        flow._async_get_device_context = AsyncMock(return_value=("SKZP-05S", data))
        await flow.async_step_init()
        existing.assert_called_once_with(flow.hass, "entry")
        choices.assert_called_once_with("SKZP-05S", data, retained)


class BufferSwitchTests(TestCase):
    @patch.dict("sys.modules", definition_modules())
    def test_firmware_filter_and_wire_values(self):
        tree = ast.parse((ROOT / "switch.py").read_text(encoding="utf-8-sig"))
        nodes = [node for node in tree.body if (
            isinstance(node, ast.ClassDef) and node.name == "ToggleSwitchDescription"
            or isinstance(node, ast.FunctionDef) and node.name == "get_switch_descriptions"
            or isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "SWITCH_DESCRIPTIONS"
                for target in node.targets)
        )]
        env = {**vars(device), "dataclass": dataclass,
               "resolve_parameter_write_key": resolve_parameter_write_key}
        future = ast.ImportFrom(module="__future__",
            names=[ast.alias(name="annotations")], level=0)
        exec(compile(ast.fix_missing_locations(ast.Module(
            body=[future, *nodes], type_ignores=[])), "switch.py", "exec"), env)
        for identity, expected in (
            ("SKZP-05S_V5.65", False), ("SKZP-05S_V5.69", False),
            ("SKZP-05S_V5.70", True), ("SKZP-05S_V5.71", True),
            ("SKZP-05_V5.70", False), ("SKZP-05_6.08", False),
            ("SKZP-05PW_V6.00", False), ("SKZP-05PW_V6.06", False),
            ("SKZP-05PW_V6.07", False),
            ("SKZP-05PW_V6.08", True), ("SKZP-05PW_V6.10", True),
            ("SKZP-05PW_V6.99", True), ("SKZP-05PW_V6.100", False),
            ("SKZP-05PW_V5.70", False), ("SKZP-05S_V6.08", False),
            ("SKZP-02S_V5.71", False),
            ("SKZP-05S", False),
            ("BAZA_V7.04E_TECHNIX", False), ("BAZA_V7.05_TECHNIX", True),
            ("BAZA_V7.05A_TECHNIX", True),
            ("BAZA_V7.99_TECHNIX", True), ("BAZA_V7.100_TECHNIX", False),
        ):
            with self.subTest(identity=identity):
                descriptions = env["get_switch_descriptions"](
                    device.detect_device_model(identity), {"DevType": identity})
                self.assertEqual(any(d.data_key == "D200" for d in descriptions), expected)
        description = next(d for d in env["SWITCH_DESCRIPTIONS"] if d.data_key == "D200")
        self.assertEqual((description.on_value, description.off_value), ("1", "0"))
        for value in ("0", "1"):
            self.assertEqual(resolve_parameter_write_key({"D200": value}, "D200"), "D200")
            self.assertEqual(resolve_parameter_write_value("D200", value), value)
        self.assertFalse(is_parameter_definition_supported({}, "D200", {"D200"}))
        self.assertTrue(is_parameter_definition_supported({"D200": "0"}, "D200", {"D200"}))
        self.assertEqual(entity_location("switch", "buffer")[:3],
                         ("dhw_buffer", "configuration", "buffer"))
