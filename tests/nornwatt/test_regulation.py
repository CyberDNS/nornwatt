"""What a battery leaves at the meter while regulating: measured on the real
house (core/learning/regulation, plugins/learned/regulation) and left by the
uncontrolled battery too (core/savings)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.learning.regulation import (
    CHARGE,
    DISCHARGE,
    MIN_HOURS,
    RegulationError,
    RegulationMeasurement,
)
from nornwatt.core.models import Behaviour, StorageConstraints
from nornwatt.core.savings import LiveSample, SavingsSlot, SavingsTracker
from nornwatt.core.savings.rebuild import HistoryBucket, rebuild_slots
from nornwatt.plugins.learned.regulation import RegulationLearner, regulating_direction

T0 = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
BAT = StorageConstraints(
    device_id="bat", capacity_kwh=10.0, max_charge_kw=4.0, max_discharge_kw=4.0,
    charge_efficiency=1.0, discharge_efficiency=1.0, min_soc_pct=10.0,
)


def _observe(m: RegulationMeasurement, readings: list[float], direction: str = DISCHARGE,
             start: datetime = T0, step_s: float = 5.0) -> datetime:
    ts = start
    for w in readings:
        m.observe(ts, direction, w)
        ts += timedelta(seconds=step_s)
    return ts


class TestMeasurement:
    def test_nothing_until_a_direction_has_enough_time(self) -> None:
        m = RegulationMeasurement()
        _observe(m, [30.0] * 100)
        assert m.estimate() is None

    def test_import_and_export_are_kept_apart(self) -> None:
        m = RegulationMeasurement()
        ticks = int(MIN_HOURS * 3600 / 5) + 2
        _observe(m, [60.0, -20.0] * (ticks // 2 + 1))
        est = m.estimate()
        assert est is not None
        assert est.discharge_import_w == pytest.approx(30.0, abs=0.5)
        assert est.discharge_export_w == pytest.approx(10.0, abs=0.5)
        assert est.charge_import_w == est.charge_export_w == 0.0

    def test_the_step_into_regulating_and_gaps_do_not_count(self) -> None:
        m = RegulationMeasurement()
        m.observe(T0, DISCHARGE, 500.0)                       # first tick: no stretch yet
        m.observe(T0 + timedelta(seconds=5), None, 500.0)     # not regulating
        m.observe(T0 + timedelta(seconds=10), DISCHARGE, 500.0)
        m.observe(T0 + timedelta(minutes=10), DISCHARGE, 500.0)  # after a gap
        m.observe(T0 + timedelta(minutes=10, seconds=5), CHARGE, 500.0)  # other direction
        assert m.hours(DISCHARGE) == 0.0 and m.hours(CHARGE) == 0.0

    def test_survives_a_restart(self, tmp_path) -> None:
        path = tmp_path / "regulation_bat.json"
        learner = RegulationLearner(BAT, model_path=path)
        ts = T0
        for _ in range(int(MIN_HOURS * 3600 / 5) + 2):
            learner.observe(ts, DISCHARGE, 40.0)
            ts += timedelta(seconds=5)
        learner._save()
        again = RegulationLearner(BAT, model_path=path)
        assert again.estimate == RegulationError(discharge_import_w=40.0)
        assert again.apply(BAT).regulation.discharge_import_w == 40.0
        assert RegulationLearner(BAT).apply(BAT) is BAT       # nothing measured: unchanged


class TestRegulatingDirection:
    def _dir(self, setpoint_w, behaviour, planned_w=None, soc=50.0, others=()):
        return regulating_direction(BAT, setpoint_w, behaviour, planned_w, soc, list(others))

    def test_load_following_discharge_and_surplus_charging_count(self) -> None:
        assert self._dir(-250.0, Behaviour.SELF_CONSUMPTION, -400.0) == DISCHARGE
        assert self._dir(800.0, Behaviour.ABSORB_SURPLUS) == CHARGE

    def test_forced_power_idle_and_shared_meter_do_not(self) -> None:
        assert self._dir(-250.0, Behaviour.DISCHARGE, -400.0) is None
        assert self._dir(1500.0, Behaviour.CHARGE, 1500.0) is None
        assert self._dir(0.0, Behaviour.ABSORB_SURPLUS) is None
        assert self._dir(-250.0, Behaviour.SELF_CONSUMPTION, -400.0, others=[-300.0]) is None
        assert self._dir(-250.0, Behaviour.SELF_CONSUMPTION, -400.0, others=[None]) is None

    def test_a_battery_at_a_limit_does_not(self) -> None:
        # At the plan's follow cap (1.25 × 233 W), at full power, empty, full.
        assert self._dir(-291.8, Behaviour.SELF_CONSUMPTION, -233.4) is None
        assert self._dir(-4000.0, Behaviour.SELF_CONSUMPTION, -4000.0) is None
        assert self._dir(-250.0, Behaviour.SELF_CONSUMPTION, -400.0, soc=10.0) is None
        assert self._dir(4000.0, Behaviour.ABSORB_SURPLUS) is None
        assert self._dir(800.0, Behaviour.ABSORB_SURPLUS, soc=100.0) is None


def _sample(minutes: float, site_kw: float, *, storage_kw: float = 0.0, stored: float = 5.0,
            pv_kw: float | None = None) -> LiveSample:
    return LiveSample(
        timestamp=T0 + timedelta(minutes=minutes), site_net_kw=site_kw,
        storage_kw={"bat": storage_kw}, stored_kwh={"bat": stored}, ev={}, secondary=[],
        import_price=0.50, export_price=0.08, cost_basis={"bat": 0.20}, pv_kw=pv_kw,
    )


def _hour(tracker: SavingsTracker, samples: list[LiveSample]) -> SavingsSlot:
    slots: list[SavingsSlot] = []
    for s in samples:
        slots += tracker.tick(s)
    return slots[0]


def _with(**regulation: float) -> StorageConstraints:
    return BAT.model_copy(update={"regulation": RegulationError(**regulation)})


# The real battery covers a 1 kW load but leaves 40 W at the meter.
REAL = tuple(_sample(m, 0.04, storage_kw=-0.96, stored=5.0 - 0.96 * m / 60) for m in range(62))


class TestUncontrolledHouse:

    def test_a_perfect_uncontrolled_battery_makes_the_real_one_look_worse(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.neutral = False      # the plain difference, not when it is booked
        slot = _hour(tracker, list(REAL))
        assert slot.uncontrolled_bill == pytest.approx(0.0, abs=1e-9)
        assert slot.saving == pytest.approx(-0.04 * (0.50 - 0.20), abs=1e-6)

    def test_leaving_the_same_at_the_meter_saves_nothing(self) -> None:
        slot = _hour(SavingsTracker([_with(discharge_import_w=40.0)], step_minutes=60), list(REAL))
        assert slot.uncontrolled_battery_kwh == pytest.approx(-0.96)
        assert slot.uncontrolled_bill == pytest.approx(0.04 * 0.50)
        assert slot.saving == pytest.approx(0.0, abs=1e-6)

    def test_import_and_export_at_once_cost_the_price_difference(self) -> None:
        bat = _with(discharge_import_w=40.0, discharge_export_w=40.0)
        slot = _hour(SavingsTracker([bat], step_minutes=60), list(REAL))
        # Net nothing: the battery gives the whole load, and 40 Wh are bought
        # at 0.50 while 40 Wh are fed in at 0.08.
        assert slot.uncontrolled_battery_kwh == pytest.approx(-1.0)
        assert slot.uncontrolled_bill == pytest.approx(0.04 * (0.50 - 0.08))

    def test_a_battery_at_a_limit_leaves_only_what_it_cannot_cover(self) -> None:
        bat = _with(discharge_import_w=40.0, discharge_export_w=40.0)
        # 6 kW load: the 4 kW battery is at full power, it does not regulate.
        real = [_sample(m, 6.0) for m in range(62)]
        slot = _hour(SavingsTracker([bat], step_minutes=60), real)
        assert slot.uncontrolled_battery_kwh == pytest.approx(-4.0)
        assert slot.uncontrolled_bill == pytest.approx(2.0 * 0.50)

    def test_storing_surplus_leaves_some_of_it(self) -> None:
        bat = _with(charge_export_w=50.0)
        real = [_sample(m, -1.0, pv_kw=2.0) for m in range(62)]   # 1 kW surplus exported
        slot = _hour(SavingsTracker([bat], step_minutes=60), real)
        assert slot.uncontrolled_battery_kwh == pytest.approx(0.95)
        assert slot.uncontrolled_bill == pytest.approx(-0.05 * 0.08)

    def test_a_planned_saving_regulates_perfectly_in_both_houses(self) -> None:
        tracker = SavingsTracker([_with(discharge_import_w=40.0)], step_minutes=60)
        tracker.tick(_sample(0, 1.0))
        steps = [_sample(60, 0.0, storage_kw=-1.0, stored=4.0)]
        (slot,) = tracker.forecast(T0, steps)
        assert slot.uncontrolled_battery_kwh == pytest.approx(-1.0)
        assert slot.saving == pytest.approx(0.0, abs=1e-6)

    def test_recomputed_slots_count_the_net_only(self) -> None:
        bat = _with(discharge_import_w=40.0, discharge_export_w=10.0)
        tracker = SavingsTracker([bat], step_minutes=60)
        buckets = [
            HistoryBucket(
                start=T0 + timedelta(minutes=5 * i), site_net_kw=0.03,
                storage_kw={"bat": -0.97}, stored_kwh={"bat": 5.0 - 0.97 * i / 12},
                ev_kw={}, secondary=[], import_price=0.50, export_price=0.08,
                cost_basis={"bat": 0.20},
            )
            for i in range(13)
        ]
        slot = rebuild_slots(tracker, buckets, [], timedelta(minutes=5), {})[0]
        assert slot.uncontrolled_bill == pytest.approx(0.03 * 0.50, rel=1e-3)
        # 30 W net, as in the real house's means; nothing for the 10 W that
        # were bought and fed in at the same time.
        assert slot.uncontrolled_bill == pytest.approx(slot.real_bill)
        assert slot.uncontrolled_battery_kwh == pytest.approx(slot.real_battery_kwh)
        assert tracker.regulation_error == "full"
