"""Which inputs forecast the day-ahead spot price beyond the published days? (#205, step 1)

Walk-forward backtest on the data ``fetch.py`` cached.  For every day *D* of
the test period and every lead *h* (``D`` is the *h*-th day after the last
published day *L*), each model forecasts the 96 quarter-hour prices of *D*
from what was known when *L* was published (about 13:00 the day before *L*):

* prices up to *L*,
* the calendar,
* depending on the input set: the weather forecast as it was *h + 1* days
  before *D* (Open-Meteo previous runs), or ENTSO-E's own day-ahead load, wind
  and solar forecast for *D* (not available that early: an upper bound).

Models are refitted every ``--refit-days`` days on everything before.

Usage::

    uv run --with scikit-learn --with holidays --with pyarrow \
        python scripts/price_study/study.py [--zone DE-LU] [--test-start 2025-12-01]
"""

from __future__ import annotations

import argparse
import warnings
from datetime import date
from pathlib import Path

import holidays
import numpy as np
import pandas as pd
from fetch import DEFAULT_CACHE, POINTS
from sklearn.ensemble import HistGradientBoostingRegressor

TZ = "Europe/Berlin"
Q = 96
ESTIMATED_PRICE_WEIGHT = 0.5         # as in server/__init__.py
WIND_CUT_IN, WIND_RATED = 3.0, 12.5  # m/s at 100 m, for the power-curve feature


# ---------------------------------------------------------------------------
# Loading


def _read(cache: Path, pattern: str) -> pd.DataFrame:
    files = sorted(cache.glob(pattern))
    if not files:
        raise SystemExit(f"no cached files {pattern!r} in {cache}: run fetch.py first")
    return pd.concat([pd.read_parquet(f) for f in files])


def _quarter_index(series: pd.Series) -> pd.Series:
    """A UTC series on a gap-free 15-minute grid (hourly values repeat, short gaps fill)."""
    series = series[~series.index.duplicated(keep="last")].sort_index()
    grid = pd.date_range(series.index[0], series.index[-1], freq="15min")
    return series.reindex(grid).ffill(limit=3)


def to_days(series: pd.Series) -> pd.DataFrame:
    """UTC 15-minute series → one row per local day, 96 columns (local time of day)."""
    local = series.tz_convert(TZ)
    frame = pd.DataFrame({
        "day": local.index.date,
        "tod": local.index.hour * 4 + local.index.minute // 15,
        "v": local.to_numpy(),
    })
    days = frame.pivot_table(index="day", columns="tod", values="v", aggfunc="mean")
    days = days.reindex(columns=range(Q)).interpolate(axis=1, limit=4, limit_direction="both")
    days.index = pd.to_datetime(days.index)
    return days.asfreq("D")


def load_entsoe(cache: Path, zone: str) -> dict[str, pd.Series]:
    price = _read(cache, f"entsoe_{zone}_price_*.parquet").set_index("timestamp")["eur_mwh"]
    load = _read(cache, f"entsoe_{zone}_load_fc_*.parquet").set_index("timestamp")["mw"]
    ws = _read(cache, f"entsoe_{zone}_windsolar_fc_*.parquet")
    ws = ws.pivot_table(index="timestamp", columns="psr", values="mw", aggfunc="last")
    out = {
        "price": _quarter_index(price),
        "load": _quarter_index(load),
        "solar": _quarter_index(ws["B16"]).fillna(0.0),     # nights are left out
        "wind": _quarter_index(ws[[c for c in ("B18", "B19") if c in ws]].sum(axis=1, min_count=1)),
    }
    out["rl"] = out["load"] - out["wind"] - out["solar"]
    return out


