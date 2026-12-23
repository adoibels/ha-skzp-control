"""Testy tworzenia, aktualizacji, edycji i usuwania nastaw profili."""

from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, patch

import support
from helpers import ProfileFlowFixture, translation_strings
from skzp_control import profiles


class ProfileWorkflowTests(ProfileFlowFixture, unittest.IsolatedAsyncioTestCase):

    async def test_empty_store_skips_menus_and_existing_store_has_back(self):
        result = await self.flow.async_step_profile_save()
        self.assertEqual(result["step_id"], "profile_settings")
        result = await self.flow.async_step_profile_import()
        self.assertEqual(result["step_id"], "profile_file")
        await self.add_profile({"BoilerTempCmd": "6500"})
        # Zapis zawsze tworzy nowy profil; aktualizacja jest w menu profilu.
        result = await self.flow.async_step_profile_save()
        self.assertEqual(result["step_id"], "profile_settings")
        # Import zawsze tworzy nowy profil, więc od razu prosi o plik.
        result = await self.flow.async_step_profile_import()
        self.assertEqual(result["step_id"], "profile_file")
        self.client.send_command.assert_not_called()

    async def test_new_profile_saves_only_selected_snapshot_after_confirmation(self):
        view = await self.flow.async_step_profile_save()
        self.assertEqual(view["step_id"], "profile_settings")
        # Nazwa i opis stoją nad nastawami w tym samym formularzu.
        self.assertEqual([field.name for field in list(view["data_schema"].schema)[:2]], ["name", "description"])
        self.assertEqual(view["description_placeholders"]["form_heading"], "Nowy profil")
        self.assertTrue(view["description_placeholders"]["form_description"].startswith(
            "Wpisz nazwę profilu i zaznacz nastawy do zapisania."))
        self.assert_translated_screen(view)
        self.assertEqual((view["description_placeholders"]["label_name"],
                          view["description_placeholders"]["label_description"]), ("Nazwa profilu", "Opis"))
        # Nowy profil podaje źródło wartości jak edycja profilu.
        values = {key: text for key, text in view["description_placeholders"].items() if key.startswith("value_")}
        self.assertTrue(values)
        self.assertTrue(all(text.startswith("Sterownik:") for text in values.values()), values)
        self.assertTrue(all(self.defaults(view).values()))
        self.assertFalse(await self.flow._profile_store().list())
        self.client.data["BoilerTempCmd"] = "7500"
        menu = await self.flow.async_step_profile_settings(
            {"name": "Nowy", "description": "Opis", **self.selection(["BoilerTempCmd"])})
        self.assertEqual(menu["step_id"], "profile_menu")
        self.assertIn("Utworzono profil.", menu["description_placeholders"]["notice"])
        record = next(iter((await self.flow._profile_store().list()).values()))
        self.assertEqual(record["params"], {"BoilerTempCmd": "6000"})
        self.assertEqual(record["_meta"]["description"], "Opis")
        self.client.send_command.assert_not_called()

    async def test_controller_update_preserves_unchecked_and_metadata(self):
        record = profiles.create_profile(self.client, "Zima", {
            "BoilerTempCmd": "6500", "C030": "5000", "C031": "1", "Unsupported": "keep"})
        record["_meta"]["description"] = "Pełny opis"
        pid = await self.flow._profile_store().add(record)
        view = await self.update_from_controller(pid)
        self.assertTrue(self.defaults(view)["BoilerTempCmd"])
        self.assertTrue(self.defaults(view)["C030"])
        self.assertIn("Sterownik:", view["description_placeholders"]["value_ch1_return_temp_min"])
        await self.flow.async_step_profile_write_select(self.selection(["BoilerTempCmd"]))
        await self.flow.async_step_profile_write_commit()
        records = await self.flow._profile_store().list()
        self.assertEqual(list(records), [pid])
        saved = records[pid]
        self.assertEqual(saved["params"], {**record["params"], "BoilerTempCmd": "6000"})
        self.assertEqual(saved["_meta"]["name"], "Zima")
        self.assertEqual(saved["_meta"]["description"], "Pełny opis")
        self.assertEqual(saved["_meta"]["date"], record["_meta"]["date"])
        self.assertIn("updated_at", saved["_meta"])
        menu = await self.flow.async_step_profile_menu()
        self.assertIn("Ostatnia aktualizacja:", menu["description_placeholders"]["details"])
        self.client.send_command.assert_not_called()

    async def test_import_update_compares_profiles_and_preserves_missing(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000", "C030": "5000", "C031": "1"})
        self.client.data["BoilerTempCmd"] = "7000"
        self.env["_read_upload"] = lambda *_: profiles.create_profile(
            self.client, "Plik", {"BoilerTempCmd": "6000", "C031": "0", "Token": "secret"})
        await self.pick_profile(pid)
        await self.flow.async_step_profile_update_file()
        view = await self.flow.async_step_profile_file({"file": "id"})
        # Otwarty profil jest celem aktualizacji, więc nie trzeba go wybierać z listy.
        self.assertEqual(view["step_id"], "profile_settings")
        self.assertEqual(self.flow._profile_target_id, pid)
        self.assertEqual(self.defaults(view), {"C031": True})
        self.assertNotIn("value_boiler_temp_setpoint", view["description_placeholders"])
        self.assertEqual(view["description_placeholders"]["value_ch1_return_protection"],
                         "Profil: **Włączony** · Plik: **Wyłączony**")
        self.assertIn("Plik:", view["description_placeholders"]["value_ch1_return_protection"])
        await self.flow.async_step_profile_write_select(self.selection(["C031"]))
        await self.flow.async_step_profile_write_commit()
        saved = (await self.flow._profile_store().list())[pid]
        self.assertEqual(saved["params"], {"BoilerTempCmd": "6000", "C030": "5000", "C031": "0"})
        self.assertEqual(saved["_meta"]["name"], "Test")
        self.client.send_command.assert_not_called()

    async def test_update_new_parameter_unchecked_and_alias_replaced_once(self):
        pid = await self.add_profile({"CH1ReturnTempCmd": "5000"})
        view = await self.update_from_controller(pid)
        defaults = self.defaults(view)
        self.assertTrue(defaults.pop("C030"))
        self.assertFalse(any(defaults.values()))
        self.assertIn("C031", defaults)
        await self.flow.async_step_profile_write_select(self.selection(["C030", "C031"]))
        await self.flow.async_step_profile_write_commit()
        saved = (await self.flow._profile_store().list())[pid]
        self.assertEqual(saved["params"], {"C030": "3000", "C031": "0"})

    async def test_update_cancel_and_concurrent_change_do_not_overwrite(self):
        pid = await self.add_profile({"BoilerTempCmd": "6500", "C031": "1"})
        original = deepcopy((await self.flow._profile_store().list())[pid])
        await self.update_from_controller(pid)
        await self.flow.async_step_profile_write_cancel()
        self.assertEqual((await self.flow._profile_store().list())[pid], original)
        await self.update_from_controller(pid)
        result = await self.flow.async_step_profile_write_select(self.selection(["BoilerTempCmd"]))
        self.assertEqual(result["step_id"], "profile_update_confirm")
        store = self.flow._profile_store()
        snapshot = (await store.list())[pid]
        renamed = deepcopy(snapshot)
        renamed["_meta"]["name"] = "Zmieniony w innym oknie"
        await store.update(pid, renamed, snapshot)
        result = await self.flow.async_step_profile_write_commit()
        self.assertEqual(result["errors"]["base"], "profile_changed")
        saved = (await self.flow._profile_store().list())[pid]
        self.assertEqual(saved["params"], original["params"])
        self.assertEqual(saved["_meta"]["name"], "Zmieniony w innym oknie")
        self.client.send_command.assert_not_called()

    async def test_taken_name_is_an_error_when_saving_new_profile(self):
        pid = await self.add_profile({"C031": "1"})
        await self.flow.async_step_profile_save()
        # Wielkość liter i spacje nie mają znaczenia.
        result = await self.flow.async_step_profile_settings({"name": " test ", **self.selection(["C031"])})
        self.assertEqual(result["step_id"], "profile_settings")
        self.assertEqual(result["errors"]["base"], "profile_name_exists")
        self.assert_translated_screen(result)
        self.assertEqual(len(await self.flow._profile_store().list()), 1)
        result = await self.flow.async_step_profile_settings({"name": "Inny", **self.selection(["C031"])})
        self.assertEqual(result["step_id"], "profile_menu")
        records = await self.flow._profile_store().list()
        self.assertEqual(sorted(record["_meta"]["name"] for record in records.values()), ["Inny", "Test"])
        self.assertEqual(records[pid]["params"], {"C031": "1"})
        self.client.send_command.assert_not_called()

    async def test_taken_name_is_an_error_when_renaming(self):
        first = await self.flow._profile_store().add(
            profiles.create_profile(self.client, "Lato", {"C031": "1"}))
        second = await self.flow._profile_store().add(
            profiles.create_profile(self.client, "Zima", {"C031": "0"}))
        await self.pick_profile(second)
        result = await self.flow.async_step_profile_rename({"name": "lato", "description": "nowy"})
        self.assertEqual(result["step_id"], "profile_rename")
        self.assertEqual(result["errors"]["base"], "profile_name_exists")
        self.assertEqual((await self.flow._profile_store().list())[second]["_meta"]["name"], "Zima")
        # Własna nazwa profilu nie jest zajęta.
        result = await self.flow.async_step_profile_rename({"name": "Zima", "description": "nowy"})
        self.assertEqual(result["step_id"], "profile_menu")
        self.assertEqual((await self.flow._profile_store().list())[second]["_meta"]["description"], "nowy")
        self.assertEqual((await self.flow._profile_store().list())[first]["params"], {"C031": "1"})

    async def test_import_suggests_free_name_for_taken_one(self):
        await self.flow._profile_store().add(profiles.create_profile(self.client, "Plik", {"C031": "1"}))
        await self.flow._profile_store().add(profiles.create_profile(self.client, "Plik (2)", {"C031": "1"}))
        self.env["_read_upload"] = lambda *_: profiles.create_profile(self.client, "Plik", {"C031": "0"})
        review = await self.import_file()
        self.assertEqual(self.field(review, "name")[0].options["default"], "Plik (3)")
        menu = await self.finish_import({"name": "Plik (3)", "description": ""})
        self.assertEqual(menu["step_id"], "profile_menu")
        result = await self.import_file()
        result = await self.flow.async_step_profile_import_review({"name": "plik", "description": ""})
        self.assertEqual(result["step_id"], "profile_import_review")
        self.assertEqual(result["errors"]["base"], "profile_name_exists")
        self.assertEqual(len(await self.flow._profile_store().list()), 3)

    async def test_edit_numbers_modes_and_switches_only_changes_profile(self):
        self.client.data["K006"] = "1"
        pid = await self.add_profile({"BoilerTempCmd": "6000", "K006": "1", "C031": "0", "Unsupported": "keep"})
        view = await self.open_edit_values(pid)
        self.assertEqual(view["step_id"], "profile_settings")
        self.assertEqual(view["description_placeholders"]["form_title"], "Edycja nastaw")
        self.assert_translated_screen(view)
        self.assertEqual(view["description_placeholders"]["value_boiler_temp_setpoint"],
                         "Profil: **60 °C** · Zakres: **40–90 °C**")
        group = next(value for key, value in view["data_schema"].schema.items() if key.name == "boiler_burner")
        native = next(key.options["default"] for key in group.schema if key.name == "boiler_temp_setpoint")
        self.assertEqual(native, 60)
        result = await self.flow.async_step_profile_settings({
            "boiler_burner": {"boiler_temp_setpoint": 65, "boiler_mode": "timer"}, "ch1": {"ch1_return_protection": "on"}})
        self.assertEqual(result["step_id"], "profile_edit_confirm")
        self.assertIn("Nastawy do aktualizacji (3)", result["description_placeholders"]["changes"])
        self.assertNotIn("Nastawy do dodania", result["description_placeholders"]["changes"])
        self.assertIn("<td><b>65 °C</b><br><small>Profil: 60 °C</small></td>",
                      result["description_placeholders"]["changes"])
        self.assertEqual((await self.flow._profile_store().list())[pid]["params"]["K006"], "1")
        back = await self.flow.async_step_profile_write_back()
        self.assertIn("Zaznaczone nastawy będą w profilu.", back["description_placeholders"]["form_description"])
        back = await self.flow.async_step_profile_edit_settings(self.edit_selection(back))
        self.assertEqual(back["description_placeholders"]["value_boiler_temp_setpoint"],
                         "Profil: **60 °C** · Zakres: **40–90 °C**")
        group = next(value for key, value in back["data_schema"].schema.items() if key.name == "boiler_burner")
        self.assertEqual(next(key.options["default"] for key in group.schema if key.name == "boiler_temp_setpoint"), 65)
        await self.flow.async_step_profile_edit_values({
            "boiler_burner": {"boiler_temp_setpoint": 65, "boiler_mode": "timer"}, "ch1": {"ch1_return_protection": "on"}})
        await self.flow.async_step_profile_write_commit()
        saved = (await self.flow._profile_store().list())[pid]
        self.assertEqual(saved["params"], {"BoilerTempCmd": "6500", "K006": "2", "C031": "1", "Unsupported": "keep"})
        self.client.send_command.assert_not_called()

    async def test_edit_rejects_invalid_range_step_modes_and_pairs(self):
        self.client.data.update(C028="3000", C029="5000", K006="1")
        pid = await self.add_profile({"BoilerTempCmd": "6000", "C028": "3000", "C029": "5000", "K006": "1"})
        original = deepcopy((await self.flow._profile_store().list())[pid])
        for value in (91, 65.5, True, "NaN"):
            await self.open_edit_values(pid)
            result = await self.flow.async_step_profile_edit_values({"boiler_burner": {"boiler_temp_setpoint": value}})
            self.assertIn(result["errors"]["base"], ("out_of_range", "invalid_value"))
        await self.open_edit_values(pid)
        result = await self.flow.async_step_profile_edit_values({"boiler_burner": {"boiler_mode": "invalid"}})
        self.assertEqual(result["errors"]["base"], "invalid_value")
        result = await self.flow.async_step_profile_edit_values({"ch1": {"ch1_mixer_temp_min": 50, "ch1_mixer_temp_max": 40}})
        self.assertEqual(result["errors"]["base"], "profile_invalid_pair_named")
        # Komunikat podaje, której pary dotyczy błąd.
        self.assertEqual(result["description_placeholders"]["pair"],
                         "CO1 Mieszacz Temp. min. (50 °C) nie może przekraczać wartości „CO1 Mieszacz Temp. maks.” (40 °C).")
        for language in ("pl", "en"):
            translation_strings(language)["options"]["error"]["profile_invalid_pair_named"].format(
                **result["description_placeholders"])
        self.assertEqual((await self.flow._profile_store().list())[pid], original)
        self.client.send_command.assert_not_called()

    async def test_confirmation_tables_escape_text_and_only_include_selected(self):
        self.client.data.update(C027="4000", C127="3500")
        pid = await self.add_profile({"BoilerTempCmd": "6500", "C027": "4500", "C127": "3800", "C031": "1"})
        await self.load_profile(pid)
        result = await self.flow.async_step_profile_preview(self.selection(["BoilerTempCmd", "C127"]))
        html = result["description_placeholders"]["changes"]
        self.assert_profile_table(html)
        self.assertEqual(html.count("<details>"), 2)
        self.assertIn("Nastawy do wysłania (2)", html)
        self.assertIn("Obieg CO2 (1)", html)
        self.assertNotIn("Obieg CO1", html)
        self.assertIn('>Nastawa</th>', html)
        self.assertIn('>Wartość</th>', html)
        self.assertNotIn('>Sterownik</th>', html)
        self.assertNotIn('>Profil</th>', html)
        self.assertIn('<td><b>65 °C</b><br><small>Sterownik: 60 °C</small></td>', html)
        self.assertTrue(html.startswith("<p><b>Test</b></p>"))
        original_translate = self.client.translate
        self.client.translate = lambda key, **kwargs: '<img src="x">' if key.endswith(".name") else original_translate(key, **kwargs)
        result = await self.flow.async_step_profile_confirm()
        self.assertNotIn("<img", result["description_placeholders"]["changes"])
        self.assertIn("&lt;img", result["description_placeholders"]["changes"])
        for language in ("pl", "en"):
            strings = translation_strings(language)
            template = strings["options"]["step"]["profile_confirm"]["description"]
            self.assertNotIn("<", template)
            self.assertNotIn("zamknię", template.lower())
            template.format(**result["description_placeholders"])
        self.client.send_command.assert_not_called()

    async def test_all_new_forms_have_translations_and_valid_navigation(self):
        form = await self.flow.async_step_profile_save()
        screens = [form, await self.flow.async_step_profile_settings({"name": "Nowy", **self.selection(["BoilerTempCmd"])})]
        screens += [await self.flow.async_step_profile_save(), await self.flow.async_step_profile_import()]
        for screen in screens:
            self.assert_translated_screen(screen)

    async def test_remove_settings_only_after_confirmation(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000", "C030": "3000",
                                      "C031": "0", "Unsupported": "keep"})
        original = deepcopy((await self.flow._profile_store().list())[pid])
        await self.pick_profile(pid)
        view = await self.flow.async_step_profile_edit_settings()
        self.assertEqual(view["step_id"], "profile_settings")
        self.assertEqual(view["description_placeholders"]["form_heading"], "Edycja nastaw · Test")
        self.assertIn("Zaznaczone nastawy będą w profilu.", view["description_placeholders"]["form_description"])
        self.assert_translated_screen(view)
        # Zaznaczone są tylko nastawy profilu; pozostałe nastawy sterownika można dodać.
        defaults = self.defaults(view)
        self.assertEqual({key for key, checked in defaults.items() if checked}, {"BoilerTempCmd", "C030", "C031"})
        self.assertGreater(len(defaults), 3)
        values = await self.flow.async_step_profile_settings(self.edit_selection(view, remove=["C030"]))
        self.assertEqual(values["step_id"], "profile_settings")
        self.assertNotIn("value_ch1_return_temp_min", values["description_placeholders"])
        confirm = await self.flow.async_step_profile_edit_values({})
        self.assertEqual(confirm["step_id"], "profile_edit_confirm")
        html = confirm["description_placeholders"]["changes"]
        self.assertNotIn("Nastawy do aktualizacji", html)
        self.assertNotIn("Nastawy do dodania", html)
        self.assertIn("Nastawy do usunięcia z profilu (1)", html)
        self.assertNotIn("<h3>", html)
        self.assertEqual((await self.flow._profile_store().list())[pid], original)
        back = await self.flow.async_step_profile_write_back()
        self.assertFalse(self.defaults(back)["C030"])
        self.assertTrue(self.defaults(back)["C031"])
        await self.flow.async_step_profile_settings(self.edit_selection(back))
        await self.flow.async_step_profile_edit_values({})
        await self.flow.async_step_profile_write_commit()
        saved = (await self.flow._profile_store().list())[pid]
        self.assertEqual(saved["params"], {"BoilerTempCmd": "6000", "C031": "0", "Unsupported": "keep"})
        self.assertEqual(saved["_meta"]["date"], original["_meta"]["date"])
        self.assertIn("updated_at", saved["_meta"])
        self.client.send_command.assert_not_called()

    async def test_removal_only_cleans_alias_and_cancel_preserves_profile(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000", "CH1ReturnTempCmd": "3000"})
        original = deepcopy((await self.flow._profile_store().list())[pid])
        await self.open_edit_values(pid, remove=["C030"])
        confirm = await self.flow.async_step_profile_edit_values({})
        self.assertEqual(confirm["step_id"], "profile_edit_confirm")
        self.assertNotIn("Nastawy do aktualizacji", confirm["description_placeholders"]["changes"])
        self.assertIn("Nastawy do usunięcia z profilu (1)", confirm["description_placeholders"]["changes"])
        await self.flow.async_step_profile_write_cancel()
        self.assertEqual((await self.flow._profile_store().list())[pid], original)
        await self.open_edit_values(pid, remove=["C030"])
        await self.flow.async_step_profile_edit_values({})
        await self.flow.async_step_profile_write_commit()
        self.assertEqual((await self.flow._profile_store().list())[pid]["params"], {"BoilerTempCmd": "6000"})
        self.client.send_command.assert_not_called()

    async def test_selection_validates_fields_and_rejects_empty_profile(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000"})
        original = deepcopy((await self.flow._profile_store().list())[pid])
        for payload, expected in (
            ({"boiler_burner": {"boiler_temp_setpoint": "yes"}}, "profile_changed"),
            ({"boiler_burner": {"unknown": True}}, "profile_changed"),
            ({"boiler_burner": ["boiler_temp_setpoint"]}, "profile_changed"),
            ({"remove_settings": {"boiler_temp_setpoint": True}}, "profile_changed"),
            ({"boiler_burner": {"boiler_temp_setpoint": False}}, "profile_no_selection"),
        ):
            await self.pick_profile(pid)
            await self.flow.async_step_profile_edit_settings()
            result = await self.flow.async_step_profile_settings(payload)
            self.assertEqual(result["errors"]["base"], expected)
            self.assertEqual((await self.flow._profile_store().list())[pid], original)
        self.client.send_command.assert_not_called()

    async def test_remove_and_concurrent_update_do_not_overwrite(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000", "C031": "0"})
        await self.open_edit_values(pid, remove=["C031"])
        await self.flow.async_step_profile_edit_values({})
        store = self.flow._profile_store()
        snapshot = (await store.list())[pid]
        renamed = deepcopy(snapshot)
        renamed["_meta"]["name"] = "Inne okno"
        await store.update(pid, renamed, snapshot)
        result = await self.flow.async_step_profile_write_commit()
        self.assertEqual(result["errors"]["base"], "profile_changed")
        self.assertIn("C031", (await self.flow._profile_store().list())[pid]["params"])
        self.client.send_command.assert_not_called()

    async def test_unreadable_mode_does_not_block_other_settings(self):
        # SKZP-02 z „Programem czasowym” CO1 ustawionym na panelu wysyła pusty CH1Mode.
        self.client.data = {"DevType": "SKZP-02S_V2.50", "CH1Mode": "", "BoilerTempCmd": "6500"}
        self.client.model = "SKZP-02S"
        pid = await self.add_profile({"CH1Mode": "Active", "BoilerTempCmd": "6000"})
        view = await self.load_profile(pid)
        self.assertEqual(view["errors"], {})
        self.assertEqual(self.flow._profile_checked, ["BoilerTempCmd"])
        self.assertIn("Sterownik: **?** · Profil: **", view["description_placeholders"]["value_ch1_mode"])
        confirm = await self.flow.async_step_profile_preview(
            self.selection(["CH1Mode", "BoilerTempCmd"]))
        self.assertEqual(confirm["step_id"], "profile_confirm")
        self.assertIn("Sterownik: ?", confirm["description_placeholders"]["changes"])

    async def test_change_before_sending_is_explained(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000"})
        self.client.data["BoilerTempCmd"] = "6500"
        await self.load_profile(pid)
        await self.flow.async_step_profile_preview(self.selection(["BoilerTempCmd"]))
        self.client.data["BoilerTempCmd"] = "6700"
        result = await self.flow.async_step_profile_send()
        self.assertEqual((result["step_id"], result["errors"]),
                         ("profile_settings", {"base": "profile_changed"}))
        self.client.send_command.assert_not_called()

    async def test_description_can_be_removed(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000"})
        await self.pick_profile(pid)
        await self.flow.async_step_profile_rename({"name": "Test", "description": "Opis"})
        form = await self.flow.async_step_profile_rename()
        field = self.field(form, "description")[0]
        # HA pomija puste pole, a wartość z default wstawiłby z powrotem.
        self.assertEqual(field.options, {"description": {"suggested_value": "Opis"}})
        await self.flow.async_step_profile_rename({"name": "Test"})
        self.assertEqual((await self.flow._profile_store().list())[pid]["_meta"]["description"], "")

    async def test_error_in_new_profile_keeps_name_and_description(self):
        await self.flow.async_step_profile_save()
        result = await self.flow.async_step_profile_settings(
            {"name": "Zima", "description": "Opis", **self.selection([])})
        self.assertEqual(result["errors"], {"base": "profile_no_selection"})
        self.assertEqual(self.field(result, "name")[0].options["default"], "Zima")
        self.assertEqual(self.field(result, "description")[0].options["description"],
                         {"suggested_value": "Opis"})

    async def test_storage_failure_hidden_by_home_assistant_is_reported(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000"})
        await self.pick_profile(pid)
        store = self.flow._profile_store().store
        with patch.object(store, "async_save", AsyncMock()), self.assertLogs(level="WARNING"):
            result = await self.flow.async_step_profile_rename({"name": "Nowa"})
            self.assertEqual(result["errors"], {"base": "profile_storage_error"})
            result = await self.save_profile({"name": "Zima"})
            self.assertEqual(result["errors"], {"base": "profile_storage_error"})
        with patch.object(store, "async_load", AsyncMock(side_effect=support.HAError())), \
                self.assertLogs(level="WARNING"):
            result = await self.flow.async_step_profiles()
        self.assertEqual(result["errors"], {"base": "profile_storage_error"})

    async def test_edit_helper_shows_standard_range_without_changing_user_limit(self):
        self.flow.config_entry.options["boiler_temp_max"] = 90
        pid = await self.add_profile({"BoilerTempCmd": "6000"})
        view = await self.open_edit_values(pid)
        self.assertEqual(view["description_placeholders"]["value_boiler_temp_setpoint"],
                         "Profil: **60 °C** · Zakres: **40–90 °C**")
        result = await self.flow.async_step_profile_edit_values({"boiler_burner": {"boiler_temp_setpoint": 90}})
        self.assertEqual(result["step_id"], "profile_edit_confirm")
        self.assertEqual(self.flow.config_entry.options["boiler_temp_max"], 90)
        self.client.send_command.assert_not_called()

    async def test_missing_or_invalid_current_data_never_means_identical(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000"})
        self.client.data["BoilerTempCmd"] = None
        result = await self.load_profile(pid)
        self.assertEqual(result["errors"]["base"], "profile_comparison_unavailable")
        for value in ("bad", "NaN"):
            self.client.data["BoilerTempCmd"] = value
            result = await self.load_profile(pid)
            self.assertEqual((result["step_id"], result["errors"]), ("profile_settings", {}))
            self.assertIn("?", result["description_placeholders"]["value_boiler_temp_setpoint"])
            self.assertEqual(self.flow._profile_checked, [])
        self.client.available = False
        result = await self.flow.async_step_profile_load()
        self.assertEqual(result["errors"]["base"], "profile_offline")
        self.client.send_command.assert_not_called()

    async def test_download_names_are_consistent_in_both_languages(self):
        pid = await self.add_profile({"BoilerTempCmd": "6500"})
        await self.pick_profile(pid)
        view = await self.flow.async_step_profile_export()
        self.assertIn('>Pobierz plik</a>', view["description_placeholders"]["download_link"])
        for language, label in (("pl", "Pobierz profil"), ("en", "Download profile")):
            strings = translation_strings(language)
            self.assertEqual(strings["options"]["step"]["profile_menu"]["menu_options"]["profile_export"], label)
        self.client.send_command.assert_not_called()

    async def test_table_values_are_not_bold_and_switches_are_shortened_only_in_tables(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000", "C031": "1"})
        await self.load_profile(pid)
        catalog, params, _ = profiles.prepare_profile(self.client, self.flow._profile)
        table = self.flow._profile_tables(self.client, catalog, params)
        self.assertIn('<td>Kocioł Temp. zadana</td><td>60 °C</td>', table)
        self.assertIn('<td>Wł.</td>', table)
        self.assertNotIn('<strong>', table)
        self.assertEqual(catalog["C031"].display(self.client, params["C031"]), "Włączony")

    async def test_selection_shows_values_in_second_line_and_editor_has_no_removal_fields(self):
        self.client.data.update(C013="2100", C113="2200", C030="3000")
        pid = await self.add_profile({"C013": "2100", "C113": "2200"})
        view = await self.open_edit_values(pid)
        placeholders = view["description_placeholders"]
        self.assertEqual(placeholders["label_ch1_room_comfort_temp"], placeholders["label_ch2_room_comfort_temp"])
        self.assertNotIn("remove_settings", [page.name for page in view["data_schema"].schema])
        view = await self.flow.async_step_profile_edit_settings()
        for page, group in view["data_schema"].schema.items():
            self.assertTrue(group.options["collapsed"])
        placeholders = view["description_placeholders"]
        self.assertEqual(placeholders["label_ch1_room_comfort_temp"], "Reg. pokojowy Temp. komfortowa")
        self.assertEqual(placeholders["value_ch1_room_comfort_temp"], "Profil: **21 °C**")
        self.assertEqual(placeholders["value_ch2_room_comfort_temp"], "Profil: **22 °C**")
        self.assertEqual(placeholders["value_ch1_return_temp_min"], "Sterownik: **30 °C**")
        self.client.send_command.assert_not_called()

    async def test_confirmation_has_one_collapsed_level_and_two_plain_cells_per_row(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000", "C030": "3000", "C031": "0"})
        await self.open_edit_values(pid, remove=["BoilerTempCmd", "C031"])
        confirm = await self.flow.async_step_profile_edit_values({})
        html = confirm["description_placeholders"]["changes"]

        structure = self.assert_profile_table(html)
        self.assertNotIn("<p>Nastawy do aktualizacji", html)
        self.assertIn("<p>Nastawy do usunięcia z profilu (2)</p>", html)
        self.assertEqual(structure.rows, [2, 2, 2, 2])
        self.assertIn("<td>Wył.</td>", html)
        for language in ("pl", "en"):
            strings = translation_strings(language)
            template = strings["options"]["step"]["profile_edit_confirm"]["description"]
            self.assertEqual(template, "{changes}")
            template.format(**confirm["description_placeholders"])
        self.client.send_command.assert_not_called()


    async def test_edit_adds_settings_with_controller_values_and_keeps_existing(self):
        pid = await self.add_profile({"C031": "1"})
        await self.pick_profile(pid)
        view = await self.flow.async_step_profile_edit_settings()
        defaults = self.defaults(view)
        self.assertEqual({key for key, checked in defaults.items() if checked}, {"C031"})
        self.assertFalse(defaults["C030"])
        self.assertEqual(view["description_placeholders"]["value_ch1_return_temp_min"], "Sterownik: **30 °C**")
        self.assertTrue(view["description_placeholders"]["value_ch1_return_protection"].startswith("Profil: **"))
        values = await self.flow.async_step_profile_settings(self.edit_selection(view, add=["C030"]))
        self.assertEqual(values["step_id"], "profile_settings")
        self.assert_translated_screen(values)
        self.assertTrue(values["description_placeholders"]["value_ch1_return_temp_min"].startswith(
            "Sterownik: **30 °C**"))
        self.assertTrue(values["description_placeholders"]["value_ch1_return_protection"].startswith(
            "Profil:"))
        confirm = await self.flow.async_step_profile_edit_values({})
        self.assertIn("Nastawy do dodania do profilu (1)", confirm["description_placeholders"]["changes"])
        self.assertNotIn("Nastawy do aktualizacji", confirm["description_placeholders"]["changes"])
        menu = await self.flow.async_step_profile_write_commit()
        self.assertEqual(menu["step_id"], "profile_menu")
        self.assertIn("Zapisano zmiany w profilu: dodane 1.", menu["description_placeholders"]["notice"])
        # Istniejąca nastawa zostaje, choć sterownik ma inną wartość.
        saved = (await self.flow._profile_store().list())[pid]
        self.assertEqual(saved["params"], {"C031": "1", "C030": "3000"})
        self.client.send_command.assert_not_called()

    async def test_edit_of_complete_profile_has_everything_selected(self):
        params, _ = profiles.export_parameters(self.client)
        pid = await self.add_profile(params)
        await self.pick_profile(pid)
        view = await self.flow.async_step_profile_edit_settings()
        self.assertTrue(all(self.defaults(view).values()))

    async def test_controller_update_without_differences_skips_selection_and_preserves_dates(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000.0", "C030": "3000", "C031": "0", "D200": "0"})
        before = deepcopy((await self.flow._profile_store().list())[pid])
        result = await self.update_from_controller(pid)
        self.assertEqual(result["step_id"], "profile_menu")
        self.assertEqual(result["description_placeholders"]["notice"],
                         '<ha-alert alert-type="info">Profil jest zgodny z aktualnymi nastawami sterownika.'
                         '</ha-alert>\n\n')
        self.assertEqual(self.flow._profile_id, pid)
        # Ramka pokazuje się tylko raz.
        self.assertEqual((await self.flow.async_step_profile_menu())["description_placeholders"]["notice"], "")
        self.assertEqual((await self.flow._profile_store().list())[pid], before)
        self.client.send_command.assert_not_called()

    async def test_file_update_without_differences_does_not_compare_with_controller(self):
        pid = await self.add_profile({"BoilerTempCmd": "6500", "C031": "1"})
        before = deepcopy((await self.flow._profile_store().list())[pid])
        self.env["_read_upload"] = lambda *_: profiles.create_profile(
            self.client, "Plik", {"BoilerTempCmd": "6500.0", "C031": "1"})
        await self.pick_profile(pid)
        await self.flow.async_step_profile_update_file()
        await self.flow.async_step_profile_file({"file": "id"})
        result = await self.flow._profile_update_target(pid)
        self.assertEqual(result["step_id"], "profile_menu")
        self.assertIn("Profil jest zgodny z nastawami z pliku.", result["description_placeholders"]["notice"])
        self.assertEqual((await self.flow._profile_store().list())[pid], before)
        self.client.send_command.assert_not_called()

    async def test_file_update_only_offers_changed_and_new_settings_with_bold_values(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000", "C031": "1"})
        self.env["_read_upload"] = lambda *_: profiles.create_profile(
            self.client, "Plik", {"BoilerTempCmd": "6000", "C030": "3500", "C031": "0"})
        await self.pick_profile(pid)
        await self.flow.async_step_profile_update_file()
        await self.flow.async_step_profile_file({"file": "id"})
        result = await self.flow._profile_update_target(pid)
        # Nastawa spoza profilu jest widoczna, ale trzeba ją zaznaczyć ręcznie.
        self.assertEqual(self.defaults(result), {"C030": False, "C031": True})
        self.assertEqual([page.name for page in result["data_schema"].schema], ["ch1"])
        self.assertEqual(result["description_placeholders"]["value_ch1_return_temp_min"],
                         "Profil: **brak nastawy** · Plik: **35 °C**")
        self.assertEqual(result["description_placeholders"]["value_ch1_return_protection"],
                         "Profil: **Włączony** · Plik: **Wyłączony**")
        result = await self.flow.async_step_profile_write_select(self.selection(["C030"]))
        self.assertEqual(result["step_id"], "profile_update_confirm")
        self.assertEqual((await self.flow._profile_store().list())[pid]["params"],
                         {"BoilerTempCmd": "6000", "C031": "1"})
        await self.flow.async_step_profile_write_commit()
        self.assertEqual((await self.flow._profile_store().list())[pid]["params"],
                         {"BoilerTempCmd": "6000", "C030": "3500", "C031": "1"})
        self.client.send_command.assert_not_called()

    async def test_controller_update_filters_equal_settings_and_preserves_unselected(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000", "C030": "3500", "C031": "1", "D200": "0"})
        view = await self.update_from_controller(pid)
        self.assertEqual(self.defaults(view), {"C030": True, "C031": True})
        self.assertEqual([page.name for page in view["data_schema"].schema], ["ch1"])
        self.assertEqual(view["description_placeholders"]["value_ch1_return_temp_min"],
                         "Profil: **35 °C** · Sterownik: **30 °C**")
        result = await self.flow.async_step_profile_write_select(self.selection(["C031"]))
        self.assertEqual(result["step_id"], "profile_update_confirm")
        before = (await self.flow._profile_store().list())[pid]
        self.assertEqual(before["params"]["C031"], "1")
        self.assertIn("Nastawy do aktualizacji (1)", result["description_placeholders"]["changes"])
        self.assertIn("<td><b>Wył.</b><br><small>Profil: Wł.</small></td>", result["description_placeholders"]["changes"])
        self.assertEqual(result["menu_options"],
                         ["profile_write_commit", "profile_write_back", "profile_write_cancel"])
        back = await self.flow.async_step_profile_write_back()
        self.assertEqual(back["step_id"], "profile_settings")
        self.assertEqual(self.defaults(back), {"C030": False, "C031": True})
        await self.flow.async_step_profile_write_select(self.selection(["C031"]))
        self.assertEqual((await self.flow._profile_store().list())[pid], before)
        await self.flow.async_step_profile_write_commit()
        self.assertEqual((await self.flow._profile_store().list())[pid]["params"]["C031"], "0")
        self.assertEqual((await self.flow._profile_store().list())[pid]["params"]["C030"], "3500")
        self.client.send_command.assert_not_called()

    async def test_hidden_equal_setting_cannot_be_injected_into_selection(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000", "C031": "1"})
        await self.load_profile(pid)
        result = await self.flow.async_step_profile_preview({
            "boiler_burner": {"boiler_temp_setpoint": True}, "ch1": {"ch1_return_protection": True}})
        self.assertEqual(result["errors"]["base"], "profile_changed")
        self.client.send_command.assert_not_called()

    async def test_update_success_opens_profile_with_or_without_skipped_parameters(self):
        pid = await self.add_profile({"C031": "1"})
        for source in ("controller", "file"):
            for skipped in ({}, {"C987": "unsupported"}):
                with self.subTest(source=source, skipped=bool(skipped)):
                    before = (await self.flow._profile_store().list())[pid]
                    target = "0" if before["params"]["C031"] == "1" else "1"
                    if source == "controller":
                        self.env["export_parameters"] = lambda *_: ({"C031": target}, skipped)
                        await self.update_from_controller(pid)
                    else:
                        self.env["_read_upload"] = lambda *_: profiles.create_profile(
                            self.client, "Plik", {"C031": target, **({"C987": "1"} if skipped else {})})
                        await self.pick_profile(pid)
                        await self.flow.async_step_profile_update_file()
                        await self.flow.async_step_profile_file({"file": "id"})
                    selection = await self.flow._profile_update_target(pid)
                    self.assertEqual(bool(selection["description_placeholders"]["skipped"]), bool(skipped))
                    confirm = await self.flow.async_step_profile_write_select(self.selection(["C031"]))
                    self.assertEqual(confirm["step_id"], "profile_update_confirm")
                    self.assertEqual((await self.flow._profile_store().list())[pid], before)
                    result = await self.flow.async_step_profile_write_commit()
                    self.assertEqual(result["step_id"], "profile_menu")
                    self.assertEqual(self.flow._profile_id, pid)
                    self.assertNotIn("skipped", result["description_placeholders"])
                    self.assertEqual(self.flow._profile["params"], {"C031": target})
        self.client.send_command.assert_not_called()

    async def test_cancel_returns_to_selected_profile_for_edit_remove_and_update(self):
        pid = await self.add_profile({"BoilerTempCmd": "6500", "C031": "1"})
        original = deepcopy((await self.flow._profile_store().list())[pid])
        for mode in ("edit", "remove", "update"):
            await self.pick_profile(pid)
            if mode == "edit":
                await self.open_edit_values()
                result = await self.flow.async_step_profile_edit_values({"boiler_burner": {"boiler_temp_setpoint": 70}})
                self.assertEqual(result["step_id"], "profile_edit_confirm")
            elif mode == "remove":
                await self.open_edit_values(remove=["C031"])
                result = await self.flow.async_step_profile_edit_values({})
                self.assertEqual(result["step_id"], "profile_edit_confirm")
            else:
                await self.update_from_controller(pid)
                result = await self.flow.async_step_profile_write_select(self.selection(["C031"]))
                self.assertEqual(result["step_id"], "profile_update_confirm")
            result = await self.flow.async_step_profile_write_cancel()
            self.assertEqual(result["step_id"], "profile_menu")
            self.assertEqual(self.flow._profile_id, pid)
            self.assertEqual((await self.flow._profile_store().list())[pid], original)
        self.client.send_command.assert_not_called()

    async def test_update_from_profile_menu_skips_picker_and_returns_to_profile(self):
        self.client.data.update(BoilerTempCmd="7000", C031="1")
        pid = await self.add_profile({"BoilerTempCmd": "6500", "C031": "1"})
        other = await self.flow._profile_store().add(
            profiles.create_profile(self.client, "Inny", {"BoilerTempCmd": "6000"}))
        await self.pick_profile(pid)
        view = await self.flow.async_step_profile_update_current()
        self.assertEqual(view["step_id"], "profile_settings")
        self.assertEqual(self.flow._profile_target_id, pid)
        self.assertEqual(view["description_placeholders"]["profile"], "Test")
        self.assert_translated_screen(await self.flow.async_step_profile_menu())
        await self.flow.async_step_profile_update_current()
        confirm = await self.flow.async_step_profile_settings(self.selection(["BoilerTempCmd"]))
        self.assertEqual(confirm["step_id"], "profile_update_confirm")
        result = await self.flow.async_step_profile_write_cancel()
        self.assertEqual((result["step_id"], self.flow._profile_id), ("profile_menu", pid))
        await self.flow.async_step_profile_update_current()
        await self.flow.async_step_profile_settings(self.selection(["BoilerTempCmd"]))
        result = await self.flow.async_step_profile_write_commit()
        self.assertEqual(result["step_id"], "profile_menu")
        stored = await self.flow._profile_store().list()
        self.assertEqual(stored[pid]["params"]["BoilerTempCmd"], "7000")
        self.assertEqual(stored[other]["params"], {"BoilerTempCmd": "6000"})
        self.client.available = False
        await self.flow.async_step_profile_menu()
        error = await self.flow.async_step_profile_update_current()
        self.assertEqual(error["step_id"], "profile_save_error")
        self.assertEqual((await self.flow.async_step_profile_save_error())["step_id"], "profile_menu")
        self.client.send_command.assert_not_called()

    async def test_profile_menu_warns_about_other_controller_model(self):
        pid = await self.add_profile({"C031": "1"})
        menu = await self.pick_profile(pid)
        self.assertEqual(menu["description_placeholders"]["warning"], "")
        record = profiles.create_profile(self.client, "Stary", {"C031": "1"})
        record["_meta"]["devType"] = "SKZP-02S_V2.41"
        other = await self.flow._profile_store().add(record)
        menu = await self.pick_profile(other)
        warning = menu["description_placeholders"]["warning"]
        self.assertEqual(warning, '<ha-alert alert-type="warning">'
                                  "Profil pochodzi ze sterownika SKZP-02S, a obecny sterownik to SKZP-05S.<br>"
                                  "Aktualizacja ze sterownika i z pliku jest niedostępna.</ha-alert>\n\n")
        self.assert_translated_screen(menu)
        for language in ("pl", "en"):
            step = translation_strings(language)["options"]["step"]["profile_menu"]
            self.assertIn("SKZP-02S", step["description"].format(**menu["description_placeholders"]))
        self.client.data.pop("DevType")
        self.assertEqual((await self.flow.async_step_profile_menu())["description_placeholders"]["warning"], "")

    async def test_other_model_profile_is_sent_after_confirmation_with_warning(self):
        record = profiles.create_profile(self.client, "Stary", {"BoilerTempCmd": "6500", "C031": "0"})
        record["_meta"]["devType"] = "SKZP-02S_V2.41"
        pid = await self.flow._profile_store().add(record)
        view = await self.load_profile(pid)
        self.assertEqual(view["step_id"], "profile_settings")
        self.assertIn("Profil pochodzi ze sterownika SKZP-02S, a obecny sterownik to SKZP-05S.",
                      view["description_placeholders"]["form_description"])
        confirm = await self.flow.async_step_profile_settings(self.selection(["BoilerTempCmd"]))
        self.assertEqual(confirm["step_id"], "profile_confirm")
        # Ostrzeżenie o modelu z informacją o sprawdzaniu zakresu stoi na górze potwierdzenia.
        self.assertTrue(confirm["description_placeholders"]["changes"].startswith(
            '<ha-alert alert-type="warning">Profil pochodzi ze sterownika SKZP-02S, a obecny sterownik to SKZP-05S.<br>'
            "Integracja sprawdza tylko, czy wartości mieszczą się w zakresie obecnego sterownika. "
            "Wyślij nastawy, jeśli pasują do tego kotła.</ha-alert>"))
        self.client.send_command.assert_not_called()

        async def send(command, **kwargs):
            self.client.data.update(command)
            self.client.updates.fire_soon()
        self.client.send_command.side_effect = send
        # „Wyślij do sterownika” wysyła od razu, bez osobnego ekranu zgody.
        progress = await self.flow.async_step_profile_send()
        self.assertEqual(progress["type"], "progress")
        result = await self.flow._profile_task
        self.assertEqual((result["saved"], result["error"]), (["BoilerTempCmd"], ""))
        self.assertEqual(self.client.data["BoilerTempCmd"], "6500")

        # Edycja i usuwanie nastaw działają; profil zachowuje model, z którego pochodzi.
        await self.pick_profile(pid)
        select = await self.flow.async_step_profile_edit_settings()
        self.assertTrue(select["description_placeholders"]["form_description"].startswith('<ha-alert alert-type="warning">'))
        self.assertIn("SKZP-02S", select["description_placeholders"]["form_description"])
        # Do profilu z innego modelu nie dodajemy nastaw obecnego sterownika.
        self.assertTrue(all(self.defaults(select).values()))
        edit = await self.flow.async_step_profile_edit_settings(self.edit_selection(select))
        self.assertEqual(edit["step_id"], "profile_settings")
        self.assertTrue(edit["description_placeholders"]["form_description"].startswith('<ha-alert alert-type="warning">'))
        confirm = await self.flow.async_step_profile_edit_values({"boiler_burner": {"boiler_temp_setpoint": 70}})
        self.assertEqual(confirm["step_id"], "profile_edit_confirm")
        self.assertEqual((await self.flow.async_step_profile_write_commit())["step_id"], "profile_menu")
        stored = (await self.flow._profile_store().list())[pid]
        self.assertEqual(stored["params"], {"BoilerTempCmd": "7000", "C031": "0"})
        self.assertEqual(stored["_meta"]["devType"], "SKZP-02S_V2.41")
        await self.open_edit_values(pid, remove=["C031"])
        await self.flow.async_step_profile_edit_values({})
        await self.flow.async_step_profile_write_commit()
        stored = (await self.flow._profile_store().list())[pid]
        self.assertEqual((stored["params"], stored["_meta"]["devType"]),
                         ({"BoilerTempCmd": "7000"}, "SKZP-02S_V2.41"))
        menu = await self.pick_profile(pid)
        self.assertNotIn("profile_update_current", menu["menu_options"])
        self.assertNotIn("profile_add_settings", menu["menu_options"])
        self.assertIn("profile_edit_settings", menu["menu_options"])
        update = await self.flow.async_step_profile_update_current()
        self.assertEqual(update["step_id"], "profile_menu")
        self.assertIn("Nie można zaktualizować profilu „Stary”", update["description_placeholders"]["notice"])
        self.assertIn('<ha-alert alert-type="warning">', update["description_placeholders"]["notice"])
        self.assertIn("SKZP-02S", update["description_placeholders"]["notice"])

    async def test_import_skips_conflicting_pair_and_saves_the_rest(self):
        self.client.data.update(C028="3000", C029="5000")
        self.env["_read_upload"] = lambda *_: profiles.create_profile(
            self.client, "Plik", {"BoilerTempCmd": "6500", "CH1MixTempMin": "4500", "CH1MixTempMax": "4200"})
        review = await self.import_file()
        self.assertEqual(review["step_id"], "profile_import_review")
        skipped = review["description_placeholders"]["skipped"]
        self.assertIn("Sprzeczne wartości min. i maks. (2)", skipped)
        self.assertIn("(CH1MixTempMin): 4500</li>", skipped)
        self.assertIn("(CH1MixTempMax): 4200</li>", skipped)
        # Ramka z pominiętymi parametrami stoi na górze, nad tekstem i tabelami.
        for language in ("pl", "en"):
            text = translation_strings(language)["options"]["step"]["profile_import_review"]["description"].format(
                **review["description_placeholders"])
            self.assertTrue(text.startswith('<ha-alert alert-type="info">'))
            self.assertLess(text.index("</ha-alert>"), text.index("<details><summary>Kocioł"))
        menu = await self.finish_import({"name": "Para", "description": ""})
        self.assertEqual(menu["step_id"], "profile_menu")
        self.assertEqual(self.flow._profile["params"], {"BoilerTempCmd": "6500"})

    async def test_other_model_file_imports_as_new_profile_only(self):
        other = profiles.create_profile(self.client, "Plik", {"BoilerTempCmd": "6500", "C031": "0"})
        other["_meta"]["devType"] = "SKZP-02S_V2.41"
        self.env["_read_upload"] = lambda *_: deepcopy(other)
        review = await self.import_file()
        self.assertEqual(review["step_id"], "profile_import_review")
        self.assertIn("Profil pochodzi ze sterownika SKZP-02S, a obecny sterownik to SKZP-05S.", review["description_placeholders"]["model"])
        await self.finish_import({"name": "Z innego", "description": ""})
        stored = next(profile for profile in (await self.flow._profile_store().list()).values()
                      if profile["_meta"]["name"] == "Z innego")
        self.assertEqual(stored["_meta"]["devType"], "SKZP-02S_V2.41")
        self.assertEqual(stored["params"], {"BoilerTempCmd": "6500", "C031": "0"})
        # Plik z innego modelu nie zaktualizuje profilu tego sterownika.
        pid = await self.flow._profile_store().add(profiles.create_profile(self.client, "Lokalny", {"C031": "1"}))
        menu = await self.pick_profile(pid)
        self.assertIn("profile_update_file", menu["menu_options"])
        await self.flow.async_step_profile_update_file()
        result = await self.flow.async_step_profile_file({"file": "id"})
        self.assertEqual(result["errors"]["base"], "profile_model_mismatch")
        # Profil z innego modelu nie ma aktualizacji z pliku w menu.
        other_id = next(key for key, profile in (await self.flow._profile_store().list()).items()
                        if profile["_meta"]["name"] == "Z innego")
        menu = await self.pick_profile(other_id)
        self.assertNotIn("profile_update_file", menu["menu_options"])
        self.client.send_command.assert_not_called()

    async def test_profile_changes_end_with_one_time_notice(self):
        def notice(screen):
            return screen["description_placeholders"]["notice"]

        def success(text):
            return f'<ha-alert alert-type="success">{text}</ha-alert>\n\n'

        menu = await self.save_profile({"name": "Zima"})
        self.assertEqual((menu["step_id"], notice(menu)), ("profile_menu", success("Utworzono profil.")))
        self.assert_translated_screen(menu)
        self.assertEqual(notice(await self.flow.async_step_profile_menu()), "")
        pid = self.flow._profile_id

        await self.flow.async_step_profile_rename()
        menu = await self.flow.async_step_profile_rename({"name": "Zima", "description": ""})
        self.assertEqual(notice(menu), '<ha-alert alert-type="info">Brak zmian do zapisania.'
                                       '</ha-alert>\n\n')
        menu = await self.flow.async_step_profile_rename({"name": "Zima <2>", "description": ""})
        self.assertEqual(notice(menu), success("Zapisano nazwę i opis."))

        self.client.data.update(BoilerTempCmd="7000")
        await self.flow.async_step_profile_update_current()
        await self.flow.async_step_profile_settings(self.selection(["BoilerTempCmd"]))
        menu = await self.flow.async_step_profile_write_commit()
        self.assertEqual(notice(menu), success("Zaktualizowano nastawy: 1"))

        await self.open_edit_values()
        await self.flow.async_step_profile_edit_values({"boiler_burner": {"boiler_temp_setpoint": 65}})
        menu = await self.flow.async_step_profile_write_commit()
        self.assertEqual(notice(menu), success("Zapisano zmiany w profilu: zmienione 1."))
        await self.open_edit_values()
        menu = await self.flow.async_step_profile_edit_values({"boiler_burner": {"boiler_temp_setpoint": 65}})
        self.assertIn("Brak zmian do zapisania.", notice(menu))

        await self.open_edit_values(remove=["C031"])
        await self.flow.async_step_profile_edit_values({})
        menu = await self.flow.async_step_profile_write_commit()
        self.assertEqual(notice(menu), success("Zapisano zmiany w profilu: usunięte 1."))

        await self.flow.async_step_profile_export()
        self.env["_read_upload"] = lambda *_: self.env["async_create_frame_download"].call_args.args[1]
        await self.import_file()
        menu = await self.finish_import({"name": "Kopia", "description": ""})
        self.assertEqual(notice(menu), success("Zaimportowano profil."))

        await self.pick_profile(pid)
        listing = await self.flow.async_step_profile_delete_confirm()
        self.assertEqual(listing["step_id"], "profile_manage")
        self.assertEqual(notice(listing), success("Usunięto profil „Zima &lt;2&gt;”."))
        self.assert_translated_screen(listing)
        self.client.send_command.assert_not_called()

    async def test_copy_opens_new_profile_with_unique_name_and_same_origin(self):
        record = profiles.create_profile(self.client, "Zima", {"C031": "1", "DHWTempCmd": "5000"})
        record["_meta"].update(description="Opis", devType="SKZP-02S_V2.41")
        pid = await self.flow._profile_store().add(record)
        await self.pick_profile(pid)
        menu = await self.flow.async_step_profile_copy()
        self.assertEqual(menu["step_id"], "profile_menu")
        self.assertEqual(menu["description_placeholders"]["notice"],
                         '<ha-alert alert-type="success">Utworzono kopię profilu.</ha-alert>\n\n')
        self.assertNotEqual(self.flow._profile_id, pid)
        stored = await self.flow._profile_store().list()
        copy = stored[self.flow._profile_id]
        self.assertEqual(copy["_meta"]["name"], "Zima (kopia)")
        self.assertEqual((copy["params"], copy["_meta"]["description"], copy["_meta"]["devType"]),
                         (record["params"], "Opis", "SKZP-02S_V2.41"))
        await self.pick_profile(pid)
        await self.flow.async_step_profile_copy()
        self.assertEqual(self.flow._profile["_meta"]["name"], "Zima (kopia 2)")
        self.assertEqual(stored[pid], (await self.flow._profile_store().list())[pid])
        long_name = await self.flow._profile_store().add(profiles.create_profile(self.client, "x" * 80, {"C031": "1"}))
        await self.pick_profile(long_name)
        await self.flow.async_step_profile_copy()
        self.assertEqual(self.flow._profile["_meta"]["name"], "x" * 72 + " (kopia)")
        self.client.send_command.assert_not_called()

    async def test_profile_limit_is_checked_before_any_form(self):
        for index in range(profiles.MAX_PROFILES):
            await self.flow._profile_store().add(profiles.create_profile(self.client, f"P{index:02}", {"C031": "1"}))
        warning = '<ha-alert alert-type="warning">Zapisano już 50 profili. Usuń jeden z nich przed dodaniem kolejnego.</ha-alert>\n\n'
        for step in ("profile_save", "profile_import_new"):
            result = await getattr(self.flow, "async_step_" + step)()
            self.assertEqual((result["step_id"], result["description_placeholders"]["notice"]), ("profiles", warning))
        await self.pick_profile(next(iter(await self.flow._profile_store().list())))
        menu = await self.flow.async_step_profile_copy()
        self.assertEqual((menu["step_id"], menu["description_placeholders"]["notice"]), ("profile_menu", warning))
        self.assertEqual(len(await self.flow._profile_store().list()), profiles.MAX_PROFILES)
        listing = await self.flow.async_step_profile_manage()
        self.assertEqual(len(listing["menu_options"]), profiles.MAX_PROFILES + 1)
        self.assert_translated_screen(listing)
        for language in ("pl", "en"):
            step = translation_strings(language)["options"]["step"]["profile_manage"]
            for option in listing["menu_options"]:
                if option != "profiles":
                    step["menu_option_descriptions"][option].format(**listing["description_placeholders"])

    async def test_main_menu_describes_create_actions_in_both_languages(self):
        empty = await self.flow.async_step_profiles()
        self.assertNotIn("profile_manage", empty["menu_options"])
        self.assertEqual(empty["description_placeholders"], {"notice": ""})
        await self.add_profile({"C031": "1"})
        stored = await self.flow.async_step_profiles()
        self.assertIn("profile_manage", stored["menu_options"])
        self.assertEqual(translation_strings("pl")["options"]["step"]["profiles"]["menu_option_descriptions"], {
            "profile_save": "Utwórz profil z nastaw sterownika.",
            "profile_import": "Utwórz profil z pliku.",
            "profile_manage": "Wczytaj, edytuj lub usuń zapisany profil."})
        for language in ("pl", "en"):
            step = translation_strings(language)["options"]["step"]["profiles"]
            self.assertEqual(set(step["menu_option_descriptions"]), set(stored["menu_options"]) - {"init"})

    async def test_profile_menu_describes_options_and_has_safe_header_date(self):
        record = profiles.create_profile(self.client, '<DOM> *30kW*', {"C031": "1"})
        record["_meta"].update(date="2026-10-18T18:22:00+00:00", description="12.88")
        pid = await self.flow._profile_store().add(record)
        menu = await self.pick_profile(pid)
        placeholders = menu["description_placeholders"]
        self.assertEqual(placeholders["description"], "\n\n12\\.88")
        self.assertEqual(placeholders["details"],
                         "\n\n<small>Nastawy: 1<br>Ostatnia aktualizacja: 18.10.2026, 18:22</small>")
        for language in ("pl", "en"):
            strings = translation_strings(language)
            step = strings["options"]["step"]["profile_menu"]
            # Opis każdej opcji poza powrotem, np. kierunek wczytania i aktualizacji.
            self.assertEqual(set(step["menu_option_descriptions"]), set(step["menu_options"]) - {"profile_manage"})
            step["title"].format()
            self.assertTrue(step["description"].format(**placeholders).startswith("### "))
            self.assertIn("profile_edit_settings", step["menu_options"])
            self.assertNotIn("profile_remove_settings", step["menu_options"])
        self.assertNotIn("<DOM>", placeholders["name"])
        await self.flow.async_step_profile_rename({"name": "Bez opisu", "description": ""})
        menu = await self.flow.async_step_profile_menu()
        self.assertEqual(menu["description_placeholders"]["description"], "")

    async def test_editor_rejects_legacy_removal_checkbox_without_mutation(self):
        pid = await self.add_profile({"BoilerTempCmd": "6000", "C031": "1"})
        before = deepcopy((await self.flow._profile_store().list())[pid])
        await self.pick_profile(pid)
        view = await self.flow.async_step_profile_edit_settings()
        self.assertNotIn("remove_settings", [page.name for page in view["data_schema"].schema])
        result = await self.flow.async_step_profile_edit_settings({"remove_settings": {"remove_ch1_return_protection": True}})
        self.assertEqual(result["errors"]["base"], "profile_changed")
        self.assertEqual((await self.flow._profile_store().list())[pid], before)
        self.client.send_command.assert_not_called()
