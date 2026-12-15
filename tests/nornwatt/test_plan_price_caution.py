"""Caution with estimated prices: a battery's grid purchase is planned only if
it still pays at the edges of the estimated prices' range."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from helpers.tariffs import site_tariffs

from nornwatt.assets.ev import build_goal_from_parts
from nornwatt.core.models import (
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.milp_highs import MilpHigsOptimizer
from nornwatt.plugins.milp_highs.optimizer import _edge_distance

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
HOURS = 12
PUBLISHED = 6          # hours 0–5 have published prices, 6–11 are estimated


def _hourly(values: list[float], start: datetime = NOW) -> list[ForecastPoint]:
    return [ForecastPoint(timestamp=start + timedelta(hours=h), value=v)
            for h, v in enumerate(values)]


def _ctx(prices: list[float], low: list[float] | None = None, high: list[float] | None = None,
         *, soc: float = 10.0, goal=None) -> OptimizationContext:
    """A 12-hour plan, 2 kW of load every hour; *low* / *high*: the range of
    the estimated hours (6–11)."""
    est = NOW + timedelta(hours=PUBLISHED)
    battery = StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
        min_soc_pct=10.0, max_soc_pct=95.0)
    return OptimizationContext(
        device_states={"bat": DeviceState(device_id="bat", soc_pct=soc),
                       "cp": DeviceState(device_id="cp", soc_pct=50.0, available=True)},
        storage_constraints=[battery],
        **site_tariffs(0.30, 0.0),
        forecasts={ForecastQuantity.PRICE: _hourly(prices),
                   ForecastQuantity.CONSUMPTION: _hourly([2.0] * HOURS)},
        horizon=timedelta(hours=HOURS), now=NOW,
        price_low=_hourly(low, est) if low else [],
        price_high=_hourly(high, est) if high else [],
        # Energy left at the end is worth little: only the trades count.
        battery_cost_basis={"bat": 0.05},
        ev_charging_goals=[goal] if goal is not None else [],
    )


async def _plan(ctx: OptimizationContext, caution: float):
    return await MilpHigsOptimizer(step_minutes=60, estimated_price_caution=caution).optimize(ctx)


def _kw(plan, sign: int, hours: range) -> float:
    """Charged (+1) or discharged (−1) kWh of the battery in *hours*."""
    return sum(max(0.0, sign * f.storage_kw) * f.hours
               for t, f in enumerate(plan.flows) if t in hours)


def _reason(plan, hour: int) -> str:
    ts = NOW + timedelta(hours=hour)
    return next(i.reason for i in plan.intents if i.device_id == "bat" and i.timestep == ts)


# Cheap published hours, then an estimate of 0.40 €/kWh.
PRICES = [0.20] * PUBLISHED + [0.40] * (HOURS - PUBLISHED)


async def test_a_purchase_that_pays_only_at_the_estimate_is_not_planned() -> None:
    """Bought at 0.20 and used at 0.40 it pays; used at the lower edge 0.22
    (0.22 × 0.95 < 0.20 / 0.95) it does not."""
    ctx = _ctx(PRICES, low=[0.22] * 6, high=[0.50] * 6)
    trusting = await _plan(ctx, 0.0)
    assert _kw(trusting, +1, range(PUBLISHED)) > 5.0
    cautious = await _plan(ctx, 1.0)
    assert _kw(cautious, +1, range(HOURS)) < 0.01
    assert _kw(cautious, -1, range(HOURS)) < 0.01
    reason = _reason(cautious, 0)
    assert "Not charging from grid at €0.20/kWh" in reason
    assert "counted at its lower edge €0.22/kWh" in reason
    # Half the range: used at 0.31 it pays again.
    assert _kw(await _plan(ctx, 0.5), +1, range(PUBLISHED)) > 5.0


async def test_a_purchase_that_pays_at_the_lower_edge_is_planned() -> None:
    ctx = _ctx(PRICES, low=[0.32] * 6, high=[0.50] * 6)
    plan = await _plan(ctx, 1.0)
    assert _kw(plan, +1, range(PUBLISHED)) > 5.0
    assert _kw(plan, -1, range(PUBLISHED, HOURS)) > 5.0
    charging = next(h for h in range(PUBLISHED) if plan.flows[h].storage_kw > 0.1)
    assert "counted at €0.32/kWh, the lower edge of its range" in _reason(plan, charging)


async def test_charging_at_an_estimated_price_counts_the_upper_edge() -> None:
    """Hours 6–8 estimated at 0.15 (upper edge 0.43), hours 9–11 at 0.45
    without room below: bought at 0.43 the trade does not pay (0.43 / 0.95 >
    0.45 × 0.95)."""
    prices = [0.45] * PUBLISHED + [0.15] * 3 + [0.45] * 3
    ctx = _ctx(prices, low=[0.10] * 3 + [0.45] * 3, high=[0.43] * 3 + [0.50] * 3)
    trusting = await _plan(ctx, 0.0)
    assert _kw(trusting, +1, range(6, 9)) > 5.0
    cautious = await _plan(ctx, 1.0)
    assert _kw(cautious, +1, range(HOURS)) < 0.01
    assert "counted at its upper edge €0.43/kWh" in _reason(cautious, 6)


async def test_energy_held_is_used_at_the_best_estimated_price() -> None:
    """A full battery with published hours at 0.25 and estimated ones at 0.40
    (lower edge 0.20) uses its energy in the estimated hours: it is not
    bought, so the lower edge does not count."""
    prices = [0.25] * PUBLISHED + [0.40] * (HOURS - PUBLISHED)
    ctx = _ctx(prices, low=[0.20] * 6, high=[0.50] * 6, soc=95.0)
    plan = await _plan(ctx, 1.0)
    assert _kw(plan, -1, range(PUBLISHED)) < 0.01
    assert _kw(plan, -1, range(PUBLISHED, HOURS)) > 7.5


async def test_published_prices_plan_the_same_with_and_without_caution() -> None:
    ctx = _ctx(PRICES)
    off, on = await _plan(ctx, 0.0), await _plan(ctx, 1.0)
    assert [f.storage_kw for f in on.flows] == [f.storage_kw for f in off.flows]
    assert _kw(on, +1, range(PUBLISHED)) > 5.0


async def test_a_car_plans_on_the_estimate() -> None:
    """The car charges in the cheap estimated hours whatever the caution."""
    goal = build_goal_from_parts(
        asset_id="ev1", device_id="cp", capacity_kwh=40.0, max_charge_kw=11.0,
        min_charge_kw=4.14, charge_limit_soc_pct=70.0, target_soc_pct=70.0,
        target_by=NOW + timedelta(hours=HOURS), charge_curve=[], current_soc_pct=50.0,
        connected=True, now=NOW,
    )
    prices = [0.30] * PUBLISHED + [0.20] * (HOURS - PUBLISHED)
    ctx = _ctx(prices, low=[0.10] * 6, high=[0.35] * 6, goal=goal)
    off, on = await _plan(ctx, 0.0), await _plan(ctx, 1.0)
    ev = [sum(f.ev_kw.values()) for f in off.flows]
    assert sum(ev[PUBLISHED:]) > 7.0
    assert [sum(f.ev_kw.values()) for f in on.flows] == pytest.approx(ev, abs=0.01)


def test_edge_distance_counts_only_hours_with_a_range() -> None:
    base = _hourly([0.30, 0.30, 0.30, 0.30])
    high = _hourly([0.35, 0.25], NOW + timedelta(hours=1))   # below the estimate: 0
    stamps = [NOW + timedelta(hours=h) for h in range(4)]
    assert _edge_distance(high, base, stamps, [1] * 4, timedelta(hours=1), +1) == \
        pytest.approx([0.0, 0.05, 0.0, 0.0])
    # A slot of two steps (the outlook) takes the mean.
    assert _edge_distance(high, base, stamps[:1] + stamps[2:3], [2, 2], timedelta(hours=1), +1) \
        == pytest.approx([0.025, 0.0])
    assert _edge_distance([], base, stamps, [1] * 4, timedelta(hours=1), -1) == [0.0] * 4
