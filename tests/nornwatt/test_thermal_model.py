"""Tests for the learned thermal model (core/learning/thermal_model.py), its learner
(plugins/learned/thermal.py) and its use in the MILP planner."""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

import pytest

from nornwatt.core.device_model import parse_devices
from nornwatt.core.learning.thermal_model import (
    COOL,
    HEAT,
    StepSeries,
    ThermalModel,
    Window,
    build_windows,
    fit,
    simulate,
)
from nornwatt.core.models import (
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.learned.thermal import (
    ThermalLearner,
    build_thermal_learners,
)
from nornwatt.plugins.milp_highs import MilpHigsOptimizer

T0 = datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc)


def _cooler(**kw) -> ThresholdConstraints:
    base = dict(
        device_id="aquarium", bottom_threshold=18.0, top_threshold=20.5, unit="°C",
        direction="reduces", rated_power_kw=0.15, active_rate_per_h=0.417,
        drift_rate_per_h=0.185, label="Aquarium",
    )
    return ThresholdConstraints(**{**base, **kw})


def _synthetic(
    true: ThermalModel,
    hours: float = 72,
    modes: tuple[str, ...] = (COOL,),
    ambient: callable | None = None,
    noise: float = 0.0,
    seed: int = 1,
    thresholds: tuple[float, float] = (18.0, 20.5),
) -> tuple[list[tuple[datetime, float]], dict[str, list[tuple[datetime, float]]], list | None]:
    """Minute-by-minute history of a thermostat-controlled device following *true*."""
    rnd = random.Random(seed)
    v = sum(thresholds) / 2
    running = {m: False for m in modes}
    values, switch, amb = [], {m: [] for m in modes}, []
    for k in range(int(hours * 60)):
        t = T0 + timedelta(minutes=k)
        a = ambient(k / 60) if ambient else None
        if COOL in modes:
            if v >= thresholds[1]:
                running[COOL] = True
            elif v <= thresholds[0]:
                running[COOL] = False
        if HEAT in modes:
            heat_on = v <= thresholds[0] + 0.3 and not running.get(COOL)
            running[HEAT] = heat_on
        for m in modes:
            switch[m].append((t, 1.0 if running[m] else 0.0))
        values.append((t, v + rnd.gauss(0, noise)))
        if a is not None:
            amb.append((t, a))
        v += true.rate(v, a, {m: 1.0 if running[m] else 0.0 for m in modes}) / 60
    return values, switch, amb or None


def _windows(true: ThermalModel, **kw) -> list[Window]:
    values, switch, amb = _synthetic(true, **kw)
    end = values[-1][0]
    return build_windows(
        StepSeries(values), {m: StepSeries(s) for m, s in switch.items()}, T0, end,
        StepSeries(amb) if amb else None,
    )


