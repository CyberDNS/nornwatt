"""Tests for MilpHigsOptimizer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pulp
import pytest
from helpers.tariffs import site_tariffs

from nornwatt.core.models import (
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.milp_highs import MilpHigsOptimizer

# ── Helpers ───────────────────────────────────────────────────────────────────

# A fixed clock on the hour: slot 0 is a full step and no plan depends on
# when the suite runs.
NOW = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)


def _freeze_optimizer_clock(monkeypatch, at: datetime) -> None:
    """Pin the optimizer's datetime.now() — slot 0 is clipped at real now."""
    import nornwatt.plugins.milp_highs.optimizer as om

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return at

    monkeypatch.setattr(om, "datetime", _Frozen)


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch) -> None:
    """Contexts without ``now`` plan from NOW too (tests may pin another time)."""
    _freeze_optimizer_clock(monkeypatch, NOW)



def _hourly_prices(
    start: datetime,
    prices: list[float],
) -> list[ForecastPoint]:
    """Build an hourly PRICE forecast from a flat list of prices."""
    return [
        ForecastPoint(timestamp=start + timedelta(hours=i), value=p)
        for i, p in enumerate(prices)
    ]


def _state(device_id: str, soc_pct: float) -> DeviceState:
    return DeviceState(device_id=device_id, soc_pct=soc_pct)


def _battery(
    device_id: str,
    capacity_kwh: float = 10.0,
    max_charge_kw: float = 3.0,
    max_discharge_kw: float = 3.0,
    min_soc_pct: float = 10.0,
    max_soc_pct: float = 95.0,
) -> StorageConstraints:
    return StorageConstraints(
        device_id=device_id,
        capacity_kwh=capacity_kwh,
        max_charge_kw=max_charge_kw,
        max_discharge_kw=max_discharge_kw,
        min_soc_pct=min_soc_pct,
        max_soc_pct=max_soc_pct,
    )


# ── Tests ─────────────────────────────────────────────────────────────────────


class TestMilpHigsOptimizerBasic:
    """Smoke tests: plan is returned and structurally correct."""

    async def test_returns_energy_plan(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[_battery("bat")],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, [0.25] * 24),
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        assert plan is not None
        assert plan.horizon_hours == 24

    async def test_intent_count_matches_timesteps(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[_battery("bat")],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, [0.25] * 24),
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        # 24 steps × 1 battery = 24 intents
        assert len(plan.intents) == 24
        assert all(i.device_id == "bat" for i in plan.intents)

    async def test_two_batteries_produce_correct_intent_count(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        ctx = OptimizationContext(
            device_states={
                "bat1": _state("bat1", soc_pct=50.0),
                "bat2": _state("bat2", soc_pct=30.0),
            },
            storage_constraints=[_battery("bat1"), _battery("bat2")],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, [0.25] * 24),
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        ids = {i.device_id for i in plan.intents}
        assert ids == {"bat1", "bat2"}
        assert len(plan.intents) == 48  # 24 steps × 2 batteries

    async def test_no_storage_returns_empty_plan(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        ctx = OptimizationContext(
            device_states={},
            storage_constraints=[],
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        assert plan.intents == []


class TestMilpHigsOptimizerEconomics:
    """Verify that the optimizer makes economically sensible decisions."""

    async def test_charges_at_cheap_hours(self) -> None:
        """Battery should charge during the 3 cheap hours in the morning.

        A steady 1 kW load is needed: discharging during expensive hours then
        reduces grid import (saving 0.40 €/kWh), making the 0.10 €/kWh charge
        economically worthwhile.
        """
        optimizer = MilpHigsOptimizer(step_minutes=60)
        # Floor to the hour so price boundaries align with the plan's step grid
        now = NOW
        # Hours 0–2: cheap (0.10 €), hours 3–23: expensive (0.40 €)
        prices = [0.10, 0.10, 0.10] + [0.40] * 21
        consumption = [
            ForecastPoint(timestamp=now + timedelta(hours=h), value=1.0)
            for h in range(24)
        ]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[_battery("bat", capacity_kwh=10.0, max_charge_kw=3.0)],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.CONSUMPTION: consumption,
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        cheap_intents = [i for i in plan.intents if i.timestep < now + timedelta(hours=3)]
        expensive_intents = [
            i for i in plan.intents if i.timestep >= now + timedelta(hours=3)
        ]
        # The battery should be charging (or at least not discharging) during cheap hours
        assert all(i.power_kw >= 0 for i in cheap_intents)
        # During expensive hours with a loaded battery the optimizer may discharge
        assert any(i.power_kw < 0 for i in expensive_intents)

    async def test_discharges_at_expensive_hours(self) -> None:
        """With a full battery and expensive afternoon prices, expect discharge."""
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        # All hours expensive; battery starts full; consumption keeps the load positive
        prices = [0.40] * 24
        consumption = [ForecastPoint(timestamp=now + timedelta(hours=h), value=1.0)
                       for h in range(24)]  # 1 kW steady load
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=90.0)},
            storage_constraints=[_battery("bat", capacity_kwh=10.0)],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.CONSUMPTION: consumption,
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        assert any(i.power_kw < 0 for i in plan.intents)

    async def test_idle_when_soc_pinned(self) -> None:
        """When min_soc_pct == max_soc_pct == initial SoC the battery cannot move."""
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        prices = [0.30] * 24
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[
                _battery("bat", capacity_kwh=10.0, min_soc_pct=50.0, max_soc_pct=50.0)
            ],
            forecasts={ForecastQuantity.PRICE: _hourly_prices(now, prices)},
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        # SoC bounds prevent any charge or discharge — every intent must be charge_from_pv at 0
        assert all(i.power_kw == 0.0 and not i.grid_allowed for i in plan.intents)

    async def test_stores_pv_for_expensive_evening(self) -> None:
        """PV surplus at moderate price should be stored for a more expensive evening.

        With efficiency losses (η ≈ 0.90 round-trip) the premium must be large
        enough to make storage worthwhile vs. exporting and re-importing.
        Cheap midday (0.15 €/kWh) + expensive evening (0.45 €/kWh) provides a 3×
        price ratio which more than compensates for efficiency losses.
        """
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        # Cheap midday (8-16), expensive evening (16-23)
        prices = (
            [0.25] * 8          # night/morning
            + [0.15] * 8        # midday — cheap → charge
            + [0.45] * 8        # evening — expensive → discharge
        )
        # 4 kW PV only during midday hours, 1 kW steady load
        pv = [
            ForecastPoint(
                timestamp=now + timedelta(hours=h),
                value=4.0 if 8 <= h < 16 else 0.0,
            )
            for h in range(24)
        ]
        consumption = [
            ForecastPoint(timestamp=now + timedelta(hours=h), value=1.0)
            for h in range(24)
        ]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=20.0)},
            storage_constraints=[_battery("bat", capacity_kwh=10.0, max_charge_kw=3.0)],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.PV_GENERATION: pv,
                ForecastQuantity.CONSUMPTION: consumption,
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        midday_intents = [
            i for i in plan.intents if now + timedelta(hours=8) <= i.timestep < now + timedelta(hours=16)
        ]
        evening_intents = [
            i for i in plan.intents if now + timedelta(hours=16) <= i.timestep
        ]
        # Midday charging comes from the PV surplus, so it is PV-only (#79).
        assert any(i.power_kw > 0 and not i.grid_allowed for i in midday_intents), "expected PV charging during midday"
        assert any(i.power_kw < 0 for i in evening_intents), "expected discharging in the evening"


class TestMilpHigsOptimizerIntentValues:
    """Check that ControlIntent fields obey platform sign conventions."""

    async def test_charge_intent_has_positive_max_power(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        # Very cheap first hour — battery charges to serve load at expensive rate later
        prices = [0.05] + [0.35] * 23
        consumption = [
            ForecastPoint(timestamp=now + timedelta(hours=h), value=1.0)
            for h in range(24)
        ]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[_battery("bat")],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.CONSUMPTION: consumption,
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        charge_intents = [i for i in plan.intents if i.power_kw > 0 and i.grid_allowed]
        assert charge_intents, "Expected at least one charge intent"
        for intent in charge_intents:
            assert intent.power_kw > 0, "Charge power must be positive"

    async def test_discharge_intent_has_negative_min_power(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        # Very expensive first hour with small load — full battery will discharge
        prices = [0.50] + [0.10] * 23
        consumption = [ForecastPoint(timestamp=now + timedelta(hours=h), value=0.5)
                       for h in range(24)]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=90.0)},
            storage_constraints=[_battery("bat")],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.CONSUMPTION: consumption,
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        discharge_intents = [i for i in plan.intents if i.power_kw < 0]
        assert discharge_intents, "Expected at least one discharge intent"
        for intent in discharge_intents:
            assert intent.power_kw < 0, "Discharge power must be negative"

    async def test_grid_fill_policy_defaults_to_grid_allowed(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        prices = [0.05] + [0.35] * 23
        consumption = [
            ForecastPoint(timestamp=now + timedelta(hours=h), value=1.0)
            for h in range(24)
        ]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[_battery("bat")],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.CONSUMPTION: consumption,
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        charge_intents = [i for i in plan.intents if i.power_kw > 0 and i.grid_allowed]
        assert charge_intents
        assert all(i.grid_allowed for i in charge_intents)

    async def test_grid_fill_policy_is_pv_only_for_no_grid_charge(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        prices = [0.25] * 24
        consumption = [
            ForecastPoint(timestamp=now + timedelta(hours=h), value=1.0)
            for h in range(24)
        ]
        pv = [
            ForecastPoint(timestamp=now + timedelta(hours=h), value=4.0)
            for h in range(24)
        ]
        sc = _battery("bat")
        sc.no_grid_charge = True
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[sc],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.CONSUMPTION: consumption,
                ForecastQuantity.PV_GENERATION: pv,
            },
            horizon=timedelta(hours=24),
            # Stored energy is worth something at the end, so storing the PV
            # surplus beats exporting it for nothing (else charging is a tie).
            battery_cost_basis={"bat": 0.25},
        )
        plan = await optimizer.optimize(ctx)
        charge_intents = [i for i in plan.intents if i.power_kw > 0 and not i.grid_allowed]
        assert charge_intents
        assert all(not i.grid_allowed for i in charge_intents)

    async def test_pv_surplus_prefers_no_grid_charge_battery(self) -> None:
        """In PV-surplus hours, no-grid-charge batteries should be prioritized.

        Scenario: SMA (pv_only) and Zendure (grid-capable) are both empty.
        Early hours have limited PV surplus (only enough for one battery at full
        rate). The long-horizon model should allocate more of that surplus to SMA,
        preserving Zendure's flexibility to grid-charge later if needed.

        Only the PV-first tiebreak (well below 0.01 €) tells the two apart, so
        this solves exactly: at the default gap either split is optimal.
        """
        optimizer = MilpHigsOptimizer(step_minutes=60, precision=1.0)
        now = NOW

        prices = [0.20] * 24
        pv = [
            ForecastPoint(timestamp=now + timedelta(hours=h), value=3.0 if h < 3 else 0.0)
            for h in range(24)
        ]
        consumption = [
            ForecastPoint(timestamp=now + timedelta(hours=h), value=2.0 if 6 <= h < 12 else 0.0)
            for h in range(24)
        ]

        sma = _battery("sma", capacity_kwh=8.0, max_charge_kw=3.0, max_discharge_kw=3.0)
        sma.no_grid_charge = True
        zendure = _battery("zendure", capacity_kwh=8.0, max_charge_kw=3.0, max_discharge_kw=3.0)

        ctx = OptimizationContext(
            device_states={
                "sma": _state("sma", soc_pct=10.0),
                "zendure": _state("zendure", soc_pct=10.0),
            },
            storage_constraints=[sma, zendure],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.PV_GENERATION: pv,
                ForecastQuantity.CONSUMPTION: consumption,
            },
            horizon=timedelta(hours=24),
        )

        plan = await optimizer.optimize(ctx)

        first_pv_window = now + timedelta(hours=3)
        sma_charge_kwh = sum(
            i.reserved_kwh or 0.0
            for i in plan.intents
            if i.device_id == "sma" and i.power_kw > 0 and i.timestep < first_pv_window
        )
        zendure_charge_kwh = sum(
            i.reserved_kwh or 0.0
            for i in plan.intents
            if i.device_id == "zendure" and i.power_kw > 0 and i.timestep < first_pv_window
        )

        assert sma_charge_kwh > zendure_charge_kwh


