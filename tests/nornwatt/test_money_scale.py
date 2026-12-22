"""The money scale: euro-calibrated amounts in another currency (core/money_scale)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.assets.ev import EvChargingGoal
from nornwatt.core import regional
from nornwatt.core.control.realtime_slice_optimizer import (
    StorageSliceInput,
    optimize_storage_slice,
)
from nornwatt.core.models import (
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
)
from nornwatt.core.money_scale import EUR_REFERENCE_PRICE, money_scale, round_125
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.milp_highs import MilpHigsOptimizer
from nornwatt.plugins.milp_highs.constants import _DEFAULT_PRICE_EUR_KWH

NOW = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)


def _currency(code: str) -> None:
    regional.use(regional.resolve({"currency": code}))


# ── The helper ───────────────────────────────────────────────────────────────


def test_the_euro_is_exactly_one_whatever_the_prices() -> None:
    assert money_scale([80.0, 90.0]) == 1.0          # default currency: EUR
    assert money_scale([80.0], currency="EUR") == 1.0
    _currency("EUR")
    assert money_scale([0.001, 500.0, 600.0]) == 1.0


def test_other_currencies_take_the_magnitude_of_their_prices() -> None:
    assert money_scale([1.4, 1.5, 1.6], currency="SEK") == 5.0
    assert money_scale([65.0, 70.0, 75.0], currency="HUF") == 200.0
    assert money_scale([0.25, 0.3, 0.35], currency="GBP") == 1.0
    _currency("HUF")
    assert money_scale([70.0, -70.0, None]) == 200.0   # |price|, None ignored


def test_without_prices_the_scale_is_one() -> None:
    assert money_scale([], currency="HUF") == 1.0
    assert money_scale([None, float("nan")], currency="HUF") == 1.0
    assert money_scale([0.0, 0.0, 5.0], currency="HUF") == 1.0   # median 0


@pytest.mark.parametrize(("x", "expected"), [
    (1.0, 1.0), (1.41, 1.0), (1.42, 2.0),         # √2 between 1 and 2
    (3.16, 2.0), (3.17, 5.0),                      # √10 between 2 and 5
    (7.07, 5.0), (7.08, 10.0),                     # √50 between 5 and 10
    (0.071, 0.1), (0.07, 0.05), (0.2, 0.2), (233.0, 200.0), (400.0, 500.0),
])
def test_rounding_to_the_1_2_5_series(x: float, expected: float) -> None:
    assert round_125(x) == expected


# ── The planner: a HUF plan decides as the euro plan ─────────────────────────

_EUR_PRICES = [0.30, 0.10, 0.12, 0.45, 0.50, 0.30, 0.20, 0.35]   # median 0.30
_HUF = 500.0   # HUF prices = euro prices × 500 → money scale 500


def _context(factor: float) -> OptimizationContext:
    """A battery, a car that must get 20 kWh in 6 h and a 9 kW grid limit;
    every price and amount × *factor*."""
    goal = EvChargingGoal(
        asset_id="ev1", device_id="cp", capacity_kwh=60.0, max_charge_kw=7.0,
        min_charge_kw=1.4, charge_limit_soc_pct=100.0, target_soc_pct=80.0,
        target_by=NOW + timedelta(hours=6), charge_curve=[], current_soc_pct=40.0,
        connected=True, phase1_required_kwh=20.0, phase2_required_kwh=0.0,
        phase2_duration_h=0.0, phase2_start_time=NOW + timedelta(hours=6),
    )
    battery = StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
        min_soc_pct=10.0, max_soc_pct=95.0,
        purchase_price_eur=5000.0 * factor, cycle_life=6000,   # default trade margin
    )
    hourly = [NOW + timedelta(hours=i) for i in range(len(_EUR_PRICES))]
    return OptimizationContext(
        device_states={
            "cp": DeviceState(device_id="cp", soc_pct=40.0, available=True),
            "bat": DeviceState(device_id="bat", soc_pct=20.0),
        },
        storage_constraints=[battery],
        forecasts={
            ForecastQuantity.PRICE: [ForecastPoint(timestamp=ts, value=p * factor)
                                     for ts, p in zip(hourly, _EUR_PRICES)],
            ForecastQuantity.CONSUMPTION: [ForecastPoint(timestamp=ts, value=1.5) for ts in hourly],
        },
        horizon=timedelta(hours=len(_EUR_PRICES)),
        ev_charging_goals=[goal],
        max_import_kw=9.0,
        now=NOW,
    )


def _decisions(plan) -> list[tuple[str, datetime, float]]:
    return sorted((i.device_id, i.timestep, round(i.power_kw, 3)) for i in plan.intents)


async def test_a_huf_plan_makes_the_decisions_of_the_euro_plan() -> None:
    eur = await MilpHigsOptimizer(step_minutes=60).optimize(_context(1.0))
    _currency("HUF")
    huf = await MilpHigsOptimizer(step_minutes=60).optimize(_context(_HUF))

    # The car gets its 20 kWh before the deadline (a kWh short costs 5 €
    # × 500, above every HUF price), and the import stays below the limit.
    deadline = NOW + timedelta(hours=6)
    car = sum(i.power_kw for i in huf.intents if i.device_id == "cp" and i.timestep < deadline)
    assert car == pytest.approx(20.0, abs=0.01)
    assert max(f.grid_import_kw for f in huf.flows) <= 9.0 + 1e-6
    assert _decisions(huf) == _decisions(eur)


async def test_without_prices_the_default_price_is_in_euros_times_the_scale() -> None:
    optimizer = MilpHigsOptimizer(step_minutes=60)
    ctx = OptimizationContext(device_states={}, horizon=timedelta(hours=2), now=NOW)
    stamps = [NOW, NOW + timedelta(hours=1)]
    assert await optimizer._resolve_prices(ctx, stamps) == [EUR_REFERENCE_PRICE] * 2
    assert await optimizer._resolve_prices(ctx, stamps, default=_DEFAULT_PRICE_EUR_KWH * 200) == [
        pytest.approx(60.0)] * 2


# ── The realtime slice ───────────────────────────────────────────────────────


def test_the_realtime_slice_in_huf_sets_what_it_sets_in_euros() -> None:
    # A discharge intent of 1 kW under a 3 kW load: the import price (0.28)
    # is not above what the stored energy is worth (0.25 / 0.95) by the
    # margin (0.02, × 500 in HUF), so the battery stays within its headroom.
    def setpoints(factor: float) -> dict[str, float] | None:
        return optimize_storage_slice(
            [StorageSliceInput("bat", 3000.0, 3000.0, no_grid_charge=False, export_allowed=False,
                               planned_w=-1000.0, reserved_kwh=0.0, prev_setpoint_w=-1000.0,
                               energy_value_eur_per_kwh=0.25 * factor, discharge_efficiency=0.95)],
            grid_power_w=3000.0, pv_surplus_w=0.0, dt_hours=1 / 60,
            import_price_eur_per_kwh=0.28 * factor, export_price_eur_per_kwh=0.08 * factor,
            cost_basis_eur_per_kwh={"bat": 0.2 * factor},
            money_scale=factor,
        )

    eur = setpoints(1.0)
    assert eur == {"bat": pytest.approx(-1250.0)}
    assert setpoints(_HUF) == eur
