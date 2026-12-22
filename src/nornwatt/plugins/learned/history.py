"""The training history of a learned consumption forecast: hourly power from
Home Assistant statistics or from Nornwatt's own history of a device, minus
the meters that have their own forecast, as days the model is fitted on."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from ...core.learning.learned_model import DaySample, aggregate_days
from ...core.models import ForecastPoint
from ...core.regional import site_zone

_log = logging.getLogger(__name__)

HistorySource = Callable[[datetime, datetime], Awaitable[dict[datetime, float]]]
"""Hourly mean power (W) by hour start in ``[start, end)``, from somewhere
other than Home Assistant statistics: Nornwatt's own history of a device."""

RecentSource = Callable[[datetime, datetime], Awaitable[list[tuple[datetime, float]]]]
"""The device's 5-minute rows ``(bucket start, mean W)`` in ``[start, end]``."""

PROVISIONAL_DAYS = 14

# Statistics are requested in these units so power sensors (hourly mean) and
# energy meters (hourly change) both read as watts.
_STAT_UNITS = {"power": "W", "energy": "Wh"}
_STAT_TYPES = ("mean", "min", "max", "change")
# A subtracted meter that last read below this (W) and then reports nothing
# is taken to be switched off, not broken.
_IDLE_W = 5.0


def hourly_watts(rows: list[dict[str, Any]], scale: float = 1.0) -> dict[datetime, float]:
    """Hourly mean power (W) from statistics rows, keyed by hour start.

    A power sensor contributes its hourly ``mean``; an energy meter (a
    statistic with a sum) its hourly ``change``, which in Wh equals the mean
    power over that hour.
    """
    out: dict[datetime, float] = {}
    for row in rows:
        value = row.get("mean")
        if value is None:
            value = row.get("change")
        if value is not None:
            out[row["start"]] = float(value) * scale
    return out


def residual_watts(
    target: dict[datetime, float],
    parts: dict[str, dict[datetime, float]],
) -> tuple[dict[datetime, float], set[datetime]]:
    """``target`` minus every series in *parts*, per hour.

    Returns ``(residual, gap_hours)``.  Before a part's first statistics row
    the part counts as zero (it was not metered yet, its load is part of the
    residual).  After that, an hour without a value is

    * zero when the part's last value before it was idle (below
      ``_IDLE_W``): a device switched off at the breaker often reports
      nothing at all until it is back;
    * a gap otherwise (a meter or recorder outage while the device was
      drawing power): the residual would be wrong, so the caller excludes
      the hour.

    The residual is clamped at zero; consumption cannot be negative, and
    small negative values only come from the meters not being sampled at
    the same instant.
    """
    first = {name: min(series) for name, series in parts.items() if series}
    last: dict[str, float] = {}
    residual: dict[datetime, float] = {}
    gaps: set[datetime] = set()
    for ts in sorted(target):
        value = target[ts]
        gap = False
        for name, series in parts.items():
            if name not in first or ts < first[name]:
                continue
            part = series.get(ts)
            if part is None:
                if last.get(name, 0.0) >= _IDLE_W:
                    gap = True
                continue
            last[name] = part
            value -= part
        if gap:
            gaps.add(ts)
        else:
            residual[ts] = max(0.0, value)
    return residual, gaps


