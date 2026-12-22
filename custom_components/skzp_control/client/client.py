"""Klient łączący obsługę TCP, ramek i protokołu SKZP."""
import asyncio
import logging
import time
from ..frame_parser import FrameParser
from ..parameter_resolver import resolve_parameter_write_key
from .transport import TcpTransport
from .command_manager import CommandManager
from .protocol import SkzpProtocol
from .exceptions import ConnectionClosedError, NotConnectedError

_LOGGER = logging.getLogger(__name__)

class SkzpClient:
    # Odstęp między Pingiem a poleceniem, aby baza odebrała je w osobnych cyklach.
    command_gap = 1.0

    def __init__(self, host, port, *, max_frame_bytes=65536, transport=None):
        self.transport = transport if transport is not None else TcpTransport(host, port)
        self.protocol = SkzpProtocol()
        self.command_manager = CommandManager()
        self.data = {}
        self._max_frame_bytes = max_frame_bytes
        self._log_context = f"[SKZP Control] {host}:{port} — "
        self._parser = FrameParser(max_frame_bytes, log_context=self._log_context)
        # Blokada obejmuje sprawdzenie połączenia, dane autoryzacji i zapis komendy.
        self._command_lock = asyncio.Lock()
        self._last_command_at: float | None = None
        self._last_ping_at: float | None = None

    @property
    def connected(self):
        return self.transport.connected

    @property
    def available(self):
        return self.connected

    async def connect(self):
        await self.transport.connect()
        self._parser = FrameParser(self._max_frame_bytes, log_context=self._log_context)
        for key in ("DevId", "DevPin", "Token"):
            self.data.pop(key, None)

    async def disconnect(self):
        if self._parser.buffered_bytes:
            _LOGGER.debug(
                "%sIncomplete JSON frame discarded on disconnect (%d bytes).",
                self._log_context,
                self._parser.buffered_bytes,
            )
        await self.transport.disconnect()
        self._parser = FrameParser(self._max_frame_bytes, log_context=self._log_context)

    async def receive(self):
        chunk = await self.transport.read()
        if not chunk:
            raise ConnectionClosedError("TCP connection closed")
        return self._decode_chunk(chunk)

    def _decode_chunk(self, chunk):
        for frame in self._parser.feed(chunk):
            message = self.protocol.decode_message(frame)
            self.data.update(message.fields)
            yield message

    async def send_command(self, parameters):
        parameters = dict(parameters)
        async with self._command_lock:
            if not self.available:
                raise NotConnectedError("Not connected")
            payload = self.protocol.encode_command(parameters, self.data)
            delay = _remaining(self._last_ping_at, self.command_gap)
            if delay > 0:
                await asyncio.sleep(delay)
                if not self.available:
                    raise NotConnectedError("Not connected")
            self._last_command_at = time.monotonic()
            await self.transport.send(payload)

    async def send_ping(self) -> bool:
        """Wysyła Ping między poleceniami; False, gdy jego kolej jeszcze nie nadeszła."""
        if (
            self._command_lock.locked()
            or not self.available
            or _remaining(self._last_command_at, self.command_gap) > 0
        ):
            return False
        payload = self.protocol.encode_command({"CommandToDo": "Ping"}, self.data)
        # Czas zapisany przed wysłaniem: polecenie czekające na blokadę go uwzględni.
        self._last_ping_at = time.monotonic()
        await self.transport.send(payload)
        return True

    async def set_parameter(self, parameter, value):
        """Wysyła parametr z uwzględnieniem aliasów, w jednostkach sterownika."""
        await self.send_command({resolve_parameter_write_key(self.data, parameter): value})

    async def execute_command(self, command):
        await self.send_command({"CommandToDo": command})


def _remaining(since: float | None, gap: float) -> float:
    """Sekundy, które zostały do upływu odstępu od wskazanej chwili."""
    return 0.0 if since is None else since + gap - time.monotonic()
