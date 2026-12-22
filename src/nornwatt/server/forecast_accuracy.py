"""How well the forecasts the planner used worked (the Learnings page).

The forecasts come from the forecast archive (``core/forecast_archive``),
what happened from the history that is stored anyway: the import price as it
was booked per accounting slot, solar production and the consumption as
``/api/energy`` splits it from the meters, less what the devices Nornwatt
schedules itself (the threshold devices) measured.  Cars count apart
(mobility), batteries are not consumption.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from ..core import regional
from ..core.forecast_archive import compare, day_hours, local_midnight
from .timeline import _HOUR, _RECENT, _floor, _hour_rows, _measured, booked_slots

_log = logging.getLogger(__name__)

MAX_DAYS = 90
"""Longest range the comparison answers."""

_MIN_COVER_H = 0.75  # an hour needs this much of measurements to count


def _threshold_ids(app: Any) -> list[str]:
    return [tc.device_id for tc in getattr(app, "_threshold_constraints", [])]


async def _controlled_kwh(app: Any, begin: datetime, end: datetime) -> dict[datetime, float]:
    """Energy per hour the devices Nornwatt schedules (threshold devices)
    took.  A switch and the device it switches are one load: the one with
    readings, as ``/api/energy`` counts it."""
    specs = getattr(app._cfg, "devices", {}) or {}
    out: dict[datetime, float] = defaultdict(float)
    for device_id in _threshold_ids(app):
        candidates = [device_id, *(d for d, s in specs.items() if getattr(s, "controlled_by", None) == device_id)]
        for cid in candidates:
            try:
                rows, _derived = await _hour_rows(app, cid, begin, end)
            except Exception as exc:  # noqa: BLE001 — a device without history counts nothing
                _log.debug("No history of %s for the forecast comparison: %s", cid, exc)
                continue
            if any(kwh_in for _h, kwh_in, *_ in rows):
                for hour, kwh_in, *_ in rows:
                    out[hour] += kwh_in
                break
    return out


async def _actuals(app: Any, begin: datetime, end: datetime) -> dict[str, dict[datetime, float | None]]:
    """Per metric the real value per complete hour in ``[begin, end)``."""
    price: dict[datetime, list[float]] = defaultdict(lambda: [0.0, 0.0])
    step = timedelta(minutes=getattr(getattr(app, "_savings", None), "_step_minutes", 15) or 15)
    for s in await booked_slots(app, begin, end):
        p = s.get("import_price")
        if p is None:
            continue
        t = s["slot_start"].astimezone(UTC)
        hours = (s.get("hours") or step / _HOUR)
        acc = price[_floor(t, _HOUR)]
        acc[0] += p * hours
        acc[1] += hours

    energy: dict[datetime, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for bucket, hours in await _measured(app, begin, end, _floor(end - _RECENT, _HOUR)):
        hour = _floor(datetime.fromisoformat(bucket["t"]).astimezone(UTC), _HOUR)
        e = energy[hour]
        e["cover"] += hours
        e["solar"] += (bucket.get("solar_kw") or 0.0) * hours
        e["load"] += sum((bucket.get("purposes_kw") or {}).get(p, 0.0)
                         for p in ("household", "heating_cooling")) * hours
    controlled = await _controlled_kwh(app, begin, end)

    out: dict[str, dict[datetime, float | None]] = {"price": {}, "solar": {}, "load": {}}
    for hour, (total, weight) in price.items():
        if weight > 0 and hour < end:
            out["price"][hour] = total / weight
    for hour, e in energy.items():
        if e["cover"] < _MIN_COVER_H or hour + _HOUR > end:
            continue
        scale = 1.0 / e["cover"]
        out["solar"][hour] = e["solar"] * scale
        out["load"][hour] = max(e["load"] * scale - controlled.get(hour, 0.0), 0.0)
    return out


async def build_forecast_accuracy(app: Any, days: int, now: datetime) -> dict[str, Any]:
    """The last *days* local days (today so far included): per hour what
    happened and what was forecast that many days ahead, and how far off it
    was per lead (see ``core.forecast_archive.compare``)."""
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"days must be between 1 and {MAX_DAYS}")
    today = now.astimezone(regional.site_zone()).date()
    first = today - timedelta(days=days - 1)
    begin = local_midnight(first)
    end = _floor(now, _HOUR)  # the hours that are over
    hours = [h for h in day_hours(first, today) if h < end]
    archived = await app._storage.query_forecast_archive(begin, end)
    actual = await _actuals(app, begin, end) if hours else {}
    result = compare(hours, archived, actual)
    return {
        "start": begin.isoformat(),
        "end": end.isoformat(),
        "now": now.isoformat(),
        "days": days,
        "t": [h.isoformat() for h in hours],
        **result,
    }
