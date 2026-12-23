"""Testy kolejki poleceń na modelu odbioru w bazie sterownika."""
import ast
import asyncio
import json
import logging
import math
import re
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import support
from helpers import Writer, definition_modules, make_client
from skzp_control import const, parameter_resolver
from skzp_control.localization import entity_translation
from skzp_control.pending_change import PendingChangeMixin

GAP = 0.08


class BaseController:
    """Tabela parametrów bazy: nowe polecenie nadpisuje ją od początku.

    Tak działa firmware (sprawdzone w bazie 5.71): teksty są kopiowane bez
    kończącego zera, a tabela jest czyszczona dopiero po wykonaniu polecenia.
    """

    CYCLE = GAP / 2

    def __init__(self):
        self.values = {}
        self.times = []
        self._slots = []
        self._handle = None

    def receive(self, payload):
        self.times.append(time.monotonic())
        for index, (_key, value) in enumerate(json.loads(payload).items()):
            text = str(value)
            if index == len(self._slots):
                self._slots.append(["", ""])
            self._slots[index] = [_key, text + self._slots[index][1][len(text):]]
        if self._handle is None:
            self._handle = asyncio.get_running_loop().call_later(self.CYCLE, self.execute)

    def execute(self):
        self._handle = None
        for key, value in self._slots:
            if key in ("BuModulMin", "BuModulMax"):
                value = str(int(re.match(r"\d+", value)[0]) & 255)
            self.values[key] = value
        self._slots = []


class ControllerWriter(Writer):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def write(self, payload):
        super().write(payload)
        self.controller.receive(payload)


class CommandSpacingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.controller = BaseController()
        self.client = make_client(ControllerWriter(self.controller), ha=True)
        self.client.command_gap = GAP

    async def send_together(self):
        await asyncio.gather(*(self.client.send_command(command) for command in (
            {"BoilerTempCmd": "7000"}, {"BuIntHist": "1000"}, {"BuModulMin": "30"})))
        await asyncio.sleep(GAP)

    async def test_model_reproduces_damaged_value_without_gap(self):
        self.client.command_gap = 0
        await self.send_together()
        self.assertEqual(self.controller.values["BuModulMin"], "184")
        self.assertNotIn("BoilerTempCmd", self.controller.values)

    async def test_simultaneous_commands_are_executed_one_by_one(self):
        await self.send_together()
        self.assertEqual({key: self.controller.values.get(key) for key in (
            "BoilerTempCmd", "BuIntHist", "BuModulMin")},
            {"BoilerTempCmd": "7000", "BuIntHist": "1000", "BuModulMin": "30"})
        for previous, following in zip(self.controller.times, self.controller.times[1:]):
            self.assertGreaterEqual(following - previous, GAP * 0.8)

    async def test_gap_is_kept_after_failed_and_cancelled_write(self):
        for error in (OSError, asyncio.CancelledError):
            with self.subTest(error=error):
                client = make_client(Writer())
                client.command_gap = GAP
                original = client.transport.send

                async def fail(_payload, error=error):
                    raise error

                client.transport.send = fail
                start = time.monotonic()
                with self.assertRaises(error):
                    await client.send_command({"x": 1})
                client.transport.send = original
                await client.send_command({"x": 2})
                self.assertGreaterEqual(time.monotonic() - start, GAP * 0.8)

    async def test_listeners_are_notified_until_removed(self):
        listener = Mock()
        remove = self.client.async_add_listener(listener)
        self.client._notify_entities()
        remove()
        self.client._notify_entities()
        listener.assert_called_once_with()

    async def test_queued_command_uses_current_token(self):
        writer = Writer()
        client = make_client(writer)
        client.command_gap = GAP
        await client.send_command({"x": 1})
        task = asyncio.create_task(client.send_command({"x": 2}))
        await asyncio.sleep(GAP / 4)
        client.data["Token"] = "new"
        await task
        self.assertEqual(json.loads(writer.frames[-1])["Token"], "new")


