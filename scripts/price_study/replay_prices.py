"""Replay past days with other estimated prices (#205, with the replay of #68).

Reads the plans a running Nornwatt recorded (their inputs, kept about a week)
and the measured power through its API (read-only), then runs the window again
once per way of estimating the prices beyond the published ones: the planner
makes every recorded plan again with those estimates and the batteries follow
it on the measured house (``nornwatt.replay.simulate``).  Cars and other loads
stay as measured.

* ``repeat``  — what was recorded: the last day at half its swing
* ``weekly``  — the mean of the last week per time of day
* ``model``   — the learned model (``core/learning/price_model.py``), fitted on the days before the window
* ``auction`` — the earlier auction where it existed (assumed known from 10:30 on working days,
                on Fridays for Saturday to Monday), else the model: what the forecast ships
* ``perfect`` — the prices as they were published later (an upper bound)

Usage::

    uv run --with scikit-learn --with holidays --with pyarrow --with pyyaml \
        python scripts/price_study/replay_prices.py --url http://<nornwatt>:8088 \
        --from 2026-12-01T06:00 --to 2026-12-04T18:00

The API token is ``nornwatt_api_token`` of the secrets file; spot prices and
weather come from the study cache (``fetch.py``).
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import gzip
import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import holidays
import httpx
import numpy as np
import pandas as pd
import yaml
from fetch import DEFAULT_CACHE, DEFAULT_SECRETS
from study import load_entsoe, load_weather, to_days

from nornwatt.core.learning.price_model import (
    PowerModel,
    PriceModel,
    day_features,
    fit_tariff_mapping,
    weekly_mean,
)
from nornwatt.core.models import EnergyPlan, ForecastPoint, ForecastQuantity
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.replay.inputs import load_inputs
from nornwatt.replay.run import Overrides, simulate
from nornwatt.replay.source import Measured, Snapshot

TZ = ZoneInfo("Europe/Berlin")
QUARTER = timedelta(minutes=15)


class ApiSource:
    """A ``ReplaySource`` over a running Nornwatt's API, cached on disk."""

    def __init__(self, url: str, token: str, cache: Path, every: timedelta) -> None:
        self.name = url
        self._http = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"},
                                  timeout=120)
        self._cache = cache
        self._every = every
        cache.mkdir(parents=True, exist_ok=True)

    def _get(self, key: str, path: str, params: dict) -> object:
        file = self._cache / f"{key}.json.gz"
        if file.exists():
            return json.loads(gzip.decompress(file.read_bytes()))
        resp = self._http.get(path, params=params)
        resp.raise_for_status()
        file.write_bytes(gzip.compress(resp.content))
        return resp.json()

    def snapshot_times(self, start: datetime, end: datetime) -> list[datetime]:
        key = f"snapshots_{start:%Y%m%dT%H%M}_{end:%Y%m%dT%H%M}"
        listing = self._get(key, "/api/plan/snapshots",
                            {"start": start.isoformat(), "end": end.isoformat()})
        times = sorted(datetime.fromisoformat(s["created_at"]) for s in listing["snapshots"]  # type: ignore[index]
                       if s.get("inputs"))
        picked: list[datetime] = []
        for t in times:                       # one plan per *every*: the others change little
            if not picked or t - picked[-1] >= self._every:
                picked.append(t)
        return picked

    def snapshot(self, created_at: datetime) -> Snapshot:
        inputs = self._get(f"inputs_{created_at.astimezone(UTC):%Y%m%dT%H%M%S}",
                           "/api/plan/snapshot/inputs", {"at": created_at.isoformat()})
        return Snapshot(created_at, False, EnergyPlan(created_at=created_at), inputs)  # type: ignore[arg-type]

    def history(self, device_id: str, start: datetime, end: datetime) -> dict[datetime, Measured]:
        out: dict[datetime, Measured] = {}
        t = start
        while t < end:                        # the API gives 5-minute rows for up to 3 days
            stop = min(t + timedelta(days=2), end)
            body = self._get(f"history_{device_id}_{t:%Y%m%dT%H%M}_{stop:%Y%m%dT%H%M}", "/api/history", {
                "device_ids": device_id, "start": t.isoformat(), "end": stop.isoformat(),
                "resolution": "5m"})
            for row in body["measurements"].get(device_id, []):  # type: ignore[index]
                ts = datetime.fromisoformat(row["t"]).astimezone(UTC)
                if start <= ts < end:
                    out[ts] = Measured(row.get("power_w"), row.get("soc_pct"))
            t = stop
        return out


