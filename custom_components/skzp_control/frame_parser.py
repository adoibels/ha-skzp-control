"""Odczyt ograniczonych rozmiarem ramek JSON ze strumienia TCP."""

import json
import logging
from collections.abc import Iterator
from typing import Any

_LOGGER = logging.getLogger(__name__)

# Limit prób odzyskania ramki z odrzuconych danych.
_MAX_RESCANS = 8


class FrameTooLargeError(ValueError):
    """Odebrane dane przekroczyły limit rozmiaru."""


class FrameParser:
    """Składa obiekty JSON niezależnie od granic pakietów TCP."""

    def __init__(self, max_frame_bytes: int, *, log_context: str = "") -> None:
        if max_frame_bytes < 2:
            raise ValueError("Frame size limit must be at least 2 bytes")
        self._limit = max_frame_bytes
        self._log_context = log_context
        self._buffer = bytearray()
        # Otwarte obiekty i tablice bieżącej ramki.
        self._containers = bytearray()
        self._in_string = False
        self._escaped = False
        # Ostatni znaczący bajt poza tekstem.
        self._previous = 0
        # Czy ramka zaczyna się w danych odrzuconych wcześniej.
        self._recovered = False
        self._rescans = 0

    @property
    def buffered_bytes(self) -> int:
        """Zwraca rozmiar oczekującej, niepełnej ramki."""
        return len(self._buffer)

    def feed(self, chunk: bytes) -> Iterator[dict[str, Any]]:
        """Zwraca poprawne ramki i przerywa odbiór po przekroczeniu limitu."""
        data = bytes(chunk)
        position = 0
        # Do tego miejsca dane pochodzą z odrzuconej ramki.
        rescan_end = 0
        while position < len(data):
            byte = data[position]
            position += 1
            if not self._buffer:
                # Pomijamy separatory i dane przed początkiem obiektu.
                if byte == 123:
                    self._start_frame(byte, recovered=position <= rescan_end)
                continue

            if len(self._buffer) >= self._limit:
                _LOGGER.debug("%sFrame rejected: JSON size limit exceeded (%d bytes).", self._log_context, self._limit)
                raise FrameTooLargeError("Received JSON frame exceeds the size limit")
            if self._is_broken_by(byte):
                # Końca uszkodzonej ramki nie da się ustalić, więc szukamy następnej,
                # także w danych, które już do niej trafiły.
                pending = self._reject_frame()
                rescan_end = len(pending) + max(0, rescan_end - position + 1)
                data = pending + data[position - 1:]
                position = 0
                continue
            self._buffer.append(byte)
            if not self._in_string and byte not in b" \t\r\n":
                self._previous = byte
            if self._in_string:
                if self._escaped:
                    self._escaped = False
                elif byte == 92:
                    self._escaped = True
                elif byte == 34:
                    self._in_string = False
            elif byte == 34:
                self._in_string = True
            elif byte in b"{[":
                self._containers.append(byte)
            elif byte in b"}]":
                self._containers.pop()
                if not self._containers:
                    try:
                        frame = json.loads(self._buffer.decode("utf-8"))
                    except (ValueError, RecursionError):
                        pending = self._reject_frame()
                        rescan_end = len(pending) + max(0, rescan_end - position)
                        data = pending + data[position:]
                        position = 0
                        continue
                    self._buffer.clear()
                    # Obiekt bez FrameType może być tylko fragmentem uszkodzonej ramki.
                    if not self._recovered or "FrameType" in frame:
                        yield frame

    def _start_frame(self, byte: int, *, recovered: bool = False) -> None:
        """Rozpoczyna ramkę od nawiasu otwierającego."""
        self._recovered = recovered
        if not recovered:
            self._rescans = 0
        self._buffer.append(byte)
        self._containers[:] = bytes([byte])
        self._in_string = False
        self._escaped = False
        self._previous = byte

    def _is_broken_by(self, byte: int) -> bool:
        """Sprawdza, czy bajt świadczy o uciętej ramce lub zgubionym cudzysłowie."""
        if self._in_string:
            # JSON nie dopuszcza surowych znaków sterujących w tekście.
            return byte < 32
        if byte == 34:
            return self._previous not in b"{[,:"
        if byte == 123:
            # Po przecinku obiekt może być tylko elementem tablicy.
            if self._previous == 44:
                return self._containers[-1] != 91
            return self._previous not in b"[:"
        if byte in b"}]":
            # Nawias musi zamykać otwarty obiekt lub tablicę tego samego rodzaju.
            return self._containers[-1] != byte - 2
        return False

    def _reject_frame(self) -> bytes:
        """Odrzuca bieżącą ramkę bez ujawniania jej treści w logach.

        Zwraca odebrane już dane od miejsca, w którym może zaczynać się następna.
        """
        _LOGGER.debug(
            "%sFrame rejected: invalid JSON or UTF-8 (%d bytes).",
            self._log_context,
            len(self._buffer),
        )
        start = self._buffer.find(b'{"', 1)
        pending = b""
        if start > 0 and self._rescans < _MAX_RESCANS:
            self._rescans += 1
            pending = bytes(self._buffer[start:])
        self._buffer.clear()
        return pending