class TestMilpHigsOptimizerTimeResolution:
    """Verify the optimizer handles sub-hourly time steps correctly."""

    async def test_fifteen_minute_steps_produce_96_intents(self) -> None:
        """24 h ÷ 15 min = 96 steps → 96 intents per battery."""
        optimizer = MilpHigsOptimizer(step_minutes=15)
        now = NOW
        prices = [
            ForecastPoint(timestamp=now + timedelta(minutes=15 * i), value=0.25)
            for i in range(96)
        ]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[_battery("bat")],
            forecasts={ForecastQuantity.PRICE: prices},
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        assert len(plan.intents) == 96
        assert all(i.device_id == "bat" for i in plan.intents)

    async def test_fifteen_minute_steps_respect_power_limits(self) -> None:
        """With 15-min steps, max_charge_kw × 0.25h = max kWh per step."""
        optimizer = MilpHigsOptimizer(step_minutes=15)
        now = NOW
        # Very cheap first hour → battery charges at full rate for all 4 steps
        prices = [0.05] * 4 + [0.50] * 92
        prices_fc = [
            ForecastPoint(timestamp=now + timedelta(minutes=15 * i), value=prices[i])
            for i in range(96)
        ]
        bat = _battery("bat", capacity_kwh=10.0, max_charge_kw=2.0)
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[bat],
            forecasts={ForecastQuantity.PRICE: prices_fc},
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        # Power during cheap steps must not exceed max_charge_kw
        cheap_intents = [
            i for i in plan.intents
            if i.timestep < now + timedelta(hours=1) and i.power_kw > 0 and i.grid_allowed
        ]
        for intent in cheap_intents:
            assert intent.power_kw <= bat.max_charge_kw + 0.001  # +1 W tolerance in kW

    async def test_hourly_pv_upsampled_to_fifteen_min(self) -> None:
        """Hourly PV data is correctly nearest-neighbour aligned to 15-min steps."""
        optimizer = MilpHigsOptimizer(step_minutes=15)
        now = NOW
        # Hourly prices
        prices_fc = [
            ForecastPoint(timestamp=now + timedelta(minutes=15 * i), value=0.30)
            for i in range(96)
        ]
        # Hourly PV: 3 kW for hour 0 only (4 × 15-min steps)
        pv_fc = [
            ForecastPoint(timestamp=now + timedelta(hours=h), value=3.0 if h == 0 else 0.0)
            for h in range(24)
        ]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[_battery("bat", capacity_kwh=10.0, max_charge_kw=3.0)],
            forecasts={
                ForecastQuantity.PRICE: prices_fc,
                ForecastQuantity.PV_GENERATION: pv_fc,
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        # Plan should exist and have the correct number of intents
        assert len(plan.intents) == 96


class TestMilpHigsOptimizerExportPrice:
    """Verify the optimizer correctly uses the export price from a tariff."""

    async def test_charges_pv_surplus_rather_than_exporting_at_low_feed_in(self) -> None:
        """With export_price << import_price, PV surplus should fill the battery.

        export_price = 0.08 €/kWh, import_price = 0.25 €/kWh.
        Hours 0–11: 4 kW PV → 3 kW surplus (can charge).
        Hours 12–23: no PV, 1 kW load (must import or discharge).
        Storing 1 kWh saves 0.25 later; exporting earns only 0.08 now.
        Round-trip: 0.25 × 0.95 = 0.2375 break-even >> 0.08, so charging wins.
        """
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        prices = [0.25] * 24
        # PV only in the first 12 hours
        pv = [
            ForecastPoint(
                timestamp=now + timedelta(hours=h),
                value=4.0 if h < 12 else 0.0,
            )
            for h in range(24)
        ]
        consumption = [
            ForecastPoint(timestamp=now + timedelta(hours=h), value=1.0)
            for h in range(24)
        ]
        grid_tariffs = site_tariffs(0.0, 0.08)
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[_battery("bat", capacity_kwh=10.0, max_charge_kw=3.0)],
            **grid_tariffs,
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.PV_GENERATION: pv,
                ForecastQuantity.CONSUMPTION: consumption,
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        morning_intents = [
            i for i in plan.intents if i.timestep < now + timedelta(hours=12)
        ]
        # Battery should charge during PV surplus hours (not just export everything)
        assert any(i.power_kw > 0 for i in morning_intents), (
            "Expected battery to charge from PV surplus rather than exporting at low feed-in price"
        )

    async def test_export_price_zero_still_allows_pv_export(self) -> None:
        """When no export tariff is configured, export is free (price = 0).

        The optimizer must still run correctly and handle PV surplus without error.
        """
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        # 5 kW PV, no load, small battery → most PV must be exported
        pv = [ForecastPoint(timestamp=now + timedelta(hours=h), value=5.0) for h in range(24)]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[_battery("bat", capacity_kwh=5.0, max_charge_kw=2.0)],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, [0.25] * 24),
                ForecastQuantity.PV_GENERATION: pv,
            },
            horizon=timedelta(hours=24),
        )
        plan = await optimizer.optimize(ctx)
        # Plan should complete without error and produce intents
        assert plan is not None
        assert len(plan.intents) == 24


class TestMilpHigsOptimizerTerminalValue:
    """Verify that battery_cost_basis prevents selling stored energy below cost."""

    async def test_high_cost_basis_prevents_cheap_export(self) -> None:
        """With cost_basis = 0.25 €/kWh, the optimizer must not discharge to export
        at 0.082 €/kWh — even with no remaining load in the horizon.

        Without terminal value: optimizer sees 'free money' from exporting.
        With terminal value:    discharging costs 0.25 in terminal value but earns
                                only 0.082 from export → net loss → optimizer holds.
        """
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        grid_tariffs = site_tariffs(0.0, 0.082)
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=80.0)},
            storage_constraints=[_battery("bat", capacity_kwh=10.0, max_discharge_kw=3.0)],
            **grid_tariffs,
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, [0.25] * 24),
                # No consumption → no load to serve; exporting is the only use
            },
            horizon=timedelta(hours=24),
            battery_cost_basis={"bat": 0.25},   # stored energy cost 0.25 €/kWh
        )
        plan = await optimizer.optimize(ctx)
        # Export price (0.082) < cost_basis (0.25) → no discharge should occur
        discharge_intents = [i for i in plan.intents if i.power_kw < 0]
        assert not discharge_intents, (
            "Optimizer discharged battery to export at 0.082 €/kWh "
            "even though stored energy cost 0.25 €/kWh"
        )

    async def test_zero_cost_basis_allows_export(self) -> None:
        """With cost_basis = 0 (e.g. free PV charge), exporting at 0.082 is profitable."""
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        grid_tariffs = site_tariffs(0.0, 0.082)
        # Provide consumption so the battery has something to serve before exporting
        consumption = [ForecastPoint(timestamp=now + timedelta(hours=h), value=0.5)
                       for h in range(24)]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=80.0)},
            storage_constraints=[_battery("bat", capacity_kwh=10.0, max_discharge_kw=3.0)],
            **grid_tariffs,
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, [0.25] * 24),
                ForecastQuantity.CONSUMPTION: consumption,
            },
            horizon=timedelta(hours=24),
            battery_cost_basis={"bat": 0.0},   # free stored energy (charged from PV)
        )
        plan = await optimizer.optimize(ctx)
        # With zero basis, discharging to serve load or export is always profitable
        discharge_intents = [i for i in plan.intents if i.power_kw < 0]
        assert discharge_intents, "Expected discharge when stored energy was free"


