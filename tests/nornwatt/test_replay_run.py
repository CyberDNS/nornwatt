"""Plan replay and simulated execution on a synthetic past (#68)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.models import (
    DeviceState,
    EnergyPlan,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.flat_rate.tariff import FlatRateTariff
from nornwatt.plugins.milp_highs import MilpHigsOptimizer
from nornwatt.replay.inputs import PlanRecorder
from nornwatt.replay.run import Overrides, replay_plans, simulate
from nornwatt.replay.source import STEP, Measured, Snapshot

T0 = datetime(2026, 11, 30, 0, 0, tzinfo=UTC)
# Cheap for 4 hours, then expensive for 4 hours, then medium.
PRICES = [0.10] * 4 + [0.50] * 4 + [0.25] * 16
LOAD_W = 1000.0


def _context(now: datetime, soc: float = 20.0, efficiency: float = 0.95) -> OptimizationContext:
    start = T0
    return OptimizationContext(
        device_states={"bat": DeviceState(device_id="bat", soc_pct=soc)},
        storage_constraints=[StorageConstraints(
            device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
            min_soc_pct=10.0, max_soc_pct=95.0, charge_efficiency=efficiency,
            discharge_efficiency=efficiency)],
        tariffs={"grid": FlatRateTariff("grid", 0.30),
                 "feed_in": FlatRateTariff("feed_in", 0.05, direction="export")},
        feed_in_tariff_id="feed_in",
        forecasts={
            ForecastQuantity.PRICE: [ForecastPoint(timestamp=start + timedelta(hours=h), value=p)
                                     for h, p in enumerate(PRICES)],
            ForecastQuantity.CONSUMPTION: [ForecastPoint(timestamp=start + timedelta(hours=h),
                                                         value=LOAD_W / 1000) for h in range(24)],
        },
        horizon=timedelta(hours=12),
        battery_cost_basis={"bat": 0.20},
        now=now,
    )


class FakeSource:
    """Plans every 2 hours with recorded inputs; the real battery did nothing."""

    name = "fake"

    def __init__(self) -> None:
        self.snaps: dict[datetime, Snapshot] = {}

    async def record(self, at: datetime) -> None:
        recorder = PlanRecorder(_context(at))
        plan = await MilpHigsOptimizer(step_minutes=60, precision=0.5).optimize(recorder.context)
        self.snaps[at] = Snapshot(at, False, plan, recorder.dump(site={
            "grid_meter_id": "grid", "step_minutes": 60, "precision": 0.5,
            "pv_opportunity_price": 0.05}))

    def snapshot_times(self, start: datetime, end: datetime) -> list[datetime]:
        return sorted(t for t in self.snaps if start <= t < end)

    def snapshot(self, created_at: datetime) -> Snapshot:
        return self.snaps[created_at]

    def history(self, device_id: str, start: datetime, end: datetime) -> dict[datetime, Measured]:
        out = {}
        t = T0
        while t < T0 + timedelta(hours=8):
            if start <= t < end:
                out[t] = Measured(LOAD_W, None) if device_id == "grid" else Measured(0.0, 20.0)
            t += STEP
        return out


async def _source() -> FakeSource:
    source = FakeSource()
    for h in (0, 2, 4, 6):
        await source.record(T0 + timedelta(hours=h))
    return source


async def test_plans_made_again_are_the_same_with_the_same_code() -> None:
    source = await _source()
    results = await replay_plans(source, T0, T0 + timedelta(hours=8))
    assert len(results) == 4
    for r in results:
        assert r.error is None and r.same, r.to_dict()
        assert all(d["max_diff_kw"] < 0.01 for d in r.devices.values())
        assert r.replayed["end_stored_kwh"] == pytest.approx(r.recorded["end_stored_kwh"], abs=0.01)


async def test_an_alternative_config_changes_the_plans() -> None:
    source = await _source()
    lossy = StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
        min_soc_pct=10.0, max_soc_pct=95.0, charge_efficiency=0.3, discharge_efficiency=0.3)
    results = await replay_plans(source, T0, T0 + timedelta(hours=1),
                                 Overrides(storage={"bat": lossy}))
    (r,) = results
    # 30 % each way: a kWh bought at 0.10 costs 1.11 when used, more than the
    # 0.50 it saves — no charging any more.
    # (Which of the cheap hours the recorded plan charged in is a tie.)
    assert r.devices["bat"]["max_diff_kw"] > 1.0
    assert r.devices["bat"]["first_kw"][1] == pytest.approx(0.0, abs=0.01)


async def test_simulated_batteries_follow_the_plans_and_save() -> None:
    source = await _source()
    result = await simulate(source, T0, T0 + timedelta(hours=8))
    assert result.buckets == 96 and result.plans == 4 and not result.skipped
    real, sim = result.real, result.simulated
    # The real battery did nothing: the house drew its load from the grid.
    assert real.import_kwh == pytest.approx(8.0, abs=0.01)
    assert real.stored_end_kwh["bat"] == pytest.approx(2.0)
    # Simulated: charged in the cheap hours (more import then), discharged in the
    # expensive ones, never beyond its limits.
    assert sim.import_kwh > real.import_kwh - 4.0
    assert sim.grid_cost < real.grid_cost
    assert 1.0 - 1e-6 <= sim.stored_end_kwh["bat"] <= 9.5 + 1e-6
    assert result.saving_delta > 0
    assert set(sim.savings) == {"real_cost", "uncontrolled_cost", "saving"}


async def test_simulation_needs_plans_with_inputs() -> None:
    source = FakeSource()
    with pytest.raises(ValueError, match="no plan"):
        await simulate(source, T0, T0 + timedelta(hours=1))


def test_plan_figures_value_the_energy_left() -> None:
    from nornwatt.core.models import PlanFlow
    from nornwatt.replay.run import plan_figures

    plan = EnergyPlan(created_at=T0, step_minutes=60, flows=[
        PlanFlow(timestep=T0, pv_kw=0.0, grid_import_kw=2.0, grid_export_kw=0.0,
                 import_price=0.3, export_price=0.05, stored_kwh={"bat": 5.0}),
        PlanFlow(timestep=T0 + timedelta(hours=1), pv_kw=0.0, grid_import_kw=0.0,
                 grid_export_kw=1.0, import_price=0.3, export_price=0.05, stored_kwh={"bat": 4.0}),
    ])
    figures = plan_figures(plan, {"bat": 0.2})
    assert figures["grid_cost"] == pytest.approx(0.6 - 0.05)
    assert figures["end_stored_kwh"] == 4.0
    assert figures["net_cost"] == pytest.approx(0.55 - 0.8)


async def test_a_window_off_the_5_minute_grid_is_aligned() -> None:
    source = await _source()
    result = await simulate(source, T0 + timedelta(minutes=2), T0 + timedelta(hours=1))
    assert result.start == T0 and result.buckets == 12


async def test_replayed_plans_carry_their_solve_statistics_and_share_one_optimizer(monkeypatch) -> None:
    """One optimizer while the settings stay the same, as live (its warm
    start carries over from plan to plan); each result has the solve's
    statistics."""
    source = await _source()
    made: list[MilpHigsOptimizer] = []
    real = Overrides.optimizer

    def counting(self, site):
        made.append(real(self, site))
        return made[-1]

    monkeypatch.setattr(Overrides, "optimizer", counting)
    results = await replay_plans(source, T0, T0 + timedelta(hours=8))
    assert len(results) == 4 and len(made) == 1
    for r in results:
        assert r.solve is not None and r.solve["steps"] > 0 and r.solve["variables"] > 0
        assert "hit_time_limit" in r.solve and r.to_dict()["solve"] == r.solve
        assert r.tolerance_eur == pytest.approx(0.01)
