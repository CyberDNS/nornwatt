"""The power a switched load draws while on, learned from its plug's power
sensor (plugins/learned/on_power), and where it is used."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from helpers.fake_ha_client import FakeHAClient

from nornwatt.assets.threshold import ThresholdControlContributor
from nornwatt.core.composition import threshold_constraints
from nornwatt.core.device_model import parse_devices
from nornwatt.core.health import POWER_SENSOR_UNBOUND, HealthChecks, HealthSnapshot
from nornwatt.core.savings import SavingsTracker
from nornwatt.plugins.learned import on_power
from nornwatt.plugins.learned.on_power import (
    MIN_ON_HOURS,
    MIN_RUNS,
    OnPowerLearner,
    build_on_power_learners,
    estimate_on_power,
    find_unbound_power_sensors,
    switches_without_power_sensor,
)
from nornwatt.server import Application

T0 = datetime(2026, 1, 5, tzinfo=UTC)
ON_W = 180.0


def _h(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def _history(runs: list[tuple[float, float]], *, end_h: float = 24.0):
    """Switch and power rows of runs ``(on_h, off_h)``: a start-up spike for
    30 s, then ``ON_W`` ± 5 W; 1 W while off."""
    switch: list[tuple[datetime, str]] = [(T0, "off")]
    power: list[tuple[datetime, str]] = [(T0, "1.0")]
    for on, off in runs:
        switch += [(_h(on), "on"), (_h(off), "off")]
        power.append((_h(on), "650"))
        t, i = on + 30 / 3600, 0
        while t < off:
            power.append((_h(t), str(ON_W + (5 if i % 2 else -5))))
            t += 0.1
            i += 1
        power.append((_h(off), "1.0"))
    return switch, power, _h(end_h)


def _floats(rows):
    return [(ts, float(v) if v not in ("unavailable",) else None) for ts, v in rows]


class TestEstimate:
    def test_typical_draw_while_on_leaves_out_spikes_gaps_and_idle(self) -> None:
        switch, power, end = _history([(1, 2), (3, 4), (6, 7)])
        # A gap in the middle of a run, reading a wrong value around it.
        power += [(_h(3.4), "unavailable"), (_h(3.6), str(ON_W))]
        # Switched on, but the load idles (its own thermostat is satisfied).
        switch += [(_h(10), "on"), (_h(11), "off")]
        power += [(_h(10), "2.0"), (_h(11), "1.0")]
        est, runs = estimate_on_power(switch, _floats(sorted(power)), end)
        assert est is not None
        assert est.power_w == pytest.approx(ON_W, abs=5.0)
        assert est.high_w < 650
        assert est.runs == 3          # the idle hour is no run
        assert len(runs) == 4
        # Three hours on, less the margins and the gap.
        assert 2.5 < est.on_hours < 2.95

    def test_nothing_on_learns_nothing(self) -> None:
        switch, power, end = _history([])
        est, runs = estimate_on_power(switch, _floats(power), end)
        assert est is None and runs == []

    @pytest.mark.parametrize(("hours", "confident"), [
        (MIN_ON_HOURS - 0.05, False), (MIN_ON_HOURS, True), (MIN_ON_HOURS + 0.05, True),
    ])
    def test_enough_on_time(self, hours: float, confident: bool) -> None:
        # Running time per run after the margins (3 min in, 1 min out).
        per_run = hours / 4 + 4 / 60
        switch, power, end = _history([(i * 3, i * 3 + per_run) for i in range(4)])
        est, _ = estimate_on_power(switch, _floats(power), end)
        assert est is not None
        assert est.on_hours == pytest.approx(hours, abs=0.02)
        assert est.confident is (est.on_hours >= MIN_ON_HOURS)
        assert est.confident is confident

    def test_enough_runs(self) -> None:
        switch, power, end = _history([(1, 3), (4, 6)])
        est, _ = estimate_on_power(switch, _floats(power), end)
        assert est is not None and est.runs == MIN_RUNS - 1
        assert est.on_hours >= MIN_ON_HOURS
        assert not est.confident


class _HistoryHA(FakeHAClient):
    def __init__(self, hist: dict[str, list], **kw: Any) -> None:
        super().__init__(**kw)
        self.hist = hist
        self.registry: dict[str, str] | None = None

    async def get_history(self, entity_ids, start, end=None):
        return {e: self.hist.get(e, []) for e in entity_ids}

    async def entity_devices(self):
        return self.registry


_PLUG = {
    "category": "switch", "type": "homeassistant_switch",
    "capabilities": {"switch": {"entity": "switch.c"}, "power_w": {"entity": "sensor.p"}},
}
_COOLER = {
    "category": "thermal_load", "type": "homeassistant_thermal", "label": "Cooler",
    "capabilities": {"temperature_c": {"entity": "sensor.t"}},
    "controlled_by": "plug",
    "params": {"bottom_threshold": 18.0, "top_threshold": 20.5,
               "active_rate_per_h": 0.4, "drift_rate_per_h": 0.2},
}


def _learner(ha, rated: float | None, tmp_path=None) -> OnPowerLearner:
    plug = {**_PLUG, "params": {"rated_power_w": rated} if rated is not None else {}}
    devices = parse_devices({"plug": plug, "cooler": _COOLER})
    learners = build_on_power_learners(devices, ha, tmp_path)
    return learners["plug"]


class TestLearner:
    async def test_configured_value_until_enough_on_time(self) -> None:
        ha = _HistoryHA({})
        lr = _learner(ha, 150.0)
        assert (lr.power_w(), lr.source) == (150.0, "configured")
        assert lr.controls == ("cooler",)
        assert await lr.refit(_h(24)) is None
        assert lr.power_w() == 150.0

    async def test_not_known_without_a_configured_value(self) -> None:
        lr = _learner(_HistoryHA({}), None)
        assert lr.power_w() is None and lr.source == "unknown"
        assert (await lr.diagnostics())["status"] == "no_model"

    async def test_learned_value_replaces_the_configured_one(self, tmp_path) -> None:
        switch, power, end = _history([(1, 2), (3, 4), (6, 7)])
        ha = _HistoryHA({"switch.c": switch, "sensor.p": power},
                        states={"sensor.p": "180"})
        ha.attributes["sensor.p"] = {"unit_of_measurement": "W"}
        lr = _learner(ha, 150.0, tmp_path)
        est = await lr.refit(end)
        assert est is not None and est.confident
        assert lr.source == "learned"
        assert lr.power_w() == pytest.approx(ON_W, abs=5.0)
        diag = await lr.diagnostics()
        assert diag["kind"] == "on_power" and diag["status"] == "learned"
        assert diag["device_id"] == "cooler" and diag["switch_id"] == "plug"
        assert diag["configured_w"] == 150.0
        # Kept: a new start uses it at once.
        assert _learner(ha, 150.0, tmp_path).power_w() == lr.power_w()
        # A later history without enough runs does not replace it.
        ha.hist = {"switch.c": [(T0, "off")], "sensor.p": [(T0, "1")]}
        switch, power, end = _history([(1, 2)])
        ha.hist = {"switch.c": switch, "sensor.p": power}
        await lr.refit(end)
        assert lr.in_use and lr.power_w() == pytest.approx(ON_W, abs=5.0)

    async def test_unit_of_the_sensor(self) -> None:
        switch, power, end = _history([(1, 2), (3, 4), (6, 7)])
        kw = [(ts, str(float(v) / 1000.0)) for ts, v in power]
        ha = _HistoryHA({"switch.c": switch, "sensor.p": kw}, states={"sensor.p": "0.18"})
        ha.attributes["sensor.p"] = {"unit_of_measurement": "kW"}
        lr = _learner(ha, None)
        await lr.refit(end)
        assert lr.power_w() == pytest.approx(ON_W, abs=5.0)

    def test_a_switch_without_a_sensor_learns_nothing(self) -> None:
        plug = {**_PLUG, "capabilities": {"switch": {"entity": "switch.c"}},
                "params": {"rated_power_w": 150}}
        devices = parse_devices({"plug": plug, "cooler": _COOLER})
        assert build_on_power_learners(devices, _HistoryHA({}), None) == {}
        assert switches_without_power_sensor(devices) == {"plug": "switch.c"}


class TestUnboundSensor:
    async def test_a_power_sensor_of_the_same_device(self) -> None:
        ha = _HistoryHA({}, states={"switch.c": "on", "sensor.c_power": "12",
                                    "sensor.c_energy": "3", "sensor.other": "5"})
        ha.attributes["sensor.c_power"] = {"device_class": "power"}
        ha.attributes["sensor.c_energy"] = {"device_class": "energy"}
        ha.attributes["sensor.other"] = {"device_class": "power"}
        ha.registry = {"switch.c": "d1", "sensor.c_power": "d1", "sensor.c_energy": "d1",
                       "sensor.other": "d2"}
        assert await find_unbound_power_sensors({"plug": "switch.c"}, ha) == {
            "plug": "sensor.c_power"}

    async def test_unreadable_registry_finds_nothing(self) -> None:
        ha = _HistoryHA({})
        assert await find_unbound_power_sensors({"plug": "switch.c"}, ha) == {}
        assert await find_unbound_power_sensors({"plug": "switch.c"}, None) == {}

    def test_an_informational_alert_names_the_entity(self) -> None:
        snap = HealthSnapshot(now=T0, uptime_s=600.0,
                              unbound_power_sensors=(("plug", "Plug", "sensor.c_power"),))
        [finding] = [f for f in HealthChecks().run(snap) if f.kind == POWER_SENSOR_UNBOUND]
        assert finding.device_id == "plug"
        assert finding.severity.value == "info"
        assert "sensor.c_power" in finding.message


class TestPlanUsesThePowerInUse:
    """At plan time the thermal load runs on the learned power: the plan's
    constraints, the control loop's setpoints and the savings."""

    def _app(self, learner: Any) -> Any:
        plug = {**_PLUG, "params": {"rated_power_w": 150}}
        devices = parse_devices({"plug": plug, "cooler": _COOLER})
        [tc] = threshold_constraints(devices)
        contrib = ThresholdControlContributor(tc)
        tracker = SavingsTracker([], 15, devices=[tc])
        device = SimpleNamespace(power=None)
        device.set_power_while_on_w = lambda w: setattr(device, "power", w)
        app = SimpleNamespace(
            _on_power_learners={"plug": learner}, _on_power_reload=False,
            _cfg=SimpleNamespace(devices=devices), _threshold_constraints=[tc],
            _threshold_contributors=[contrib], _thermal_learners={}, _projection=None,
            _registry=SimpleNamespace(get=lambda _id: device),
            _savings_trackers=lambda: [tracker],
        )
        app._switch_power_w = lambda: Application._switch_power_w(app)
        return app, contrib, tracker, device

    async def test_learned_power_reaches_plan_control_and_savings(self) -> None:
        learner = SimpleNamespace(power_w=lambda: 190.0, schedule_refit=lambda: None)
        app, contrib, tracker, device = self._app(learner)
        Application._refresh_on_power(app)
        [tc] = app._threshold_constraints
        assert tc.rated_power_kw == pytest.approx(0.190)
        assert contrib._constraints.rated_power_kw == pytest.approx(0.190)
        assert tracker._devices["cooler"].rated_power_kw == pytest.approx(0.190)
        assert device.power == 190.0
        assert app._on_power_reload is False

    async def test_unknown_power_changes_nothing_and_does_not_crash(self) -> None:
        learner = SimpleNamespace(power_w=lambda: None, schedule_refit=lambda: None)
        app, _contrib, _tracker, device = self._app(learner)
        Application._refresh_on_power(app)
        # The load already planned keeps its constraints.
        assert [t.rated_power_kw for t in app._threshold_constraints] == [pytest.approx(0.150)]
        assert device.power is None


def test_constants_are_sane() -> None:
    assert on_power.SETTLE > on_power.TAIL


def test_ten_days_at_full_resolution_fit_quickly() -> None:
    """A plug reporting every 10 s for 10 days (86 400 readings) and a load
    running 30 times a day: one pass over the readings, not one per run."""
    import time

    days, step = 10, timedelta(seconds=10)
    switch: list[tuple[datetime, str]] = [(T0, "off")]
    runs = [(T0 + timedelta(minutes=48 * k), T0 + timedelta(minutes=48 * k + 20))
            for k in range(days * 30)]
    for on, off in runs:
        switch += [(on, "on"), (off, "off")]
    power: list[tuple[datetime, float | None]] = []
    k, t, end = 0, T0, T0 + timedelta(days=days)
    while t < end:
        while k < len(runs) and runs[k][1] <= t:
            k += 1
        running = k < len(runs) and runs[k][0] <= t
        power.append((t, ON_W if running else 1.0))
        t += step
    started = time.perf_counter()
    est, found = estimate_on_power(switch, power, end)
    assert time.perf_counter() - started < 1.0
    assert est is not None and est.power_w == ON_W
    assert len(found) == len(runs) and est.runs == len(runs)
