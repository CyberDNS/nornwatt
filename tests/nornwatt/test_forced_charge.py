"""A battery that charges on its own, whatever it is sent (it calibrates its
state of charge, ``DeviceState.forced_charge_w``): the plan counts on the
charge, the control loop holds the battery, no alert is raised for it and the
savings book the charge in both houses."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.control import ControlLoop, LiveSituation, StorageControlContributor
from nornwatt.core.control.ledger import BatteryCostLedger
from nornwatt.core.health import ControlHealth, HealthChecks, HealthSnapshot
from nornwatt.core.models import (
    Behaviour,
    ControlIntent,
    DeviceState,
    EnergyPlan,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.core.savings import LiveSample, SavingsTracker
from nornwatt.plugins.milp_highs import MilpHigsOptimizer

NOW = datetime(2026, 12, 5, 19, 0, tzinfo=UTC)
BAT = StorageConstraints(
    device_id="bat", capacity_kwh=7.6, max_charge_kw=1.2, max_discharge_kw=0.8,
    charge_efficiency=1.0, discharge_efficiency=1.0, min_soc_pct=5.0, max_soc_pct=100.0,
)


# ── plan ─────────────────────────────────────────────────────────────────────


def _context(state: DeviceState, prices: list[float]) -> OptimizationContext:
    return OptimizationContext(
        device_states={"bat": state},
        storage_constraints=[BAT],
        forecasts={
            ForecastQuantity.PRICE: [
                ForecastPoint(timestamp=NOW + timedelta(hours=i), value=p)
                for i, p in enumerate(prices)
            ],
            ForecastQuantity.CONSUMPTION: [
                ForecastPoint(timestamp=NOW + timedelta(hours=i), value=1.0)
                for i in range(len(prices))
            ],
        },
        horizon=timedelta(hours=len(prices)),
        now=NOW,
    )


async def test_the_plan_charges_a_calibrating_battery_until_it_is_full() -> None:
    # Expensive now, cheap later: on its own the plan would never charge now.
    prices = [0.58, 0.58, 0.58, 0.20, 0.20, 0.58, 0.58, 0.58]
    state = DeviceState(device_id="bat", soc_pct=75.0, power_w=1199.0, forced_charge_w=1200.0)
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_context(state, prices))

    intents = sorted(plan.intents, key=lambda i: i.timestep)
    # 25 % of 7.6 kWh = 1.9 kWh at 1.2 kW: the first hour, and part of the second.
    assert intents[0].device_forced and intents[0].power_kw == pytest.approx(1.2, rel=0.03)
    assert intents[0].grid_allowed
    assert "calibrates" in intents[0].reason
    assert intents[1].device_forced and 0.5 < intents[1].power_kw < 0.8
    assert intents[1].stored_energy_kwh == pytest.approx(7.6, rel=0.03)
    assert not any(i.device_forced for i in intents[2:])


async def test_without_a_forced_charge_the_same_plan_does_not_charge_now() -> None:
    prices = [0.58, 0.58, 0.58, 0.20, 0.20, 0.58, 0.58, 0.58]
    state = DeviceState(device_id="bat", soc_pct=75.0)
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_context(state, prices))
    first = min(plan.intents, key=lambda i: i.timestep)
    assert first.power_kw <= 0 and not first.device_forced


async def test_a_forced_charge_overrides_charging_from_pv_only() -> None:
    battery = BAT.model_copy(update={"no_grid_charge": True})
    state = DeviceState(device_id="bat", soc_pct=75.0, forced_charge_w=1200.0)
    context = _context(state, [0.58] * 4)
    context.storage_constraints = [battery]
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(context)
    first = min(plan.intents, key=lambda i: i.timestep)
    assert first.device_forced and first.power_kw > 1.0


# ── control loop ─────────────────────────────────────────────────────────────


def _live(state: DeviceState, grid_w: float = 3000.0) -> LiveSituation:
    return LiveSituation(
        timestamp=NOW, grid_power_w=grid_w, dt_hours=0.0, device_states={"bat": state},
        current_price_eur_per_kwh=0.58, pv_opportunity_price_eur_per_kwh=0.08,
    )


def _loop(intent: ControlIntent) -> ControlLoop:
    loop = ControlLoop(ledger=BatteryCostLedger())
    loop.register_contributor(StorageControlContributor(BAT))
    loop.update_plan(EnergyPlan(intents=[intent]))
    return loop


def test_a_calibrating_battery_is_held_whatever_the_plan_says() -> None:
    calibrating = DeviceState(device_id="bat", soc_pct=75.0, power_w=1199.0, forced_charge_w=1200.0)
    for planned_kw in (-0.8, 0.0, 1.2):
        loop = _loop(ControlIntent(device_id="bat", timestep=NOW, power_kw=planned_kw))
        assert loop.describe_setpoints(_live(calibrating)) == [("bat", 0.0, loop.last_modes["bat"])]
        assert loop.last_behaviours == {"bat": Behaviour.HOLD}


def test_a_planned_forced_charge_is_not_carried_out_once_the_device_has_stopped() -> None:
    loop = _loop(ControlIntent(device_id="bat", timestep=NOW, power_kw=1.2, device_forced=True))
    done = DeviceState(device_id="bat", soc_pct=90.0, power_w=0.0)
    [(_, setpoint_w, _)] = loop.describe_setpoints(_live(done))
    assert setpoint_w == 0.0                                  # no charging from the grid
    assert loop.last_behaviours == {"bat": Behaviour.ABSORB_SURPLUS}


# ── alerts ───────────────────────────────────────────────────────────────────


def _findings(**control) -> list:
    return HealthChecks().run(HealthSnapshot(
        now=NOW, uptime_s=3600.0,
        controls=(ControlHealth("bat", "Battery", "battery", soc_pct=50.0, **control),)))


def test_charging_from_the_grid_against_covering_the_load_is_not_following() -> None:
    told = {"setpoint_w": -800.0, "behaviour": "self_consumption", "measured_w": 1199.0}
    [finding] = _findings(**told, grid_power_w=5370.0)
    assert finding.key == "not_following.bat"
    assert "charges from the grid although it was told to cover the load" in finding.message
    # Storing PV surplus while following the load is what it is meant to do.
    assert _findings(**told, grid_power_w=-200.0) == []
    assert _findings(**told) == []                             # grid power unknown


def test_a_calibrating_battery_is_not_reported_as_not_following() -> None:
    assert _findings(setpoint_w=0.0, behaviour="hold", measured_w=1199.0, forced_charge=True) == []
    [finding] = _findings(setpoint_w=0.0, behaviour="hold", measured_w=1199.0)
    assert "told to hold" in finding.message


# ── savings ──────────────────────────────────────────────────────────────────


def _sample(minutes: int, *, forced: bool) -> LiveSample:
    """A 1 kW household at night; the battery charges with 1.2 kW from the grid."""
    return LiveSample(
        timestamp=NOW + timedelta(minutes=minutes),
        site_net_kw=2.2, storage_kw={"bat": 1.2},
        stored_kwh={"bat": 0.38 + 1.2 * minutes / 60}, ev={}, secondary=[],
        import_price=0.58, export_price=0.08, cost_basis={"bat": 0.30},
        forced_charge=frozenset({"bat"}) if forced else frozenset(),
    )


def _hour(forced: bool) -> tuple:
    tracker = SavingsTracker([BAT], step_minutes=60)
    slots = []
    for minutes in range(62):
        slots += tracker.tick(_sample(minutes, forced=forced))
    return slots[0], tracker


def test_a_calibration_charge_is_booked_in_both_houses() -> None:
    slot, tracker = _hour(forced=True)
    assert slot.forced_kwh == {"bat": pytest.approx(1.2)}
    assert slot.uncontrolled_battery_kwh == pytest.approx(slot.real_battery_kwh) == pytest.approx(1.2)
    assert slot.uncontrolled_bill == pytest.approx(slot.real_bill)
    assert slot.saving == pytest.approx(0.0, abs=1e-9)
    # Both houses hold the same energy at the same cost afterwards.
    real, unc = tracker.state.real["bat"], tracker.state.unc["bat"]
    assert unc.stored_kwh == pytest.approx(real.stored_kwh, abs=0.03)
    assert unc.value_eur == pytest.approx(real.value_eur, abs=0.02)


def test_the_same_charge_planned_by_nornwatt_is_not_mirrored() -> None:
    slot, tracker = _hour(forced=False)
    assert slot.forced_kwh == {}
    assert slot.uncontrolled_battery_kwh == pytest.approx(0.0)
    assert tracker.state.unc["bat"].stored_kwh < tracker.state.real["bat"].stored_kwh - 1.0