def load_number_class():
    """Ładuje rzeczywistą klasę SkzpNumber z atrapą encji HA."""
    tree = ast.parse((support.ROOT / "number.py").read_text(encoding="utf-8-sig"))
    nodes = [node for node in tree.body
             if isinstance(node, ast.ClassDef) and node.name == "SkzpNumber"
             or isinstance(node, ast.FunctionDef) and node.name in ("_read_paired_value", "_decimals_for_step")]

    class Entity:
        name = "Sample"

        def async_write_ha_state(self):
            self.published = [*getattr(self, "published", []), self.available]

    env = {
        **vars(definition_modules()["skzp_control.number"]), **vars(const),
        "PendingChangeMixin": PendingChangeMixin, "NumberEntity": Entity,
        "HomeAssistantError": support.HAError, "ServiceValidationError": support.HAError,
        "callback": lambda function: function, "NumberMode": SimpleNamespace(BOX="box"),
        "EntityCategory": SimpleNamespace(CONFIG="config"), "asyncio": asyncio, "math": math,
        "entity_translation": entity_translation, "_LOGGER": logging.getLogger("skzp_control.number"),
        "get_parameter_value": parameter_resolver.get_parameter_value,
        "resolve_parameter_write_key": parameter_resolver.resolve_parameter_write_key,
    }
    future = ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
    module = ast.fix_missing_locations(ast.Module(body=[future, *nodes], type_ignores=[]))
    exec(compile(module, "number.py", "exec"), env)
    return env["SkzpNumber"], env["NUMBER_DESCRIPTIONS"]


class NumberEntityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.number_class, self.descriptions = load_number_class()
        self.client = make_client(Writer(), ha=True)
        self.client.translate = lambda key, **_kwargs: key
        self.client.data.update(BuModulMin="30", BuModulMax="80")
        self.client.command_confirmation_timeout = 0.02
        self.client.command_retry_count = 0

    def number(self, key):
        entity = self.number_class(
            self.client, SimpleNamespace(entry_id="entry", options={"number_send_delay": 0}),
            key, self.descriptions[key])
        entity._handle_data_update()
        return entity

    async def test_pending_pair_value_blocks_crossing_minimum_and_maximum(self):
        for first, second, values, error in (
            ("BuModulMin", "BuModulMax", (60, 50), "maximum_below_minimum"),
            ("BuModulMax", "BuModulMin", (50, 60), "minimum_above_maximum"),
        ):
            with self.subTest(first=first):
                changed, paired = self.number(first), self.number(second)
                task = asyncio.create_task(changed.async_set_native_value(values[0]))
                await asyncio.sleep(0)
                with self.assertRaises(support.HAError) as raised:
                    await paired.async_set_native_value(values[1])
                self.assertEqual(raised.exception.key, error)
                with self.assertLogs("skzp_control.number", "WARNING"):
                    with self.assertRaises(support.HAError):
                        await task
                # Niepotwierdzona zmiana nie blokuje już drugiej nastawy.
                self.assertFalse(self.client.pending_targets)
                paired._validate_min_max_pair(values[1])

    async def test_availability_returns_during_pending_change(self):
        entity = self.number("BuModulMin")
        entity._begin_pending_change(40, 5)
        self.client._data_ready_event.clear()
        entity._handle_data_update()
        self.assertFalse(entity.published[-1])
        self.client._data_ready_event.set()
        entity._handle_data_update()
        self.assertTrue(entity.published[-1])
        count = len(entity.published)
        entity._handle_data_update()
        self.assertEqual(len(entity.published), count)

    async def test_frame_received_before_sending_does_not_confirm_change(self):
        self.client.command_gap = GAP
        self.client.command_confirmation_timeout = 5
        entity = self.number("BuModulMin")
        first = asyncio.create_task(entity.async_set_native_value(40))
        await asyncio.sleep(0)
        second = asyncio.create_task(entity.async_set_native_value(30))
        await asyncio.sleep(0)
        # Stara ramka przychodzi, gdy powrót do 30 czeka jeszcze na wysłanie.
        entity._handle_data_update()
        await asyncio.wait_for(first, 1)
        await asyncio.sleep(GAP * 1.5)
        self.assertEqual(len(self.client.transport._writer.frames), 2)
        self.assertFalse(second.done())
        entity._handle_data_update()
        await asyncio.wait_for(second, 1)

    async def test_warns_once_when_value_leaves_allowed_range(self):
        entity = self.number("BuModulMin")
        self.client.data["BuModulMin"] = "184"
        with self.assertLogs("skzp_control.number", "WARNING") as logs:
            entity._handle_data_update()
            entity._handle_data_update()
        self.assertEqual(len(logs.records), 1)
        self.assertIn("184 % (allowed 5 % to 100 %)", logs.records[0].getMessage())
        # Wartość spoza zakresu już przy starcie może być zwykła dla danego sterownika.
        with self.assertNoLogs("skzp_control.number", "WARNING"):
            self.number("BuModulMin")


if __name__ == "__main__":
    unittest.main()
