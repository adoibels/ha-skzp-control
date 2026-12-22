"""Walidacja modeli i informacji o urządzeniu."""
import ast
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import support
from support import ROOT
from skzp_control.device import (
    SUPPORTED_DEVICE_MODELS,
    build_device_info,
    detect_device_model,
    detect_firmware_version,
    detect_supported_device_model,
)


def load(filename, name):
    tree = ast.parse((ROOT / filename).read_text(encoding='utf-8-sig'))
    node = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    future = ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)
    module = ast.fix_missing_locations(ast.Module(body=[future, node], type_ignores=[]))
    env = {'SUPPORTED_DEVICE_MODELS': SUPPORTED_DEVICE_MODELS, 'DOMAIN': 'skzp_control'}
    exec(compile(module, filename, 'exec'), env)
    return env[name]


class ModelValidationTests(unittest.IsolatedAsyncioTestCase):
    def test_model_detection_requires_a_full_name(self):
        for dev_type, expected in (
            ("SKZP-05S_V5.71_2026-06-03", "SKZP-05S"),
            ("skzp-05pw 6.08", "SKZP-05PW"),
            ("SKZP-05S_V6.08", "SKZP-05S"),
            ("SKZP-05PW_V5.71", "SKZP-05PW"),
            ("SKZP-05", "SKZP"),
            ("SKZP-05_V5.71_2026-06-03", "SKZP"),
            ("SKZP-05 6.08", "SKZP"),
            ("SKZP-05T_V7.08", "SKZP-05T"),
            ("BAZA_V7.05", "SKZP-05T"),
            ("baza 7.05", "SKZP-05T"),
            ("BAZA_V6.08", "SKZP"),
            ("BAZA", "SKZP"),
            ("SKZP-02_V2.50", "SKZP"),
            ("SKZP-04_V2.30", "SKZP"),
            ("OTHER_V6.08", "SKZP"),
        ):
            with self.subTest(dev_type=dev_type):
                self.assertEqual(detect_device_model(dev_type), expected)

        for dev_type, version, dated_version in (
            ("SKZP-05PW_6.08_2026-11-29", "6.08", "6.08 (2026-11-29)"),
            ("SKZP-05PW_V6.08A_2026-11-29", "6.08A", "6.08A (2026-11-29)"),
            ("BAZA_V7.04E_TECHNIX", "7.04E", "7.04E"),
            ("BAZA_V7.05_TECHNIX", "7.05", "7.05 (2026-03-31)"),
            ("BAZA_V7.05_2026-04-01_TECHNIX", "7.05", "7.05 (2026-04-01)"),
            ("BAZA_V7.05A_TECHNIX", "7.05A", "7.05A"),
            ("OTHER_V7.05", "7.05", "7.05"),
        ):
            with self.subTest(dev_type=dev_type):
                self.assertEqual(detect_firmware_version(dev_type), dated_version)
                self.assertEqual(detect_firmware_version(dev_type, include_date=False), version)

    def test_controller_requires_version_for_its_model(self):
        cases = (
            ("SKZP-02S_V2.50", "SKZP-02S"),
            ("SKZP-02T_2.50", "SKZP-02T"),
            ("SKZP-04P_V3.08", "SKZP-04P"),
            ("SKZP-04P_V3.16", "SKZP-04P"),
            ("SKZP-05S_V5.71", "SKZP-05S"),
            ("SKZP-05PW_6.08", "SKZP-05PW"),
            ("BAZA_V7.05", "SKZP-05T"),
            ("BAZA 7.05", "SKZP-05T"),
            ("BAZA_V7.04E_TECHNIX", "SKZP-05T"),
            ("BAZA_V6.08E_TECHNIX", "SKZP"),
            ("BAZA_V7.04E2_TECHNIX", "SKZP"),
            ("SKZP-05T_V7.05", "SKZP-05T"),
            ("BAZA", "SKZP"),
            ("BAZA_V7", "SKZP"),
            ("BAZA_V6.08", "SKZP"),
            ("BAZA_V8.05", "SKZP"),
            ("SKZP-05T_V6.08", "SKZP"),
            ("SKZP-05_V5.71", "SKZP"),
            ("SKZP-05 6.08", "SKZP"),
            ("SKZP-02S_V3.08", "SKZP"),
            ("SKZP-04P_V2.39", "SKZP"),
            ("SKZP-05S_V6.08", "SKZP"),
            ("SKZP-05PW_V5.71", "SKZP"),
            ("SKZP-05S_V5", "SKZP"),
            ("SKZP-05_V7.08", "SKZP"),
            ("OTHER_V6.08", "SKZP"),
            *((model, "SKZP") for model in SUPPORTED_DEVICE_MODELS),
        )
        for dev_type, expected in cases:
            with self.subTest(dev_type=dev_type):
                self.assertEqual(detect_supported_device_model(dev_type), expected)

    def test_device_info_preserves_identity_and_firmware(self):
        cases = (
            *((f"{model}_V5.71_2026-10-04", f"Sterownik {model}", model, "5.71 (2026-10-04)")
              for model in SUPPORTED_DEVICE_MODELS if model != "SKZP-05T"),
            ("BAZA_V7.05_TECHNIX", "SKZP-05 Technix", "SKZP-05 Technix", "7.05 (2026-03-31)"),
            ("BAZA_V7.04E_TECHNIX", "SKZP-05 Technix", "SKZP-05 Technix", "7.04E"),
        )
        # Model nie zależy od języka i nie powtarza słowa „Sterownik” z nazwy.
        for dev_type, name, model, version in cases:
            with self.subTest(dev_type=dev_type):
                client = SimpleNamespace(
                    entry_id='entry',
                    data={'DevType': dev_type},
                    translate=Mock(side_effect=lambda key, model: f"Sterownik {model}"),
                )
                with patch('skzp_control.device.DeviceInfo', side_effect=SimpleNamespace) as constructor:
                    info = build_device_info(client)

                constructor.assert_called_once_with(
                    identifiers={('skzp_control', 'entry')},
                    name=name,
                    manufacturer='Timel',
                    model=model,
                    sw_version=version,
                )
                self.assertIsInstance(info, SimpleNamespace)
                self.assertEqual(info.identifiers, {('skzp_control', 'entry')})
                self.assertEqual(info.sw_version, version)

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
                    model=model,
                )
                self.assertIsInstance(info, SimpleNamespace)
                self.assertFalse(hasattr(info, 'sw_version'))

    def test_number_rejects_all_unknown_models(self):
        descriptions = load('number.py', 'get_number_descriptions')
        for model in ('SKZP', 'unknown', '', None):
            with self.subTest(model=model):
                self.assertEqual(descriptions(model, {"DevType": "SKZP-05S_V5.70"}), {})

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
