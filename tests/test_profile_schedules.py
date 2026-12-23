"""Programy czasowe w profilach nastaw."""

import asyncio
import unittest
from copy import deepcopy

from helpers import ProfileFixture, ProfileFlowFixture, translation_strings
from skzp_control import profiles
from skzp_control.device import get_technix_write_keys

WEEKDAYS = "1111100" + "0" * 21
EVERY_DAY = "1111111" + "0" * 21
MORNING = "0" * 12 + "1" * 4 + "0" * 32  # P1: 06:00–08:00
EARLY = "0" * 10 + "1" * 4 + "0" * 34  # P1: 05:00–07:00
DHW_KEY = "DHWDays|DHWHours"


def schedule_client(client, days=WEEKDAYS, hours=MORNING):
    client.data.update(DHWDays=days, DHWHours=hours)
    client.schedule_write_lock = asyncio.Lock()
    client._command_lock = asyncio.Lock()
    return client


class ProfileScheduleTests(ProfileFixture, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        schedule_client(self.client)

    def test_export_keeps_timel_fields(self):
        params, skipped = profiles.export_parameters(self.client)
        self.assertEqual((params["DHWDays"], params["DHWHours"]), (WEEKDAYS, MORNING))
        self.assertNotIn(DHW_KEY, params)
        self.assertFalse(skipped)

    def test_timel_fields_become_one_setting(self):
        catalog, valid, skipped = profiles.prepare_profile(
            self.client, self.profile({"DHWDays": EVERY_DAY, "DHWHours": EARLY.upper()}))
        self.assertEqual(valid, {DHW_KEY: f"{EVERY_DAY}|{EARLY}"})
        self.assertFalse(skipped)
        self.assertEqual(catalog[DHW_KEY].platform, "schedule")
        self.assertEqual(profiles.changed_parameters(catalog, valid, self.client.data), valid)
        self.assertEqual(profiles.changed_parameters(
            catalog, {DHW_KEY: f"{WEEKDAYS}|{MORNING}"}, self.client.data), {})

    def test_incomplete_invalid_and_missing_programs_are_skipped(self):
        cases = (
            ({"DHWDays": EVERY_DAY}, {"DHWDays": "schedule_incomplete"}),
            ({"DHWDays": EVERY_DAY, "DHWHours": "x" * 48},
             {"DHWDays": "invalid_value", "DHWHours": "invalid_value"}),
            ({"C042": EVERY_DAY, "C043": EARLY}, {"C042": "schedule", "C043": "schedule"}),
        )
        for params, expected in cases:
            with self.subTest(params=params):
                _, valid, skipped = profiles.prepare_profile(self.client, self.profile(params))
                self.assertFalse(valid)
                self.assertEqual(skipped, expected)

    def test_skzp05_ch1_fields_map_to_skzp02_pair(self):
        self.client.data.update(CH1RDays=WEEKDAYS, CH1RHours=MORNING)
        _, valid, skipped = profiles.prepare_profile(
            self.client, self.profile({"C042": EVERY_DAY, "C043": EARLY}))
        self.assertEqual(valid, {"CH1RDays|CH1RHours": f"{EVERY_DAY}|{EARLY}"})
        self.assertFalse(skipped)

    def test_legacy_ch2_fields_map_to_the_controller_pair(self):
        self.client.data.update(C142=WEEKDAYS, C143=MORNING)
        _, valid, skipped = profiles.prepare_profile(
            self.client, self.profile({"CH2Days": EVERY_DAY, "CH2Hours": EARLY}))
        self.assertEqual(valid, {"C142|C143": f"{EVERY_DAY}|{EARLY}"})
        self.assertFalse(skipped)

    async def test_programs_are_sent_after_settings_hours_first(self):
        sent = []

        async def send(command, **kwargs):
            self.assertTrue(kwargs["profile"])
            sent.append(command)
            if command.keys() <= {"DHWDays", "DHWHours"}:
                self.client.data.update(command)
            else:
                self.client.data["C030"] = "3500"
            self.client.updates.fire_soon()

        self.client.send_command = send
        selected = {DHW_KEY: f"{EVERY_DAY}|{EARLY}", "C030": "3500"}
        self.client.data["C030"] = "3000"
        result = await profiles.apply_profile(
            self.client, {}, self.profile({"DHWDays": EVERY_DAY, "DHWHours": EARLY, "C030": "3500"}),
            selected)
        self.assertEqual(result["error"], "")
        self.assertEqual(result["saved"], ["C030", DHW_KEY])
        self.assertEqual(sent[1:], [{"DHWHours": EARLY}, {"DHWDays": EVERY_DAY}])
        self.assertFalse(self.client.profile_import_active)
        self.assertFalse(self.client.schedule_write_lock.locked())

    async def test_unconfirmed_program_stops_sending(self):
        async def send(command, **kwargs):
            self.client.updates.fire_soon()

        self.client.send_command = send
        selected = {DHW_KEY: f"{EVERY_DAY}|{EARLY}"}
        with self.assertLogs("skzp_control", "WARNING") as logs:
            result = await profiles.apply_profile(
                self.client, {}, self.profile({"DHWDays": EVERY_DAY, "DHWHours": EARLY}), selected)
        # Jeden wpis z nazwą nastawy profilu, bez drugiego z zapisu programu.
        self.assertEqual(len(logs.output), 1)
        self.assertIn("Profile change not confirmed:", logs.output[0])
        self.assertEqual(result["error"], "profile_not_confirmed")
        self.assertEqual(result["failed"], [DHW_KEY])
        self.assertEqual(self.client.data["DHWDays"], WEEKDAYS)

    def test_technix_accepts_time_program_writes(self):
        keys = get_technix_write_keys("SKZP-05T_V7.01")
        self.assertTrue({"DHWDays", "DHWHours", "C042", "C043", "C142", "C143"} <= keys)


class ProfileScheduleFlowTests(ProfileFlowFixture, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        schedule_client(self.client)

    async def test_saved_profile_stores_timel_fields(self):
        view = await self.flow.async_step_profile_save()
        self.assertEqual(view["step_id"], "profile_settings")
        self.assertEqual(self.flow._profile_fields_by_page["schedules"], {"schedule_dhw": DHW_KEY})
        placeholders = view["description_placeholders"]
        self.assertEqual(placeholders["group_schedules"], "Programy czasowe")
        self.assertEqual(placeholders["label_schedule_dhw"], "CWU")
        self.assertIn("• Program 1: **Pn–Pt · 06:00–08:00**", placeholders["value_schedule_dhw"])
        self.assertIn("Program 2: **brak ustawień**", placeholders["value_schedule_dhw"])
        self.assert_section_translations(view)
        menu = await self.flow.async_step_profile_settings({"name": "Lato", **self.selection([DHW_KEY])})
        self.assertEqual(menu["step_id"], "profile_menu")
        stored = next(iter((await self.flow._profile_store().list()).values()))
        self.assertEqual(stored["params"], {"DHWDays": WEEKDAYS, "DHWHours": MORNING})

    async def test_send_preview_lists_only_changed_programs(self):
        profile_id = await self.add_profile({"DHWDays": EVERY_DAY, "DHWHours": EARLY})
        view = await self.load_profile(profile_id)
        value = view["description_placeholders"]["value_schedule_dhw"]
        self.assertEqual(
            value,
            "• Program 1<br>Sterownik: **Pn–Pt · 06:00–08:00**<br>Profil: **Pn–Nd · 05:00–07:00**",
        )
        self.assert_section_translations(view)
        confirm = await self.flow.async_step_profile_settings(self.selection([DHW_KEY]))
        self.assertEqual(confirm["step_id"], "profile_confirm")
        self.assertEqual(self.flow._profile_selected, {DHW_KEY: f"{EVERY_DAY}|{EARLY}"})
        changes = confirm["description_placeholders"]["changes"]
        self.assertIn("<td>CWU · Program 1</td><td><b>Pn–Nd · 05:00–07:00</b><br><small>Sterownik: Pn–Pt · 06:00–08:00</small></td>", changes)
        self.assertNotIn("Program 2", changes)

    async def test_update_summary_lists_only_changed_programs(self):
        profile_id = await self.add_profile({"DHWDays": WEEKDAYS, "DHWHours": "0" * 48})
        await self.update_from_controller(profile_id)
        view = await self.flow.async_step_profile_write_select()
        self.assertEqual(view["description_placeholders"]["form_title"], "Aktualizacja profilu")
        self.assertTrue(view["description_placeholders"]["form_description"].startswith(
            "Zaznacz nastawy do aktualizacji w profilu."))
        confirm = await self.flow.async_step_profile_settings(self.selection([DHW_KEY]))
        changes = confirm["description_placeholders"]["changes"]
        self.assertIn("<td>CWU · Program 1</td><td><b>Pn–Pt · 06:00–08:00</b><br><small>Profil: Pn–Pt · brak godzin</small></td>", changes)
        self.assertNotIn("Program 2", changes)

    async def test_identical_programs_share_one_line_and_row(self):
        self.client.data.update(DHWDays="0" * 28, DHWHours="0" * 48)
        view = await self.flow.async_step_profile_save()
        self.assertEqual(view["description_placeholders"]["value_schedule_dhw"], "Sterownik: **brak ustawień**")

    async def test_update_shows_missing_program_once(self):
        profile_id = await self.add_profile({"C030": "3500"})
        self.client.data.update(C042="0" * 28, C043="0" * 48)
        await self.update_from_controller(profile_id)
        view = await self.flow.async_step_profile_write_select()
        self.assertEqual(
            view["description_placeholders"]["value_schedule_dhw"],
            "• Program 1<br>Profil: **brak nastawy**<br>Sterownik: **Pn–Pt · 06:00–08:00**<br><br>"
            + "<br><br>".join(f"• Program {number}<br>Profil: **brak nastawy**<br>Sterownik: **brak ustawień**"
                              for number in range(2, 5)),
        )
        self.assertEqual(view["description_placeholders"]["value_schedule_ch1"],
                         "<br><br>".join(f"• Program {number}<br>Profil: **brak nastawy**<br>"
                                         "Sterownik: **brak ustawień**" for number in range(1, 5)))

    async def preview_value(self, days, hours, controller_days, controller_hours):
        self.client.data.update(DHWDays=controller_days, DHWHours=controller_hours)
        view = await self.load_profile(await self.add_profile({"DHWDays": days, "DHWHours": hours}))
        return view["description_placeholders"]["value_schedule_dhw"]

    async def test_all_programs_changing_alike_keep_blocks(self):
        value = await self.preview_value("1" * 28, MORNING.replace("1", "f"), "0" * 28, "0" * 48)
        self.assertEqual(value, "<br><br>".join(
            f"• Program {number}<br>Sterownik: **brak ustawień**<br>Profil: **Pn–Nd · 06:00–08:00**"
            for number in range(1, 5)))

    async def test_only_changed_programs_get_blocks(self):
        value = await self.preview_value(
            "1" * 14 + "0" * 14, MORNING.replace("1", "3"), "0" * 28, "0" * 48)
        self.assertEqual(
            value,
            "• Program 1<br>Sterownik: **brak ustawień**<br>Profil: **Pn–Nd · 06:00–08:00**<br><br>"
            "• Program 2<br>Sterownik: **brak ustawień**<br>Profil: **Pn–Nd · 06:00–08:00**",
        )

    async def test_programs_differing_on_both_sides_get_blocks(self):
        value = await self.preview_value(
            "1111111" + "1111100" + "0" * 14, MORNING.replace("1", "3"),
            "1111100" + "1111111" + "0" * 14, EARLY.replace("1", "3"))
        self.assertEqual(
            value,
            "• Program 1<br>Sterownik: **Pn–Pt · 05:00–07:00**<br>Profil: **Pn–Nd · 06:00–08:00**<br><br>"
            "• Program 2<br>Sterownik: **Pn–Nd · 05:00–07:00**<br>Profil: **Pn–Pt · 06:00–08:00**",
        )

    async def test_edit_hides_programs_and_keeps_them(self):
        profile_id = await self.add_profile({"DHWDays": EVERY_DAY, "DHWHours": EARLY, "C030": "3500"})
        view = await self.open_edit_values(profile_id)
        self.assertNotIn("schedules", self.flow._profile_fields_by_page)
        self.assertIn("Edytuj programy czasowe", view["description_placeholders"]["schedules"])
        page = next(page for page, fields in self.flow._profile_fields_by_page.items() if "C030" in fields.values())
        field = next(field for field, key in self.flow._profile_fields_by_page[page].items() if key == "C030")
        await self.flow.async_step_profile_settings({page: {field: 40}})
        await self.flow.async_step_profile_write_commit()
        stored = (await self.flow._profile_store().list())[profile_id]
        self.assertEqual(stored["params"], {"DHWDays": EVERY_DAY, "DHWHours": EARLY, "C030": "4000"})

    async def test_removing_a_program_drops_both_fields(self):
        profile_id = await self.add_profile({"DHWDays": EVERY_DAY, "DHWHours": EARLY, "C030": "3500"})
        await self.pick_profile(profile_id)
        view = await self.flow.async_step_profile_edit_settings()
        self.assertIn("schedules", self.flow._profile_fields_by_page)
        self.assert_section_translations(view)
        self.assertEqual(view["description_placeholders"]["group_schedules"], "Programy czasowe")
        self.assertTrue(view["description_placeholders"]["value_schedule_dhw"].startswith("Profil:<br>• Program 1: **Pn–Nd"))
        await self.flow.async_step_profile_edit_settings(self.edit_selection(view, remove=[DHW_KEY]))
        confirm = await self.flow.async_step_profile_edit_values({})
        self.assertIn("Nastawy do usunięcia z profilu (1)", confirm["description_placeholders"]["changes"])
        await self.flow.async_step_profile_write_commit()
        stored = (await self.flow._profile_store().list())[profile_id]
        self.assertEqual(stored["params"], {"C030": "3500"})

    async def test_profile_menu_summarizes_settings_and_programs(self):
        profile_id = await self.add_profile({"DHWDays": EVERY_DAY, "DHWHours": EARLY,
                                             "C030": "3500", "BoilerTempCmd": "6000"})
        menu = await self.pick_profile(profile_id)
        self.assertTrue(menu["description_placeholders"]["details"].startswith(
            "\n\n<small>Nastawy: 2 · Programy czasowe: CWU<br>Ostatnia aktualizacja: "))
        for language in ("pl", "en"):
            step = translation_strings(language)["options"]["step"]["profile_menu"]
            self.assertIn("Programy czasowe: CWU", step["description"].format(**menu["description_placeholders"]))
        await self.flow._profile_store().delete(profile_id)
        only_programs = await self.add_profile({"DHWDays": EVERY_DAY, "DHWHours": EARLY})
        menu = await self.pick_profile(only_programs)
        self.assertTrue(menu["description_placeholders"]["details"].startswith(
            "\n\n<small>Programy czasowe: CWU<br>Ostatnia"))

    async def test_profile_forms_name_the_profile_in_title(self):
        profile_id = await self.add_profile({"DHWDays": EVERY_DAY, "DHWHours": EARLY, "C030": "3500"})

        def title(screen, language="pl"):
            step = translation_strings(language)["options"]["step"][screen["step_id"]]
            return step["title"].format(**screen.get("description_placeholders") or {})

        self.assertEqual(title(await self.load_profile(profile_id)), "Wczytywanie profilu · Test")
        self.assertEqual(title(await self.load_profile(profile_id), "en"), "Wczytywanie profilu · Test")
        await self.flow.async_step_profile_menu()
        edit = await self.flow.async_step_profile_edit_settings()
        self.assertEqual(title(edit), "Edycja nastaw · Test")
        values = await self.flow.async_step_profile_edit_settings(self.edit_selection(edit))
        self.assertEqual(values["description_placeholders"]["form_heading"], "Edycja nastaw · Test")
        await self.flow.async_step_profile_menu()
        self.assertEqual(title(await self.flow.async_step_profile_rename()), "Zmiana nazwy i opisu · Test")
        await self.flow.async_step_profile_menu()
        self.assertEqual(title(await self.flow.async_step_profile_export()), "Pobieranie profilu · Test")

    def assert_section_translations(self, view):
        for language in ("pl", "en"):
            section = translation_strings(language)["options"]["step"]["profile_settings"]["sections"]["schedules"]
            section["name"].format(**view["description_placeholders"])
            for field in self.flow._profile_fields_by_page["schedules"]:
                section["data"][field].format(**view["description_placeholders"])
                section["data_description"][field].format(**view["description_placeholders"])



    async def test_add_settings_adds_missing_program(self):
        profile_id = await self.add_profile({"C030": "3500"})
        await self.pick_profile(profile_id)
        view = await self.flow.async_step_profile_edit_settings()
        await self.flow.async_step_profile_edit_settings(self.edit_selection(view, add=[DHW_KEY]))
        confirm = await self.flow.async_step_profile_edit_values({})
        self.assertIn("Nastawy do dodania do profilu (1)", confirm["description_placeholders"]["changes"])
        menu = await self.flow.async_step_profile_write_commit()
        self.assertIn("Zapisano zmiany w profilu: dodane 1.", menu["description_placeholders"]["notice"])
        stored = (await self.flow._profile_store().list())[profile_id]
        self.assertEqual(stored["params"], {"C030": "3500", "DHWDays": WEEKDAYS, "DHWHours": MORNING})


class ProfileScheduleEditorTests(ProfileFlowFixture, unittest.IsolatedAsyncioTestCase):
    """Edycja programów czasowych zapisanych w profilu, bez sterownika."""

    def setUp(self):
        super().setUp()
        schedule_client(self.client)

    async def open_programs(self, params):
        profile_id = await self.add_profile(params)
        menu = await self.pick_profile(profile_id)
        self.assertIn("profile_schedules", menu["menu_options"])
        return profile_id, await self.flow.async_step_profile_schedules()

    async def test_menu_offers_programs_only_for_profiles_with_programs(self):
        menu = await self.pick_profile(await self.add_profile({"C030": "3500"}))
        self.assertNotIn("profile_schedules", menu["menu_options"])

    async def test_single_circuit_edit_saves_only_the_profile(self):
        profile_id, programs = await self.open_programs(
            {"DHWDays": EVERY_DAY, "DHWHours": EARLY, "C030": "3500"})
        self.assertEqual(programs["step_id"], "profile_schedule_programs")
        self.assertEqual(programs["menu_options"][-1], "profile_menu")
        self.assertEqual(programs["description_placeholders"]["circuit"], "CWU")
        self.assertEqual(programs["description_placeholders"]["p1"], "Pn–Nd · 05:00–07:00")
        self.assert_translated_screen(programs)
        form = await self.flow.async_step_profile_schedule_p2()
        self.assertEqual(form["step_id"], "profile_schedule_edit")
        self.assertEqual(form["description_placeholders"]["program"], "Program 2")
        self.assertEqual(self.flow.suggested_values, {"days": [], "ranges": []})
        self.assert_translated_screen(form)
        programs = await self.flow.async_step_profile_schedule_edit({
            "days": ["sat", "sun"],
            "ranges": [{"start": "08:00", "end": "10:00"}, {"start": "09:00", "end": "11:00"}]})
        self.assertEqual(programs["step_id"], "profile_schedule_programs")
        notice = programs["description_placeholders"]["notice"]
        self.assertIn('<ha-alert alert-type="success">Zapisano w profilu: CWU · Program 2.<br>', notice)
        self.assertIn("08:00–11:00", notice)
        self.assertEqual(programs["description_placeholders"]["p2"], "So, Nd · 08:00–11:00")
        stored = (await self.flow._profile_store().list())[profile_id]
        self.assertEqual(stored["params"]["DHWDays"], EVERY_DAY[:7] + "0000011" + "0" * 14)
        self.assertEqual(stored["params"]["DHWHours"], EARLY[:16] + "2" * 6 + EARLY[22:])
        self.assertEqual(stored["params"]["C030"], "3500")
        self.client.send_command.assert_not_called()

    async def test_unchanged_and_invalid_program(self):
        profile_id, _ = await self.open_programs({"DHWDays": EVERY_DAY, "DHWHours": EARLY})
        await self.flow.async_step_profile_schedule_p1()
        self.assertEqual(self.flow.suggested_values,
                         {"days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                          "ranges": [{"start": "05:00", "end": "07:00"}]})
        form = await self.flow.async_step_profile_schedule_edit(
            {"days": ["mon"], "ranges": [{"start": "10:00", "end": "09:00"}]})
        self.assertEqual(form["errors"], {"ranges": "schedule_invalid_ranges"})
        self.assertEqual((form["description_placeholders"]["start"], form["description_placeholders"]["end"]),
                         ("10:00", "09:00"))
        self.assert_translated_screen(form)
        programs = await self.flow.async_step_profile_schedule_edit(
            {"days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
             "ranges": [{"start": "05:00", "end": "07:00"}]})
        self.assertIn('<ha-alert alert-type="info">Brak zmian do zapisania.</ha-alert>',
                      programs["description_placeholders"]["notice"])
        stored = (await self.flow._profile_store().list())[profile_id]
        self.assertEqual((stored["params"]["DHWDays"], stored["params"]["DHWHours"]), (EVERY_DAY, EARLY))

    async def test_boiler_program_form_explains_intervals(self):
        _, programs = await self.open_programs(
            {"K004": EVERY_DAY, "K005": "1" * 48, "K006": "1", "C030": "3500"})
        self.assertEqual(programs["description_placeholders"]["circuit"], "Kocioł")
        self.assertIn("Tryb pracy kotła zapisany w profilu to „Stała temp.”", programs["description_placeholders"]["mode_warning"])
        self.assert_translated_screen(programs)
        form = await self.flow.async_step_profile_schedule_p1()
        self.assertTrue(form["description_placeholders"]["hint"].startswith("\n\nW aktywnych przedziałach temperatura zadana"))
        self.assertNotIn("ha-alert", form["description_placeholders"]["hint"])
        self.assert_translated_screen(form)

    async def test_program_list_without_boiler_mode_has_no_mode_notice(self):
        _, programs = await self.open_programs({"K004": EVERY_DAY, "K005": "1" * 48})
        self.assertEqual(programs["description_placeholders"]["mode_warning"], "")

    async def test_skzp02_second_circuit_form_and_list(self):
        await self.open_programs({"CH2Days": EVERY_DAY, "CH2Hours": EARLY, "CH2Mode": "Active"})
        programs = await self.flow.async_step_profile_schedule_programs()
        self.assertEqual(
            programs["description_placeholders"]["mode_warning"],
            '<ha-alert alert-type="warning">Tryb pracy obiegu zapisany w profilu to „Aktywny” – program '
            "zacznie działać po zmianie trybu na „Program czasowy”.</ha-alert>",
        )
        form = await self.flow.async_step_profile_schedule_p1()
        self.assertEqual(form["description_placeholders"]["hint"],
                         "\n\nW aktywnych przedziałach pompa włączona, poza nimi wyłączona.")

    async def test_stopped_circuit_notice_offers_both_ways(self):
        await self.open_programs({"C042": EVERY_DAY, "C043": EARLY, "C012": "0", "C016": "3"})
        programs = await self.flow.async_step_profile_schedule_programs()
        self.assertIn("zapisany w profilu to „Wyłączony” – program zacznie działać po zmianie trybu obiegu "
                      "na „Program czasowy” albo", programs["description_placeholders"]["mode_warning"])
        self.assert_translated_screen(programs)

    async def test_circuit_notices_name_the_profile(self):
        await self.open_programs({"C042": EVERY_DAY, "C043": EARLY, "C012": "1", "C016": "2"})
        programs = await self.flow.async_step_profile_schedule_programs()
        self.assertIn("„Program czasowy” zapisanego w profilu", programs["description_placeholders"]["mode_warning"])
        self.assert_translated_screen(programs)

    async def test_circuit_notice_for_ignored_room_regulator_names_the_profile(self):
        await self.open_programs({"C042": EVERY_DAY, "C043": EARLY, "C012": "2", "C016": "3"})
        programs = await self.flow.async_step_profile_schedule_programs()
        self.assertIn("tryb pracy obiegu zapisany w profilu", programs["description_placeholders"]["mode_warning"])

    async def test_active_circuit_without_saved_room_mode_explains_room_regulator(self):
        await self.open_programs({"C042": EVERY_DAY, "C043": EARLY, "C012": "1"})
        programs = await self.flow.async_step_profile_schedule_programs()
        self.assertEqual(programs["description_placeholders"]["mode_warning"], "")
        form = await self.flow.async_step_profile_schedule_p1()
        self.assertEqual(form["description_placeholders"]["hint"],
                         "\n\nW aktywnych przedziałach temperatura komfortowa, poza nimi ekonomiczna.")

    async def test_profile_menu_marks_active_program_from_saved_modes(self):
        _, menu = await self.open_programs({"DHWDays": EVERY_DAY, "DHWHours": EARLY, "DHWMode": "Timer",
                                            "C042": EVERY_DAY, "C043": EARLY, "C012": "1", "C016": "3"})
        self.assertEqual(menu["step_id"], "profile_schedules")
        self.assertEqual(menu["description_placeholders"]["dhw"], "✓ Program w użyciu")
        self.assertEqual(menu["description_placeholders"]["ch1"], "✓ Program w użyciu")
        self.assertEqual(menu["description_placeholders"]["ch1_control"], " – Regulator pokojowy")
        self.assert_translated_screen(menu)
        programs = await self.flow.async_step_profile_schedule_ch1()
        self.assertEqual(programs["description_placeholders"]["control"], " – Regulator pokojowy")
        self.assert_translated_screen(programs)

    async def test_profile_marks_days_without_intervals_with_saved_values(self):
        _, menu = await self.open_programs({"DHWDays": "0" * 28, "DHWHours": EARLY, "DHWMode": "Timer",
                                            "C042": "1111100" + "0" * 21, "C043": EARLY,
                                            "C012": "1", "C016": "3", "C013": "2100", "C014": "1700"})
        self.assertEqual(menu["description_placeholders"]["dhw"], "⚠ Program w użyciu – brak przedziałów")
        self.assertEqual(menu["description_placeholders"]["ch1"], "✓ Program w użyciu")
        programs = await self.flow.async_step_profile_schedule_ch1()
        self.assertEqual(
            programs["description_placeholders"]["days_warning"],
            '<ha-alert alert-type="info">Dni bez przedziałów w żadnym programie: So, Nd – w te dni '
            "przez całą dobę obowiązuje temperatura ekonomiczna (17\u00a0°C).</ha-alert>",
        )
        self.assert_translated_screen(programs)
        form = await self.flow.async_step_profile_schedule_p1()
        self.assertEqual(
            form["description_placeholders"]["hint"],
            "\n\nW aktywnych przedziałach temperatura komfortowa (21\u00a0°C), poza nimi ekonomiczna (17\u00a0°C).",
        )

    async def test_skzp02_first_circuit_notice_uses_profile_model(self):
        self.client.data["DevType"] = "SKZP-02S_V2.52"
        await self.open_programs({"CH1RDays": EVERY_DAY, "CH1RHours": EARLY, "CH1Mode": "Stop"})
        programs = await self.flow.async_step_profile_schedule_programs()
        warning = programs["description_placeholders"]["mode_warning"]
        self.assertIn("Tryb pracy obiegu zapisany w profilu to „Wyłączony”", warning)
        self.assertIn("na „Program czasowy” na panelu sterownika", warning)
        self.assert_translated_screen(programs)

    async def test_circuit_without_saved_modes_explains_both_uses(self):
        await self.open_programs({"C042": EVERY_DAY, "C043": EARLY})
        programs = await self.flow.async_step_profile_schedule_programs()
        self.assertEqual(programs["description_placeholders"]["mode_warning"], "")
        form = await self.flow.async_step_profile_schedule_p1()
        self.assertEqual(form["description_placeholders"]["hint"].count("<br>"), 2)
        self.assertIn("Obieg bez mieszacza: ", form["description_placeholders"]["hint"])
        self.assert_translated_screen(form)

    async def test_several_circuits_work_without_controller(self):
        _, menu = await self.open_programs(
            {"DHWDays": EVERY_DAY, "DHWHours": EARLY, "CH1RDays": WEEKDAYS, "CH1RHours": MORNING})
        self.assertEqual(menu["step_id"], "profile_schedules")
        self.assertEqual(menu["menu_options"], ["profile_schedule_ch1", "profile_schedule_dhw", "profile_menu"])
        self.assertEqual(menu["description_placeholders"]["ch1"], "")
        self.assertEqual(menu["description_placeholders"]["dhw"], "")
        self.assert_translated_screen(menu)
        self.flow.hass.data["skzp_control"].clear()
        programs = await self.flow.async_step_profile_schedule_ch1()
        self.assertEqual(programs["menu_options"][-1], "profile_schedules")
        self.assertEqual(programs["description_placeholders"]["circuit"], "CO1")
        await self.flow.async_step_profile_schedule_p1()
        programs = await self.flow.async_step_profile_schedule_edit(
            {"days": ["mon"], "ranges": [{"start": "06:00", "end": "08:00"}]})
        self.assertIn("Zapisano w profilu: CO1 · Program 1.", programs["description_placeholders"]["notice"])

    async def test_profile_changed_in_other_window_is_not_overwritten(self):
        profile_id, _ = await self.open_programs({"DHWDays": EVERY_DAY, "DHWHours": EARLY})
        await self.flow.async_step_profile_schedule_p1()
        other = deepcopy((await self.flow._profile_store().list())[profile_id])
        other["_meta"]["name"] = "Inna"
        await self.flow._profile_store().update(
            profile_id, other, (await self.flow._profile_store().list())[profile_id])
        result = await self.flow.async_step_profile_schedule_edit(
            {"days": ["mon"], "ranges": [{"start": "06:00", "end": "08:00"}]})
        self.assertEqual(result["errors"]["base"], "profile_changed")
        stored = (await self.flow._profile_store().list())[profile_id]
        self.assertEqual(stored["params"]["DHWDays"], EVERY_DAY)

if __name__ == "__main__":
    unittest.main()
