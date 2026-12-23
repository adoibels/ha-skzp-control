"""Formularz programów czasowych w opcjach sterownika."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.helpers.selector import (
    ObjectSelector,
    ObjectSelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import ALERT_MARKUP, DOMAIN
from .device import SKZP02S_MODEL, SKZP02T_MODEL, detect_device_model
from .localization import translate
from .schedule_write import ScheduleWriteError, async_write_schedule_program
from .schedules import (
    PROGRAM_COUNT,
    SCHEDULE_CIRCUITS,
    SCHEDULE_DAYS as _DAYS,
    SCHEDULE_TIMES,
    ScheduleProgram,
    days_summary,
    days_without_intervals,
    decode_schedules,
    format_temperature,
    program_summary,
    ranges_to_slots,
    schedule_range_placeholders,
    slots_to_ranges,
    schedule_temperature,
    schedule_usage,
)
from .clock_check import clock_differs, clock_offset_seconds
from .value_decoder import read_controller_time

if TYPE_CHECKING:
    from .coordinator import SkzpCoordinator

@dataclass(frozen=True)
class _ScheduleSelection:
    client: SkzpCoordinator
    identity: tuple[object, object]
    circuit: str
    index: int
    original: ScheduleProgram
    # Program z nieudanego zapisu; część jego pól mogła już trafić do sterownika.
    attempted: ScheduleProgram | None = None

    def current(self) -> ScheduleProgram:
        """Program, z którym porównujemy formularz, także po częściowym zapisie."""
        if self.attempted is not None:
            programs = decode_schedules(self.client.data).get(self.circuit)
            if programs and all(
                value in (self.original[field], self.attempted[field])
                for field, value in programs[self.index].items()
            ):
                return programs[self.index]
        return self.original


class ScheduleFlowMixin:
    """Udostępnia programy bieżącego wpisu bez zmiany jego opcji.

    Programy czasowe → obieg (CO1, CWU…) → P1–P4 → edycja programu.
    """

    _schedule_selection: _ScheduleSelection | None = None
    _schedule_circuit: str | None = None

    def _schedule_client(self) -> SkzpCoordinator | None:
        client = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        return client if client is not None and client.available else None

    def _schedule_menu(self, step: str, **placeholders: str):
        """Komunikat z powrotem do listy programów lub ponowną próbą."""
        retry = "schedule_programs" if self._schedule_circuit else "schedule_select"
        return self.async_show_menu(
            step_id=step,
            menu_options=[retry, "init"],
            description_placeholders={**ALERT_MARKUP, **placeholders},
        )

    def _schedule_circuit_label(self, circuit: str) -> str:
        return translate(self.hass, f"common.schedule_circuit_{circuit}")

    def _schedule_day_label(self, day: str, *, short: bool = False) -> str:
        prefix = "schedule_day_short_" if short else "schedule_day_"
        return translate(self.hass, f"common.{prefix}{day}")

    def _schedule_text(self, name: str, **placeholders: object) -> str:
        return translate(self.hass, f"common.{name}", **placeholders)

    def _schedule_days_summary(self, days: list[bool]) -> str:
        return days_summary(days, self._schedule_text)

    def _schedule_merged_notice(self, entered: list[dict], slots: list[bool]) -> str:
        """Wskazuje przedziały, które powstały z połączenia nachodzących się wpisów."""
        entered_pairs = {(interval["start"], interval["end"]) for interval in entered}
        merged = [
            f"{interval['start']}–{interval['end']}"
            for interval in slots_to_ranges(slots)
            if (interval["start"], interval["end"]) not in entered_pairs
        ]
        if not merged:
            return ""
        return "<br>" + translate(self.hass, "common.schedule_merged", ranges=", ".join(merged))

    def _schedule_clock_warning(self, client: SkzpCoordinator) -> str:
        """Ostrzega, gdy zegar sterownika odbiega od czasu Home Assistant."""
        controller = read_controller_time(client.data.get("TimeStamp"))
        if controller is None:
            return ""
        now = dt_util.now()
        if not clock_differs(clock_offset_seconds(controller, now)):
            return ""
        return translate(
            self.hass, "common.schedule_clock_warning",
            controller=controller[:5], home_assistant=now.strftime("%H:%M"),
        )

    def _schedule_program_label(self, index: int) -> str:
        return translate(self.hass, "common.schedule_program", number=index + 1)

    def _schedule_program_summary(self, program: ScheduleProgram) -> str:
        """Jedna linia podglądu programu pod przyciskiem programu."""
        return program_summary(program, self._schedule_text)

    def _schedule_variant(self, circuit: str, params: Mapping[str, object]) -> str:
        """Czym steruje program przy obecnych trybach pracy, np. „mixer” albo „room”."""
        if circuit in ("boiler", "dhw", "dhwc"):
            return circuit
        usage = schedule_usage(params, circuit)
        if not usage.room:
            return "pump"
        if not usage.circuit_timer:
            return "room"
        if usage.mode == "timer":
            return {True: "mixer", False: "pump"}.get(usage.mixer, "circuit")
        if usage.mode == "active" and usage.room_mode in ("timer", None):
            # Przy obiegu „Aktywny” program działa tylko przez regulator pokojowy.
            return "room"
        return {True: "both_mixer", False: "both_pump"}.get(usage.mixer, "both")

    def _schedule_values(self, circuit: str, params: Mapping[str, object]) -> dict[str, str]:
        """Wartości nastaw w nawiasie, np. „ (10 °C)”; pusty tekst, gdy ich brak.

        Obniżenie 0 °C dostaje dopisek „bez zmiany”, bo temperatura poza przedziałami zostaje.
        """
        def value(setting: str) -> str:
            temperature = schedule_temperature(params, circuit, setting)
            if temperature is None:
                return ""
            text = format_temperature(temperature)
            if setting.endswith("_reduction") and temperature == 0:
                text = self._schedule_text("schedule_value_unchanged", value=text)
            return f" ({text})"

        reduction = "boiler_temp_reduction" if circuit == "boiler" else "mixer_temp_reduction"
        return {"reduction": value(reduction), "comfort": value("room_comfort_temp"),
                "eco": value("room_eco_temp")}

    def _schedule_hint(self, circuit: str, params: Mapping[str, object]) -> str:
        """Opis formularza: co oznaczają przedziały przy obecnych trybach pracy."""
        variant = self._schedule_variant(circuit, params)
        name = f"schedule_{variant}_hint" if variant == circuit else f"schedule_ch_hint_{variant}"
        return self._schedule_text(name, **self._schedule_values(circuit, params))

    def _schedule_days_warning(
        self, circuit: str, params: Mapping[str, object], programs: list[ScheduleProgram]
    ) -> str:
        """Ramka nad listą programów, gdy program działa, a niektóre dni nie mają przedziałów."""
        if not self._schedule_control(circuit, params)[0]:
            return ""
        missing = days_without_intervals(programs)
        if not any(missing):
            return ""
        # Pewny skutek tylko tam, gdzie nie zależy od nastaw, których sterownik nie przesyła.
        variant = self._schedule_variant(circuit, params)
        effect = variant if variant in ("boiler", "dhw", "dhwc", "pump", "room") else "circuit"
        effect = self._schedule_text(
            f"schedule_outside_{effect}", **self._schedule_values(circuit, params)
        )
        if all(missing):
            return self._schedule_text("schedule_days_missing_all", effect=effect)
        return self._schedule_text(
            "schedule_days_missing", days=self._schedule_days_summary(missing), effect=effect
        )

    def _schedule_mode_warning(
        self, circuit: str, params: Mapping[str, object], profile: bool = False,
        dev_type: object = None,
    ) -> str:
        """Ramka nad listą programów, gdy tryby pracy pomijają program czasowy.

        W profilu tryby pochodzą z jego nastaw, więc ramka mówi o trybie zapisanym w profilu.
        """
        suffix = "_profile" if profile else ""
        usage = schedule_usage(params, circuit)
        if usage.mode is None or usage.mode == "timer" and not usage.room:
            return ""
        if usage.room and not usage.circuit_timer:
            return self._schedule_room_only_warning(usage, suffix, params.get("DevType", dev_type))
        if not usage.room or usage.mode == "off":
            target = circuit if circuit in ("boiler", "dhw", "dhwc") else "ch"
            if usage.room:
                # Obieg z regulatorem pokojowym: program działa też przy obiegu „Aktywny”.
                target = "ch_or_room"
            return self._schedule_text(
                f"schedule_mode_warning_{target}{suffix}",
                mode=self._schedule_text(f"schedule_mode_{usage.mode}"),
            )
        if usage.mode == "timer":
            return self._schedule_text(f"schedule_ch_room_ignored{suffix}") if usage.room_mode == "timer" else ""
        if usage.mode == "active" and usage.room_mode in (None, "timer"):
            return ""
        return self._schedule_text(f"schedule_ch_unused{suffix}")

    def _schedule_room_only_warning(self, usage, suffix: str, dev_type: object) -> str:
        """Ramka dla CO1 w SKZP-02/04, gdzie program działa przez regulator pokojowy."""
        if usage.mode == "off":
            # Tylko SKZP-02 ma „Program czasowy” obiegu, ustawiany na panelu.
            panel = detect_device_model(dev_type) in (SKZP02S_MODEL, SKZP02T_MODEL)
            return self._schedule_text(
                f"schedule_mode_warning_ch_room{'_panel' if panel else ''}{suffix}",
                mode=self._schedule_text("schedule_mode_off"),
            )
        if usage.room_mode in (None, "timer"):
            return ""
        return self._schedule_text(
            f"schedule_mode_warning_room{suffix}",
            mode=self._schedule_text(f"schedule_mode_{usage.room_mode}"),
        )

    def _schedule_control(self, circuit: str, params: Mapping[str, object]) -> tuple[bool, str]:
        """Czy program działa i czym steruje (dopisek „ – Mieszacz” przy CO, inaczej "")."""
        usage = schedule_usage(params, circuit)
        if not usage.room:
            active = usage.mode == "timer"
            control = "pump" if active and circuit not in ("boiler", "dhw", "dhwc") else None
        elif usage.mode == "timer":
            active, control = True, {True: "mixer", False: "pump"}.get(usage.mixer)
        else:
            active = usage.mode == "active" and usage.room_mode == "timer"
            control = "room" if active else None
        suffix = f" – {self._schedule_text(f'schedule_control_{control}')}" if control else ""
        return active, suffix

    def _schedule_circuit_summaries(self, params: Mapping[str, object]) -> dict[str, str]:
        """Pozycje menu obiegów: „✓ Program w użyciu” pod spodem i dopisek CO przy nazwie.

        Gdy żaden dzień nie ma przedziałów, zamiast tego „⚠ Program w użyciu – brak przedziałów”.
        """
        schedules = decode_schedules(params)
        summaries = {}
        for circuit in SCHEDULE_CIRCUITS:
            active, suffix = self._schedule_control(circuit, params)
            summary = ""
            if active:
                no_intervals = circuit in schedules and all(days_without_intervals(schedules[circuit]))
                summary = self._schedule_text(
                    "schedule_program_no_intervals" if no_intervals else "schedule_program_active"
                )
            summaries[circuit] = summary
            summaries[f"{circuit}_control"] = suffix
        return summaries

    async def async_step_schedule_select(self, user_input=None):
        """Pokazuje obiegi, dla których sterownik przesyła programy czasowe."""
        self._schedule_selection = None
        self._schedule_circuit = None
        client = self._schedule_client()
        if client is None:
            return self._schedule_menu("schedule_offline")
        schedules = decode_schedules(client.data)
        if not schedules:
            return self._schedule_menu("schedule_missing")
        if len(schedules) == 1:
            self._schedule_circuit = next(iter(schedules))
            return await self.async_step_schedule_programs()
        return self.async_show_menu(
            step_id="schedule_select",
            menu_options=[f"schedule_{circuit}" for circuit in schedules] + ["init"],
            description_placeholders=self._schedule_circuit_summaries(client.data),
        )

    async def _async_open_circuit(self, circuit: str):
        self._schedule_circuit = circuit
        return await self.async_step_schedule_programs()

    async def async_step_schedule_programs(self, user_input=None, *, notice: str = ""):
        """Pokazuje P1–P4 wybranego obiegu z podglądem każdego programu."""
        self._schedule_selection = None
        client = self._schedule_client()
        if client is None:
            return self._schedule_menu("schedule_offline")
        schedules = decode_schedules(client.data)
        circuit = self._schedule_circuit
        if circuit not in schedules:
            return await self.async_step_schedule_select()
        placeholders = {
            "circuit": self._schedule_circuit_label(circuit),
            "control": self._schedule_control(circuit, client.data)[1],
            "notice": notice,
            "clock_warning": self._schedule_clock_warning(client),
            "mode_warning": self._schedule_mode_warning(circuit, client.data),
            "days_warning": self._schedule_days_warning(circuit, client.data, schedules[circuit]),
        }
        for index, program in enumerate(schedules[circuit]):
            placeholders[f"p{index + 1}"] = self._schedule_program_summary(program)
        back = "init" if len(schedules) == 1 else "schedule_select"
        return self.async_show_menu(
            step_id="schedule_programs",
            menu_options=[f"schedule_p{index + 1}" for index in range(PROGRAM_COUNT)] + [back],
            description_placeholders=placeholders,
        )

    async def _async_open_program(self, index: int):
        client = self._schedule_client()
        if client is None:
            return self._schedule_menu("schedule_offline")
        schedules = decode_schedules(client.data)
        circuit = self._schedule_circuit
        if circuit not in schedules:
            return await self.async_step_schedule_select()
        self._schedule_selection = _ScheduleSelection(
            client=client,
            identity=(client.data.get("DevId"), client.data.get("DevType")),
            circuit=circuit,
            index=index,
            original=schedules[circuit][index],
        )
        return await self.async_step_schedule_edit()

    async def async_step_schedule_edit(self, user_input=None):
        """Edytuje dni i przedziały jednego programu."""
        selection = self._schedule_selection
        if selection is None:
            return await self.async_step_schedule_programs()
        client = self._schedule_client()
        if client is None:
            return self._schedule_menu("schedule_offline")
        if (
            client is not selection.client
            or (client.data.get("DevId"), client.data.get("DevType")) != selection.identity
        ):
            return self._schedule_menu("schedule_changed")

        labels = {
            "circuit": self._schedule_circuit_label(selection.circuit),
            "program": self._schedule_program_label(selection.index),
            "hint": self._schedule_hint(selection.circuit, client.data),
        }
        original_days = [
            day for day, enabled in zip(_DAYS, selection.original["days"], strict=True)
            if enabled
        ]
        original_ranges = slots_to_ranges(selection.original["slots"])
        errors: dict[str, str] = {}
        if user_input is not None:
            days = user_input.get("days", [])
            try:
                slots = ranges_to_slots(user_input.get("ranges", []))
            except ValueError as err:
                errors["ranges"] = str(err)
                labels.update(schedule_range_placeholders(err))
            else:
                program: ScheduleProgram = {"days": [day in days for day in _DAYS], "slots": slots}
                original = selection.current()
                if program == original:
                    return await self.async_step_schedule_programs(
                        notice=translate(self.hass, "common.schedule_unchanged")
                    )
                self._schedule_selection = replace(selection, original=original, attempted=program)
                try:
                    await async_write_schedule_program(
                        client, selection.circuit, selection.index, original, program
                    )
                except ScheduleWriteError as err:
                    if str(err) == "schedule_conflict":
                        return self._schedule_menu("schedule_changed")
                    errors["base"] = str(err)
                except HomeAssistantError:
                    errors["base"] = "schedule_send_failed"
                else:
                    return await self.async_step_schedule_programs(
                        notice=translate(
                            self.hass, "common.schedule_saved",
                            merged=self._schedule_merged_notice(user_input.get("ranges", []), slots),
                        )
                    )

        schema = self._schedule_edit_schema()
        return self.async_show_form(
            step_id="schedule_edit",
            data_schema=self.add_suggested_values_to_schema(
                schema,
                user_input if user_input is not None else {"days": original_days, "ranges": original_ranges},
            ),
            errors=errors,
            description_placeholders=labels,
            last_step=True,
        )

    def _schedule_edit_schema(self):
        days = [{"value": day, "label": self._schedule_day_label(day)} for day in _DAYS]
        fields = {}
        for field, hours in (("start", SCHEDULE_TIMES[:-1]), ("end", SCHEDULE_TIMES[1:])):
            fields[field] = {
                "label": translate(self.hass, f"common.schedule_time_{field}"),
                "selector": SelectSelector(SelectSelectorConfig(
                    options=list(hours), mode=SelectSelectorMode.DROPDOWN
                )),
                "required": True,
            }
        return vol.Schema({
            vol.Optional("days", default=list): SelectSelector(SelectSelectorConfig(
                # Lista pól wyboru: zawsze wszystkie dni w stałej kolejności.
                options=days, multiple=True, mode=SelectSelectorMode.LIST
            )),
            # Klucz tłumaczeń daje opisy pól w oknie edycji przedziału.
            vol.Optional("ranges", default=list): ObjectSelector(ObjectSelectorConfig(
                fields=fields, multiple=True, translation_key="schedule_range"
            )),
        })


def _circuit_step(circuit: str):
    async def step(self, user_input=None):
        return await self._async_open_circuit(circuit)

    step.__doc__ = f"Otwórz programy obiegu {circuit}."
    return step


def _program_step(index: int):
    async def step(self, user_input=None):
        return await self._async_open_program(index)

    step.__doc__ = f"Otwórz program P{index + 1}."
    return step


# Kroki menu HA muszą istnieć jako metody async_step_<opcja>.
for _circuit in SCHEDULE_CIRCUITS:
    setattr(ScheduleFlowMixin, f"async_step_schedule_{_circuit}", _circuit_step(_circuit))
for _index in range(PROGRAM_COUNT):
    setattr(ScheduleFlowMixin, f"async_step_schedule_p{_index + 1}", _program_step(_index))
