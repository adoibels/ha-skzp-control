"""Testy metadanych dekodera sensorów i przeliczania wartości."""
import ast
import math
import json
import re
from string import Formatter
import unittest
from helpers import load_function, load_functions, definition_modules, translation_strings
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import support
from skzp_control import localization, profiles
from skzp_control.entity_layout import entity_location
from skzp_control.parameter_resolver import (
    get_parameter_value,
    is_parameter_supported,
)
from skzp_control.value_decoder import (
    decode_alarms, decode_devstatus_fan, decode_devstatus_mode,
    decode_devstatus_power, get_active_alarms,
)


class DecodingTests(unittest.TestCase):
    def test_special_decoders(self):
        self.assertEqual(decode_devstatus_mode('PRA050075'), 'operating')
        self.assertEqual(decode_devstatus_power('PRA050075'), 50)
        self.assertEqual(decode_devstatus_fan('PRA050075'), 75)
        self.assertIsNone(decode_devstatus_mode('XX'))
        self.assertIsNone(decode_devstatus_power('PRAxxx075'))
        self.assertIsNone(decode_devstatus_fan('PRA050101'))

    def test_alarms(self):
        self.assertEqual(get_active_alarms('ARS'), ['boiler_overheat', 'piston_blocked'])
        self.assertEqual(decode_alarms('ARS'), 2)
        self.assertEqual(decode_alarms(''), None)

    def test_numeric_dividers_and_text(self):
        convert = load_function('sensor.py', '_apply_divider', {'math': math, 'Any': object})
        for raw, divider, precision, numeric, expected in (
            ('1234', 100, 2, True, 12.34),
            ('125', 10, 1, True, 12.5),
            ('7', None, None, True, 7),
            ('ABC', None, None, False, 'ABC'),
        ):
            entity = SimpleNamespace(_divider=divider, _value_precision=precision, _is_numeric=numeric)
            self.assertEqual(convert(entity, raw), expected)
        entity = SimpleNamespace(_divider=10, _value_precision=1, _is_numeric=True)
        self.assertIsNone(convert(entity, 'invalid'))

    def test_metadata_bindings(self):
        SENSOR_MAP = definition_modules()['skzp_control.sensors_map'].SENSOR_MAP
        self.assertIs(SENSOR_MAP['Alarms']['decoder'], decode_alarms)
        self.assertIs(SENSOR_MAP['DevStatus_Mode']['decoder'], decode_devstatus_mode)
        self.assertIs(SENSOR_MAP['DevStatus_Power']['decoder'], decode_devstatus_power)
        self.assertIs(SENSOR_MAP['DevStatus_Fan']['decoder'], decode_devstatus_fan)
        self.assertIsNone(SENSOR_MAP['BoilerTempAct'].get('decoder'))
        for key, translation_key in {
                'AN01': 'oxygen', 'K003': 'boiler_reduced_setpoint',
                'DevStatus_Power': 'boiler_power_current',
                'B060': 'fuel_capacity', 'B062': 'fuel_remaining',
                'D201': 'buffer_temp_top', 'D202': 'buffer_temp_bottom',
                'D203': 'buffer_temp_setpoint', 'D204': 'buffer_hysteresis'}.items():
            with self.subTest(key=key):
                self.assertEqual(SENSOR_MAP[key]['translation_key'], translation_key)


