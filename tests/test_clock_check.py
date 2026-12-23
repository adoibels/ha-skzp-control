import asyncio
import json
import sys
from importlib import import_module
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import support
from support import ROOT
from skzp_control.clock_check import (
    CLOCK_ISSUE_DELAY_SECONDS,
    ClockDriftMonitor,
    clock_differs,
    clock_issue_id,
    clock_offset_seconds,
    weekday_key,
)
from skzp_control.coordinator import SkzpCoordinator

ir = sys.modules["homeassistant.helpers.issue_registry"]


class ClockOffsetTests(unittest.TestCase):
    def test_offset_is_signed_and_wraps_around_midnight(self):
        now = datetime(2026, 12, 19, 0, 1, 0)
        self.assertEqual(clock_offset_seconds("23:58:00", now), -180)
        self.assertEqual(clock_offset_seconds("00:08:30", now), 450)
        self.assertEqual(
            clock_offset_seconds("15:05:00", datetime(2026, 3, 29, 14, 5)), 3600)
        self.assertEqual(
            clock_offset_seconds("13:05:00", datetime(2026, 3, 29, 14, 5)), -3600)

    def test_tolerance_is_five_minutes(self):
        self.assertFalse(clock_differs(300))
        self.assertFalse(clock_differs(-300))
        self.assertTrue(clock_differs(301))
        self.assertTrue(clock_differs(-301))

    def test_weekday_key(self):
        self.assertEqual(weekday_key(datetime(2026, 12, 19)), "common.clock_weekday_sat")
        self.assertEqual(weekday_key(datetime(2026, 12, 21)), "common.clock_weekday_mon")


class ClockDriftMonitorTests(unittest.TestCase):
    def test_first_correct_reading_clears_issue_left_from_previous_run(self):
        monitor = ClockDriftMonitor()
        self.assertTrue(monitor.update(0, 0))
        self.assertFalse(monitor.active)
        self.assertFalse(monitor.update(10, 5))

    def test_issue_appears_only_after_difference_persists(self):
        monitor = ClockDriftMonitor()
        monitor.update(0, 0)
        self.assertFalse(monitor.update(3600, 100))
        self.assertFalse(monitor.update(3600, 100 + CLOCK_ISSUE_DELAY_SECONDS - 1))
        self.assertTrue(monitor.update(3600, 100 + CLOCK_ISSUE_DELAY_SECONDS))
        self.assertTrue(monitor.active)
        self.assertFalse(monitor.update(3610, 100 + CLOCK_ISSUE_DELAY_SECONDS + 5))

    def test_single_correct_reading_restarts_the_delay(self):
        monitor = ClockDriftMonitor()
        monitor.update(0, 0)
        monitor.update(3600, 100)
        monitor.update(0, 400)
        self.assertFalse(monitor.update(3600, 100 + CLOCK_ISSUE_DELAY_SECONDS))
        self.assertFalse(monitor.active)

    def test_issue_clears_when_difference_returns_within_tolerance(self):
        monitor = ClockDriftMonitor(delay=0)
        self.assertTrue(monitor.update(3600, 0))
        self.assertFalse(monitor.update(-3720, 1))
        self.assertTrue(monitor.update(60, 2))
        self.assertFalse(monitor.active)
        self.assertFalse(monitor.update(0, 3))


