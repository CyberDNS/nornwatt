"""Recorded optimizer inputs: a plan made again from them is the same plan (#68)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from nornwatt.core.models import (
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.flat_rate.tariff import FlatRateTariff
from nornwatt.plugins.milp_highs import MilpHigsOptimizer
from nornwatt.replay.inputs import (
    PlanRecorder,
    RecordedTariff,
    compress,
    decompress,
    load_inputs,
)

NOW = datetime(2026, 11, 30, 14, 7, tzinfo=UTC)
PRICES = [0.10] * 3 + [0.40] * 5 + [0.20] * 8 + [0.45] * 4 + [0.25] * 6


def _series(values: list[float]) -> list[ForecastPoint]:
    start = NOW.replace(minute=0)
    return [ForecastPoint(timestamp=start + timedelta(hours=h), value=v) for h, v in enumerate(values)]


def _context() -> OptimizationContext:
    return OptimizationContext(
        device_states={
            "bat": DeviceState(device_id="bat", soc_pct=42.0),
            "cooler": DeviceState(device_id="cooler", extra={"measured_value": 19.5}),
        },
        storage_constraints=[StorageConstraints(
            device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
            min_soc_pct=10.0, max_soc_pct=95.0, charge_efficiency=0.92)],
        threshold_constraints=[ThresholdConstraints(
            device_id="cooler", unit="°C", direction="reduces", rated_power_kw=0.15,
            bottom_threshold=18.0, top_threshold=20.5, active_rate_per_h=0.417,
            drift_rate_per_h=0.185)],
        tariffs={"grid": FlatRateTariff("grid", 0.30, export_price_eur_per_kwh=0.08)},
        forecasts={
            ForecastQuantity.PRICE: _series(PRICES),
            ForecastQuantity.CONSUMPTION: _series([0.8] * 26),
            ForecastQuantity.PV_GENERATION: _series([0.0] * 8 + [2.0] * 8 + [0.0] * 10),
        },
        horizon=timedelta(hours=24),
        battery_cost_basis={"bat": 0.21},
        threshold_state_since={"cooler": (True, NOW - timedelta(minutes=10))},
        producer_device_ids={"pv"},
        now=NOW,
    )


async def test_recorded_inputs_make_the_same_plan_again() -> None:
    optimizer = MilpHigsOptimizer(step_minutes=60, precision=0.5)
    recorder = PlanRecorder(_context())
    original = await optimizer.optimize(recorder.context)
    assert original.created_at == NOW

    stored = decompress(compress(recorder.dump(site={"grid_meter_id": "grid"})))
    json.dumps(stored)  # plain JSON all the way down
    context, site = load_inputs(stored)
    assert site == {"grid_meter_id": "grid"}
    assert isinstance(context.tariffs["grid"], RecordedTariff)
    assert context.threshold_state_since == {"cooler": (True, NOW - timedelta(minutes=10))}
    assert context.forecasts[ForecastQuantity.PRICE][0].value == 0.10

    # A fresh optimizer: a second solve of the same one starts from the first
    # plan (warm start) and may pick another of equally good plans.
    again = await MilpHigsOptimizer(step_minutes=60, precision=0.5).optimize(context)
    assert again.created_at == original.created_at
    key = lambda i: (i.device_id, i.timestep)
    assert [(i.device_id, i.timestep, round(i.power_kw, 4)) for i in sorted(again.intents, key=key)] == [
        (i.device_id, i.timestep, round(i.power_kw, 4)) for i in sorted(original.intents, key=key)]
    assert [round(f.grid_export_kw, 4) for f in again.flows] == [
        round(f.grid_export_kw, 4) for f in original.flows]


async def test_recorded_tariff_serves_other_horizons_from_the_longest() -> None:
    recorder = PlanRecorder(_context())
    tariff = recorder.context.tariffs["grid"]
    await tariff.export_price_schedule(timedelta(hours=24))
    context, _ = load_inputs(recorder.dump())
    recorded = context.tariffs["grid"]
    assert len(await recorded.export_price_schedule(timedelta(hours=24))) >= 24
    shorter = await recorded.export_price_schedule(timedelta(hours=6))
    assert 0 < len(shorter) <= 7
    assert await recorded.price_schedule(timedelta(hours=24)) == []  # never asked: nothing recorded


async def test_unknown_format_is_refused() -> None:
    import pytest

    with pytest.raises(ValueError, match="format"):
        load_inputs({"format_version": 999, "context": {}})