class TranslationTests(unittest.TestCase):
    def test_shared_names_keep_original_entity_ids_and_match_in_both_languages(self):
        definitions = definition_modules()
        env = dict(
            entity_translation=localization.entity_translation,
            _decimals_for_step=lambda _step: 0,
            _precision_from_divider=lambda _divider: 0,
            EntityCategory=SimpleNamespace(CONFIG='config', DIAGNOSTIC='diagnostic'),
            SensorDeviceClass=SimpleNamespace(TEMPERATURE='temperature'),
            DIAGNOSTIC_KEYS=set(), DISABLED_BY_DEFAULT_KEYS=set(),
        )
        initializers = {name: load_function(name + '.py', '__init__', dict(env))
                        for name in ('number', 'select', 'switch', 'sensor', 'binary_sensor')}
        client = SimpleNamespace()
        cases = []
        for key, meta in definitions['skzp_control.number'].NUMBER_DESCRIPTIONS.items():
            cases.append(('number', meta['unique_suffix'],
                          (client, SimpleNamespace(entry_id='entry'), key, meta)))
        for desc in definitions['skzp_control.select'].SELECT_DESCRIPTIONS:
            cases.append(('select', desc.unique_suffix, (client, 'entry', desc)))
        for desc in definitions['skzp_control.switch'].SWITCH_DESCRIPTIONS:
            cases.append(('switch', desc.unique_suffix, (client, 'entry', desc.unique_suffix, desc.icon)))
        for key, meta in definitions['skzp_control.sensors_map'].SENSOR_MAP.items():
            cases.append(('sensor', key.lower(), (client, 'entry', key, meta)))
        for output in ('CH1', 'CH2', 'CH3', 'Feeder', 'DHW', 'Circ', 'Buffer', 'Heater'):
            key = f'DevStatus_out{output}'
            cases.append(('binary_sensor', key.lower(), (client, 'entry', key, 10)))
        translations = {
            language: json.loads((support.ROOT / f'translations/{language}.json').read_text(encoding='utf-8'))
            for language in ('pl', 'en')}
        for platform, suffix, args in cases:
            with self.subTest(platform=platform, suffix=suffix):
                entity = SimpleNamespace(_init_pending_change=lambda: None)
                initializers[platform](entity, *args)
                self.assertEqual(entity._attr_unique_id, 'entry_' + suffix)
                for language, strings in translations.items():
                    record = strings['entity'][platform][entity._attr_translation_key]
                    name = record['name'].format(**entity._attr_translation_placeholders)
                    self.assertNotIn('{', name)
                    if platform != 'sensor' or suffix not in {
                            key.lower() for key in definitions['skzp_control.sensors_map'].DIAGNOSTIC_SENSORS}:
                        option = localization.selection_translation_key(entity._attr_translation_key)
                        self.assertIn(option, strings['selector']['entity_selection']['options'])
                    if 'number' in entity._attr_translation_placeholders:
                        prefix = 'CO' if language == 'pl' else 'CH'
                        self.assertTrue(name.startswith(prefix + entity._attr_translation_placeholders['number'] + ' '))

    def test_technix_operation_names_are_used_in_entities_and_profiles(self):
        modules = definition_modules()
        number = modules["skzp_control.number"]
        initialize = load_function("number.py", "__init__", {
            "entity_translation": localization.entity_translation,
            "_decimals_for_step": lambda step: 1,
            "EntityCategory": SimpleNamespace(CONFIG="config"),
        })
        names = {
            "BuIntFeedTime": ("feed_time", "Podawanie", "Feed time", "Praca Podawanie"),
            "BuIntBreakTime": ("break_time", "Przerwa", "Pause time", "Praca Przerwa"),
        }
        with patch.dict("sys.modules", modules):
            for model, identity, translation_prefix in (
                ("SKZP-05T", "BAZA_V7.05_TECHNIX", "work"),
                ("SKZP-05S", "SKZP-05S_V5.71", "interval"),
            ):
                client = SimpleNamespace(
                    model=model, data={"DevType": identity, **dict.fromkeys(names, "20")},
                    translate=lambda key, **kwargs: key,
                )
                definitions = number.get_number_descriptions(model, client.data)
                catalog = profiles.setting_catalog(client)
                for key, (suffix, label_pl, label_en, name_pl) in names.items():
                    with self.subTest(model=model, key=key):
                        entity = SimpleNamespace(_init_pending_change=lambda: None)
                        initialize(entity, client, SimpleNamespace(entry_id="entry"), key, definitions[key])
                        translation_key = f"{translation_prefix}_{suffix}"
                        self.assertEqual(entity._attr_unique_id, f"entry_interval_{suffix}")
                        self.assertEqual(entity._attr_translation_key, translation_key)
                        self.assertEqual(catalog[key].name(client), f"entity.number.{translation_key}.name")
                        if model == "SKZP-05T":
                            for lang, label, name in (
                                ("pl", label_pl, name_pl), ("en", label_en, f"Operation {label_en}"),
                            ):
                                strings = translation_strings(lang)
                                option_id = localization.selection_translation_key(translation_key)
                                self.assertEqual(option_id, suffix)
                                self.assertEqual(strings["selector"]["entity_selection"]["options"][option_id], label)
                                self.assertEqual(strings["entity"]["number"][translation_key]["name"], name)

    def test_frontend_translations_have_no_markup_tags(self):
        """Znaczniki odrzucają frontend (INVALID_TAG) i hassfest, a adresy – hassfest."""
        def strings(node, path):
            if isinstance(node, dict):
                for key, value in node.items():
                    yield from strings(value, f"{path}.{key}")
            elif isinstance(node, str):
                yield path, node
        for language in ('pl', 'en'):
            raw = json.loads((support.ROOT / f'translations/{language}.json').read_text(encoding='utf-8'))
            for section, content in raw.items():
                for path, text in strings(content, section):
                    with self.subTest(language=language, path=path):
                        self.assertNotIn('<', text)
                        self.assertNotIn('://', text)

    def test_runtime_names_states_and_shared_errors_use_native_translation_cache(self):
        raw = {language: json.loads((support.ROOT / f'translations/{language}.json').read_text(encoding='utf-8'))
                   for language in ('pl', 'en')}
        strings = {language: translation_strings(language) for language in raw}
        self.assertEqual(len(raw['en']['selector']['entity_selection']['options']), 73)
        def flatten(value, prefix):
            result = {}
            for key, item in value.items():
                name = prefix + '.' + key
                if isinstance(item, dict):
                    result.update(flatten(item, name))
                else:
                    result[name] = item
            return result
        base = flatten(raw['en'], 'component.skzp_control')
        localized = flatten(raw['pl'], 'component.skzp_control')
        self.assertLess(set(localized), set(base))
        self.assertNotIn('profile_settings', raw['pl']['options']['step'])
        for key in base.keys() - localized.keys():
            remainder = re.sub(r'\{[A-Za-z_][A-Za-z_0-9]*\}', '', base[key])
            self.assertFalse(any(character.isalnum() for character in remainder), key)
        for key, text in localized.items():
            placeholders = lambda value: {field for _, field, _, _ in Formatter().parse(value) if field}
            self.assertEqual(placeholders(text), placeholders(base[key]), key)
        cache = {'en': base, 'pl': {**base, **localized}}
        hass = SimpleNamespace(config=SimpleNamespace(language='pl'))
        with patch.object(localization, 'async_get_cached_translations',
                          side_effect=lambda _hass, language, *_args: cache.get(language, {})):
            for circuit in (1, 2, 3):
                self.assertEqual(localization.translate(hass, f'entity.number.ch{circuit}_mixer_gain.name'),
                                 f'CO{circuit} Mieszacz Wzmocnienie')
                self.assertEqual(localization.translate(hass, f'entity.switch.ch{circuit}_mixer.name', language='en'),
                                 f'CH{circuit} Mixer')
            self.assertEqual(localization.translate(hass, 'entity.sensor.c109.name'),
                             'CO2 Reg. pokojowy Temp. docelowa')
            self.assertEqual(localization.translate(hass, 'entity.sensor.controller_status.state.off'),
                             'Wyłączony')
            self.assertEqual(localization.translate(hass, 'entity.sensor.active_alarms.name'),
                             'Aktywne alarmy')
            self.assertEqual(localization.translate(hass, 'entity.sensor.fuel_capacity.name'),
                             'Paliwo Pojemność zasobnika')
            self.assertEqual(localization.translate(hass, 'entity.sensor.boiler_power_current.name'),
                             'Kocioł Moc aktualna')
            self.assertEqual(localization.translate(hass, 'entity.sensor.boiler_power_current.name', language='en'),
                             'Boiler Current power')
            self.assertEqual(localization.translate(hass, 'entity.binary_sensor.devstatus_outdhw.name'),
                             'CWU Pompa')
            self.assertEqual(localization.translate(hass, 'entity.binary_sensor.devstatus_outheater.name', language='en'),
                             'Heater')
            self.assertEqual(localization.translate(hass, 'entity.select.ch2_mode.state.active'), 'Aktywny')
            for circuit in (1, 2):
                self.assertEqual(localization.translate(hass, f'entity.number.weather_stop_temp_ch{circuit}.name'),
                                 f'CO{circuit} Reg. pogodowy Temp. wył. obiegu')
            for circuit in (1, 2, 3):
                self.assertEqual(localization.profile_page_title(hass, f'ch{circuit}'), f'Obieg CO{circuit}')
            message = localization.translate(hass, 'options.error.profile_invalid_pair')
            self.assertTrue(message.startswith('Wartość minimalna nie może być większa'))
            self.assertNotIn('profile_invalid_pair', strings['pl']['common'])
            for language, value in strings.items():
                self.assertNotIn('profile_table_edited', value['common'])
                self.assertNotIn('ch2', value['options']['step'])
                self.assertNotIn('profile_preview', value['options']['step'])
                self.assertIn('profile_settings', value['options']['step'])


class FuelTimeSensorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        metadata = definition_modules()['skzp_control.sensors_map'].SENSOR_MAP
        self.now = 100_000.0
        class SensorBoundary(SimpleNamespace):
            async def async_added_to_hass(self):
                self._handle_data_update(None)

        env = dict(
            SkzpSensor=SensorBoundary, RestoreEntity=object, math=math,
            callback=lambda function: function,
            time=lambda: self.now,
            RestoredExtraData=lambda data: SimpleNamespace(as_dict=lambda: data),
            SENSOR_MAP=metadata, get_parameter_value=get_parameter_value,
            decode_devstatus_mode=decode_devstatus_mode,
        )
        load_function('sensor.py', '_fuel_number', env)
        SensorBoundary._mark_unavailable = load_function('sensor.py', '_mark_unavailable', env)
        path = support.ROOT / 'sensor.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        tree.body = [
            node for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module == '__future__'
            or isinstance(node, ast.ClassDef) and node.name == 'SkzpFuelTimeSensor'
        ]
        exec(compile(tree, str(path), 'exec'), env)
        self.sensor_class = env['SkzpFuelTimeSensor']

    def sensor(self, raw, daily, mode='PRA', restored=None):
        return self.sensor_class(
            _client=SimpleNamespace(
                data={'B062': raw, 'Bu24hFuel': daily, 'DevStatus': mode}, available=True
            ),
            async_get_last_extra_data=AsyncMock(return_value=restored),
            async_write_ha_state=Mock(),
        )

    def test_fuel_time_estimate_uses_daily_consumption(self):
        for raw, daily, expected, available in (
            ('250', '1000', 2.5, True),
            ('125', '400', 3.125, True),
            ('0', '0', 0.0, True),
            ('-20', '1000', 0.0, True),
            ('250', '0', None, True),
            ('250', '-100', None, True),
            ('250', None, None, True),
            ('250', 'nan', None, True),
            ('250', 'inf', None, True),
            ('', '1000', None, False),
            ('inf', '1000', None, False),
        ):
            with self.subTest(raw=raw, daily=daily):
                sensor = self.sensor(raw, daily)
                sensor._handle_data_update(None)
                self.assertEqual(sensor._attr_native_value, expected)
                self.assertEqual(sensor._attr_available, available)

    async def test_fuel_time_survives_inactive_modes_and_restart(self):
        sensor = self.sensor('250', '1000')
        await sensor.async_added_to_hass()
        self.assertEqual(sensor._attr_native_value, 2.5)
        for mode, daily in (
            ('PAU', '950'), ('WYG', '850'), ('STO', '100'), ('OFF', '0'),
        ):
            with self.subTest(mode=mode):
                self.now += 3600
                sensor._client.data.update(DevStatus=mode, Bu24hFuel=daily)
                sensor._handle_data_update(None)
                self.assertEqual(sensor._attr_native_value, 2.5)

        restarted = self.sensor('500', '0', 'STO', sensor.extra_restore_state_data)
        await restarted.async_added_to_hass()
        self.assertEqual(restarted._attr_native_value, 5.0)
        restarted._client.data.update(DevStatus='ROZ', Bu24hFuel='10')
        restarted._handle_data_update(None)
        self.assertEqual(restarted._attr_native_value, 5.0)

        self.now += 2 * 3600
        resumed = self.sensor('500', '200', 'PRA', restarted.extra_restore_state_data)
        await resumed.async_added_to_hass()
        self.assertAlmostEqual(resumed._attr_native_value, 4.47761194)

        self.now += 4 * 3600
        resumed._client.data['Bu24hFuel'] = '500'
        resumed._handle_data_update(None)
        self.assertEqual(resumed._attr_native_value, 4.0)

        self.now += 18 * 3600
        resumed._client.data['Bu24hFuel'] = '2000'
        resumed._handle_data_update(None)
        self.assertEqual(resumed._attr_native_value, 2.5)
        resumed._client.available = False
        resumed._handle_data_update(None)
        self.assertFalse(resumed._attr_available)

    def test_fuel_time_smooths_increases_and_decreases_during_normal_operation(self):
        for raw_daily, hourly_rate, two_hour_rate in (
            ('2385', 26.175, 25.0125),
            ('3200', 30.25, 31.125),
        ):
            with self.subTest(raw_daily=raw_daily):
                sensor = self.sensor('783', '2850')
                sensor._handle_data_update(None)
                self.now += 3
                sensor._client.data['Bu24hFuel'] = raw_daily
                sensor._handle_data_update(None)
                self.assertAlmostEqual(sensor._attr_native_value, 78.3 / 28.5)

                self.now += 3600
                sensor._handle_data_update(None)
                self.assertAlmostEqual(sensor._attr_native_value, 78.3 / hourly_rate)
                self.now += 3600
                sensor._handle_data_update(None)
                self.assertAlmostEqual(sensor._attr_native_value, 78.3 / two_hour_rate)

    async def test_fuel_time_keeps_saved_consumption_during_stop_and_resumes_smoothing(self):
        sensor = self.sensor('783', '2850')
        sensor._handle_data_update(None)
        estimate_before_stop = sensor._attr_native_value
        sensor._client.data.update(DevStatus='STO', Bu24hFuel='2385')
        sensor._handle_data_update(None)

        self.now += 6 * 3600
        sensor._client.data['DevStatus'] = 'PRA'
        sensor._handle_data_update(None)
        self.assertEqual(sensor._attr_native_value, estimate_before_stop)

        sensor._client.data['B062'] = '793'
        sensor._handle_data_update(None)
        self.assertAlmostEqual(sensor._attr_native_value, 79.3 / 28.5)

        self.now += 3600
        sensor._handle_data_update(None)
        self.assertAlmostEqual(sensor._attr_native_value, 79.3 / 26.175)

        self.now += 3600
        restarted = self.sensor('793', '2385', 'MOD', sensor.extra_restore_state_data)
        await restarted.async_added_to_hass()
        self.assertAlmostEqual(restarted._attr_native_value, 79.3 / 26.175)

        self.now += 3600
        restarted._handle_data_update(None)
        self.assertAlmostEqual(restarted._attr_native_value, 79.3 / 25.0125)

    async def test_fuel_time_resumes_smoothing_after_gap_without_stop_status(self):
        for restart in (False, True):
            with self.subTest(restart=restart):
                sensor = self.sensor('783', '2850')
                sensor._handle_data_update(None)
                original_estimate = sensor._attr_native_value

                if restart:
                    self.now += 3 * 3600
                    sensor = self.sensor('783', '2385', 'PRA', sensor.extra_restore_state_data)
                    await sensor.async_added_to_hass()
                else:
                    sensor._client.available = False
                    sensor._handle_data_update(None)
                    self.now += 3 * 3600
                    sensor._client.available = True
                    sensor._client.data.update(Bu24hFuel='2385', DevStatus='')
                    sensor._handle_data_update(None)
                    sensor._client.data['DevStatus'] = 'PRA'

                self.assertEqual(sensor._attr_native_value, original_estimate)
                self.now += 3600
                sensor._handle_data_update(None)
                self.assertAlmostEqual(sensor._attr_native_value, 78.3 / 26.175)
                self.now += 3600
                sensor._handle_data_update(None)
                self.assertAlmostEqual(sensor._attr_native_value, 78.3 / 25.0125)

    def test_fuel_time_without_history_needs_three_hours_of_new_burn(self):
        sensor = self.sensor('240', '0', 'STO')
        sensor._handle_data_update(None)
        sensor._client.data.update(DevStatus='ROZ', Bu24hFuel='10')
        sensor._handle_data_update(None)

        self.now += 3 * 3600 - 1
        sensor._client.data.update(DevStatus='PRA', Bu24hFuel='150')
        sensor._handle_data_update(None)
        self.assertTrue(sensor._attr_available)
        self.assertIsNone(sensor._attr_native_value)
        self.now += 1
        sensor._handle_data_update(None)
        self.assertEqual(sensor._attr_native_value, 2.0)