class TestEvPvSourceConstraint:
    """PV-labeled EV slots must stay within the forecast PV surplus.

    Regression: the solver used to fill grid_allowed=False slots with
    battery/grid energy far beyond the available PV, which execution
    (openWB PV mode = real-surplus tracking) can never deliver.
    """

    # PV window: hours 1–8 relative to the forecast start.  The optimizer
    # plans from real wall-clock now, so the window must lie in the future.
    PV_WINDOW = range(1, 9)
    CONS_KW = 0.4

    @staticmethod
    def _now() -> datetime:
        return NOW

    @staticmethod
    def _goal(now: datetime, deadline_h: int = 20):
        from nornwatt.assets.ev import build_goal_from_parts
        return build_goal_from_parts(
            asset_id="ev1", device_id="cp", capacity_kwh=40.0,
            max_charge_kw=7.4, min_charge_kw=4.14, charge_limit_soc_pct=90.0,
            target_soc_pct=90.0, target_by=now + timedelta(hours=deadline_h),
            charge_curve=[], current_soc_pct=60.0, connected=True,
        )

    @classmethod
    def _pv_kw_at(cls, now: datetime, ts: datetime, pv_kw: float) -> float:
        h = int((ts - now).total_seconds() // 3600)
        return pv_kw if h in cls.PV_WINDOW else 0.0

    @classmethod
    def _ctx(cls, now: datetime, pv_kw: float, goal) -> OptimizationContext:
        pv = [ForecastPoint(timestamp=now + timedelta(hours=h),
                            value=pv_kw if h in cls.PV_WINDOW else 0.0) for h in range(24)]
        cons = [ForecastPoint(timestamp=now + timedelta(hours=h), value=cls.CONS_KW)
                for h in range(24)]
        return OptimizationContext(
            device_states={"cp": DeviceState(device_id="cp", soc_pct=60.0, available=True),
                           "bat": _state("bat", soc_pct=90.0)},
            storage_constraints=[_battery("bat", capacity_kwh=10.0)],
            **site_tariffs(0.30, 0.08),
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, [0.30] * 24),
                ForecastQuantity.PV_GENERATION: pv,
                ForecastQuantity.CONSUMPTION: cons,
            },
            horizon=timedelta(hours=24),
            ev_charging_goals=[goal],
        )

    async def test_pv_labeled_slots_never_exceed_forecast_surplus(self) -> None:
        now = self._now()
        goal = self._goal(now)
        # PV 2 kW < min charge 4.14 kW: PV slots are impossible, every
        # planned charging slot must be grid_allowed=True.
        plan = await MilpHigsOptimizer(step_minutes=60, precision=0.5).optimize(
            self._ctx(now, pv_kw=2.0, goal=goal)
        )
        ev_intents = [i for i in plan.intents if i.device_id == "cp" and i.power_kw > 0]
        assert ev_intents, "expected planned EV charging"
        for i in ev_intents:
            surplus = self._pv_kw_at(now, i.timestep, 2.0) - self.CONS_KW
            if not i.grid_allowed:
                assert i.power_kw <= max(0.0, surplus) + 0.05, (
                    f"pv-labeled slot {i.timestep} plans {i.power_kw} kW "
                    f"but only {surplus:.1f} kW PV surplus is available"
                )

    async def test_ample_pv_yields_pv_labeled_slots_within_surplus(self) -> None:
        now = self._now()
        goal = self._goal(now)
        plan = await MilpHigsOptimizer(step_minutes=60, precision=0.5).optimize(
            self._ctx(now, pv_kw=6.0, goal=goal)
        )
        ev_intents = [i for i in plan.intents if i.device_id == "cp" and i.power_kw > 0]
        pv_slots = [i for i in ev_intents if not i.grid_allowed]
        assert pv_slots, "with 6 kW PV the solver should plan PV-sourced slots"
        for i in pv_slots:
            assert i.power_kw <= 6.0 - self.CONS_KW + 0.05

    async def test_plan_carries_solved_flows(self) -> None:
        """Plans must expose the solver's per-slot site flows (effective PV,
        grid import/export) so the UI doesn't re-derive them from raw
        forecasts (which diverge e.g. via the live-PV floor)."""
        now = self._now()
        goal = self._goal(now)
        plan = await MilpHigsOptimizer(step_minutes=60, precision=0.5).optimize(
            self._ctx(now, pv_kw=6.0, goal=goal)
        )
        assert plan.flows, "expected solved flows on the plan"
        by_ts = {f.timestep: f for f in plan.flows}
        for i in plan.intents:
            if i.device_id == "cp" and i.power_kw > 0 and not i.grid_allowed:
                f = by_ts[i.timestep]
                # PV slot: solver reports no grid import beyond tolerance.
                assert f.grid_import_kw <= 0.05, (
                    f"pv slot {i.timestep} has solved grid import {f.grid_import_kw} kW"
                )
                assert f.pv_kw > 0.0


class TestLivePvBlend:
    """Current-hour PV: anchored at the live reading, linearly approaching
    the forecast value by the end of the hour (both directions)."""

    @staticmethod
    async def _flows(live_pv_w: float, forecast_kw: float):
        now = NOW
        pv = [ForecastPoint(timestamp=now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=h),
                            value=forecast_kw) for h in range(24)]
        ctx = OptimizationContext(
            device_states={
                "bat": _state("bat", soc_pct=50.0),
                "pv": DeviceState(device_id="pv", power_w=-live_pv_w),
            },
            storage_constraints=[_battery("bat")],
            **site_tariffs(0.30, 0.08),
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, [0.30] * 24),
                ForecastQuantity.PV_GENERATION: pv,
            },
            horizon=timedelta(hours=24),
            producer_device_ids={"pv"},
        )
        plan = await MilpHigsOptimizer(step_minutes=15, precision=0.5).optimize(ctx)
        hour_end = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        in_hour = [f for f in plan.flows if f.timestep < hour_end]
        after = [f for f in plan.flows if f.timestep >= hour_end]
        return in_hour, after

    async def test_live_above_forecast_blends_down(self) -> None:
        in_hour, after = await self._flows(live_pv_w=5_000.0, forecast_kw=2.0)
        assert in_hour, "expected slots in the current hour"
        # First slot anchored at (or near) the live 5 kW reading.
        assert in_hour[0].pv_kw >= 4.0
        # Monotonically approaching the forecast, never leaving [2, 5].
        vals = [f.pv_kw for f in in_hour]
        assert all(2.0 - 1e-6 <= v <= 5.0 + 1e-6 for v in vals)
        assert all(a >= b - 1e-6 for a, b in pairwise(vals))
        # Beyond the hour: pure forecast.
        assert all(abs(f.pv_kw - 2.0) < 1e-6 for f in after[:8])

    async def test_live_below_forecast_blends_up(self) -> None:
        in_hour, after = await self._flows(live_pv_w=1_000.0, forecast_kw=4.0)
        assert in_hour
        assert in_hour[0].pv_kw <= 2.0   # anchored near the live 1 kW
        vals = [f.pv_kw for f in in_hour]
        assert all(1.0 - 1e-6 <= v <= 4.0 + 1e-6 for v in vals)
        assert all(a <= b + 1e-6 for a, b in pairwise(vals))
        assert all(abs(f.pv_kw - 4.0) < 1e-6 for f in after[:8])


class TestInfeasibleSolveRaises:
    """A non-optimal/feasible solver status must raise, not emit an empty plan.

    Regression: emitting EnergyPlan() on infeasibility wiped every device's
    intents for that cycle (batteries, EVs, thresholds alike) with only a
    warning log. Raising lets the caller (server._run_plan_inner) keep the
    previous plan in place instead of silently stopping all charging.

    A car's goal never makes the plan fail: what it cannot get by its
    deadline is soft, and a model a car goal still makes infeasible is
    solved again without that goal.
    """

    @staticmethod
    def _goal(now: datetime, **kw):
        from nornwatt.assets.ev import EvChargingGoal

        # Needs 50 kWh but only 1 kW is available for the 2 phase1 hours
        # before the deadline (max 2 kWh deliverable).
        return EvChargingGoal(**{
            "asset_id": "ev1", "device_id": "cp", "capacity_kwh": 60.0,
            "max_charge_kw": 1.0, "min_charge_kw": 1.0, "charge_limit_soc_pct": 100.0,
            "target_soc_pct": 100.0, "target_by": now + timedelta(hours=2),
            "charge_curve": [], "current_soc_pct": 0.0, "connected": True,
            "phase1_required_kwh": 50.0, "phase2_required_kwh": 0.0,
            "phase2_duration_h": 0.0, "phase2_start_time": now + timedelta(hours=2), **kw,
        })

    @staticmethod
    def _ctx(now: datetime, goals) -> OptimizationContext:
        return OptimizationContext(
            device_states={
                "cp": DeviceState(device_id="cp", soc_pct=0.0, available=True),
                "bat": _state("bat", soc_pct=50.0),
            },
            storage_constraints=[_battery("bat")],
            forecasts={ForecastQuantity.PRICE: _hourly_prices(now, [0.25] * 24)},
            horizon=timedelta(hours=24),
            ev_charging_goals=goals,
            now=now,
        )

    @staticmethod
    def _infeasible_when(monkeypatch, broken) -> None:
        """Make the model infeasible whenever *broken(ev_goals)* is true."""
        build = MilpHigsOptimizer._build_model

        def build_model(self, *args, **kwargs):
            prob, variables = build(self, *args, **kwargs)
            if broken(kwargs.get("ev_goals") or []):
                x = pulp.LpVariable("broken", lowBound=0, upBound=1)
                prob += x >= 2, "broken"
            return prob, variables

        monkeypatch.setattr(MilpHigsOptimizer, "_build_model", build_model)

    async def test_an_unreachable_ev_deadline_charges_what_it_can(self) -> None:
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._ctx(NOW, [self._goal(NOW)]))
        cp = sorted((i.timestep, i.power_kw) for i in plan.intents if i.device_id == "cp")
        assert cp == [(NOW, 1.0), (NOW + timedelta(hours=1), 1.0)]
        assert plan.solve is not None and plan.solve.dropped_car_goals == []

    async def test_infeasible_without_a_car_raises(self, monkeypatch) -> None:
        self._infeasible_when(monkeypatch, lambda goals: True)
        optimizer = MilpHigsOptimizer(step_minutes=60)
        with pytest.raises(RuntimeError, match="solver returned 'Infeasible'"):
            await optimizer.optimize(self._ctx(NOW, [self._goal(NOW)]))

    async def test_a_car_goal_that_makes_the_plan_infeasible_is_left_out(self, monkeypatch) -> None:
        # Infeasible while ev2 has its goal; ev1 is fine.
        self._infeasible_when(monkeypatch, lambda goals: any(
            g.asset_id == "ev2" and g.phase1_required_kwh > 0 for g in goals))
        ev1 = self._goal(NOW, phase1_required_kwh=1.0)
        ev2 = self._goal(NOW, asset_id="ev2", device_id="cp2")
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._ctx(NOW, [ev1, ev2]))
        assert plan.solve is not None and plan.solve.dropped_car_goals == ["ev2"]
        # Proven infeasible: left out at once, no retry.
        assert plan.solve.dropped_car_goal_reasons == {"ev2": "infeasible"}
        assert not plan.solve.no_plan_by_time_limit and not plan.solve.retried
        assert plan.solve.retry_found_plan is None
        # ev1 keeps its goal; ev2 is not charged for its target.
        assert sum(i.reserved_kwh or 0.0 for i in plan.intents if i.device_id == "cp") == pytest.approx(1.0)
        assert not [i for i in plan.intents if i.device_id == "cp2" and i.power_kw > 0]
        assert [i for i in plan.intents if i.device_id == "bat"]


