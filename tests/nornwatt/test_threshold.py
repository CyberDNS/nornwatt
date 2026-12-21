"""Tests for threshold-controlled device: MILP scheduling and ControlContributor."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.assets.threshold import ThresholdControlContributor
from nornwatt.core.composition import threshold_constraints
from nornwatt.core.control import LiveSituation
from nornwatt.core.device_model import DeviceConfigError, parse_devices
from nornwatt.core.models import (
    ControlIntent,
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.milp_highs import MilpHigsOptimizer

# A fixed clock on the hour: slot 0 is a full hour and the plan does not
# depend on when the suite runs.
NOW = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _prices(start: datetime, values: list[float]) -> list[ForecastPoint]:
    return [ForecastPoint(timestamp=start + timedelta(hours=i), value=v) for i, v in enumerate(values)]


def _cooler(
    device_id: str = "cooler",
    bottom: float = 24.0,
    top: float = 28.0,
    rated_power_kw: float = 0.2,
    active_rate: float = 2.0,
    drift_rate: float = 1.0,
    min_runtime_h: float = 0.0,
    min_offtime_h: float = 0.0,
) -> ThresholdConstraints:
    return ThresholdConstraints(
        device_id=device_id,
        bottom_threshold=bottom,
        top_threshold=top,
        unit="°C",
        direction="reduces",
        rated_power_kw=rated_power_kw,
        active_rate_per_h=active_rate,
        drift_rate_per_h=drift_rate,
        min_runtime_h=min_runtime_h,
        min_offtime_h=min_offtime_h,
    )


def _dehumidifier(
    device_id: str = "dehum",
    bottom: float = 40.0,
    top: float = 65.0,
    rated_power_kw: float = 0.35,
    active_rate: float = 5.0,
    drift_rate: float = 2.0,
) -> ThresholdConstraints:
    return ThresholdConstraints(
        device_id=device_id,
        bottom_threshold=bottom,
        top_threshold=top,
        unit="%RH",
        direction="reduces",
        rated_power_kw=rated_power_kw,
        active_rate_per_h=active_rate,
        drift_rate_per_h=drift_rate,
    )


def _battery(
    device_id: str = "bat",
    capacity_kwh: float = 10.0,
    max_charge_kw: float = 3.0,
) -> StorageConstraints:
    return StorageConstraints(
        device_id=device_id,
        capacity_kwh=capacity_kwh,
        max_charge_kw=max_charge_kw,
        max_discharge_kw=max_charge_kw,
        min_soc_pct=10.0,
        max_soc_pct=95.0,
    )


def _idle_battery(device_id: str = "bat") -> StorageConstraints:
    """A battery that can neither charge nor discharge (the planner needs one):
    every kWh a device uses is bought at the grid price, so a plan has no free
    energy to spend and equal-cost alternatives do not arise from it."""
    return StorageConstraints(
        device_id=device_id,
        capacity_kwh=10.0,
        max_charge_kw=0.0,
        max_discharge_kw=0.0,
        min_soc_pct=10.0,
        max_soc_pct=95.0,
    )


def _live(
    device_id: str,
    measured_value: float | None = None,
    power_w: float = 0.0,
    price: float = 0.25,
    grid_power_w: float = 0.0,
) -> LiveSituation:
    extra = {"measured_value": measured_value} if measured_value is not None else {}
    state = DeviceState(device_id=device_id, power_w=power_w, extra=extra)
    return LiveSituation(
        timestamp=datetime.now(UTC),
        grid_power_w=grid_power_w,
        dt_hours=30 / 3600,
        device_states={device_id: state},
        current_price_eur_per_kwh=price,
    )


def _intent(device_id: str, mode: str) -> ControlIntent:
    return ControlIntent(
        device_id=device_id,
        timestep=datetime.now(UTC),
        power_kw=1.0 if mode == "run" else 0.0,
    )


# ── MILP optimizer tests ──────────────────────────────────────────────────────


class TestThresholdMilp:
    """Tests for threshold device integration in the MILP optimizer."""

    async def test_returns_run_and_standby_intents(self) -> None:
        """Optimizer produces both 'run' and 'standby' intents for a threshold device."""
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        tc = _cooler()
        ctx = OptimizationContext(
            device_states={
                "bat": DeviceState(device_id="bat", soc_pct=50.0),
                "cooler": DeviceState(
                    device_id="cooler",
                    extra={"measured_value": 26.0},  # mid-range — optimizer has flexibility
                ),
            },
            storage_constraints=[_battery()],
            threshold_constraints=[tc],
            forecasts={ForecastQuantity.PRICE: _prices(now, [0.25] * 24)},
            horizon=timedelta(hours=24),
            now=now,
        )
        plan = await optimizer.optimize(ctx)
        threshold_intents = [i for i in plan.intents if i.device_id == "cooler"]
        assert len(threshold_intents) == 24
        assert all(i.power_kw >= 0 for i in threshold_intents)
        assert any(i.power_kw > 0 for i in threshold_intents)
        assert any(i.power_kw == 0 for i in threshold_intents)

    async def test_near_top_threshold_forces_running_at_once(self) -> None:
        """Near the top threshold the cooler must run in the first slot; in the
        middle of the band it need not, and the cheapest plan waits.

        Every run slot costs grid energy (the battery can neither charge nor
        discharge), so the plan with the fewest runs, none of them in the
        expensive first hour unless forced, is the only optimum: no solver tie.
        """
        optimizer = MilpHigsOptimizer(step_minutes=60)
        tc = _cooler(active_rate=2.0, drift_rate=1.0)
        prices = [0.40] + [0.25] * 23

        async def _plan(measured: float) -> list[ControlIntent]:
            ctx = OptimizationContext(
                device_states={
                    "bat": DeviceState(device_id="bat", soc_pct=10.0),
                    "cooler": DeviceState(device_id="cooler", extra={"measured_value": measured}),
                },
                storage_constraints=[_idle_battery()],
                threshold_constraints=[tc],
                forecasts={ForecastQuantity.PRICE: _prices(NOW, prices)},
                horizon=timedelta(hours=24),
                now=NOW,
            )
            plan = await optimizer.optimize(ctx)
            return sorted((i for i in plan.intents if i.device_id == "cooler"),
                          key=lambda i: i.timestep)

        mid = await _plan(26.0)
        hot = await _plan(27.5)
        assert len(mid) == len(hot) == 24

        # 27.5 + 1 °C drift in the first hour would pass 28: it must run now.
        assert hot[0].power_kw > 0
        # From 26.0 it can wait, and any later hour is cheaper.
        assert mid[0].power_kw == 0

        # Staying in the band needs at least 8 runs from either start
        # (26 + (24 - n) - 2n <= 28 and 27.5 + (24 - n) - 2n <= 28); a ninth
        # would cost 0.05 € more.
        assert sum(i.power_kw > 0 for i in mid) == 8
        assert sum(i.power_kw > 0 for i in hot) == 8

        for intent in mid + hot:
            assert 24.0 - 1e-6 <= intent.stored_energy_kwh <= 28.0 + 1e-6

    async def test_cheap_hours_preferred_for_runtime(self) -> None:
        """Optimizer schedules runtime in cheap hours when value is in the safe zone."""
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        # 24 hours: hours 0-11 expensive (0.40), hours 12-23 cheap (0.10)
        prices = [0.40] * 12 + [0.10] * 12
        # Active rate 4 /h, drift 1 /h — needs to run ≈ 1/5 of the time to stay level.
        # Starting at midpoint 26 it must run 2 h in the expensive half (26 + 12 - 5k <= 30)
        # and 4 h in all; each run costs 0.2 kWh at the grid price (no battery energy, which
        # could be refilled in the cheap hours for about the same cost), so the cheapest plan
        # runs exactly the 2 forced expensive hours.
        tc = _cooler(active_rate=4.0, drift_rate=1.0, bottom=22.0, top=30.0)
        ctx = OptimizationContext(
            device_states={
                "bat": DeviceState(device_id="bat", soc_pct=10.0),
                "cooler": DeviceState(device_id="cooler", extra={"measured_value": 26.0}),
            },
            storage_constraints=[_idle_battery()],
            threshold_constraints=[tc],
            forecasts={ForecastQuantity.PRICE: _prices(now, prices)},
            horizon=timedelta(hours=24),
            now=now,
        )
        plan = await optimizer.optimize(ctx)
        cooler_intents = {i.timestep: i for i in plan.intents if i.device_id == "cooler"}
        expensive_runs = sum(
            1 for t, i in cooler_intents.items()
            if i.power_kw > 0 and t < now + timedelta(hours=12)
        )
        cheap_runs = sum(
            1 for t, i in cooler_intents.items()
            if i.power_kw > 0 and t >= now + timedelta(hours=12)
        )
        assert expensive_runs == 2
        assert cheap_runs >= expensive_runs, (
            f"Optimizer should prefer cheap hours: cheap={cheap_runs}, expensive={expensive_runs}"
        )

    async def test_min_runtime_and_offtime_respected_in_plan(self) -> None:
        """With 15-min steps and 0.5 h min run/off time, every planned run and
        off block spans at least two steps — no single-slot blips in the plan."""
        optimizer = MilpHigsOptimizer(step_minutes=15)
        now = NOW
        # Aquarium-cooler-like physics: ~31% duty cycle, must cycle repeatedly.
        tc = _cooler(
            bottom=18.0, top=20.5,
            active_rate=0.417, drift_rate=0.185,
            rated_power_kw=0.15,
            min_runtime_h=0.5, min_offtime_h=0.5,
        )
        # Alternating cheap/expensive 15-min prices tempt the solver into
        # single-step runs on the cheap slots — the constraints must forbid it.
        prices = [
            ForecastPoint(
                timestamp=now + timedelta(minutes=15 * i),
                value=0.10 if i % 2 == 0 else 0.40,
            )
            for i in range(96)
        ]
        ctx = OptimizationContext(
            device_states={
                "bat": DeviceState(device_id="bat", soc_pct=50.0),
                "cooler": DeviceState(device_id="cooler", extra={"measured_value": 19.25}),
            },
            storage_constraints=[_battery()],
            threshold_constraints=[tc],
            forecasts={ForecastQuantity.PRICE: prices},
            horizon=timedelta(hours=24),
            now=now,
        )
        plan = await optimizer.optimize(ctx)
        states = [
            i.power_kw > 0
            for i in sorted(
                (i for i in plan.intents if i.device_id == "cooler"),
                key=lambda i: i.timestep,
            )
        ]
        assert len(states) == 96
        assert any(states), "cooler must run at some point over 24 h"

        # Collect (is_running, length) blocks of consecutive equal states.
        blocks: list[tuple[bool, int]] = []
        for s in states:
            if blocks and blocks[-1][0] == s:
                blocks[-1] = (s, blocks[-1][1] + 1)
            else:
                blocks.append((s, 1))

        # Run blocks: all ≥ 2 steps (last may be truncated by horizon end).
        # Off blocks: interior ones ≥ 2 steps (the first isn't a planned stop,
        # the last may be truncated by the horizon).
        for idx, (running, length) in enumerate(blocks):
            truncated = idx == len(blocks) - 1
            if running and not truncated:
                assert length >= 2, f"run block of {length} step(s) violates min_runtime"
            if not running and idx > 0 and not truncated:
                assert length >= 2, f"off block of {length} step(s) violates min_offtime"

    def test_min_runtime_counts_real_slot_lengths(self) -> None:
        """Slot 0 is partial (here 27 s): a start there must still run a
        full 30 min, so it forces the next two 15-min slots too — the plan
        can no longer meet the minimum with 27 s + one slot."""
        optimizer = MilpHigsOptimizer(step_minutes=15)
        tc = _cooler(bottom=18.0, top=20.5, active_rate=0.417, drift_rate=0.185,
                     rated_power_kw=0.15, min_runtime_h=0.5, min_offtime_h=0.5)
        n = 8
        dur = [27 / 3600] + [0.25] * (n - 1)
        now = datetime(2026, 11, 29, 13, 45, tzinfo=UTC)
        ts = [now + timedelta(minutes=15 * t) for t in range(n)]
        prob, v = optimizer._build_model(
            n, 0.25, [], [0.0] * n, [0.1] * n, [0.0] * n, {},
            timestamps=ts, threshold_devices=[tc],
            initial_threshold_values={"cooler": 19.0},
            initial_threshold_running={"cooler": False},
            dur_h=dur, slot_starts=[now + timedelta(seconds=873)] + ts[1:],
        )
        # Force a start in the partial slot 0 and check what it implies.
        prob += v["run"][("cooler", 0)] == 1
        prob.solve(optimizer._get_solver())
        runs = [round(v["run"][("cooler", t)].value()) for t in range(n)]
        assert runs[:3] == [1, 1, 1]

    def test_steps_covering(self) -> None:
        from nornwatt.plugins.milp_highs.slots import _steps_covering
        dur = [0.0075, 0.25, 0.25, 0.25]
        assert _steps_covering(dur, 0, 0.5) == 3
        assert _steps_covering(dur, 1, 0.5) == 2
        assert _steps_covering(dur, 3, 0.5) == 1   # horizon end
        assert _steps_covering(dur, 0, 0.0) == 1

    async def test_plan_holds_the_remaining_min_runtime(self) -> None:
        """Started 5 min ago with a 30 min minimum: the plan keeps it running
        for the 25 min left (as the contributor will), even when it would
        rather stop at once, and says why."""
        optimizer = MilpHigsOptimizer(step_minutes=15)
        now = NOW
        tc = _cooler(bottom=18.0, top=20.5, active_rate=0.417, drift_rate=0.185,
                     rated_power_kw=0.15, min_runtime_h=0.5, min_offtime_h=0.5)
        prices = [ForecastPoint(timestamp=now.replace(minute=0, second=0, microsecond=0)
                                + timedelta(minutes=15 * i), value=0.5 if i < 8 else 0.1)
                  for i in range(100)]
        ctx = OptimizationContext(
            device_states={
                "bat": DeviceState(device_id="bat", soc_pct=50.0),
                "cooler": DeviceState(device_id="cooler", power_w=150.0,
                                      extra={"measured_value": 19.5}),
            },
            storage_constraints=[_battery()],
            threshold_constraints=[tc],
            threshold_state_since={"cooler": (True, now - timedelta(minutes=5))},
            forecasts={ForecastQuantity.PRICE: prices},
            horizon=timedelta(hours=6),
            now=now,
        )
        plan = await optimizer.optimize(ctx)
        intents = sorted((i for i in plan.intents if i.device_id == "cooler"),
                         key=lambda i: i.timestep)
        held_until = now + timedelta(minutes=25)
        held = [i for i in intents if i.timestep < held_until]
        assert held and all(i.power_kw > 0 for i in held)
        assert all("minimum run time" in (i.reason or "") for i in held)
        assert "min_runtime" in held[0].binding_constraints

    async def test_hold_ends_where_the_threshold_would_be_passed(self) -> None:
        """Just above the bottom threshold, holding the cooler on for the
        rest of its minimum would cool past it: the contributor's emergency
        stop ends the hold there, so the plan must not force it (and stays
        feasible)."""
        optimizer = MilpHigsOptimizer(step_minutes=15)
        now = NOW
        tc = _cooler(bottom=18.0, top=20.5, active_rate=0.417, drift_rate=0.185,
                     rated_power_kw=0.15, min_runtime_h=1.0)
        ctx = OptimizationContext(
            device_states={
                "bat": DeviceState(device_id="bat", soc_pct=50.0),
                "cooler": DeviceState(device_id="cooler", power_w=150.0,
                                      extra={"measured_value": 18.05}),
            },
            storage_constraints=[_battery()],
            threshold_constraints=[tc],
            threshold_state_since={"cooler": (True, now - timedelta(minutes=1))},
            forecasts={ForecastQuantity.PRICE: _prices(now.replace(minute=0, second=0, microsecond=0),
                                                       [0.3] * 8)},
            horizon=timedelta(hours=6),
            now=now,
        )
        plan = await optimizer.optimize(ctx)
        cooler = [i for i in plan.intents if i.device_id == "cooler"]
        assert cooler, "plan must not collapse"
        assert all(i.stored_energy_kwh >= 18.0 - 1e-6 for i in cooler)

    async def test_no_hold_once_the_state_changed(self) -> None:
        """A stale 'running since' (device is off now) adds no hold."""
        from nornwatt.plugins.milp_highs.optimizer import MilpHigsOptimizer as M
        tc = _cooler(min_runtime_h=0.5)
        now = NOW
        ctx = OptimizationContext(
            device_states={}, threshold_constraints=[tc],
            threshold_state_since={"cooler": (True, now - timedelta(minutes=5))},
        )
        assert M._initial_threshold_hold([tc], ctx, {"cooler": False}, now) == {}
        hold = M._initial_threshold_hold([tc], ctx, {"cooler": True}, now)
        assert hold["cooler"] == pytest.approx(25 / 60)

    async def test_out_of_bounds_measured_value_does_not_collapse_plan(self) -> None:
        """A live value past the top threshold is clamped for planning instead
        of making the MILP infeasible (which would return an empty plan)."""
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        tc = _cooler(bottom=24.0, top=28.0)
        ctx = OptimizationContext(
            device_states={
                "bat": DeviceState(device_id="bat", soc_pct=50.0),
                "cooler": DeviceState(device_id="cooler", extra={"measured_value": 29.3}),
            },
            storage_constraints=[_battery()],
            threshold_constraints=[tc],
            forecasts={ForecastQuantity.PRICE: _prices(now, [0.25] * 24)},
            horizon=timedelta(hours=24),
            now=now,
        )
        plan = await optimizer.optimize(ctx)
        cooler_intents = sorted(
            (i for i in plan.intents if i.device_id == "cooler"),
            key=lambda i: i.timestep,
        )
        assert len(cooler_intents) == 24, "plan must not collapse to empty"
        # Clamped to the top threshold, the only feasible first step is to run.
        assert cooler_intents[0].power_kw > 0

    async def test_no_threshold_devices_still_works(self) -> None:
        """Plan succeeds when no threshold constraints are passed (backward compat)."""
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        ctx = OptimizationContext(
            device_states={"bat": DeviceState(device_id="bat", soc_pct=50.0)},
            storage_constraints=[_battery()],
            forecasts={ForecastQuantity.PRICE: _prices(now, [0.25] * 24)},
            horizon=timedelta(hours=24),
            now=now,
        )
        plan = await optimizer.optimize(ctx)
        assert plan is not None
        assert not any(i.device_id == "cooler" for i in plan.intents)

    async def test_two_threshold_devices_independent(self) -> None:
        """Cooler and dehumidifier each get their own intents with correct device_id."""
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = NOW
        ctx = OptimizationContext(
            device_states={
                "bat": DeviceState(device_id="bat", soc_pct=50.0),
                "cooler": DeviceState(device_id="cooler", extra={"measured_value": 26.0}),
                "dehum": DeviceState(device_id="dehum", extra={"measured_value": 52.0}),
            },
            storage_constraints=[_battery()],
            threshold_constraints=[_cooler(), _dehumidifier()],
            forecasts={ForecastQuantity.PRICE: _prices(now, [0.25] * 24)},
            horizon=timedelta(hours=24),
            now=now,
        )
        plan = await optimizer.optimize(ctx)
        cooler_intents = [i for i in plan.intents if i.device_id == "cooler"]
        dehum_intents = [i for i in plan.intents if i.device_id == "dehum"]
        assert len(cooler_intents) == 24
        assert len(dehum_intents) == 24


# ── Config parsing tests ─────────────────────────────────────────────────────


_PLUG = {
    "category": "switch", "type": "homeassistant_switch",
    "capabilities": {"switch": {"entity": "switch.c"}},
    "params": {"rated_power_w": 150},
}
_COOLER = {
    "category": "thermal_load", "type": "homeassistant_thermal", "label": "Cooler",
    "capabilities": {"temperature_c": {"entity": "sensor.t"}},
    "controlled_by": "plug",
    "params": {"bottom_threshold": 18.0, "top_threshold": 20.5,
               "active_rate_per_h": 0.417, "drift_rate_per_h": 0.185,
               "min_runtime_h": 0.5, "min_offtime_h": 0.5},
}


def _config_errors(raw: dict) -> list[str]:
    with pytest.raises(DeviceConfigError) as exc:
        parse_devices(raw)
    return exc.value.errors


class TestComposeThermalLoads:
    """ThresholdConstraints from a thermal_load and the switch it is controlled_by."""

    def test_needs_from_the_load_rated_power_from_the_switch(self) -> None:
        [tc] = threshold_constraints(parse_devices({"plug": _PLUG, "cooler": _COOLER}))
        assert tc == ThresholdConstraints(
            device_id="cooler", label="Cooler", unit="°C", direction="reduces",
            bottom_threshold=18.0, top_threshold=20.5, rated_power_kw=0.150,
            active_rate_per_h=0.417, drift_rate_per_h=0.185,
            min_runtime_h=0.5, min_offtime_h=0.5,
        )

    def test_switch_without_rated_power_or_sensor_is_an_error(self) -> None:
        plug = {**_PLUG, "params": {}}
        assert _config_errors({"plug": plug, "cooler": _COOLER}) == [(
            "device 'cooler': its switch 'plug' needs a power sensor "
            "('capabilities: {power_w: …}', the power while on is then learned) "
            "or 'params: {rated_power_w: …}' (the power the load draws while on)"
        )]

    def test_switch_with_a_sensor_needs_no_rated_power(self) -> None:
        plug = {**_PLUG, "params": {},
                "capabilities": {**_PLUG["capabilities"], "power_w": {"entity": "sensor.p"}}}
        devices = parse_devices({"plug": plug, "cooler": _COOLER})
        # Not known yet: the load is not planned.
        assert threshold_constraints(devices) == []
        [tc] = threshold_constraints(devices, {"plug": 180.0})
        assert tc.rated_power_kw == pytest.approx(0.180)

    def test_power_in_use_replaces_the_configured_one(self) -> None:
        devices = parse_devices({"plug": _PLUG, "cooler": _COOLER})
        [tc] = threshold_constraints(devices, {"plug": 190.0})
        assert tc.rated_power_kw == pytest.approx(0.190)
        assert threshold_constraints(devices, {"plug": None}) == []

    def test_bottom_must_be_below_top(self) -> None:
        cooler = {**_COOLER, "params": {**_COOLER["params"], "bottom_threshold": 21.0}}
        assert _config_errors({"plug": _PLUG, "cooler": cooler}) == [
            "device 'cooler': params.bottom_threshold (21) must be below top_threshold (20.5)"
        ]

    def test_one_switch_controls_one_device(self) -> None:
        errors = _config_errors({"plug": _PLUG, "a": _COOLER, "b": _COOLER})
        assert errors == ["device 'plug' controls more than one device: a, b"]

    def test_thresholds_and_rates_are_required(self) -> None:
        cooler = {**_COOLER, "params": {"bottom_threshold": 18.0}}
        errors = _config_errors({"plug": _PLUG, "cooler": cooler})
        assert any("top_threshold" in e for e in errors)
        assert any("active_rate_per_h" in e for e in errors)


# ── ThresholdControlContributor tests ────────────────────────────────────────


class TestThresholdControlContributor:
    """Unit tests for the control contributor."""

    def test_run_intent_returns_rated_power(self) -> None:
        tc = _cooler(rated_power_kw=0.2)
        contrib = ThresholdControlContributor(tc)
        live = _live("cooler", measured_value=26.0)
        result = contrib.desired_setpoint_w(_intent("cooler", "run"), live)
        assert result == pytest.approx(200.0)

    def test_standby_intent_returns_zero(self) -> None:
        tc = _cooler(rated_power_kw=0.2)
        contrib = ThresholdControlContributor(tc)
        live = _live("cooler", measured_value=26.0)
        result = contrib.desired_setpoint_w(_intent("cooler", "standby"), live)
        assert result == 0.0

    def test_no_intent_defaults_to_standby(self) -> None:
        tc = _cooler()
        contrib = ThresholdControlContributor(tc)
        live = _live("cooler", measured_value=26.0)
        result = contrib.desired_setpoint_w(None, live)
        assert result == 0.0

    def test_emergency_on_at_top_threshold(self) -> None:
        """Value at top threshold forces device ON, overriding standby intent."""
        tc = _cooler(top=28.0, rated_power_kw=0.2)
        contrib = ThresholdControlContributor(tc)
        live = _live("cooler", measured_value=28.0)
        result = contrib.desired_setpoint_w(_intent("cooler", "standby"), live)
        assert result == pytest.approx(200.0)

    def test_emergency_off_at_bottom_threshold(self) -> None:
        """Value at bottom threshold forces device OFF, overriding run intent."""
        tc = _cooler(bottom=24.0)
        contrib = ThresholdControlContributor(tc)
        live = _live("cooler", measured_value=24.0)
        result = contrib.desired_setpoint_w(_intent("cooler", "run"), live)
        assert result == 0.0

    def test_increases_direction_emergency_on_at_bottom(self) -> None:
        """For 'increases' direction (heater): force ON at bottom threshold."""
        tc = ThresholdConstraints(
            device_id="heater",
            bottom_threshold=18.0,
            top_threshold=22.0,
            direction="increases",
            rated_power_kw=1.5,
            active_rate_per_h=3.0,
            drift_rate_per_h=1.0,
        )
        contrib = ThresholdControlContributor(tc)
        live = _live("heater", measured_value=18.0)
        result = contrib.desired_setpoint_w(_intent("heater", "standby"), live)
        assert result == pytest.approx(1500.0)

    def test_min_runtime_keeps_device_on(self) -> None:
        """Device stays on if min_runtime_h not yet elapsed, even on standby intent."""
        tc = ThresholdConstraints(
            device_id="cooler",
            bottom_threshold=24.0,
            top_threshold=28.0,
            direction="reduces",
            rated_power_kw=0.2,
            active_rate_per_h=2.0,
            drift_rate_per_h=1.0,
            min_runtime_h=0.25,  # 15 minutes
        )
        contrib = ThresholdControlContributor(tc)
        now = datetime.now(UTC)
        # Simulate: device just started 5 min ago
        contrib._running_since = now - timedelta(minutes=5)
        contrib._stopped_since = None
        # Device is currently running (200 W) and optimizer says standby
        live = _live("cooler", measured_value=26.5, power_w=200.0)
        live = LiveSituation(
            timestamp=now,
            grid_power_w=0.0,
            dt_hours=30 / 3600,
            device_states={"cooler": DeviceState(device_id="cooler", power_w=200.0, extra={"measured_value": 26.5})},
            current_price_eur_per_kwh=0.25,
        )
        result = contrib.desired_setpoint_w(_intent("cooler", "standby"), live)
        assert result == pytest.approx(200.0), "Should keep running — min_runtime not elapsed"

    def test_state_since_reports_the_last_switch(self) -> None:
        contrib = ThresholdControlContributor(_cooler())
        assert contrib.state_since() is None
        start = datetime.now(UTC)
        contrib._mark_running(start, was_already_running=False)
        assert contrib.state_since() == (True, start)
        stop = start + timedelta(minutes=30)
        contrib._mark_stopped(stop, was_running=True)
        assert contrib.state_since() == (False, stop)

    def test_min_offtime_keeps_device_off(self) -> None:
        """Device stays off if min_offtime_h not yet elapsed, even on run intent."""
        tc = ThresholdConstraints(
            device_id="cooler",
            bottom_threshold=24.0,
            top_threshold=28.0,
            direction="reduces",
            rated_power_kw=0.2,
            active_rate_per_h=2.0,
            drift_rate_per_h=1.0,
            min_offtime_h=0.083,  # 5 minutes
        )
        contrib = ThresholdControlContributor(tc)
        now = datetime.now(UTC)
        # Simulate: device stopped 2 min ago
        contrib._stopped_since = now - timedelta(minutes=2)
        contrib._running_since = None
        live = LiveSituation(
            timestamp=now,
            grid_power_w=0.0,
            dt_hours=30 / 3600,
            device_states={"cooler": DeviceState(device_id="cooler", power_w=0.0, extra={"measured_value": 27.5})},
            current_price_eur_per_kwh=0.25,
        )
        result = contrib.desired_setpoint_w(_intent("cooler", "run"), live)
        assert result == 0.0, "Should stay off — min_offtime not elapsed"


class TestMinTimesAfterARestart:
    """After a start of Nornwatt the minimum run and off time count from the
    state the device is found in (or the stopped process's switch), not
    from scratch."""

    def _live_at(self, now: datetime, power_w: float, value: float = 26.0) -> LiveSituation:
        return LiveSituation(
            timestamp=now, grid_power_w=0.0, dt_hours=30 / 3600,
            device_states={"cooler": DeviceState(device_id="cooler", power_w=power_w,
                                                 extra={"measured_value": value})},
            current_price_eur_per_kwh=0.25,
        )

    def test_a_device_found_running_keeps_its_minimum_run_time(self) -> None:
        contrib = ThresholdControlContributor(_cooler(min_runtime_h=0.25, rated_power_kw=0.2))
        now = datetime.now(UTC)
        # The first tick after the start: running, the plan says off.
        assert contrib.desired_setpoint_w(_intent("cooler", "standby"), self._live_at(now, 200.0)) == 200.0
        assert contrib.state_since() == (True, now)
        later = now + timedelta(minutes=15, seconds=1)
        assert contrib.desired_setpoint_w(_intent("cooler", "standby"), self._live_at(later, 200.0)) == 0.0

    def test_a_device_found_off_keeps_its_minimum_off_time(self) -> None:
        contrib = ThresholdControlContributor(_cooler(min_offtime_h=0.25, rated_power_kw=0.2))
        now = datetime.now(UTC)
        assert contrib.desired_setpoint_w(_intent("cooler", "run"), self._live_at(now, 0.0)) == 0.0
        assert contrib.state_since() == (False, now)

    def test_a_planned_restart_counts_from_the_switch_before_it(self) -> None:
        contrib = ThresholdControlContributor(_cooler(min_runtime_h=0.25, rated_power_kw=0.2))
        now = datetime.now(UTC)
        contrib.seed(True, now - timedelta(minutes=20))   # started before the stop
        assert contrib.desired_setpoint_w(_intent("cooler", "standby"), self._live_at(now, 200.0)) == 0.0
        # A seed does not overwrite a switch the contributor made itself.
        contrib.seed(True, now)
        assert contrib.state_since() == (False, now)


def _ha_switch(client, entity, power_entity=None):
    """A homeassistant_switch device built like the loader builds it."""
    from nornwatt.core.config import BackendsConfig
    from nornwatt.core.plugin_registry import BuildContext
    from nornwatt.plugins import registry

    caps = {"switch": {"entity": entity}}
    if power_entity:
        caps["power_w"] = {"entity": power_entity}
    return registry.build_device(
        "plug", {"type": "homeassistant_switch", "category": "switch",
                 "capabilities": caps, "rated_power_w": 150.0},
        BuildContext(backends=BackendsConfig(), ha_client=client),
    )


class TestHASwitchDeviceReconciliation:
    """send_command must check the actual switch state before calling HA."""

    @staticmethod
    def _device(client, power_entity=None):
        return _ha_switch(client, "switch.cooler", power_entity)

    async def test_skips_service_call_when_already_in_desired_state(self) -> None:
        from helpers.fake_ha_client import FakeHAClient

        from nornwatt.core.models import DeviceCommand
        client = FakeHAClient(states={"switch.cooler": "on"})
        await self._device(client).send_command(
            DeviceCommand(device_id="cooler", command="set_power_w", value=150.0)
        )
        assert client.calls == []

    async def test_corrects_mismatched_switch(self) -> None:
        """Should be on but is off (e.g. manually toggled) → turn_on sent."""
        from helpers.fake_ha_client import FakeHAClient

        from nornwatt.core.models import DeviceCommand
        client = FakeHAClient(states={"switch.cooler": "off"})
        await self._device(client).send_command(
            DeviceCommand(device_id="cooler", command="set_power_w", value=150.0)
        )
        assert client.calls == [
            ("homeassistant", "turn_on", {"entity_id": "switch.cooler"}),
        ]

    async def test_turns_off_when_running_but_standby_desired(self) -> None:
        from helpers.fake_ha_client import FakeHAClient

        from nornwatt.core.models import DeviceCommand
        client = FakeHAClient(states={"switch.cooler": "on"})
        await self._device(client).send_command(
            DeviceCommand(device_id="cooler", command="set_power_w", value=0.0)
        )
        assert client.calls == [
            ("homeassistant", "turn_off", {"entity_id": "switch.cooler"}),
        ]

    async def test_power_from_rated_or_measured(self) -> None:
        from helpers.fake_ha_client import FakeHAClient

        client = FakeHAClient(states={"switch.cooler": "on", "sensor.p": "142.5"})
        st = await self._device(client).get_state()
        assert (st.power_w, st.available, st.extra["on"]) == (150.0, True, True)
        measured = self._device(client, power_entity="sensor.p")
        assert (await measured.get_state()).power_w == 142.5
        client._states["switch.cooler"] = "unavailable"
        assert (await self._device(client).get_state()).available is False


class TestThermalLoadDevice:
    """The thermal load reads its value and acts through its switch."""

    async def test_built_with_its_switch(self) -> None:
        from helpers.fake_ha_client import FakeHAClient

        from nornwatt.core.config import AppConfig, BackendsConfig
        from nornwatt.core.models import DeviceCommand
        from nornwatt.core.plugin_registry import BuildContext
        from nornwatt.loader.device_loader import build

        client = FakeHAClient(states={"sensor.t": "19.4", "switch.c": "off"})
        # The thermal load comes first in the config: it is built after its switch.
        cfg = AppConfig(devices=parse_devices({"cooler": _COOLER, "plug": _PLUG}))
        registry, _, _ = build(cfg, ctx=BuildContext(backends=BackendsConfig(), ha_client=client))
        cooler = registry.get("cooler")
        assert cooler.switch_id == "plug"

        st = await cooler.get_state()
        assert (st.power_w, st.available) == (0.0, True)
        assert st.extra == {"measured_value": 19.4, "switch_state": "off"}

        await cooler.send_command(DeviceCommand(device_id="cooler", command="set_power_w",
                                                value=150.0))
        assert client.calls == [("homeassistant", "turn_on", {"entity_id": "switch.c"})]

    async def test_unavailable_without_a_reading(self) -> None:
        from helpers.fake_ha_client import FakeHAClient

        from nornwatt.plugins._homeassistant.bindings import (
            ReadBinding,
            ValueKind,
        )
        from nornwatt.plugins.homeassistant_thermal.device import (
            ThermalLoadDevice,
        )
        client = FakeHAClient(states={"sensor.t": "unavailable", "switch.c": "on"})
        switch = _ha_switch(client, "switch.c")
        sensor = ReadBinding("cooler", ValueKind.TEMPERATURE, entity="sensor.t")
        st = await ThermalLoadDevice("cooler", client, sensor, switch).get_state()
        assert (st.available, st.power_w, st.extra["measured_value"]) == (False, 150.0, None)
