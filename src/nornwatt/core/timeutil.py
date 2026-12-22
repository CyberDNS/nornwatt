"""Time helpers every layer shares."""

from __future__ import annotations

from datetime import UTC, date, datetime, tzinfo


def as_utc(ts: datetime) -> datetime:
    """*ts* as an aware UTC datetime; a naive one is taken to be UTC already."""
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


def local_midnight_utc(day: date, zone: tzinfo | None = None) -> datetime:
    """Start of the local *day* in *zone* (None: the site's time zone,
    ``core/regional``), in UTC."""
    if zone is None:
        from .regional import site_zone

        zone = site_zone()
    return datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(UTC)