class TestFit:
    def test_constant_rates_are_recovered(self) -> None:
        true = ThermalModel(offset=0.185, gains={COOL: -0.6})
        model, why = fit(_windows(true), [COOL])
        assert why == "ok" and model.form == "constant"
        assert model.offset == pytest.approx(0.185, abs=0.01)
        assert model.running_rate(COOL, 19.0) == pytest.approx(-0.415, abs=0.02)

    def test_ambient_form_is_recovered_when_ambient_varies(self) -> None:
        import math
        true = ThermalModel(offset=0.05, gains={COOL: -0.8}, a=0.08, form="ambient")
        ambient = lambda h: 22.0 + 4.0 * math.sin(h / 24 * 2 * math.pi)  # noqa: E731
        model, why = fit(_windows(true, hours=96, ambient=ambient), [COOL])
        assert why == "ok" and model.form == "ambient"
        assert model.a == pytest.approx(0.08, abs=0.01)
        assert model.gains[COOL] == pytest.approx(-0.8, abs=0.03)

    def test_constant_ambient_falls_back_to_the_constant_form(self) -> None:
        true = ThermalModel(offset=0.185, gains={COOL: -0.6})
        model, _ = fit(_windows(true, ambient=lambda h: 21.0), [COOL])
        assert model.form == "constant"

    def test_relaxation_towards_an_equilibrium_is_recovered(self) -> None:
        """The aquarium without an ambient sensor: warming 0.25 °C/h at 18 °C
        and 0.125 at 20.5 (towards 23 °C at 0.05/h), measured in the
        thermometer's 0.0625 °C steps."""
        true = ThermalModel(offset=0.0, gains={COOL: -0.6}, a=0.05, form="equilibrium",
                            equilibrium=23.0)
        values, switch, _ = _synthetic(true, hours=96)
        values = [(t, round(v / 0.0625) * 0.0625) for t, v in values]
        windows = build_windows(
            StepSeries(values), {COOL: StepSeries(switch[COOL])}, T0, values[-1][0], None)
        model, why = fit(windows, [COOL])
        assert why == "ok" and model.form == "equilibrium"
        assert model.equilibrium == pytest.approx(23.0, abs=1.0)
        assert model.a == pytest.approx(0.05, abs=0.015)
        assert model.drift_rate(18.0) == pytest.approx(0.25, abs=0.02)
        assert model.drift_rate(20.5) == pytest.approx(0.125, abs=0.02)
        assert model.gains[COOL] == pytest.approx(-0.6, abs=0.03)

    def test_a_constant_drift_in_sensor_steps_keeps_the_constant_form(self) -> None:
        true = ThermalModel(offset=0.185, gains={COOL: -0.6})
        values, switch, _ = _synthetic(true, hours=96)
        values = [(t, round(v / 0.0625) * 0.0625) for t, v in values]
        windows = build_windows(
            StepSeries(values), {COOL: StepSeries(switch[COOL])}, T0, values[-1][0], None)
        model, why = fit(windows, [COOL])
        assert why == "ok" and model.form == "constant" and model.equilibrium is None

    def test_a_drift_growing_with_the_value_is_not_a_relaxation(self) -> None:
        # Warmer tank, faster warming: no equilibrium a tank could relax to.
        true = ThermalModel(offset=0.0, gains={COOL: -0.6}, a=-0.08, form="equilibrium",
                            equilibrium=16.0)
        model, why = fit(_windows(true, hours=96), [COOL])
        assert why == "ok" and model.form == "constant"

    def test_with_an_ambient_sensor_the_ambient_form_is_kept(self) -> None:
        import math
        true = ThermalModel(offset=0.05, gains={COOL: -0.8}, a=0.08, form="ambient")

        def ambient(h: float) -> float:
            return 22.0 + 4.0 * math.sin(h / 24 * 2 * math.pi)

        model, _ = fit(_windows(true, hours=96, ambient=ambient), [COOL])
        assert model.form == "ambient" and model.equilibrium is None

    def test_two_modes_are_fitted_separately(self) -> None:
        import math
        true = ThermalModel(offset=0.0, gains={COOL: -1.0, HEAT: 0.9}, a=0.1, form="ambient")
        ambient = lambda h: 20.0 + 8.0 * math.sin(h / 24 * 2 * math.pi)  # noqa: E731
        model, why = fit(
            _windows(true, hours=120, modes=(COOL, HEAT), ambient=ambient,
                     thresholds=(19.0, 21.0)),
            [COOL, HEAT],
        )
        assert why == "ok"
        assert model.gains[COOL] == pytest.approx(-1.0, abs=0.05)
        assert model.gains[HEAT] == pytest.approx(0.9, abs=0.05)

    def test_error_of_a_prediction_is_far_below_the_sensor_steps_of_one_window(self) -> None:
        """A thermometer in 0.0625 °C steps (the aquarium's): one step in a
        15-minute window is 0.25 °C/h, as much as the drift, so the error of
        the rate looks bad.  Two hours ahead the model is right within a step."""
        true = ThermalModel(offset=0.157, gains={COOL: -0.52})
        values, switch, _ = _synthetic(true, hours=96)
        values = [(t, round(v / 0.0625) * 0.0625) for t, v in values]
        windows = build_windows(
            StepSeries(values), {COOL: StepSeries(switch[COOL])}, T0, values[-1][0], None)
        model, why = fit(windows, [COOL])
        assert why == "ok"
        assert model.rmse > 0.1                                   # per window, in °C/h
        assert model.horizon_h == 2.0 and model.horizon_error < 0.07   # in °C

    def test_prediction_error_needs_gapless_stretches(self) -> None:
        from nornwatt.core.learning.thermal_model import prediction_error

        model = ThermalModel(offset=0.2, gains={})
        step = timedelta(minutes=15)
        gapless = [Window(T0 + i * step, 0.25, 19.0 + 0.05 * i, 19.05 + 0.05 * i, {}) for i in range(16)]
        assert prediction_error(model, gapless, 2.0) == pytest.approx(0.0, abs=1e-9)
        # Every second window missing: no stretch of two hours.
        assert prediction_error(model, gapless[::2], 2.0) is None
        # The model 0.1 °C/h too slow: 0.2 °C after two hours.
        assert prediction_error(ThermalModel(offset=0.1, gains={}), gapless, 2.0) == pytest.approx(0.2)

    def test_too_little_history_gives_no_model(self) -> None:
        true = ThermalModel(offset=0.185, gains={COOL: -0.6})
        model, why = fit(_windows(true, hours=3), [COOL])
        assert model is None and "windows" in why

    def test_a_cooler_that_does_not_cool_is_rejected(self) -> None:
        # Running windows warm faster than idle ones: wrong wiring / sensor.
        ws = [Window(T0 + timedelta(minutes=15 * i), 0.25, 20.0, 20.0 + (0.1 if i % 3 else 0.2) * 0.25,
                     {COOL: 0.0 if i % 3 else 1.0}) for i in range(80)]
        model, why = fit(ws, [COOL])
        assert model is None and "does not cool" in why

    def test_a_water_change_is_dropped_as_outlier(self) -> None:
        true = ThermalModel(offset=0.185, gains={COOL: -0.6})
        ws = _windows(true)
        i = 40
        ws[i] = Window(ws[i].start, ws[i].hours, ws[i].v0, ws[i].v0 - 2.0, ws[i].on)
        model, _ = fit(ws, [COOL])
        assert model.outliers >= 1
        assert model.offset == pytest.approx(0.185, abs=0.02)