class Estimator:
    """Spot price estimates as they could have been made at a past moment (EUR/MWh per day)."""

    def __init__(self, cache: Path, zone: str, fit_before: date, max_lead: int = 3) -> None:
        entsoe = load_entsoe(cache, zone)
        weather = load_weather(cache)
        price = to_days(entsoe["price"])
        self.days = [d.date() for d in price.index]
        self.price = price.to_numpy().copy()
        seq = pd.read_parquet(cache / "seq_compare.parquet")
        self.early = to_days(seq[2].dropna()).reindex(price.index).to_numpy()
        # The cache's price series fills a day without a result from the earlier
        # auction: only days the result exists for count as published.
        result = to_days(seq[1].dropna()).reindex(price.index).to_numpy()
        only_early = ~np.isnan(self.early).any(axis=1) & np.isnan(result).any(axis=1)
        self.price[only_early] = np.nan
        wind = [c for c in weather[1] if c.startswith("windp_")]
        solar = [c for c in weather[1] if c.startswith("ghi_")]
        tensor = {lead: np.stack([to_days(f[c]).reindex(price.index).to_numpy()
                                  for c in [*wind, *solar, "temp"]], axis=2)
                  for lead, f in weather.items() if lead >= 1}
        hol = holidays.Germany(years=sorted({d.year for d in self.days}))
        feats = day_features(self.days, lambda d: d in hol, self.days[0])
        known = self.days.index(fit_before)
        da = {k: to_days(entsoe[k]).reindex(price.index).to_numpy() for k in ("load", "wind", "solar")}
        power = PowerModel.fit(tensor[1][:known], feats[:known], da["load"][:known],
                               da["wind"][:known], da["solar"][:known],
                               n_wind=len(wind), n_solar=len(solar))
        assert power is not None
        self.ref = power.predict(tensor[1], feats)["residual"]
        self.by_lead = {h: power.predict(tensor[h + 1], feats)["residual"]
                        for h in range(1, max_lead + 1)}
        model = PriceModel.fit(self.price[:known], self.ref[:known],
                               {h: r[:known] for h, r in self.by_lead.items()})
        assert model is not None
        self.model = model

    def day(self, kind: str, target: date, last_published: date, now: datetime) -> np.ndarray | None:
        i, last = self.days.index(target), self.days.index(last_published)
        lead = i - last
        hist = self.price[max(0, last - 27) : last + 1]
        if kind == "perfect":
            return None if np.isnan(self.price[i]).any() else self.price[i]
        if kind == "weekly":
            return weekly_mean(hist)
        if kind == "auction" and not np.isnan(self.early[i]).any() and self._auction_known(target, now):
            return self.early[i]
        est = self.model.predict(lead, hist, self.ref[max(0, last - 6) : last + 1],
                                 self.by_lead[lead][i]) if lead in self.by_lead else None
        return est.price if est is not None else weekly_mean(hist)

    @staticmethod
    def _auction_known(target: date, now: datetime) -> bool:
        """Held at about 10:15 on working days for every day up to the next working day."""
        local = now.astimezone(TZ)
        held = local.date()
        if local.weekday() >= 5 or (local.hour, local.minute) < (10, 30):
            held -= timedelta(days=1)
            while held.weekday() >= 5:
                held -= timedelta(days=1)
        covers = held + timedelta(days=1)
        while covers.weekday() >= 5:
            covers += timedelta(days=1)
        return target <= covers