class CoordinatorClockIssueTests(unittest.TestCase):
    def setUp(self):
        ir.async_create_issue.reset_mock()
        ir.async_delete_issue.reset_mock()
        entry = SimpleNamespace(title="SKZP-05S (192.168.1.50:8899)")
        self.hass = SimpleNamespace(
            config=SimpleNamespace(language="pl"),
            config_entries=SimpleNamespace(async_get_entry=lambda entry_id: entry))
        self.client = SkzpCoordinator(
            self.hass, "host", 1, "entry", {"clock_issue": True})
        self.now = datetime(2026, 12, 19, 14, 5, 0)

    def check(self, timestamp, monotonic, now=None):
        with patch("skzp_control.coordinator.dt_util.now", return_value=now or self.now), \
                patch("skzp_control.coordinator.time.monotonic", return_value=monotonic):
            self.client._check_controller_clock({"TimeStamp": timestamp})

    def test_creates_issue_with_entry_title_and_clears_it(self):
        self.check("15-05-00", 0)
        self.check("15-06-00", CLOCK_ISSUE_DELAY_SECONDS)
        ir.async_create_issue.assert_called_once()
        args, kwargs = ir.async_create_issue.call_args
        self.assertEqual(args[1:], ("skzp_control", clock_issue_id("entry")))
        self.assertEqual(kwargs["translation_key"], "clock_drift")
        self.assertFalse(kwargs["is_fixable"])
        self.assertEqual(kwargs["severity"], "warning")
        self.assertEqual(kwargs["translation_placeholders"], {
            "name": "SKZP-05S (192.168.1.50:8899)",
            "controller": "15:06",
            "home_assistant": "14:05",
            "weekday": "common.clock_weekday_sat",
        })
        ir.async_delete_issue.assert_not_called()

        # Ta sama minuta nie zmienia tekstu, kolejna minuta go odświeża.
        self.check("15-06-20", CLOCK_ISSUE_DELAY_SECONDS + 5,
                   now=datetime(2026, 12, 19, 14, 5, 20))
        self.assertEqual(ir.async_create_issue.call_count, 1)
        self.check("15-07-00", CLOCK_ISSUE_DELAY_SECONDS + 7,
                   now=datetime(2026, 12, 19, 14, 6, 0))
        self.assertEqual(ir.async_create_issue.call_count, 2)
        self.assertEqual(
            ir.async_create_issue.call_args.kwargs["translation_placeholders"]["controller"],
            "15:07")

        self.check("14-06-00", CLOCK_ISSUE_DELAY_SECONDS + 10)
        ir.async_delete_issue.assert_called_once_with(
            self.hass, "skzp_control", clock_issue_id("entry"))

    def test_logs_issue_creation_and_removal_once(self):
        with self.assertLogs("skzp_control.coordinator", "DEBUG") as logs:
            self.check("14-05-00", 0)
            self.check("15-05-00", 1)
            self.check("15-06-00", 1 + CLOCK_ISSUE_DELAY_SECONDS)
            self.check("15-07-00", 2 + CLOCK_ISSUE_DELAY_SECONDS,
                       now=datetime(2026, 12, 19, 14, 6, 0))
            self.check("14-06-00", 3 + CLOCK_ISSUE_DELAY_SECONDS)
        self.assertEqual([line.split(" — ", 1)[1] for line in logs.output], [
            "Controller clock differs from Home Assistant: 15:06 vs 14:05. Repair issue created.",
            "Controller clock matches Home Assistant. Repair issue removed.",
        ])

    def test_slow_clock_shows_both_times(self):
        self.check("13-55-00", 0)
        self.check("13-55-00", CLOCK_ISSUE_DELAY_SECONDS)
        placeholders = ir.async_create_issue.call_args.kwargs["translation_placeholders"]
        self.assertEqual(
            (placeholders["controller"], placeholders["home_assistant"]),
            ("13:55", "14:05"))

    def test_missing_or_invalid_time_changes_nothing(self):
        self.check(None, 0)
        self.check("bad", CLOCK_ISSUE_DELAY_SECONDS)
        ir.async_create_issue.assert_not_called()
        ir.async_delete_issue.assert_not_called()

    def test_option_is_off_by_default(self):
        self.assertFalse(SkzpCoordinator(self.hass, "host", 1, "entry", {}).clock_issue_enabled)

    def test_disabled_option_never_creates_issue_and_clears_old_one_once(self):
        self.client.clock_issue_enabled = False
        self.check("15-05-00", 0)
        self.check("15-05-00", CLOCK_ISSUE_DELAY_SECONDS)
        self.check("15-05-00", CLOCK_ISSUE_DELAY_SECONDS * 2)
        ir.async_create_issue.assert_not_called()
        ir.async_delete_issue.assert_called_once_with(
            self.hass, "skzp_control", clock_issue_id("entry"))

    def test_remove_entry_deletes_issue(self):
        init = import_module("skzp_control.__init__")
        hass = SimpleNamespace(data={})
        asyncio.run(init.async_remove_entry(hass, SimpleNamespace(entry_id="entry")))
        ir.async_delete_issue.assert_called_once_with(
            hass, "skzp_control", clock_issue_id("entry"))


class ClockIssueTranslationTests(unittest.TestCase):
    def test_issue_texts_exist_with_placeholders(self):
        for language in ("pl", "en"):
            issues = json.loads(
                (ROOT / "translations" / f"{language}.json").read_text(encoding="utf-8")
            )["issues"]
            with self.subTest(language=language):
                self.assertEqual(list(issues), ["clock_drift"])
                self.assertIn("{name}", issues["clock_drift"]["title"])
                for placeholder in ("{controller}", "{home_assistant}", "{weekday}"):
                    self.assertIn(placeholder, issues["clock_drift"]["description"])
                self.assertNotIn("<", issues["clock_drift"]["description"])
                common = json.loads(
                    (ROOT / "translations" / f"{language}.json").read_text(encoding="utf-8")
                )["common"]
                days = [common[f"clock_weekday_{day}"]
                        for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")]
                self.assertEqual(days[5], "sobota" if language == "pl" else "Saturday")


if __name__ == "__main__":
    unittest.main()
