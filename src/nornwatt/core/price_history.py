"""The published prices of each tariff over the last days.

A tariff's source only holds today and tomorrow.  To estimate the days after
them from the mean of the last week (see ``weekly_mean_estimates``), the
published prices are remembered here, per tariff, and kept on disk between
restarts.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta, tzinfo
from itertools import pairwise
from pathlib import Path

from .models import TariffPoint

_log = logging.getLogger(__name__)

KEEP = timedelta(days=10)
_SAVE_EVERY = timedelta(minutes=10)
#: Days averaged, and the fewest of them needed.
WEEK_DAYS, MIN_DAYS = 7, 4


class TariffPriceHistory:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._prices: dict[str, dict[datetime, float]] = {}
        self._dirty = False
        self._saved_at: datetime | None = None
        self._load()

    def record(self, tariff_id: str, schedule: list[TariffPoint], now: datetime | None = None) -> None:
        """Remember the published prices of *schedule*; a schedule without prices is ignored."""
        if not any(p.price_eur_per_kwh > 0.001 for p in schedule):
            return
        now = now or datetime.now(UTC)
        known = self._prices.setdefault(tariff_id, {})
        for p in schedule:
            ts = p.timestamp.astimezone(UTC)
            if known.get(ts) != p.price_eur_per_kwh:
                known[ts] = float(p.price_eur_per_kwh)
                self._dirty = True
        for ts in [ts for ts in known if ts < now - KEEP]:
            del known[ts]
            self._dirty = True
        if self._dirty and (self._saved_at is None or now - self._saved_at >= _SAVE_EVERY):
            self._save(now)

    def prices(self, tariff_id: str) -> dict[datetime, float]:
        return self._prices.get(tariff_id, {})

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text())
            self._prices = {
                tariff_id: {datetime.fromisoformat(ts): float(v) for ts, v in points.items()}
                for tariff_id, points in raw.items()
            }
        except Exception as exc:  # noqa: BLE001 — it fills again within a week
            _log.warning("could not read the price history %s: %s", self._path, exc)
            self._prices = {}

    def _save(self, now: datetime) -> None:
        self._saved_at, self._dirty = now, False
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(self._path.name + ".tmp")
            tmp.write_text(json.dumps({
                tariff_id: {ts.isoformat(): v for ts, v in sorted(points.items())}
                for tariff_id, points in self._prices.items()
            }))
            tmp.replace(self._path)
        except OSError as exc:
            _log.warning("could not save the price history %s: %s", self._path, exc)


def weekly_mean_estimates(
    schedule: list[TariffPoint],
    history: dict[datetime, float],
    until: datetime,
    tz: tzinfo,
) -> tuple[list[TariffPoint], set[datetime]] | None:
    """Extend *schedule* to *until* with the mean of the last week per time of day.

    The last ``WEEK_DAYS`` complete local days of *history* and *schedule*
    are averaged (as they were, not flattened).  In the backtest of #205 this
    was better than repeating the last day on every day ahead: 30 % against
    36 % error on the second day, and a plan on it got 92 % instead of 85 %
    of the possible spread.  None with fewer than ``MIN_DAYS`` such days; the
    caller then repeats the last day.
    """
    pts = sorted(schedule, key=lambda p: p.timestamp)
    diffs = [b.timestamp - a.timestamp for a, b in pairwise(pts) if b.timestamp > a.timestamp]
    if not diffs:
        return None
    step = min(diffs)
    known = dict(history)
    known.update({p.timestamp.astimezone(UTC): float(p.price_eur_per_kwh) for p in pts})

    def tod_s(ts: datetime) -> int:
        lt = ts.astimezone(tz)
        return lt.hour * 3600 + lt.minute * 60 + lt.second

    by_day: dict[date, dict[int, float]] = defaultdict(dict)
    for ts, price in known.items():
        if (ts - pts[0].timestamp) % step == timedelta(0):       # the schedule's own slots
            by_day[ts.astimezone(tz).date()][tod_s(ts)] = price
    fullest = max(len(v) for v in by_day.values())
    days = sorted(d for d, v in by_day.items() if len(v) >= 0.9 * fullest)[-WEEK_DAYS:]
    if len(days) < MIN_DAYS:
        return None
    sums: dict[int, list[float]] = defaultdict(list)
    for d in days:
        for tod, price in by_day[d].items():
            sums[tod].append(price)
    mean_by_tod = sorted((tod, sum(v) / len(v)) for tod, v in sums.items())

    def estimate(ts: datetime) -> float:
        sec = tod_s(ts)
        return min(mean_by_tod, key=lambda it: min(abs(it[0] - sec), 86400 - abs(it[0] - sec)))[1]

    out = list(pts)
    estimated: set[datetime] = set()
    cursor = pts[-1].timestamp + step
    while cursor <= until:
        out.append(TariffPoint(timestamp=cursor, price_eur_per_kwh=estimate(cursor)))
        estimated.add(cursor)
        cursor += step
    return (out, estimated) if estimated else None
