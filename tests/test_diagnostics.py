import sys
import time
import types
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import support  # noqa: F401
from skzp_control.coordinator import SkzpCoordinator

# Atrapa modułu diagnostyki HA: ukrywa wskazane klucze jak async_redact_data.
diagnostics_stub = types.ModuleType("homeassistant.components.diagnostics")
diagnostics_stub.async_redact_data = lambda data, keys: {
    key: "**REDACTED**" if key in keys else value for key, value in data.items()}
sys.modules["homeassistant.components.diagnostics"] = diagnostics_stub
from skzp_control.diagnostics import async_get_config_entry_diagnostics  # noqa: E402

DEV_TYPE = "SKZP-05S_V5.71"


def coordinator(options=None):
    hass = SimpleNamespace(config=SimpleNamespace(language="pl"),
                           config_entries=SimpleNamespace(async_get_entry=lambda _: None))
    return SkzpCoordinator(hass, "host", 1, "entry", options or {})


class FirstFrameAndFirmwareLogTests(unittest.TestCase):
    def test_first_frame_names_model_and_firmware(self):
        client = coordinator()
        client.data["DevType"] = DEV_TYPE
        with self.assertLogs("skzp_control.coordinator", "INFO") as logs:
            client._mark_data_received()
        self.assertEqual([record.getMessage() for record in logs.records],
                         ["[SKZP Control] host:1 — Received the first controller data frame: "
                          "SKZP-05S, firmware 5.71."])

    def test_first_frame_entry_comes_before_alarms_from_the_same_frame(self):
        import ast
        import inspect
        import textwrap
        tree = ast.parse(textwrap.dedent(inspect.getsource(SkzpCoordinator._read_loop)))
        calls = [node.args[0].attr for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and ast.unparse(node.func) == "self._run_step"]
        self.assertLess(calls.index("_mark_data_received"), calls.index("_log_alarm_changes"))

    def test_first_frame_without_device_type_keeps_short_message(self):
        client = coordinator()
        with self.assertLogs("skzp_control.coordinator", "INFO") as logs:
            client._mark_data_received()
        self.assertTrue(logs.records[0].getMessage().endswith("first controller data frame."))

    def test_firmware_change_is_logged_once_per_new_device_type(self):
        client = coordinator()
        with self.assertNoLogs("skzp_control.coordinator", "DEBUG"):
            # Przed utworzeniem encji i przy tym samym DevType nic nie logujemy.
            client._log_device_type_change({"DevType": "SKZP-05S_V5.70"})
            client.platform_device_type = "SKZP-05S_V5.70"
            client._log_device_type_change({"DevType": "SKZP-05S_V5.70"})
            client._log_device_type_change({"DevType": " "})
        with self.assertLogs("skzp_control.coordinator", "INFO") as logs:
            for _ in range(3):
                client._log_device_type_change({"DevType": DEV_TYPE})
        self.assertEqual([record.getMessage() for record in logs.records], [
            "[SKZP Control] host:1 — Controller firmware changed: SKZP-05S_V5.70 → SKZP-05S_V5.71. "
            "Reload the integration to update entities."])


class DiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_diagnostics_include_state_and_settings_without_secrets(self):
        client = coordinator()
        client.data.update({"DevType": DEV_TYPE, "DevId": "secret_id", "DevPin": "secret_pin",
                            "Token": "secret_token", "Alarms": "CA", "TimeStamp": "15-10-00"})
        client._last_data_received = time.monotonic() - 2
        client.profile_import_active = True
        entry = SimpleNamespace(entry_id="entry", options={
            "clock_issue": True, "no_data_timeout": 30,
            "disabled_entities": ["a"], "known_entities": ["b"]})
        hass = SimpleNamespace(data={"skzp_control": {"entry": client}})
        with patch("skzp_control.diagnostics.dt_util.now",
                   return_value=datetime(2026, 12, 20, 15, 0, 0)):
            result = await async_get_config_entry_diagnostics(hass, entry)
        self.assertEqual(result["model"], "SKZP-05S")
        self.assertFalse(result["available"])
        self.assertAlmostEqual(result["last_data_age_seconds"], 2, delta=0.5)
        self.assertEqual(result["active_alarms"], ["boiler_overheat", "flame_loss"])
        self.assertEqual((result["controller_time"], result["clock_offset_seconds"]), ("15:10:00", 600))
        self.assertTrue(result["profile_sending"])
        self.assertFalse(result["panel_connection_indicator"])
        self.assertEqual(result["options"], {"clock_issue": True, "no_data_timeout": 30})
        for key in ("DevId", "DevPin", "Token"):
            self.assertEqual(result["controller_data"][key], "**REDACTED**")
        self.assertNotIn("secret", str(result))

    async def test_diagnostics_before_first_frame(self):
        client = coordinator()
        hass = SimpleNamespace(data={"skzp_control": {"entry": client}})
        result = await async_get_config_entry_diagnostics(hass, SimpleNamespace(options={}, entry_id="entry"))
        self.assertIsNone(result["last_data_age_seconds"])
        self.assertEqual(result["active_alarms"], [])
        self.assertIsNone(result["clock_offset_seconds"])
        self.assertFalse(result["profile_sending"])

    async def test_diagnostics_show_panel_indicator_option(self):
        client = coordinator({"panel_connection_indicator": True})
        hass = SimpleNamespace(data={"skzp_control": {"entry": client}})
        result = await async_get_config_entry_diagnostics(hass, SimpleNamespace(options={}, entry_id="entry"))
        self.assertTrue(result["panel_connection_indicator"])
