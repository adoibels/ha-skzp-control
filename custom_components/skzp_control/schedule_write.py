"""Zapis i potwierdzanie programów czasowych sterownika."""

import asyncio
import logging
from typing import TYPE_CHECKING

from homeassistant.core import callback

from .schedules import PROGRAM_COUNT, ScheduleFields, ScheduleProgram, get_schedule_fields, program_summary

if TYPE_CHECKING:
    from .coordinator import SkzpCoordinator


_LOGGER = logging.getLogger(__name__)


class ScheduleWriteError(Exception):
    """Zapis programu nie mógł zostać wykonany lub potwierdzony."""


def _log_text(client, circuit: str, part: str, key: str,
              programs: list[tuple[int, ScheduleProgram]]) -> tuple[str, str]:
    """Nazwa pola i czytelna wartość programów do dziennika, po angielsku."""
    def text(name, **placeholders):
        return client.translate(f"common.{name}", language="en", **placeholders)

    name = text("profile_schedule_name", circuit=text(f"schedule_circuit_{circuit}"))
    value = "; ".join(f"{text('schedule_program', number=index + 1)}: {program_summary(program, text)}"
                      for index, program in programs)
    return f"{name}, {part} ({key})", value


def _log_confirmed(client, name: str, value: str) -> None:
    _LOGGER.debug("[SKZP Control] %s:%s — Change confirmed: %s = %s.",
                  client.host, client.port, name, value)


def _log_not_confirmed(client, name: str, value: str) -> None:
    _LOGGER.warning("[SKZP Control] %s:%s — Change not confirmed: %s = %s.",
                    client.host, client.port, name, value)


async def async_write_schedule_program(
    client: "SkzpCoordinator",
    circuit: str,
    index: int,
    original: ScheduleProgram,
    program: ScheduleProgram,
) -> None:
    """Wyślij każde zmienione pole osobno i potwierdź jego odczyt."""
    if not client.available:
        raise ScheduleWriteError("schedule_unavailable")
    if client.schedule_write_lock.locked() or getattr(client, "profile_import_active", False):
        raise ScheduleWriteError("schedule_busy")

    async with client.schedule_write_lock:
        identity = (client.data.get("DevId"), client.data.get("DevType"))
        received = asyncio.Event()

        def same_device() -> bool:
            return client.available and (
                client.data.get("DevId"), client.data.get("DevType")
            ) == identity

        def matches() -> bool:
            actual = client.data.get(key)
            return isinstance(actual, str) and actual.lower() == value

        @callback
        def updated() -> None:
            received.set()

        async def send(attempt: int) -> None:
            if attempt and client.data.get(key) != before:
                # Inna zmiana w trakcie zapisu: nie nadpisujemy jej.
                raise ScheduleWriteError("schedule_conflict")
            await client.send_command({key: value})
            client.log_command_sent(*log, attempt)

        remove_listener = client.async_add_listener(updated)
        try:
            # Potwierdź godziny, zanim zmienisz dni obowiązywania programu.
            for part in ("slots", "days"):
                fields = get_schedule_fields(client.data, circuit)
                if fields is None or not same_device():
                    raise ScheduleWriteError("schedule_unavailable")
                current = fields.program(index)
                if current == program:
                    return
                if (
                    part == "days" and current["slots"] != program["slots"]
                    or any(current[field] not in (original[field], program[field]) for field in current)
                ):
                    raise ScheduleWriteError("schedule_conflict")
                if current[part] == program[part]:
                    continue

                expected = fields.with_program(index, program)
                if part == "slots":
                    key, value = expected.hours_key, expected.hours
                else:
                    key, value = expected.days_key, expected.days
                log = _log_text(client, circuit, "hours" if part == "slots" else "days", key,
                                [(index, program)])
                before = client.data.get(key)
                confirmed = await client.command_manager.execute(
                    send=send,
                    wait=lambda: client.command_manager.wait_for_confirmation(
                        received, client.command_confirmation_timeout, matches, is_current=same_device
                    ),
                    is_current=same_device,
                    retry_count=client.command_retry_count,
                    retry_delay=client.command_retry_delay,
                    is_confirmed=matches,
                )
                if not same_device():
                    raise ScheduleWriteError("schedule_unavailable")
                if not confirmed or not matches():
                    _log_not_confirmed(client, *log)
                    error = "schedule_hours_not_confirmed" if part == "slots" else "schedule_days_not_confirmed"
                    raise ScheduleWriteError(error)
                _log_confirmed(client, *log)

            fields = get_schedule_fields(client.data, circuit)
            if fields is None or not same_device():
                raise ScheduleWriteError("schedule_unavailable")
            if fields.program(index) != program:
                raise ScheduleWriteError("schedule_not_confirmed")
        finally:
            remove_listener()


