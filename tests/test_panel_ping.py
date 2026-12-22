"""Testuje Ping podtrzymujący kontrolkę połączenia na panelu sterownika."""
import asyncio
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import support  # noqa: F401
from helpers import Writer, make_client
from skzp_control.coordinator import SkzpCoordinator

PING = {"DevId": 1, "DevPin": 2, "Token": "secret", "CommandToDo": "Ping"}


def frames(writer):
    return [json.loads(frame) for frame in writer.frames]


class ClientPingTests(unittest.IsolatedAsyncioTestCase):
    async def test_ping_carries_credentials_and_command(self):
        writer = Writer()
        client = make_client(writer, ha=True)
        self.assertTrue(await client.send_ping())
        self.assertEqual(frames(writer), [PING])

    async def test_ping_waits_while_command_is_being_sent(self):
        writer = Writer()
        client = make_client(writer, ha=True)
        async with client._command_lock:
            self.assertFalse(await client.send_ping())
        self.assertEqual(writer.frames, [])

    async def test_ping_keeps_gap_after_command(self):
        writer = Writer()
        client = make_client(writer, ha=True)
        client.command_gap = 0.05
        await client.set_parameter("BoilerTempCmd", "60")
        self.assertFalse(await client.send_ping())
        await asyncio.sleep(0.06)
        self.assertTrue(await client.send_ping())
        self.assertEqual([frame.get("CommandToDo") for frame in frames(writer)], [None, "Ping"])

    async def test_command_waits_gap_after_ping(self):
        writer = Writer()
        client = make_client(writer, ha=True)
        client.command_gap = 0.05
        start = time.monotonic()
        self.assertTrue(await client.send_ping())
        await client.set_parameter("BoilerTempCmd", "60")
        self.assertGreaterEqual(time.monotonic() - start, 0.045)
        self.assertEqual(frames(writer)[1]["BoilerTempCmd"], "60")

    async def test_command_started_during_ping_write_still_keeps_gap(self):
        writer = Writer()
        client = make_client(writer, ha=True)
        client.command_gap = 0.05
        start = time.monotonic()
        await asyncio.gather(client.send_ping(), client.set_parameter("BoilerTempCmd", "60"))
        self.assertGreaterEqual(time.monotonic() - start, 0.045)
        self.assertEqual([frame.get("CommandToDo") for frame in frames(writer)], ["Ping", None])

    async def test_ping_is_not_sent_without_current_data(self):
        writer = Writer()
        client = make_client(writer, ha=True)
        client._data_ready_event.clear()
        self.assertFalse(await client.send_ping())
        self.assertEqual(writer.frames, [])


class CoordinatorPingTests(unittest.IsolatedAsyncioTestCase):
    async def test_ping_failure_is_logged_once_as_warning_without_details(self):
        writer = Writer(fail_at=1)
        client = make_client(writer, ha=True)
        with self.assertLogs("skzp_control.coordinator", "WARNING") as logs:
            self.assertTrue(await client._try_ping())
        self.assertEqual([record.getMessage() for record in logs.records],
                         ["[SKZP Control] host:1 — Error sending Ping: Network operation failed"])
        self.assertFalse(client.available)

    async def test_missing_credentials_skip_ping_silently(self):
        client = make_client(Writer(), ha=True)
        client.data.pop("Token")
        with self.assertNoLogs("skzp_control.coordinator", "DEBUG"):
            self.assertTrue(await client._try_ping())

    async def test_loop_sends_ping_after_command_lock_is_released(self):
        writer = Writer()
        client = make_client(writer, ha=True)
        with patch("skzp_control.coordinator.PING_INTERVAL_SECONDS", 0.01), \
                patch("skzp_control.coordinator.PING_RETRY_SECONDS", 0.005):
            await client._command_lock.acquire()
            task = asyncio.create_task(client._ping_loop())
            try:
                await asyncio.sleep(0.05)
                self.assertEqual(writer.frames, [])
                client._command_lock.release()
                await asyncio.sleep(0.03)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(writer.frames)
        self.assertEqual(frames(writer)[0], PING)


class PendingTimeoutTests(unittest.TestCase):
    def test_protection_time_includes_ping_gap_for_each_attempt(self):
        hass = SimpleNamespace(config=SimpleNamespace(language="pl"))
        self.assertEqual(SkzpCoordinator(hass, "host", 1, "entry", {}).command_pending_timeout, 11)
        client = SkzpCoordinator(hass, "host", 1, "entry", {"panel_connection_indicator": True})
        self.assertEqual(client.command_pending_timeout, 13)


class PingLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def run_controller(self, options):
        commands = []

        async def controller(reader, writer):
            frame = dict(FrameType="SkzpData", DevType="SKZP-02T", DevId=1, DevPin=2, Token=3)
            # Parser rozpoznaje koniec ramki po początku następnej.
            writer.write(json.dumps(frame).encode() * 2)
            await writer.drain()
            while line := await reader.readline():
                commands.append(json.loads(line))
            writer.close()

        server = await asyncio.start_server(controller, "127.0.0.1", 0)
        hass = SimpleNamespace(bus=SimpleNamespace(async_fire=lambda *_: None),
                               config=SimpleNamespace(language="en"))
        client = SkzpCoordinator(hass, "127.0.0.1", server.sockets[0].getsockname()[1],
                                 "entry", options)
        try:
            with patch("skzp_control.coordinator.PING_INTERVAL_SECONDS", 0.02):
                await client.start()
                self.assertTrue(await client.wait_for_data(1))
                await asyncio.sleep(0.1)
                ping_task = client._ping_task
        finally:
            await client.stop()
            server.close()
            await server.wait_closed()
        self.assertIsNone(client._ping_task)
        return commands, ping_task

    async def test_enabled_option_pings_controller_until_stop(self):
        commands, task = await self.run_controller({"panel_connection_indicator": True})
        self.assertTrue(task.done())
        self.assertGreaterEqual(len(commands), 2)
        self.assertTrue(all(command == {"DevId": 1, "DevPin": 2, "Token": 3, "CommandToDo": "Ping"}
                            for command in commands))

    async def test_option_is_off_by_default(self):
        commands, task = await self.run_controller({})
        self.assertIsNone(task)
        self.assertEqual(commands, [])


if __name__ == "__main__":
    unittest.main()
