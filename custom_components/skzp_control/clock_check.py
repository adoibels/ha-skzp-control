"""Porównanie zegara sterownika z czasem Home Assistant."""
from __future__ import annotations

from datetime import datetime

# Programy działają według zegara sterownika; większą różnicę zgłaszamy.
CLOCK_TOLERANCE_SECONDS = 5 * 60
# Zgłoszenie w Naprawach powstaje dopiero, gdy różnica utrzymuje się dłużej.
CLOCK_ISSUE_DELAY_SECONDS = 10 * 60
_DAY_SECONDS = 24 * 60 * 60


def clock_issue_id(entry_id: str) -> str:
    """Identyfikator zgłoszenia o różnicy zegara w Naprawach."""
    return f"clock_drift_{entry_id}"


def clock_offset_seconds(controller: str, now: datetime) -> int:
    """Zwraca różnicę zegara sterownika względem HA w sekundach.

    Sterownik przesyła tylko godzinę, więc różnica jest liczona w obrębie
    doby: wynik dodatni oznacza, że sterownik się spieszy, ujemny – że się
    spóźnia, a 23:58 przy 00:01 to tylko 3 minuty różnicy.
    """
    hours, minutes, seconds = (int(part) for part in controller.split(":"))
    offset = (
        hours * 3600 + minutes * 60 + seconds
        - (now.hour * 3600 + now.minute * 60 + now.second)
    ) % _DAY_SECONDS
    return offset - _DAY_SECONDS if offset > _DAY_SECONDS // 2 else offset


_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def weekday_key(now: datetime) -> str:
    """Klucz tłumaczenia dnia tygodnia do opisu zgłoszenia."""
    return f"common.clock_weekday_{_WEEKDAYS[now.weekday()]}"


def clock_differs(offset: int) -> bool:
    """Czy różnica zegarów przekracza tolerancję."""
    return abs(offset) > CLOCK_TOLERANCE_SECONDS


class ClockDriftMonitor:
    """Decyduje, kiedy pokazać i usunąć zgłoszenie o różnicy zegara."""

    def __init__(self, delay: float = CLOCK_ISSUE_DELAY_SECONDS) -> None:
        self.delay = delay
        # None: po starcie nie wiadomo, czy zostało zgłoszenie z poprzedniego
        # uruchomienia, więc pierwszy prawidłowy odczyt zawsze je usuwa.
        self.active: bool | None = None
        self._since: float | None = None

    def update(self, offset: int, monotonic: float) -> bool:
        """Przyjmuje odczyt i zwraca True, gdy zgłoszenie trzeba utworzyć lub usunąć."""
        if not clock_differs(offset):
            self._since = None
            changed = self.active is not False
            self.active = False
            return changed

        if self._since is None:
            self._since = monotonic
        if self.active or monotonic - self._since < self.delay:
            return False
        self.active = True
        return True
