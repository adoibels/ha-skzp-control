"""Sprawdza odczyt i potwierdzanie zapisu programatora."""

import asyncio
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from helpers import FlowBoundary, client, load_schedule_flow, translation_strings
from skzp_control.const import ALERT_MARKUP
from skzp_control.device import SKZP05T_MODEL
from skzp_control.schedule_write import ScheduleWriteError, async_write_schedule_program
import ast
from pathlib import Path

from skzp_control.schedules import (
    SCHEDULE_MODE_STATES, SCHEDULE_TEMPERATURE_KEYS, ScheduleUsage, days_without_intervals,
    decode_schedules, format_temperature, get_schedule_fields, ranges_to_slots, schedule_temperature,
    schedule_usage,
    slots_to_ranges,
)


class ScheduleTests(unittest.TestCase):
    def test_programs_have_independent_days_and_hour_bits(self):
        schedules = decode_schedules({
            "DHWDays": "1000000" "0100000" "0010000" "0000001",
            "DHWHours": "1248A" + "0" * 42 + "f",
        })

        for index, (day, active_slots) in enumerate((
            (0, [0, 47]),
            (1, [1, 4, 47]),
            (2, [2, 47]),
            (6, [3, 4, 47]),
        )):
            with self.subTest(program=index + 1):
                program = schedules["dhw"][index]
                self.assertEqual(program["days"], [i == day for i in range(7)])
                self.assertEqual(program["slots"], [i in active_slots for i in range(48)])

    def test_reads_all_five_circuits_and_prefers_complete_primary_co2_fields(self):
        days = "0" * 28
        hours = "0" * 48
        data = {
            "C042": days, "C043": hours,
            "C142": days, "C143": hours,
            "C242": days, "C243": hours,
            "DHWDays": days, "DHWHours": hours,
            "DHWCDays": days, "DHWCHours": hours,
            "K004": days, "K005": hours,
            "CH2Days": "1" * 28, "CH2Hours": "F" * 48,
        }

        schedules = decode_schedules(data)
        self.assertEqual(set(schedules), {"boiler", "ch1", "ch2", "ch3", "dhw", "dhwc"})
        self.assertEqual(schedules["ch2"][0], {"days": [False] * 7, "slots": [False] * 48})

        del data["C143"]
        self.assertEqual(
            decode_schedules(data)["ch2"][0], {"days": [True] * 7, "slots": [True] * 48}
        )
        del data["CH2Days"]
        self.assertNotIn("ch2", decode_schedules(data))

    def test_skzp02_and_skzp04_ch1_fields(self):
        data = {"CH1RDays": "1" * 7 + "0" * 21, "CH1RHours": "1" * 48}
        fields = get_schedule_fields(data, "ch1")
        self.assertEqual((fields.days_key, fields.hours_key), ("CH1RDays", "CH1RHours"))
        self.assertEqual(decode_schedules(data)["ch1"][0], {"days": [True] * 7, "slots": [True] * 48})

    def test_missing_and_invalid_fields_do_not_become_empty_programs(self):
        self.assertEqual(decode_schedules({
            "C042": "0" * 28, "C043": "g" * 48,
            "C142": "0" * 27, "C143": "0" * 48,
            "C242": "0" * 28,
            "DHWDays": "0" * 28, "DHWHours": "0" * 47,
            "DHWCDays": 0, "DHWCHours": "0" * 48,
        }), {})

    def test_time_ranges_represent_half_hour_slots_and_end_of_day(self):
        ranges = [{"start": "06:00", "end": "07:30"}, {"start": "23:00", "end": "24:00"}]
        slots = ranges_to_slots(ranges)
        self.assertEqual([index for index, value in enumerate(slots) if value], [12, 13, 14, 46, 47])
        self.assertEqual(slots_to_ranges(slots), ranges)
        self.assertEqual(slots_to_ranges(ranges_to_slots([])), [])
        self.assertEqual(slots_to_ranges([True] * 48), [{"start": "00:00", "end": "24:00"}])
        with self.assertRaises(ValueError):
            ranges_to_slots([{"start": "06:15", "end": "07:00"}])


