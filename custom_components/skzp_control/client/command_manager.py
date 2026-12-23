"""Potwierdzanie i ponawianie poleceń niezależne od HA i jednostek sterownika."""
import asyncio
from collections.abc import Awaitable, Callable


class CommandManager:
    """Obsługuje polecenia bez blokowania oczekiwania na pozostałe potwierdzenia.

    Sprawdzenie wartości i stan pokazywany przed potwierdzeniem należą do encji.
    """

    def __init__(self) -> None:
        self.active_count = 0

    async def execute(self, **kwargs) -> bool:
        """Śledzi trwające operacje, aby wysyłanie profilu nie rozpoczęło się w ich środku."""
        self.active_count += 1
        try:
            return await self._execute(**kwargs)
        finally:
            self.active_count -= 1

    async def wait_for_confirmation(
        self, event: asyncio.Event, timeout: float, matches: Callable[[], bool],
        *, is_current: Callable[[], bool] | None = None,
    ) -> bool:
        """Czeka na potwierdzenie z ramki odebranej po wywołaniu."""
        try:
            async with asyncio.timeout(timeout):
                while is_current is None or is_current():
                    event.clear()
                    await event.wait()
                    if (is_current is None or is_current()) and matches():
                        return True
        except TimeoutError:
            pass
        return False

    async def _execute(
        self, *, send: Callable[[int], Awaitable[None]],
        wait: Callable[[], Awaitable[bool]],
        is_current: Callable[[], bool], retry_count: int, retry_delay: float,
        is_confirmed: Callable[[], bool] | None = None,
    ) -> bool:
        """Zwraca True po potwierdzeniu lub zastąpieniu polecenia, False po wyczerpaniu prób.

        Błędów połączenia nie ponawia. Funkcja send dostaje numer próby, od 0.
        """
        for attempt in range(retry_count + 1):
            if not is_current():
                return True
            if attempt > 0 and is_confirmed is not None and is_confirmed():
                return True
            await send(attempt)
            if await wait():
                return True
            if not is_current():
                return True
            if attempt < retry_count:
                if retry_delay > 0:
                    await asyncio.sleep(retry_delay)
                if not is_current():
                    return True
        return False
