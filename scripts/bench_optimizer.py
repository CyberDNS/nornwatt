"""Benchmark the MILP optimizer on synthetic houses (#72).

Each scenario is a 48 h plan in 15-minute steps (192 steps) plus a 48 h
outlook in hourly steps, on made-up but plausible prices, PV and load.  A
run makes ``--plans`` plans one after the other, each 15 minutes later than
the one before and starting from the state of charge the previous plan
planned for that moment, with one optimizer — as the server re-plans.

    uv run python scripts/bench_optimizer.py                     # all scenarios
    uv run python scripts/bench_optimizer.py large --plans 8
    uv run python scripts/bench_optimizer.py --gap-abs 0.01 --no-warm

Scenarios:
  current   2 batteries, 1 threshold device, 1 car, heat pump on its own tariff
            (the shape of the real house)
  large     4 batteries, 3 cars, 3 threshold devices, heat pump on its own tariff
  negative  the current house on a day with negative prices at midday

Prints one line per plan (solve statistics, ``EnergyPlan.solve``) and per
scenario p50 / p95 / max of the solve time and the time-limit hits.  ``--json``
writes everything.  Times depend on the machine: compare runs made on the same
one.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from nornwatt.assets.ev import build_goal_from_parts
from nornwatt.core.models import (
    DeviceState,
    EnergyPlan,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.optimizer import OptimizationContext, SecondaryTariffLoad
from nornwatt.plugins.flat_rate.tariff import FlatRateTariff
from nornwatt.plugins.milp_highs import MilpHigsOptimizer

STEP = timedelta(minutes=15)
HORIZON = timedelta(hours=48)
OUTLOOK = timedelta(hours=48)
#: Local winter-ish day in UTC: 07:00 UTC is 08:00 in Central Europe.
START = datetime(2026, 4, 14, 14, 0, tzinfo=UTC)
EXPORT_PRICE = 0.08
HEAT_PUMP_PRICE = 0.24


# ── synthetic profiles ─────────────────────────────────────────────────────

def _rng(t: datetime, salt: int) -> random.Random:
    return random.Random(int(t.timestamp()) * 7 + salt)


def _hour(t: datetime) -> float:
    """Local hour of day (UTC+1)."""
    return ((t.hour + 1) % 24) + t.minute / 60.0


def _price(t: datetime, rng: random.Random, negative: bool) -> float:
    """Day-ahead-like price (€/kWh incl. fees): morning and evening peaks,
    a midday dip; on a negative day the midday spot goes below zero and the
    fees are not charged on it (dynamic tariffs pass negative prices on)."""
    h = _hour(t)
    day = (t - START).days
    spot = (0.09 + 0.06 * math.exp(-((h - 8.0) ** 2) / 3.0)
            + 0.10 * math.exp(-((h - 19.0) ** 2) / 4.0)
            - 0.05 * math.exp(-((h - 13.5) ** 2) / 6.0)
            + 0.02 * math.sin(day * 1.7) + rng.uniform(-0.01, 0.01))
    if negative:
        spot -= 0.16 * math.exp(-((h - 13.5) ** 2) / 5.0)
        if spot < 0:
            return round(spot, 4)
    return round(spot + 0.17, 4)


def _pv_kw(t: datetime, peak_kw: float, day_factor: list[float]) -> float:
    h = _hour(t)
    shape = max(0.0, math.cos((h - 13.0) / 7.0 * math.pi / 2.0)) if 6.0 <= h <= 20.0 else 0.0
    return round(peak_kw * shape ** 1.5 * day_factor[(t - START).days % len(day_factor)], 3)


def _house_kw(t: datetime, rng: random.Random) -> float:
    h = _hour(t)
    return round(0.35 + 0.5 * math.exp(-((h - 7.5) ** 2) / 2.0)
                 + 1.1 * math.exp(-((h - 19.0) ** 2) / 5.0)
                 + 0.3 * math.exp(-((h - 12.5) ** 2) / 2.0) + rng.uniform(0.0, 0.25), 3)


def _heat_pump_kw(t: datetime) -> float:
    h = _hour(t)
    return round(0.6 + 0.9 * math.exp(-((h - 6.0) ** 2) / 6.0) + 0.5 * math.exp(-((h - 21.0) ** 2) / 8.0), 3)


# ── scenarios ──────────────────────────────────────────────────────────────

@dataclass
class Scenario:
    name: str
    batteries: list[StorageConstraints]
    #: (asset id, chargepoint, capacity kWh, SoC %, target SoC %, hours until the target)
    cars: list[tuple[str, str, float, float, float, float]]
    threshold: list[ThresholdConstraints]
    pv_peak_kw: float = 9.0
    negative: bool = False
    soc: dict[str, float] = field(default_factory=dict)
    measured: dict[str, float] = field(default_factory=dict)


def _battery(device_id: str, kwh: float, kw: float, eff: float, price: float, **kw_args: Any) -> StorageConstraints:
    return StorageConstraints(
        device_id=device_id, capacity_kwh=kwh, max_charge_kw=kw, max_discharge_kw=kw,
        charge_efficiency=eff, discharge_efficiency=eff, min_soc_pct=10.0, max_soc_pct=100.0,
        purchase_price_eur=price, cycle_life=6000, **kw_args,
    )


def _cooler(device_id: str, rated_kw: float, bottom: float, top: float, active: float, drift: float,
            direction: str = "reduces", runtime_h: float = 0.25) -> ThresholdConstraints:
    return ThresholdConstraints(
        device_id=device_id, bottom_threshold=bottom, top_threshold=top, direction=direction,
        rated_power_kw=rated_kw, active_rate_per_h=active, drift_rate_per_h=drift,
        min_runtime_h=runtime_h, min_offtime_h=runtime_h, unit="°C",
    )


def _days_estimated(ts: datetime, now: datetime) -> int:
    """Whole days since the prices became estimates (from 0:00 UTC after
    *now*'s day); −1 for a published price."""
    first = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return -1 if ts < first else (ts - first) // timedelta(days=1)


def scenarios() -> dict[str, Scenario]:
    current = Scenario(
        name="current",
        batteries=[
            _battery("sma", 7.4, 3.0, 0.95, 4000.0, self_consumption_w=25.0),
            _battery("zendure", 7.6, 1.2, 0.90, 2500.0),
        ],
        cars=[("car1", "cp1", 77.0, 35.0, 80.0, 16.0)],
        threshold=[_cooler("aquarium", 0.15, 24.5, 26.0, 1.2, 0.4)],
        soc={"sma": 30.0, "zendure": 50.0},
        measured={"aquarium": 25.3},
    )
    large = Scenario(
        name="large",
        batteries=[
            _battery("sma", 7.4, 3.0, 0.95, 4000.0, self_consumption_w=25.0),
            _battery("zendure", 7.6, 1.2, 0.90, 2500.0),
            _battery("garage", 10.0, 5.0, 0.95, 5000.0),
            _battery("attic", 5.0, 2.5, 0.92, 2200.0, no_grid_charge=True),
        ],
        cars=[
            ("car1", "cp1", 77.0, 35.0, 80.0, 16.0),
            ("car2", "cp2", 40.0, 50.0, 90.0, 20.0),
            ("car3", "cp3", 60.0, 20.0, 70.0, 40.0),
        ],
        threshold=[
            _cooler("aquarium", 0.15, 24.5, 26.0, 1.2, 0.4),
            _cooler("freezer", 0.12, -22.0, -16.0, 6.0, 1.5, runtime_h=0.5),
            _cooler("water_heater", 2.0, 45.0, 60.0, 12.0, 1.0, direction="increases", runtime_h=0.5),
        ],
        pv_peak_kw=14.0,
        soc={"sma": 30.0, "zendure": 50.0, "garage": 20.0, "attic": 60.0},
        measured={"aquarium": 25.3, "freezer": -19.0, "water_heater": 52.0},
    )
    negative = Scenario(**{**current.__dict__, "name": "negative", "negative": True})
    return {"current": current, "large": large, "negative": negative}


@dataclass
class State:
    """What a plan starts from; each next plan starts where the previous one
    planned to be (so its decisions still fit, as live)."""

    soc: dict[str, float]
    car_soc: dict[str, float]
    measured: dict[str, float]
    running: dict[str, tuple[bool, datetime]] = field(default_factory=dict)


def initial_state(sc: Scenario) -> State:
    return State(dict(sc.soc), {cp: soc for _, cp, _, soc, _, _ in sc.cars}, dict(sc.measured))


def context_at(sc: Scenario, now: datetime, state: State) -> OptimizationContext:
    """The scenario's context for a plan made at *now*."""
    n = int((HORIZON + OUTLOOK) / STEP) + 8
    base = now.replace(minute=now.minute - now.minute % 15, second=0, microsecond=0)
    times = [base + STEP * i for i in range(n)]
    # Profiles depend on the time alone: every plan of a run sees the same ones.
    prices = [ForecastPoint(timestamp=t, value=_price(t, _rng(t, 1), sc.negative)) for t in times]
    days = [1.0, 0.45, 0.8, 0.6]
    pv = [ForecastPoint(timestamp=t, value=_pv_kw(t, sc.pv_peak_kw, days)) for t in times]
    house = [_house_kw(t, _rng(t, 2)) for t in times]
    hp = [_heat_pump_kw(t) for t in times]
    consumption = [ForecastPoint(timestamp=t, value=round(a + b, 3))
                   for t, a, b in zip(times, house, hp, strict=True)]
    states: dict[str, DeviceState] = {
        b.device_id: DeviceState(device_id=b.device_id, soc_pct=state.soc[b.device_id]) for b in sc.batteries
    }
    goals = []
    for asset, cp, kwh, _, target, hours in sc.cars:
        car_soc = state.car_soc[cp]
        target_by = START + timedelta(hours=hours)
        while target_by <= now + timedelta(hours=2):
            target_by += timedelta(hours=24)
        goals.append(build_goal_from_parts(
            asset_id=asset, device_id=cp, capacity_kwh=kwh, max_charge_kw=11.0, min_charge_kw=4.14,
            charge_limit_soc_pct=100.0, target_soc_pct=target, target_by=target_by, charge_curve=[],
            current_soc_pct=car_soc, connected=True, now=now,
        ))
        states[cp] = DeviceState(device_id=cp, soc_pct=car_soc, available=True)
    for tc in sc.threshold:
        states[tc.device_id] = DeviceState(device_id=tc.device_id,
                                           extra={"measured_value": state.measured[tc.device_id]})
    return OptimizationContext(
        device_states=states,
        storage_constraints=list(sc.batteries),
        threshold_constraints=list(sc.threshold),
        tariffs={"grid": FlatRateTariff("grid", 0.30),
                 "feed_in": FlatRateTariff("feed_in", EXPORT_PRICE, direction="export")},
        feed_in_tariff_id="feed_in",
        forecasts={ForecastQuantity.PRICE: prices, ForecastQuantity.CONSUMPTION: consumption,
                   ForecastQuantity.PV_GENERATION: pv},
        horizon=HORIZON,
        outlook=OUTLOOK,
        # The prices from the next day on are estimates with a range that
        # widens by the day (see --caution).
        price_low=[ForecastPoint(timestamp=p.timestamp, value=p.value - 0.05 - 0.01 * d)
                   for p in prices if (d := _days_estimated(p.timestamp, now)) >= 0],
        price_high=[ForecastPoint(timestamp=p.timestamp, value=p.value + 0.07 + 0.015 * d)
                    for p in prices if (d := _days_estimated(p.timestamp, now)) >= 0],
        battery_cost_basis={b.device_id: 0.22 for b in sc.batteries},
        threshold_state_since=dict(state.running),
        ev_charging_goals=goals,
        secondary_loads=[SecondaryTariffLoad(
            tariff_id="heatpump",
            load=[ForecastPoint(timestamp=t, value=v) for t, v in zip(times, hp, strict=True)],
            prices=[ForecastPoint(timestamp=t, value=HEAT_PUMP_PRICE) for t in times],
        )],
        now=now,
    )


def _next_state(plan: EnergyPlan, state: State, sc: Scenario, now: datetime) -> State:
    """Where the plan expects the house after its first slot."""
    if not plan.flows:
        return state
    caps = {b.device_id: b.capacity_kwh for b in sc.batteries}
    first = plan.flows[0]
    soc = {b: round(100.0 * kwh / caps[b], 2) for b, kwh in first.stored_kwh.items()}
    car_soc = dict(state.car_soc)
    for _, cp, kwh, *_ in sc.cars:
        car_soc[cp] = min(100.0, car_soc[cp] + 100.0 * first.ev_kw.get(cp, 0.0) * (first.hours or 0.25)
                          * 0.9 / kwh)
    measured = dict(state.measured)
    running = dict(state.running)
    for i in plan.intents:
        if i.timestep == first.timestep and i.device_id in measured:
            if i.stored_energy_kwh is not None:
                measured[i.device_id] = i.stored_energy_kwh
            on = i.power_kw > 0
            if running.get(i.device_id, (None,))[0] != on:
                running[i.device_id] = (on, now)
    return State(soc, car_soc, measured, running)


def _net_cost(plan: EnergyPlan) -> float:
    cost = 0.0
    for f in plan.flows:
        h = f.hours or 0.25
        cost += f.grid_import_kw * h * (f.import_price or 0.0) - f.grid_export_kw * h * (f.export_price or 0.0)
        cost += sum(kw * h * p for kw, p in zip(f.secondary_kw, f.secondary_prices, strict=False))
    end = plan.flows[-1].stored_kwh if plan.flows else {}
    return round(cost - 0.22 * sum(end.values()), 4)


async def run_scenario(sc: Scenario, plans: int, make: Callable[[], MilpHigsOptimizer],
                       out: Callable[[str], None]) -> list[dict[str, Any]]:
    optimizer = make()
    state = initial_state(sc)
    rows: list[dict[str, Any]] = []
    for k in range(plans):
        now = START + STEP * k + timedelta(seconds=30)
        ctx = context_at(sc, now, state)
        t0 = time.monotonic()
        try:
            plan = await optimizer.optimize(ctx)
        except RuntimeError as exc:   # no plan within the time limit
            wall = time.monotonic() - t0
            rows.append({"scenario": sc.name, "plan": k, "wall_s": round(wall, 3), "failed": str(exc),
                         "net_cost": None, "hit_time_limit": True, "binaries": 0})
            out(f"{sc.name:<9} {k:>3} {wall:>7.2f}  FAILED: no plan ({str(exc)[:60]})")
            continue
        wall = time.monotonic() - t0
        s = plan.solve
        assert s is not None
        row = {"scenario": sc.name, "plan": k, "wall_s": round(wall, 3), "net_cost": _net_cost(plan),
               **s.model_dump()}
        rows.append(row)
        out(f"{sc.name:<9} {k:>3} {wall:>7.2f} {s.build_s:>6.2f} {s.solve_s:>7.2f} {s.polish_s:>6.2f} "
            f"{s.variables:>6} {s.binaries:>5} {s.constraints:>6} "
            f"{(s.gap or 0) * 100:>7.3f} {s.gap_eur if s.gap_eur is not None else float('nan'):>8.4f} "
            f"{'yes' if s.hit_time_limit else '':>5} {_fmt_warm(s.warm_start):>5} {s.repair_rounds:>3} "
            f"{row['net_cost']:>9.3f}")
        state = _next_state(plan, state, sc, now)
    return rows


def _fmt_warm(w: bool | None) -> str:
    return "–" if w is None else "yes" if w else "no"


def _pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    values = sorted(values)
    return values[min(len(values) - 1, max(0, math.ceil(q * len(values)) - 1))]


def summary(rows: list[dict[str, Any]]) -> str:
    lines = [(f"{'scenario':<9} {'plans':>5} {'p50 s':>7} {'p95 s':>7} {'max s':>7} {'limit':>5} "
              f"{'binaries':>8} {'Σ net cost €':>12} {'failed':>6}")]
    for name in dict.fromkeys(r["scenario"] for r in rows):
        rs = [r for r in rows if r["scenario"] == name]
        walls = [r["wall_s"] for r in rs]
        lines.append(
            f"{name:<9} {len(rs):>5} {_pct(walls, 0.5):>7.2f} {_pct(walls, 0.95):>7.2f} "
            f"{max(walls):>7.2f} {sum(r['hit_time_limit'] for r in rs):>5} "
            f"{statistics.mean(r['binaries'] for r in rs):>8.0f} "
            f"{sum(r['net_cost'] or 0.0 for r in rs):>12.3f} {sum('failed' in r for r in rs):>6}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("scenario", nargs="*", help="current, large, negative (default: all)")
    parser.add_argument("--plans", type=int, default=6, help="plans per scenario, 15 min apart")
    parser.add_argument("--precision", type=float, default=0.5,
                        help="the optimizer's precision setting (default 0.5, the setting's default)")
    parser.add_argument("--gap-abs", type=float, default=None,
                        help="absolute gap floor in € (default: the optimizer's)")
    parser.add_argument("--no-polish", action="store_true", help="no LP re-solve with fixed binaries")
    parser.add_argument("--no-relax", action="store_true",
                        help="keep every battery direction binary")
    parser.add_argument("--no-warm", action="store_true", help="no warm start from the previous plan")
    parser.add_argument("--caution", type=float, default=0.0,
                        help="estimated_price_caution (0 … 1) for the estimated prices")
    parser.add_argument("--json", help="write every plan's figures to this file")
    args = parser.parse_args(argv)

    all_scenarios = scenarios()
    names = args.scenario or list(all_scenarios)
    unknown = [n for n in names if n not in all_scenarios]
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(unknown)}")

    def make() -> MilpHigsOptimizer:
        kwargs: dict[str, Any] = {
            "step_minutes": 15, "precision": args.precision, "outlook_step_minutes": 60,
            "polish": not args.no_polish, "relax_direction": not args.no_relax,
            "warm_start": not args.no_warm, "estimated_price_caution": args.caution,
        }
        if args.gap_abs is not None:
            kwargs["gap_abs_eur"] = args.gap_abs
        return MilpHigsOptimizer(**kwargs)

    print(f"{'scenario':<9} {'#':>3} {'wall s':>7} {'build':>6} {'solve':>7} {'polish':>6} "
          f"{'vars':>6} {'bin':>5} {'cons':>6} {'gap %':>7} {'gap €':>8} {'limit':>5} {'warm':>5} "
          f"{'rep':>3} {'net €':>9}")
    rows: list[dict[str, Any]] = []
    for name in names:
        rows += asyncio.run(run_scenario(all_scenarios[name], args.plans, make,
                                         lambda line: print(line, flush=True)))
    print()
    print(summary(rows))
    if args.json:
        Path(args.json).write_text(json.dumps({"args": vars(args), "plans": rows}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