class TestNoPlanByTheTimeLimit:
    """A solve that stops at its time limit before it found any plan is no
    proof that a car's goal is impossible: it is solved once more with every
    goal, and a goal is left out only when that retry finds nothing either."""

    _goal = staticmethod(TestInfeasibleSolveRaises._goal)
    _ctx = staticmethod(TestInfeasibleSolveRaises._ctx)

    @staticmethod
    def _time_out_first(monkeypatch, solves: int) -> list[float | None]:
        """The first *solves* solver runs stop at once at their time limit
        (no plan found); returns the time limits of all runs."""
        get_solver = MilpHigsOptimizer._get_solver
        limits: list[float | None] = []

        def patched(self, *args, **kwargs):
            solver = get_solver(self, *args, **kwargs)
            limits.append(solver.timeLimit)
            if len(limits) <= solves:
                solver.timeLimit = 0.0
            return solver

        monkeypatch.setattr(MilpHigsOptimizer, "_get_solver", patched)
        return limits

    async def test_the_retry_plans_the_car_with_its_goal(self, monkeypatch) -> None:
        limits = self._time_out_first(monkeypatch, 1)
        goal = self._goal(NOW, phase1_required_kwh=1.0)
        plan = await MilpHigsOptimizer(step_minutes=60, precision=0.1).optimize(self._ctx(NOW, [goal]))
        s = plan.solve
        assert s is not None and s.dropped_car_goals == [] and s.dropped_car_goal_reasons == {}
        assert s.no_plan_by_time_limit and s.retried and s.retry_found_plan
        assert sum(i.reserved_kwh or 0.0 for i in plan.intents if i.device_id == "cp") == pytest.approx(1.0)
        # The relaxed solve gets the configured limit, the full one what is
        # left of it (at least its minimum).
        assert len(limits) == 3 and limits[0] == limits[1] == pytest.approx(10.5)
        assert 1.5 <= limits[2] <= 10.5

    async def test_a_goal_left_out_after_the_retry_is_left_out_for_time(self, monkeypatch) -> None:
        # The first solve finds nothing, nor does the retry.
        import nornwatt.plugins.milp_highs.optimizer as om

        self._time_out_first(monkeypatch, 1)
        monkeypatch.setattr(om, "_relaxed_car_start", lambda *args: None)
        goal = self._goal(NOW, phase1_required_kwh=1.0)
        plan = await MilpHigsOptimizer(step_minutes=60, precision=0.1).optimize(self._ctx(NOW, [goal]))
        s = plan.solve
        assert s is not None and s.dropped_car_goals == ["ev1"]
        assert s.dropped_car_goal_reasons == {"ev1": "time_limit"}
        assert s.no_plan_by_time_limit and s.retried and s.retry_found_plan is False
        assert [i for i in plan.intents if i.device_id == "bat"]

    async def test_a_plan_found_in_time_is_not_retried(self, monkeypatch) -> None:
        limits = self._time_out_first(monkeypatch, 0)
        goal = self._goal(NOW, phase1_required_kwh=1.0)
        plan = await MilpHigsOptimizer(step_minutes=60, precision=0.1).optimize(self._ctx(NOW, [goal]))
        s = plan.solve
        assert s is not None and not s.no_plan_by_time_limit and not s.retried
        assert s.retry_found_plan is None and len(limits) == 1


class TestEvSchedulingLogs:
    """The mandatory-block and scheduled-vs-required logs are the primary
    debugging aid for 'car not charged by morning' investigations — make
    sure they actually fire with the right severity."""

    async def test_phase2_mandatory_block_is_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        now = NOW
        from nornwatt.assets.ev import build_goal_from_parts
        # charge_limit well below current_soc so phase1 is 0 and phase2 spans
        # a wide enough SoC range (50% -> 90%) that its ~2 h duration at
        # 7.4 kW comfortably covers at least one hourly test step — a
        # narrower phase2 window can fall entirely between two hourly grid
        # points and register 0 slots, which isn't what this test targets.
        goal = build_goal_from_parts(
            asset_id="ev1", device_id="cp", capacity_kwh=40.0,
            max_charge_kw=7.4, min_charge_kw=4.14, charge_limit_soc_pct=50.0,
            target_soc_pct=90.0, target_by=now + timedelta(hours=10),
            charge_curve=[], current_soc_pct=60.0, connected=True,
            now=now,
        )
        assert not goal.infeasible
        assert goal.phase1_required_kwh == 0.0
        assert goal.phase2_required_kwh > 0.0
        ctx = OptimizationContext(
            device_states={"cp": DeviceState(device_id="cp", soc_pct=60.0, available=True),
                           "bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[_battery("bat")],
            forecasts={ForecastQuantity.PRICE: _hourly_prices(now, [0.25] * 24)},
            horizon=timedelta(hours=24),
            ev_charging_goals=[goal],
        )
        with caplog.at_level("INFO", logger="nornwatt.plugins.milp_highs"):
            await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
        assert any("mandatory block" in r.message for r in caplog.records)
        assert any("scheduled" in r.message and "UNDER-SCHEDULED" not in r.message
                   for r in caplog.records)

    async def test_overdue_goal_does_not_log_false_under_scheduled(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        now = NOW
        from nornwatt.assets.ev import build_goal_from_parts
        goal = build_goal_from_parts(
            asset_id="ev1", device_id="cp", capacity_kwh=40.0,
            max_charge_kw=7.4, min_charge_kw=4.14, charge_limit_soc_pct=80.0,
            target_soc_pct=90.0, target_by=now - timedelta(hours=2),
            charge_curve=[], current_soc_pct=60.0, connected=True,
            now=now, overdue=True,
        )
        assert goal.overdue
        ctx = OptimizationContext(
            device_states={"cp": DeviceState(device_id="cp", soc_pct=60.0, available=True),
                           "bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[_battery("bat")],
            forecasts={ForecastQuantity.PRICE: _hourly_prices(now, [0.25] * 24)},
            horizon=timedelta(hours=24),
            ev_charging_goals=[goal],
        )
        with caplog.at_level("INFO", logger="nornwatt.plugins.milp_highs"):
            await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
        assert not any("UNDER-SCHEDULED" in r.message for r in caplog.records)


class TestMandatoryBlockMidSlot:
    """Regression (2026-09-27): a forced window starting mid-slot (override set
    at 10:07, deadline 11:00) dropped the current 10:00-10:15 slot because
    only slots *starting* inside the window were counted. The plan showed EV
    charging beginning at 10:15 ("starts in 7 minutes") while the control
    loop was already charging, and the MILP ignored ~11 kW of EV load in the
    current slot when planning the house batteries."""

    async def test_current_slot_is_included_when_forcing_starts_mid_slot(self, monkeypatch) -> None:
        from nornwatt.assets.ev import EvChargingGoal

        _now = NOW
        t0 = _now - timedelta(minutes=_now.minute % 15)   # optimizer's first slot
        start = t0 + timedelta(minutes=7)
        _freeze_optimizer_clock(monkeypatch, start)        # forcing starts "now"
        target_by = t0 + timedelta(minutes=60)
        max_kw = 11.0
        forced_kwh = max_kw * 53 / 60                      # 53 min of forcing
        goal = EvChargingGoal(
            asset_id="ev1", device_id="cp", capacity_kwh=77.0,
            max_charge_kw=max_kw, min_charge_kw=4.14, charge_limit_soc_pct=90.0,
            target_soc_pct=35.0, target_by=target_by, charge_curve=[],
            current_soc_pct=23.0, connected=True,
            phase1_required_kwh=0.0, phase2_required_kwh=forced_kwh,
            phase2_duration_h=forced_kwh / max_kw, phase2_start_time=start,
            infeasible=True,
        )
        ctx = OptimizationContext(
            device_states={"cp": DeviceState(device_id="cp", soc_pct=23.0, available=True),
                           "bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[_battery("bat")],
            forecasts={ForecastQuantity.PRICE: _hourly_prices(t0, [0.25] * 24)},
            horizon=timedelta(hours=24),
            ev_charging_goals=[goal],
        )
        plan = await MilpHigsOptimizer(step_minutes=15).optimize(ctx)

        ev = sorted((i for i in plan.intents if i.device_id == "cp"), key=lambda i: i.timestep)
        assert [i.timestep for i in ev] == [t0 + timedelta(minutes=15 * k) for k in range(4)]
        # Current slot: full charger power, but only the 8 overlapping minutes of energy.
        assert ev[0].power_kw == max_kw
        assert ev[0].reserved_kwh == pytest.approx(max_kw * 8 / 60, abs=0.01)
        # Whole forced window accounted for — no missing slot.
        assert sum(i.reserved_kwh for i in ev) == pytest.approx(forced_kwh, abs=0.01)


class TestEvDeadlineBeyondHorizon:
    """Phase-1 energy for a deadline beyond the planning horizon must not be
    forced into the horizon. Regressions:
    - a far-off weekly target charged everything early from the grid;
    - a no-schedule (pv_only) goal without enough forecast PV made the whole
      model infeasible, freezing every device on the previous plan.
    """

    @staticmethod
    def _now() -> datetime:
        return NOW

    @staticmethod
    def _goal(now: datetime, target_by: datetime, *, soc: float = 20.0, pv_only: bool = False):
        from nornwatt.assets.ev import build_goal_from_parts
        return build_goal_from_parts(
            asset_id="ev1", device_id="cp", capacity_kwh=77.0,
            max_charge_kw=11.0, min_charge_kw=4.14, charge_limit_soc_pct=90.0,
            target_soc_pct=90.0, target_by=target_by, charge_curve=[],
            current_soc_pct=soc, connected=True, pv_only=pv_only,
        )

    @staticmethod
    def _ctx(now: datetime, goal, *, pv_kw: float = 0.0) -> OptimizationContext:
        pv = [ForecastPoint(timestamp=now + timedelta(hours=h), value=pv_kw) for h in range(24)]
        return OptimizationContext(
            device_states={"cp": DeviceState(device_id="cp", soc_pct=goal.current_soc_pct, available=True),
                           "bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[_battery("bat")],
            **site_tariffs(0.30, 0.08),
            forecasts={ForecastQuantity.PRICE: _hourly_prices(now, [0.30] * 24),
                       ForecastQuantity.PV_GENERATION: pv},
            horizon=timedelta(hours=24),
            ev_charging_goals=[goal],
            # A new ledger starts at the import price.
            battery_cost_basis={"bat": 0.30},
        )

    @staticmethod
    def _ev_kwh(plan) -> float:
        return sum(i.reserved_kwh for i in plan.intents if i.device_id == "cp")

    async def test_pv_only_goal_without_enough_pv_does_not_freeze_the_plan(self) -> None:
        now = self._now()
        goal = self._goal(now, now + timedelta(hours=168), pv_only=True)
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._ctx(now, goal))
        # Solved (no RuntimeError) and the battery still got a real plan.
        assert any(i.device_id == "bat" for i in plan.intents)
        assert self._ev_kwh(plan) == 0.0

    async def test_far_deadline_buys_no_grid_energy_early(self) -> None:
        now = self._now()
        goal = self._goal(now, now + timedelta(hours=48))
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._ctx(now, goal))
        assert self._ev_kwh(plan) == 0.0

    async def test_far_deadline_still_absorbs_pv_surplus(self) -> None:
        now = self._now()
        goal = self._goal(now, now + timedelta(hours=48))
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._ctx(now, goal, pv_kw=8.0))
        assert self._ev_kwh(plan) > 10.0

    async def test_part_that_cannot_fit_after_the_horizon_is_still_forced(self) -> None:
        now = self._now()
        # Deadline 1 h after the 24 h horizon ends: at most 11 kWh can come
        # after it, so ~42.9 of the 53.9 kWh needed must land inside.
        goal = self._goal(now, now + timedelta(hours=25))
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._ctx(now, goal))
        assert self._ev_kwh(plan) >= goal.phase1_required_kwh - 11.0 - 0.1


class TestPartialFirstSlot:
    """Slot 0 starts at the last step boundary, up to a step in the past.
    Only the part still ahead is plannable: energy bounds must shrink to it,
    and the power handed to the control loop must be energy / remaining
    time — otherwise a 5-minute remainder planned as 15 minutes promises
    3× the energy, and the live setpoint comes out at a third."""

    @staticmethod
    def _setup(monkeypatch, ev_goal=None):
        now = NOW
        t0 = now - timedelta(minutes=now.minute % 15)
        _freeze_optimizer_clock(monkeypatch, t0 + timedelta(minutes=10))   # 5 min left
        prices = [ForecastPoint(timestamp=t0 + timedelta(minutes=15 * k), value=0.05 if k == 0 else 0.40)
                  for k in range(96)]
        cons = [ForecastPoint(timestamp=t0 + timedelta(minutes=15 * k), value=1.0) for k in range(96)]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=20.0),
                           "cp": DeviceState(device_id="cp", soc_pct=40.0, available=True)},
            storage_constraints=[_battery("bat", max_charge_kw=3.0)],
            forecasts={ForecastQuantity.PRICE: prices, ForecastQuantity.CONSUMPTION: cons},
            horizon=timedelta(hours=24),
            ev_charging_goals=[ev_goal] if ev_goal else [],
        )
        return t0, ctx

    async def test_battery_first_slot_energy_and_power(self, monkeypatch) -> None:
        t0, ctx = self._setup(monkeypatch)
        plan = await MilpHigsOptimizer(step_minutes=15).optimize(ctx)
        first = next(i for i in plan.intents if i.device_id == "bat" and i.timestep == t0)
        assert first.reserved_kwh == pytest.approx(3.0 * 5 / 60, abs=0.01)
        assert first.power_kw == pytest.approx(3.0, abs=0.01)

    async def test_ev_first_slot_energy_is_capped_to_remaining_time(self, monkeypatch) -> None:
        from nornwatt.assets.ev import build_goal_from_parts
        now = NOW
        t0 = now - timedelta(minutes=now.minute % 15)
        goal = build_goal_from_parts(
            asset_id="ev1", device_id="cp", capacity_kwh=40.0, max_charge_kw=11.0,
            min_charge_kw=4.14, charge_limit_soc_pct=90.0, target_soc_pct=50.0,
            target_by=t0 + timedelta(hours=3), charge_curve=[], current_soc_pct=40.0,
            connected=True,
        )
        t0, ctx = self._setup(monkeypatch, goal)
        plan = await MilpHigsOptimizer(step_minutes=15).optimize(ctx)
        ev = [i for i in plan.intents if i.device_id == "cp"]
        first = next((i for i in ev if i.timestep == t0), None)
        assert first is not None                       # cheapest slot is used...
        assert first.reserved_kwh <= 11.0 * 5 / 60 + 0.01   # ...but only 5 min of it
        assert sum(i.reserved_kwh for i in ev) >= goal.phase1_required_kwh - 0.01