def load_weather(cache: Path) -> dict[int, pd.DataFrame]:
    """Per lead (0 = latest run, n = the run n days before): one column per point and use."""
    per_point = {
        name: _read(cache, f"weather_{name}_*.parquet") for name, *_ in POINTS
    }
    out: dict[int, pd.DataFrame] = {}
    for lead in range(8):
        suffix = f"_previous_day{lead}" if lead else ""
        cols: dict[str, pd.Series] = {}
        for name, _lat, _lon, uses in POINTS:
            df = per_point[name]
            df = df[~df.index.duplicated(keep="last")].sort_index()
            ws, ghi, temp = (df[v + suffix] for v in
                             ("wind_speed_100m", "shortwave_radiation", "temperature_2m"))
            if "wind" in uses:
                # Share of rated power: cubic between cut-in and rated speed.
                cols[f"windp_{name}"] = (
                    ((ws.clip(WIND_CUT_IN, WIND_RATED) ** 3 - WIND_CUT_IN**3)
                     / (WIND_RATED**3 - WIND_CUT_IN**3)).where(ws.notna())
                )
            if "solar" in uses:
                cols[f"ghi_{name}"] = ghi
            if "temp" in uses:
                cols[f"temp_{name}"] = temp
        hourly = pd.DataFrame(cols)
        grid = pd.date_range(hourly.index[0], hourly.index[-1], freq="15min")
        frame = hourly.reindex(grid).interpolate(limit=8)
        frame["windp"] = frame.filter(like="windp_").mean(axis=1)
        frame["ghi"] = frame.filter(like="ghi_").mean(axis=1)
        frame["temp"] = frame.filter(like="temp_").mean(axis=1)
        out[lead] = frame
    return out


# ---------------------------------------------------------------------------
# Calendar


def calendar(days: pd.DatetimeIndex) -> pd.DataFrame:
    hol = holidays.Germany(years=sorted({d.year for d in days}))
    is_hol = np.array([d.date() in hol for d in days])
    dow = days.dayofweek.to_numpy()
    daytype = np.where(is_hol | (dow == 6), 2, np.where(dow == 5, 1, 0))
    md = days.month * 100 + days.day
    doy = days.dayofyear.to_numpy()
    return pd.DataFrame({
        "dow": dow,
        "daytype": daytype,                           # 0 workday, 1 Saturday, 2 Sunday/holiday
        "holiday": is_hol.astype(int),
        "xmas": ((md >= 1224) | (md <= 101)).astype(int),
        "doy_sin": np.sin(2 * np.pi * doy / 365.25),
        "doy_cos": np.cos(2 * np.pi * doy / 365.25),
    }, index=days)


# ---------------------------------------------------------------------------
# Weather → load, wind, solar (stage A)


def _ridge(x: np.ndarray, y: np.ndarray, lam: float = 1.0):
    """Ridge regression with an intercept; returns the prediction function."""
    mu, sd = x.mean(axis=0), x.std(axis=0)
    sd[sd == 0] = 1.0
    z = (x - mu) / sd
    coef = np.linalg.solve(z.T @ z + lam * np.eye(z.shape[1]), z.T @ (y - y.mean()))
    return lambda q: ((q - mu) / sd) @ coef + y.mean()


