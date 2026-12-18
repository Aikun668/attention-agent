"""Incremental line reading with offsets persisted in collector_state."""
from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

MAX_LINE_BYTES = 64 * 1024 * 1024
_HEAD_BYTES = 256  # fingerprint: detects a file replaced by another one of any size
_MAX_EPOCH_MS = 10**14  # year ~5100; anything larger is garbage


def iso_to_ms(value: object) -> int | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    except (ValueError, OverflowError):
        return None


def epoch_to_ms(value: object) -> int | None:
    """Seconds or milliseconds since the epoch -> ms. Rejects NaN, infinity and nonsense."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")) or value <= 0:
        return None
    ms = int(value * 1000) if value < 10**11 else int(value)
    return ms if ms < _MAX_EPOCH_MS else None


def _head_hash(path: Path, length: int) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha1(fh.read(length)).hexdigest()[:16]


class LineReader:
    """Yields complete new lines of a file since the last call.

    The byte offset per (source, file) lives in collector_state together with a
    hash of the file's first bytes, so reading resumes after a restart and a file
    that was replaced (shorter, longer or same size) is read again from the start.
    A trailing line without a newline is left for the next call (the writer may
    still be writing it). A line longer than MAX_LINE_BYTES is skipped.
    """

    def __init__(self, conn: sqlite3.Connection, source: str) -> None:
        self._conn = conn
        self._source = source
        self._done: dict[str, int] = {}  # file -> size already fully read (in memory)

    def has_new_data(self, path: Path) -> bool:
        """Cheap check without a database query: False if the file has not grown
        since this reader last read it to the end."""
        try:
            size = path.stat().st_size
        except OSError:
            return False
        return self._done.get(str(path)) != size

    # ---- state

    def _row(self, path: Path) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT offset, head FROM collector_state WHERE source = ? AND file = ?",
            (self._source, str(path))).fetchone()

    def offset(self, path: Path) -> int | None:
        row = self._row(path)
        return row[0] if row else None

    def set_offset(self, path: Path, offset: int) -> None:
        head = None
        if offset:
            try:
                head = _head_hash(path, min(offset, _HEAD_BYTES))
            except OSError:
                pass
        with self._conn:
            self._conn.execute(
                "INSERT INTO collector_state (source, file, offset, head) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(source, file) DO UPDATE SET offset = excluded.offset, "
                "head = excluded.head", (self._source, str(path), offset, head))

    def skip_to_end(self, path: Path) -> None:
        """Mark a file as read up to its current end (used to skip history)."""
        try:
            size = path.stat().st_size
        except OSError:
            return
        self.set_offset(path, size)
        self._done[str(path)] = size

    def skip_all(self, files: list[Path]) -> int:
        """skip_to_end() every file that has unread data. Returns how many were moved."""
        moved = 0
        for path in files:
            if self.has_new_data(path):
                self.skip_to_end(path)
                moved += 1
        return moved

    def _replaced(self, path: Path, start: int) -> bool:
        row = self._row(path)
        stored = row[1] if row else None
        if not stored or not start:
            return False
        try:
            return _head_hash(path, min(start, _HEAD_BYTES)) != stored
        except OSError:
            return False

    # ---- reading

    def read(self, path: Path, markers: tuple[str, ...] = ()) -> Iterator[str]:
        """New complete lines. With `markers`, only lines containing one of them
        are decoded and yielded (cheap prefilter; the offset still advances)."""
        try:
            size = path.stat().st_size
        except OSError:
            return
        start = self.offset(path) or 0
        if size < start or self._replaced(path, start):
            start = 0
        if size == start:
            self._done[str(path)] = size
            return
        encoded = tuple(m.encode("utf-8") for m in markers)
        pos = start
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                while True:
                    raw = fh.readline(MAX_LINE_BYTES)
                    if not raw:
                        break
                    if not raw.endswith(b"\n"):
                        if len(raw) < MAX_LINE_BYTES:
                            break  # partial line still being written
                        pos += len(raw) + self._skip_rest_of_line(fh)  # overlong: drop it
                        continue
                    pos += len(raw)
                    if encoded and not any(m in raw for m in encoded):
                        continue
                    line = raw.decode("utf-8", errors="replace").strip()
                    if line:
                        yield line
        finally:
            if pos != start or start == 0:
                self.set_offset(path, pos)
            if pos == size:
                self._done[str(path)] = size
            else:
                self._done.pop(str(path), None)

    @staticmethod
    def _skip_rest_of_line(fh) -> int:
        skipped = 0
        while True:
            chunk = fh.readline(MAX_LINE_BYTES)
            skipped += len(chunk)
            if not chunk or chunk.endswith(b"\n"):
                return skipped