class TestEvPvSlotSharesRealSurplus:
    """A PV-labelled EV slot runs as openWB PV mode, which only takes the
    surplus actually left at the grid point. The plan must therefore never
    import from the grid in such a slot — previously a grid-capable battery
    could charge from the same forecast surplus (topping up from the grid),
    so the plan counted PV energy for the car that the battery took."""

    async def test_no_grid_import_in_pv_labelled_ev_slots(self) -> None:
        from nornwatt.assets.ev import build_goal_from_parts

        now = NOW
        # Midday: 6 kW PV, cheap; evening: expensive → battery wants to fill up
        # at midday, exactly when the car wants the same surplus. Car (32 kWh)
        # + battery (9 kWh) exceed the 33.6 kWh midday surplus.
        pv = [ForecastPoint(timestamp=now + timedelta(hours=h), value=6.0 if 1 <= h <= 6 else 0.0)
              for h in range(24)]
        prices = _hourly_prices(now, [0.20 if 1 <= h <= 6 else 0.45 for h in range(24)])
        cons = [ForecastPoint(timestamp=now + timedelta(hours=h), value=0.4) for h in range(24)]
        goal = build_goal_from_parts(
            asset_id="ev1", device_id="cp", capacity_kwh=40.0, max_charge_kw=11.0,
            min_charge_kw=4.14, charge_limit_soc_pct=90.0, target_soc_pct=90.0,
            target_by=now + timedelta(hours=20), charge_curve=[], current_soc_pct=10.0,
            connected=True,
        )
        ctx = OptimizationContext(
            device_states={"cp": DeviceState(device_id="cp", soc_pct=10.0, available=True),
                           "bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[_battery("bat", capacity_kwh=10.0, max_charge_kw=3.0)],
            **site_tariffs(0.30, 0.08),
            forecasts={ForecastQuantity.PRICE: prices, ForecastQuantity.PV_GENERATION: pv,
                       ForecastQuantity.CONSUMPTION: cons},
            horizon=timedelta(hours=24),
            ev_charging_goals=[goal],
        )
        plan = await MilpHigsOptimizer(step_minutes=60, precision=0.5).optimize(ctx)
        pv_slots = {i.timestep for i in plan.intents
                    if i.device_id == "cp" and i.power_kw > 0 and not i.grid_allowed}
        assert pv_slots, "scenario should produce PV-labelled EV slots"
        imports = {f.timestep: f.grid_import_kw for f in plan.flows}
        for ts in pv_slots:
            assert imports[ts] < 0.01, f"PV-labelled EV slot {ts} imports {imports[ts]} kW"


class TestEvUrgencyTiebreak:
    """With flat prices every slot before the deadline is equally cheap, so
    the model was fully degenerate: the solver placed phase-1 charging at
    arbitrary, often late slots (+18.5 h for a +30 h deadline in this very
    setup), and each 15-minute replan could pick different ones — deferring
    charging towards the deadline. The earliest slots must win, while a
    genuinely cheaper source (PV) must still be preferred.

    Moving one slot of charging a few hours later costs well below the
    default 0.01 € gap, so these tests solve exactly (precision 1.0)."""

    @staticmethod
    def _run(pv: bool):
        from nornwatt.assets.ev import build_goal_from_parts

        now = NOW
        goal = build_goal_from_parts(
            asset_id="ev1", device_id="cp", capacity_kwh=77.0, max_charge_kw=11.0,
            min_charge_kw=4.14, charge_limit_soc_pct=90.0, target_soc_pct=90.0,
            target_by=now + timedelta(hours=30), charge_curve=[], current_soc_pct=60.0,
            connected=True,
        )   # 23.1 kWh → ~2 h at 11 kW
        fc = {
            ForecastQuantity.PRICE: _hourly_prices(now, [0.30] * 48),
            ForecastQuantity.CONSUMPTION: [ForecastPoint(timestamp=now + timedelta(hours=h), value=0.6)
                                           for h in range(48)],
        }
        if pv:
            fc[ForecastQuantity.PV_GENERATION] = [
                ForecastPoint(timestamp=now + timedelta(hours=h), value=8.0 if 20 <= h <= 26 else 0.0)
                for h in range(48)]
        ctx = OptimizationContext(
            device_states={"cp": DeviceState(device_id="cp", soc_pct=60.0, available=True),
                           "bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[_battery("bat")],
            **site_tariffs(0.30, 0.08),
            forecasts=fc,
            horizon=timedelta(hours=47),
            ev_charging_goals=[goal],
        )
        return now, goal, ctx

    async def test_flat_prices_charge_as_early_as_possible(self) -> None:
        now, goal, ctx = self._run(pv=False)
        plan = await MilpHigsOptimizer(step_minutes=15, precision=1.0).optimize(ctx)
        ev = [i for i in plan.intents if i.device_id == "cp"]
        assert sum(i.reserved_kwh for i in ev) >= goal.phase1_required_kwh - 0.01
        assert max(i.timestep for i in ev) <= now + timedelta(hours=4)

    async def test_cheaper_pv_later_still_wins_over_earliness(self) -> None:
        now, goal, ctx = self._run(pv=True)
        plan = await MilpHigsOptimizer(step_minutes=15, precision=1.0).optimize(ctx)
        ev = [i for i in plan.intents if i.device_id == "cp"]
        assert sum(i.reserved_kwh for i in ev) >= goal.phase1_required_kwh - 0.01
        assert min(i.timestep for i in ev) >= now + timedelta(hours=20)


class TestSecondaryTariffLoad:
    """A separately billed load (heat pump on its own tariff) is its own zone.

    Regression: tariffs used to be blended into one price weighted by load.
    A large, cheaply billed heat pump load then flattened the price curve,
    so the car charged in expensive spot hours and the battery saw no spread.
    """

    HP_PRICE = 0.18

    @staticmethod
    def _now() -> datetime:
        return NOW

    @staticmethod
    def _series(now: datetime, values: list[float]) -> list[ForecastPoint]:
        return [ForecastPoint(timestamp=now + timedelta(hours=h), value=v)
                for h, v in enumerate(values)]

    def _ctx(self, now, *, prices, household_kw, heatpump_kw, soc=10.0, pv_kw=None,
             ev_goal=None, hp_as_secondary=True, export_price=0.08, basis=0.0):
        from nornwatt.core.optimizer import SecondaryTariffLoad

        n = len(prices)
        total = [household_kw + heatpump_kw] * n
        forecasts = {
            ForecastQuantity.PRICE: self._series(now, prices),
            ForecastQuantity.CONSUMPTION: self._series(now, total),
        }
        if pv_kw is not None:
            forecasts[ForecastQuantity.PV_GENERATION] = self._series(now, pv_kw)
        states = {"bat": _state("bat", soc_pct=soc)}
        if ev_goal is not None:
            states["cp"] = DeviceState(device_id="cp", soc_pct=ev_goal.current_soc_pct, available=True)
        return OptimizationContext(
            device_states=states,
            storage_constraints=[_battery("bat", capacity_kwh=10.0, max_charge_kw=3.0)],
            **site_tariffs(0.0, export_price),
            forecasts=forecasts,
            horizon=timedelta(hours=n),
            ev_charging_goals=[ev_goal] if ev_goal else [],
            secondary_loads=[SecondaryTariffLoad(
                tariff_id="heatpump",
                load=self._series(now, [heatpump_kw] * n),
                prices=self._series(now, [self.HP_PRICE] * n),
            )] if hp_as_secondary else [],
            battery_cost_basis={"bat": basis},
        )

    @staticmethod
    def _bat_kw(plan, now) -> list[float]:
        by_ts = {i.timestep: i.power_kw for i in plan.intents if i.device_id == "bat"}
        return [by_ts.get(now + timedelta(hours=h), 0.0) for h in range(len(by_ts))]

    async def test_battery_arbitrage_unaffected_by_heatpump_load(self) -> None:
        """Cheap/expensive spot hours drive the battery the same with or
        without a big heat pump load next to it."""
        now = self._now()
        prices = [0.10] * 3 + [0.40] * 21
        opt = MilpHigsOptimizer(step_minutes=60)
        without = await opt.optimize(self._ctx(now, prices=prices, household_kw=1.0, heatpump_kw=0.0))
        with_hp = await opt.optimize(self._ctx(now, prices=prices, household_kw=1.0, heatpump_kw=3.0))
        kw_without, kw_with = self._bat_kw(without, now), self._bat_kw(with_hp, now)
        assert sum(k for k in kw_with[:3] if k > 0) == pytest.approx(
            sum(k for k in kw_without[:3] if k > 0), abs=0.01)
        assert sum(k for k in kw_with[:3] if k > 0) > 5.0      # really charges when cheap
        assert sum(-k for k in kw_with[3:] if k < 0) > 5.0     # and discharges when dear

    async def test_ev_charges_in_cheapest_primary_hours(self) -> None:
        """The car pays the primary price: it must pick the cheap spot hours
        even though the heat pump dominates the load in the other hours."""
        from nornwatt.assets.ev import build_goal_from_parts

        now = self._now()
        prices = [0.40] * 4 + [0.25] * 2 + [0.40] * 6
        goal = build_goal_from_parts(
            asset_id="ev1", device_id="cp", capacity_kwh=40.0,
            max_charge_kw=11.0, min_charge_kw=4.14, charge_limit_soc_pct=90.0,
            target_soc_pct=90.0, target_by=now + timedelta(hours=11),
            charge_curve=[], current_soc_pct=50.0, connected=True,
        )
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(
            self._ctx(now, prices=prices, household_kw=0.5, heatpump_kw=3.0, ev_goal=goal))
        ev = {i.timestep: i.reserved_kwh for i in plan.intents if i.device_id == "cp"}
        cheap = sum(kwh for ts, kwh in ev.items()
                    if now + timedelta(hours=4) <= ts < now + timedelta(hours=6))
        assert cheap == pytest.approx(sum(ev.values()), abs=0.5)
        assert cheap > 10.0

    async def test_discharge_into_heatpump_load_is_valued_at_heatpump_price(self) -> None:
        """With no household load, discharging only saves the heat pump price,
        which is below what the stored energy is worth (its cost basis,
        0.30) — so hold it.  The same load billed at the primary price would
        be worth discharging for."""
        now = self._now()
        prices = [0.40] * 12
        opt = MilpHigsOptimizer(step_minutes=60)
        as_secondary = await opt.optimize(
            self._ctx(now, prices=prices, household_kw=0.0, heatpump_kw=2.0, soc=90.0, basis=0.30))
        as_primary = await opt.optimize(
            self._ctx(now, prices=prices, household_kw=0.0, heatpump_kw=2.0, soc=90.0,
                      hp_as_secondary=False, basis=0.30))
        assert all(k >= -0.01 for k in self._bat_kw(as_secondary, now))
        assert any(k < -0.5 for k in self._bat_kw(as_primary, now))

    async def test_pv_surplus_feeds_heatpump_before_export(self) -> None:
        """Household surplus covers the heat pump first; only the rest is exported."""
        now = self._now()
        n = 6
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(
            self._ctx(now, prices=[0.30] * n, household_kw=0.5, heatpump_kw=1.0,
                      pv_kw=[4.0] * n, soc=95.0,  # battery full: surplus has nowhere else to go
                      basis=0.30))  # stored at the import price: not worth using now
        for flow in plan.flows[1:]:
            assert flow.grid_import_kw == pytest.approx(0.0, abs=0.01)
            assert flow.grid_export_kw == pytest.approx(4.0 - 0.5 - 1.0, abs=0.01)

    async def test_site_import_includes_heatpump_load(self) -> None:
        now = self._now()
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(
            self._ctx(now, prices=[0.30] * 6, household_kw=0.5, heatpump_kw=2.0, soc=10.0))
        for flow in plan.flows[1:]:
            assert flow.grid_import_kw == pytest.approx(2.5, abs=0.01)

    def test_no_phantom_path_when_primary_price_is_below_heatpump_price(self) -> None:
        """A cheap spot hour must not 'buy' primary energy for the heat pump:
        the primary meter cannot import and pass surplus on at the same time."""
        import pulp

        opt = MilpHigsOptimizer(step_minutes=60)
        n = 4
        bat = _battery("bat", capacity_kwh=10.0)
        prob, v = opt._build_model(
            n, 1.0, [bat],
            net_load=[0.5] * n,                 # household, kWh per step
            prices=[0.05] * n,                  # spot far below the heat pump tariff
            export_prices=[0.08] * n,
            initial_energy={"bat": 1.0},
            terminal_value_basis={"bat": 0.0},
            secondary_load=[[2.0] * n],
            secondary_prices=[[self.HP_PRICE] * n],
        )
        prob.solve(pulp.HiGHS(msg=False))
        for t in range(n):
            g_imp, x = pulp.value(v["g_imp"][t]), pulp.value(v["x"][t])
            assert min(g_imp, x) == pytest.approx(0.0, abs=1e-6)
        # the heat pump load is bought on its own tariff unless the battery covers it
        bought = sum(pulp.value(v["s_imp"][(0, t)]) for t in range(n))
        discharged = sum(pulp.value(v["d"][("bat", t)]) for t in range(n))
        assert bought + discharged >= 4 * 2000.0 - 1.0


class TestChargeIntentGridLabel:
    """A charge intent allows grid import only where the plan imports (#79)."""

    @staticmethod
    async def _plan(now: datetime, pv_kw: list[float], load_kw: float, prices: list[float]):
        def series(values: list[float]) -> list[ForecastPoint]:
            return [ForecastPoint(timestamp=now + timedelta(hours=h), value=v) for h, v in enumerate(values)]
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[_battery("bat", capacity_kwh=10.0, max_charge_kw=3.0)],
            forecasts={
                ForecastQuantity.PRICE: series(prices),
                ForecastQuantity.PV_GENERATION: series(pv_kw),
                ForecastQuantity.CONSUMPTION: series([load_kw] * len(prices)),
            },
            horizon=timedelta(hours=len(prices)),
        )
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
        flows = {f.timestep: f for f in plan.flows}
        return [
            (i, flows[i.timestep]) for i in plan.intents
            if i.power_kw > 0 and i.timestep in flows
        ]

    async def test_pv_covered_charge_is_pv_only_and_grid_charge_is_grid_allowed(self) -> None:
        now = NOW
        # Hours 1–2: cheap grid, no PV.  Hours 4–7: 3 kW PV over a 0.5 kW load.
        # Evening expensive, so the battery fills from both.
        prices = [0.30, 0.05, 0.05, 0.30, 0.30, 0.30, 0.30, 0.30] + [0.60] * 16
        pv = [0.0, 0.0, 0.0, 0.0, 3.0, 3.0, 3.0, 3.0] + [0.0] * 16
        charges = await self._plan(now, pv, 0.5, prices)
        assert charges, "expected charging"
        for intent, flow in charges:
            if flow.grid_import_kw > 0.001:
                assert intent.grid_allowed, f"{intent.timestep}: imports, must be grid_allowed"
            else:
                assert not intent.grid_allowed, f"{intent.timestep}: PV-covered, must be PV-only"
        assert any(i.grid_allowed for i, _f in charges), "expected a grid-charge slot"
        assert any(not i.grid_allowed for i, _f in charges), "expected a PV-only charge slot"


class TestTerminalValueAbovePvRefill:
    """Energy the next day's PV would refill anyway is not worth holding."""

    @staticmethod
    def _ctx(now: datetime, refill: dict[str, float]) -> OptimizationContext:
        # Night at 0.50 €/kWh, then an evening peak at 0.60 €/kWh.  Stored at
        # 0.45 with 0.05 wear, the end value is 0.50: the night (0.50 × 0.95)
        # is below it and the peak (0.60 × 0.95) above, so without a refill
        # the battery only covers the peak (charging from the grid at night
        # does not pay: 0.50 / 0.95 + 0.05 > 0.50).  Above the refill the end
        # energy is only worth its basis, 0.45, so the night uses it.
        prices = [0.50] * 8 + [0.60] * 4
        bat = _battery("bat", max_discharge_kw=2.0).model_copy(
            update={"purchase_price_eur": 500.0, "cycle_life": 1000})  # 0.05 €/kWh wear
        return OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=90.0)},
            storage_constraints=[bat],
            battery_cost_basis={"bat": 0.45},
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.CONSUMPTION: _hourly_prices(now, [0.5] * 12),
            },
            **site_tariffs(0.50, 0.08),
            horizon=timedelta(hours=12),
            battery_refill_kwh=refill,
        )

    async def test_holds_for_the_peak_without_refill(self) -> None:
        now = NOW
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._ctx(now, {}))
        intents = sorted(plan.intents, key=lambda i: i.timestep)
        assert all(i.power_kw >= -1e-6 for i in intents[:8]), "cheap night hours are held"
        assert intents[-1].stored_energy_kwh > 5.0

    async def test_uses_the_night_when_pv_refills_the_battery(self) -> None:
        now = NOW
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._ctx(now, {"bat": 9.5}))
        intents = sorted(plan.intents, key=lambda i: i.timestep)
        assert sum(-i.power_kw for i in intents[:8] if i.power_kw < 0) > 3.0
        assert intents[-1].stored_energy_kwh < 3.5

    async def test_small_refill_keeps_what_the_pv_cannot_replace(self) -> None:
        now = NOW
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._ctx(now, {"bat": 4.0}))
        intents = sorted(plan.intents, key=lambda i: i.timestep)
        # Without a refill the plan ends at ~6.9 kWh.  Above 9.5 − 4 = 5.5 kWh
        # the end energy is cheap: the night uses what lies above, and the
        # plan ends at the level the PV can top up.
        assert sum(-i.power_kw for i in intents[:8] if i.power_kw < 0) > 1.0
        assert intents[-1].stored_energy_kwh == pytest.approx(5.5, abs=0.3)


