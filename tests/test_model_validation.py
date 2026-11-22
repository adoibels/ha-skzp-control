"""Walidacja modeli i informacji o urządzeniu."""
import ast
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import support
from support import ROOT
from skzp_control.device import SUPPORTED_DEVICE_MODELS, build_device_info


def load(filename, name):
    tree = ast.parse((ROOT / filename).read_text(encoding='utf-8-sig'))
    node = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    future = ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)
    module = ast.fix_missing_locations(ast.Module(body=[future, node], type_ignores=[]))
    env = {'SUPPORTED_DEVICE_MODELS': SUPPORTED_DEVICE_MODELS, 'DOMAIN': 'skzp_control'}
    exec(compile(module, filename, 'exec'), env)
    return env[name]


class ModelValidationTests(unittest.IsolatedAsyncioTestCase):
    def test_device_info_preserves_identity_and_firmware(self):
        for model in SUPPORTED_DEVICE_MODELS:
            with self.subTest(model=model):
                name = f'Sterownik {model}'
                client = SimpleNamespace(
                    entry_id='entry',
                    data={'DevType': f'{model}_V5.71_2026-10-04'},
                    translate=Mock(return_value=name),
                )
                with patch('skzp_control.device.DeviceInfo', side_effect=SimpleNamespace) as constructor:
                    info = build_device_info(client)

                constructor.assert_called_once_with(
                    identifiers={('skzp_control', 'entry')},
                    name=name,
                    manufacturer='Timel',
                    model=name,
                    sw_version='5.71 (2026-10-04)',
                )
                client.translate.assert_called_once_with('common.controller_name', model=model)
                self.assertIsInstance(info, SimpleNamespace)
                self.assertEqual(info.identifiers, {('skzp_control', 'entry')})
                self.assertEqual(info.sw_version, '5.71 (2026-10-04)')

    def test_device_info_omits_unrecognized_firmware(self):
        for data, model in (({'DevType': 'SKZP-05S'}, 'SKZP-05S'), ({}, 'SKZP')):
            with self.subTest(data=data):
                client = SimpleNamespace(
                    entry_id='other-entry', data=data,
                    translate=Mock(return_value=f'Controller {model}'),
                )
                with patch('skzp_control.device.DeviceInfo', side_effect=SimpleNamespace) as constructor:
                    info = build_device_info(client)

                constructor.assert_called_once_with(
                    identifiers={('skzp_control', 'other-entry')},
                    name=f'Controller {model}',
                    manufacturer='Timel',
                    model=f'Controller {model}',
                )
                self.assertIsInstance(info, SimpleNamespace)
                self.assertFalse(hasattr(info, 'sw_version'))

    def test_number_rejects_all_unknown_models(self):
        descriptions = load('number.py', 'get_number_descriptions')
        for model in ('SKZP', 'unknown', '', None):
            with self.subTest(model=model):
                self.assertEqual(descriptions(model, 'SKZP-05S_V5.70'), {})

    def test_choices_reject_unknown_model_before_platform_imports(self):
        choices = load('config_entity_selection.py', 'build_entity_choices')
        self.assertEqual(choices('unknown', {'DevType': 'unknown', 'D203': 60}), [])
        self.assertEqual(choices('SKZP', {'D203': 60}), [])
        self.assertEqual(choices('SKZP-05S', None), [])

    async def test_options_validate_live_client_model(self):
        context = load('config_flow.py', '_async_get_device_context')
        for model in ('SKZP', 'unknown', 'SKZP-05S'):
            data = {'DevType': model, 'D203': 60}
            client = SimpleNamespace(model=model, data=data)
            flow = SimpleNamespace(hass=SimpleNamespace(data={'skzp_control': {'entry': client}}), config_entry=SimpleNamespace(entry_id='entry'))
            actual_model, actual_data = await context(flow)
            self.assertEqual(actual_model, model)
            if model in SUPPORTED_DEVICE_MODELS:
                self.assertEqual(actual_data, data)
                self.assertIsNot(actual_data, data)
            else:
                self.assertIsNone(actual_data)
