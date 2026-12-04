"""Learned forecast of the day-ahead spot price beyond the published days (#205).

Two regressions, both plain ridge regressions in numpy:

1. ``PowerModel`` — **weather → residual load**.  ENTSO-E publishes its
   load, wind and solar forecasts only for the days whose prices are published
   as well, so for the days after them the residual load (load − wind − solar)
   is estimated from a weather forecast at a handful of points of the bidding
   zone: wind speed at 100 m (through a power curve), global irradiance and
   temperature.  It is trained on ENTSO-E's own day-ahead forecasts.

2. ``PriceModel`` — **price history + residual load → price**, one regression
   per lead day and hour of the day.  A *lead* is the number of days a day lies
   after the last published day.  Prices are modelled as a share of the last
   week's mean price (the level that gas and CO2 set), so the model follows a
   rising or falling price level::

       price / level ≈ last week's price at this time of day
                       + what the last published day adds to it
                       + the trend of the level
                       + residual load, piecewise linear (the merit order bends upwards)

   The day type (weekend, holiday) enters through the load of the residual
   load only: an offset on the price as well counted it twice.

Backtest on DE-LU, 2025-12 … 2026-12 (``scripts/price_study``): mean error 26
EUR/MWh on the second day after the published ones, against 45 for repeating
the last day at half its swing; gradient boosting on the same inputs was not
better.

Everything works on *day matrices*: one row per local market day, ``SLOTS``
columns (quarter hours by local time of day).  Days with a clock change are
resampled to ``SLOTS`` columns by the caller.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import numpy as np

SLOTS = 96
#: Lowest price level (EUR/MWh) prices are divided by.
MIN_LEVEL = 20.0
#: Days averaged for the level and the reference shape, and for its trend.
WEEK, MONTH = 7, 28
#: Fewest days of a week with prices for a forecast (training needs all).
MIN_WEEK_DAYS = 4
#: Wind speed at 100 m (m/s) where a turbine starts and where it reaches rated power.
WIND_CUT_IN, WIND_RATED = 3.0, 12.5
#: Heating below, cooling above (°C, mean of the temperature points).
HEATING_BELOW, COOLING_ABOVE = 15.0, 20.0
#: Residual-load quantiles where the price curve may bend upwards (scarcity) …
KNOT_QUANTILES = (0.5, 0.75, 0.9)
#: … and below which it may bend again (surplus: prices collapse towards zero and below).
LOW_KNOT_QUANTILES: tuple[float, ...] = (0.1,)
#: Share of the errors inside the band of a forecast.
BAND = (0.1, 0.9)


# ---------------------------------------------------------------------------
# Calendar


def easter(year: int) -> date:
    """Easter Sunday (Gregorian calendar)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def day_features(
    days: list[date], is_holiday: Callable[[date], bool], origin: date,
) -> np.ndarray:
    """Per day: Saturday, Sunday or holiday, Christmas week, season (sin, cos), years since *origin*.

    A public holiday counts as a Sunday.
    """
    out = np.zeros((len(days), 6))
    for i, d in enumerate(days):
        off = d.weekday() == 6 or is_holiday(d)
        out[i, 0] = float(d.weekday() == 5 and not off)
        out[i, 1] = float(off)
        out[i, 2] = float((d.month == 12 and d.day >= 24) or (d.month == 1 and d.day == 1))
        angle = 2.0 * math.pi * d.timetuple().tm_yday / 365.25
        out[i, 3], out[i, 4] = math.sin(angle), math.cos(angle)
        out[i, 5] = (d - origin).days / 365.0
    return out


def wind_power_share(speed: np.ndarray) -> np.ndarray:
    """Share of rated power at wind speed *speed* (m/s at 100 m): cubic between cut-in and rated."""
    clipped = np.clip(speed, WIND_CUT_IN, WIND_RATED)
    share = (clipped**3 - WIND_CUT_IN**3) / (WIND_RATED**3 - WIND_CUT_IN**3)
    return np.where(np.isnan(speed), np.nan, share)


# ---------------------------------------------------------------------------
# Ridge regression


