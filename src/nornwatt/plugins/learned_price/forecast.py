"""LearnedPriceForecast — the spot price of the days after the published ones.

Keeps a history of the bidding zone (ENTSO-E prices and load, wind and solar
forecasts; Open-Meteo weather forecasts of several ages), refits the model of
``core/price_model.py`` every ``refit_interval_h`` and estimates the next
``max_lead`` days after the last published one from the current weather
forecast.

All network and fitting work runs in a background task: asking for the
forecast never waits for it and returns what is there (nothing until the
first prices are in, which takes a few minutes on the first start because
ENTSO-E's history is fetched month by month).

Where ENTSO-E already lists the prices of an earlier auction for a day
without a day-ahead result (DE-LU: on working days for the next day, on
Fridays for Saturday to Monday), those are the estimate for that day: over
126 days of 2026 they were off by 9 % of the mean price, 13 % for the Sundays
and Mondays known since Friday, where the model is off by 20 % and more.

Without a model (too little history, no weather, a zone without weather
points) the estimate is the mean of the last week's prices per time of day.

Accuracy
--------
The first estimate made for a day at each lead is kept; once the day's prices
are published it is scored against them (mean error per quarter hour), next
to what repeating the last published day at half its swing would have given.
``diagnostics()`` reports the mean of these scores per lead.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from ...core.models import ForecastPoint, ForecastQuantity
from ...core.price_model import (
    BAND,
    MIN_LEVEL,
    MONTH,
    WEEK,
    PowerModel,
    PriceModel,
    day_features,
    weekly_mean,
)
from ..entsoe.api import (
    API_URL,
    MARKET_TZ,
    fetch_load_forecast,
    fetch_prices,
    fetch_wind_solar_forecast,
)
from .data import HOUR, DayIndex, ZoneHistory
from .weather import ZoneWeather
from .zones import ZoneSpec

_log = logging.getLogger(__name__)

_REFRESH = timedelta(minutes=30)
_RETRY = timedelta(minutes=10)
_CHUNK = timedelta(days=30)          # per ENTSO-E and Open-Meteo request
_OVERLAP = timedelta(days=2)         # fetched again: late corrections, tomorrow's prices
_SCORED_DAYS = 400                   # scores kept
_ACCURACY_DAYS = 90                  # … and averaged for the accuracy per lead
_RECENT_DAYS = 14                    # days whose estimates are kept for the chart
_REPEAT_WEIGHT = 0.5                 # the server's ESTIMATED_PRICE_WEIGHT


@dataclass(frozen=True)
class SpotEstimate:
    """An estimated spot price (EUR/kWh) with the band most errors stay in."""

    timestamp: datetime
    price: float
    low: float | None = None
    high: float | None = None
    lead: int = 1
    source: str = "model"                    # "auction" | "model" | "weekly_mean"


@dataclass
class SpotCurve:
    """Published spot prices of the last days and the estimates after them (EUR/kWh)."""

    published: dict[datetime, float]
    estimates: list[SpotEstimate]
    source: str                              # "model" (auction or model) | "weekly_mean"
    last_published_day: date
    built_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def _per_quarter(prices: dict[datetime, float]) -> dict[datetime, float]:
    """Prices of a coarser market time unit repeated for each of its quarter hours.

    Until 2025-10-01 the day-ahead prices were hourly (some zones half-hourly);
    the model works on quarter hours and only learns from days that have all 96.
    """
    quarter = timedelta(minutes=15)
    out = dict(prices)
    times = sorted(prices)
    step = quarter
    for i, ts in enumerate(times):
        if i + 1 < len(times):
            gap = times[i + 1] - ts
            if gap <= timedelta(hours=1):           # a longer gap is missing data, not a unit
                step = gap
        for k in range(1, int(step / quarter)):
            out.setdefault(ts + k * quarter, prices[ts])
    return out


class LearnedPriceForecast:
    """``ForecastProvider`` for the spot price beyond the published days."""

    def __init__(
        self,
        forecast_id: str,
        *,
        zone: str,
        eic: str,
        token: str,
        spec: ZoneSpec | None,
        weather: ZoneWeather | None = None,
        history_days: int = 730,
        max_lead: int = 4,
        refit_interval_h: float = 24.0,
        min_days: int = 60,
        data_dir: Path | None = None,
        api_url: str | None = None,
        http: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._id = forecast_id
        self._zone = zone
        self._eic = eic
        self._token = token
        self._spec = spec
        self._weather = weather if spec is not None else None
        self._history_span = timedelta(days=history_days)
        self._max_lead = max_lead
        self._refit_interval = timedelta(hours=refit_interval_h)
        self._min_days = min_days
        self._api_url = api_url or API_URL
        self._http = http or httpx.AsyncClient(timeout=120.0)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._history_path = data_dir / f"{forecast_id}_history.npz" if data_dir else None
        self._model_path = data_dir / f"{forecast_id}.json" if data_dir else None
        self._accuracy_path = data_dir / f"{forecast_id}_accuracy.json" if data_dir else None
        # Weather forecasts as old as the ones each lead gets, plus a fresh one
        # (a day old) the published days are seen with.
        self._leads = tuple(range(1, max_lead + 2))
        self._n_features = (len(spec.wind_points) + len(spec.solar_points) + 1) if spec else 1

        self._history: ZoneHistory | None = None
        self._power: PowerModel | None = None
        self._model: PriceModel | None = None
        self._origin: date | None = None
        self._curve: SpotCurve | None = None
        self._loaded = False
        self._task: asyncio.Task[None] | None = None
        self._next_refresh: datetime | None = None
        self._last_error: str | None = None
        self._force_fit = False
        # Accuracy: estimates waiting for their day's prices (day → lead → {source, price}),
        # the scores of the days that got them, and the last days' estimates for the chart.
        self._rows: dict[tuple[date, int], tuple[np.ndarray, str]] = {}
        self._issued: dict[str, dict[str, dict[str, Any]]] = {}
        self._scores: list[dict[str, Any]] = []
        self._recent: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ API

    @property
    def quantity(self) -> ForecastQuantity:
        return ForecastQuantity.SPOT_PRICE

    @property
    def forecast_id(self) -> str:
        return self._id

    @property
    def zone(self) -> str:
        return self._zone

    @property
    def model(self) -> PriceModel | None:
        return self._model

    @property
    def last_error(self) -> str | None:
        return self._last_error

    async def get_forecast(self, horizon: timedelta) -> list[ForecastPoint]:
        """Estimated spot prices (EUR/kWh) from now to now + *horizon*."""
        curve = await self.spot_curve()
        if curve is None:
            return []
        now = self._clock()
        return [ForecastPoint(timestamp=e.timestamp, value=e.price) for e in curve.estimates
                if now - timedelta(minutes=15) < e.timestamp <= now + horizon]

    async def spot_curve(self) -> SpotCurve | None:
        """What is known now; starts a refresh in the background when it is due."""
        now = self._clock()
        self._ensure_loaded(now)
        due = self._next_refresh is None or now >= self._next_refresh
        if due and (self._task is None or self._task.done()):
            self._task = asyncio.create_task(self._guarded_refresh(), name=f"refresh-{self._id}")
        return self._curve

    async def refresh(self) -> None:
        """Fetch what is new, refit when due, rebuild the estimates."""
        now = self._clock()
        self._ensure_loaded(now)
        hist = self._history
        if hist is None:
            start = (now - self._history_span).replace(hour=0, minute=0, second=0, microsecond=0)
            hist = self._history = ZoneHistory(start, self._n_features, self._leads)
        hist.resize(now + timedelta(days=self._max_lead + 3))
        hist.trim(now - self._history_span - timedelta(days=30))

        end = now + timedelta(days=2)
        # The earlier auction reaches further ahead than the day-ahead result.
        await self._fill("price", now + timedelta(days=self._max_lead + 2), self._put_prices)
        self._curve = self._build_curve(now)          # the weekly mean works from here on
        await self._fill("load", end, self._put_load)
        await self._fill("wind", end, self._put_wind_solar)
        if self._weather is not None:
            await self._fill_weather(now)
            first, live = await self._weather.forecast(days=self._max_lead + 3, past_days=2)
            hist.put_weather(None, first, live)
        if self._history_path is not None:
            await asyncio.to_thread(hist.save, self._history_path)

        fitted_at = (datetime.fromisoformat(self._model.fitted_at)
                     if self._model and self._model.fitted_at else None)
        stale = fitted_at is None or now - fitted_at >= self._refit_interval
        if self._spec is not None and (stale or self._force_fit):
            self._force_fit = False
            await asyncio.to_thread(self._fit, now)
        self._curve = self._build_curve(now)
        self._track(now)

    async def refit(self) -> PriceModel | None:
        """Fetch what is new and fit now; None when no model could be fitted."""
        if self._task is not None and not self._task.done():
            await self._task
        before = self._model.fitted_at if self._model else None
        self._force_fit = True
        await self.refresh()
        self._next_refresh = self._clock() + _REFRESH
        model = self._model
        return model if model is not None and model.fitted_at != before else None

    async def diagnostics(
        self, horizon: timedelta = timedelta(hours=48), *, detail: bool = True,
    ) -> dict[str, Any]:
        """Status, the model, the measured accuracy per lead and (with *detail*)
        the estimates, the scores per day and the last days' estimates.  Prices in EUR/MWh."""
        curve = await self.spot_curve()
        model = self._model
        out: dict[str, Any] = {
            "id": self._id, "kind": "price", "category": "price", "label": "Spot price forecast",
            "device_id": None, "zone": self._zone,
            # fitted: the model estimates; learning: its history is still being fetched or too
            # short (the earlier auction and the mean of the last week estimate meanwhile);
            # weekly_mean: a zone without the model.
            "status": ("no_data" if curve is None else "fitted" if model is not None
                       else "learning" if self._spec is not None else "weekly_mean"),
            "has_weather_model": self._spec is not None,
            "refitting": self._task is not None and not self._task.done(),
            "refit_interval_h": self._refit_interval.total_seconds() / 3600.0,
            "last_error": self._last_error,
            "last_published_day": curve.last_published_day.isoformat() if curve else None,
            "model": None if model is None else {
                "fitted_at": model.fitted_at, "first_day": model.first_day,
                "last_day": model.last_day,
                "leads": [{"lead": h, "mae": round(lm.mae, 2), "n_days": lm.n_days}
                          for h, lm in sorted(model.leads.items())],
            },
            "accuracy": self._accuracy(),
        }
        if not detail:
            return out
        out["forecast"] = {
            "source": curve.source if curve else None,
            "published": [{"t": t.isoformat(), "price": round(v * 1000.0, 2)}
                          for t, v in sorted(curve.published.items())] if curve else [],
            "estimates": [
                {"t": e.timestamp.isoformat(), "lead": e.lead, "source": e.source,
                 "price": round(e.price * 1000.0, 2),
                 "low": None if e.low is None else round(e.low * 1000.0, 2),
                 "high": None if e.high is None else round(e.high * 1000.0, 2)}
                for e in curve.estimates] if curve else [],
        }
        out["days"] = self._scores[-_ACCURACY_DAYS:]
        out["recent"] = [{"date": day, **rows} for day, rows in sorted(self._recent.items())]
        return out

    # ------------------------------------------------------------- fetching

    async def _fill(self, name: str, end: datetime, put: Callable[..., Any]) -> None:
        hist = self._history
        assert hist is not None
        last = hist.last(name)
        start = max(hist.start, last - _OVERLAP) if last is not None else hist.start
        while start < end:
            stop = min(start + _CHUNK, end)
            await put(start, stop)
            start = stop

    async def _put_prices(self, start: datetime, end: datetime) -> None:
        prices, early = await fetch_prices(self._http, self._token, self._eic, start, end,
                                           api_url=self._api_url)
        self._history.put("price", _per_quarter(prices))  # type: ignore[union-attr]
        self._history.put("early", _per_quarter(early))  # type: ignore[union-attr]

    async def _put_load(self, start: datetime, end: datetime) -> None:
        load = await fetch_load_forecast(self._http, self._token, self._eic, start, end,
                                         api_url=self._api_url)
        self._history.put("load", load)  # type: ignore[union-attr]

    async def _put_wind_solar(self, start: datetime, end: datetime) -> None:
        wind, solar = await fetch_wind_solar_forecast(self._http, self._token, self._eic,
                                                      start, end, api_url=self._api_url)
        hist = self._history
        assert hist is not None
        hist.put("wind", wind)
        # Solar is left out at night: zero wherever the same answer has wind.
        hist.put("solar", {t: solar.get(t, 0.0) for t in wind})

    async def _fill_weather(self, now: datetime) -> None:
        hist, weather = self._history, self._weather
        assert hist is not None and weather is not None
        last = hist.last_weather()
        start = max(hist.start, last - _OVERLAP) if last is not None else hist.start
        while start < now:
            stop = min(start + _CHUNK, now)
            first, by_lead = await weather.previous_runs(start.date(), stop.date(), self._leads)
            for lead, values in by_lead.items():
                hist.put_weather(lead, first, values)
            start = stop + HOUR if stop < now else now

    # --------------------------------------------------------------- model

    def _fit(self, now: datetime) -> None:
        hist, spec = self._history, self._spec
        assert hist is not None and spec is not None
        index = DayIndex(hist.start, hist.hours, MARKET_TZ)
        origin = index.days[0]
        feats = day_features(index.days, spec.is_holiday, origin)
        price = index.matrix(hist.series["price"])
        fresh = index.weather_matrix(hist.weather[self._leads[0]])
        power = PowerModel.fit(
            fresh, feats, index.matrix(hist.series["load"]), index.matrix(hist.series["wind"]),
            index.matrix(hist.series["solar"]),
            n_wind=len(spec.wind_points), n_solar=len(spec.solar_points),
        )
        if power is None:
            _log.warning("%s: too little history of the load, wind and solar forecasts — "
                         "estimating with the mean of the last week", self._id)
            return
        ref = power.predict(fresh, feats)["residual"]
        by_lead = {
            h: power.predict(index.weather_matrix(hist.weather[h + 1]), feats)["residual"]
            for h in range(1, self._max_lead + 1)
        }
        model = PriceModel.fit(price, ref, by_lead, min_days=self._min_days)
        if model is None:
            _log.warning("%s: fewer than %d days of usable history — estimating with the mean "
                         "of the last week", self._id, self._min_days)
            return
        known = [d for d, row in zip(index.days, price) if not np.isnan(row).any()]
        model.fitted_at = now.isoformat()
        model.first_day, model.last_day = known[0].isoformat(), known[-1].isoformat()
        self._power, self._model, self._origin = power, model, origin
        self._save_model()
        _log.info("%s: fitted on %s … %s — error on the training days per day after the "
                  "published ones: %s EUR/MWh", self._id, model.first_day, model.last_day,
                  ", ".join(f"{h}: {lm.mae:.0f}" for h, lm in sorted(model.leads.items())))

    def _build_curve(self, now: datetime) -> SpotCurve | None:
        hist = self._history
        if hist is None or hist.hours == 0:
            return None
        index = DayIndex(hist.start, hist.hours, MARKET_TZ)
        price = index.matrix(hist.series["price"])
        complete = np.flatnonzero(~np.isnan(price).any(axis=1))
        if not len(complete):
            return None
        last = int(complete[-1])
        known = price[max(0, last - MONTH + 1) : last + 1]

        residual_ref = residual_live = None
        if self._model is not None and self._power is not None and self._spec is not None \
                and self._origin is not None:
            feats = day_features(index.days, self._spec.is_holiday, self._origin)
            first = max(0, last - WEEK + 1)
            residual_ref = self._power.predict(
                index.weather_matrix(hist.reference_weather())[first : last + 1],
                feats[first : last + 1])["residual"]
            residual_live = self._power.predict(index.weather_matrix(hist.live), feats)["residual"]

        # The earlier auction, and how far it was from the result on the days that have both.
        early = index.matrix(hist.series["early"])
        both = ~np.isnan(early).any(axis=1) & ~np.isnan(price).any(axis=1)
        early_band = None
        if both.sum() >= 14:
            level = np.maximum(price[both].mean(axis=1, keepdims=True), MIN_LEVEL)
            error = (early[both] - price[both]) / level
            early_band = (float(np.quantile(error, BAND[0])), float(np.quantile(error, BAND[1])))

        fallback = weekly_mean(known)
        self._rows = {}
        estimates: list[SpotEstimate] = []
        used_model = False
        for lead in range(1, self._max_lead + 1):
            day = last + lead
            if day >= len(index.days):
                break
            row = low = high = None
            source = "weekly_mean"
            if not np.isnan(early[day]).any():
                row, source = early[day], "auction"
                if early_band is not None:
                    level = max(float(row.mean()), MIN_LEVEL)
                    low, high = row - early_band[1] * level, row - early_band[0] * level
            elif residual_ref is not None and residual_live is not None and self._model is not None:
                est = self._model.predict(lead, known, residual_ref, residual_live[day])
                if est is not None:
                    row, low, high, source = est.price, est.low, est.high, "model"
            if row is None:
                row = fallback
            if row is None:
                break
            used_model = used_model or source != "weekly_mean"
            self._rows[(index.days[day], lead)] = (row, source)
            for ts, tod in index.slots(day):
                estimates.append(SpotEstimate(
                    ts, float(row[tod]) / 1000.0,
                    None if low is None else float(low[tod]) / 1000.0,
                    None if high is None else float(high[tod]) / 1000.0, lead, source))
        published: dict[datetime, float] = {}
        for day in range(max(0, last - 2), last + 1):
            for ts, _tod in index.slots(day):
                value = hist.series["price"][round((ts - hist.start) / timedelta(minutes=15))]
                if not np.isnan(value):
                    published[ts] = float(value) / 1000.0
        return SpotCurve(published, estimates, "model" if used_model else "weekly_mean",
                         index.days[last], now)

    # ------------------------------------------------------------- accuracy

    def _track(self, now: datetime) -> None:
        """Keep the first estimate of each day and lead; score the days that got their prices."""
        hist = self._history
        if hist is None:
            return
        changed = False
        for (day, lead), (row, source) in self._rows.items():
            leads = self._issued.setdefault(day.isoformat(), {})
            if str(lead) not in leads:
                leads[str(lead)] = {"at": now.isoformat(), "source": source,
                                    "price": [round(float(v), 2) for v in row]}
                changed = True
        if self._issued:
            index = DayIndex(hist.start, hist.hours, MARKET_TZ)
            price = index.matrix(hist.series["price"])
            number = {d: i for i, d in enumerate(index.days)}
            for day_s in sorted(self._issued):
                i = number.get(date.fromisoformat(day_s))
                if i is None:
                    if date.fromisoformat(day_s) < index.days[0]:
                        del self._issued[day_s]
                        changed = True
                    continue
                real = price[i]
                if np.isnan(real).any():
                    continue
                leads = self._issued.pop(day_s)
                changed = True
                scored: dict[str, dict[str, Any]] = {}
                for lead_s, rec in leads.items():
                    est = np.array(rec["price"])
                    entry: dict[str, Any] = {"mae": round(float(np.abs(est - real).mean()), 2),
                                             "source": rec["source"]}
                    last = i - int(lead_s)
                    if last >= 0 and not np.isnan(price[last]).any():
                        repeat = price[last].mean() + _REPEAT_WEIGHT * (price[last] - price[last].mean())
                        entry["repeat_mae"] = round(float(np.abs(repeat - real).mean()), 2)
                    scored[lead_s] = entry
                self._scores.append({"date": day_s, "real_mean": round(float(real.mean()), 2),
                                     "leads": scored})
                self._recent[day_s] = {"real": [round(float(v), 2) for v in real],
                                       "leads": {k: rec["price"] for k, rec in leads.items()}}
            self._scores = sorted(self._scores, key=lambda r: r["date"])[-_SCORED_DAYS:]
            for day_s in sorted(self._recent)[:-_RECENT_DAYS]:
                del self._recent[day_s]
        if changed and self._accuracy_path is not None:
            try:
                self._accuracy_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._accuracy_path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"issued": self._issued, "scores": self._scores,
                                           "recent": self._recent}))
                tmp.replace(self._accuracy_path)
            except OSError as exc:
                _log.warning("%s: could not save the accuracy: %s", self._id, exc)

    def _accuracy(self) -> list[dict[str, Any]]:
        """Per lead over the last scored days: mean error, the repeat's, the mean price (EUR/MWh)."""
        out = []
        for lead in range(1, self._max_lead + 1):
            rows = [(r["leads"][str(lead)], r["real_mean"]) for r in self._scores[-_ACCURACY_DAYS:]
                    if str(lead) in r["leads"]]
            if not rows:
                continue
            both = [e for e, _ in rows if "repeat_mae" in e]
            out.append({
                "lead": lead, "days": len(rows),
                "model_days": sum(1 for e, _ in rows if e["source"] != "weekly_mean"),
                "mae": round(sum(e["mae"] for e, _ in rows) / len(rows), 2),
                "repeat_mae": (round(sum(e["repeat_mae"] for e in both) / len(both), 2)
                               if both else None),
                "mean_price": round(sum(m for _, m in rows) / len(rows), 2),
            })
        return out

    # ------------------------------------------------------------ internals

    async def _guarded_refresh(self) -> None:
        try:
            await self.refresh()
            self._last_error = None
            self._next_refresh = self._clock() + _REFRESH
        except Exception as exc:  # noqa: BLE001 — forecasting must never break planning
            _log.warning("%s: refresh failed (%s) — retrying in %d min", self._id, exc,
                         _RETRY.seconds // 60)
            self._last_error = str(exc)
            self._next_refresh = self._clock() + _RETRY
            if self._history is not None:
                if self._history_path is not None:      # keep what was fetched so far
                    await asyncio.to_thread(self._history.save, self._history_path)
                self._curve = self._build_curve(self._clock())

    def _ensure_loaded(self, now: datetime) -> None:
        """Once: read the saved history and model, and estimate from them."""
        if self._loaded:
            return
        self._loaded = True
        self._load()
        if self._history is not None:
            self._curve = self._build_curve(now)

    def _load(self) -> None:
        if self._history_path is not None:
            self._history = ZoneHistory.load(self._history_path, self._n_features, self._leads)
        if self._accuracy_path is not None and self._accuracy_path.exists():
            try:
                data = json.loads(self._accuracy_path.read_text())
                self._issued, self._scores = data["issued"], data["scores"]
                self._recent = data["recent"]
            except Exception as exc:  # noqa: BLE001
                _log.warning("%s: could not load the accuracy: %s", self._id, exc)
        if self._model_path is None or not self._model_path.exists() or self._spec is None:
            return
        try:
            data = json.loads(self._model_path.read_text())
            if data.get("zone") != self._zone or data.get("features") != self._n_features:
                return
            self._power = PowerModel.from_dict(data["power"])
            self._model = PriceModel.from_dict(data["price"])
            self._origin = date.fromisoformat(data["origin"])
            _log.info("%s: loaded persisted model fitted at %s", self._id, self._model.fitted_at)
        except Exception as exc:  # noqa: BLE001
            _log.warning("%s: could not load persisted model: %s", self._id, exc)
            self._power = self._model = self._origin = None

    def _save_model(self) -> None:
        if self._model_path is None or self._model is None or self._power is None \
                or self._origin is None:
            return
        try:
            self._model_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._model_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "zone": self._zone, "features": self._n_features,
                "origin": self._origin.isoformat(), "power": self._power.to_dict(),
                "price": self._model.to_dict(),
            }))
            tmp.replace(self._model_path)
        except OSError as exc:
            _log.warning("%s: could not persist model: %s", self._id, exc)
