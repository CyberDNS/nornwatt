"""The history a price model is learned from.

``ZoneHistory`` holds everything on one UTC grid that starts at ``start``:
prices (the day-ahead result and the earlier auction) and ENTSO-E's load, wind and
solar forecasts per quarter hour, copied from the zone's shared
``entsoe.history.ZoneMarketHistory``, and the
weather features per hour (one array per forecast age, plus the current
forecast and when it was fetched, so that a restart estimates from it at
once).  Only the weather is kept on disk here; the
series are the shared history's.  ``DayIndex`` turns the grid into the day
matrices the model works on (one row per market day, 96 columns by local time
of day).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path

import numpy as np

from ...core.learning.price_model import SLOTS
from ..entsoe.history import MarketSeries

_log = logging.getLogger(__name__)

STEP = timedelta(minutes=15)
HOUR = timedelta(hours=1)
#: ``price``: the day-ahead result; ``early``: the earlier auction ENTSO-E lists for some
#: zones, also for days without a result yet (see ``plugins/entsoe/api.py``).
SERIES = ("price", "early", "load", "wind", "solar")
#: Slots of a day that may be missing and are interpolated (the hour skipped in spring).
_MAX_GAP = 4


class ZoneHistory:
    def __init__(self, start: datetime, n_features: int, leads: tuple[int, ...]) -> None:
        self._series = MarketSeries(start, SERIES)
        self.start = self._series.start
        self.n_features = n_features
        self.leads = tuple(leads)
        self.weather: dict[int, np.ndarray] = {n: np.empty((0, n_features)) for n in leads}
        self.live = np.empty((0, n_features))
        #: When the current forecast (``live``) was fetched; None: there is none.
        self.live_at: datetime | None = None

    @property
    def series(self) -> dict[str, np.ndarray]:
        return self._series.arrays

    # ------------------------------------------------------------------ grid

    @property
    def hours(self) -> int:
        return len(self.live)

    @property
    def end(self) -> datetime:
        return self.start + self.hours * HOUR

    def resize(self, end: datetime) -> None:
        """Extend the grid so that it covers *end* (new slots are empty)."""
        hours = int((end.astimezone(UTC) - self.start) / HOUR) + 1
        if hours <= self.hours:
            return
        self._series.resize(end)
        pad = np.full((hours - self.hours, self.n_features), np.nan)
        for n, arr in self.weather.items():
            self.weather[n] = np.concatenate([arr, pad])
        self.live = np.concatenate([self.live, pad])

    def trim(self, start: datetime) -> None:
        """Drop everything before *start* (rounded down to a full hour)."""
        drop = int((start.astimezone(UTC) - self.start) / HOUR)
        if drop <= 0:
            return
        drop = min(drop, self.hours)
        self._series.trim(self.start + drop * HOUR)
        self.start = self._series.start
        for n, arr in self.weather.items():
            self.weather[n] = arr[drop:]
        self.live = self.live[drop:]

    # ------------------------------------------------------------------ data

    def put(self, name: str, values: dict[datetime, float]) -> None:
        self._series.put(name, values)

    def put_weather(
        self, lead: int | None, first_hour: datetime, values: np.ndarray,
        at: datetime | None = None,
    ) -> None:
        """Weather features per hour from *first_hour* on; *lead* None is the current
        forecast, fetched at *at*."""
        target = self.live if lead is None else self.weather[lead]
        if lead is None:
            target[:] = np.nan
            self.live_at = at
        offset = int((first_hour - self.start) / HOUR)
        lo, hi = max(offset, 0), min(offset + len(values), len(target))
        if hi > lo:
            block = values[lo - offset : hi - offset]
            keep = ~np.isnan(block).any(axis=1)
            target[lo:hi][keep] = block[keep]

    def last(self, name: str) -> datetime | None:
        """Start of the last slot that has a value."""
        return self._series.last(name)

    def last_weather(self) -> datetime | None:
        """The last hour every forecast age has."""
        last: list[int] = []
        for arr in self.weather.values():
            valid = np.flatnonzero(~np.isnan(arr).any(axis=1))
            if not len(valid):
                return None
            last.append(int(valid[-1]))
        return self.start + min(last) * HOUR if last else None

    def reference_weather(self) -> np.ndarray:
        """The freshest forecast of every hour: the current one, else the one of the day before."""
        ref = self.weather[min(self.leads)].copy()
        fresh = ~np.isnan(self.live).any(axis=1)
        ref[fresh] = self.live[fresh]
        return ref

    # ----------------------------------------------------------- persistence

    def set_series(self, arrays: dict[str, np.ndarray]) -> None:
        """Replace the market series (quarter-hour arrays by name) as read
        from a saved file."""
        self._series.arrays = arrays

    def save(self, path: Path) -> None:
        """Save the weather, the current forecast too (the series are the shared
        market history's)."""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            meta = {"start": self.start.isoformat(), "n_features": self.n_features,
                    "leads": list(self.leads)}
            with tmp.open("wb") as fh:
                np.savez_compressed(
                    fh, meta=np.array(json.dumps(meta)),
                    **{f"weather_{n}": arr.astype(np.float32) for n, arr in self.weather.items()},
                    **({"live": self.live.astype(np.float32),
                        "live_at": np.array(self.live_at.isoformat())}
                       if self.live_at is not None else {}),
                )
            tmp.replace(path)
        except OSError as exc:
            _log.warning("could not save the price history %s: %s", path, exc)

    @classmethod
    def load(cls, path: Path, n_features: int, leads: tuple[int, ...]) -> ZoneHistory | None:
        """The saved history, or None when there is none or it was made for other inputs.

        Files from before the series were shared also hold them; they are read
        too.  Otherwise the series are empty until copied from the market history.
        """
        if not path.exists():
            return None
        try:
            with np.load(path) as data:
                meta = json.loads(str(data["meta"]))
                if meta["n_features"] != n_features or tuple(meta["leads"]) != tuple(leads):
                    return None
                hist = cls(datetime.fromisoformat(meta["start"]), n_features, leads)
                hist.weather = {n: data[f"weather_{n}"].astype(float) for n in leads}
                hours = len(hist.weather[leads[0]]) if leads else 0
                hist.set_series({
                    name: data[name].astype(float) if name in data.files
                    else np.full(hours * 4, np.nan) for name in SERIES})
                hist.live = np.full((hours, n_features), np.nan)
                # Files from before the current forecast was saved have none.
                if "live" in data.files and "live_at" in data.files:
                    live = data["live"].astype(float)
                    if live.shape == hist.live.shape:
                        hist.live = live
                        hist.live_at = datetime.fromisoformat(str(data["live_at"]))
        except Exception as exc:  # noqa: BLE001 — a broken file is fetched again
            _log.warning("could not read the price history %s: %s", path, exc)
            return None
        return hist