def _power_features(w: pd.DataFrame, common: pd.DataFrame, cal: pd.DataFrame,
                    ) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Per quantity: (features, group) for the plain regression; one fit per group."""
    one = np.zeros(len(w), dtype=int)
    trend = common["trend"].to_numpy()
    windp = w.filter(like="windp_").to_numpy()
    ghi = w.filter(like="ghi_").to_numpy()
    ghi_mean, temp = w["ghi"].to_numpy(), w["temp"].to_numpy()
    sin, cos = common["doy_sin"].to_numpy(), common["doy_cos"].to_numpy()
    off = cal["daytype"].to_numpy()                 # a holiday counts as a Sunday
    tod = common["tod"].to_numpy()
    return {
        # Installed power grows: the trend scales the mean.
        "wind": (np.column_stack([windp, w["windp"].to_numpy() * trend]), one),
        # Panels yield more per W/m² when cold and by the sun's height: season × irradiance.
        "solar": (np.column_stack([ghi, ghi_mean * sin, ghi_mean * cos, ghi_mean * trend,
                                   ghi_mean**2]), one),
        # Per hour of the day: day type, heating and cooling degrees, season.
        "load": (np.column_stack([
            off == 1, off == 2, np.maximum(15.0 - temp, 0.0), np.maximum(temp - 20.0, 0.0),
            sin, cos, cal["xmas"].to_numpy(), trend,
            tod % 4 == 1, tod % 4 == 2, tod % 4 == 3,
        ]).astype(float), tod // 4),
    }


def weather_to_power(
    entsoe: dict[str, pd.Series], weather: dict[int, pd.DataFrame], kind: str = "gbm",
) -> dict[int, pd.DataFrame]:
    """Load, wind and solar (MW) estimated from the weather forecast of each lead.

    One model per quantity, trained on the 1-day-ahead weather forecast
    against ENTSO-E's day-ahead forecast: gradient boosting (``gbm``) or a
    plain ridge regression in numpy (``linear``).  Cross-fitted by month: a
    month is predicted by a model that has not seen it (the mapping from
    weather to power is physical, so months after it may be used).
    """
    base = weather[1]
    idx = base.index.intersection(entsoe["load"].dropna().index)
    local = idx.tz_convert(TZ)
    cal = calendar(pd.DatetimeIndex(local.date)).set_axis(idx)
    common = pd.DataFrame({
        "tod": local.hour * 4 + local.minute // 15,
        "trend": (idx - idx[0]).days / 365.0,
        "doy_sin": cal["doy_sin"], "doy_cos": cal["doy_cos"],
    }, index=idx)
    feats = {
        "wind": lambda w: pd.concat([w.filter(like="windp"), common[["trend"]]], axis=1),
        "solar": lambda w: pd.concat([w.filter(like="ghi"), common], axis=1),
        "load": lambda w: pd.concat(
            [w.filter(like="temp"), common, cal[["dow", "daytype", "holiday", "xmas"]]], axis=1),
    }
    month = np.asarray(idx.year * 100 + idx.month)
    out = {lead: pd.DataFrame(index=idx, columns=list(feats), dtype=float) for lead in weather}
    aligned = {lead: w.reindex(idx) for lead, w in weather.items()}
    linear_x = {lead: _power_features(w, common, cal) for lead, w in aligned.items()}
    for target, make in feats.items():
        y = entsoe[target].reindex(idx)
        x_train = make(aligned[1])
        ok = (y.notna() & x_train.notna().all(axis=1)).to_numpy()
        for m in np.unique(month):
            fold = month == m
            if kind == "linear":
                x1, group = linear_x[1][target]
                for g in np.unique(group):
                    rows = ok & ~fold & (group == g)
                    predict = _ridge(x1[rows], y.to_numpy()[rows])
                    sel = fold & (group == g)
                    for lead in weather:
                        pred = predict(linear_x[lead][target][0][sel])
                        out[lead].loc[sel, target] = np.maximum(pred, 0.0)
                continue
            model = HistGradientBoostingRegressor(max_iter=200, learning_rate=0.08,
                                                  min_samples_leaf=40, random_state=0)
            model.fit(x_train[ok & ~fold], y[ok & ~fold])
            for lead in weather:
                out[lead].loc[fold, target] = model.predict(make(aligned[lead])[fold])
    for lead, frame in out.items():
        frame["rl"] = frame["load"] - frame["wind"] - frame["solar"]
        missing = aligned[lead][["windp", "ghi", "temp"]].isna().any(axis=1)
        frame[missing] = np.nan
    return out


# ---------------------------------------------------------------------------
# Features


def long(days: pd.DataFrame, name: str) -> pd.Series:
    s = days.stack(future_stack=True)
    s.index.names = ["day", "tod"]
    return s.rename(name)


def per_day(values: pd.Series, name: str) -> pd.Series:
    """A per-day value repeated for the 96 quarter hours."""
    days = pd.DataFrame(np.repeat(values.to_numpy()[:, None], Q, axis=1),
                        index=values.index, columns=range(Q))
    return long(days, name)


def build_features(
    h: int,
    price: pd.DataFrame,
    entsoe_days: dict[str, pd.DataFrame],
    power_days: dict[int, dict[str, pd.DataFrame]],
    weather_days: dict[int, dict[str, pd.DataFrame]],
) -> pd.DataFrame:
    """One row per (target day, quarter hour) for lead *h*; column ``y`` is the price."""
    known = price.shift(h)                      # row D holds day L = D - h
    week = price.rolling(7).mean().shift(h)     # mean of L-6 … L per quarter hour
    daily = price.mean(axis=1)
    cols = [
        long(price, "y"),
        long(known, "p_last"),
        long(week, "p_week"),
        long(price.shift(7 * -(-h // 7)), "p_same_weekday"),
        per_day(daily.shift(h), "p_last_mean"),
        per_day(daily.rolling(7).mean().shift(h), "p_week_mean"),
        per_day(daily.rolling(28).mean().shift(h), "p_month_mean"),
        per_day(price.std(axis=1).shift(h), "p_last_std"),
        per_day(price.max(axis=1).shift(h), "p_last_max"),
        per_day(price.min(axis=1).shift(h), "p_last_min"),
    ]
    cal = calendar(price.index)
    for c in cal:
        cols.append(per_day(cal[c], c))
    cols.append(per_day(cal["daytype"].shift(h), "daytype_last"))
    cols.append(per_day((cal["daytype"] > 0).rolling(7).mean().shift(h), "offdays_week"))

    # ENTSO-E's day-ahead forecasts for the target day: an upper bound.
    for k in ("rl", "load", "wind", "solar"):
        cols.append(long(entsoe_days[k], f"da_{k}"))
    cols.append(long(entsoe_days["rl"].shift(h), "da_rl_last"))
    cols.append(long(entsoe_days["rl"].rolling(7).mean().shift(h), "da_rl_week"))

    # From the weather forecast made h + 1 days before the target day; the
    # reference days (already published) from the 1-day-ahead forecast.
    lead = h + 1
    for k in ("rl", "load", "wind", "solar"):
        cols.append(long(power_days[lead][k], f"wx_{k}"))
    cols.append(long(power_days[1]["rl"].shift(h), "wx_rl_last"))
    cols.append(long(power_days[1]["rl"].rolling(7).mean().shift(h), "wx_rl_week"))
    cols.append(per_day(power_days[lead]["rl"].mean(axis=1), "wx_rl_daymean"))
    for k in ("windp", "ghi", "temp"):
        cols.append(long(weather_days[lead][k], f"raw_{k}"))
        cols.append(long(weather_days[1][k].rolling(7).mean().shift(h), f"raw_{k}_week"))

    frame = pd.concat(cols, axis=1).reset_index()
    frame["h"] = h
    return frame


HISTORY = ["tod", "p_last", "p_week", "p_same_weekday", "p_last_mean", "p_week_mean",
           "p_month_mean", "p_last_std", "p_last_max", "p_last_min"]
CALENDAR = ["dow", "daytype", "holiday", "xmas", "doy_sin", "doy_cos", "daytype_last",
            "offdays_week"]
ENTSOE_DA = ["da_rl", "da_load", "da_wind", "da_solar", "da_rl_last", "da_rl_week"]
WX_POWER = ["wx_rl", "wx_load", "wx_wind", "wx_solar", "wx_rl_last", "wx_rl_week",
            "wx_rl_daymean"]
WX_RAW = ["raw_windp", "raw_ghi", "raw_temp", "raw_windp_week", "raw_ghi_week", "raw_temp_week"]

PRICE_COLS = ["p_last", "p_week", "p_same_weekday", "p_last_mean", "p_week_mean", "p_month_mean",
              "p_last_std", "p_last_max", "p_last_min"]

#: Gradient boosting, input sets (name → columns, relative to the week's level?).
GBM_SETS: dict[str, tuple[list[str], bool]] = {
    "gbm: history + calendar + weather→residual load": (HISTORY + CALENDAR + WX_POWER, False),
    "gbm rel: price history": (HISTORY, True),
    "gbm rel: history + calendar": (HISTORY + CALENDAR, True),
    "gbm rel: + raw weather": (HISTORY + CALENDAR + WX_RAW, True),
    "gbm rel: + weather→residual load": (HISTORY + CALENDAR + WX_POWER, True),
    "gbm rel: + ENTSO-E day-ahead (upper bound)": (HISTORY + CALENDAR + ENTSOE_DA, True),
}
_FULL = HISTORY + CALENDAR + WX_POWER
GBM_ABLATIONS: dict[str, tuple[list[str], bool]] = {
    "gbm rel: full without wind": ([c for c in _FULL if c != "wx_wind"], True),
    "gbm rel: full without solar": ([c for c in _FULL if c != "wx_solar"], True),
    "gbm rel: full without load": ([c for c in _FULL if c != "wx_load"], True),
    "gbm rel: full, residual load only": (
        HISTORY + CALENDAR + ["wx_rl", "wx_rl_last", "wx_rl_week", "wx_rl_daymean"], True),
    "gbm rel: full without calendar": (HISTORY + WX_POWER, True),
}
#: The numpy-only regression, input sets (name → keyword arguments of ``linear``).
LINEAR_SETS: dict[str, dict] = {
    "linear: history + calendar + weather→residual load": {},
    "linear rel: price history": {"rl": None, "calendar": False, "relative": True},
    "linear rel: history + calendar": {"rl": None, "relative": True},
    "linear rel: history + weather→residual load": {"calendar": False, "relative": True},
    "linear rel: history + calendar + weather→residual load": {"relative": True},
    "linear rel: same, residual load as a straight line": {"relative": True, "hinges": False},
    "linear rel: + ENTSO-E day-ahead (upper bound)": {"rl": "da", "relative": True},
}
BEST = "linear rel: history + calendar + weather→residual load"


# ---------------------------------------------------------------------------
# Models


def _relative(frame: pd.DataFrame) -> tuple[pd.DataFrame, np.ndarray]:
    """Prices as a share of the last week's mean price (the level gas and CO2 set)."""
    scale = np.maximum(frame["p_week_mean"].to_numpy(), 20.0)
    out = frame.copy()
    for c in ["y", *PRICE_COLS]:
        out[c] = frame[c].to_numpy() / scale
    return out, scale


