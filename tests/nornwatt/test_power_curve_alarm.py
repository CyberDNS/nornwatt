"""The "does not follow" check of a battery knows its learned power curve.

A battery that slows down near full (or near empty) as its curve says is
following; one that takes clearly less than the curve allows is not, also
when nearly full.  A stuck battery cannot teach its curve that little power
is normal.  The fit of the curve near full follows what the battery took."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from nornwatt.core.alerts import AlertRegistry
from nornwatt.core.health import ControlHealth, HealthChecks, HealthSnapshot
from nornwatt.core.learning.power_curve import (
    CHARGE,
    DISCHARGE,
    PowerCurveMeasurement,
    bin_of,
)
from nornwatt.plugins.learned.power_curve import PowerCurveLearner
from nornwatt.server.alerting import AlertService

T0 = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)
TICK = timedelta(seconds=10)


def _finding_text(**control) -> str | None:
    """The message of the "does not follow" finding of one battery, or None."""
    base = {"setpoint_w": 3000.0, "behaviour": "charge", "measured_w": 0.0, "soc_pct": 96.0,
            "min_soc_pct": 10.0, "max_soc_pct": 100.0}
    c = ControlHealth("bat", "Battery", "battery", **{**base, **control})
    findings = HealthChecks().run(HealthSnapshot(now=T0, uptime_s=3600.0, controls=(c,)))
    return findings[0].message if findings else None


# ── the check around the curve ────────────────────────────────────────────────


@pytest.mark.parametrize(("measured_w", "follows"), [(199.0, False), (200.0, True), (201.0, True)])
def test_charging_near_full_is_judged_by_half_of_the_curve(measured_w: float, follows: bool) -> None:
    text = _finding_text(measured_w=measured_w, curve_charge_w=400.0)
    assert (text is None) is follows


def test_the_message_says_what_the_curve_allowed() -> None:
    text = _finding_text(measured_w=0.0, curve_charge_w=304.0)
    assert text == ("It charges much less than it has learned to take at this charge level. "
                    "Nornwatt sends +3000 W, at 96 % it can take about 300 W, the device measures +0 W.")


@pytest.mark.parametrize(("measured_w", "follows"), [(-299.0, False), (-300.0, True), (-301.0, True)])
def test_discharging_near_empty_is_judged_by_half_of_the_curve(measured_w: float, follows: bool) -> None:
    text = _finding_text(setpoint_w=-2000.0, behaviour="discharge", soc_pct=13.0,
                         measured_w=measured_w, curve_discharge_w=600.0)
    assert (text is None) is follows
    if not follows:
        assert "at 13 % it can give about 600 W" in text


@pytest.mark.parametrize(("measured_w", "follows"), [(1399.0, False), (1400.0, True)])
def test_when_less_is_sent_than_the_curve_allows_the_power_sent_counts(
    measured_w: float, follows: bool,
) -> None:
    # 2000 W sent, the curve allows 2500 W: today's tolerance, max(300 W, 30 %).
    text = _finding_text(setpoint_w=2000.0, soc_pct=80.0, measured_w=measured_w, curve_charge_w=2500.0)
    assert (text is None) is follows
    if not follows:
        assert text.startswith("It charges less than it was told to.")


def test_charging_more_than_sent_is_still_reported_with_a_curve() -> None:
    assert "charges more" in _finding_text(setpoint_w=1000.0, soc_pct=92.0, measured_w=1400.0,
                                           curve_charge_w=800.0)


def test_the_quiet_margin_at_the_highest_charge_level_stays() -> None:
    assert _finding_text(soc_pct=99.0, measured_w=0.0, curve_charge_w=300.0) is None
    assert _finding_text(soc_pct=98.9, measured_w=0.0, curve_charge_w=300.0) is not None


def test_a_battery_without_a_curve_is_judged_as_before() -> None:
    assert _finding_text(soc_pct=96.0, measured_w=200.0).startswith("It charges less than it was told to.")
    assert _finding_text(soc_pct=96.0, measured_w=2200.0) is None
    assert _finding_text(soc_pct=99.5, measured_w=0.0) is None


# ── recorded cases ────────────────────────────────────────────────────────────
# A 7.4 kWh battery with 3 kW, charged from the grid until full.  Its state of
# charge is reported in whole percent and jumps from 96 to 100.  Per 5 minutes:
# measured W and SoC %; per 15 minutes: the mean power sent (W).

_RECORDED_A = {
    "power": [(726, 93), (610, 93), (507, 95), (442, 95), (393, 95), (352, 95), (319, 96),
              (294, 96), (269, 96), (243, 96), (232, 96), (219, 96), (199, 96), (186, 96),
              (111, 100), (17, 100)],
    "sent": [2031, 1732, 1807, 1303, 1259, 0],
}
_RECORDED_B = {
    "power": [(1942, 87), (1962, 88), (1473, 90), (1127, 90), (869, 91), (693, 92), (567, 93),
              (499, 93), (450, 93), (412, 95), (367, 95), (339, 95), (308, 95), (286, 95),
              (267, 96), (253, 96), (236, 96), (223, 96), (214, 96), (116, 96), (245, 96),
              (223, 96), (200, 96), (186, 96), (176, 96), (169, 97), (135, 100), (28, 100)],
    "sent": [2163, 2208, 2088, 2030, 1817, 1695, 1664, 1732, 1198, 0],
}


def _ticks(record: dict, start: datetime):
    """(time, W sent, W measured, SoC %) every 10 s: the power linear between
    the 5-minute values, the SoC as reported."""
    points, sent = record["power"], record["sent"]
    for k in range(len(points) - 1):
        (p0, soc), (p1, _) = points[k], points[k + 1]
        for j in range(30):
            ts = start + timedelta(minutes=5 * k) + j * TICK
            sp = float(sent[min(len(sent) - 1, (5 * k + j // 6) // 15)])
            yield ts, sp, p0 + (p1 - p0) * j / 30.0, float(soc)


def _learn(learner: PowerCurveLearner, record: dict, start: datetime) -> datetime:
    ts = start
    for ts, sp, w, soc in _ticks(record, start):
        learner.observe(ts, sp, w, soc)
    learner.observe(ts + timedelta(hours=1), None, None, None)
    return ts + timedelta(hours=2)


def _battery(mode: str = "configured") -> PowerCurveLearner:
    return PowerCurveLearner("bat", kind="battery", rated_charge_kw=3.0, rated_discharge_kw=3.0,
                             mode=mode, stop_w=10.0)


def _normal_use(learner: PowerCurveLearner, start: datetime) -> datetime:
    """Following 3 kW from 40 to 85 %: what the battery does every day."""
    ts = start
    for soc in range(40, 86):
        for _ in range(3 * 6):
            learner.observe(ts, 3000.0, 3000.0, float(soc))
            ts += TICK
    learner.observe(ts + timedelta(hours=1), None, None, None)
    return ts + timedelta(hours=2)


def _learned() -> PowerCurveLearner:
    learner = _battery()
    ts = _normal_use(learner, T0)
    ts = _learn(learner, _RECORDED_A, ts)
    _learn(learner, _RECORDED_B, ts + timedelta(days=1))
    learner.refit()
    return learner


@pytest.fixture(scope="module")
def learned() -> PowerCurveLearner:
    return _learned()


def _alerts(learner: PowerCurveLearner, ticks, *, observe: bool = False) -> tuple[bool, bool]:
    """Run the check over *ticks* once a minute through the alert registry:
    (raised at some point, active at the end)."""
    registry, checks, raised = AlertRegistry(), HealthChecks(), False
    for n, (ts, sp, w, soc) in enumerate(ticks):
        if observe:
            learner.observe(ts, sp, w, soc)
        if n % 6:
            continue
        c = ControlHealth(
            "bat", "Battery", "battery", sp, "charge" if sp > 0 else "hold", w, soc_pct=soc,
            min_soc_pct=10.0, max_soc_pct=100.0,
            curve_charge_w=_w(learner.learned_limit_kw(CHARGE, soc)),
            curve_discharge_w=_w(learner.learned_limit_kw(DISCHARGE, soc)),
        )
        changes = registry.evaluate(checks.run(HealthSnapshot(now=ts, uptime_s=3600.0, controls=(c,))), ts)
        raised = raised or bool(changes.raised)
    return raised, bool(registry.active)


def _w(kw: float | None) -> float | None:
    return None if kw is None else kw * 1000.0


def test_the_top_of_the_curve_is_what_the_battery_took(learned: PowerCurveLearner) -> None:
    top = learned.curve(CHARGE).limits[bin_of(97.0)]
    assert 0.2 <= top <= 0.35
    assert learned.learned_limit_kw(CHARGE, 96.0) <= 0.35


def test_the_curve_counts_while_the_plan_uses_the_configured_power(learned: PowerCurveLearner) -> None:
    assert not learned.in_use and learned.learned
    assert learned.learned_limit_kw(CHARGE, 96.0) is not None
    assert learned.learned_limit_kw(DISCHARGE, 50.0) is None   # nothing learned


@pytest.mark.parametrize("record", [_RECORDED_A, _RECORDED_B], ids=["a", "b"])
def test_replaying_the_recorded_charges_raises_no_alarm(learned: PowerCurveLearner, record: dict) -> None:
    raised, _active = _alerts(learned, list(_ticks(record, T0)))
    assert not raised


def test_without_the_curve_the_recorded_charge_raised_the_alarm() -> None:
    raised, _active = _alerts(_battery(), list(_ticks(_RECORDED_B, T0)))
    assert raised


def test_a_few_followed_minutes_do_not_lift_a_bin_limited_for_hours() -> None:
    """A battery that took more for a few minutes near full (after a pause)
    does not raise the whole bin to that power."""
    learner = _learned()
    before = learner.curve(CHARGE).limits[bin_of(97.0)]
    ts = T0 + timedelta(days=3)
    for _ in range(8 * 6):    # 8 minutes at 96 %: 650 W on a 600 W request
        learner.observe(ts, 600.0, 650.0, 96.0)
        ts += TICK
    learner.observe(ts + timedelta(hours=1), None, None, None)
    learner.refit()
    assert learner.curve(CHARGE).limits[bin_of(97.0)] == pytest.approx(before)


# ── a stuck battery ───────────────────────────────────────────────────────────


def _stuck(soc: float, measured_w: float, hours: float = 3.0):
    start = T0 + timedelta(days=5)
    for n in range(int(hours * 360)):
        yield start + n * TICK, 3000.0, measured_w, soc


@pytest.mark.parametrize(("soc", "measured_w"), [(50.0, 100.0), (50.0, 0.0), (96.0, 60.0), (96.0, 0.0)])
def test_a_stuck_battery_keeps_its_alarm_and_its_curve(soc: float, measured_w: float) -> None:
    learner = _learned()
    before = learner.curve(CHARGE).values()
    raised, active = _alerts(learner, list(_stuck(soc, measured_w)), observe=True)
    assert raised and active
    learner.refit()
    assert learner.curve(CHARGE).values() == before


def test_a_battery_slowing_within_half_of_its_curve_still_learns() -> None:
    """The guard keeps out what does not follow, not a curve that changes a little."""
    learner = _learned()
    before = learner.curve(CHARGE).limits[bin_of(97.0)]
    ts = T0 + timedelta(days=5)
    for _ in range(3 * 360):    # 3 hours at 96 %: 0.7 of the learned power
        learner.observe(ts, 1500.0, 700.0 * before, 96.0)
        ts += TICK
    learner.observe(ts + timedelta(hours=1), None, None, None)
    learner.refit()
    assert learner.curve(CHARGE).limits[bin_of(97.0)] < before * 0.8


def test_a_car_learns_no_guard() -> None:
    m = PowerCurveMeasurement(stop_w=300.0, drop_stop_minute=True)
    assert m.guard == {}
    car = PowerCurveLearner("car", kind="vehicle", rated_charge_kw=11.0, stop_w=300.0)
    assert car._measurement.guard == {}


# ── the server fills in the curve ─────────────────────────────────────────────


def test_the_server_gives_the_check_the_learned_curve(learned: PowerCurveLearner) -> None:
    def app(learners: dict) -> SimpleNamespace:
        state = SimpleNamespace(power_w=0.0, soc_pct=96.0, available=True, forced_charge_w=None)
        return SimpleNamespace(
            _control_loop=SimpleNamespace(last_setpoints={"bat": 3000.0}, last_behaviours={}),
            _storage_constraints=[SimpleNamespace(device_id="bat", min_soc_pct=10.0, max_soc_pct=100.0)],
            _registry=SimpleNamespace(get=lambda did: SimpleNamespace(category=SimpleNamespace(value="battery")),
                                      latest_state=lambda did: state),
            _grid_meter_id=None, _observed=set(), _label=lambda did: "Battery",
            _power_curve_learners=learners,
        )

    [with_curve] = AlertService(app({"bat": learned}))._controls()
    assert with_curve.curve_charge_w == pytest.approx(learned.learned_limit_kw(CHARGE, 96.0) * 1000.0)
    assert with_curve.curve_discharge_w is None
    [without] = AlertService(app({}))._controls()
    assert (without.curve_charge_w, without.curve_discharge_w) == (None, None)