class TestEndValueIsCostBasisPlusWear:
    """Energy left at the end of the plan is worth its cost basis plus the
    battery's wear per stored kWh, for every battery; no price percentile."""

    @staticmethod
    def _now() -> datetime:
        return NOW

    @staticmethod
    def _ctx(now: datetime, prices: list[float], bat: StorageConstraints, *,
             soc: float = 90.0, basis: float = 0.0) -> OptimizationContext:
        return OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=soc)},
            storage_constraints=[bat],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.CONSUMPTION: _hourly_prices(now, [1.0] * len(prices)),
            },
            **site_tariffs(prices[0], 0.0),
            horizon=timedelta(hours=len(prices)),
            battery_cost_basis={"bat": basis},
        )

    @staticmethod
    def _discharged_kwh(plan) -> float:
        return sum(-i.power_kw for i in plan.intents if i.device_id == "bat" and i.power_kw < 0)

    async def test_discharges_only_above_basis_plus_wear(self) -> None:
        # Stored at 0.30 with 0.05 wear: worth 0.35 per stored kWh.  At 0.36
        # a stored kWh saves 0.36 × 0.95 = 0.342 (below), at 0.40 it saves 0.38.
        # (No capacity left after the rated cycles: the whole price is wear;
        # no planning margin.)
        now = self._now()
        bat = _battery("bat").model_copy(update={
            "purchase_price_eur": 500.0, "cycle_life": 1000, "capacity_left_pct": 0.0,
            "trade_margin_eur_per_kwh": 0.0})
        assert bat.degradation_cost_per_kwh == pytest.approx(0.05)
        opt = MilpHigsOptimizer(step_minutes=60)
        below = await opt.optimize(self._ctx(now, [0.36] * 12, bat, basis=0.30))
        above = await opt.optimize(self._ctx(now, [0.40] * 12, bat, basis=0.30))
        assert self._discharged_kwh(below) < 0.01
        assert self._discharged_kwh(above) > 5.0

    async def test_pv_only_battery_gets_the_same_rule(self) -> None:
        # A battery that never charges from the grid, nothing paid for its
        # energy: worth only its wear, so it covers the load in the cheap
        # hours too (the old 30th-percentile value, 0.40 here, held it then).
        now = self._now()
        bat = _battery("bat", capacity_kwh=40.0).model_copy(
            update={"no_grid_charge": True, "purchase_price_eur": 2000.0, "cycle_life": 1000,
                    "capacity_left_pct": 0.0})
        assert bat.degradation_cost_per_kwh == pytest.approx(0.05)
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(
            self._ctx(now, [0.10] * 4 + [0.40] * 8, bat, basis=0.0))
        cheap = sorted((i for i in plan.intents if i.device_id == "bat"), key=lambda i: i.timestep)[:4]
        assert all(i.power_kw < -0.9 for i in cheap)