class DayIndex:
    """Maps the quarter hours of a ``ZoneHistory`` to market days and times of day."""

    def __init__(self, start: datetime, hours: int, tz: tzinfo) -> None:
        self.start = start
        self._n = hours * 4
        local = [(start + i * STEP).astimezone(tz) for i in range(self._n)]
        first = local[0].date() if local else date.min
        self._day = np.array([(t.date() - first).days for t in local], dtype=int)
        self._tod = np.array([t.hour * 4 + t.minute // 15 for t in local], dtype=int)
        n_days = int(self._day[-1]) + 1 if local else 0
        self.days = [first + timedelta(days=i) for i in range(n_days)]

    def matrix(self, values: np.ndarray) -> np.ndarray:
        """Quarter-hour values as ``[days, SLOTS]``; a day's small gaps are interpolated."""
        total = np.zeros((len(self.days), SLOTS))
        count = np.zeros((len(self.days), SLOTS))
        ok = ~np.isnan(values)
        np.add.at(total, (self._day[ok], self._tod[ok]), values[ok])
        np.add.at(count, (self._day[ok], self._tod[ok]), 1.0)
        out = np.where(count > 0, total / np.maximum(count, 1.0), np.nan)
        slots = np.arange(SLOTS)
        for row in out:
            gap = np.isnan(row)
            if 0 < gap.sum() <= _MAX_GAP:
                row[gap] = np.interp(slots[gap], slots[~gap], row[~gap])
        return out

    def weather_matrix(self, hourly: np.ndarray) -> np.ndarray:
        """Hourly features as ``[days, SLOTS, features]``, interpolated to quarter hours."""
        hours = np.arange(len(hourly)) * 4
        quarters = np.arange(self._n)
        missing = np.repeat(np.isnan(hourly).any(axis=1), 4)
        out = np.empty((len(self.days), SLOTS, hourly.shape[1]))
        for f in range(hourly.shape[1]):
            col = hourly[:, f]
            ok = ~np.isnan(col)
            fine = np.interp(quarters, hours[ok], col[ok]) if ok.any() else np.full(self._n, np.nan)
            fine[missing] = np.nan
            out[:, :, f] = self.matrix(fine)
        return out

    def slots(self, day: int) -> list[tuple[datetime, int]]:
        """The quarter hours of day number *day*: ``(start, time-of-day column)``."""
        return [(self.start + int(i) * STEP, int(self._tod[i]))
                for i in np.flatnonzero(self._day == day)]