async def async_write_schedule_fields(
    client: "SkzpCoordinator",
    circuit: str,
    original: ScheduleFields,
    target: ScheduleFields,
    *,
    profile: bool = False,
) -> None:
    """Zapisz cały program czasowy (P1–P4): najpierw godziny, potem dni."""
    if not client.available:
        raise ScheduleWriteError("schedule_unavailable")
    if (
        client.schedule_write_lock.locked()
        or (not profile and getattr(client, "profile_import_active", False))
    ):
        raise ScheduleWriteError("schedule_busy")

    async with client.schedule_write_lock:
        identity = (client.data.get("DevId"), client.data.get("DevType"))
        received = asyncio.Event()

        def same_device() -> bool:
            return client.available and (
                client.data.get("DevId"), client.data.get("DevType")
            ) == identity

        def matches() -> bool:
            actual = client.data.get(key)
            return isinstance(actual, str) and actual.lower() == value

        @callback
        def updated() -> None:
            received.set()

        async def send(attempt: int) -> None:
            if attempt and client.data.get(key) != before:
                # Inna zmiana w trakcie zapisu: nie nadpisujemy jej.
                raise ScheduleWriteError("schedule_conflict")
            if profile:
                await client.send_command({key: value}, profile=True)
            else:
                await client.send_command({key: value})
            client.log_command_sent(*log, attempt)

        remove_listener = client.async_add_listener(updated)
        try:
            for part in ("hours", "days"):
                fields = get_schedule_fields(client.data, circuit)
                if fields is None or not same_device():
                    raise ScheduleWriteError("schedule_unavailable")
                if (fields.days, fields.hours) == (target.days, target.hours):
                    return
                # Inna zmiana programu w trakcie zapisu: nie nadpisujemy jej.
                if (
                    fields.days not in (original.days, target.days)
                    or fields.hours not in (original.hours, target.hours)
                    or part == "days" and fields.hours != target.hours
                ):
                    raise ScheduleWriteError("schedule_conflict")
                key = fields.hours_key if part == "hours" else fields.days_key
                value = target.hours if part == "hours" else target.days
                log = _log_text(client, circuit, part, key,
                                [(index, target.program(index)) for index in range(PROGRAM_COUNT)])
                if getattr(fields, part) == value:
                    continue
                before = client.data.get(key)
                confirmed = await client.command_manager.execute(
                    send=send,
                    wait=lambda: client.command_manager.wait_for_confirmation(
                        received, client.command_confirmation_timeout, matches, is_current=same_device
                    ),
                    is_current=same_device,
                    retry_count=client.command_retry_count,
                    retry_delay=client.command_retry_delay,
                    is_confirmed=matches,
                )
                if not same_device():
                    raise ScheduleWriteError("schedule_unavailable")
                if not confirmed or not matches():
                    # Profil loguje niepotwierdzony program sam, z jego nazwą w profilu.
                    if not profile:
                        _log_not_confirmed(client, *log)
                    error = "schedule_hours_not_confirmed" if part == "hours" else "schedule_days_not_confirmed"
                    raise ScheduleWriteError(error)
                # Profil loguje potwierdzenie całego programu sam.
                if not profile:
                    _log_confirmed(client, *log)

            fields = get_schedule_fields(client.data, circuit)
            if fields is None or not same_device():
                raise ScheduleWriteError("schedule_unavailable")
            if (fields.days, fields.hours) != (target.days, target.hours):
                raise ScheduleWriteError("schedule_not_confirmed")
        finally:
            remove_listener()
