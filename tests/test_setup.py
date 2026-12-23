"""Testy uruchamiania integracji i pamiętania awarii między próbami."""
import asyncio
import unittest
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import support
from skzp_control import localization


class SetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.module = import_module("skzp_control.__init__")
        self.client = SimpleNamespace(
            start=AsyncMock(), stop=AsyncMock(), wait_for_data=AsyncMock(return_value=True),
            create_no_data_notification=Mock(), no_data_timeout=30, model="SKZP-05S",
            data={"DevType": "SKZP-05S_V5.71"})
        self.hass = SimpleNamespace(
            data={}, config_entries=SimpleNamespace(async_forward_entry_setups=AsyncMock()))
        self.entry = SimpleNamespace(
            entry_id="entry", title="Kotłownia", data={"host": "host", "port": 1},
            options={"known_entities": []})

    async def setup_entry(self):
        with patch.object(self.module, "SkzpCoordinator", return_value=self.client) as create:
            try:
                return await self.module.async_setup_entry(self.hass, self.entry)
            finally:
                self.outage_active = create.call_args.kwargs["outage_active"]

    async def test_cancelled_start_closes_connection(self):
        async def wait_forever(**_kwargs):
            await asyncio.Event().wait()

        self.client.wait_for_data = wait_forever
        task = asyncio.create_task(self.setup_entry())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.client.stop.assert_awaited_once_with(dismiss_notification=False)

    async def test_failed_start_closes_connection(self):
        self.client.start.side_effect = OSError
        with self.assertRaises(OSError):
            await self.setup_entry()
        self.client.stop.assert_awaited_once_with(dismiss_notification=False)

    async def test_outage_is_remembered_until_successful_start(self):
        self.client.wait_for_data.return_value = False
        for expected in (False, True):
            with self.assertRaises(support.HAError):
                await self.setup_entry()
            self.assertIs(self.outage_active, expected)
        self.client.wait_for_data.return_value = True
        for expected in (True, False):
            self.assertTrue(await self.setup_entry())
            self.assertIs(self.outage_active, expected)

    async def test_migration_replaces_only_old_default_confirmation_time(self):
        for stored, expected in ((5.0, 8.0), (10.0, 10.0), (None, None)):
            with self.subTest(stored=stored):
                options = {"known_entities": []} | ({"command_confirm_timeout": stored} if stored else {})
                entry = SimpleNamespace(version=1, minor_version=1, options=options)
                self.hass.config_entries.async_update_entry = update = Mock()
                self.assertTrue(await self.module.async_migrate_entry(self.hass, entry))
                self.assertEqual(update.call_args.kwargs["minor_version"], 2)
                self.assertEqual(update.call_args.kwargs["options"].get("command_confirm_timeout"), expected)
        entry.minor_version = 2
        update.reset_mock()
        self.assertTrue(await self.module.async_migrate_entry(self.hass, entry))
        update.assert_not_called()

    async def test_removed_entry_forgets_outage(self):
        self.client.wait_for_data.return_value = False
        with self.assertRaises(support.HAError):
            await self.setup_entry()
        with patch.object(self.module.persistent_notification, "async_dismiss") as dismiss:
            with patch.object(self.module, "Store") as store:
                store.return_value.async_remove = AsyncMock()
                self.hass.data["skzp_control_profiles"] = {"entry": object(), "other": object()}
                await self.module.async_remove_entry(self.hass, self.entry)
        store.assert_called_once_with(self.hass, 1, "skzp_control.profiles.entry")
        store.return_value.async_remove.assert_awaited_once_with()
        self.assertEqual(list(self.hass.data["skzp_control_profiles"]), ["other"])
        dismiss.assert_called_once_with(self.hass, "skzp_control_no_data_entry")
        self.assertEqual(self.hass.data[self.module.DATA_OUTAGES], set())


class LocalizationCopyTests(unittest.IsolatedAsyncioTestCase):
    async def test_texts_survive_clearing_of_translation_cache(self):
        key = "component.skzp_control.common.no_alarms"
        texts = {"pl": {key: "Brak"}, "en": {key: "None"}}
        cache = {}

        async def load(_hass, language, category, _domains):
            return texts[language] if category == "common" else {}

        hass = SimpleNamespace(config=SimpleNamespace(language="pl"))
        with patch.dict(localization._LOADED_TEXTS, clear=True), \
             patch.object(localization, "async_get_translations", load), \
             patch.object(localization, "async_get_cached_translations",
                          side_effect=lambda _hass, language, *_args: cache.get(language, {})):
            await localization.async_load_localizations(hass)
            self.assertEqual(localization.translate(hass, "common.no_alarms"), "Brak")
            self.assertEqual(localization.translate(hass, "common.no_alarms", language="en"), "None")
            self.assertEqual(localization.translate(hass, "common.missing"), "common.missing")
            # Teksty z pamięci HA mają pierwszeństwo przed własną kopią.
            cache["pl"] = {key: "Brak alarmów"}
            self.assertEqual(localization.translate(hass, "common.no_alarms"), "Brak alarmów")


if __name__ == "__main__":
    unittest.main()