@dataclass
class Ridge:
    """A fitted ridge regression: ``predict(x) = ((x − mean) / scale) · coef + intercept``."""

    mean: np.ndarray
    scale: np.ndarray
    coef: np.ndarray
    intercept: float

    @classmethod
    def fit(cls, x: np.ndarray, y: np.ndarray, penalty: float = 1.0) -> Ridge:
        mean, scale = x.mean(axis=0), x.std(axis=0)
        scale[scale == 0] = 1.0
        z = (x - mean) / scale
        intercept = float(y.mean())
        coef = np.linalg.solve(z.T @ z + penalty * np.eye(z.shape[1]), z.T @ (y - intercept))
        return cls(mean, scale, coef, intercept)

    def predict(self, x: np.ndarray) -> np.ndarray:
        return ((x - self.mean) / self.scale) @ self.coef + self.intercept

    def to_dict(self) -> dict[str, Any]:
        return {"mean": self.mean.tolist(), "scale": self.scale.tolist(),
                "coef": self.coef.tolist(), "intercept": self.intercept}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Ridge:
        return cls(np.array(d["mean"]), np.array(d["scale"]), np.array(d["coef"]),
                   float(d["intercept"]))


# ---------------------------------------------------------------------------
# Weather → load, wind, solar


@dataclass
class PowerModel:
    """Load, wind and solar power (MW) of a bidding zone from a weather forecast.

    The weather comes as ``[days, SLOTS, n_wind + n_solar + 1]``: the share of
    rated power at each wind point, the irradiance (W/m²) at each solar point,
    and the mean temperature (°C) of the temperature points.
    """

    n_wind: int
    n_solar: int
    wind: Ridge
    solar: Ridge
    load: list[Ridge]                 # one per hour of the day

    def _features(
        self, weather: np.ndarray, days: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        n = weather.shape[0]
        w = weather.reshape(n * SLOTS, -1)
        day = np.repeat(days, SLOTS, axis=0)
        sat, off, xmas, sin, cos, trend = day.T
        windp = w[:, : self.n_wind]
        ghi = w[:, self.n_wind : self.n_wind + self.n_solar]
        temp = w[:, -1]
        ghi_mean = ghi.mean(axis=1)
        quarter = np.tile(np.arange(SLOTS) % 4, n)
        return (
            # Installed power grows: the trend scales the mean.
            np.column_stack([windp, windp.mean(axis=1) * trend]),
            # Panels yield more per W/m² when cold and by the sun's height.
            np.column_stack([ghi, ghi_mean * sin, ghi_mean * cos, ghi_mean * trend, ghi_mean**2]),
            np.column_stack([
                sat, off, np.maximum(HEATING_BELOW - temp, 0.0),
                np.maximum(temp - COOLING_ABOVE, 0.0), sin, cos, xmas, trend,
                quarter == 1, quarter == 2, quarter == 3,
            ]).astype(float),
        )

    @classmethod
    def fit(
        cls, weather: np.ndarray, days: np.ndarray, load: np.ndarray, wind: np.ndarray,
        solar: np.ndarray, *, n_wind: int, n_solar: int,
    ) -> PowerModel | None:
        """Fit on day matrices; None with less than two weeks of complete slots."""
        empty = Ridge(np.zeros(1), np.ones(1), np.zeros(1), 0.0)
        model = cls(n_wind, n_solar, empty, empty, [])
        x_wind, x_solar, x_load = model._features(weather, days)
        hour = np.tile(np.arange(SLOTS) // 4, weather.shape[0])
        fits: list[Ridge] = []
        for x, y in ((x_wind, wind), (x_solar, solar)):
            ok = ~np.isnan(x).any(axis=1) & ~np.isnan(y.ravel())
            if ok.sum() < 14 * SLOTS:
                return None
            fits.append(Ridge.fit(x[ok], y.ravel()[ok]))
        ok = ~np.isnan(x_load).any(axis=1) & ~np.isnan(load.ravel())
        if ok.sum() < 14 * SLOTS:
            return None
        model.wind, model.solar = fits
        model.load = [Ridge.fit(x_load[ok & (hour == h)], load.ravel()[ok & (hour == h)])
                      for h in range(24)]
        return model

    def predict(self, weather: np.ndarray, days: np.ndarray) -> dict[str, np.ndarray]:
        """``load``, ``wind``, ``solar`` and ``residual`` (MW) as day matrices; NaN without weather."""
        n = weather.shape[0]
        x_wind, x_solar, x_load = self._features(weather, days)
        hour = np.tile(np.arange(SLOTS) // 4, n)
        load = np.full(n * SLOTS, np.nan)
        for h, ridge in enumerate(self.load):
            load[hour == h] = ridge.predict(x_load[hour == h])
        out = {
            "load": np.maximum(load, 0.0),
            "wind": np.maximum(self.wind.predict(x_wind), 0.0),
            "solar": np.maximum(self.solar.predict(x_solar), 0.0),
        }
        out["residual"] = out["load"] - out["wind"] - out["solar"]
        return {k: v.reshape(n, SLOTS) for k, v in out.items()}

    def to_dict(self) -> dict[str, Any]:
        return {"n_wind": self.n_wind, "n_solar": self.n_solar, "wind": self.wind.to_dict(),
                "solar": self.solar.to_dict(), "load": [r.to_dict() for r in self.load]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PowerModel:
        return cls(int(d["n_wind"]), int(d["n_solar"]), Ridge.from_dict(d["wind"]),
                   Ridge.from_dict(d["solar"]), [Ridge.from_dict(r) for r in d["load"]])


# ---------------------------------------------------------------------------
# Price history + residual load → price


def _shift(a: np.ndarray, n: int) -> np.ndarray:
    """Rows moved *n* days later (row *d* holds what was row *d − n*)."""
    out = np.full_like(a, np.nan, dtype=float)
    if n < len(a):
        out[n:] = a[: len(a) - n]
    return out


def _rolling_mean(a: np.ndarray, n: int, min_count: int | None = None) -> np.ndarray:
    """Mean over the row and the *n − 1* rows before it; NaN with fewer than *min_count* values."""
    stack = np.stack([_shift(a, k) for k in range(n)])
    count = (~np.isnan(stack)).sum(axis=0)
    total = np.nansum(stack, axis=0)
    need = n if min_count is None else min_count
    return np.where(count >= need, total / np.maximum(count, 1), np.nan)


def _design(
    week: np.ndarray, last: np.ndarray, level_trend: np.ndarray, residual: np.ndarray,
    residual_week: np.ndarray, knots: np.ndarray, low_knots: np.ndarray,
) -> np.ndarray:
    """Features of one slot each (prices already as a share of the level, residual load in GW)."""
    return np.column_stack([
        week, last - week, level_trend, residual - residual_week, residual,
        *[np.maximum(residual - k, 0.0) for k in knots],
        *[np.minimum(residual - k, 0.0) for k in low_knots],
    ])


@dataclass
class LeadModel:
    """The regression of one lead day: one fit per hour of the day."""

    knots: np.ndarray                  # residual load (GW) where the price curve may bend
    low_knots: np.ndarray              # … and below which it may bend again
    hours: list[Ridge]
    mae: float                         # EUR/MWh on the training days
    band: tuple[float, float]          # forecast − real as a share of the level (low, high)
    n_days: int

    def to_dict(self) -> dict[str, Any]:
        return {"knots": self.knots.tolist(), "low_knots": self.low_knots.tolist(), "hours": [r.to_dict() for r in self.hours],
                "mae": self.mae, "band": list(self.band), "n_days": self.n_days}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LeadModel:
        return cls(np.array(d["knots"]), np.array(d.get("low_knots", [])), [Ridge.from_dict(r) for r in d["hours"]],
                   float(d["mae"]), (float(d["band"][0]), float(d["band"][1])), int(d["n_days"]))


@dataclass
class PriceEstimate:
    """Estimated prices of one day (EUR/MWh per slot) with the band most errors stay in."""

    price: np.ndarray
    low: np.ndarray
    high: np.ndarray


@dataclass
class PriceModel:
    """Spot price of the days after the published ones, per lead day."""

    leads: dict[int, LeadModel] = field(default_factory=dict)
    fitted_at: str | None = None
    first_day: str | None = None
    last_day: str | None = None

    @classmethod
    def fit(
        cls, price: np.ndarray, residual_ref: np.ndarray, residual_by_lead: dict[int, np.ndarray],
        *, min_days: int = 60,
    ) -> PriceModel | None:
        """Fit on day matrices.

        *price*: EUR/MWh.  *residual_ref*: the residual load (MW) of each day
        from a fresh weather forecast, the reference the published days are
        seen with.  *residual_by_lead[h]*: the residual load of each day as
        the weather forecast gave it when the day was *h* days after the last
        published one.  Leads with fewer than *min_days* usable days are left
        out; None when no lead can be fitted.
        """
        # Daily mean of the complete days only.
        daily = np.where(np.isnan(price).any(axis=1, keepdims=True), np.nan,
                         np.nansum(price, axis=1, keepdims=True) / SLOTS)
        hour = np.arange(SLOTS) // 4
        model = cls()
        for h, residual in sorted(residual_by_lead.items()):
            level_raw = _shift(_rolling_mean(daily, WEEK), h)
            level = np.maximum(level_raw, MIN_LEVEL)
            week = _shift(_rolling_mean(price, WEEK), h) / level
            last = _shift(price, h) / level
            trend = (level_raw - _shift(_rolling_mean(daily, MONTH), h)) / level
            trend = np.repeat(trend, SLOTS, axis=1)
            res = residual / 1000.0
            res_week = _shift(_rolling_mean(residual_ref, WEEK), h) / 1000.0
            y = price / level
            ok = ~np.isnan(np.stack([week, last, trend, res, res_week, y])).any(axis=0)
            days_ok = int(ok.all(axis=1).sum())
            if days_ok < min_days:
                continue
            knots = np.quantile(res[ok], KNOT_QUANTILES)
            low_knots = (np.quantile(res[ok], LOW_KNOT_QUANTILES) if LOW_KNOT_QUANTILES
                         else np.array([]))
            pred = np.full_like(y, np.nan)
            ridges: list[Ridge] = []
            for hr in range(24):
                cols = hour == hr
                sel = ok[:, cols]
                x = _design(week[:, cols][sel], last[:, cols][sel], trend[:, cols][sel],
                            res[:, cols][sel], res_week[:, cols][sel], knots, low_knots)
                ridge = Ridge.fit(x, y[:, cols][sel])
                ridges.append(ridge)
                block = pred[:, cols]
                block[sel] = ridge.predict(x)
                pred[:, cols] = block
            err = (pred - y)[ok]
            scale = np.broadcast_to(level, y.shape)[ok]
            model.leads[h] = LeadModel(
                knots=knots, low_knots=low_knots, hours=ridges, mae=float(np.mean(np.abs(err) * scale)),
                band=(float(np.quantile(err, BAND[0])), float(np.quantile(err, BAND[1]))),
                n_days=days_ok,
            )
        return model if model.leads else None

    def predict(
        self, lead: int, price: np.ndarray, residual_ref: np.ndarray, residual: np.ndarray,
    ) -> PriceEstimate | None:
        """Prices of the day *lead* days after the last row of *price*.

        *price*: the published days up to the last one (the more the better,
        ``MONTH`` are used).  *residual_ref*: the residual load of the same
        days (the last ``WEEK`` are used).  *residual*: the residual load of
        the day to estimate.  None when the lead has no model, the weather is
        missing or the last week has too few published days.
        """
        lm = self.leads.get(lead)
        if lm is None or np.isnan(residual).any() or len(price) < MIN_WEEK_DAYS:
            return None
        if np.isnan(price[-1]).any():
            return None
        recent, ref = _complete(price[-WEEK:]), _complete(residual_ref[-WEEK:])
        if len(recent) < MIN_WEEK_DAYS or len(ref) < MIN_WEEK_DAYS:
            return None
        week_price = recent.mean(axis=0)
        daily = np.array([row.mean() for row in price if not np.isnan(row).any()])
        level_raw = float(daily[-WEEK:].mean())
        level = max(level_raw, MIN_LEVEL)
        trend = (level_raw - float(daily[-MONTH:].mean())) / level
        res = residual / 1000.0
        res_week = ref.mean(axis=0) / 1000.0
        x = _design(week_price / level, price[-1] / level, np.full(SLOTS, trend), res, res_week,
                    lm.knots, lm.low_knots)
        out = np.empty(SLOTS)
        for hr, ridge in enumerate(lm.hours):
            out[hr * 4 : hr * 4 + 4] = ridge.predict(x[hr * 4 : hr * 4 + 4])
        est = out * level
        # forecast − real lies between band[0] and band[1] (shares of the level).
        return PriceEstimate(est, est - lm.band[1] * level, est - lm.band[0] * level)

    def to_dict(self) -> dict[str, Any]:
        return {"fitted_at": self.fitted_at, "first_day": self.first_day, "last_day": self.last_day,
                "leads": {str(h): lm.to_dict() for h, lm in self.leads.items()}}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PriceModel:
        return cls({int(h): LeadModel.from_dict(lm) for h, lm in d["leads"].items()},
                   d.get("fitted_at"), d.get("first_day"), d.get("last_day"))


def weekly_mean(price: np.ndarray) -> np.ndarray | None:
    """Mean of the last ``WEEK`` published days per time of day: the estimate without a model.

    In the backtest this was better than repeating the last day on every lead
    (38 against 45 EUR/MWh on the second day).  None with fewer than
    ``MIN_WEEK_DAYS`` days.
    """
    recent = _complete(price[-WEEK:])
    return recent.mean(axis=0) if len(recent) >= MIN_WEEK_DAYS else None


def _complete(days: np.ndarray) -> np.ndarray:
    """The rows without a missing slot."""
    return days[~np.isnan(days).any(axis=1)]


# ---------------------------------------------------------------------------
# Spot price → the price of a tariff


@dataclass(frozen=True)
class TariffMapping:
    """``tariff price ≈ factor × spot + offset(time of day)``, learned from the published slots.

    Exact for a tariff that adds fees and taxes to the spot price and applies
    VAT; the offset per time of day also carries fees that change over the day.
    """

    factor: float
    offset: float
    offset_by_tod: dict[int, float]        # seconds of the local day → offset on top

    def apply(self, spot: float, tod_s: int) -> float:
        return self.factor * spot + self.offset + self.offset_by_tod.get(tod_s, 0.0)


def fit_tariff_mapping(
    pairs: list[tuple[int, float, float]], *, min_points: int = 24, min_r2: float = 0.9,
) -> TariffMapping | None:
    """Learn the mapping from ``(seconds of the local day, spot, tariff price)`` of published slots.

    A straight line when it fits exactly.  Otherwise, with at least two days
    of slots, the factor comes from how the price moves with the spot price
    *at the same time of day*, and what is left is the offset of that time of
    day (fees that change over the day).  None when the tariff does not
    follow the spot price (too few slots, no variation, or less than *min_r2*
    of it explained).
    """
    if len(pairs) < min_points:
        return None
    tod = np.array([p[0] for p in pairs])
    spot = np.array([p[1] for p in pairs], dtype=float)
    price = np.array([p[2] for p in pairs], dtype=float)
    var = float(spot.var())
    if var < 1e-10 or float(price.var()) < 1e-10:
        return None
    factor = float(((spot - spot.mean()) * (price - price.mean())).mean() / var)
    offset = float(price.mean() - factor * spot.mean())
    resid = price - (factor * spot + offset)
    if factor > 0 and float(np.abs(resid).max()) <= 1e-4:
        return TariffMapping(factor, offset, {})

    tods, inverse, counts = np.unique(tod, return_inverse=True, return_counts=True)
    if counts.min() >= 2:
        spot_tod = np.bincount(inverse, spot) / counts
        price_tod = np.bincount(inverse, price) / counts
        ds, dp = spot - spot_tod[inverse], price - price_tod[inverse]
        if float(ds.var()) > 1e-10 and float(dp.var()) > 1e-10:
            within = float((ds * dp).mean() / ds.var())
            if within > 0 and 1.0 - float((dp - within * ds).var()) / float(dp.var()) >= min_r2:
                offsets = price_tod - within * spot_tod
                base = float(offsets.mean())
                return TariffMapping(within, base, {
                    int(t): float(o - base) for t, o in zip(tods, offsets)})
    if factor <= 0 or 1.0 - float(resid.var()) / float(price.var()) < min_r2:
        return None
    return TariffMapping(factor, offset, {})


def market_days(first: date, n: int) -> list[date]:
    return [first + timedelta(days=i) for i in range(n)]