def gbm(train: pd.DataFrame, test: pd.DataFrame, cols: list[str],
        relative: bool = False) -> np.ndarray:
    scale = 1.0
    if relative:
        train, _ = _relative(train)
        test, scale = _relative(test)
    model = HistGradientBoostingRegressor(
        max_iter=200, learning_rate=0.08, max_leaf_nodes=31, min_samples_leaf=40,
        l2_regularization=1.0, random_state=0,
        categorical_features=[c in ("daytype", "daytype_last") for c in cols],
    )
    model.fit(train[cols], train["y"])
    return model.predict(test[cols]) * scale


def _linear_design(frame: pd.DataFrame, knots: np.ndarray, rl: str | None,
                   calendar: bool) -> np.ndarray:
    cols = [
        np.ones(len(frame)),
        frame["p_week"].to_numpy(),
        (frame["p_last"] - frame["p_week"]).to_numpy(),
        (frame["p_week_mean"] - frame["p_month_mean"]).to_numpy(),
    ]
    if rl:
        gw = frame[f"{rl}_rl"].to_numpy() / 1000.0
        cols += [
            (frame[f"{rl}_rl"] - frame[f"{rl}_rl_week"]).to_numpy() / 1000.0,
            gw,
            *[np.maximum(gw - k, 0.0) for k in knots],      # the merit order bends upwards
        ]
    if calendar:
        cols += [
            (frame["daytype"] == 1).to_numpy(float),
            (frame["daytype"] == 2).to_numpy(float),
            frame["offdays_week"].to_numpy(),
        ]
    return np.column_stack(cols)


