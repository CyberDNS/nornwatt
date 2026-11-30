"""Recent log lines kept in memory, for support bundles.

The add-on and the container log to stdout, which Nornwatt cannot read back.
``install()`` adds a handler to the root logger that keeps the last
``MAX_RECORDS`` records (and none older than ``MAX_AGE``) so a support bundle
can include the log lines of the time window a problem happened in.  Nothing
is written to disk.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

MAX_RECORDS = 50_000
MAX_AGE = timedelta(days=3)

_FORMAT = logging.Formatter("%(levelname)-8s  %(name)s  %(message)s")


@dataclass(frozen=True, slots=True)
class LogLine:
    ts: datetime
    level: int
    text: str
    """``LEVEL  logger  message`` with the traceback, if any (no timestamp)."""

    def render(self) -> str:
        return f"{self.ts.isoformat(timespec='milliseconds')}  {self.text}"


class LogBuffer(logging.Handler):
    """Logging handler keeping the most recent records in memory."""

    def __init__(self, max_records: int = MAX_RECORDS, max_age: timedelta = MAX_AGE) -> None:
        # Every level: the bundle chooses which levels to include.
        super().__init__(level=logging.DEBUG)
        self._lines: deque[LogLine] = deque(maxlen=max_records)
        self._max_age = max_age
        self._guard = threading.Lock()
        self.setFormatter(_FORMAT)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = LogLine(
                datetime.fromtimestamp(record.created, UTC),
                record.levelno,
                self.format(record),
            )
        except Exception:  # noqa: BLE001 — never break logging
            self.handleError(record)
            return
        with self._guard:
            self._lines.append(line)
            limit = line.ts - self._max_age
            while self._lines and self._lines[0].ts < limit:
                self._lines.popleft()

    def lines(self, start: datetime, end: datetime, min_level: int = logging.INFO) -> list[LogLine]:
        """Lines in ``[start, end)`` at *min_level* or above, oldest first."""
        with self._guard:
            snapshot = list(self._lines)
        return [ln for ln in snapshot if start <= ln.ts < end and ln.level >= min_level]

    def oldest(self) -> datetime | None:
        with self._guard:
            return self._lines[0].ts if self._lines else None


_buffer: LogBuffer | None = None


def install() -> LogBuffer:
    """The process-wide buffer, attached to the root logger on first call.

    The root logger's level still decides what is logged at all: with the
    default ``INFO`` the buffer has no DEBUG lines."""
    global _buffer
    if _buffer is None:
        _buffer = LogBuffer()
        logging.getLogger().addHandler(_buffer)
    return _buffer


def get() -> LogBuffer | None:
    """The installed buffer, or None (tests, or ``install`` not called)."""
    return _buffer
