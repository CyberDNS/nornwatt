"""Plan explanations: shadow prices and reasons per slot (milp_highs/explain.py)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from helpers.tariffs import site_tariffs

from nornwatt.core import regional
from nornwatt.core.models import (
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.core.reason_time import render_reason
from nornwatt.core.regional import site_zone
from nornwatt.plugins.milp_highs import MilpHigsOptimizer
from nornwatt.plugins.milp_highs import optimizer as optimizer_module


def _now() -> datetime:
    """A fixed clock on the hour: the plan does not depend on when the suite runs."""
    return datetime(2026, 12, 10, 0, 0, tzinfo=UTC)


def _series(now: datetime, values: list[float]) -> list[ForecastPoint]:
    return [ForecastPoint(timestamp=now + timedelta(hours=h), value=v) for h, v in enumerate(values)]


def _battery(**kw) -> StorageConstraints:
    args = {
        "device_id": "bat", "capacity_kwh": 10.0, "max_charge_kw": 3.0, "max_discharge_kw": 3.0,
        "min_soc_pct": 10.0, "max_soc_pct": 95.0,
    }
    args.update(kw)
    return StorageConstraints(**args)


# Cheap night, expensive morning, medium day, expensive evening.
PRICES = [0.10] * 3 + [0.40] * 5 + [0.20] * 8 + [0.45] * 4 + [0.25] * 4


def _ctx(now: datetime, prices=PRICES, **kw) -> OptimizationContext:
    args = {
        "device_states": {"bat": DeviceState(device_id="bat", soc_pct=30.0)},
        "storage_constraints": [_battery()],
        "forecasts": {
            ForecastQuantity.PRICE: _series(now, prices),
            ForecastQuantity.CONSUMPTION: _series(now, [1.0] * 24),
        },
        "horizon": timedelta(hours=24),
        "now": now,
    }
    args.update(kw)
    return OptimizationContext(**args)


def _by_slot(plan, device_id: str):
    return sorted((i for i in plan.intents if i.device_id == device_id), key=lambda i: i.timestep)


async def test_every_battery_slot_has_a_reason_and_an_energy_value() -> None:
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_ctx(_now()))
    intents = _by_slot(plan, "bat")
    assert len(intents) == 24
    assert all(i.reason for i in intents)
    assert all(i.energy_value_eur_per_kwh is not None for i in intents)
    assert all(f.marginal_price_eur_per_kwh is not None for f in plan.flows)


async def test_marginal_price_is_the_import_price_while_importing() -> None:
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_ctx(_now()))
    for f in plan.flows:
        if f.grid_import_kw > 0.01:
            assert f.marginal_price_eur_per_kwh == pytest.approx(f.import_price, abs=1e-3)


async def test_charge_reason_names_the_price_and_the_later_use() -> None:
    now = _now()
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_ctx(now))
    first = _by_slot(plan, "bat")[0]
    assert first.power_kw > 0 and first.grid_allowed
    reason = render_reason(first.reason, now)
    assert reason.startswith("Charging from grid at €0.10/kWh for use from ")
    use = (now + timedelta(hours=3)).astimezone(site_zone()).strftime("%H:%M")
    # "from 21:00", or "from tomorrow 00:00" when the use falls on the next day
    assert f"{use} (€0.40/kWh)" in reason
    # 0.95 × 0.95 × 0.40 − 0.10 ≈ €0.26 per kWh charged.
    assert "gain €0.26/kWh after losses and wear" in first.reason
    # Published prices: nothing says "estimated".
    assert "estimated" not in first.reason


async def test_reasons_name_the_installations_currency() -> None:
    regional.use(regional.resolve({"currency": "SEK"}))
    now = _now()
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_ctx(now))
    first = _by_slot(plan, "bat")[0]
    reason = render_reason(first.reason, now)
    assert reason.startswith("Charging from grid at SEK 0.10/kWh for use from ")
    assert "gain SEK 0.26/kWh after losses and wear" in reason
    assert "€" not in reason


@pytest.mark.parametrize("estimated_from_h", [3, 4], ids=["whole use block", "part of the use block"])
async def test_a_reason_quoting_an_estimated_price_says_so(estimated_from_h: int) -> None:
    """The use block (hours 3-7 at €0.40) lies in estimated prices, wholly or
    from its second hour on: the use price is called estimated, the charge
    price (published) is not."""
    now = _now()
    flags = {now + timedelta(hours=h): h >= estimated_from_h for h in range(24)}
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_ctx(now, price_estimated=flags))
    first = render_reason(_by_slot(plan, "bat")[0].reason, now)
    assert first.startswith("Charging from grid at €0.10/kWh for use from ")
    assert "(estimated €0.40/kWh): gain €0.26/kWh" in first
    assert first.count("estimated") == 1


async def test_power_limit_is_a_binding_constraint() -> None:
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_ctx(_now()))
    full_power = [i for i in _by_slot(plan, "bat") if i.power_kw >= 3.0 - 1e-6]
    assert full_power
    assert all("max_charge_power" in i.binding_constraints for i in full_power)
    assert all("Limited by: max charge 3.0 kW" in i.reason for i in full_power)


async def test_discharge_and_hold_compare_with_the_stored_energy_value() -> None:
    # Stored at 0.30 €/kWh: worth discharging at 0.40 and 0.45, not at 0.25.
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(
        _ctx(_now(), battery_cost_basis={"bat": 0.30}))
    intents = _by_slot(plan, "bat")
    discharging = [i for i in intents if i.power_kw < 0]
    assert discharging
    for i in discharging:
        assert i.reason.startswith("Discharging instead of buying grid energy at €0.4")
        assert "/ 0.95 efficiency" in i.reason
        # Covers only the 1 kW house load: no feed-in tariff.
        assert "house_load" in i.binding_constraints
    holding = [i for i in intents[8:16] if abs(i.power_kw) < 1e-6 and "Holding" in i.reason]
    assert holding, [i.reason for i in intents[8:16]]
    # Both sides per kWh stored: 0.20 €/kWh × 0.95 of it reaching the house.
    reason = holding[0].reason
    assert f"it is worth €{holding[0].energy_value_eur_per_kwh:.2f}/kWh stored" in reason
    assert "discharging now would save only €0.19/kWh stored (€0.20/kWh × 0.95 efficiency)" in reason


async def test_hold_for_the_battery_s_own_standby_names_it() -> None:
    # Flat prices: nothing to gain by shifting, so the battery only holds.
    # Its standby draw (100 W over 24 h = 2.4 kWh) drains the 0.5 kWh above
    # its minimum before the plan ends: that is what the charge is for, not
    # some use after the end of the plan.
    now = _now()
    ctx = _ctx(
        now, prices=[0.30] * 24,
        device_states={"bat": DeviceState(device_id="bat", soc_pct=15.0)},
        storage_constraints=[_battery(self_consumption_w=100.0)],
    )
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
    holding = [i for i in _by_slot(plan, "bat") if "Holding" in i.reason]
    assert holding, [i.reason for i in _by_slot(plan, "bat")]
    reason = holding[0].reason
    assert "for use by its own standby consumption, which drains it to its minimum by " in reason
    assert "beyond the end of the plan" not in reason


async def test_explanation_does_not_change_the_plan(monkeypatch) -> None:
    now = _now()
    # Without the polish: the LP the duals come from then leaves the values alone.
    explained = await MilpHigsOptimizer(step_minutes=60, polish=False).optimize(_ctx(now))
    monkeypatch.setattr(optimizer_module, "solve_duals", lambda *_: None)
    plain = await MilpHigsOptimizer(step_minutes=60, polish=False).optimize(_ctx(now))
    # The optimizer reads the wall clock, so the two solves start a few
    # milliseconds apart and can differ in the last rounded digit.
    assert [i.power_kw for i in explained.intents] == pytest.approx(
        [i.power_kw for i in plain.intents], abs=1e-3
    )
    assert [i.stored_energy_kwh for i in explained.intents] == pytest.approx(
        [i.stored_energy_kwh for i in plain.intents], abs=1e-3
    )
    # Without duals the plan simply carries no reasons.
    assert all(i.reason is None and i.binding_constraints == [] for i in plain.intents)
    assert all(f.marginal_price_eur_per_kwh is None for f in plain.flows)


async def test_failing_explanation_never_fails_the_plan(monkeypatch) -> None:
    def boom(duals, inputs):
        raise ValueError("bug in a template")

    monkeypatch.setattr(optimizer_module, "explain", boom)
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(_ctx(_now()))
    assert len(plan.intents) == 24
    assert all(i.reason is None for i in plan.intents)


async def test_grid_limit_shows_as_binding_and_raises_the_marginal_price() -> None:
    now = _now()
    batteries = [_battery(device_id=d) for d in ("a", "b")]
    ctx = _ctx(
        now,
        prices=[0.40, 0.05, 0.05] + [0.50] * 21,
        device_states={d: DeviceState(device_id=d, soc_pct=10.0) for d in ("a", "b")},
        storage_constraints=batteries,
        max_import_kw=4.0,
    )
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
    limited = [i for i in plan.intents if "grid_limit" in i.binding_constraints]
    assert limited
    flows = {f.timestep: f for f in plan.flows}
    for i in limited:
        f = flows[i.timestep]
        assert f.marginal_price_eur_per_kwh > f.import_price + 0.005
        assert "grid connection limit" in i.reason


async def test_pv_charge_up_to_full() -> None:
    now = _now()
    pv = [0, 0, 4, 6, 6, 6, 6, 4, 0] + [0] * 15
    ctx = _ctx(
        now,
        prices=[0.30] * 24,
        device_states={"bat": DeviceState(device_id="bat", soc_pct=50.0)},
        storage_constraints=[_battery(max_soc_pct=100.0)],
        battery_cost_basis={"bat": 0.30},  # a new ledger: the import price
        **site_tariffs(0.30, 0.08),
        forecasts={
            ForecastQuantity.PRICE: _series(now, [0.30] * 24),
            ForecastQuantity.CONSUMPTION: _series(now, [0.5] * 24),
            ForecastQuantity.PV_GENERATION: _series(now, pv),
        },
    )
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
    intents = _by_slot(plan, "bat")
    pv_charge = [i for i in intents if i.power_kw > 0]
    assert pv_charge and not any(i.grid_allowed for i in pv_charge)
    assert all(
        i.reason.startswith("Storing PV surplus instead of feeding it in at €0.08/kWh")
        for i in pv_charge
    )
    filled = [i for i in pv_charge if "max_soc" in i.binding_constraints]
    assert filled and "max SoC 100%" in filled[0].reason


async def test_ev_reasons() -> None:
    from nornwatt.assets.ev import build_goal_from_parts

    now = _now()
    goal = build_goal_from_parts(
        asset_id="ev1", device_id="cp", capacity_kwh=40.0, max_charge_kw=7.4,
        min_charge_kw=4.14, charge_limit_soc_pct=80.0, target_soc_pct=90.0,
        target_by=now + timedelta(hours=12), charge_curve=[], current_soc_pct=60.0,
        connected=True,
    )
    ctx = _ctx(
        now,
        prices=[0.30] * 4 + [0.15] * 4 + [0.30] * 16,
        device_states={"cp": DeviceState(device_id="cp", soc_pct=60.0),
                       "bat": DeviceState(device_id="bat", soc_pct=50.0)},
        ev_charging_goals=[goal],
    )
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
    ev = _by_slot(plan, "cp")
    assert ev and all(i.reason for i in ev)
    phase1 = [i for i in ev if i.timestep < goal.phase2_start_time - timedelta(hours=1)]
    assert phase1
    assert all(i.reason.startswith("Charging from grid at €0.15/kWh") for i in phase1)
    assert all("towards 80%" in i.reason for i in phase1)
    mandatory = [i for i in ev if "ev_mandatory" in i.binding_constraints]
    assert mandatory
    assert mandatory[-1].reason.startswith("Instant charging from ")
    assert "to reach 90% by " in mandatory[-1].reason


async def test_threshold_reasons() -> None:
    now = _now()
    tc = ThresholdConstraints(
        device_id="cooler", bottom_threshold=24.0, top_threshold=28.0, unit="°C",
        direction="reduces", rated_power_kw=0.2, active_rate_per_h=2.0, drift_rate_per_h=1.0,
    )
    ctx = _ctx(
        now,
        device_states={"bat": DeviceState(device_id="bat", soc_pct=50.0),
                       "cooler": DeviceState(device_id="cooler", extra={"measured_value": 26.0})},
        threshold_constraints=[tc],
    )
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
    reasons = [i.reason for i in _by_slot(plan, "cooler")]
    assert all(reasons)
    assert any(r.startswith("Running at €") and "within 24–28°C" in r for r in reasons)
    assert any(r.startswith("Off: predicted") for r in reasons)


async def test_pv_surplus_stored_while_a_separately_billed_load_imports_is_not_grid_charging() -> None:
    """Live plan of 2026-12-08: PV 0.8 kW, household 0.57 kW, the heat pump
    importing on its own tariff.  The battery takes exactly the surplus
    (mode charge_from_pv) and the reason said "Charging from grid at €0.42/kWh",
    a price nobody pays: the dual between the heat pump's and the household's."""
    from nornwatt.core.optimizer import SecondaryTariffLoad

    now = _now()
    n = 24
    pv = [0.0] * 9 + [0.8] * 4 + [0.0] * 11
    prices = [0.58] * 15 + [0.60] * 5 + [0.58] * 4      # worth keeping PV for, not buying for
    ctx = _ctx(
        now, prices=prices,
        device_states={"bat": DeviceState(device_id="bat", soc_pct=10.0)},
        **site_tariffs(0.58, 0.08),
        forecasts={
            ForecastQuantity.PRICE: _series(now, prices),
            ForecastQuantity.CONSUMPTION: _series(now, [0.57 + 2.0] * n),
            ForecastQuantity.PV_GENERATION: _series(now, pv),
        },
        secondary_loads=[SecondaryTariffLoad(
            tariff_id="heatpump", load=_series(now, [2.0] * n), prices=_series(now, [0.178] * n))],
    )
    plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
    pv_charge = [i for i in _by_slot(plan, "bat") if i.power_kw > 0.01]
    assert pv_charge and not any(i.grid_allowed for i in pv_charge)
    for intent in pv_charge:
        assert intent.power_kw == pytest.approx(0.8 - 0.57, abs=0.01)
        assert intent.reason.startswith(
            "Storing PV surplus that would otherwise replace cheaper energy of a separately billed load")
        assert "from grid" not in intent.reason
