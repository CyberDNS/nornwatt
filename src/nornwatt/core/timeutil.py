"""Time helpers every layer shares."""

from __future__ import annotations

from datetime import UTC, date, datetime


def as_utc(ts: datetime) -> datetime:
    """*ts* as an aware UTC datetime; a naive one is taken to be UTC already."""
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


def local_midnight_utc(day: date) -> datetime:
    """Start of the local *day* (the server's time zone), in UTC.

    A naive datetime is read as local time, which keeps DST changes right."""
    return datetime(day.year, day.month, day.day).astimezone(UTC)