def linear(train: pd.DataFrame, test: pd.DataFrame, *, rl: str | None = "wx",
           calendar: bool = True, hinges: bool = True, relative: bool = False,
           ridge: float = 1.0) -> np.ndarray:
    """Ridge regression per hour of the day, numpy only (what the add-on has today).

    price ≈ last week's price at this quarter hour + what the last day and the
    week's level add + residual load (piecewise linear) + day type.  *rl* names
    the residual load: ``wx`` from the weather forecast, ``da`` ENTSO-E's
    day-ahead forecast, None without.  *relative*: prices as a share of the
    last week's mean.
    """
    need = ["p_week", "p_last", "p_week_mean", "p_month_mean"]
    need += [f"{rl}_rl", f"{rl}_rl_week"] if rl else []
    train = train.dropna(subset=need)
    valid = test[need].notna().all(axis=1).to_numpy()
    scale: float | np.ndarray = 1.0
    if relative:
        train, _ = _relative(train)
        test, scale = _relative(test)
    out = np.full(len(test), np.nan)
    knots = (np.quantile(train[f"{rl}_rl"] / 1000.0, [0.5, 0.75, 0.9])
             if rl and hinges else np.array([]))
    hour_train, hour_test = train["tod"].to_numpy() // 4, test["tod"].to_numpy() // 4
    for hour in range(24):
        a = _linear_design(train[hour_train == hour], knots, rl, calendar)
        y = train["y"].to_numpy()[hour_train == hour]
        mu, sd = a.mean(axis=0), a.std(axis=0)
        mu[0], sd[0] = 0.0, 1.0
        sd[sd == 0] = 1.0
        z = (a - mu) / sd
        penalty = ridge * np.eye(z.shape[1])
        penalty[0, 0] = 0.0
        coef = np.linalg.solve(z.T @ z + penalty, z.T @ y)
        sel = (hour_test == hour) & valid
        if sel.any():
            out[sel] = ((_linear_design(test[sel], knots, rl, calendar) - mu) / sd) @ coef
    return out * scale