class SensorDecoderTests(unittest.TestCase):
    def test_calculated_fuel_sensors_are_selectable_only_with_both_source_fields(self):
        metadata = definition_modules()['skzp_control.sensors_map'].SENSOR_MAP
        env = dict(
            SENSOR_MAP=metadata,
            is_parameter_supported=is_parameter_supported,
        )
        load_functions('sensor.py', {'_raw_data_source_key', 'is_sensor_supported'}, env)
        for key, first, second, group in (
            ('fuel_time_remaining', 'B062', 'Bu24hFuel', 'fuel'),
            ('fuel_input_power', 'BuActualFuel', 'BuFuelCaloric', 'boiler'),
        ):
            with self.subTest(key=key):
                self.assertFalse(env['is_sensor_supported']({first: '250'}, key))
                self.assertFalse(env['is_sensor_supported']({second: '1000'}, key))
                self.assertTrue(env['is_sensor_supported']({first: '250', second: '0'}, key))
                self.assertEqual(env['_raw_data_source_key'](key), first)
                self.assertEqual(entity_location('sensor', key)[:3], ('boiler_burner', 'sensors', group))

    def test_fuel_input_power_uses_raw_calorific_value_and_instant_consumption(self):
        env = dict(
            SENSOR_MAP=definition_modules()['skzp_control.sensors_map'].SENSOR_MAP,
            get_parameter_value=get_parameter_value,
            math=math,
        )
        load_function('sensor.py', '_fuel_number', env)
        power = load_function('sensor.py', '_fuel_input_power', env)
        client = SimpleNamespace(data={'BuFuelCaloric': '69', 'BuFuelCorr': '40'})
        self.assertAlmostEqual(power(client, '75'), 5.175)
        self.assertEqual(power(client, '0'), 0)
        self.assertIsNone(power(client, '-1'))
        client.data['BuFuelCaloric'] = ''
        self.assertIsNone(power(client, '75'))

    def test_explicit_decoder_even_if_result_equals_raw(self):
        calls = []
        env = dict(get_parameter_value=lambda data, key:data[key], _raw_data_source_key=lambda key:key,
                   VALUE_FORMATTERS={}, VALUE_PROVIDERS={})
        fn = load_function('sensor.py', '_handle_data_update', env)
        entity = SimpleNamespace(_client=SimpleNamespace(data={'special':'7'},available=True),
            _key='special', _decoder=lambda raw:raw, _is_temperature=False, async_write_ha_state=lambda: calls.append('state'),
            _apply_divider=lambda raw: calls.append('divider'))
        fn(entity, None)
        self.assertEqual(entity._attr_native_value, '7')
        self.assertEqual(calls, ['state'])

    def test_plain_sensor_uses_divider(self):
        env = dict(get_parameter_value=lambda data, key:data[key], _raw_data_source_key=lambda key:key,
                   VALUE_FORMATTERS={}, VALUE_PROVIDERS={})
        fn = load_function('sensor.py', '_handle_data_update', env)
        entity = SimpleNamespace(_client=SimpleNamespace(data={'plain':'123'},available=True),
            _key='plain', _decoder=None, _is_temperature=False, async_write_ha_state=lambda: None,
            _apply_divider=lambda raw:float(raw)/10)
        fn(entity, None)
        self.assertEqual(entity._attr_native_value, 12.3)