class TestSelfConsumption:
    """Constant self-consumption drains the stored energy in the plan (#158)."""

    async def test_idle_battery_loses_its_self_consumption(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        bat = _battery("bat", capacity_kwh=10.0).model_copy(update={"self_consumption_w": 100.0})
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[bat],
            forecasts={ForecastQuantity.PRICE: _hourly_prices(now, [0.30] * 12)},
            horizon=timedelta(hours=12),
            battery_cost_basis={"bat": 0.30},  # stored at the import price
        )
        plan = await optimizer.optimize(ctx)
        stored = [i.stored_energy_kwh for i in plan.intents if i.device_id == "bat"]
        assert all(i.power_kw == 0.0 for i in plan.intents)
        # 0.1 kWh per full hour (slot 0 is partial), nothing else moves
        drops = [a - b for a, b in pairwise(stored)]
        assert drops and all(x == pytest.approx(0.1, abs=1e-3) for x in drops)
        assert stored[0] < 5.0

    async def test_battery_at_min_soc_takes_its_draw_from_the_grid(self) -> None:
        """Pinned at its minimum the battery cannot supply the draw: the plan
        stays feasible and the stored energy stays at the minimum."""
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        bat = _battery("bat", capacity_kwh=10.0, min_soc_pct=50.0, max_soc_pct=50.0).model_copy(
            update={"self_consumption_w": 100.0})
        ctx = OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=50.0)},
            storage_constraints=[bat],
            forecasts={ForecastQuantity.PRICE: _hourly_prices(now, [0.30] * 12)},
            horizon=timedelta(hours=12),
        )
        plan = await optimizer.optimize(ctx)
        stored = [i.stored_energy_kwh for i in plan.intents if i.device_id == "bat"]
        assert stored and all(s == pytest.approx(5.0, abs=0.01) for s in stored)


