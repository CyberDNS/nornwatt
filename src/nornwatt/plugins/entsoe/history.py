"""The ENTSO-E history of a bidding zone, fetched once and shared.

``ZoneMarketHistory`` keeps, per quarter hour on one UTC grid, the day-ahead
price (``price``), the earlier auction (``early``, see ``api.py``), the load
forecast (``load``), the wind and solar forecasts (``wind``, ``solar``) and
the measured solar generation (``solar_actual``).  There is one per token,
bidding zone and API URL (``get_history``); the learned price forecast and the
ENTSO-E tariff read from the same one, so nothing is downloaded twice.

Each user states what it needs with ``require(key, past_days, ahead_days,
series)``; the history keeps the largest need.  The longest past decides where
the grid starts (and what is dropped: everything older than it plus 30 days),
the days ahead how far the prices are fetched.  A series nobody needs is not
fetched.

``update`` fetches what is new: from the last value of a series minus two days
(late corrections, tomorrow's prices) on, in requests of 30 days.  The first
start fetches the whole span; a need further back is fetched backwards from
what is there.  Concurrent updates wait for the one running instead of
fetching the same again.  The history is saved after every update to
``<data_dir>/entsoe/<zone>_<hash of token and URL>.npz``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import numpy as np

from ...core.online_services import ENTSOE, ServiceClient
from ...core.plugin_registry import SharedPool
from .api import (
    API_URL,
    fetch_actual_solar,
    fetch_load_forecast,
    fetch_prices,
    fetch_wind_solar_forecast,
)

_log = logging.getLogger(__name__)

STEP = timedelta(minutes=15)
HOUR = timedelta(hours=1)
#: ``price``: the day-ahead result; ``early``: the earlier auction; ``load``,
#: ``wind``, ``solar``: day-ahead forecasts; ``solar_actual``: measured.
SERIES = ("price", "early", "load", "wind", "solar", "solar_actual")
#: What one request gives (the first series of a group tells how far it got).
_GROUPS: dict[str, tuple[str, ...]] = {
    "price": ("price", "early"),
    "load": ("load",),
    "wind": ("wind", "solar"),
    "solar_actual": ("solar_actual",),
}
_GROUP_OF = {name: group for group, names in _GROUPS.items() for name in names}

_CHUNK = timedelta(days=30)          # per request
_OVERLAP = timedelta(days=2)         # fetched again: late corrections, tomorrow's prices
_KEEP = timedelta(days=30)           # kept beyond the longest need
_FORECAST_AHEAD = timedelta(days=2)  # load, wind and solar forecasts


def per_quarter(prices: dict[datetime, float]) -> dict[datetime, float]:
    """Prices of a coarser market time unit repeated for each of its quarter hours.

    Until 2025-10-01 the day-ahead prices were hourly (some zones half-hourly);
    the history is kept in quarter hours.
    """
    out = dict(prices)
    times = sorted(prices)
    step = STEP
    for i, ts in enumerate(times):
        if i + 1 < len(times):
            gap = times[i + 1] - ts
            if gap <= HOUR:                         # a longer gap is missing data, not a unit
                step = gap
        for k in range(1, int(step / STEP)):
            out.setdefault(ts + k * STEP, prices[ts])
    return out


class MarketSeries:
    """Quarter-hour series on one UTC grid that starts at a full hour."""

    def __init__(self, start: datetime, names: tuple[str, ...]) -> None:
        self.start = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        self.arrays: dict[str, np.ndarray] = {name: np.empty(0) for name in names}

    @property
    def quarters(self) -> int:
        return len(next(iter(self.arrays.values()))) if self.arrays else 0

    @property
    def end(self) -> datetime:
        return self.start + self.quarters * STEP

    def resize(self, end: datetime) -> None:
        """Extend the grid so that it covers the hour of *end* (new slots are empty)."""
        n = (int((end.astimezone(UTC) - self.start) / HOUR) + 1) * 4
        for name, arr in self.arrays.items():
            if n > len(arr):
                self.arrays[name] = np.concatenate([arr, np.full(n - len(arr), np.nan)])

    def extend_back(self, start: datetime) -> None:
        """Move the start of the grid back to *start* (rounded down to a full hour)."""
        start = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        n = int((self.start - start) / STEP)
        if n <= 0:
            return
        self.start = start
        for name, arr in self.arrays.items():
            self.arrays[name] = np.concatenate([np.full(n, np.nan), arr])

    def trim(self, start: datetime) -> None:
        """Drop everything before *start* (rounded down to a full hour)."""
        drop = int((start.astimezone(UTC) - self.start) / HOUR)
        if drop <= 0:
            return
        drop = min(drop, self.quarters // 4)
        self.start += drop * HOUR
        for name, arr in self.arrays.items():
            self.arrays[name] = arr[drop * 4:]

    def put(self, name: str, values: dict[datetime, float]) -> None:
        arr = self.arrays[name]
        for ts, value in values.items():
            i = round((ts - self.start) / STEP)
            if 0 <= i < len(arr):
                arr[i] = value

    def last(self, name: str) -> datetime | None:
        """Start of the last slot that has a value."""
        valid = np.flatnonzero(~np.isnan(self.arrays[name]))
        return self.start + int(valid[-1]) * STEP if len(valid) else None

    def window(self, name: str, start: datetime, end: datetime) -> np.ndarray:
        """The quarter hours *start* … *end* of a series (a copy, NaN outside the grid)."""
        n = max(0, round((end - start) / STEP))
        out = np.full(n, np.nan)
        arr = self.arrays.get(name)
        if arr is None:
            return out
        offset = round((start - self.start) / STEP)
        lo, hi = max(0, offset), min(len(arr), offset + n)
        if hi > lo:
            out[lo - offset : hi - offset] = arr[lo:hi]
        return out

    def save(self, path: Path, meta: dict[str, object]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with tmp.open("wb") as fh:
            np.savez_compressed(
                fh, meta=np.array(json.dumps({"start": self.start.isoformat(), **meta})),
                **{name: arr.astype(np.float32) for name, arr in self.arrays.items()},
            )
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path, names: tuple[str, ...]) -> tuple[MarketSeries, dict] | None:
        """The saved series and their meta data, or None when there are none.

        A series the file does not have is empty (NaN); a file with no price
        series at all counts as none.
        """
        if not path.exists():
            return None
        try:
            with np.load(path) as data:
                if "price" not in data.files:
                    return None
                meta = json.loads(str(data["meta"]))
                out = cls(datetime.fromisoformat(meta["start"]), names)
                n = len(data["price"])
                out.arrays = {name: data[name].astype(float) if name in data.files
                              else np.full(n, np.nan) for name in names}
        except Exception as exc:  # noqa: BLE001 — a broken file is fetched again
            _log.warning("could not read the market history %s: %s", path, exc)
            return None
        return out, meta


@dataclass(frozen=True)
class _Need:
    past: timedelta
    ahead: timedelta
    groups: frozenset[str]


class ZoneMarketHistory:
    """The ENTSO-E history of one bidding zone, shared by everything that reads it."""

    def __init__(
        self,
        token: str,
        eic: str,
        zone: str,
        *,
        data_dir: Path | None = None,
        api_url: str | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token
        self._eic = eic
        self._zone = zone
        self._api_url = api_url or API_URL
        self._http = http or ServiceClient(ENTSOE, timeout=120.0)
        digest = hashlib.sha256(f"{token}\n{self._api_url}".encode()).hexdigest()[:8]
        self._path = data_dir / "entsoe" / f"{zone}_{digest}.npz" if data_dir else None
        self._needs: dict[str, _Need] = {}
        self._data: MarketSeries | None = None
        # Per group: from where on it has been fetched (what lies before is fetched backwards).
        self._filled_from: dict[str, datetime] = {}
        self._loaded = False
        self._lock = asyncio.Lock()
        self._runs = 0                         # updates started
        # Per group: the update that last fetched it, and the needs it fetched for.
        self._done: dict[str, tuple[int, tuple]] = {}

    @property
    def zone(self) -> str:
        return self._zone

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def start(self) -> datetime | None:
        self.load()
        return self._data.start if self._data is not None else None

    # ------------------------------------------------------------------ needs

    def require(
        self, key: str, past_days: float, ahead_days: float,
        series: tuple[str, ...] = SERIES,
    ) -> None:
        """What *key* reads: *series* from *past_days* ago to *ahead_days* ahead."""
        unknown = set(series) - set(SERIES)
        if unknown:
            raise ValueError(f"unknown series {sorted(unknown)}")
        self._needs[key] = _Need(timedelta(days=past_days), timedelta(days=ahead_days),
                                 frozenset(_GROUP_OF[s] for s in series))

    def _past(self, group: str | None = None) -> timedelta | None:
        spans = [n.past for n in self._needs.values() if group is None or group in n.groups]
        return max(spans) if spans else None

    def _ahead(self, group: str) -> timedelta:
        return max((n.ahead for n in self._needs.values() if group in n.groups), default=_OVERLAP)

    # ------------------------------------------------------------------ reading

    def window(self, name: str, start: datetime, end: datetime) -> np.ndarray:
        """Quarter hours *start* … *end* of series *name*; NaN where nothing is known."""
        self.load()
        if self._data is None:
            return np.full(max(0, round((end - start) / STEP)), np.nan)
        return self._data.window(name, start, end)

    def last(self, name: str) -> datetime | None:
        """Start of the last quarter hour of series *name* that has a value."""
        self.load()
        return self._data.last(name) if self._data is not None else None

    # ------------------------------------------------------------------ updating

    async def update(self, now: datetime, only: tuple[str, ...] | None = None) -> None:
        """Fetch what is new of the series someone needs (of *only* these, if given).

        A call while another update runs waits for it, and does not fetch
        again what that one (or one started since) fetched for the same needs.
        """
        groups = frozenset(n for need in self._needs.values() for n in need.groups)
        if only is not None:
            groups &= frozenset(_GROUP_OF[s] for s in only)
        if not groups:
            return
        # Updates from this number on are new enough: the running one, or the next.
        fresh = self._runs if self._lock.locked() else self._runs + 1
        async with self._lock:
            todo = [g for g in _GROUPS if g in groups
                    and not (g in self._done and self._done[g][0] >= fresh
                             and self._done[g][1] == self._group_key(g))]
            if not todo:
                return
            self._runs += 1
            run = self._runs
            now = now.astimezone(UTC)
            self.load()
            self._prepare(now)
            try:
                for group in todo:
                    key = self._group_key(group)
                    await self._fill(group, now)
                    self._done[group] = (run, key)
            finally:
                await asyncio.to_thread(self._save)

    def _group_key(self, group: str) -> tuple:
        """What decides how a group is fetched."""
        return (self._past(group), self._past(), self._ahead(group))

    def _prepare(self, now: datetime) -> None:
        """Grid from the longest need back to the furthest need ahead."""
        past = self._past() or timedelta(0)
        start = (now - past).replace(hour=0, minute=0, second=0, microsecond=0)
        data = self._data
        if data is None:
            data = self._data = MarketSeries(start, SERIES)
        elif start < data.start:
            data.extend_back(start)
        ahead = max(self._ahead(g) for g in _GROUPS)
        data.resize(now + ahead + timedelta(days=1))
        data.trim(now - past - _KEEP)

    def _group_start(self, group: str, now: datetime) -> datetime:
        """Where *group* has to begin: the grid start for the longest need, else its own."""
        data = self._data
        assert data is not None
        past = self._past(group) or timedelta(0)
        if past >= (self._past() or timedelta(0)):
            return data.start
        return max(data.start, (now - past).replace(hour=0, minute=0, second=0, microsecond=0))

    async def _fill(self, group: str, now: datetime) -> None:
        data = self._data
        assert data is not None
        first = self._group_start(group, now)
        last = data.last(_GROUPS[group][0])
        if last is None:
            self._filled_from[group] = first
        else:
            filled = max(self._filled_from.get(group, data.start), data.start)
            while filled - first >= HOUR:             # a need further back than what is there
                lo = max(first, filled - _CHUNK)
                await self._fetch(group, lo, filled)
                filled = self._filled_from[group] = lo
            self._filled_from.setdefault(group, filled)
        end = (now + self._ahead(group) if group == "price"
               else now if group == "solar_actual" else now + _FORECAST_AHEAD)
        start = max(first, last - _OVERLAP) if last is not None else first
        while start < end:
            stop = min(start + _CHUNK, end)
            await self._fetch(group, start, stop)
            start = stop

    async def _fetch(self, group: str, start: datetime, end: datetime) -> None:
        data = self._data
        assert data is not None
        args = (self._http, self._token, self._eic, start, end)
        if group == "price":
            prices, early = await fetch_prices(*args, api_url=self._api_url)
            data.put("price", per_quarter(prices))
            data.put("early", per_quarter(early))
        elif group == "load":
            data.put("load", await fetch_load_forecast(*args, api_url=self._api_url))
        elif group == "wind":
            wind, solar = await fetch_wind_solar_forecast(*args, api_url=self._api_url)
            data.put("wind", wind)
            # Solar is left out at night: zero wherever the same answer has wind.
            data.put("solar", {t: solar.get(t, 0.0) for t in wind})
        else:
            data.put("solar_actual", await fetch_actual_solar(*args, api_url=self._api_url))

    # ------------------------------------------------------------------ persistence

    def load(self) -> None:
        """Once: read the saved history."""
        if self._loaded:
            return
        self._loaded = True
        if self._path is None:
            return
        loaded = MarketSeries.load(self._path, SERIES)
        if loaded is None:
            return
        self._data, meta = loaded
        if meta.get("eic") not in (None, self._eic):
            self._data = None
            return
        self._filled_from = {g: datetime.fromisoformat(t)
                             for g, t in (meta.get("filled_from") or {}).items() if g in _GROUPS}

    def seed_from(self, path: Path) -> bool:
        """Fill an empty history from the series in an older file of the same zone.

        For the learned price forecast's history from before the series were
        shared, so they are not downloaded again.  True when it was used.
        """
        self.load()
        if self._data is not None or (self._path is not None and self._path.exists()):
            return False
        loaded = MarketSeries.load(path, SERIES)
        if loaded is None:
            return False
        data, meta = loaded
        if meta.get("zone") not in (None, self._zone):
            return False
        self._data = data
        self._filled_from = {g: data.start for g in _GROUPS if data.last(_GROUPS[g][0])}
        self._save()
        _log.info("ENTSO-E history of %s taken over from %s", self._zone, path.name)
        return True

    def _save(self) -> None:
        if self._path is None or self._data is None:
            return
        try:
            self._data.save(self._path, {
                "zone": self._zone, "eic": self._eic,
                "filled_from": {g: t.isoformat() for g, t in self._filled_from.items()},
            })
        except OSError as exc:
            _log.warning("could not save the market history %s: %s", self._path, exc)

    async def close(self) -> None:
        await self._http.aclose()


_histories: SharedPool[tuple[str, str, str, str], ZoneMarketHistory] = SharedPool(
    stop=lambda h: h.close())


def get_history(
    token: str, eic: str, zone: str, data_dir: Path | None, api_url: str | None = None,
) -> ZoneMarketHistory:
    """The shared history of a bidding zone for this token and API URL."""
    key = (token, eic, api_url or API_URL, str(data_dir))
    return _histories.get(key, lambda: ZoneMarketHistory(
        token, eic, zone, data_dir=data_dir, api_url=api_url))