def baselines(frame: pd.DataFrame) -> dict[str, np.ndarray]:
    last, mean = frame["p_last"].to_numpy(), frame["p_last_mean"].to_numpy()
    return {
        "today: last day at half swing": mean + ESTIMATED_PRICE_WEIGHT * (last - mean),
        "last day as it was": last,
        "same weekday last week": frame["p_same_weekday"].to_numpy(),
        "mean of the last 7 days": frame["p_week"].to_numpy(),
    }


# ---------------------------------------------------------------------------
# Scores


def spread_capture(day_tod: pd.DataFrame, pred: str, n: int = 16) -> float:
    """Share of the best possible spread a plan on the forecast gets.

    Per day: buy in the *n* quarter hours the forecast calls cheapest, sell in
    the *n* it calls dearest, at the real prices; against doing so with the
    real prices known.
    """
    got = best = 0.0
    for _, g in day_tod.groupby("day"):
        y, p = g["y"].to_numpy(), g[pred].to_numpy()
        if len(y) < Q or np.isnan(p).any():
            continue
        order, ideal = np.argsort(p, kind="stable"), np.sort(y)
        got += y[order[-n:]].mean() - y[order[:n]].mean()
        best += ideal[-n:].mean() - ideal[:n].mean()
    return got / best if best else float("nan")


def score(res: pd.DataFrame, models: list[str]) -> pd.DataFrame:
    rows = []
    day_mean = res.groupby("day")["y"].transform("mean")
    spike_days = res.groupby("day")["y"].transform("max") >= 250.0
    for m in models:
        err = res[m] - res["y"]
        shape_err = (res[m] - res.groupby("day")[m].transform("mean")) - (res["y"] - day_mean)
        rows.append({
            "model": m,
            "MAE": err.abs().mean(),
            "RMSE": np.sqrt((err**2).mean()),
            "level MAE": err.groupby(res["day"]).mean().abs().mean(),
            "shape MAE": shape_err.abs().mean(),
            "MAE spike days": err[spike_days].abs().mean(),
            "spread captured": spread_capture(res, m),
        })
    return pd.DataFrame(rows).set_index("model")


