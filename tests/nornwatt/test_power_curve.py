"""Learned power curve of batteries and cars (#203)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pulp
import pytest

from nornwatt.assets.ev import (
    ChargeCurvePoint,
    build_goal_from_parts,
    learned_charge_curve,
)
from nornwatt.core.models import StorageConstraints
from nornwatt.core.power_curve import (
    CHARGE,
    DISCHARGE,
    N_BINS,
    PowerCurve,
    PowerCurveMeasurement,
    bin_of,
)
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
        learner = PowerCurveLearner("ev", kind="vehicle", rated_charge_kw=22.0, mode="learned")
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
