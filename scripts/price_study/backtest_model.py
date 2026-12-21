"""Walk-forward backtest of the shipped model (``nornwatt.core.learning.price_model``) on the study's cache.

Unlike ``study.py`` nothing here sees the future: both regressions are refitted
every ``--refit-days`` days on the days before, as the add-on does.

Usage::

    uv run --with scikit-learn --with holidays --with pyarrow \
        python scripts/price_study/backtest_model.py
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

import holidays
import numpy as np
import pandas as pd
from fetch import DEFAULT_CACHE
from study import load_entsoe, load_weather, to_days

from nornwatt.core.learning import price_model
from nornwatt.core.learning.price_model import (
    PowerModel,
    PriceModel,
    day_features,
    weekly_mean,
)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--zone", default="DE-LU")
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    ap.add_argument("--test-start", type=date.fromisoformat, default=date(2025, 12, 1))
    ap.add_argument("--refit-days", type=int, default=28)
    ap.add_argument("--max-lead", type=int, default=4)
    ap.add_argument("--low-knots", type=float, nargs="*",
                    help="try other residual-load quantiles for the surplus bend")
    ap.add_argument("--high-knots", type=float, nargs="*")
    ap.add_argument("--oracle-load", action="store_true",
                    help="ENTSO-E's load forecast instead of the load from the weather: "
                         "what a perfect load estimate would give")
    args = ap.parse_args()
    if args.low_knots is not None:
        price_model.LOW_KNOT_QUANTILES = tuple(args.low_knots)
    if args.high_knots is not None:
        price_model.KNOT_QUANTILES = tuple(args.high_knots)

    entsoe = load_entsoe(args.cache, args.zone)
    weather = load_weather(args.cache)
    price_df = to_days(entsoe["price"])
    index = price_df.index
    days = [d.date() for d in index]
    price = price_df.to_numpy()
    da = {k: to_days(entsoe[k]).reindex(index).to_numpy() for k in ("load", "wind", "solar")}
    wind_cols = [c for c in weather[1] if c.startswith("windp_")]
    solar_cols = [c for c in weather[1] if c.startswith("ghi_")]
    tensor = {
        lead: np.stack([to_days(frame[c]).reindex(index).to_numpy()
                        for c in [*wind_cols, *solar_cols, "temp"]], axis=2)
        for lead, frame in weather.items() if lead >= 1
    }
    hol = holidays.Germany(years=sorted({d.year for d in days}))
    feats = day_features(days, lambda d: d in hol, days[0])

    start = days.index(args.test_start)
    errors: dict[tuple[int, str], list[np.ndarray]] = {}
    by_type: dict[tuple[int, str], list[tuple[float, float]]] = {}
    for block in range(start, len(days), args.refit_days):
        known = block - 1                       # last day published when the block starts
        power = PowerModel.fit(tensor[1][:known], feats[:known], da["load"][:known],
                               da["wind"][:known], da["solar"][:known],
                               n_wind=len(wind_cols), n_solar=len(solar_cols))
        assert power is not None
        ref = power.predict(tensor[1], feats)["residual"]
        by_lead = {}
        for h in range(1, args.max_lead + 1):
            pred = power.predict(tensor[h + 1], feats)
            by_lead[h] = ((da["load"] - pred["wind"] - pred["solar"]) if args.oracle_load
                          else pred["residual"])
        if args.oracle_load:
            fresh = power.predict(tensor[1], feats)
            ref = da["load"] - fresh["wind"] - fresh["solar"]
        model = PriceModel.fit(price[:known], ref[:known], {h: r[:known] for h, r in by_lead.items()})
        assert model is not None
        for target in range(block, min(block + args.refit_days, len(days))):
            real = price[target]
            if np.isnan(real).any():
                continue
            for h in range(1, args.max_lead + 1):
                last = target - h
                hist = price[max(0, last - 27) : last + 1]
                est = model.predict(h, hist, ref[max(0, last - 6) : last + 1], by_lead[h][target])
                fallback = weekly_mean(hist)
                if est is None or fallback is None:
                    continue
                mean = np.nanmean(hist[-1])
                errors.setdefault((h, "today: last day at half swing"), []).append(
                    mean + 0.5 * (hist[-1] - mean) - real)
                errors.setdefault((h, "mean of the last 7 days"), []).append(fallback - real)
                errors.setdefault((h, "model"), []).append(est.price - real)
                errors.setdefault((h, "inside the band"), []).append(
                    ((real >= est.low) & (real <= est.high)).astype(float))
                kind = ("holiday" if days[target] in hol and days[target].weekday() < 6
                        else ("Sunday", "Saturday", "workday")[
                            0 if days[target].weekday() == 6 else 1 if days[target].weekday() == 5 else 2])
                by_type.setdefault((h, kind), []).append((np.abs(est.price - real).sum(), real.sum()))
                midday = slice(40, 64)
                summer = "summer" if 4 <= days[target].month <= 9 else "winter"
                by_type.setdefault((h, f"{summer} 10-16h"), []).append(
                    (np.abs(est.price - real)[midday].sum(), real[midday].sum()))
    rows = {}
    for (h, name), errs in errors.items():
        e = np.concatenate(errs)
        rows.setdefault(name, {})[h] = 100 * e.mean() if name == "inside the band" else np.abs(e).mean()
    print(f"{args.zone}: MAE in EUR/MWh per lead, {len(errors[(1, 'model')])} test days "
          f"from {args.test_start}; 'inside the band' in %\n")
    print(pd.DataFrame(rows).T.to_string(float_format="%.1f"))
    kinds: dict[str, dict[int, float]] = {}
    for (h, kind), pairs in by_type.items():
        kinds.setdefault(kind, {})[h] = 100 * sum(p[0] for p in pairs) / sum(p[1] for p in pairs)
    print("\nmodel error in % of the mean price, by kind of day\n")
    print(pd.DataFrame(kinds).T.sort_index().to_string(float_format="%.1f"))


if __name__ == "__main__":
    main()
