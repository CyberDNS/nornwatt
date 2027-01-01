"""Learned power curve of batteries and cars (#203)."""

from __future__ import annotations

import itertools
import json
import math
from datetime import UTC, datetime, timedelta

import pulp
import pytest

from nornwatt.assets.ev import (
    ChargeCurvePoint,
    build_goal_from_parts,
    learned_charge_curve,
)
from nornwatt.core.learning.power_curve import (
    CHARGE,
    DISCHARGE,
    MIN_LIMITED_MINUTES,
    N_BINS,
    PowerCurve,
    PowerCurveMeasurement,
    bin_of,
)
from nornwatt.core.models import StorageConstraints
from nornwatt.plugins.learned.power_curve import PowerCurveLearner
from nornwatt.plugins.milp_highs import MilpHigsOptimizer

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def _taper_kw(soc: float) -> float:
    """5 kW up to 80 %, then down to 1 kW at 100 %."""
    return 5.0 if soc <= 80.0 else 5.0 - 4.0 * (soc - 80.0) / 20.0


def _charge_from(m: PowerCurveMeasurement, soc: float, *, requested_w: float = 6000.0,
                 capacity_kwh: float = 10.0, until: float = 99.0, tick_s: float = 5.0,
                 start: datetime = T0) -> datetime:
    """Feed ticks of a battery charging at what the taper lets it, asked for more."""
    ts = start
    while soc < until:
        kw = min(requested_w / 1000.0, _taper_kw(soc))
        m.observe(ts, requested_w, kw * 1000.0, soc)
        soc += kw * tick_s / 3600.0 / capacity_kwh * 100.0
        ts += timedelta(seconds=tick_s)
    m.observe(ts + timedelta(hours=1), None, None, None)  # close the last minute
    return ts


