"""Training exclusions of the learners: ``exclude:`` ranges and ``exclude_when:`` rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, NamedTuple

from ...core.regional import site_zone


class ExcludeRange(NamedTuple):
    """Half-open time range ``[start, end)`` to leave out of training
    (also usable as a plain ``(start, end)`` pair)."""

    start: datetime
    end: datetime

    def contains(self, ts: datetime) -> bool:
        return self.start <= ts < self.end


@dataclass(frozen=True)
class ExcludeRule:
    """Per-hour rule on another entity's statistics.

    Exactly one of the conditions applies:

    * ``frozen`` — the entity's min and max were identical for the whole hour
      (a stuck meter reading).
    * ``below`` / ``above`` — the entity's hourly mean crossed a threshold.

    ``min_hours`` requires the condition to hold for that many consecutive
    hours (for ``frozen``: at the same value) before any of them is excluded.
    Use it for sensors that can legitimately sit still for an hour, such as
    a temperature reading.
    """

    entity: str
    frozen: bool = False
    below: float | None = None
    above: float | None = None
    min_hours: int = 1

    def matches(self, row: dict[str, Any]) -> bool:
        if self.frozen:
            lo, hi = row.get("min"), row.get("max")
            return lo is not None and hi is not None and lo == hi
        mean = row.get("mean")
        if mean is None:
            return False
        if self.below is not None and mean < self.below:
            return True
        return self.above is not None and mean > self.above

    def excluded_hours(self, rows: list[dict[str, Any]]) -> set[datetime]:
        """Hour starts in *rows* (hourly statistics) this rule excludes."""
        out: set[datetime] = set()
        run: list[dict[str, Any]] = []

        def flush() -> None:
            if len(run) >= self.min_hours:
                out.update(r["start"] for r in run)
            run.clear()

        for row in sorted(rows, key=lambda r: r["start"]):
            if not self.matches(row):
                flush()
                continue
            if run and (
                row["start"] - run[-1]["start"] != timedelta(hours=1)
                or (self.frozen and row["min"] != run[-1]["min"])
            ):
                flush()
            run.append(row)
        flush()
        return out


def _parse_local(value: Any, tz: tzinfo | None) -> datetime:
    """Parse a config timestamp.  Without *tz* a naive value is local time
    (the site's zone) and a value with an offset keeps it; with *tz* the
    date and time are read in that zone."""
    if isinstance(value, datetime):
        ts = value
    elif isinstance(value, date):
        ts = datetime(value.year, value.month, value.day)
    else:
        ts = datetime.fromisoformat(str(value).strip())
    if tz is not None:
        return ts.replace(tzinfo=tz)
    return ts.replace(tzinfo=site_zone()) if ts.tzinfo is None else ts


def parse_exclude(raw: Any, tz: tzinfo | None = None, *, strict: bool = True) -> list[ExcludeRange]:
    """Parse an ``exclude:`` config list (``{from: …, to: …}`` items).

    *tz*: the zone the times are in (None: the site's time zone).
    *strict*: an entry that cannot be read (no mapping, a missing or
    unreadable time, an end not after its start) raises ``ValueError`` /
    ``KeyError`` / ``TypeError``; with ``strict=False`` it is skipped.
    """
    ranges: list[ExcludeRange] = []
    for item in raw or []:
        try:
            start, end = _parse_local(item["from"], tz), _parse_local(item["to"], tz)
            if end <= start:
                raise ValueError(f"exclude range ends before it starts: {item!r}")
        except (ValueError, KeyError, TypeError):
            if strict:
                raise
            continue
        ranges.append(ExcludeRange(start, end))
    return ranges


def parse_exclude_when(raw: Any) -> list[ExcludeRule]:
    """Parse the ``exclude_when:`` config list."""
    rules: list[ExcludeRule] = []
    for item in raw or []:
        condition = str(item.get("condition", "")).lower()
        below, above = item.get("below"), item.get("above")
        if condition not in ("", "frozen"):
            raise ValueError(f"unknown exclude_when condition: {condition!r}")
        if not (condition == "frozen" or below is not None or above is not None):
            raise ValueError(f"exclude_when rule has no condition: {item!r}")
        rules.append(
            ExcludeRule(
                entity=str(item["entity"]),
                frozen=condition == "frozen",
                below=float(below) if below is not None else None,
                above=float(above) if above is not None else None,
                min_hours=max(1, int(item.get("min_hours", 1))),
            )
        )
    return rules