class TestSolveStatsAndSpeedups:
    """How a plan was solved, and the speed-ups of #72: the absolute gap
    floor with the LP polish, the relaxed battery direction with its repair,
    and the warm start from the previous plan."""

    @staticmethod
    def _now() -> datetime:
        return datetime(2026, 6, 1, 6, 0, tzinfo=UTC)

    @staticmethod
    def _cooler(device_id: str = "cooler") -> ThresholdConstraints:
        return ThresholdConstraints(
            device_id=device_id, bottom_threshold=24.0, top_threshold=26.0, unit="°C",
            direction="reduces", rated_power_kw=0.5, active_rate_per_h=2.0, drift_rate_per_h=0.5,
        )

    def _ctx(self, now: datetime, *, hours: int = 24, cooler: str = "cooler",
             pv_peak: float = 5.0, prices: list[float] | None = None,
             secondary_price: float | None = None, soc: float | None = None,
             measured: float = 25.0) -> OptimizationContext:
        from nornwatt.core.optimizer import SecondaryTariffLoad

        base = self._now()
        n = hours + 100
        def at(h: int) -> datetime:
            return base + timedelta(hours=h)
        price = prices or [0.20 + 0.15 * ((h % 24) in (7, 8, 18, 19, 20)) - 0.08 * ((h % 24) in (2, 3, 4))
                           for h in range(n)]
        pv = [max(0.0, pv_peak * (1 - abs((h % 24) - 13) / 6)) for h in range(n)]
        forecasts = {
            ForecastQuantity.PRICE: [ForecastPoint(timestamp=at(h), value=price[h % len(price)])
                                     for h in range(n)],
            ForecastQuantity.CONSUMPTION: [ForecastPoint(timestamp=at(h), value=0.8) for h in range(n)],
            ForecastQuantity.PV_GENERATION: [ForecastPoint(timestamp=at(h), value=pv[h])
                                             for h in range(n)],
        }
        secondary = []
        if secondary_price is not None:
            secondary = [SecondaryTariffLoad(
                tariff_id="heatpump",
                load=[ForecastPoint(timestamp=at(h), value=0.5) for h in range(n)],
                prices=[ForecastPoint(timestamp=at(h), value=secondary_price) for h in range(n)],
            )]
            forecasts[ForecastQuantity.CONSUMPTION] = [
                ForecastPoint(timestamp=at(h), value=1.3) for h in range(n)]
        return OptimizationContext(
            device_states={
                "a": _state("a", soc or 40.0), "b": _state("b", soc or 60.0),
                cooler: DeviceState(device_id=cooler, extra={"measured_value": measured}),
            },
            storage_constraints=[
                _battery("a", capacity_kwh=8.0, max_charge_kw=3.0, max_discharge_kw=3.0)
                .model_copy(update={"charge_efficiency": 0.9, "discharge_efficiency": 0.9}),
                _battery("b", capacity_kwh=5.0, max_charge_kw=2.0, max_discharge_kw=2.0)
                .model_copy(update={"charge_efficiency": 0.95, "discharge_efficiency": 0.95}),
            ],
            threshold_constraints=[self._cooler(cooler)],
            **site_tariffs(0.30, 0.08),
            forecasts=forecasts,
            horizon=timedelta(hours=hours),
            battery_cost_basis={"a": 0.15, "b": 0.15},
            secondary_loads=secondary,
            now=now,
        )

    @staticmethod
    def _cost(plan) -> float:
        cost = 0.0
        for f in plan.flows:
            h = f.hours or 1.0
            cost += f.grid_import_kw * h * f.import_price - f.grid_export_kw * h * f.export_price
            cost += sum(kw * h * p for kw, p in zip(f.secondary_kw, f.secondary_prices, strict=False))
        return cost - 0.15 * sum(plan.flows[-1].stored_kwh.values())

    @staticmethod
    def _assert_one_direction(plan, ctx: OptimizationContext) -> None:
        """Each slot's stored energy moves exactly as its intent says: a
        battery that also discharged (or charged) in a charging (discharging)
        slot would lose more than the intent accounts for."""
        for sc in ctx.storage_constraints:
            initial = ctx.device_states[sc.device_id].soc_pct * sc.capacity_kwh / 100.0
            prev = initial
            by_ts = {i.timestep: i for i in plan.intents if i.device_id == sc.device_id}
            for f in plan.flows:
                stored = f.stored_kwh[sc.device_id]
                intent = by_ts.get(f.timestep)
                kwh = intent.reserved_kwh if intent is not None else 0.0
                expected = (kwh * sc.charge_efficiency if kwh > 0
                            else kwh / sc.discharge_efficiency)
                assert stored - prev == pytest.approx(expected, abs=2e-3), (sc.device_id, f.timestep)
                prev = stored

    async def test_plan_carries_its_solve_statistics(self) -> None:
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._ctx(self._now()))
        s = plan.solve
        assert s is not None
        assert s.steps == 24
        assert s.variables > s.binaries > 0 and s.constraints > 0
        assert s.build_s > 0 and s.solve_s > 0 and s.polish_s > 0
        assert s.gap is not None and s.gap_eur is not None and s.gap_eur <= 0.01 + 1e-9
        assert s.time_limit_s == pytest.approx(5.0 + 55.0 * 0.5)
        assert not s.hit_time_limit
        assert s.warm_start is None          # the first plan has nothing to start from
        assert s.repair_rounds == 0

    async def test_relaxed_direction_leaves_few_binaries_and_no_battery_does_both(self) -> None:
        ctx = self._ctx(self._now())
        relaxed = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
        exact = await MilpHigsOptimizer(step_minutes=60, relax_direction=False).optimize(ctx)
        # The battery directions (2 × 24) are no longer binary; the cooler's are.
        assert exact.solve.binaries - relaxed.solve.binaries == 48
        self._assert_one_direction(relaxed, ctx)
        assert self._cost(relaxed) == pytest.approx(self._cost(exact), abs=0.02)

    async def test_negative_price_keeps_the_direction_binary(self) -> None:
        """Below zero, burning energy in a battery's losses pays: those steps
        stay binary, so the plan cannot charge and discharge at once.  (With
        the heat pump on its own tariff: on one meter an import price below
        the feed-in price makes the model unbounded.)"""
        prices = [0.25] * 10 + [-0.10] * 4 + [0.30] * 10
        ctx = self._ctx(self._now(), prices=prices, pv_peak=2.0, secondary_price=0.24)
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
        directions = plan.solve.binaries - 24 - 4          # the cooler, the zones
        assert directions == 2 * 4                         # 4 negative hours × 2 batteries
        assert plan.solve.repair_rounds == 0
        self._assert_one_direction(plan, ctx)

    async def test_a_battery_doing_both_is_repaired(self, monkeypatch) -> None:
        """The safety net: should a relaxed step charge and discharge at once
        (it never pays, but a tie could), the step is made binary and the
        model solved again.  Injected: no price makes it happen on its own
        (where burning energy pays the direction is binary; cycling across
        steps pays more than doing both in one)."""
        from nornwatt.plugins.milp_highs import optimizer as optimizer_module

        real = optimizer_module._charging_and_discharging
        calls: list[set] = []

        def first_one_does_both(variables, relaxed):
            found = real(variables, relaxed)
            if not calls:
                found = found | {min(relaxed)}
            calls.append(found)
            return found

        monkeypatch.setattr(optimizer_module, "_charging_and_discharging", first_one_does_both)
        ctx = self._ctx(self._now())
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
        plain = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
        assert plan.solve.repair_rounds == 1
        assert plan.solve.binaries == plain.solve.binaries + 1
        assert not calls[-1]                       # the second solve is clean
        self._assert_one_direction(plan, ctx)
        assert self._cost(plan) == pytest.approx(self._cost(plain), abs=0.02)

    async def test_floor_and_polish_keep_the_cost(self) -> None:
        ctx = self._ctx(self._now())
        default = await MilpHigsOptimizer(step_minutes=60).optimize(ctx)
        exact = await MilpHigsOptimizer(
            step_minutes=60, precision=1.0, polish=False, relax_direction=False, warm_start=False,
        ).optimize(ctx)
        assert self._cost(default) == pytest.approx(self._cost(exact), abs=0.02)

    async def test_warm_start_from_the_previous_plan(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        first = await optimizer.optimize(self._ctx(self._now()))
        # An hour later the cooler is where the plan expected it.
        ran = any(i.device_id == "cooler" and i.power_kw > 0 and i.timestep == self._now()
                  for i in first.intents)
        later = self._ctx(self._now() + timedelta(hours=1), measured=25.0 + (-1.5 if ran else 0.5))
        warm = await optimizer.optimize(later)
        assert warm.solve.warm_start is True
        cold = await MilpHigsOptimizer(step_minutes=60, warm_start=False).optimize(later)
        assert cold.solve.warm_start is None
        assert self._cost(warm) == pytest.approx(self._cost(cold), abs=0.02)

    async def test_stale_warm_start_is_ignored(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        await optimizer.optimize(self._ctx(self._now()))
        # Other devices: the previous decisions belong to a different model.
        other = await optimizer.optimize(self._ctx(self._now() + timedelta(hours=1), cooler="freezer"))
        assert other.solve.warm_start is None
        # A plan three days later shares no slot with the last one.
        later = await optimizer.optimize(self._ctx(self._now() + timedelta(hours=72), cooler="freezer"))
        assert later.solve.warm_start is None


class TestPlanningMargin:
    """A grid trade is only planned when its gain per stored kWh clears wear
    plus the battery's planning margin; storing PV surplus never pays the
    margin."""

    # 1000 € × 30 % lost / (1000 cycles × 10 kWh) = 0.03 € wear per stored kWh.
    BAT = _battery("bat").model_copy(update={
        "purchase_price_eur": 1000.0, "cycle_life": 1000, "charge_efficiency": 1.0,
        "discharge_efficiency": 1.0, "trade_margin_eur_per_kwh": 0.05})

    @staticmethod
    def _grid_trade(bat: StorageConstraints, high: float) -> OptimizationContext:
        # Two hours at 0.20, then four at *high* with a 1 kW load.  A stored
        # kWh gains high − 0.20 − 0.03 wear; the margin asks for 0.05.
        now = NOW
        prices = [0.20] * 2 + [high] * 4
        return OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[bat],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.CONSUMPTION: _hourly_prices(now, [0.0] * 2 + [1.0] * 4),
            },
            **site_tariffs(0.20, 0.0),
            horizon=timedelta(hours=len(prices)),
            battery_cost_basis={"bat": 0.0},
        )

    @staticmethod
    def _charged(plan) -> float:
        return sum(i.power_kw for i in plan.intents if i.device_id == "bat" and i.power_kw > 0)

    def test_wear_and_margin_of_the_setup(self) -> None:
        assert self.BAT.degradation_cost_per_kwh == pytest.approx(0.03)
        assert self.BAT.planning_margin_per_kwh == pytest.approx(0.05)

    async def test_trade_just_below_the_margin_is_not_planned(self) -> None:
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._grid_trade(self.BAT, 0.275))
        assert self._charged(plan) < 0.01

    async def test_trade_just_above_the_margin_is_planned(self) -> None:
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._grid_trade(self.BAT, 0.285))
        assert self._charged(plan) > 3.0

    async def test_without_margin_the_same_trade_is_planned(self) -> None:
        bat = self.BAT.model_copy(update={"trade_margin_eur_per_kwh": 0.0})
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._grid_trade(bat, 0.275))
        assert self._charged(plan) > 3.0

    async def test_the_reason_names_the_margin(self) -> None:
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._grid_trade(self.BAT, 0.275))
        first = min((i for i in plan.intents if i.device_id == "bat"), key=lambda i: i.timestep)
        assert first.reason.startswith("Not charging from grid at €0.20/kWh: it would gain only €0.045/kWh")
        assert "less than the €0.050/kWh a battery trade must earn" in first.reason
        assert "Limited by" not in first.reason

    @staticmethod
    def _summer_day(bat: StorageConstraints) -> OptimizationContext:
        # PV surplus of 2 kW for 6 hours, fed in at 0.08; the evening load
        # buys at 0.30.  Storing the surplus gains 0.30 − 0.08 − wear.
        now = NOW
        prices = [0.30] * 12
        pv = [ForecastPoint(timestamp=now + timedelta(hours=h), value=3.0 if h < 6 else 0.0)
              for h in range(12)]
        return OptimizationContext(
            device_states={"bat": _state("bat", soc_pct=10.0)},
            storage_constraints=[bat],
            forecasts={
                ForecastQuantity.PRICE: _hourly_prices(now, prices),
                ForecastQuantity.PV_GENERATION: pv,
                ForecastQuantity.CONSUMPTION: _hourly_prices(now, [1.0] * 12),
            },
            **site_tariffs(0.30, 0.08),
            horizon=timedelta(hours=12),
            battery_cost_basis={"bat": 0.0},
        )

    async def test_pv_surplus_is_stored_whatever_the_margin(self) -> None:
        opt = MilpHigsOptimizer(step_minutes=60)
        high = await opt.optimize(self._summer_day(
            self.BAT.model_copy(update={"trade_margin_eur_per_kwh": 0.50})))
        none = await opt.optimize(self._summer_day(
            self.BAT.model_copy(update={"trade_margin_eur_per_kwh": 0.0})))
        # Before: the whole price as wear (0.10 €/kWh), no margin.
        before = await opt.optimize(self._summer_day(
            self.BAT.model_copy(update={"trade_margin_eur_per_kwh": 0.0, "capacity_left_pct": 0.0})))
        assert self._charged(high) > 5.0
        assert self._charged(high) >= self._charged(none) - 1e-3
        assert self._charged(high) >= self._charged(before) - 1e-3

    async def test_grid_charge_beyond_the_pv_surplus_pays_the_margin(self) -> None:
        # Surplus 2 kW, charge power 3 kW: the third kW of an hour comes from
        # the grid at 0.30 and gains nothing, PV is stored up to the surplus.
        plan = await MilpHigsOptimizer(step_minutes=60).optimize(self._summer_day(self.BAT))
        pv_hours = [i for i in plan.intents if i.device_id == "bat" and i.timestep < NOW + timedelta(hours=6)]
        assert all(i.power_kw <= 2.0 + 1e-3 for i in pv_hours)
