"""Kodowanie i dekodowanie programów czasowych sterownika."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import TypedDict

PROGRAM_COUNT = 4
SLOTS_PER_DAY = 48
SCHEDULE_TIMES = tuple(
    f"{slot // 2:02d}:{30 * (slot % 2):02d}" for slot in range(SLOTS_PER_DAY + 1)
)
_SLOT_BY_TIME = {time: slot for slot, time in enumerate(SCHEDULE_TIMES)}
_WEEK_DAYS = 7
SCHEDULE_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAYS_PATTERN = re.compile(r"[01]{28}")
_HOURS_PATTERN = re.compile(r"[0-9a-fA-F]{48}")

# SKZP-05 używa pól Cxxx i Kxxx, SKZP-02 i SKZP-04 nazw opisowych.
_SCHEDULE_FIELDS = {
    "boiler": (("K004", "K005"),),
    "ch1": (("C042", "C043"), ("CH1RDays", "CH1RHours")),
    "ch2": (("C142", "C143"), ("CH2Days", "CH2Hours")),
    "ch3": (("C242", "C243"),),
    "dhw": (("DHWDays", "DHWHours"),),
    "dhwc": (("DHWCDays", "DHWCHours"),),
}
SCHEDULE_CIRCUITS = tuple(_SCHEDULE_FIELDS)
# Tryby pracy, które decydują o użyciu programu: klucz sterownika -> wartość -> stan.
# Te same wartości co w select.py; spójność sprawdza test.
_TEXT_CIRCUIT_MODES = {"Stop": "off", "Active": "active", "Timer": "timer"}
_NUMERIC_CIRCUIT_MODES = {"0": "off", "1": "active", "2": "timer"}
_NUMERIC_ROOM_MODES = {"0": "off", "1": "economy", "2": "comfort", "3": "timer"}
SCHEDULE_MODE_STATES = {
    "K006": {"1": "constant_temp", "2": "timer"},
    "DHWMode": {"Stop": "off", "Still_On": "automatic", "PumpStillOn": "pump_always_on", "Timer": "timer"},
    "DHWCMode": _TEXT_CIRCUIT_MODES,
    "C012": _NUMERIC_CIRCUIT_MODES,
    "C112": _NUMERIC_CIRCUIT_MODES,
    "C212": _NUMERIC_CIRCUIT_MODES,
    "CH1Mode": {"Stop": "off", "Active": "active"},
    "CH2Mode": _TEXT_CIRCUIT_MODES,
    "C016": _NUMERIC_ROOM_MODES,
    "C116": _NUMERIC_ROOM_MODES,
    "C216": _NUMERIC_ROOM_MODES,
    "CH1RoomMode": {"Off": "off", "Economy": "economy", "Comfort": "comfort", "Timer": "timer"},
}
_MODE_KEYS = {
    "boiler": ("K006",),
    "dhw": ("DHWMode",),
    "dhwc": ("DHWCMode",),
    "ch1": ("C012", "CH1Mode"),
    "ch2": ("C112", "CH2Mode"),
    "ch3": ("C212",),
}
_ROOM_MODE_KEYS = {"ch1": ("C016", "CH1RoomMode"), "ch2": ("C116",), "ch3": ("C216",)}
_MIXER_KEYS = {
    "ch1": (("C020", "1", "0"), ("CH1MixActive", "On", "Off")),
    "ch2": (("C120", "1", "0"),),
    "ch3": (("C220", "1", "0"),),
}
# CO2 w SKZP-02/04 (CH2Days/CH2Hours) ma tylko pompę: bez regulatora pokojowego i mieszacza.
_PROGRAMS_WITHOUT_ROOM = frozenset({"CH2Days"})
# CO1 w SKZP-02/04 (CH1RDays/CH1RHours) to program regulatora pokojowego: tryb obiegu
# przez sieć ma tylko Stop i Aktywny, a SKZP-02 ustawia „Program czasowy” tylko na panelu.
_PROGRAMS_ROOM_ONLY = frozenset({"CH1RDays"})
# Nastawy z opisu pracy poza przedziałami, te same co encje w number.py; sterownik
# przesyła je razy 100. Spójność z number.py sprawdza test.
SCHEDULE_TEMPERATURE_KEYS = {
    "boiler_temp_reduction": {"boiler": ("K007",)},
    "mixer_temp_reduction": {"ch1": ("C046",), "ch2": ("C146",), "ch3": ("C246",)},
    "room_comfort_temp": {"ch1": ("C013", "CH1RoomTempCom"), "ch2": ("C113",), "ch3": ("C213",)},
    "room_eco_temp": {"ch1": ("C014", "CH1RoomTempEco"), "ch2": ("C114",), "ch3": ("C214",)},
}


@dataclass(frozen=True)
class ScheduleUsage:
    """Tryby, od których zależy działanie programu; None, gdy wartość nieznana."""

    mode: str | None
    room_mode: str | None = None
    mixer: bool | None = None
    room: bool = False
    # Czy tryb pracy obiegu może być „Program czasowy” (poza CO1 w SKZP-02/04).
    circuit_timer: bool = True


def _mode_state(data: Mapping[str, object], keys: Sequence[str]) -> str | None:
    for key in keys:
        if key in data:
            return SCHEDULE_MODE_STATES[key].get(str(data[key]).strip())
    return None


def schedule_usage(data: Mapping[str, object], circuit: str) -> ScheduleUsage:
    """Odczytaj tryby pracy programu z danych sterownika lub nastaw profilu."""
    mode = _mode_state(data, _MODE_KEYS.get(circuit, ()))
    if circuit not in _ROOM_MODE_KEYS:
        return ScheduleUsage(mode)
    fields = get_schedule_fields(data, circuit)
    if fields is not None and fields.days_key in _PROGRAMS_WITHOUT_ROOM:
        return ScheduleUsage(mode)
    mixer = None
    for key, on_value, off_value in _MIXER_KEYS[circuit]:
        if key in data:
            mixer = {on_value: True, off_value: False}.get(str(data[key]).strip())
            break
    return ScheduleUsage(
        mode, _mode_state(data, _ROOM_MODE_KEYS[circuit]), mixer, room=True,
        circuit_timer=fields is None or fields.days_key not in _PROGRAMS_ROOM_ONLY,
    )


def schedule_temperature(data: Mapping[str, object], circuit: str, setting: str) -> Decimal | None:
    """Wartość nastawy z SCHEDULE_TEMPERATURE_KEYS w °C; None, gdy jej brak."""
    for key in SCHEDULE_TEMPERATURE_KEYS[setting].get(circuit, ()):
        if key in data:
            try:
                return Decimal(str(data[key]).strip()) / 100
            except InvalidOperation:
                return None
    return None


def format_temperature(value: Decimal) -> str:
    """Np. „10 °C”; twarda spacja nie rozdziela liczby i jednostki przy łamaniu wiersza."""
    return f"{format(value.normalize(), 'f')}\u00a0°C"


def days_without_intervals(programs: Sequence["ScheduleProgram"]) -> list[bool]:
    """Dni, których nie obejmuje żaden program z przedziałami.

    Sterownik sprawdza w każdym programie dzień i półgodzinę razem, więc w taki
    dzień obieg przez całą dobę pracuje jak poza przedziałami.
    """
    covered = [False] * _WEEK_DAYS
    for program in programs:
        if any(program["slots"]):
            covered = [day or selected for day, selected in zip(covered, program["days"])]
    return [not day for day in covered]


SCHEDULE_KEYS = frozenset(
    key for field_pairs in _SCHEDULE_FIELDS.values() for pair in field_pairs for key in pair
)
# Profil przechowuje parę pól sterownika; wewnątrz formularza jest to jedna nastawa.
_PROFILE_SEPARATOR = "|"
_FIELD_BY_KEY = {
    key: (circuit, part)
    for circuit, field_pairs in _SCHEDULE_FIELDS.items()
    for pair in field_pairs
    for key, part in zip(pair, ("days", "hours"))
}
_FIELD_BY_KEY.update(
    (_PROFILE_SEPARATOR.join(pair), (circuit, "pair"))
    for circuit, field_pairs in _SCHEDULE_FIELDS.items()
    for pair in field_pairs
)


class ScheduleProgram(TypedDict):
    """Wybrane dni tygodnia i półgodzinne przedziały jednego programu."""

    days: list[bool]
    slots: list[bool]


@dataclass(frozen=True)
class ScheduleFields:
    """Komplet aktualnych pól jednego harmonogramu wraz z ich nazwami."""

    days_key: str
    hours_key: str
    days: str
    hours: str

    @property
    def profile_key(self) -> str:
        """Klucz nastawy obejmującej całą parę pól w profilu."""
        return _PROFILE_SEPARATOR.join((self.days_key, self.hours_key))

    @property
    def profile_value(self) -> str:
        return _PROFILE_SEPARATOR.join((self.days, self.hours))

    def program(self, index: int) -> ScheduleProgram:
        """Odczytaj jeden program z pary pól sterownika."""
        first_day = index * _WEEK_DAYS
        return {
            "days": [day == "1" for day in self.days[first_day : first_day + _WEEK_DAYS]],
            "slots": [bool(int(slot, 16) & (1 << index)) for slot in self.hours],
        }

    def with_program(self, index: int, program: ScheduleProgram) -> "ScheduleFields":
        """Zastąp dni i bity wybranego programu w aktualnej parze pól."""
        first_day = index * _WEEK_DAYS
        days = "".join("1" if flag else "0" for flag in program["days"])
        mask = 1 << index
        hours = "".join(
            format((int(slot, 16) & ~mask) | (mask if active else 0), "x")
            for slot, active in zip(self.hours, program["slots"], strict=True)
        )
        return replace(
            self,
            days=self.days[:first_day] + days + self.days[first_day + _WEEK_DAYS :],
            hours=hours,
        )


def get_schedule_fields(data: Mapping[str, object], circuit: str) -> ScheduleFields | None:
    """Wybierz kompletną parę pól, uwzględniając starsze klucze CO2."""
    for days_key, hours_key in _SCHEDULE_FIELDS.get(circuit, ()):
        days = data.get(days_key)
        hours = data.get(hours_key)
        if not isinstance(days, str) or not _DAYS_PATTERN.fullmatch(days):
            continue
        if not isinstance(hours, str) or not _HOURS_PATTERN.fullmatch(hours):
            continue
        return ScheduleFields(days_key, hours_key, days, hours.lower())
    return None


def schedule_field(key: str) -> tuple[str, str] | None:
    """Zwraca obieg i część programu („days”, „hours” lub „pair”) dla klucza."""
    return _FIELD_BY_KEY.get(key)


def schedule_profile_fields(key: str) -> tuple[str, str]:
    """Rozdziela klucz profilu na klucze dni i godzin."""
    days_key, hours_key = key.split(_PROFILE_SEPARATOR)
    return days_key, hours_key


def parse_schedule_value(key: str, raw: object) -> ScheduleFields:
    """Sprawdza wartość pary z profilu i zwraca ją w postaci sterownika."""
    days_key, hours_key = schedule_profile_fields(key)
    if not isinstance(raw, str) or raw.count(_PROFILE_SEPARATOR) != 1:
        raise ValueError("invalid_value")
    days, hours = raw.split(_PROFILE_SEPARATOR)
    fields = get_schedule_fields({days_key: days, hours_key: hours}, _FIELD_BY_KEY[key][0])
    if fields is None:
        raise ValueError("invalid_value")
    return fields


def schedule_profile_value(days: object, hours: object) -> str:
    """Łączy dni i godziny w jedną wartość nastawy profilu."""
    return _PROFILE_SEPARATOR.join((str(days), str(hours)))


def expand_schedule_params(params: Mapping[str, object]) -> dict[str, object]:
    """Zamienia pary programów na osobne pola, zgodne z plikami Timel."""
    result: dict[str, object] = {}
    for key, value in params.items():
        if schedule_field(key) is not None and schedule_field(key)[1] == "pair":
            days, hours = str(value).split(_PROFILE_SEPARATOR)
            days_key, hours_key = schedule_profile_fields(key)
            result[days_key] = days
            result[hours_key] = hours
        else:
            result[key] = value
    return result


def days_summary(days: Sequence[bool], text: Callable[..., str]) -> str:
    """Skróć dni do zakresów, np. „Pn–Pt, Nd”; cały tydzień to „Pn–Nd”."""
    if not any(days):
        return text("schedule_no_days")
    parts = []
    index = 0
    while index < len(days):
        if not days[index]:
            index += 1
            continue
        end = index
        while end + 1 < len(days) and days[end + 1]:
            end += 1
        labels = [text(f"schedule_day_short_{day}") for day in SCHEDULE_DAYS[index:end + 1]]
        if end - index >= 2:
            parts.append(f"{labels[0]}–{labels[-1]}")
        else:
            parts.extend(labels)
        index = end + 1
    return ", ".join(parts)


def program_summary(
    program: ScheduleProgram, text: Callable[..., str], *, capitalize: bool = True
) -> str:
    """Jedna linia opisu programu, np. „Pn–Pt · 06:00–08:00”.

    Wielka litera, gdy opis stoi osobno; po dwukropku w linii – mała.
    """
    ranges = slots_to_ranges(program["slots"])
    if not ranges and not any(program["days"]):
        line = text("schedule_empty")
    else:
        hours = ", ".join(f"{slot['start']}–{slot['end']}" for slot in ranges)
        line = " · ".join((days_summary(program["days"], text), hours or text("schedule_no_hours")))
    return line[:1].upper() + line[1:] if capitalize else line


def decode_schedules(data: Mapping[str, object]) -> dict[str, list[ScheduleProgram]]:
    """Zwróć programy P1–P4 dla obiegów z kompletną parą pól."""
    schedules: dict[str, list[ScheduleProgram]] = {}
    for circuit in _SCHEDULE_FIELDS:
        if fields := get_schedule_fields(data, circuit):
            schedules[circuit] = [fields.program(index) for index in range(PROGRAM_COUNT)]
    return schedules


def slots_to_ranges(slots: Sequence[bool]) -> list[dict[str, str]]:
    """Połącz sąsiednie aktywne bloki w przedziały formularza."""
    ranges = []
    start = None
    for index, active in enumerate((*slots, False)):
        if active and start is None:
            start = index
        elif not active and start is not None:
            ranges.append({"start": SCHEDULE_TIMES[start], "end": SCHEDULE_TIMES[index]})
            start = None
    return ranges


class ScheduleRangeError(ValueError):
    """Przedział, którego „Do” nie jest późniejsze niż „Od”; komunikat podaje jego godziny."""

    def __init__(self, code: str, start: str, end: str) -> None:
        super().__init__(code)
        self.start = start
        self.end = end


def schedule_range_placeholders(err: ValueError) -> dict[str, str]:
    """Godziny błędnego przedziału do komunikatu błędu, np. podział przez północ."""
    if not isinstance(err, ScheduleRangeError):
        return {}
    return {"range": f"{err.start}–{err.end}", "start": err.start, "end": err.end}


def ranges_to_slots(ranges: object) -> list[bool]:
    """Zamień wprowadzone przedziały na 48 bloków sterownika."""
    if not isinstance(ranges, list):
        raise ValueError("schedule_invalid_time")

    slots = [False] * SLOTS_PER_DAY
    for interval in ranges:
        if not isinstance(interval, dict):
            raise ValueError("schedule_invalid_time")
        start_time = interval.get("start")
        end_time = interval.get("end")
        if not isinstance(start_time, str) or not isinstance(end_time, str):
            raise ValueError("schedule_invalid_time")
        start = _SLOT_BY_TIME.get(start_time)
        end = _SLOT_BY_TIME.get(end_time)
        if start is None or end is None:
            raise ValueError("schedule_invalid_time")
        if start > end:
            raise ScheduleRangeError("schedule_invalid_ranges", start_time, end_time)
        if start == end:
            raise ScheduleRangeError("schedule_empty_range", start_time, end_time)
        slots[start:end] = [True] * (end - start)
    return slots