def _short_runs(
    true: ThermalModel, dead_min: int = 0, coast_min: int = 0, hours: float = 72,
    blips_every: int = 0, quantum: float = 0.0,
) -> tuple[list[Window], dict[str, list]]:
    """Minute-by-minute history of a cooler switched on and off by a schedule
    of short runs (as a plan does), acting *dead_min* minutes after each start
    and *coast_min* minutes past each stop.  Every *blips_every*-th off period
    has a 30-second blip in it.  Returns the windows and the cooler's runs."""
    ons, offs = [10, 20, 30, 45, 60, 15], [30, 50, 70, 40]
    value, switch = [], []
    v, t, k = 19.0, T0, 0
    end = T0 + timedelta(hours=hours)
    while t < end:
        on_min, off_min = ons[k % len(ons)], offs[k % len(offs)]
        for minute in range(on_min + off_min):
            running = minute < on_min
            acting = (dead_min <= minute < on_min) or (
                on_min > dead_min and on_min <= minute < on_min + coast_min)
            switch.append((t, 1.0 if running else 0.0))
            value.append((t, round(v / quantum) * quantum if quantum else v))
            v += true.rate(v, None, {COOL: 1.0 if acting else 0.0}) / 60
            t += timedelta(minutes=1)
        if blips_every and k % blips_every == 0:
            # A release blip, 30 s on, inside the off period (does nothing).
            at = t - timedelta(minutes=off_min // 2)
            switch += [(at, 1.0), (at + timedelta(seconds=30), 0.0)]
        k += 1
    series = StepSeries(switch)
    windows = build_windows(StepSeries(value), {COOL: series}, T0, end)
    return windows, {COOL: series.runs(T0, end)}


class TestStartLoss:
    true = ThermalModel(offset=0.18, gains={COOL: -0.6})

    def test_a_known_dead_time_is_recovered(self) -> None:
        windows, runs = _short_runs(self.true, dead_min=7)
        model, why = fit(windows, [COOL], runs=runs)
        assert why == "ok"
        assert model.dead_time_h[COOL] * 60 == pytest.approx(7, abs=1)
        assert model.start_loss_h(COOL) * 60 == pytest.approx(7, abs=1.5)
        assert model.gains[COOL] == pytest.approx(-0.6, abs=0.03)
        assert model.starts[COOL] > 40 and model.start_loss_reason is None

    def test_dead_time_less_coasting_is_the_loss(self) -> None:
        windows, runs = _short_runs(self.true, dead_min=8, coast_min=3)
        model, _ = fit(windows, [COOL], runs=runs)
        assert model.start_loss_h(COOL) * 60 == pytest.approx(5, abs=1.5)

    def test_no_dead_time_gives_no_loss_and_the_plain_rates(self) -> None:
        windows, runs = _short_runs(self.true)
        model, _ = fit(windows, [COOL], runs=runs)
        plain, _ = fit(windows, [COOL])
        assert model.start_loss_h(COOL) == pytest.approx(0.0, abs=1 / 60)
        assert model.gains[COOL] == pytest.approx(plain.gains[COOL], abs=0.02)

    def test_blips_are_no_starts_and_do_not_change_the_loss(self) -> None:
        windows, runs = _short_runs(self.true, dead_min=7)
        with_blips, blip_runs = _short_runs(self.true, dead_min=7, blips_every=2)
        model, _ = fit(windows, [COOL], runs=runs)
        blipped, _ = fit(with_blips, [COOL], runs=blip_runs)
        assert blipped.starts == model.starts
        assert blipped.start_loss_h(COOL) == pytest.approx(model.start_loss_h(COOL), abs=1 / 60)

    def test_the_sensor_steps_of_the_aquarium_still_give_the_loss(self) -> None:
        windows, runs = _short_runs(self.true, dead_min=7, hours=96, quantum=0.0625)
        model, _ = fit(windows, [COOL], runs=runs)
        assert model.start_loss_h(COOL) * 60 == pytest.approx(7, abs=2.5)

    def test_too_few_starts_learn_no_loss(self) -> None:
        # The thermostat of _synthetic: a few long cycles in three days.
        values, switch, _ = _synthetic(self.true)
        series = StepSeries(switch[COOL])
        end = values[-1][0]
        windows = build_windows(StepSeries(values), {COOL: series}, T0, end)
        model, why = fit(windows, [COOL], runs={COOL: series.runs(T0, end)})
        assert why == "ok"
        assert model.start_loss_h(COOL) == 0.0
        assert "starts" in model.start_loss_reason

    def test_the_loss_is_learned_with_the_equilibrium_form(self) -> None:
        # A strong pull (+0.8 °C/h at 19 °C, +0.3 at 21.5), so the short runs'
        # narrow value range shows it.
        true = ThermalModel(offset=0.0, gains={COOL: -1.2}, a=0.2, form="equilibrium",
                            equilibrium=23.0)
        windows, runs = _short_runs(true, dead_min=7, hours=96)
        model, why = fit(windows, [COOL], runs=runs)
        assert why == "ok" and model.form == "equilibrium"
        assert model.start_loss_h(COOL) * 60 == pytest.approx(7, abs=1.5)
        assert model.equilibrium == pytest.approx(23.0, abs=0.5)

    def test_an_old_saved_model_has_no_loss(self) -> None:
        old = {k: v for k, v in ThermalModel(offset=0.2, gains={COOL: -0.6}).to_dict().items()
               if k not in ("dead_time_h", "coast_h", "starts", "start_loss_reason")}
        assert ThermalModel.from_dict(old).start_loss_h(COOL) == 0.0

    def test_a_model_saved_before_the_equilibrium_form_loads_unchanged(self) -> None:
        old = {"offset": 0.2, "gains": {COOL: -0.6}, "a": 0.0, "form": "constant",
               "source": "learned", "windows": 900}
        model = ThermalModel.from_dict(old)
        assert model.form == "constant" and model.equilibrium is None
        assert model.drift_rate(18.0) == model.drift_rate(20.5) == pytest.approx(0.2)
        assert model.drift_terms() == (0.2, 0.0)

    def test_the_equilibrium_form_pulls_towards_its_equilibrium(self) -> None:
        model = ThermalModel(offset=0.0, gains={COOL: -0.6}, a=0.05, form="equilibrium",
                             equilibrium=23.0)
        assert model.drift_rate(18.0) == pytest.approx(0.25)
        assert model.drift_rate(20.5) == pytest.approx(0.125)
        assert model.running_rate(COOL, 20.5) == pytest.approx(0.125 - 0.6)
        # An ambient passed in does not count for this form.
        assert model.drift_rate(18.0, ambient=30.0) == pytest.approx(0.25)
        assert model.drift_terms() == pytest.approx((0.05 * 23.0, 0.05))
        assert ThermalModel.from_dict(model.to_dict()) == model

    def test_runs_of_a_switch(self) -> None:
        m = timedelta(minutes=1)
        series = StepSeries([(T0, 1.0), (T0 + 5 * m, 0.0), (T0 + 9 * m, 1.0), (T0 + 9.5 * m, 0.0),
                             (T0 + 20 * m, 1.0), (T0 + 25 * m, None), (T0 + 30 * m, 1.0)])
        assert series.runs(T0, T0 + 40 * m) == [
            (None, T0 + 5 * m, True), (T0 + 9 * m, T0 + 9.5 * m, True),
            (T0 + 20 * m, T0 + 25 * m, False), (T0 + 30 * m, T0 + 40 * m, False),
        ]


class TestWindowsAndModel:
    def test_gaps_are_left_out(self) -> None:
        value = StepSeries([(T0, 20.0), (T0 + timedelta(minutes=20), None),
                            (T0 + timedelta(minutes=40), 20.1)])
        switch = StepSeries([(T0, 0.0)])
        ws = build_windows(value, {COOL: switch}, T0, T0 + timedelta(hours=1))
        # 00:00–00:15 ok; 00:15–00:30 and 00:30–00:45 touch the gap; 00:45–01:00 ok.
        assert [w.start for w in ws] == [T0, T0 + timedelta(minutes=45)]

    def test_running_fraction(self) -> None:
        value = StepSeries([(T0, 20.0)])
        switch = StepSeries([(T0, 0.0), (T0 + timedelta(minutes=5), 1.0)])
        (w,) = build_windows(value, {COOL: switch}, T0, T0 + timedelta(minutes=15))
        assert w.on[COOL] == pytest.approx(2 / 3)

    def test_configured_rates_round_trip(self) -> None:
        m = ThermalModel.from_constraints(_cooler())
        assert m.drift_rate(19.0) == pytest.approx(0.185)
        assert m.running_rate(COOL, 19.0) == pytest.approx(-0.417)
        heater = ThermalModel.from_constraints(_cooler(direction="increases"))
        assert heater.running_rate(HEAT, 19.0) == pytest.approx(0.417)
        assert ThermalModel.from_dict(json.loads(json.dumps(m.to_dict()))) == m

    def test_simulation_restarts_from_the_measurement(self) -> None:
        m = ThermalModel(offset=1.0, gains={COOL: -2.0})
        ws = [Window(T0 + timedelta(hours=i), 1.0, 20.0 + i, 21.0 + i, {COOL: 0.0}) for i in range(8)]
        sim = simulate(m, ws, reset_every=timedelta(hours=6))
        assert sim[:3] == [21.0, 22.0, 23.0]
        assert sim[6] == pytest.approx(27.0)  # restarted at 26.0 + 1.0


class _FakeHA:
    def __init__(self, history: dict[str, list[tuple[datetime, str]]], ambient: str = "21.0") -> None:
        self._history = history
        self._ambient = ambient
        self.history_calls = 0

    async def get_history(self, entity_ids, start, end=None):
        self.history_calls += 1
        return {e: self._history.get(e, []) for e in entity_ids}

    async def get_entity_state(self, entity_id):
        return self._ambient

    async def get_weather_forecast(self, entity_id, forecast_type="hourly"):
        return [(T0 + timedelta(hours=h), 25.0) for h in range(48)]


def _ha_history(true: ThermalModel, hours: float = 72) -> dict[str, list[tuple[datetime, str]]]:
    values, switch, _ = _synthetic(true, hours=hours)
    return {
        "sensor.temp": [(t, f"{v:.4f}") for t, v in values],
        "switch.cooler": [(t, "on" if s else "off") for t, s in switch[COOL]],
    }


class TestLearner:
    def _learner(self, ha, tmp_path: Path | None = None) -> ThermalLearner:
        return ThermalLearner(
            _cooler(), ha, value_entity="sensor.temp", mode_entities={COOL: "switch.cooler"},
            model_path=(tmp_path / "thermal_aquarium.json") if tmp_path else None,
        )

    async def test_refit_learns_and_persists(self, tmp_path: Path) -> None:
        true = ThermalModel(offset=0.2, gains={COOL: -0.7})
        ha = _FakeHA(_ha_history(true))
        learner = self._learner(ha, tmp_path)
        assert learner.model().source == "configured"
        model = await learner.refit(now=T0 + timedelta(hours=72))
        assert model is not None and learner.model().source == "learned"
        assert learner.model().offset == pytest.approx(0.2, abs=0.02)
        # A restart picks the saved model up again.
        assert self._learner(ha, tmp_path).model() == learner.model()

    async def test_failed_fit_keeps_the_configured_rates(self) -> None:
        ha = _FakeHA({"sensor.temp": [(T0, "20.0")], "switch.cooler": [(T0, "off")]})
        learner = self._learner(ha)
        assert await learner.refit(now=T0 + timedelta(hours=2)) is None
        diag = await learner.diagnostics()
        assert diag["status"] == "fallback" and "windows" in diag["last_error"]
        assert diag["model"]["source"] == "configured"

    async def test_refit_only_when_due(self) -> None:
        true = ThermalModel(offset=0.2, gains={COOL: -0.7})
        ha = _FakeHA(_ha_history(true))
        learner = self._learner(ha)
        now = T0 + timedelta(hours=72)
        await learner.maybe_refit(now)
        await learner.maybe_refit(now + timedelta(hours=1))
        assert ha.history_calls == 1
        await learner.maybe_refit(now + timedelta(hours=7))
        assert ha.history_calls == 2

    async def test_diagnostics_payload(self) -> None:
        true = ThermalModel(offset=0.2, gains={COOL: -0.7})
        learner = self._learner(_FakeHA(_ha_history(true)))
        await learner.refit(now=T0 + timedelta(hours=72))
        diag = await learner.diagnostics()
        assert diag["kind"] == "thermal" and diag["id"] == "thermal:aquarium"
        assert diag["status"] == "learned"
        assert diag["rates"]["drift_per_h"] == pytest.approx(0.2, abs=0.02)
        assert diag["configured"]["running_per_h"][COOL] == pytest.approx(-0.417)
        assert diag["series"]
        summary = await learner.diagnostics(detail=False)
        assert "series" not in summary
        assert {k: v for k, v in diag.items() if k != "series"} == summary
        point = diag["series"][10]
        assert {"t", "value", "model", "on", "ambient"} <= set(point)
        errors = [abs(p["value"] - p["model"]) for p in diag["series"]]
        assert sum(errors) / len(errors) < 0.05

    async def test_the_payload_shows_the_equilibrium_and_its_drift_at_the_thresholds(self) -> None:
        true = ThermalModel(offset=0.0, gains={COOL: -0.6}, a=0.05, form="equilibrium",
                            equilibrium=23.0)
        learner = self._learner(_FakeHA(_ha_history(true, hours=96)))
        await learner.refit(now=T0 + timedelta(hours=96))
        rates = (await learner.diagnostics(detail=False))["rates"]
        assert rates["equilibrium"] == pytest.approx(23.0, abs=0.5)
        assert rates["relax_per_h"] == pytest.approx(0.05, abs=0.01)
        assert [p["value"] for p in rates["drift_at"]] == [18.0, 19.25, 20.5]
        assert rates["drift_at"][1]["drift_per_h"] == pytest.approx(rates["drift_per_h"])
        assert rates["drift_at"][0]["drift_per_h"] == pytest.approx(0.25, abs=0.02)
        # The constant form shows what it showed before.
        plain = self._learner(_FakeHA(_ha_history(ThermalModel(offset=0.2, gains={COOL: -0.7}))))
        await plain.refit(now=T0 + timedelta(hours=72))
        assert "equilibrium" not in (await plain.diagnostics(detail=False))["rates"]

    async def test_the_start_up_loss_is_learned_and_shown(self) -> None:
        true = ThermalModel(offset=0.18, gains={COOL: -0.6})
        windows, runs = _short_runs(true, dead_min=7)
        # The same history as Home Assistant has it, minute by minute.
        values, switch = [], []
        for w in windows:
            values.append((w.start, f"{w.v0:.4f}"))
        for s, e, _ended in runs[COOL]:
            switch += [(s or T0, "on"), (e, "off")]
        learner = self._learner(_FakeHA({"sensor.temp": values, "switch.cooler": switch}))
        end = windows[-1].start + timedelta(minutes=15)
        diag = await learner.diagnostics(detail=False)
        assert diag["start_loss"] == {"learned": False, "reason": "no model learned yet", "modes": {}}
        await learner.refit(now=end)
        diag = await learner.diagnostics(detail=False)
        loss = diag["start_loss"]
        assert loss["learned"] and loss["reason"] is None
        assert loss["modes"][COOL]["minutes"] == pytest.approx(7, abs=1.5)
        # 0.15 kW: 7 minutes are about 0.0175 kWh.
        assert loss["modes"][COOL]["kwh"] == pytest.approx(0.15 * loss["modes"][COOL]["minutes"] / 60)
        assert loss["modes"][COOL]["starts"] > 40

    async def test_too_few_starts_say_why(self) -> None:
        true = ThermalModel(offset=0.2, gains={COOL: -0.7})
        learner = self._learner(_FakeHA(_ha_history(true)))
        await learner.refit(now=T0 + timedelta(hours=72))
        loss = (await learner.diagnostics(detail=False))["start_loss"]
        assert not loss["learned"] and "starts" in loss["reason"]

    def test_build_from_config(self) -> None:
        tc = _cooler(device_id="aquarium_cooler")
        raw = {
            "plug": {"category": "switch", "type": "homeassistant_switch",
                     "capabilities": {"switch": {"entity": "switch.c"}},
                     "params": {"rated_power_w": 150}},
            "aquarium_cooler": {
                "category": "thermal_load", "type": "homeassistant_thermal",
                "capabilities": {"temperature_c": {"entity": "sensor.t"}},
                "controlled_by": "plug",
                "params": {"bottom_threshold": 18.0, "top_threshold": 20.5,
                           "active_rate_per_h": 0.417, "drift_rate_per_h": 0.185},
            },
        }
        learners = build_thermal_learners([tc], parse_devices(raw), object(), None)
        assert list(learners) == ["aquarium_cooler"]
        lr = learners["aquarium_cooler"]
        assert (lr._value_entity, lr._mode_entities) == ("sensor.t", {COOL: "switch.c"})
        raw["aquarium_cooler"]["learning"] = False
        assert build_thermal_learners([tc], parse_devices(raw), object(), None) == {}
        raw["aquarium_cooler"]["learning"] = {"switch_entity": "switch.other"}
        learners = build_thermal_learners([tc], parse_devices(raw), object(), None)
        assert learners["aquarium_cooler"]._mode_entities == {COOL: "switch.other"}
        assert build_thermal_learners([tc], parse_devices(raw), None, None) == {}  # no HA backend


class TestPlanner:
    async def test_planner_steps_the_ambient_model(self) -> None:
        optimizer = MilpHigsOptimizer(step_minutes=60)
        now = T0
        tc = _cooler(bottom_threshold=24.0, top_threshold=28.0, active_rate_per_h=2.0,
                     drift_rate_per_h=1.0, plan_model="detailed")
        model = ThermalModel(offset=0.0, gains={COOL: -2.0}, a=0.2, form="ambient")
        ctx = OptimizationContext(
            device_states={"aquarium": DeviceState(device_id="aquarium",
                                                    extra={"measured_value": 26.0}),
                           "bat": DeviceState(device_id="bat", soc_pct=10.0)},
            # The planner needs a battery (it returns no plan without one);
            # this one can neither charge nor discharge.
            storage_constraints=[StorageConstraints(
                device_id="bat", capacity_kwh=10.0, max_charge_kw=0.0, max_discharge_kw=0.0,
                min_soc_pct=10.0, max_soc_pct=95.0)],
            threshold_constraints=[tc],
            thermal_models={"aquarium": model},
            ambient_forecasts={"aquarium": [ForecastPoint(timestamp=now, value=30.0)]},
            forecasts={ForecastQuantity.PRICE: [
                ForecastPoint(timestamp=now + timedelta(hours=h), value=0.2 + 0.01 * (h % 5))
                for h in range(24)]},
            horizon=timedelta(hours=12),
            now=now,
        )
        plan = await optimizer.optimize(ctx)
        intents = sorted((i for i in plan.intents if i.device_id == "aquarium"),
                         key=lambda i: i.timestep)
        assert len(intents) == 12
        v, dur = 26.0, [f.hours for f in plan.flows]
        for intent, h in zip(intents, dur):
            run = 1.0 if intent.power_kw > 0 else 0.0
            v = v + h * (0.2 * (30.0 - v) - 2.0 * run)
            assert intent.stored_energy_kwh == pytest.approx(v, abs=1e-3)
            assert 24.0 - 1e-6 <= v <= 28.0 + 1e-6


class TestPlannerEquilibrium:
    """The detailed plan model. Hourly steps, 12 hours: the aquarium (18–20.5 °C) at 20.2 °C, warming
    towards 23 °C at 0.05/h (0.25 °C/h at 18 °C, 0.125 at 20.5), against the
    constant drift of the same model at mid-band."""

    EQ = ThermalModel(offset=0.0, gains={COOL: -0.6}, a=0.05, form="equilibrium",
                      equilibrium=23.0)
    CONST = ThermalModel(offset=0.05 * (23.0 - 19.25), gains={COOL: -0.6})

    async def _plan(self, model: ThermalModel, prices: list[float]):
        optimizer = MilpHigsOptimizer(step_minutes=60)
        ctx = OptimizationContext(
            device_states={
                "aquarium": DeviceState(device_id="aquarium", power_w=0.0,
                                        extra={"measured_value": 20.2}),
                "bat": DeviceState(device_id="bat", soc_pct=10.0)},
            storage_constraints=[StorageConstraints(
                device_id="bat", capacity_kwh=10.0, max_charge_kw=0.0, max_discharge_kw=0.0,
                min_soc_pct=10.0, max_soc_pct=95.0)],
            threshold_constraints=[_cooler(plan_model="detailed")],
            thermal_models={"aquarium": model},
            forecasts={ForecastQuantity.PRICE: [
                ForecastPoint(timestamp=T0 + timedelta(hours=k), value=p)
                for k, p in enumerate(prices)]},
            horizon=timedelta(hours=len(prices)),
            now=T0,
        )
        plan = await optimizer.optimize(ctx)
        intents = sorted((i for i in plan.intents if i.device_id == "aquarium"),
                         key=lambda i: i.timestep)
        return plan, [i.stored_energy_kwh for i in intents], [i.power_kw > 0 for i in intents]

    async def test_the_value_path_steps_the_equilibrium_model(self) -> None:
        plan, values, runs = await self._plan(self.EQ, [0.25] * 12)
        v = 20.2
        for value, run, flow in zip(values, runs, plan.flows):
            v += flow.hours * (0.05 * (23.0 - v) - 0.6 * run)
            assert value == pytest.approx(v, abs=1e-3)

    async def test_flat_prices_do_not_cool_towards_the_bottom(self) -> None:
        _, values, _ = await self._plan(self.EQ, [0.25] * 12)
        assert min(values) > 19.0

    async def test_a_large_spread_shifts_less_deeply_than_a_constant_drift(self) -> None:
        prices = [0.40, 0.40, 0.05, 0.05] + [0.40] * 8
        _, eq_values, eq_runs = await self._plan(self.EQ, prices)
        _, const_values, _ = await self._plan(self.CONST, prices)
        assert eq_runs[2] and eq_runs[3]                     # still runs in the cheap hours
        assert min(eq_values) > min(const_values) + 0.3      # but cools less deep


class TestPlannerStartLoss:
    """The detailed plan model. 15-minute steps, 6 hours: a cooler at 20.2 °C (18–20.5) that must run
    about an hour and a half; with the start-up loss it loses 7 minutes of
    running on each start."""

    LOSS = ThermalModel(offset=0.18, gains={COOL: -0.6}, dead_time_h={COOL: 7 / 60},
                        coast_h={COOL: 0.0})

    async def _plan(self, model: ThermalModel, prices: list[float], running: bool = False,
                    hours: int = 6):
        optimizer = MilpHigsOptimizer(step_minutes=15)
        ctx = OptimizationContext(
            device_states={
                "aquarium": DeviceState(device_id="aquarium", power_w=150.0 if running else 0.0,
                                        extra={"measured_value": 20.2}),
                "bat": DeviceState(device_id="bat", soc_pct=10.0)},
            storage_constraints=[StorageConstraints(
                device_id="bat", capacity_kwh=10.0, max_charge_kw=0.0, max_discharge_kw=0.0,
                min_soc_pct=10.0, max_soc_pct=95.0)],
            threshold_constraints=[_cooler(plan_model="detailed")],
            thermal_models={"aquarium": model},
            forecasts={ForecastQuantity.PRICE: [
                ForecastPoint(timestamp=T0 + timedelta(minutes=15 * k), value=p)
                for k, p in enumerate(prices)]},
            horizon=timedelta(hours=hours),
            now=T0,
        )
        plan = await optimizer.optimize(ctx)
        intents = sorted((i for i in plan.intents if i.device_id == "aquarium"),
                         key=lambda i: i.timestep)
        runs = [i.power_kw > 0 for i in intents]
        starts = sum(1 for k, r in enumerate(runs) if r and not (runs[k - 1] if k else running))
        return plan, runs, starts

    async def test_flat_prices_make_one_run(self) -> None:
        _, runs, starts = await self._plan(self.LOSS, [0.25] * 24)
        assert starts == 1
        # 7 minutes more than the 1.5 h or so the plain model needs.
        assert 6 <= sum(runs) <= 8

    async def test_a_large_spread_still_shifts(self) -> None:
        prices = [0.40] * 16
        prices[8:12] = [0.05] * 4           # 02:00–03:00 cheap
        _, runs, starts = await self._plan(self.LOSS, prices, hours=4)
        assert starts <= 2
        # The value reaches the top at about 01:40: a first run before; all
        # it runs after that, it runs in the cheap hour.
        assert sum(runs[8:12]) >= 2 and sum(runs[7:]) == sum(runs[8:12])

    async def test_a_small_spread_does_not_pay_for_a_second_start(self) -> None:
        # Every other half hour 1 ct cheaper: without the loss chasing the
        # cheap slots is free; with it, each extra start costs 7 minutes.
        prices = [0.25 if (k // 2) % 2 else 0.24 for k in range(24)]
        _, _runs, starts = await self._plan(self.LOSS, prices)
        assert starts == 1

    async def test_a_device_running_at_plan_start_has_paid_its_start(self) -> None:
        _, runs, starts = await self._plan(self.LOSS, [0.25] * 24, running=True)
        assert starts == 0 and runs[0]
        # It keeps running without a loss: what the plain model needs.
        plain = ThermalModel(offset=0.18, gains={COOL: -0.6})
        _, plain_runs, _ = await self._plan(plain, [0.25] * 24, running=True)
        assert sum(runs) == sum(plain_runs)

    async def test_no_loss_plans_as_before(self) -> None:
        prices = [0.40] * 24
        prices[12:18] = [0.05] * 6
        zero = ThermalModel(offset=0.18, gains={COOL: -0.6}, dead_time_h={COOL: 0.1},
                            coast_h={COOL: 0.2})          # coasts longer: no loss
        plan, runs, _ = await self._plan(zero, prices)
        plain_plan, plain_runs, _ = await self._plan(ThermalModel(offset=0.18, gains={COOL: -0.6}), prices)
        assert runs == plain_runs
        assert [i.stored_energy_kwh for i in plan.intents if i.device_id == "aquarium"] == [
            i.stored_energy_kwh for i in plain_plan.intents if i.device_id == "aquarium"]

    async def test_the_temperature_path_counts_the_loss(self) -> None:
        _, runs, _ = await self._plan(self.LOSS, [0.25] * 24)
        first = runs.index(True)
        plan, _, _ = await self._plan(self.LOSS, [0.25] * 24)
        values = [i.stored_energy_kwh for i in sorted(
            (i for i in plan.intents if i.device_id == "aquarium"), key=lambda i: i.timestep)]
        before = values[first - 1] if first else 20.2
        # The start slot cools for 8 of its 15 minutes only.
        dur = 0.25
        assert values[first] == pytest.approx(before + dur * 0.18 - 0.6 * (dur - 7 / 60), abs=1e-3)

    async def test_the_explanation_names_the_start_up_loss(self) -> None:
        prices = [0.25 if (k // 2) % 2 else 0.24 for k in range(24)]
        plan, _, _ = await self._plan(self.LOSS, prices)
        intents = [i for i in plan.intents if i.device_id == "aquarium"]
        flagged = [i for i in intents if "start_loss" in (i.binding_constraints or [])]
        assert flagged
        assert all("start loses about 7 min of running" in i.reason for i in flagged)


class TestApi:
    async def test_learned_endpoint_lists_and_refits_thermal_models(self, tmp_path: Path) -> None:
        import httpx

        from nornwatt.core.config import AppConfig
        from nornwatt.server import Application

        true = ThermalModel(offset=0.2, gains={COOL: -0.7})
        learner = ThermalLearner(
            _cooler(), _FakeHA(_ha_history(true, hours=72)),
            value_entity="sensor.temp", mode_entities={COOL: "switch.cooler"},
        )
        # The history is at fixed dates: fit as of its end, not as of today,
        # or it slides out of the learner's history window as the days pass.
        learner.refit = partial(learner.refit, now=T0 + timedelta(hours=72))
        app = Application.__new__(Application)
        app._cfg = AppConfig()
        app._forecast_providers = []
        app._thermal_learners = {"aquarium": learner}
        app._efficiency_learners = {}
        app._horizon = timedelta(hours=24)

        async def _no_plan() -> None:
            return None
        app._run_plan = _no_plan

        transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
            (item,) = (await c.get("/api/learned")).json()
            assert item["kind"] == "thermal" and item["status"] == "fallback"
            r = await c.post("/api/learned/thermal%3Aaquarium/refit")
            assert r.status_code == 200, r.text
            (item,) = (await c.get("/api/learned")).json()
            assert item["status"] == "learned"
            assert (await c.post("/api/learned/thermal%3Anope/refit")).status_code == 404

            # The Learning overview: no chart data.
            (item,) = (await c.get("/api/learned", params={"summary": "true"})).json()
            assert item["status"] == "learned" and "series" not in item
            # A device page: only that device's models.
            (item,) = (await c.get("/api/learned", params={"device_id": "aquarium"})).json()
            assert item["series"] and item["device_id"] == "aquarium"
            assert (await c.get("/api/learned", params={"device_id": "fridge"})).json() == []
            # Large responses are compressed.
            r = await c.get("/api/learned", headers={"Accept-Encoding": "gzip"})
            assert r.headers.get("content-encoding") == "gzip" and r.json()[0]["series"]


async def test_ha_client_get_history_parses_minimal_response() -> None:
    import httpx

    from nornwatt.plugins._homeassistant.client import HAClient

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json=[
            [
                {"entity_id": "sensor.t", "state": "19.875", "last_changed": "2026-11-18T00:00:00+00:00"},
                {"state": "19.9375", "last_changed": "2026-11-18T00:03:10.5+00:00"},
                {"state": "unavailable", "last_changed": "2026-11-18T00:05:00+00:00"},
            ],
            [{"entity_id": "switch.c", "state": "off", "last_changed": "2026-11-18T00:00:00+00:00"}],
        ])

    client = HAClient("http://ha", "token")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://ha")
    hist = await client.get_history(["sensor.t", "switch.c"], start=T0, end=T0 + timedelta(hours=1))
    await client.close()
    assert seen["path"].startswith("/api/history/period/2026-11-18T00:00:00")
    assert seen["params"]["filter_entity_id"] == "sensor.t,switch.c"
    assert "minimal_response" in seen["params"] and "no_attributes" in seen["params"]
    assert [s for _, s in hist["sensor.t"]] == ["19.875", "19.9375", "unavailable"]
    assert hist["sensor.t"][1][0] == datetime(2026, 11, 18, 0, 3, 10, 500000, tzinfo=timezone.utc)
    assert hist["switch.c"] == [(T0, "off")]