class HistoryMixin:
    """The history side of ``LearnedConsumptionForecast`` (its attributes are
    set there)."""

    _id: str
    _ha: Any
    _history_entity: str | None
    _history_source: HistorySource | None
    _subtract: list[str]
    _to_w: float | None
    _temperature_entity: str | None
    _history: timedelta
    _exclude: list[Any]
    _exclude_when: list[Any]
    _clock: Callable[[], datetime]

    async def _provisional(self, horizon: timedelta) -> list[ForecastPoint]:
        """Before the first fit: the mean of what was measured so far, per
        hour of the day (the overall mean for an hour not seen yet)."""
        assert self._history_source is not None
        now = self._clock()
        try:
            watts = await self._history_source(now - timedelta(days=PROVISIONAL_DAYS), now)
        except Exception as exc:  # noqa: BLE001
            _log.debug("%s: no history for a provisional forecast: %s", self._id, exc)
            return []
        if not watts:
            return []
        by_hour: dict[int, list[float]] = {}
        for ts, w in watts.items():
            by_hour.setdefault(ts.astimezone(site_zone()).hour, []).append(w)
        overall = sum(watts.values()) / len(watts)
        start = now.replace(minute=0, second=0, microsecond=0)
        n_hours = max(1, int(horizon.total_seconds() / 3600)) + 1
        points = []
        for h in range(n_hours):
            ts = start + timedelta(hours=h)
            values = by_hour.get(ts.astimezone(site_zone()).hour)
            mean = sum(values) / len(values) if values else overall
            points.append(ForecastPoint(timestamp=ts, value=max(mean, 0.0) / 1000.0))
        return points

    async def _statistics(self, ids: list[str], start: datetime) -> tuple[dict[str, Any], float]:
        """Hourly statistics of *ids* from *start*, and the factor to watts."""
        if not ids or self._ha is None:
            return {}, 1.0
        if self._to_w is None:
            return await self._ha.get_statistics(
                ids, start=start, period="hour", types=_STAT_TYPES, units=_STAT_UNITS,
            ), 1.0
        return await self._ha.get_statistics(ids, start=start, period="hour"), self._to_w

    async def _target(self, stats: dict[str, Any], scale: float,
                      start: datetime, end: datetime) -> dict[datetime, float]:
        """The hourly training target (W) before anything is subtracted."""
        if self._history_source is not None:
            return dict(await self._history_source(start, end))
        return hourly_watts(stats.get(self._history_entity, []), scale)

    async def fetch_days(self) -> list[DaySample]:
        """Fetch hourly statistics and return the usable ``DaySample`` list."""
        return (await self._fetch_history())[0]

    async def hourly_history(self, start: datetime, end: datetime) -> dict[datetime, float]:
        """Mean power (W) per hour in ``[start, end)`` as the model sees it:
        the history entity minus the subtracted meters.  This is the measured
        past of a consumer that has no meter of its own."""
        first = start.replace(minute=0, second=0, microsecond=0)
        ids = [e for e in (self._history_entity, *self._subtract) if e]
        stats, scale = await self._statistics(ids, first)
        power = await self._target(stats, scale, first, end)
        if self._subtract:
            power, _gaps = residual_watts(
                power, {e: hourly_watts(stats.get(e, []), scale) for e in self._subtract},
            )
        return {ts: w for ts, w in power.items() if first <= ts < end}

    async def _fetch_history(self) -> tuple[list[DaySample], list[DaySample]]:
        """Fetch hourly statistics; return ``(usable days, excluded days)``."""
        now = self._clock()
        ids = [e for e in (self._history_entity, *self._subtract) if e]
        if self._temperature_entity and self._temperature_entity not in ids:
            ids.append(self._temperature_entity)
        ids += [r.entity for r in self._exclude_when if r.entity not in ids]
        stats, scale = await self._statistics(ids, now - self._history)
        power = await self._target(stats, scale, now - self._history, now)
        gaps: set[datetime] = set()
        if self._subtract:
            power, gaps = residual_watts(
                power,
                {e: hourly_watts(stats.get(e, []), scale) for e in self._subtract},
            )
        temp = None
        if self._temperature_entity:
            temp = {
                row["start"]: row["mean"]
                for row in stats.get(self._temperature_entity, [])
                if row.get("mean") is not None
            }
        excluded = gaps | {
            ts for ts in power if any(r.contains(ts) for r in self._exclude)
        }
        for rule in self._exclude_when:
            excluded |= rule.excluded_hours(stats.get(rule.entity, []))
        # The running day is incomplete — never train on it.
        today = now.astimezone(site_zone()).date()
        days = [d for d in aggregate_days(power, temp, excluded) if d.day < today]
        usable = {d.day for d in days}
        # What the excluded days would have contributed — for inspection only.
        excluded_days = [
            d for d in aggregate_days(power, temp)
            if d.day < today and d.day not in usable
        ]
        _log.debug(
            "%s: %d hourly rows, %d excluded hours, %d usable days",
            self._id, len(power), len(excluded), len(days),
        )
        return days, excluded_days