# ---------------------------------------------------------------------------


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--zone", default="DE-LU")
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    ap.add_argument("--test-start", type=date.fromisoformat, default=date(2025, 12, 1))
    ap.add_argument("--refit-days", type=int, default=28)
    ap.add_argument("--max-lead", type=int, default=6)
    ap.add_argument("--power-model", choices=["gbm", "linear"], default="gbm",
                    help="how weather becomes load, wind and solar")
    ap.add_argument("--light", action="store_true", help="skip the gradient-boosting price models")
    ap.add_argument("--out", type=Path, help="directory for the per-slot results (parquet)")
    args = ap.parse_args()
    warnings.filterwarnings("ignore", category=FutureWarning)
    pd.set_option("display.width", 200, "display.float_format", "{:.1f}".format)

    entsoe = load_entsoe(args.cache, args.zone)
    weather = load_weather(args.cache)
    power = weather_to_power(entsoe, weather, args.power_model)

    price = to_days(entsoe["price"])
    entsoe_days = {k: to_days(v).reindex(price.index) for k, v in entsoe.items() if k != "price"}
    power_days = {lead: {k: to_days(f[k].astype(float)).reindex(price.index) for k in f}
                  for lead, f in power.items()}
    weather_days = {lead: {k: to_days(f[k]).reindex(price.index) for k in ("windp", "ghi", "temp")}
                    for lead, f in weather.items()}

    print(f"{args.zone}: prices {price.index[0]:%Y-%m-%d} … {price.index[-1]:%Y-%m-%d}, "
          f"test from {args.test_start}, refit every {args.refit_days} days\n")

    # How good is the weather-based residual load, per weather lead?
    rows = []
    test_idx = power[1].index[power[1].index >= pd.Timestamp(args.test_start, tz="UTC")]
    for lead in range(1, 8):
        row = {"weather lead (days)": lead}
        for k in ("load", "wind", "solar", "rl"):
            err = (power[lead][k] - entsoe[k]).reindex(test_idx)
            row[f"{k} MAE GW"] = err.abs().mean() / 1000.0
        row["rl corr"] = power[lead]["rl"].reindex(test_idx).astype(float).corr(
            entsoe["rl"].reindex(test_idx))
        rows.append(row)
    print("Residual load from the weather forecast vs. ENTSO-E day-ahead forecast\n")
    print(pd.DataFrame(rows).set_index("weather lead (days)").to_string(float_format="%.2f"), "\n")
    both = pd.concat([entsoe["price"], entsoe["rl"]], axis=1, keys=["p", "rl"]).dropna()
    both = both[both.index >= pd.Timestamp(args.test_start, tz="UTC")]
    print(f"correlation price ~ ENTSO-E day-ahead residual load (test period): "
          f"{both['p'].corr(both['rl']):.2f} (rank {both['p'].corr(both['rl'], method='spearman'):.2f})\n")

    test_start = pd.Timestamp(args.test_start)
    refits = pd.date_range(test_start, price.index[-1], freq=f"{args.refit_days}D")
    all_scores, results = [], {}
    for h in range(1, args.max_lead + 1):
        frame = build_features(h, price, entsoe_days, power_days, weather_days)
        frame = frame.dropna(subset=["y", "p_last", "p_week"])
        parts = []
        for start in refits:
            end = start + pd.Timedelta(days=args.refit_days)
            # Train on days whose price was published when the block starts.
            train = frame[frame["day"] < start - pd.Timedelta(days=1)]
            test = frame[(frame["day"] >= start) & (frame["day"] < end)].copy()
            if test.empty:
                continue
            for name, pred in baselines(test).items():
                test[name] = pred
            for name, kwargs in LINEAR_SETS.items():
                test[name] = linear(train, test, **kwargs)
            sets = {} if args.light else dict(GBM_SETS)
            if h == 2 and not args.light:
                sets.update(GBM_ABLATIONS)
            for name, (cols, relative) in sets.items():
                test[name] = gbm(train, test, cols, relative)
            parts.append(test)
        res = pd.concat(parts)
        models = [c for c in res.columns if c not in frame.columns]
        complete = res.dropna(subset=models)          # every model on the same slots
        results[h] = complete
        sc = score(complete, models)
        sc.insert(0, "days", complete["day"].nunique())
        print(f"── lead {h}: the {h}. day after the last published day ──\n")
        print(sc.to_string(formatters={"spread captured": "{:.0%}".format}), "\n", flush=True)
        all_scores.append(sc.assign(lead=h))
        if args.out:
            args.out.mkdir(parents=True, exist_ok=True)
            complete[["day", "tod", "y", *models]].to_parquet(args.out / f"lead{h}.parquet")

    table = pd.concat(all_scores).reset_index()
    for metric in ("MAE", "shape MAE", "spread captured"):
        wide = table.pivot(index="model", columns="lead", values=metric)
        wide = wide.loc[[m for m in all_scores[0].index if m in wide.index]]
        fmt = "{:.0%}".format if metric == "spread captured" else "{:.1f}".format
        print(f"{metric} per lead (EUR/MWh)\n" if metric != "spread captured"
              else "Spread captured per lead\n")
        print(wide.to_string(float_format=fmt), "\n")

    # Error band of the best light model per lead, by month and on the last days.
    rows = []
    for h, res in results.items():
        err = res[BEST] - res["y"]
        rows.append({"lead": h, "P10": err.quantile(0.1), "P25": err.quantile(0.25),
                     "median": err.median(), "P75": err.quantile(0.75), "P90": err.quantile(0.9)})
    print(f"Error band of '{BEST}' (forecast − real, EUR/MWh)\n")
    print(pd.DataFrame(rows).set_index("lead").to_string(), "\n")
    if 2 in results:
        res = results[2]
        base = "today: last day at half swing"
        month = res["day"].dt.to_period("M")
        by_month = pd.DataFrame({
            "today's repeat": (res[base] - res["y"]).abs().groupby(month).mean(),
            "model": (res[BEST] - res["y"]).abs().groupby(month).mean(),
            "mean price": res["y"].groupby(month).mean(),
        })
        print("Lead 2, MAE per month (EUR/MWh)\n")
        print(by_month.to_string(), "\n")
        last = res[res["day"] >= res["day"].max() - pd.Timedelta(days=9)].groupby("day")
        print("Lead 2, the last days: daily mean / maximum (EUR/MWh)\n")
        print(pd.DataFrame({
            "real mean": last["y"].mean(), "real max": last["y"].max(),
            "repeat mean": last[base].mean(), "repeat max": last[base].max(),
            "model mean": last[BEST].mean(), "model max": last[BEST].max(),
        }).to_string(float_format="%.0f"), "\n")

if __name__ == "__main__":
    main()