def price_transform(kind: str, estimator: Estimator, truth: dict[datetime, float],
                    spot: dict[datetime, float]) -> Callable[[OptimizationContext], OptimizationContext]:
    """Replaces the estimated prices of a recorded plan's inputs."""

    def tod_s(ts: datetime) -> int:
        lt = ts.astimezone(TZ)
        return lt.hour * 3600 + lt.minute * 60

    def transform(context: OptimizationContext) -> OptimizationContext:
        points = sorted(context.forecasts.get(ForecastQuantity.PRICE, []), key=lambda p: p.timestamp)
        published = [p for p in points if p.timestamp in truth
                     and abs(truth[p.timestamp] - p.value) < 1e-6]
        if not published or len(published) == len(points):
            return context
        last_ts = published[-1].timestamp
        pairs = [(tod_s(p.timestamp), spot[p.timestamp], p.value) for p in published
                 if p.timestamp in spot]
        mapping = fit_tariff_mapping(pairs)
        if mapping is None:
            return context
        last_day = last_ts.astimezone(TZ).date()
        rows: dict[date, np.ndarray | None] = {}
        out: list[ForecastPoint] = []
        for p in points:
            if p.timestamp <= last_ts:
                out.append(p)
                continue
            local = p.timestamp.astimezone(TZ)
            if local.date() not in rows:
                rows[local.date()] = estimator.day(kind, local.date(), last_day, context.now)
            row = rows[local.date()]
            if row is None:
                out.append(p)                   # nothing better known: as recorded
                continue
            value = mapping.apply(float(row[local.hour * 4 + local.minute // 15]) / 1000.0,
                                  tod_s(p.timestamp))
            out.append(ForecastPoint(timestamp=p.timestamp, value=value))
        forecasts = dict(context.forecasts)
        forecasts[ForecastQuantity.PRICE] = out
        return dataclasses.replace(context, forecasts=forecasts)

    return transform


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", required=True, help="the Nornwatt to read the recorded plans from")
    ap.add_argument("--from", dest="start", required=True, type=datetime.fromisoformat)
    ap.add_argument("--to", dest="end", required=True, type=datetime.fromisoformat)
    ap.add_argument("--zone", default="DE-LU")
    ap.add_argument("--every-minutes", type=int, default=60, help="replan this often")
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    ap.add_argument("--secrets", type=Path, default=DEFAULT_SECRETS)
    ap.add_argument("--kinds", nargs="*", default=["repeat", "weekly", "model", "auction", "perfect"])
    args = ap.parse_args()
    start = args.start.replace(tzinfo=args.start.tzinfo or TZ).astimezone(UTC)
    end = args.end.replace(tzinfo=args.end.tzinfo or TZ).astimezone(UTC)
    token = yaml.safe_load(args.secrets.read_text())["nornwatt_api_token"]
    source = ApiSource(args.url, token, args.cache / "replay", timedelta(minutes=args.every_minutes))

    # What each slot really cost: its price in the last plan made before it.
    truth: dict[datetime, float] = {}
    times = source.snapshot_times(start - timedelta(hours=6), end)
    for created in times:
        context, _site = load_inputs(source.snapshot(created).inputs or {})
        day_end = (created.astimezone(TZ) + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        for p in context.forecasts.get(ForecastQuantity.PRICE, []):
            if p.timestamp < day_end:           # today's prices are always published
                truth[p.timestamp] = p.value
    estimator = Estimator(args.cache, args.zone, start.astimezone(TZ).date())
    spot = {}
    for d, row in zip(estimator.days, estimator.price):
        base = datetime(d.year, d.month, d.day, tzinfo=TZ)
        if d >= start.astimezone(TZ).date() - timedelta(days=2) and not np.isnan(row).any():
            spot.update({(base + i * QUARTER).astimezone(UTC): float(v) / 1000.0
                         for i, v in enumerate(row)})
    # The days after the last plan: the tariff's prices from the spot prices.
    mapping = fit_tariff_mapping([(0, spot[t], v) for t, v in truth.items() if t in spot])
    if mapping is not None:
        truth.update({t: mapping.apply(s, 0) for t, s in spot.items() if t not in truth})
    print(f"{len(times)} plans from {times[0]:%d.%m. %H:%M} to {times[-1]:%d.%m. %H:%M} UTC, "
          f"replanned every {args.every_minutes} min; {len(truth)} slots with a known price\n")

    rows = {}
    for kind in args.kinds:
        overrides = Overrides() if kind == "repeat" else Overrides(
            transform=price_transform(kind, estimator, truth, spot))
        result = await simulate(source, start, end, overrides)
        sim = result.simulated
        rows[kind] = {
            "grid cost €": sim.grid_cost, "import kWh": sim.import_kwh, "export kWh": sim.export_kwh,
            "stored at end kWh": sum(sim.stored_end_kwh.values()),
            "saving €": sim.savings["saving"], "plans": result.plans,
        }
        if kind == args.kinds[0]:
            real = result.real
            rows = {"as it really ran": {
                "grid cost €": real.grid_cost, "import kWh": real.import_kwh,
                "export kWh": real.export_kwh, "stored at end kWh": sum(real.stored_end_kwh.values()),
                "saving €": real.savings["saving"], "plans": len(times)}, **rows}
        print(f"{kind}: done ({len(result.skipped)} plans failed)", flush=True)
    table = pd.DataFrame(rows).T
    # Energy left in the batteries at the end is worth what it would cost to buy again.
    mean_price = float(np.mean([v for t, v in truth.items() if start <= t < end]))
    base = table.loc[args.kinds[0]]
    table["cost incl. stored €"] = table["grid cost €"] - (
        table["stored at end kWh"] - base["stored at end kWh"]) * mean_price
    table["vs. repeat €"] = table["cost incl. stored €"] - table.loc[args.kinds[0], "cost incl. stored €"]
    print(f"\n{start.astimezone(TZ):%d.%m. %H:%M} to {end.astimezone(TZ):%d.%m. %H:%M}, "
          f"mean import price {mean_price * 100:.1f} ct/kWh\n")
    print(table.to_string(float_format="%.2f"))


if __name__ == "__main__":
    asyncio.run(main())