class TestMeasurement:
    def test_a_taper_is_learned_where_it_was_seen(self) -> None:
        m = PowerCurveMeasurement()
        # A big battery, so every bin gets enough minutes.
        _charge_from(m, 60.0, capacity_kwh=60.0)
        curve = m.fit(CHARGE, 5.0)
        assert curve.tapers
        for i in range(N_BINS):
            if i * 5 >= 85:
                assert curve.limits[i] is not None
                assert curve.limits[i] == pytest.approx(_taper_kw(i * 5 + 2.5), abs=0.3)
        assert curve.limits[bin_of(50.0)] is None
        assert curve.limit_kw(50.0) == 5.0

    def test_a_short_shortfall_is_a_ramp_not_a_limit(self) -> None:
        m = PowerCurveMeasurement()
        ts = T0
        for _ in range(20):   # 40 s asked for 5 kW, giving 1 kW, then follows
            m.observe(ts, 5000.0, 1000.0, 90.0)
            ts += timedelta(seconds=2)
        for _ in range(60):
            m.observe(ts, 5000.0, 5000.0, 90.0)
            ts += timedelta(seconds=2)
        m.observe(ts + timedelta(hours=1), None, None, None)
        assert m.minutes(CHARGE)[bin_of(90.0)]["limited"] == 0

    def test_a_shortfall_the_meter_does_not_show_is_no_limit(self) -> None:
        m = PowerCurveMeasurement()
        ts = T0
        for _ in range(30 * 60 // 5):
            m.observe(ts, 3000.0, 1000.0, 90.0, confirmed=False)
            ts += timedelta(seconds=5)
        m.observe(ts + timedelta(hours=1), None, None, None)
        assert m.minutes(CHARGE)[bin_of(90.0)]["limited"] == 0

    def test_a_device_that_stopped_gives_no_sample(self) -> None:
        m = PowerCurveMeasurement(stop_w=50.0)
        ts = T0
        for _ in range(30 * 60 // 5):
            m.observe(ts, 3000.0, 0.0, 100.0)
            ts += timedelta(seconds=5)
        m.observe(ts + timedelta(hours=1), None, None, None)
        assert all(b["limited"] == 0 and b["followed"] == 0 for b in m.minutes(CHARGE))

    def test_a_discharge_limit_carries_on_below(self) -> None:
        m = PowerCurveMeasurement()
        ts = T0
        for _ in range(20 * 60 // 5):   # 20 minutes at 12 %: asked for 4 kW, gives 1.5
            m.observe(ts, -4000.0, -1500.0, 12.0)
            ts += timedelta(seconds=5)
        m.observe(ts + timedelta(hours=1), None, None, None)
        curve = m.fit(DISCHARGE, 4.0)
        assert curve.limits[bin_of(12.0)] == pytest.approx(1.5)
        assert curve.limits[bin_of(3.0)] == pytest.approx(1.5)   # carried on toward empty
        assert curve.limits[bin_of(30.0)] is None
        assert m.fit(CHARGE, 4.0).tapers is False

    def test_followed_power_overrules_a_lower_limit(self) -> None:
        m = PowerCurveMeasurement()
        ts = T0
        for _ in range(15 * 60 // 5):
            m.observe(ts, 5000.0, 2000.0, 90.0)
            ts += timedelta(seconds=5)
        m.observe(ts + timedelta(minutes=5), None, None, None)
        ts += timedelta(minutes=10)
        for _ in range(15 * 60 // 5):
            m.observe(ts, 3000.0, 3000.0, 90.0)   # delivered 3 kW on request
            ts += timedelta(seconds=5)
        m.observe(ts + timedelta(hours=1), None, None, None)
        assert m.fit(CHARGE, 5.0).limits[bin_of(90.0)] == pytest.approx(3.0)

    def test_round_trip(self) -> None:
        m = PowerCurveMeasurement()
        _charge_from(m, 60.0, capacity_kwh=60.0)
        n = PowerCurveMeasurement()
        n.load(m.to_dict())
        assert n.fit(CHARGE, 5.0) == m.fit(CHARGE, 5.0)


def _minutes(m: PowerCurveMeasurement, ts: datetime, steps, *, requested_w: float) -> datetime:
    """Feed 5-second ticks: (SoC %, kW, minutes) per step, the SoC in whole
    percent as some batteries report it.  *kW* is a magnitude in the
    direction of the request."""
    for soc, kw, minutes in steps:
        for _ in range(minutes * 12):
            m.observe(ts, requested_w, math.copysign(kw * 1000.0, requested_w), soc)
            ts += timedelta(seconds=5)
    return ts


# A battery asked for 3 kW whose taper begins inside the 85-90 % bin: full
# power up to 84 %, a little less at 85-86 % (still "followed" at a 3 kW
# request), then limited at 87-89 %.  It took about 15 minutes from 85 to 89 %.
_KNEE_IN_A_BIN = (
    [(soc, 2.95, 2) for soc in range(70, 85)]
    + [(85, 2.8, 3), (86, 2.8, 3), (87, 2.25, 5), (88, 1.77, 5), (89, 1.44, 5)]
)
_KNEE_CAPACITY_KWH = 11.4


class TestKneeInsideABin:
    def _measured(self) -> PowerCurveMeasurement:
        m = PowerCurveMeasurement()
        ts = _minutes(m, T0, _KNEE_IN_A_BIN, requested_w=3000.0)
        m.observe(ts + timedelta(hours=1), None, None, None)
        return m

    def test_the_taper_after_the_knee_is_learned(self) -> None:
        m = self._measured()
        assert m.minutes(CHARGE)[bin_of(87.0)]["limited"] >= MIN_LIMITED_MINUTES
        assert m.minutes(CHARGE)[bin_of(87.0)]["followed"] > 0
        curve = m.fit(CHARGE, 3.0)
        assert 1.6 <= curve.limits[bin_of(87.0)] <= 2.0
        assert all(curve.limits[i] is None for i in range(bin_of(84.0) + 1))   # rated 3 kW
        assert curve.limit_kw(82.5) == pytest.approx(3.0)

    def test_the_curve_takes_as_long_as_the_charge_did(self) -> None:
        hours = self._measured().fit(CHARGE, 3.0).hours_to_charge(85.0, 89.0, _KNEE_CAPACITY_KWH)
        assert hours * 60.0 == pytest.approx(15.0, abs=3.0)

    def test_following_at_a_higher_soc_overrules(self) -> None:
        """Delivering more at a higher SoC than the limited minutes, in as
        many minutes, still proves the device can do more there."""
        m = PowerCurveMeasurement()
        ts = _minutes(m, T0, [(86, 1.5, 15)], requested_w=3000.0)
        m.observe(ts + timedelta(minutes=5), None, None, None)
        _minutes(m, ts + timedelta(minutes=10), [(88, 2.5, 15)], requested_w=2500.0)
        m.observe(ts + timedelta(hours=1), None, None, None)
        assert m.fit(CHARGE, 3.0).limits[bin_of(86.0)] == pytest.approx(2.5)


class TestDischargeOverrule:
    def _fit(self, followed_soc: int) -> float | None:
        m = PowerCurveMeasurement()
        ts = _minutes(m, T0, [(12, 1.5, 15)], requested_w=-4000.0)
        m.observe(ts + timedelta(minutes=5), None, None, None)
        ts = _minutes(m, ts + timedelta(minutes=10), [(followed_soc, 3.0, 15)], requested_w=-3000.0)
        m.observe(ts + timedelta(hours=1), None, None, None)
        return m.fit(DISCHARGE, 4.0).limits[bin_of(12.0)]

    def test_following_at_a_lower_soc_overrules(self) -> None:
        assert self._fit(11) == pytest.approx(3.0)

    def test_following_at_the_same_soc_overrules(self) -> None:
        assert self._fit(12) == pytest.approx(3.0)

    def test_following_at_a_higher_soc_does_not(self) -> None:
        assert self._fit(13) == pytest.approx(1.5)


class TestOldModelFile:
    """Model files written before the SoC was kept: samples are [t, kW]."""

    def _old_file(self) -> dict:
        t = T0.timestamp()
        rows = [{"limited": [], "followed": []} for _ in range(N_BINS)]
        rows[bin_of(87.0)] = {
            "limited": [[t + 60 * i, kw] for i, kw in enumerate([2.25] * 4 + [1.77] * 5 + [1.44] * 5)],
            "followed": [[t + 60 * (20 + i), 2.8] for i in range(14)],
        }
        rows[bin_of(92.0)] = {"limited": [[t, 1.4], [t + 60, 1.4]], "followed": []}
        return {CHARGE: rows, DISCHARGE: [{"limited": [], "followed": []} for _ in range(N_BINS)]}

    def test_loads_and_fits_to_the_limited_mean(self) -> None:
        m = PowerCurveMeasurement()
        m.load(self._old_file())
        assert m.minutes(CHARGE)[bin_of(87.0)] == {"limited": 14, "followed": 14}
        curve = m.fit(CHARGE, 3.0)
        assert curve.limits[bin_of(87.0)] == pytest.approx((4 * 2.25 + 5 * 1.77 + 5 * 1.44) / 14, abs=1e-3)
        assert curve.limits[bin_of(92.0)] == curve.limits[bin_of(87.0)]   # carried on

    def test_old_samples_survive_a_round_trip(self) -> None:
        m = PowerCurveMeasurement()
        m.load(self._old_file())
        n = PowerCurveMeasurement()
        n.load(json.loads(json.dumps(m.to_dict())))
        assert n.fit(CHARGE, 3.0) == m.fit(CHARGE, 3.0)
        assert n.minutes(CHARGE) == m.minutes(CHARGE)

    async def test_a_battery_with_an_old_file_plans_with_the_lowered_step(self, tmp_path) -> None:
        path = tmp_path / "power_curve_bat.json"
        path.write_text(json.dumps({"bins": self._old_file()}))
        learner = PowerCurveLearner("bat", kind="battery", rated_charge_kw=3.0, rated_discharge_kw=3.0,
                                    mode="learned", model_path=path)
        sc = learner.apply(StorageConstraints(device_id="bat", capacity_kwh=11.4, max_charge_kw=3.0,
                                              max_discharge_kw=3.0))
        assert sc.charge_limit_kw(87.5) == pytest.approx(1.789, abs=1e-3)
        assert all(sc.charge_limit_kw(soc) <= 1.79 for soc in (88.0, 89.0, 95.0))
        charge = (await learner.diagnostics())["directions"][0]
        step = charge["bins"][bin_of(87.0)]
        assert step["limit_kw"] == pytest.approx(1.789, abs=1e-3)
        assert (step["limited_minutes"], step["followed_minutes"]) == (14, 14)

    def test_new_followed_samples_overrule_old_limited_ones_at_the_bin_centre(self) -> None:
        m = PowerCurveMeasurement()
        m.load(self._old_file())
        ts = _minutes(m, T0 + timedelta(days=1), [(88, 2.9, 14)], requested_w=3000.0)
        m.observe(ts + timedelta(hours=1), None, None, None)
        assert m.fit(CHARGE, 3.0).limits[bin_of(87.0)] == pytest.approx(2.9)


class TestCurve:
    CURVE = PowerCurve(rated_kw=5.0, limits=(None,) * 16 + (4.0, 3.0, 2.0, 1.0))

    def test_step_lines_bound_what_a_step_reaches(self) -> None:
        """An hour at the most power from each SoC: the lines are never below
        what the curve reaches (a valid bound) and close to it."""
        lines = self.CURVE.step_lines(1.0, 10.0)
        assert lines
        vals = self.CURVE.values()
        for soc in range(100):
            reach = self.CURVE._reach(vals, soc, 1.0, 10.0, 1.0, CHARGE)
            bound = min([50.0] + [a + b * soc for a, b in lines])
            assert bound >= reach - 0.55   # thinned out by at most _LINE_TOLERANCE
            assert bound <= reach + 1.5

    def test_flat_curve_has_no_lines(self) -> None:
        assert PowerCurve(rated_kw=5.0).step_lines(1.0, 10.0) == []

    def test_hours_to_charge_slow_down_at_the_top(self) -> None:
        flat = PowerCurve(rated_kw=5.0).hours_to_charge(80, 100, 10.0)
        tapered = self.CURVE.hours_to_charge(80, 100, 10.0)
        assert flat == pytest.approx(0.4)
        assert tapered > 2 * flat


class TestPlanner:
    @staticmethod
    def _charged_wh(bat: StorageConstraints, soc: float) -> list[float]:
        """Charge per hour of a plan with four very cheap hours, then dear ones."""
        n = 8
        opt = MilpHigsOptimizer(step_minutes=60)
        prob, v = opt._build_model(
            n, 1.0, [bat],
            net_load=[1.0] * 4 + [5.0] * 4, prices=[0.01] * 4 + [0.50] * 4, export_prices=[0.0] * n,
            initial_energy={"bat": bat.capacity_kwh * soc / 100.0},
            terminal_value_basis={"bat": 0.0},
        )
        prob.solve(pulp.HiGHS(msg=False))
        return [pulp.value(v["c"][("bat", t)]) or 0.0 for t in range(n)]

    def test_the_plan_charges_slower_near_full(self) -> None:
        rated = StorageConstraints(device_id="bat", capacity_kwh=10.0, max_charge_kw=5.0,
                                   max_discharge_kw=5.0)
        tapered = rated.model_copy(update={"charge_limits": [None] * 16 + [4.0, 3.0, 2.0, 1.0]})
        to_full_wh = 3000.0 / rated.charge_efficiency
        assert max(self._charged_wh(rated, 70.0)) == pytest.approx(to_full_wh, abs=1.0)  # in one hour
        charged = self._charged_wh(tapered, 70.0)
        assert sum(charged[:4]) == pytest.approx(to_full_wh, abs=1.0)   # still full by the dear hours
        assert max(charged) < to_full_wh - 100.0                        # but no longer in one hour
        curve = tapered.charge_curve()
        vals = curve.values()
        soc = 70.0
        for wh in charged[:4]:
            gain = wh * rated.charge_efficiency / 100.0   # % of 10 kWh
            reach = curve._reach(vals, soc, 1.0, 10.0, rated.charge_efficiency, CHARGE)
            assert gain <= reach + 1.0   # the hull may give a little more
            soc += gain

    def test_storage_limits_follow_the_curve(self) -> None:
        sc = StorageConstraints(device_id="bat", capacity_kwh=10.0, max_charge_kw=5.0,
                                max_discharge_kw=5.0,
                                discharge_limits=[2.0, 3.0] + [None] * 18)
        assert sc.discharge_limit_kw(2.5) == pytest.approx(2.0)
        assert sc.discharge_limit_kw(50.0) == 5.0
        assert sc.charge_limit_kw(99.0) == 5.0


class TestCar:
    CURVE = PowerCurve(rated_kw=11.0, limits=(None,) * 16 + (8.0, 6.0, 4.0, 2.0))

    def _goal(self, curve: PowerCurve | None, *, current: float = 50.0, hours: float = 12.0):
        charge_curve = [ChargeCurvePoint(80.0, 0.9), ChargeCurvePoint(100.0, 0.55)]
        if curve is not None:
            charge_curve = learned_charge_curve(charge_curve)
        return build_goal_from_parts(
            asset_id="ev", device_id="cp", capacity_kwh=60.0, max_charge_kw=11.0,
            min_charge_kw=4.14, charge_limit_soc_pct=80.0, target_soc_pct=100.0,
            target_by=T0 + timedelta(hours=hours), charge_curve=charge_curve,
            current_soc_pct=current, connected=True, now=T0, power_curve=curve,
        )

    def test_the_learned_curve_carries_the_taper_instead_of_the_efficiency(self) -> None:
        assert learned_charge_curve([ChargeCurvePoint(80.0, 0.9), ChargeCurvePoint(100.0, 0.55)]) \
            == [ChargeCurvePoint(100.0, 0.9)]
        goal = self._goal(self.CURVE)
        assert goal.phase2_required_kwh == pytest.approx(12.0 / 0.9, rel=1e-3)
        assert goal.phase2_duration_h == pytest.approx(
            self.CURVE.hours_to_charge(80, 100, 60.0, efficiency=0.9, cap_kw=11.0))
        assert goal.phase2_power_kw < 11.0
        assert goal.phase2_power_kw == pytest.approx(goal.phase2_required_kwh / goal.phase2_duration_h)

    def test_without_a_learned_curve_nothing_changes(self) -> None:
        goal = self._goal(None)
        assert goal.phase2_power_kw == 11.0
        assert goal.phase2_duration_h == pytest.approx(goal.phase2_required_kwh / 11.0)

    def test_a_deadline_the_taper_cannot_make_is_infeasible(self) -> None:
        # 80 → 100 % at 11 kW: 1.2 h; on the curve: much longer.
        assert not self._goal(None, current=80.0, hours=2.5).infeasible
        assert self._goal(self.CURVE, current=80.0, hours=2.5).infeasible

    async def test_the_plan_caps_the_car_at_its_curve(self) -> None:
        """A car that charges to 100 % in its flexible phase: each slot at
        most what the curve gives at the SoC it has by then."""
        goal = build_goal_from_parts(
            asset_id="ev", device_id="cp", capacity_kwh=40.0, max_charge_kw=11.0,
            min_charge_kw=1.4, charge_limit_soc_pct=100.0, target_soc_pct=100.0,
            target_by=T0 + timedelta(hours=8), charge_curve=[ChargeCurvePoint(100.0, 1.0)],
            current_soc_pct=70.0, connected=True, now=T0, power_curve=self.CURVE,
        )
        n = 8
        opt = MilpHigsOptimizer(step_minutes=60)
        stamps = [T0 + timedelta(hours=h) for h in range(n)]
        prob, v = opt._build_model(
            n, 1.0, [], net_load=[0.5] * n, prices=[0.30] * n, export_prices=[0.0] * n,
            initial_energy={}, ev_goals=[goal], timestamps=stamps, slot_starts=stamps,
        )
        assert pulp.LpStatus[prob.solve(pulp.HiGHS(msg=False))] == "Optimal"
        vals = self.CURVE.values()
        soc = 70.0
        total = 0.0
        for t in range(n):
            wh = pulp.value(v["ev"][("ev", t)]) or 0.0
            reach = self.CURVE._reach(vals, soc, 1.0, 40.0, 1.0, CHARGE)
            assert wh / 400.0 <= reach + 1.0
            soc += wh / 400.0
            total += wh
        assert total == pytest.approx(12000.0, abs=50.0)   # still reaches 100 %
        assert max(pulp.value(v["ev"][("ev", t)]) or 0.0 for t in range(n)) < 11000.0


class TestLearner:
    def _learner(self, tmp_path, mode: str) -> PowerCurveLearner:
        return PowerCurveLearner("bat", kind="battery", rated_charge_kw=5.0, rated_discharge_kw=5.0,
                                 mode=mode, model_path=tmp_path / "power_curve_bat.json")

    def _feed(self, learner: PowerCurveLearner) -> None:
        ts = T0
        soc = 60.0
        while soc < 99.0:
            kw = _taper_kw(soc)
            learner.observe(ts, 6000.0, kw * 1000.0, soc)
            soc += kw * 5 / 3600.0 / 60.0 * 100.0
            ts += timedelta(seconds=5)
        learner.observe(ts + timedelta(hours=1), None, None, None)
        learner.observe(ts + timedelta(hours=2), None, None, None)  # saves and refits

    def test_learned_curve_is_used_only_when_set_to_learned(self, tmp_path) -> None:
        sc = StorageConstraints(device_id="bat", capacity_kwh=10.0, max_charge_kw=5.0,
                                max_discharge_kw=5.0)
        configured = self._learner(tmp_path, "configured")
        self._feed(configured)
        assert configured.learned and not configured.in_use
        assert configured.apply(sc) is sc

        learned = self._learner(tmp_path, "learned")   # reads the samples saved above
        assert learned.in_use
        planned = learned.apply(sc)
        assert planned.charge_limit_kw(95.0) < 2.5
        assert planned.discharge_limits == []

    async def test_diagnostics(self, tmp_path) -> None:
        learner = self._learner(tmp_path, "learned")
        assert (await learner.diagnostics())["status"] == "no_model"
        self._feed(learner)
        diag = await learner.diagnostics()
        assert diag["kind"] == "power_curve" and diag["category"] == "power"
        assert diag["status"] == "learned"
        charge = next(d for d in diag["directions"] if d["direction"] == "charge")
        assert len(charge["bins"]) == N_BINS
        assert charge["bins"][-1]["learned"] and charge["bins"][-1]["limited_minutes"] > 0

    def test_a_car_curve_is_capped_by_its_charger(self) -> None:
        learner = PowerCurveLearner("ev", kind="vehicle", rated_charge_kw=11.0, mode="learned")
        ts = T0
        for _ in range(30 * 60 // 5):
            learner.observe(ts, 11000.0, 4000.0, 92.0)
            ts += timedelta(seconds=5)
        learner.observe(ts + timedelta(hours=1), None, None, None)
        learner.observe(ts + timedelta(hours=2), None, None, None)
        curve = learner.vehicle_curve(7.4)
        assert curve is not None
        assert curve.limit_kw(50.0) == pytest.approx(7.4)
        assert curve.limit_kw(92.5) == pytest.approx(4.0)
        assert learner.vehicle_curve(3.7) is None   # the charger is the limit anyway


# ---------------------------------------------------------------------------
# A car's own limit: learned at a full request (task: 10.4 kW, not 11 or 22)
# ---------------------------------------------------------------------------


def _car_charge(
    learner: PowerCurveLearner, soc: float, until: float, *, kw_at, request_w: float = 11000.0,
    full: bool = True, capacity_kwh: float = 77.0, tick_s: float = 5.0, start: datetime = T0,
    noise=None,
) -> datetime:
    """Feed ticks of a car charging from *soc* to *until* at ``kw_at(soc)``,
    asked for *request_w*."""
    ts = start
    i = 0
    while soc < until:
        kw = kw_at(soc)
        if noise is not None:
            kw *= 1.0 + noise[i % len(noise)]
        learner.observe(ts, request_w, kw * 1000.0, soc, full_request=full)
        soc += kw * tick_s / 3600.0 / capacity_kwh * 100.0
        ts += timedelta(seconds=tick_s)
        i += 1
    return ts


def _close(learner: PowerCurveLearner, ts: datetime) -> None:
    learner.observe(ts + timedelta(hours=1), None, None, None)
    learner.observe(ts + timedelta(hours=2), None, None, None)   # saves and refits


def _car(mode: str = "learned", rated: float = 11.0) -> PowerCurveLearner:
    return PowerCurveLearner("ev", kind="vehicle", rated_charge_kw=rated, mode=mode, stop_w=300.0)


class TestCarFullRequest:
    def test_a_car_that_takes_a_little_less_at_a_full_request_is_limited(self) -> None:
        learner = _car()
        ts = _car_charge(learner, 20.0, 80.0, kw_at=lambda _soc: 10.4)
        _close(learner, ts)
        minutes = learner._measurement.minutes(CHARGE)
        assert all(minutes[i]["limited"] > 0 and minutes[i]["followed"] == 0
                   for i in range(bin_of(21.0), bin_of(79.0) + 1))
        curve = learner.curve(CHARGE)
        assert curve.limit_kw(50.0) == pytest.approx(10.4)
        assert curve.limited
        assert learner.learned and learner.in_use
        used = learner.vehicle_curve(11.0)
        assert used is not None and used.limit_kw(50.0) == pytest.approx(10.4)

    def test_a_car_three_percent_short_is_limited(self) -> None:
        learner = _car()
        _close(learner, _car_charge(learner, 20.0, 80.0, kw_at=lambda _soc: 10.65))
        assert learner.curve(CHARGE).limit_kw(50.0) == pytest.approx(10.65)

    def test_the_rule_against_the_history_of_a_real_charge(self) -> None:
        """10.3-10.5 kW at a 16 A request (230 V, 3 phases = 11.04 kW) is
        limited everywhere."""
        from nornwatt.core.learning.power_curve import is_limited
        for kw in (10.3, 10.4, 10.5, 10.65):
            assert is_limited(11040.0, kw * 1000.0, full=True)
            assert is_limited(11000.0, kw * 1000.0, full=True)
            assert not is_limited(11000.0, kw * 1000.0)   # the coarse rule misses it

    def test_following_with_meter_noise_is_not_limited(self) -> None:
        learner = _car(mode="configured")
        noise = [0.01, -0.01, 0.005, -0.005, 0.0]
        _close(learner, _car_charge(learner, 20.0, 80.0, kw_at=lambda _soc: 11.0, noise=noise))
        minutes = learner._measurement.minutes(CHARGE)
        assert sum(m["limited"] for m in minutes) == 0
        assert sum(m["followed"] for m in minutes) > 0
        assert not learner.learned

    def test_partial_requests_on_ampere_steps_are_followed(self) -> None:
        """A partial request is rounded to whole amperes (690 W steps on 3
        phases): the car follows the step, which is no limit."""
        learner = _car()
        ts = T0
        for request_w in (5000.0, 7500.0, 9000.0, 10500.0):
            step_w = round(request_w / 690.0) * 690.0
            ts = _car_charge(learner, 30.0, 34.0, kw_at=lambda _soc, w=step_w: w / 1000.0,
                             request_w=request_w, full=False, start=ts)
            ts += timedelta(seconds=5)
        _close(learner, ts)
        assert sum(m["limited"] for m in learner._measurement.minutes(CHARGE)) == 0
        assert not learner.learned

    def test_following_a_charger_with_a_lower_limit_does_not_lower_the_curve(self) -> None:
        """At a 7.4 kW charger the request is the charger's limit (no full
        request for the car), and the car follows it at 7.3 kW."""
        learner = _car()
        _close(learner, _car_charge(learner, 20.0, 80.0, kw_at=lambda _soc: 7.3,
                                    request_w=7400.0, full=False))
        minutes = learner._measurement.minutes(CHARGE)
        assert sum(m["limited"] for m in minutes) == 0
        assert learner.curve(CHARGE).limit_kw(50.0) == pytest.approx(11.0)
        assert learner.vehicle_curve(7.4) is None

    def test_a_flat_limit_with_a_taper_above_90_is_monotone(self) -> None:
        learner = _car()
        _close(learner, _car_charge(
            learner, 10.0, 99.5,
            kw_at=lambda soc: 10.4 if soc <= 90.0 else 10.4 - 6.0 * (soc - 90.0) / 10.0,
            capacity_kwh=200.0,
        ))
        curve = learner.curve(CHARGE)
        vals = [curve.limit_kw(x) for x in range(10, 101)]
        assert all(b <= a + 1e-9 for a, b in itertools.pairwise(vals[40:]))   # from 50 %
        assert curve.limit_kw(50.0) == pytest.approx(10.4)
        assert curve.limit_kw(97.5) < 9.0

    def test_a_charge_like_the_one_to_100_percent(self) -> None:
        """10.4 kW flat up to 99 %, then the car stops by itself within a
        minute: the bins 90-100 % learn 10.4 kW, the stop is no taper."""
        learner = _car()
        ts = _car_charge(learner, 64.0, 99.0, kw_at=lambda _soc: 10.4)
        # The stop: a ramp down over the next minute boundary, then nothing.
        while ts.second != 40:
            learner.observe(ts, 11000.0, 10400.0, 99.0, full_request=True)
            ts += timedelta(seconds=5)
        for kw in (9.0, 7.0, 5.0, 3.0, 1.5, 0.8, 0.5, 0.2, 0.1, 0.0, 0.0, 0.0):
            learner.observe(ts, 11000.0, kw * 1000.0, 99.0, full_request=True)
            ts += timedelta(seconds=5)
        for _ in range(60):
            learner.observe(ts, 11000.0, 0.0, 99.0, full_request=True)
            ts += timedelta(seconds=5)
        _close(learner, ts)
        curve = learner.curve(CHARGE)
        for soc in (92.5, 97.5):
            assert curve.limits[bin_of(soc)] == pytest.approx(10.4)
        kws = [s[1] for s in learner._measurement.bins[CHARGE][bin_of(99.0)].limited]
        assert kws and min(kws) == pytest.approx(10.4)

    def test_the_stop_minute_of_a_battery_is_kept(self) -> None:
        """Batteries: unchanged; the minute they stop in still counts."""
        m = PowerCurveMeasurement(stop_w=50.0)
        ts = T0
        for _ in range(30):
            m.observe(ts, 3000.0, 1000.0, 95.0)
            ts += timedelta(seconds=5)
        before = m.minutes(CHARGE)[bin_of(95.0)]["limited"]
        m.observe(ts, 3000.0, 0.0, 95.0)
        assert m.minutes(CHARGE)[bin_of(95.0)]["limited"] == before + 1


class TestCarReference:
    def _devices(self, *, car_kw: float | None, chargers: tuple[float, ...] = (11.0, 7.4)):
        from nornwatt.core.device_model import DeviceCategory, DeviceSpec
        devices = {
            f"cp{i}": DeviceSpec(id=f"cp{i}", category=DeviceCategory.CHARGER,
                                 type="x", params={"max_power_kw": kw})
            for i, kw in enumerate(chargers)
        }
        params = {"capacity_kwh": 77.0}
        if car_kw is not None:
            params["max_charge_kw"] = car_kw
        devices["car"] = DeviceSpec(id="car", category=DeviceCategory.VEHICLE, type="vehicle",
                                     params=params)
        return devices

    def test_the_reference_is_the_cars_limit(self) -> None:
        from nornwatt.plugins.learned.power_curve import build_power_curve_learners
        learner = build_power_curve_learners([], self._devices(car_kw=11.0), None)["car"]
        assert learner.rated[CHARGE] == 11.0
        assert learner.reference_source == "car"

    def test_a_car_without_its_limit_never_gets_22_kw(self) -> None:
        from nornwatt.plugins.learned.power_curve import build_power_curve_learners
        learner = build_power_curve_learners([], self._devices(car_kw=None), None)["car"]
        assert learner.rated[CHARGE] == 11.0   # the highest charger
        assert learner.reference_source == "charger"
        assert "car" not in build_power_curve_learners([], self._devices(car_kw=None, chargers=()),
                                                       None)

    async def test_diagnostics_report_no_rated_power_as_learned(self) -> None:
        learner = _car()
        diag = await learner.diagnostics()
        charge = diag["directions"][0]
        assert charge["reference_kw"] == 11.0 and not charge["learned_any"]
        assert all(b["limit_kw"] is None and not b["learned"] for b in charge["bins"])
        _close(learner, _car_charge(learner, 20.0, 80.0, kw_at=lambda _soc: 10.4))
        charge = (await learner.diagnostics())["directions"][0]
        assert charge["learned_any"]
        assert charge["bins"][bin_of(50.0)]["limit_kw"] == pytest.approx(10.4)
        assert charge["bins"][bin_of(2.0)]["limit_kw"] is None


class TestCarPlan:
    """With a learned flat 10.4 kW: the plan uses min(charger, curve)."""

    FLAT = PowerCurve(rated_kw=11.0, limits=(10.4,) * N_BINS, any_limit=True)

    def _goal(self, max_kw: float, curve: PowerCurve | None, current: float = 30.0,
              limit: float = 100.0):
        return build_goal_from_parts(
            asset_id="ev", device_id="cp", capacity_kwh=77.0, max_charge_kw=max_kw,
            min_charge_kw=1.4, charge_limit_soc_pct=limit, target_soc_pct=100.0,
            target_by=T0 + timedelta(hours=10), charge_curve=[ChargeCurvePoint(100.0, 1.0)],
            current_soc_pct=current, connected=True, now=T0, power_curve=curve,
        )

    def _max_slot_wh(self, goal) -> float:
        n = 10
        opt = MilpHigsOptimizer(step_minutes=60)
        stamps = [T0 + timedelta(hours=h) for h in range(n)]
        prob, v = opt._build_model(
            n, 1.0, [], net_load=[0.5] * n, prices=[0.30] * n, export_prices=[0.0] * n,
            initial_energy={}, ev_goals=[goal], timestamps=stamps, slot_starts=stamps,
        )
        assert pulp.LpStatus[prob.solve(pulp.HiGHS(msg=False))] == "Optimal"
        return max(pulp.value(v["ev"][("ev", t)]) or 0.0 for t in range(n))

    def test_a_flat_learned_limit_shapes_the_plan(self) -> None:
        assert self.FLAT.step_lines(1.0, 77.0)   # non-empty: the plan is capped
        # Without any_limit (a battery) a flat limit at 96 % is no taper.
        assert not PowerCurve(rated_kw=11.0, limits=(10.55,) * N_BINS).step_lines(1.0, 77.0)
        assert PowerCurve(rated_kw=11.0, limits=(10.55,) * N_BINS, any_limit=True).step_lines(
            1.0, 77.0)
        goal = self._goal(11.0, self.FLAT, current=40.0)
        assert goal.charge_limit_kw(50.0) == pytest.approx(10.4)
        assert self._max_slot_wh(goal) <= 10400.0 + 100.0

    def test_top_off_takes_as_long_as_at_10_4_kw(self) -> None:
        goal = self._goal(11.0, self.FLAT, current=80.0, limit=90.0)
        assert goal.phase2_duration_h == pytest.approx(0.1 * 77.0 / 10.4, rel=0.02)
        assert self._goal(11.0, None, current=80.0, limit=90.0).phase2_duration_h \
            == pytest.approx(0.1 * 77.0 / 11.0, rel=0.02)

    def test_at_a_lower_charger_the_charger_limits(self) -> None:
        from nornwatt.plugins.learned.power_curve import PowerCurveLearner as L
        learner = L("ev", kind="vehicle", rated_charge_kw=11.0, mode="learned", stop_w=300.0)
        _close(learner, _car_charge(learner, 20.0, 80.0, kw_at=lambda _soc: 10.4))
        assert learner.vehicle_curve(7.4) is None   # the charger's 7.4 kW applies
        goal = self._goal(7.4, learner.vehicle_curve(7.4), current=40.0)
        assert goal.charge_limit_kw(50.0) == pytest.approx(7.4)
        assert self._max_slot_wh(goal) == pytest.approx(7400.0, abs=50.0)


class TestFullRequest:
    """``Application._full_car_request``: the charger is sent the most the
    car may take there, and the charger is not the bottleneck."""

    def _app(self, charger_kw: float, car_kw: float | None):
        from types import SimpleNamespace

        from nornwatt.core.device_model import DeviceCategory, DeviceSpec
        params = {"max_charge_kw": car_kw} if car_kw else {}
        return SimpleNamespace(_fleet=SimpleNamespace(
            chargers={"cp": DeviceSpec(id="cp", category=DeviceCategory.CHARGER, type="x",
                                       params={"max_power_kw": charger_kw})},
            vehicles={"car": DeviceSpec(id="car", category=DeviceCategory.VEHICLE, type="x",
                                        params=params)},
        ))

    def _full(self, charger_kw: float, car_kw: float | None, setpoint_w: float | None,
              reference_kw: float = 11.0) -> bool:
        from nornwatt.server import Application
        return Application._full_car_request(
            self._app(charger_kw, car_kw), "cp", "car", setpoint_w, _car(rated=reference_kw))

    def test_full_request(self) -> None:
        assert self._full(11.0, 11.0, 11000.0)
        assert self._full(22.0, 11.0, 11000.0)       # the car's limit is the most
        assert not self._full(11.0, 11.0, 10400.0)   # a partial step
        assert not self._full(11.0, 11.0, None)

    def test_a_charger_below_the_car_is_the_bottleneck(self) -> None:
        assert not self._full(7.4, 11.0, 7400.0)

    def test_a_car_without_its_limit_at_the_highest_charger(self) -> None:
        assert self._full(11.0, None, 11000.0, reference_kw=11.0)
        assert not self._full(7.4, None, 7400.0, reference_kw=11.0)
