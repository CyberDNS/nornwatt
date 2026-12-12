"""The outlook: the days after the plan, planned along in coarse steps (#110)."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest
from helpers.tariffs import site_tariffs

from nornwatt.assets.ev import build_goal_from_parts
from nornwatt.core.models import (
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.milp_highs import MilpHigsOptimizer
from nornwatt.plugins.milp_highs.optimizer import _interpolate_kw, _outlook_slots
from nornwatt.replay.inputs import PlanRecorder, compress, decompress, load_inputs
from nornwatt.replay.run import Overrides
from nornwatt.server import _infer_outlook

NOW = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)
HORIZON = timedelta(hours=24)
OUTLOOK = timedelta(hours=48)


def _hourly(values: list[float], start: datetime = NOW) -> list[ForecastPoint]:
    return [ForecastPoint(timestamp=start + timedelta(hours=h), value=v)
            for h, v in enumerate(values)]


def _battery() -> StorageConstraints:
    return StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
        min_soc_pct=10.0, max_soc_pct=95.0)


def _goal(target_by: datetime, soc: float = 50.0):
    return build_goal_from_parts(
        asset_id="ev1", device_id="cp", capacity_kwh=40.0, max_charge_kw=11.0,
        min_charge_kw=4.14, charge_limit_soc_pct=90.0, target_soc_pct=90.0,
        target_by=target_by, charge_curve=[], current_soc_pct=soc, connected=True, now=NOW,
    )


def _ctx(prices: list[float], *, outlook: timedelta = OUTLOOK, goal=None,
         load_kw: float = 0.0, **extra) -> OptimizationContext:
    extra.setdefault("battery_cost_basis", {"bat": 0.30})  # a new ledger: the import price
    extra.setdefault("storage_constraints", [_battery()])
    return OptimizationContext(
        device_states={"bat": DeviceState(device_id="bat", soc_pct=50.0),
                       "cp": DeviceState(device_id="cp", soc_pct=50.0, available=True)}
        | extra.pop("device_states", {}),
        **site_tariffs(0.30, 0.08),
        forecasts={ForecastQuantity.PRICE: _hourly(prices),
                   ForecastQuantity.CONSUMPTION: _hourly([load_kw] * len(prices))},
        horizon=HORIZON, outlook=outlook, now=NOW,
        ev_charging_goals=[goal] if goal is not None else [],
        **extra,
    )


def _ev_kwh(flows) -> float:
    return sum(sum(f.ev_kw.values()) * f.hours for f in flows)


# ── slots and series ─────────────────────────────────────────────────────────

def test_outlook_slots_follow_the_clock_grid() -> None:
    start = datetime(2026, 12, 6, 5, 45, tzinfo=UTC)
    slots = _outlook_slots(start, start + timedelta(hours=3, minutes=10),
                           timedelta(minutes=15), timedelta(hours=1))
    assert slots[0] == (start, datetime(2026, 12, 6, 6, 0, tzinfo=UTC))   # up to the full hour
    assert slots[1] == (datetime(2026, 12, 6, 6, 0, tzinfo=UTC), datetime(2026, 12, 6, 7, 0, tzinfo=UTC))
    # What is left below a plan step (10 min) is dropped.
    assert slots[-1][1] == start + timedelta(hours=3)
    assert all(a[1] == b[0] for a, b in pairwise(slots))


def test_no_outlook_no_slots() -> None:
    assert _outlook_slots(NOW, NOW, timedelta(minutes=15), timedelta(hours=1)) == []


def test_a_long_slot_takes_the_mean_of_its_steps() -> None:
    quarter = timedelta(minutes=15)
    points = [ForecastPoint(timestamp=NOW + quarter * k, value=float(k)) for k in range(8)]
    values = _interpolate_kw(points, [NOW, NOW + quarter, NOW + timedelta(hours=1)],
                             [1, 1, 4], quarter)
    assert values == [0.0, 1.0, (4 + 5 + 6 + 7) / 4]


# ── the plan ─────────────────────────────────────────────────────────────────

async def test_the_plan_is_the_horizon_and_the_outlook_comes_with_it() -> None:
    plan = await MilpHigsOptimizer(step_minutes=15).optimize(_ctx([0.30] * 72))
    end = NOW + HORIZON
    assert len(plan.flows) == 96
    assert plan.horizon_hours == 24
    assert all(i.timestep < end for i in plan.intents)
    assert len([i for i in plan.intents if i.device_id == "bat"]) == 96
    assert [f.timestep for f in plan.outlook] == [end + timedelta(hours=h) for h in range(48)]
    assert all(f.hours == 1.0 for f in plan.outlook)


async def test_without_outlook_the_plan_is_as_before() -> None:
    prices = [0.30] * 8 + [0.10] * 4 + [0.45] * 12
    with_field = await MilpHigsOptimizer(step_minutes=60).optimize(
        _ctx(prices, outlook=timedelta(0)))
    assert with_field.outlook == []
    assert len(with_field.flows) == 24


async def test_an_outlook_step_is_a_multiple_of_the_plan_step() -> None:
    optimizer = MilpHigsOptimizer(step_minutes=15, outlook_step_minutes=100)
    plan = await optimizer.optimize(_ctx([0.30] * 72))
    assert {f.hours for f in plan.outlook[1:-1]} == {1.75}


async def test_a_deadline_in_the_outlook_waits_for_its_cheaper_day() -> None:
    """16 kWh by the third morning: today's prices are 0.30, the day after
    tomorrow costs 0.20, so nothing is bought inside the horizon."""
    goal = _goal(NOW + timedelta(hours=62))
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(
        _ctx([0.30] * 48 + [0.20] * 24, goal=goal))
    assert _ev_kwh(plan.flows) < 0.1
    assert abs(_ev_kwh(plan.outlook) - goal.phase1_required_kwh) < 0.1
    assert all(f.timestep >= NOW + timedelta(hours=48) for f in plan.outlook if f.ev_kw)


async def test_a_deadline_in_the_outlook_is_charged_now_when_later_is_dearer() -> None:
    """The same car when the days after cost 0.45: it charges inside the
    horizon, which a plan without the outlook does not (deadline out of sight)."""
    goal = _goal(NOW + timedelta(hours=62))
    prices = [0.30] * 24 + [0.45] * 48
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_ctx(prices, goal=goal))
    assert abs(_ev_kwh(plan.flows) - goal.phase1_required_kwh) < 0.1
    assert sum(i.reserved_kwh for i in plan.intents if i.device_id == "cp") > 15.9

    blind = await MilpHigsOptimizer(step_minutes=60).optimize(
        _ctx(prices, goal=goal, outlook=timedelta(0)))
    assert _ev_kwh(blind.flows) < 0.1


async def test_the_end_value_applies_at_the_end_of_the_outlook() -> None:
    """Basis + wear (0.30 + 0.05) is the value at the end of the outlook: an
    outlook at 0.36 (0.342 per stored kWh) keeps the energy, at 0.40 (0.38)
    the outlook uses it.  The horizon (0.30) is worth neither discharging
    (0.285) nor charging for (0.30 / 0.95 + 0.05 = 0.366)."""
    bat = _battery().model_copy(update={"purchase_price_eur": 500.0, "cycle_life": 1000})

    async def end_kwh(outlook_price: float) -> float:
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(_ctx(
            [0.30] * 24 + [outlook_price] * 48, load_kw=0.5,
            storage_constraints=[bat], battery_cost_basis={"bat": 0.30},
            device_states={"bat": DeviceState(device_id="bat", soc_pct=90.0)}))
        return plan.outlook[-1].stored_kwh["bat"]

    assert await end_kwh(0.36) == pytest.approx(9.0, abs=0.05)
    assert await end_kwh(0.40) == pytest.approx(1.0, abs=0.05)


async def test_the_charger_minimum_is_not_modelled_in_the_outlook() -> None:
    """2 kWh missing, 4.14 kW minimum: inside the horizon that is about half
    an hour of charging; an outlook hour may take the 2 kWh as they are."""
    goal = _goal(NOW + timedelta(hours=40), soc=85.0)
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(
        _ctx([0.30] * 24 + [0.20] + [0.30] * 47, goal=goal))
    charging = [f for f in plan.outlook if f.ev_kw]
    assert len(charging) == 1
    assert abs(_ev_kwh(charging) - goal.phase1_required_kwh) < 0.01
    assert sum(charging[0].ev_kw.values()) < 4.14


async def test_batteries_are_filled_for_an_expensive_day_after_the_horizon() -> None:
    prices = [0.30] * 24 + [0.60] * 48
    stored = {}
    for name, outlook in (("with", OUTLOOK), ("without", timedelta(0))):
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(
            _ctx(prices, outlook=outlook, load_kw=1.0))
        stored[name] = plan.flows[-1].stored_kwh["bat"]
    assert stored["with"] > 9.4          # full at the end of the horizon
    assert stored["with"] > stored["without"] + 3.0


async def test_price_margin_plans_towards_the_upper_edge() -> None:
    """The outlook's estimate (0.25) is below today's price (0.30), its upper
    edge (0.40) above: with the estimate the car waits, with the edge it
    charges inside the horizon."""
    goal = _goal(NOW + timedelta(hours=62))
    ctx = _ctx([0.30] * 24 + [0.25] * 48, goal=goal,
               price_high=_hourly([0.40] * 48, NOW + HORIZON))
    wait = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
    assert _ev_kwh(wait.flows) < 0.1
    now = await MilpHigsOptimizer(step_minutes=60, outlook_price_margin=1.0).optimize(ctx)
    assert abs(_ev_kwh(now.flows) - goal.phase1_required_kwh) < 0.1
    # The outlook's flows show the price it planned with.
    assert now.outlook[0].import_price == 0.40
    assert wait.outlook[0].import_price == 0.25


async def test_threshold_device_runs_a_share_of_an_outlook_step() -> None:
    """A cooler that must run about a third of the time has no on/off plan
    for a whole hour; the outlook lets it run a share and stays feasible."""
    cooler = ThresholdConstraints(
        device_id="cooler", unit="°C", direction="reduces", rated_power_kw=0.15,
        bottom_threshold=18.0, top_threshold=20.5, active_rate_per_h=4.0,
        drift_rate_per_h=2.0, min_runtime_h=0.5, min_offtime_h=0.5)
    ctx = _ctx([0.30] * 72)
    ctx = dataclasses.replace(
        ctx, threshold_constraints=[cooler],
        device_states={**ctx.device_states,
                       "cooler": DeviceState(device_id="cooler", extra={"measured_value": 19.5})})
    plan = await MilpHigsOptimizer(step_minutes=15).optimize(ctx)
    assert len([i for i in plan.intents if i.device_id == "cooler"]) == 96
    # Its consumption is part of the outlook's load: a third of 150 W.
    mean_load = sum(f.load_kw * f.hours for f in plan.outlook) / 48
    assert 0.03 < mean_load < 0.15


async def test_every_flow_carries_the_power_of_each_device() -> None:
    """``device_kw``: each battery's net power adds up to ``storage_kw``,
    each charger's to ``ev_kw`` and each threshold device's to its share."""
    goal = _goal(NOW + timedelta(hours=62))
    cooler = ThresholdConstraints(
        device_id="cooler", unit="°C", direction="reduces", rated_power_kw=0.15,
        bottom_threshold=18.0, top_threshold=20.5, active_rate_per_h=4.0,
        drift_rate_per_h=2.0, min_runtime_h=0.5, min_offtime_h=0.5)
    ctx = _ctx([0.30] * 24 + [0.10] * 12 + [0.60] * 36, goal=goal, load_kw=1.0)
    ctx = dataclasses.replace(
        ctx, threshold_constraints=[cooler],
        device_states={**ctx.device_states,
                       "cooler": DeviceState(device_id="cooler", extra={"measured_value": 19.5})})
    plan = await MilpHigsOptimizer(step_minutes=15).optimize(ctx)
    flows = plan.flows + plan.outlook
    assert any(abs(f.device_kw["bat"]) > 0.5 for f in plan.outlook)   # the battery has a line there
    for f in flows:
        assert abs(f.device_kw["bat"] - f.storage_kw) < 1e-3
        assert f.device_kw.get("cp", 0.0) == f.ev_kw.get("cp", 0.0)
        assert 0.0 <= f.device_kw["cooler"] <= 0.15 + 1e-9
    assert _ev_kwh(plan.outlook) > 1.0
    # In the plan's steps the cooler is on or off, in the outlook it runs a share.
    assert {f.device_kw["cooler"] for f in plan.flows} <= {0.0, 0.15}
    assert any(0.0 < f.device_kw["cooler"] < 0.15 for f in plan.outlook)


async def test_every_flow_carries_the_cars_planned_soc() -> None:
    """``ev_soc_pct``: the car's SoC at the end of each step rises with the
    planned charging and reaches the target by its time."""
    target_by = NOW + timedelta(hours=10)
    plan = await MilpHigsOptimizer(step_minutes=15).optimize(
        _ctx([0.30] * 4 + [0.10] * 4 + [0.40] * 64, goal=_goal(target_by)))
    flows = plan.flows + plan.outlook
    socs = [f.ev_soc_pct["cp"] for f in flows]
    assert all(b >= a for a, b in pairwise(socs))
    for f, (before, after) in zip(flows[1:], pairwise(socs), strict=True):
        if after > before + 0.05:
            assert f.ev_kw.get("cp", 0.0) > 0
    assert socs[0] >= 50.0
    by = next(f for f in flows if f.timestep + timedelta(hours=f.hours) >= target_by)
    assert by.ev_soc_pct["cp"] == pytest.approx(90.0, abs=1.0)


def _topoff_goal(target_by: datetime, soc: float = 65.0):
    """A car at 65 % with its own charge limit at 90 % and a target of 100 %."""
    return build_goal_from_parts(
        asset_id="ev1", device_id="cp", capacity_kwh=77.0, max_charge_kw=11.0,
        min_charge_kw=4.14, charge_limit_soc_pct=90.0, target_soc_pct=100.0,
        target_by=target_by, charge_curve=[], current_soc_pct=soc, connected=True, now=NOW,
    )


async def test_the_cars_soc_reaches_the_target_when_all_of_it_is_mandatory() -> None:
    """A late start merges both phases: the mandatory phase charges from the
    current SoC, below the charge limit too, and the SoC curve shows it."""
    target_by = NOW + timedelta(hours=2, minutes=30)
    goal = _topoff_goal(target_by)
    assert goal.phase1_required_kwh == 0.0 and goal.phase2_required_kwh > 25.0
    plan = await MilpHigsOptimizer(step_minutes=15).optimize(_ctx([0.30] * 72, goal=goal))
    flows = plan.flows + plan.outlook
    socs = [f.ev_soc_pct["cp"] for f in flows]
    assert all(b >= a for a, b in pairwise(socs))
    by = next(f for f in flows if f.timestep + timedelta(hours=f.hours) >= target_by)
    assert by.ev_soc_pct["cp"] == pytest.approx(100.0, abs=1.0)
    assert socs[-1] == pytest.approx(100.0, abs=1.0)


async def test_the_cars_soc_holds_at_the_limit_before_the_top_off() -> None:
    """Phase 1 up to the charge limit, the top-off above it before the
    deadline: the curve stays at the limit in between and ends at the target."""
    target_by = NOW + timedelta(hours=14)
    goal = _topoff_goal(target_by)
    assert goal.phase1_required_kwh > 0.01
    plan = await MilpHigsOptimizer(step_minutes=15).optimize(
        _ctx([0.10] * 4 + [0.40] * 68, goal=goal))
    flows = plan.flows + plan.outlook
    soc_at = {f.timestep: f.ev_soc_pct["cp"] for f in flows}
    before_topoff = max(t for t in soc_at if t + timedelta(minutes=15) <= goal.phase2_start_time)
    assert soc_at[before_topoff] == pytest.approx(90.0, abs=1.0)
    by = next(f for f in flows if f.timestep + timedelta(hours=f.hours) >= target_by)
    assert by.ev_soc_pct["cp"] == pytest.approx(100.0, abs=1.0)


# ── server: how far the outlook reaches ──────────────────────────────────────

def test_outlook_reaches_to_the_shorter_of_price_and_pv() -> None:
    forecasts = {
        ForecastQuantity.PRICE: _hourly([0.3] * 121),              # to +120 h
        ForecastQuantity.PV_GENERATION: _hourly([0.0] * 97),       # to +96 h
    }
    cap = timedelta(hours=120)
    assert _infer_outlook(forecasts, timedelta(hours=48), cap, NOW) == timedelta(hours=48)
    forecasts.pop(ForecastQuantity.PV_GENERATION)                  # a site without PV forecast
    assert _infer_outlook(forecasts, timedelta(hours=48), cap, NOW) == timedelta(hours=72)
    assert _infer_outlook(forecasts, timedelta(hours=48), timedelta(hours=24), NOW) == timedelta(hours=24)


def test_no_outlook_when_the_data_ends_with_the_horizon() -> None:
    forecasts = {ForecastQuantity.PRICE: _hourly([0.3] * 40)}
    assert _infer_outlook(forecasts, timedelta(hours=48), timedelta(hours=120), NOW) == timedelta(0)
    assert _infer_outlook({}, timedelta(hours=48), timedelta(hours=120), NOW) == timedelta(0)


# ── replay ───────────────────────────────────────────────────────────────────

async def test_recorded_inputs_keep_the_outlook() -> None:
    goal = _goal(NOW + timedelta(hours=62))
    ctx = _ctx([0.30] * 24 + [0.25] * 48, goal=goal,
               price_high=_hourly([0.40] * 48, NOW + HORIZON))
    recorder = PlanRecorder(ctx)
    optimizer = MilpHigsOptimizer(step_minutes=60)
    plan = await optimizer.optimize(recorder.context)
    data = decompress(compress(recorder.dump(site={"step_minutes": 60, "precision": 0.5})))
    again_ctx, site = load_inputs(data)
    assert again_ctx.outlook == OUTLOOK
    assert again_ctx.price_high == ctx.price_high
    again = await Overrides().optimizer(site).optimize(again_ctx)
    assert [f.model_dump() for f in again.outlook] == [f.model_dump() for f in plan.outlook]
    assert [f.model_dump() for f in again.flows] == [f.model_dump() for f in plan.flows]


def test_replay_can_shorten_or_drop_the_outlook() -> None:
    ctx = _ctx([0.30] * 72)
    assert Overrides(outlook=timedelta(0)).apply(ctx).outlook == timedelta(0)
    assert Overrides(outlook=timedelta(hours=12)).apply(ctx).outlook == timedelta(hours=12)
    assert Overrides(outlook=timedelta(hours=200)).apply(ctx).outlook == OUTLOOK
    assert Overrides().apply(ctx).outlook == OUTLOOK
    # A shorter horizon than recorded: the recorded outlook no longer follows it.
    assert Overrides(horizon=timedelta(hours=12)).apply(ctx).outlook == timedelta(0)
    site = {"step_minutes": 15, "outlook_step_minutes": 120, "outlook_price_margin": 0.5}
    optimizer = Overrides(outlook_price_margin=0.2).optimizer(site)
    assert optimizer._outlook_step_min == 120
    assert optimizer._outlook_margin == 0.2