class ScheduleUsageTests(unittest.TestCase):
    DAYS = "1" * 7 + "0" * 21
    HOURS = "1" * 48

    def test_reads_modes_room_regulator_and_mixer(self):
        self.assertEqual(schedule_usage({"K006": "2"}, "boiler"), ScheduleUsage("timer"))
        self.assertEqual(schedule_usage({"DHWMode": "Still_On"}, "dhw"), ScheduleUsage("automatic"))
        self.assertEqual(schedule_usage({}, "dhwc"), ScheduleUsage(None))
        self.assertEqual(
            schedule_usage({"C012": "1", "C016": "3", "C020": "0"}, "ch1"),
            ScheduleUsage("active", "timer", False, room=True),
        )
        skzp02 = {"CH1RDays": self.DAYS, "CH1RHours": self.HOURS, "CH1RoomMode": "Off", "CH1MixActive": "On"}
        self.assertEqual(
            schedule_usage({**skzp02, "CH1Mode": "Active"}, "ch1"),
            ScheduleUsage("active", "off", True, room=True, circuit_timer=False),
        )
        # „Program czasowy” CO1 ustawiony na panelu SKZP-02 nie ma wartości w danych.
        self.assertEqual(schedule_usage({**skzp02, "CH1Mode": "Timer"}, "ch1").mode, None)
        self.assertEqual(schedule_usage({"C212": "9"}, "ch3"), ScheduleUsage(None, room=True))

    def test_skzp02_second_circuit_has_no_room_regulator(self):
        data = {"CH2Days": self.DAYS, "CH2Hours": self.HOURS, "CH2Mode": "Stop"}
        self.assertEqual(schedule_usage(data, "ch2"), ScheduleUsage("off"))
        data = {"C142": self.DAYS, "C143": self.HOURS, "C112": "2"}
        self.assertEqual(schedule_usage(data, "ch2"), ScheduleUsage("timer", room=True))

    def test_mode_values_match_select_entities(self):
        tree = ast.parse(
            (Path(__file__).parents[1] / "custom_components/skzp_control/select.py").read_text(encoding="utf-8")
        )
        constants = {
            target.id: ast.literal_eval(node.value)
            for node in tree.body if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)
            for target in node.targets if isinstance(target, ast.Name)
        }
        constants["CH_MODES_TEXT"] = constants["DHWC_MODES"]
        selects = {
            call.args[1].value: call.args[3].id
            for call in ast.walk(tree)
            if isinstance(call, ast.Call) and getattr(call.func, "id", "") == "ModeSelectDescription"
        }
        for key, states in SCHEDULE_MODE_STATES.items():
            with self.subTest(key=key):
                expected = {value: state for state, value in constants[selects[key]].items()}
                self.assertEqual(states, expected)

    def test_days_count_only_programs_with_intervals(self):
        week = lambda text: [flag == "1" for flag in text]
        slots = [index == 12 for index in range(48)]
        programs = [
            {"days": week("1111100"), "slots": slots},
            {"days": week("0000011"), "slots": [False] * 48},
            {"days": week("0000010"), "slots": slots},
        ]
        self.assertEqual(days_without_intervals(programs), week("0000001"))
        self.assertEqual(days_without_intervals([]), [True] * 7)

    def test_temperatures_are_read_like_number_entities(self):
        temperature = lambda *args: format_temperature(schedule_temperature(*args))
        self.assertEqual(temperature({"K007": "800"}, "boiler", "boiler_temp_reduction"), "8\u00a0°C")
        self.assertEqual(temperature({"CH1RoomTempEco": "2150"}, "ch1", "room_eco_temp"), "21.5\u00a0°C")
        self.assertEqual(temperature({"C146": "0"}, "ch2", "mixer_temp_reduction"), "0\u00a0°C")
        self.assertIsNone(schedule_temperature({"C046": "x"}, "ch1", "mixer_temp_reduction"))
        self.assertIsNone(schedule_temperature({}, "ch3", "room_comfort_temp"))

    def test_temperature_keys_match_number_entities(self):
        tree = ast.parse(
            (Path(__file__).parents[1] / "custom_components/skzp_control/number.py").read_text(encoding="utf-8")
        )
        numbers = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values):
                if not isinstance(key, ast.Constant):
                    continue
                if isinstance(value, ast.Dict):
                    fields = {k.value: v for k, v in zip(value.keys, value.values) if isinstance(k, ast.Constant)}
                    if "keys" in fields:
                        numbers[key.value] = {
                            f"ch{number}": keys for number, keys in ast.literal_eval(fields["keys"]).items()
                        }
                elif isinstance(value, ast.Call):
                    for keyword in value.keywords:
                        if keyword.arg == "controller_key":
                            numbers[key.value] = {"boiler": (keyword.value.value,)}
        for setting, keys in SCHEDULE_TEMPERATURE_KEYS.items():
            with self.subTest(setting=setting):
                self.assertEqual(keys, numbers[setting])

    def test_mode_labels_match_entity_states(self):
        entities = {"constant_temp": "boiler_mode", "off": "ch_mode", "active": "ch_mode",
                    "automatic": "dhw_mode", "pump_always_on": "dhw_mode"}
        for language in ("pl", "en"):
            strings = translation_strings(language)
            for state, entity in entities.items():
                self.assertEqual(
                    strings["common"][f"schedule_mode_{state}"],
                    strings["entity"]["select"][entity]["state"][state],
                )


class ScheduleWriteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = client({
            "CH2Days": "1000000" "0100000" "0010000" "0000001",
            "CH2Hours": "1248A" + "0" * 42 + "f",
        })
        self.client._command_lock = asyncio.Lock()
        self.client.schedule_write_lock = asyncio.Lock()
        self.client.send_command = AsyncMock()
        self.programs = decode_schedules(self.client.data)["ch2"]
        self.original = self.programs[1]
        self.program = {"days": [False] * 6 + [True], "slots": [False] * 47 + [True]}
        self.write = async_write_schedule_program

    async def test_logs_readable_program_for_each_sent_and_confirmed_field(self):
        common = translation_strings("en")["common"]
        self.client.translate = lambda key, language=None, **values: common[key.split(".", 1)[1]].format(**values)
        self.client.command_confirmation_timeout = 1

        async def send(parameters):
            self.client.data.update({key: value.upper() for key, value in parameters.items()})
            self.client.updates.fire_soon()

        self.client.send_command.side_effect = send
        with self.assertLogs("skzp_control.schedule_write", "DEBUG") as logs:
            await self.write(self.client, "ch2", 1, self.original, self.program)
        value = "Program 2: Sun · 23:30–24:00"
        self.assertEqual([call.args for call in self.client.log_command_sent.call_args_list], [
            ("CH2 – Time program, hours (CH2Hours)", value, 0),
            ("CH2 – Time program, days (CH2Days)", value, 0),
        ])
        self.assertEqual([line.split(" — ", 1)[1] for line in logs.output], [
            f"Change confirmed: CH2 – Time program, hours (CH2Hours) = {value}.",
            f"Change confirmed: CH2 – Time program, days (CH2Days) = {value}.",
        ])

    async def test_writes_alias_fields_separately_and_confirms_each_in_order(self):
        sent = asyncio.Queue()
        self.client.command_confirmation_timeout = 1

        async def send(parameters):
            sent.put_nowait(parameters)

        self.client.send_command.side_effect = send
        task = asyncio.create_task(self.write(self.client, "ch2", 1, self.original, self.program))
        try:
            hours_command = await asyncio.wait_for(sent.get(), 1)
            self.assertEqual(set(hours_command), {"CH2Hours"})
            self.assertFalse(task.done())
            self.assertTrue(sent.empty())
            with self.assertRaisesRegex(ScheduleWriteError, "schedule_busy"):
                await self.write(self.client, "ch2", 1, self.original, self.program)

            self.client.data["CH2Hours"] = hours_command["CH2Hours"].upper()
            self.client.updates.fire()
            days_command = await asyncio.wait_for(sent.get(), 1)
            self.assertEqual(set(days_command), {"CH2Days"})
            self.assertFalse(task.done())
            self.client.data.update(days_command)
            self.client.updates.fire()
            await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        programs = decode_schedules(self.client.data)["ch2"]
        self.assertEqual(programs, [self.programs[0], self.program, *self.programs[2:]])
        self.assertFalse(self.client.updates.listeners)
        self.assertFalse(self.client.schedule_write_lock.locked())

    async def test_waits_in_queue_when_another_command_is_being_sent(self):
        async def send(parameters):
            async with self.client._command_lock:
                self.client.data.update(parameters)
            self.client.updates.fire_soon()

        self.client.send_command.side_effect = send
        await self.client._command_lock.acquire()
        task = asyncio.create_task(self.write(self.client, "ch2", 1, self.original, self.program))
        await asyncio.sleep(0)
        self.client._command_lock.release()
        await task
        self.assertEqual(decode_schedules(self.client.data)["ch2"][1], self.program)

    async def test_merges_current_other_program_but_rejects_conflicting_selected_program(self):
        fields = get_schedule_fields(self.client.data, "ch2")
        other = {"days": [True] * 7, "slots": [True] * 48}
        changed = fields.with_program(3, other)
        self.client.data.update(CH2Days=changed.days, CH2Hours=changed.hours)

        async def send(parameters):
            self.client.data.update(parameters)
            self.client.updates.fire_soon()

        self.client.send_command.side_effect = send
        await self.write(self.client, "ch2", 1, self.original, self.program)
        self.assertEqual(decode_schedules(self.client.data)["ch2"][3], other)
        with self.assertRaisesRegex(ScheduleWriteError, "schedule_conflict"):
            await self.write(self.client, "ch2", 1, self.original, other)
        self.assertEqual(self.client.send_command.await_count, 2)

    async def test_resumes_a_partial_write_by_sending_only_unconfirmed_hours(self):
        fields = get_schedule_fields(self.client.data, "ch2")
        # Poprzednia próba zmieniła tylko dni wybranego programu.
        self.client.data["CH2Days"] = fields.with_program(1, self.program).days

        async def send(parameters):
            self.client.data.update(parameters)
            self.client.updates.fire_soon()

        self.client.send_command.side_effect = send
        await self.write(self.client, "ch2", 1, self.original, self.program)
        self.client.send_command.assert_awaited_once_with(
            {"CH2Hours": fields.with_program(1, self.program).hours}
        )
        self.assertEqual(decode_schedules(self.client.data)["ch2"][1], self.program)

    async def test_missing_confirmation_repeats_only_hours(self):
        with self.assertLogs("skzp_control.schedule_write", "WARNING") as logs, \
                self.assertRaisesRegex(ScheduleWriteError, "schedule_hours_not_confirmed"):
            await self.write(self.client, "ch2", 1, self.original, self.program)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("Change not confirmed: common.profile_schedule_name, hours (CH2Hours)", logs.output[0])
        self.assertEqual([set(call.args[0]) for call in self.client.send_command.await_args_list],
                         [{"CH2Hours"}] * (1 + self.client.command_retry_count))
        self.assertFalse(self.client.updates.listeners)
        self.assertFalse(self.client.schedule_write_lock.locked())

    async def test_lost_command_is_repeated(self):
        lost = [True, False, True, False]

        async def send(parameters):
            if not lost.pop(0):
                self.client.data.update(parameters)
                self.client.updates.fire_soon()

        self.client.send_command.side_effect = send
        await self.write(self.client, "ch2", 1, self.original, self.program)
        self.assertEqual(lost, [])
        self.assertEqual(decode_schedules(self.client.data)["ch2"][1], self.program)

    async def test_repeat_does_not_overwrite_change_made_meanwhile(self):
        other = "0" * 48

        async def send(parameters):
            self.client.data["CH2Hours"] = other

        self.client.send_command.side_effect = send
        with self.assertRaisesRegex(ScheduleWriteError, "schedule_conflict"):
            await self.write(self.client, "ch2", 1, self.original, self.program)
        self.client.send_command.assert_awaited_once()
        self.assertEqual(self.client.data["CH2Hours"], other)


class ScheduleFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        module = load_schedule_flow()
        strings = translation_strings("pl")

        def translated(_hass, key, **placeholders):
            category, name = key.split(".")
            return strings[category][name].format(**{**ALERT_MARKUP, **placeholders})

        translations = patch.object(module, "translate", side_effect=translated)
        translations.start()
        self.addCleanup(translations.stop)
        self.now = datetime(2026, 12, 11, 20, 18, 0)
        clock = patch.object(module, "dt_util", SimpleNamespace(now=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)
        self.client = client({
            "DevId": "id",
            "TimeStamp": "20-17-45",
            "DHWDays": "0000000" + "1111100" + "0" * 14,
            "DHWHours": "1" + "0" * 11 + "22" + "0" * 33 + "1",
        })
        self.client._command_lock = asyncio.Lock()
        self.client.schedule_write_lock = asyncio.Lock()

        async def send(parameters):
            self.client.data.update(parameters)
            self.client.updates.fire_soon()

        self.client.send_command = AsyncMock(side_effect=send)
        flow_class = type("ScheduleFlow", (module.ScheduleFlowMixin, FlowBoundary), {})
        self.flow = flow_class()
        self.flow.config_entry = SimpleNamespace(entry_id="entry", options={"boiler_temp_max": 90})
        self.flow.hass = SimpleNamespace(data={"skzp_control": {"entry": self.client}})

    async def test_single_circuit_opens_programs_edits_one_and_returns_to_programs(self):
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(menu["step_id"], "schedule_programs")
        self.assertEqual(
            menu["menu_options"],
            ["schedule_p1", "schedule_p2", "schedule_p3", "schedule_p4", "init"],
        )
        placeholders = menu["description_placeholders"]
        self.assertEqual(placeholders["circuit"], "CWU")
        self.assertEqual(placeholders["notice"], "")
        self.assertEqual(placeholders["p1"], "Brak dni · 00:00–00:30, 23:30–24:00")
        self.assertEqual(placeholders["p2"], "Pn–Pt · 06:00–07:00")
        self.assertEqual([placeholders["p3"], placeholders["p4"]], ["Brak ustawień", "Brak ustawień"])

        result = await self.flow.async_step_schedule_p2()
        self.assertEqual(result["step_id"], "schedule_edit")
        self.assertNotIn("clock", result["description_placeholders"])
        self.assertEqual(result["description_placeholders"]["program"], "Program 2")
        self.assertEqual(
            result["description_placeholders"]["hint"],
            "W aktywnych przedziałach grzanie CWU włączone, poza nimi wyłączone.",
        )
        self.assertEqual(self.flow.suggested_values, {
            "days": ["mon", "tue", "wed", "thu", "fri"],
            "ranges": [{"start": "06:00", "end": "07:00"}],
        })
        days_selector, ranges_selector = [
            selector.config for selector in result["data_schema"].schema.values()
        ]
        self.assertEqual(
            [option["label"] for option in days_selector["options"]],
            ["Poniedziałek", "Wtorek", "Środa", "Czwartek", "Piątek", "Sobota", "Niedziela"],
        )
        self.assertEqual(days_selector["mode"], "list")
        self.assertTrue(ranges_selector["multiple"])
        self.assertEqual(ranges_selector["translation_key"], "schedule_range")
        for language in ("pl", "en"):
            texts = translation_strings(language)["selector"]["schedule_range"]["fields"]
            self.assertEqual(set(texts), {"start", "end"})
            self.assertTrue(all(field["name"] and field["description"] for field in texts.values()))
        fields = ranges_selector["fields"]
        self.assertEqual([fields["start"]["label"], fields["end"]["label"]], ["Od", "Do"])
        # Tylko godziny z listy: błędnej godziny nie da się wpisać.
        self.assertNotIn("custom_value", fields["start"]["selector"].config)
        self.assertNotIn("custom_value", fields["end"]["selector"].config)
        self.assertEqual(fields["end"]["selector"].config["options"][-1], "24:00")

        before = decode_schedules(self.client.data)["dhw"]
        result = await self.flow.async_step_schedule_edit({
            "days": ["sat"], "ranges": [{"start": "18:00", "end": "22:00"}],
        })
        self.assertEqual(result["step_id"], "schedule_programs")
        self.assertEqual(
            result["description_placeholders"]["notice"],
            '<ha-alert alert-type="success">Sterownik potwierdził zapis programu.</ha-alert>',
        )
        self.assertEqual(result["description_placeholders"]["p2"], "So · 18:00–22:00")
        after = decode_schedules(self.client.data)["dhw"]
        self.assertEqual(after[1], {
            "days": [False] * 5 + [True, False],
            "slots": [36 <= index < 44 for index in range(48)],
        })
        self.assertEqual([after[0], after[2], after[3]], [before[0], before[2], before[3]])
        self.assertEqual(self.flow.config_entry.options, {"boiler_temp_max": 90})

    async def test_saved_notice_lists_intervals_merged_from_overlapping_entries(self):
        await self.flow.async_step_schedule_select()
        await self.flow.async_step_schedule_p2()
        result = await self.flow.async_step_schedule_edit({
            "days": ["mon"],
            "ranges": [
                {"start": "06:00", "end": "08:00"}, {"start": "07:00", "end": "09:00"},
                {"start": "12:00", "end": "13:00"},
                {"start": "20:00", "end": "21:00"}, {"start": "21:00", "end": "22:00"},
            ],
        })
        self.assertEqual(
            result["description_placeholders"]["notice"],
            '<ha-alert alert-type="success">Sterownik potwierdził zapis programu.'
            "<br>Nachodzące na siebie przedziały połączono: 06:00–09:00, 20:00–22:00.</ha-alert>",
        )
        self.assertEqual(
            result["description_placeholders"]["p2"], "Pn · 06:00–09:00, 12:00–13:00, 20:00–22:00"
        )

    async def test_unchanged_program_is_not_sent_and_shows_an_info_notice(self):
        await self.flow.async_step_schedule_select()
        await self.flow.async_step_schedule_p2()
        result = await self.flow.async_step_schedule_edit({
            "days": ["mon", "tue", "wed", "thu", "fri"],
            "ranges": [{"start": "06:00", "end": "06:30"}, {"start": "06:30", "end": "07:00"}],
        })
        self.assertEqual(result["step_id"], "schedule_programs")
        self.assertEqual(
            result["description_placeholders"]["notice"],
            '<ha-alert alert-type="info">Brak zmian – program nie został wysłany do sterownika.</ha-alert>',
        )
        self.client.send_command.assert_not_awaited()

    async def test_programs_menu_warns_only_when_the_controller_clock_is_off(self):
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(menu["description_placeholders"]["clock_warning"], "")

        self.now = datetime(2026, 12, 11, 20, 31, 0)
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(
            menu["description_placeholders"]["clock_warning"],
            '<ha-alert alert-type="warning">Zegar sterownika (20:17) różni się od czasu '
            "Home Assistant (20:31). Programy działają według zegara sterownika.</ha-alert>",
        )

        # Różnica przez północ: 23:58 i 00:01 to tylko 3 minuty.
        self.client.data["TimeStamp"] = "23-58-00"
        self.now = datetime(2026, 12, 12, 0, 1, 0)
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(menu["description_placeholders"]["clock_warning"], "")

        self.client.data.pop("TimeStamp")
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(menu["description_placeholders"]["clock_warning"], "")

    async def test_boiler_programs_warn_about_constant_mode_and_form_explains_intervals(self):
        self.client.data.update(K004="1" * 7 + "0" * 21, K005="1" * 48, K006="1")
        await self.flow.async_step_schedule_select()
        programs = await self.flow.async_step_schedule_boiler()
        self.assertIn("Tryb pracy kotła to „Stała temp.”", programs["description_placeholders"]["mode_warning"])
        form = await self.flow.async_step_schedule_p1()
        self.assertEqual(
            form["description_placeholders"]["hint"],
            "W aktywnych przedziałach temperatura zadana. Poza nimi temperatura obniżona o "
            "„Wartość obniżenia temp.”, a zależnie od ustawień kotła palnik może się wygasić.",
        )
        self.client.data["K007"] = "800"
        form = await self.flow.async_step_schedule_p1()
        self.assertIn("„Wartość obniżenia temp.” (8\u00a0°C), a zależnie", form["description_placeholders"]["hint"])

        self.client.data["K006"] = "2"
        programs = await self.flow.async_step_schedule_programs()
        self.assertEqual(programs["description_placeholders"]["mode_warning"], "")
        programs = await self.flow.async_step_schedule_dhw()
        self.assertEqual(programs["description_placeholders"]["mode_warning"], "")

    async def test_previous_program_can_be_restored_after_partial_write(self):
        await self.flow.async_step_schedule_select()
        await self.flow.async_step_schedule_p2()
        original = dict(self.flow.suggested_values)
        before = dict(self.client.data)
        self.client.command_retry_count = 0

        async def hours_only(parameters):
            if "DHWHours" in parameters:
                self.client.data.update(parameters)
                self.client.updates.fire_soon()

        working = self.client.send_command.side_effect
        self.client.send_command.side_effect = hours_only
        with self.assertLogs("skzp_control.schedule_write", "WARNING"):
            result = await self.flow.async_step_schedule_edit(
                {"days": ["sun"], "ranges": [{"start": "10:00", "end": "11:00"}]})
        self.assertEqual(result["errors"], {"base": "schedule_days_not_confirmed"})
        self.assertNotEqual(self.client.data["DHWHours"], before["DHWHours"])
        self.client.send_command.side_effect = working
        result = await self.flow.async_step_schedule_edit(original)
        self.assertEqual(result["step_id"], "schedule_programs")
        self.assertIn("success", result["description_placeholders"]["notice"])
        self.assertEqual(self.client.data, before)

    async def open_ch1_program(self, **data):
        self.client.data.update(C042="1" * 7 + "0" * 21, C043="1" * 48, **data)
        await self.flow.async_step_schedule_select()
        programs = await self.flow.async_step_schedule_ch1()
        form = await self.flow.async_step_schedule_p1()
        return programs["description_placeholders"]["mode_warning"], form["description_placeholders"]["hint"]

    async def test_circuit_descriptions_follow_circuit_and_room_modes(self):
        warning, hint = await self.open_ch1_program(C012="2", C016="0", C020="1")
        self.assertEqual(warning, "")
        self.assertEqual(
            hint,
            "W aktywnych przedziałach temperatura zadana. Poza nimi pompa wyłączona, a przy opcji "
            "„Stale włączona gdy mieszacz” temperatura obniżona o „Temp. obniżenia”.",
        )
        _, hint = await self.open_ch1_program(C046="500")
        self.assertTrue(hint.endswith("o „Temp. obniżenia” (5\u00a0°C)."))
        _, hint = await self.open_ch1_program(C046="0")
        self.assertTrue(hint.endswith("o „Temp. obniżenia” (0\u00a0°C, bez zmiany)."))
        self.client.data.pop("C046")

        warning, hint = await self.open_ch1_program(C012="2", C016="0", C020="7")
        self.assertTrue(hint.startswith("Z mieszaczem: "))
        self.assertIn("<br>Bez mieszacza: ", hint)

        warning, hint = await self.open_ch1_program(C012="2", C016="3", C020="0")
        self.assertIn("Regulator pokojowy jest pomijany", warning)
        self.assertEqual(hint, "W aktywnych przedziałach pompa włączona, poza nimi wyłączona.")

        warning, hint = await self.open_ch1_program(C012="1", C016="3")
        self.assertEqual(warning, "")
        self.assertEqual(hint, "W aktywnych przedziałach temperatura komfortowa, poza nimi ekonomiczna.")
        _, hint = await self.open_ch1_program(C013="2150", C014="1800")
        self.assertEqual(
            hint, "W aktywnych przedziałach temperatura komfortowa (21.5\u00a0°C), poza nimi ekonomiczna (18\u00a0°C)."
        )
        for key in ("C013", "C014"):
            self.client.data.pop(key)

        warning, hint = await self.open_ch1_program(C012="1", C016="2", C020="1")
        self.assertIn("Program nie działa", warning)
        self.assertTrue(hint.startswith("Obieg: w aktywnych przedziałach temperatura zadana"))
        self.assertIn("<br>Regulator pokojowy: ", hint)

        _, hint = await self.open_ch1_program(C012="1", C016="2", C020="0")
        self.assertTrue(hint.startswith("Obieg: w aktywnych przedziałach pompa włączona, poza nimi wyłączona.<br>"))

        self.assertIn("Program nie działa – ani obieg, ani regulator pokojowy", warning)

        warning, _ = await self.open_ch1_program(C012="0", C016="3")
        self.assertEqual(
            warning,
            '<ha-alert alert-type="warning">Tryb pracy obiegu to „Wyłączony” – program zacznie działać po '
            "zmianie trybu obiegu na „Program czasowy” albo po ustawieniu obiegu na „Aktywny”, a regulatora "
            "pokojowego na „Program czasowy”.</ha-alert>",
        )

    async def test_dhw_programs_name_the_current_mode(self):
        self.client.data["DHWMode"] = "PumpStillOn"
        programs = await self.flow.async_step_schedule_select()
        self.assertIn("Tryb pracy CWU to „Pompa stale wł.”", programs["description_placeholders"]["mode_warning"])
        self.client.data["DHWMode"] = "Timer"
        programs = await self.flow.async_step_schedule_programs()
        self.assertEqual(programs["description_placeholders"]["mode_warning"], "")

    async def test_circuit_menu_marks_active_programs_and_what_they_control(self):
        self.client.data.update(K004="0" * 28, K005="0" * 48, K006="1", C042="1" * 7 + "0" * 21,
                                C043="1" * 48, C012="2", C016="0", C020="1", DHWMode="Timer")
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(menu["menu_options"], ["schedule_boiler", "schedule_ch1", "schedule_dhw", "init"])
        placeholders = menu["description_placeholders"]
        self.assertEqual(placeholders["boiler"], "")
        self.assertEqual(placeholders["boiler_control"], "")
        self.assertEqual(placeholders["ch1"], "✓ Program w użyciu")
        self.assertEqual(placeholders["ch1_control"], " – Mieszacz")
        self.assertEqual(placeholders["dhw"], "✓ Program w użyciu")
        self.assertEqual(placeholders["dhw_control"], "")
        step = translation_strings("pl")["options"]["step"]["schedule_select"]
        self.assertEqual(step["menu_options"]["schedule_ch1"].format(**placeholders), "CO1 – Mieszacz")
        programs = await self.flow.async_step_schedule_ch1()
        self.assertEqual(programs["description_placeholders"]["control"], " – Mieszacz")
        self.assertTrue(translation_strings("pl")["options"]["step"]["schedule_programs"]["description"]
                        .format(**programs["description_placeholders"])
                        .startswith("**CO1 – Mieszacz**\n\n"))

        for data, active, control in (
            (dict(C012="2", C020="0"), "✓ Program w użyciu", " – Pompa"),
            (dict(C012="2", C020="9"), "✓ Program w użyciu", ""),
            (dict(C012="1", C016="3"), "✓ Program w użyciu", " – Regulator pokojowy"),
            (dict(C012="1", C016="2"), "", ""),
            (dict(C012="0", C016="3"), "", ""),
        ):
            with self.subTest(data=data):
                self.client.data.update(data)
                placeholders = (await self.flow.async_step_schedule_select())["description_placeholders"]
                self.assertEqual((placeholders["ch1"], placeholders["ch1_control"]), (active, control))

    async def test_days_without_intervals_are_marked_in_menu_and_program_list(self):
        self.client.data.update(C012="2", C016="0", C020="1", C042="1111100" + "0" * 21, C043="1" * 48)
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(menu["description_placeholders"]["ch1"], "✓ Program w użyciu")
        programs = await self.flow.async_step_schedule_ch1()
        self.assertEqual(
            programs["description_placeholders"]["days_warning"],
            '<ha-alert alert-type="info">Dni bez przedziałów w żadnym programie: So, Nd – w te dni '
            "przez całą dobę obieg pracuje jak poza przedziałami.</ha-alert>",
        )
        # So i Nd w P2 bez godzin nadal nie mają przedziałów.
        self.client.data["C042"] = "1111100" + "0000011" + "0" * 14
        programs = await self.flow.async_step_schedule_programs()
        self.assertIn("programie: So, Nd –", programs["description_placeholders"]["days_warning"])

        self.client.data.update(C012="1", C016="3", C014="1800")
        programs = await self.flow.async_step_schedule_programs()
        self.assertIn(
            "przez całą dobę obowiązuje temperatura ekonomiczna (18\u00a0°C).",
            programs["description_placeholders"]["days_warning"],
        )

        self.client.data["C042"] = "0" * 28
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(menu["description_placeholders"]["ch1"], "⚠ Program w użyciu – brak przedziałów")
        programs = await self.flow.async_step_schedule_ch1()
        self.assertEqual(
            programs["description_placeholders"]["days_warning"],
            '<ha-alert alert-type="warning">Żaden program nie ma jednocześnie zaznaczonych dni i '
            "przedziałów – przez cały czas obowiązuje temperatura ekonomiczna (18\u00a0°C).</ha-alert>",
        )

        # Program, którego tryby pracy nie używają, nie dostaje ramki ani podpisu.
        self.client.data["C016"] = "2"
        programs = await self.flow.async_step_schedule_programs()
        self.assertEqual(programs["description_placeholders"]["days_warning"], "")
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(menu["description_placeholders"]["ch1"], "")

        self.client.data["DHWMode"] = "Timer"
        programs = await self.flow.async_step_schedule_dhw()
        self.assertEqual(
            programs["description_placeholders"]["days_warning"],
            '<ha-alert alert-type="info">Dni bez przedziałów w żadnym programie: So, Nd – w te dni '
            "przez całą dobę grzanie CWU jest wyłączone.</ha-alert>",
        )

    async def test_skzp02_and_skzp04_first_circuit_program_works_through_room_regulator(self):
        self.client.data.clear()
        self.client.data.update(DevId="id", TimeStamp="20-17-45", CH1RDays="1" * 28, CH1RHours="1" * 48,
                                CH1Mode="Stop", CH1RoomMode="Timer", CH1MixActive="On",
                                CH1RoomTempCom="2100", CH1RoomTempEco="1800")
        for dev_type, panel in (("SKZP-02S_V2.52", True), ("SKZP-04P_V3.16", False)):
            with self.subTest(dev_type=dev_type):
                self.client.data.update(DevType=dev_type, CH1Mode="Stop", CH1RoomMode="Timer")
                programs = await self.flow.async_step_schedule_select()
                warning = programs["description_placeholders"]["mode_warning"]
                self.assertIn("Tryb pracy obiegu to „Wyłączony” – program zacznie działać", warning)
                self.assertEqual("na panelu sterownika" in warning, panel)
                self.assertIn("a regulatora pokojowego na „Program czasowy”", warning)
                self.assertEqual(programs["description_placeholders"]["control"], "")

                self.client.data.update(CH1Mode="Active", CH1RoomMode="Comfort")
                programs = await self.flow.async_step_schedule_programs()
                self.assertEqual(
                    programs["description_placeholders"]["mode_warning"],
                    '<ha-alert alert-type="warning">Tryb pracy regulatora pokojowego to „Temp. komfortowa” – '
                    "program zacznie działać po zmianie trybu na „Program czasowy”.</ha-alert>",
                )
                form = await self.flow.async_step_schedule_p1()
                self.assertEqual(
                    form["description_placeholders"]["hint"],
                    "W aktywnych przedziałach temperatura komfortowa (21\u00a0°C), poza nimi ekonomiczna (18\u00a0°C).",
                )

                self.client.data.update(CH1RoomMode="Timer")
                programs = await self.flow.async_step_schedule_programs()
                self.assertEqual(programs["description_placeholders"]["mode_warning"], "")
                self.assertEqual(programs["description_placeholders"]["control"], " – Regulator pokojowy")

    async def test_several_circuits_show_a_circuit_menu_first(self):
        self.client.data.update(C042="1" * 28, C043="0" * 48)
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(menu["step_id"], "schedule_select")
        self.assertEqual(menu["menu_options"], ["schedule_ch1", "schedule_dhw", "init"])

        programs = await self.flow.async_step_schedule_dhw()
        self.assertEqual(programs["step_id"], "schedule_programs")
        self.assertEqual(programs["description_placeholders"]["circuit"], "CWU")
        self.assertEqual(programs["menu_options"][-1], "schedule_select")

        programs = await self.flow.async_step_schedule_ch1()
        self.assertEqual(programs["description_placeholders"]["p1"], "Pn–Nd · brak godzin")
        self.client.send_command.assert_not_awaited()

    async def test_program_summary_shortens_days_and_long_range_lists(self):
        await self.flow.async_step_schedule_select()
        days = lambda *flags: [bool(flag) for flag in flags]
        summary = self.flow._schedule_days_summary
        self.assertEqual(summary(days(1, 1, 0, 0, 0, 0, 0)), "Pn, Wt")
        self.assertEqual(summary(days(1, 1, 1, 0, 1, 0, 1)), "Pn–Śr, Pt, Nd")
        self.assertEqual(summary(days(0, 0, 0, 0, 0, 1, 1)), "So, Nd")
        program = {"days": days(1, 1, 1, 1, 1, 1, 1), "slots": [index % 4 == 0 for index in range(48)]}
        self.assertEqual(
            self.flow._schedule_program_summary(program),
            "Pn–Nd · " + ", ".join(f"{hour:02d}:00–{hour:02d}:30" for hour in range(0, 24, 2)),
        )

    async def test_back_options_match_profiles_and_every_menu_option_is_translated(self):
        for language in ("en", "pl"):
            steps = translation_strings(language)["options"]["step"]
            self.assertEqual(
                steps["schedule_select"]["menu_options"]["init"],
                steps["profiles"]["menu_options"]["init"],
            )
            for circuit in ("boiler", "ch1", "ch2", "ch3", "dhw", "dhwc"):
                self.assertIn(f"schedule_{circuit}", steps["schedule_select"]["menu_options"])
            programs = steps["schedule_programs"]
            # HA podstawia dane w tytule formularza, ale nie w tytule menu.
            self.assertNotIn("{", programs["title"])
            self.assertIn("{circuit}", programs["description"])
            self.assertIn("· {circuit} · {program}", steps["schedule_edit"]["title"])
            self.assertEqual(steps["schedule_edit"]["description"], "{hint}")
            self.assertTrue(programs["description"].endswith(
                "{notice}{clock_warning}{mode_warning}{days_warning}"))
            for index in range(1, 5):
                self.assertEqual(programs["menu_options"][f"schedule_p{index}"], f"Program {index}")
                self.assertEqual(
                    programs["menu_option_descriptions"][f"schedule_p{index}"], f"{{p{index}}}"
                )
            main_menu = {"en": "Main menu", "pl": "Menu główne"}[language]
            for step in ("schedule_offline", "schedule_missing", "schedule_changed"):
                self.assertEqual(
                    set(steps[step]["menu_options"]), {"schedule_select", "schedule_programs", "init"}
                )
                self.assertEqual(steps[step]["menu_options"]["init"], main_menu)
        self.client.send_command.assert_not_awaited()

    async def test_offline_controller_offers_a_retry(self):
        self.client.available = False
        menu = await self.flow.async_step_schedule_select()
        self.assertEqual(menu["step_id"], "schedule_offline")
        self.assertEqual(menu["menu_options"], ["schedule_select", "init"])

    async def test_invalid_ranges_and_changed_program_are_not_written(self):
        await self.flow.async_step_schedule_select()
        await self.flow.async_step_schedule_p2()
        result = await self.flow.async_step_schedule_edit({
            "ranges": [{"start": "19:00", "end": "18:00"}],
        })
        self.assertEqual(result["errors"], {"ranges": "schedule_invalid_ranges"})
        self.assertEqual(
            translation_strings("pl")["options"]["error"]["schedule_invalid_ranges"].format(
                **result["description_placeholders"]),
            "Godzina „Do” musi być późniejsza niż „Od” (19:00–18:00). Przedział przez północ podziel na dwa: "
            "19:00–24:00 i 00:00–18:00.",
        )
        self.assertEqual(self.flow.suggested_values["ranges"], [{"start": "19:00", "end": "18:00"}])
        result = await self.flow.async_step_schedule_edit({
            "ranges": [{"start": "08:00", "end": "09:00"}, {"start": "18:00", "end": "18:00"}],
        })
        self.assertEqual(result["errors"], {"ranges": "schedule_empty_range"})
        self.assertEqual(result["description_placeholders"]["range"], "18:00–18:00")

        result = await self.flow.async_step_schedule_edit({
            "ranges": [{"start": "18:10", "end": "19:00"}],
        })
        self.assertEqual(result["errors"], {"ranges": "schedule_invalid_time"})
        self.client.send_command.assert_not_awaited()

        self.client.data["DHWHours"] = "2" * 48
        result = await self.flow.async_step_schedule_edit({"days": [], "ranges": []})
        self.assertEqual(result["step_id"], "schedule_changed")
        self.assertEqual(result["menu_options"], ["schedule_programs", "init"])
        self.client.send_command.assert_not_awaited()

    async def test_technix_opens_the_edit_form(self):
        self.client.model = SKZP05T_MODEL
        self.client.data.pop("TimeStamp")
        await self.flow.async_step_schedule_select()
        result = await self.flow.async_step_schedule_p2()
        self.assertEqual(result["step_id"], "schedule_edit")
        self.assertEqual(self.flow.suggested_values["ranges"], [{"start": "06:00", "end": "07:00"}])
        self.client.send_command.assert_not_awaited()
