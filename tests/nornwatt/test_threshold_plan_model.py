"""The model the plan uses for a threshold device (``plan_model``): simple by
default (the learned drift at the threshold the value drifts towards, no
start-up loss), detailed on request; the value the plan shows is the learned
model's under the control loop."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import nornwatt.plugins.milp_highs.optimizer as optimizer_module
from nornwatt.core.category_schemas import CATEGORY_SCHEMAS
from nornwatt.core.composition import threshold_constraints
from nornwatt.core.device_model import DeviceCategory, parse_devices
from nornwatt.core.learning.thermal_model import COOL, HEAT, ThermalModel
from nornwatt.core.models import (
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.milp_highs import MilpHigsOptimizer
from nornwatt.plugins.milp_highs.threshold_terms import _simulate_values, planning_model

T0 = datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc)

# The aquarium's learned model: warming towards 22.4 °C at 0.066/h, a start
# loses 3 minutes of running (11 min dead time, 8 min coast).
LEARNED = ThermalModel(offset=0.0, gains={COOL: -0.67}, a=0.066, form="equilibrium",
                       equilibrium=22.4, source="learned",
                       dead_time_h={COOL: 11 / 60}, coast_h={COOL: 8 / 60})


def _cooler(**kw) -> ThresholdConstraints:
    base = dict(
        device_id="aquarium", bottom_threshold=18.0, top_threshold=20.5, unit="°C",
        direction="reduces", rated_power_kw=0.15, active_rate_per_h=0.417,
        drift_rate_per_h=0.185, min_runtime_h=0.5, min_offtime_h=0.5, label="Aquarium",
    )
    return ThresholdConstraints(**{**base, **kw})


def _context(tc: ThresholdConstraints, measured: float | None = 20.2,
             prices: list[float] | None = None) -> OptimizationContext:
    prices = prices or [0.30 if 8 <= k < 16 else 0.20 for k in range(24)]
    extra = {} if measured is None else {"measured_value": measured}
    return OptimizationContext(
        device_states={
            "aquarium": DeviceState(device_id="aquarium", power_w=0.0, extra=extra),
            "bat": DeviceState(device_id="bat", soc_pct=10.0)},
        storage_constraints=[StorageConstraints(
            device_id="bat", capacity_kwh=10.0, max_charge_kw=0.0, max_discharge_kw=0.0,
            min_soc_pct=10.0, max_soc_pct=95.0)],
        threshold_constraints=[tc],
        thermal_models={"aquarium": LEARNED},
        forecasts={ForecastQuantity.PRICE: [
            ForecastPoint(timestamp=T0 + timedelta(minutes=15 * k), value=p)
            for k, p in enumerate(prices)]},
        horizon=timedelta(hours=len(prices) / 4),
        now=T0,
    )


def _intents(plan):
    return sorted((i for i in plan.intents if i.device_id == "aquarium"),
                  key=lambda i: i.timestep)


class TestPlanningModel:
    def test_a_cooler_takes_the_drift_at_its_top(self) -> None:
        model = planning_model(_cooler(), LEARNED)
        c, k = model.drift_terms()
        assert k == 0.0
        assert c == pytest.approx(LEARNED.drift_rate(20.5))
        assert model.drift_rate(18.0) == model.drift_rate(20.5) == pytest.approx(c)
        assert model.gains == LEARNED.gains

    def test_a_heater_takes_the_drift_at_its_bottom(self) -> None:
        heater = ThermalModel(offset=0.0, gains={HEAT: 0.8}, a=0.1, form="equilibrium",
                              equilibrium=15.0)
        tc = _cooler(direction="increases", bottom_threshold=50.0, top_threshold=55.0)
        assert planning_model(tc, heater).drift_terms() == (pytest.approx(0.1 * (15.0 - 50.0)), 0.0)

    def test_no_start_up_loss(self) -> None:
        assert LEARNED.start_loss_h(COOL) > 0
        assert planning_model(_cooler(), LEARNED).start_loss_h(COOL) == 0.0

    def test_the_ambient_form_follows_the_ambient_per_step(self) -> None:
        amb = ThermalModel(offset=0.1, gains={COOL: -0.6}, a=0.2, form="ambient",
                           ambient_mean=21.0)
        model = planning_model(_cooler(), amb)
        assert model.drift_terms(25.0) == (pytest.approx(0.1 + 0.2 * (25.0 - 20.5)), 0.0)
        assert model.drift_terms(None) == (pytest.approx(0.1 + 0.2 * (21.0 - 20.5)), 0.0)

    def test_the_configured_rates_stay_as_they_are(self) -> None:
        tc = _cooler()
        configured = ThermalModel.from_constraints(tc)
        assert planning_model(tc, configured).drift_terms() == configured.drift_terms()

    def test_the_detailed_model_is_the_learned_one(self) -> None:
        assert planning_model(_cooler(plan_model="detailed"), LEARNED) is LEARNED

    async def test_the_measured_value_does_not_move_the_drift(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=15)
        for measured in (18.2, None):
            inputs = await optimizer._prepare(_context(_cooler(), measured))
            assert inputs.thermal_models["aquarium"].drift_terms()[0] == pytest.approx(
                LEARNED.drift_rate(20.5))
            assert inputs.learned_models["aquarium"] is LEARNED


class TestSimplePlan:
    async def test_no_start_variables_and_no_refinement(self, monkeypatch) -> None:
        def refine(*_a):
            raise AssertionError("the start refinement must not run")
        monkeypatch.setattr(optimizer_module, "_refine_starts", refine)
        plan = await MilpHigsOptimizer(step_minutes=15).optimize(_context(_cooler()))
        intents = _intents(plan)
        assert any(i.power_kw > 0 for i in intents)
        assert not any("start_loss" in (i.binding_constraints or []) for i in intents)
        assert not any("start loses" in (i.reason or "") for i in intents)

    async def test_the_detailed_plan_refines_its_starts(self, monkeypatch) -> None:
        calls = []
        monkeypatch.setattr(optimizer_module, "_refine_starts",
                            lambda *a: calls.append(1) or False)
        await MilpHigsOptimizer(step_minutes=15).optimize(
            _context(_cooler(plan_model="detailed")))
        assert calls

    async def test_the_shown_value_is_the_learned_model_under_the_control_loop(self) -> None:
        tc = _cooler()
        plan = await MilpHigsOptimizer(step_minutes=15).optimize(_context(tc))
        intents = _intents(plan)
        runs = [i.power_kw > 0 for i in intents]
        assert any(runs)
        expected = _simulate_values(tc, LEARNED, 20.2, False, runs,
                                    [f.hours for f in plan.flows], None)
        shown = [i.stored_energy_kwh for i in intents]
        assert shown == pytest.approx(expected.values, abs=1e-3)
        # The reasons quote the value the timeline shows.
        for i in intents:
            if i.reason and "predicted" in i.reason:
                assert f"predicted {i.stored_energy_kwh:.1f}°C" in i.reason

    async def test_low_in_the_band_the_loop_keeps_the_shown_value_within_it(self) -> None:
        # Below the top the learned drift is faster than the plan's (taken at
        # the top): the loop switches the cooler on at the top, the shown
        # value does not pass it by more than a minute's warming.
        tc = _cooler()
        plan = await MilpHigsOptimizer(step_minutes=15).optimize(
            _context(tc, measured=19.5, prices=[0.20] * 48))
        intents = [i for i in _intents(plan) if i.reason]
        assert all(17.99 <= i.stored_energy_kwh <= 20.51 for i in intents)
        switched = [i for i in intents if "The control loop" in i.reason]
        assert switched
        assert all("stays within" not in i.reason or 18.0 - 0.05 <= i.stored_energy_kwh
                   <= 20.55 for i in intents)


# A constant drift, so minute steps and plan steps agree exactly; a start
# loses 3 minutes of running.
STEADY = ThermalModel(offset=0.2, gains={COOL: -0.67},
                      dead_time_h={COOL: 11 / 60}, coast_h={COOL: 8 / 60})


class TestSimulation:
    def test_a_start_loses_its_running_time(self) -> None:
        path = _simulate_values(_cooler(), STEADY, 20.0, False, [False, True], [0.25, 0.25], None)
        assert path.values[0] == pytest.approx(20.05)
        assert path.values[1] == pytest.approx(20.05 + 0.25 * 0.2 - 0.67 * (0.25 - 0.05))
        assert path.switched_h == [0.0, 0.0]

    def test_a_device_found_running_has_paid_its_start(self) -> None:
        path = _simulate_values(_cooler(), STEADY, 20.0, True, [True], [0.25], None)
        assert path.values[0] == pytest.approx(20.0 + 0.25 * (0.2 - 0.67))

    def test_the_loop_switches_on_at_the_top(self) -> None:
        # 20.45 °C, warming 0.2 °C/h: at the top after 15 minutes, though
        # the plan keeps it off.
        path = _simulate_values(_cooler(), STEADY, 20.45, False, [False] * 4, [0.25] * 4, None)
        assert max(path.values) <= 20.5 + 0.2 / 60 + 1e-9
        assert path.switched_h[0] == pytest.approx(0.0, abs=1 / 60)
        assert sum(path.switched_h) >= 0.5 - 1e-9            # its minimum run time

    def test_the_loop_stops_it_at_the_bottom(self) -> None:
        path = _simulate_values(_cooler(), STEADY, 18.05, True, [True] * 2, [0.25] * 2, None)
        assert min(path.values) >= 18.0 - 0.47 / 60 - 1e-9
        assert path.switched_h[0] > 0.0

    def test_the_minimum_run_time_left_is_kept(self) -> None:
        path = _simulate_values(_cooler(), STEADY, 19.0, True, [False, False], [0.25, 0.25],
                                None, hold_h=0.25)
        assert path.switched_h == pytest.approx([0.25, 0.0])

    def test_the_minimum_off_time_left_is_kept(self) -> None:
        path = _simulate_values(_cooler(), STEADY, 19.0, False, [True, True], [0.25, 0.25],
                                None, hold_h=0.25)
        assert path.switched_h == pytest.approx([0.25, 0.0])


class TestSetting:
    def test_the_default_is_simple(self) -> None:
        assert _cooler().plan_model == "simple"
        assert CATEGORY_SCHEMAS[DeviceCategory.THERMAL_LOAD].params["plan_model"].default == "simple"

    def test_recorded_constraints_without_it_are_simple(self) -> None:
        recorded = _cooler().model_dump()
        del recorded["plan_model"]
        assert ThresholdConstraints.model_validate(recorded).plan_model == "simple"

    @pytest.mark.parametrize("params, expected", [
        ({}, "simple"), ({"plan_model": "detailed"}, "detailed")])
    def test_the_config_sets_it(self, params, expected) -> None:
        specs = parse_devices({
            "plug": {"category": "switch", "type": "homeassistant_switch",
                     "capabilities": {"switch": {"entity": "switch.c"}},
                     "params": {"rated_power_w": 150}},
            "aquarium": {
                "category": "thermal_load", "type": "homeassistant_thermal",
                "capabilities": {"temperature_c": {"entity": "sensor.t"}},
                "controlled_by": "plug",
                "params": {"bottom_threshold": 18.0, "top_threshold": 20.5,
                           "active_rate_per_h": 0.417, "drift_rate_per_h": 0.185, **params},
            },
        })
        (tc,) = threshold_constraints(specs)
        assert tc.plan_model == expected
