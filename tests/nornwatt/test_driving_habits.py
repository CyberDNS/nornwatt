"""Driving habits of a car: the model (core/ev/driving_habits), the learner
(plugins/learned/habits) and what the plan and the control loop make of it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from nornwatt.assets.ev import EvChargingAsset, build_goal_from_parts
from nornwatt.core.ev.driving_habits import (
    DayRecord,
    HabitsFit,
    daily_use,
    fit_habits,
    intervals_from_states,
    later_charging_price,
    merge_intervals,
    presence_days,
    quantile,
)
from nornwatt.core.models import (
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.learned.exclude import parse_exclude
from nornwatt.plugins.learned.habits import HabitsLearner
from nornwatt.plugins.milp_highs import MilpHigsOptimizer

TZ = ZoneInfo("Europe/Berlin")
MONDAY = date(2026, 11, 2)


def _hours(day: date) -> list[datetime]:
    start = datetime.combine(day, time(0), TZ)
    return [(start + timedelta(hours=h)).astimezone(UTC) for h in range(24)]


def _soc_days(uses_pct: list[float], first: date = MONDAY, start_soc: float = 80.0) -> dict[datetime, float]:
    """A car that drives *uses_pct[i]* between 08:00 and 09:00 of day i and
    charges back to *start_soc* between 22:00 and 23:00."""
    out = {}
    for i, use in enumerate(uses_pct):
        for h, ts in enumerate(_hours(first + timedelta(days=i))):
            if h < 9:
                soc = start_soc
            elif h < 23:
                soc = start_soc - use
            else:
                soc = start_soc
            out[ts] = soc
    return out


# ── daily use ────────────────────────────────────────────────────────────────


def test_daily_use_is_the_sum_of_drops_and_ignores_charging() -> None:
    soc = _soc_days([10, 20, 0])
    days = daily_use(soc, 50.0, TZ, today=MONDAY + timedelta(days=3))
    assert [days[MONDAY + timedelta(days=i)].kwh for i in range(3)] == [5.0, 10.0, 0.0]
    assert all(r.source == "soc" for r in days.values())


def test_daily_use_skips_today_and_incomplete_days() -> None:
    soc = _soc_days([10, 10])
    for h in range(4, 9):
        del soc[_hours(MONDAY)[h]]
    days = daily_use(soc, 50.0, TZ, today=MONDAY + timedelta(days=1))
    assert MONDAY not in days                       # 20 hours only… and 4 missing
    assert MONDAY + timedelta(days=1) not in days   # today


def test_a_reading_flipping_between_two_values_is_not_driving() -> None:
    soc = {ts: (50.0 if h % 2 else 51.0) for h, ts in enumerate(_hours(MONDAY))}
    days = daily_use(soc, 77.0, TZ, today=MONDAY + timedelta(days=1))
    assert days[MONDAY].kwh == 0.0


def test_slow_drain_counts_once_it_passes_the_deadband() -> None:
    soc = {ts: 60.0 - 0.1 * h for h, ts in enumerate(_hours(MONDAY))}  # -2.3 % over the day
    days = daily_use(soc, 100.0, TZ, today=MONDAY + timedelta(days=1))
    assert days[MONDAY].kwh == pytest.approx(1.5, abs=0.11)


def test_odometer_gives_the_kilometres_of_each_day() -> None:
    soc = _soc_days([10, 10])
    odo = {}
    for i in range(2):
        for h, ts in enumerate(_hours(MONDAY + timedelta(days=i))):
            odo[ts] = 1000.0 + 40 * i + (40 if h >= 9 else 0)
    days = daily_use(soc, 50.0, TZ, today=MONDAY + timedelta(days=2), odometer_hourly=odo)
    assert days[MONDAY + timedelta(days=1)].km == 40.0
    assert days[MONDAY].km is None  # no day before it


# ── presence ─────────────────────────────────────────────────────────────────


def _at(day: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(day, time(hh, mm), TZ).astimezone(UTC)


def test_presence_finds_departure_arrival_and_evening_plug_in() -> None:
    home = [(_at(MONDAY, 0), _at(MONDAY + timedelta(days=1), 7, 30)),
            (_at(MONDAY + timedelta(days=1), 18, 10), _at(MONDAY + timedelta(days=3), 0))]
    plugged = [(_at(MONDAY + timedelta(days=1), 18, 20), _at(MONDAY + timedelta(days=2), 7, 0))]
    days = presence_days(home, plugged, (_at(MONDAY, 0), _at(MONDAY + timedelta(days=3), 0)),
                         TZ, today=MONDAY + timedelta(days=3))
    tuesday = MONDAY + timedelta(days=1)
    assert days[tuesday] == (7 * 60 + 30, 18 * 60 + 10, True)
    # The first (partial) observed day is left out.
    assert MONDAY not in days
    assert days[MONDAY + timedelta(days=2)] == (None, None, False)


def test_short_gaps_are_one_stay_and_states_become_intervals() -> None:
    a, b = _at(MONDAY, 10), _at(MONDAY, 12)
    assert merge_intervals([(a, b), (b + timedelta(minutes=5), b + timedelta(hours=1))]) == [
        (a, b + timedelta(hours=1))]
    changes = [(a, True), (b, False), (b + timedelta(hours=1), True), (b + timedelta(hours=2), None)]
    assert intervals_from_states(changes, b + timedelta(hours=5)) == [
        (a, b), (b + timedelta(hours=1), b + timedelta(hours=2))]


# ── the model ────────────────────────────────────────────────────────────────


def _records(kwh_by_offset: dict[int, float | None], **kw) -> dict[date, DayRecord]:
    return {MONDAY + timedelta(days=i): DayRecord(day=MONDAY + timedelta(days=i), kwh=v,
                                                  source="soc" if v is not None else None, **kw)
            for i, v in kwh_by_offset.items()}


NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def test_weekdays_with_enough_days_stand_on_their_own() -> None:
    # Four weeks: 10 kWh on workdays, 2 kWh on Saturday, 30 kWh on Sunday.
    kwh = {i: (10.0 if i % 7 < 5 else 2.0 if i % 7 == 5 else 30.0) for i in range(28)}
    habits = fit_habits(_records(kwh), TZ, NOW, HabitsFit(min_days=14))
    assert habits is not None and habits.confident and habits.days == 28
    assert habits.weekdays[1].p80_kwh == 10.0 and not habits.weekdays[1].pooled
    assert habits.weekdays[6].mean_kwh == 2.0
    assert habits.weekdays[7].mean_kwh == 30.0
    assert habits.mae_kwh == 0.0
    assert habits.need_kwh(date(2026, 12, 6)) == 30.0  # a Sunday


def test_a_weekday_with_few_days_takes_the_days_of_its_kind() -> None:
    kwh = {0: 8.0, 1: 12.0, 2: 10.0, 5: 4.0}  # Mon, Tue, Wed, Sat
    habits = fit_habits(_records(kwh), TZ, NOW, HabitsFit(min_days=14))
    assert habits is not None and not habits.confident
    assert habits.weekdays[4].pooled and habits.weekdays[4].mean_kwh == 10.0  # Thu: Mon–Wed
    assert habits.weekdays[7].mean_kwh == 4.0  # Sun: the Saturday


def test_long_trips_and_excluded_periods_are_left_out() -> None:
    kwh = {i: 10.0 + (i % 3) for i in range(21)}
    kwh[9] = 90.0  # a long trip
    kwh[15] = 50.0  # in an excluded holiday
    holiday = (datetime.combine(MONDAY + timedelta(days=15), time(0), TZ),
               datetime.combine(MONDAY + timedelta(days=16), time(0), TZ))
    records = _records(kwh)
    habits = fit_habits(records, TZ, NOW, HabitsFit(exclude=[holiday]))
    assert habits is not None
    assert records[MONDAY + timedelta(days=9)].outlier
    assert records[MONDAY + timedelta(days=15)].excluded
    assert habits.days == 19 and habits.outliers == 1
    assert max(h.p95_kwh for h in habits.weekdays.values()) <= 12.0


def test_energy_per_km_fills_days_without_soc() -> None:
    records = _records({i: 10.0 for i in range(6)})
    for r in records.values():
        r.km = 50.0
    records[MONDAY + timedelta(days=6)] = DayRecord(day=MONDAY + timedelta(days=6), km=100.0)
    habits = fit_habits(records, TZ, NOW)
    assert habits is not None and habits.kwh_per_km == pytest.approx(0.2)
    assert records[MONDAY + timedelta(days=6)].kwh == 20.0
    assert records[MONDAY + timedelta(days=6)].source == "odometer"
    assert habits.odometer_days == 1


def test_departure_and_plug_in_share_per_weekday() -> None:
    records = _records({i: 10.0 for i in range(28)})
    for r in records.values():
        if r.weekday <= 5:
            r.departure_min, r.arrival_min, r.plugged_evening = 7 * 60, 18 * 60, True
        else:
            r.plugged_evening = r.weekday == 6
    habits = fit_habits(records, TZ, NOW)
    assert habits is not None
    assert habits.weekdays[2].departure == "07:00" and habits.weekdays[2].arrival == "18:00"
    assert habits.weekdays[2].plug_in_share == 1.0 and habits.weekdays[2].drives_share == 1.0
    assert habits.weekdays[7].departure is None and habits.weekdays[7].plug_in_share == 0.0


def test_a_weekday_with_few_observed_days_takes_the_times_of_its_kind() -> None:
    # Two weeks: two days per weekday.  Monday was never seen coming back,
    # Tuesday never leaving; the other weekdays give both their times.
    records = _records({i: 10.0 for i in range(14)})
    for r in records.values():
        if r.weekday <= 5:
            r.departure_min = None if r.weekday == 2 else 7 * 60
            r.arrival_min = None if r.weekday == 1 else 18 * 60
            r.plugged_evening = True
        else:
            r.plugged_evening = False
    habits = fit_habits(records, TZ, NOW)
    assert habits is not None
    for wd in (1, 2, 3):
        assert (habits.weekdays[wd].departure, habits.weekdays[wd].arrival) == ("07:00", "18:00")
        # Seen leaving on 8 of 10 days, but it used 10 kWh on each: it drove.
        assert habits.weekdays[wd].observed_days == 10 and habits.weekdays[wd].drives_share == 1.0
    assert habits.weekdays[6].departure is None and habits.weekdays[6].plug_in_share == 0.0


def test_a_day_it_was_not_seen_leaving_but_used_energy_counts_as_driven() -> None:
    """Live, the Banzert: at home is only known from its plug, so it was seen
    leaving on half the weekdays while it used 14–21 kWh on every one."""
    records = _records({i: (15.0 if i % 7 < 5 else 0.0) for i in range(28)})
    for i, r in enumerate(records.values()):
        r.plugged_evening = i % 2 == 0
        r.departure_min = 6 * 60 + 20 if (r.weekday <= 5 and i % 2 == 0) else None
    habits = fit_habits(records, TZ, NOW)
    assert habits is not None
    assert habits.weekdays[3].drives_share == 1.0
    assert habits.weekdays[6].drives_share == 0.0       # no energy, not seen leaving


def test_the_model_survives_a_round_trip_through_json() -> None:
    from nornwatt.core.ev.driving_habits import DrivingHabits
    habits = fit_habits(_records({i: 10.0 for i in range(14)}), TZ, NOW)
    assert habits is not None
    assert DrivingHabits.from_dict(habits.to_dict()) == habits
    rec = DayRecord(day=MONDAY, kwh=3.0, km=10.0, source="soc", departure_min=420)
    assert DayRecord.from_dict(rec.to_dict()) == rec


# ── planning figures ─────────────────────────────────────────────────────────


def _habits(kwh: float = 10.0):
    habits = fit_habits(_records({i: kwh for i in range(14)}), TZ, NOW)
    assert habits is not None
    return habits


def test_later_charging_price_is_the_cheapest_hours_of_past_days() -> None:
    slots = []
    for d in range(3):
        start = datetime(2026, 11, 20 + d, tzinfo=UTC)
        for h in range(24):
            slots.append((start + timedelta(hours=h), 1.0, 0.10 + 0.01 * h))
    assert later_charging_price(slots, UTC, hours_needed=2) == pytest.approx(0.105)
    assert later_charging_price(slots[:30], UTC, hours_needed=2) is None  # one whole day only


def test_quantile_interpolates() -> None:
    assert quantile([1, 2, 3, 4, 5], 80) == pytest.approx(4.2)
    assert quantile([], 50) == 0.0


# ── the plan ─────────────────────────────────────────────────────────────────


def _now() -> datetime:
    return datetime(2026, 12, 10, 0, 0, tzinfo=UTC)


def _goal(now: datetime, *, soc: float = 40.0, target: float = 50.0, value: float = 0.0, extra: float = 0.0):
    goal = build_goal_from_parts(
        asset_id="ev1", device_id="cp", capacity_kwh=77.0,
        max_charge_kw=11.0, min_charge_kw=4.14, charge_limit_soc_pct=90.0,
        target_soc_pct=target, target_by=now + timedelta(hours=12), charge_curve=[],
        current_soc_pct=soc, connected=True,
    )
    if extra:
        goal = replace(goal, learned_extra_kwh=extra, learned_value_eur_per_kwh=value,
                       learned_soc_pct=target + extra / 77.0 * 100.0, learned_need_kwh=30.0)
    return goal


async def _plan(now: datetime, goal, prices: list[float]):
    ctx = OptimizationContext(
        device_states={"cp": DeviceState(device_id="cp", soc_pct=goal.current_soc_pct, available=True),
                       "bat": DeviceState(device_id="bat", soc_pct=10.0)},
        # A small battery kept empty (the plan needs one).
        storage_constraints=[StorageConstraints(device_id="bat", capacity_kwh=1.0, max_charge_kw=0.1,
                                                max_discharge_kw=0.1, min_soc_pct=10.0, max_soc_pct=11.0)],
        now=now,
        forecasts={ForecastQuantity.PRICE: [ForecastPoint(timestamp=now + timedelta(hours=i), value=p)
                                            for i, p in enumerate(prices)]},
        horizon=timedelta(hours=24),
        ev_charging_goals=[goal],
    )
    plan = await MilpHigsOptimizer(step_minutes=60, precision=0.5).optimize(ctx)
    return sum(i.reserved_kwh for i in plan.intents if i.device_id == "cp"), plan


# Cheap night (0.10) then expensive (0.40): charging later is expected at 0.20.
PRICES = [0.10] * 4 + [0.40] * 20


async def test_the_plan_charges_ahead_when_now_is_cheaper_than_later() -> None:
    now = _now()
    base, _ = await _plan(now, _goal(now), PRICES)
    ahead, plan = await _plan(now, _goal(now, value=0.20, extra=10.0), PRICES)
    assert base == pytest.approx(7.7, abs=0.1)
    assert ahead == pytest.approx(17.7, abs=0.1)
    reasons = [i.reason or "" for i in plan.intents if i.device_id == "cp"]
    assert any("ahead for the next days" in r for r in reasons), reasons


async def test_the_plan_does_not_charge_ahead_when_later_is_cheaper() -> None:
    now = _now()
    ahead, _ = await _plan(now, _goal(now, value=0.05, extra=10.0), PRICES)
    assert ahead == pytest.approx(7.7, abs=0.1)


async def test_a_met_target_can_still_charge_ahead() -> None:
    now = _now()
    goal = _goal(now, soc=60.0, value=0.20, extra=5.0)
    assert goal.phase1_required_kwh == 0.0
    ahead, _ = await _plan(now, goal, PRICES)
    assert ahead == pytest.approx(5.0, abs=0.1)


# ── control and goals ────────────────────────────────────────────────────────


def test_the_stop_soc_rises_by_what_is_charged_ahead() -> None:
    now = _now()
    assert _goal(now).stop_soc_pct == 50.0
    goal = _goal(now, soc=55.0, value=0.2, extra=7.7)
    assert goal.stop_soc_pct == pytest.approx(60.0)
    assert goal.hold_soc_pct == pytest.approx(60.0)


def test_keep_met_keeps_a_goal_for_a_car_at_its_target() -> None:
    from nornwatt.assets.ev import EvWeeklyTarget
    from nornwatt.assets.loader import resolve_active_goals

    now = datetime(2026, 12, 1, 18, tzinfo=UTC)
    asset = EvChargingAsset(asset_id="ev1", device_id="cp", label="EV", capacity_kwh=77.0,
                            max_charge_kw=11.0, charge_limit_soc_pct=90.0)
    states = {"cp": DeviceState(device_id="cp", soc_pct=70.0, available=True)}
    weekly = {"ev1": {d: EvWeeklyTarget(d, True, 50.0, "06:00") for d in range(1, 8)}}
    assert resolve_active_goals([asset], states, weekly, {}, now=now) == []
    goals = resolve_active_goals([asset], states, weekly, {}, now=now, keep_met={"ev1"})
    assert len(goals) == 1 and goals[0].phase1_required_kwh == 0.0
    assert goals[0].target_soc_pct == 50.0


# ── the learner ──────────────────────────────────────────────────────────────


class _HA:
    def __init__(self, soc: dict[datetime, float], plugged: list[tuple[datetime, str]]) -> None:
        self.soc, self.plugged = soc, plugged

    async def get_statistics(self, ids, start, end=None, period="hour", types=(), units=None):
        if ids == ["sensor.soc"]:
            return {"sensor.soc": [{"start": ts, "mean": v} for ts, v in sorted(self.soc.items())
                                   if start <= ts < (end or ts + timedelta(1))]}
        return {}

    async def get_history(self, ids, start, end=None):
        return {"binary_sensor.plugged": [(ts, s) for ts, s in self.plugged if ts >= start]}


class _Storage:
    async def query_history(self, device_id, start, end, *, hourly=False):
        return []

    async def query_vehicle_sessions(self, start, end):
        return [{"vehicle_id": "ev1", "started_at": _at(MONDAY + timedelta(days=20), 18).isoformat(),
                 "ended_at": _at(MONDAY + timedelta(days=21), 7).isoformat()},
                {"vehicle_id": "other", "started_at": _at(MONDAY, 1).isoformat(), "ended_at": None}]


async def test_the_learner_fits_from_home_assistant_and_keeps_its_days(tmp_path) -> None:
    soc = _soc_days([13.0] * 28)
    plugged = []
    for i in range(18, 28):
        day = MONDAY + timedelta(days=i)
        plugged += [(_at(day, 7, 15), "off"), (_at(day, 18, 0), "on")]
    now = _at(MONDAY + timedelta(days=28), 12)
    path = tmp_path / "habits_ev1.json"

    def learner(ha) -> HabitsLearner:
        return HabitsLearner(
            "ev1", capacity_kwh=77.0, ha_client=ha, storage=_Storage(), use_in_plan=True,
            soc_binding={"entity": "sensor.soc"}, plugged_binding={"entity": "binary_sensor.plugged"},
            history_days=56, model_path=path,
        )

    lr = learner(_HA(soc, plugged))
    habits = await lr.refit(now)
    assert habits is not None and habits.days == 28 and lr.in_use
    assert habits.weekdays[3].p80_kwh == pytest.approx(10.01)
    assert habits.weekdays[3].departure == "07:15" and habits.weekdays[3].arrival == "18:00"
    diag = await lr.diagnostics()
    assert diag["kind"] == "habits" and diag["status"] == "learned" and len(diag["days"]) == 28

    # Later the recorder has forgotten the plug states: the days keep them.
    again = learner(_HA(soc, []))
    await again.refit(now + timedelta(hours=7))
    assert again.habits is not None and again.habits.weekdays[3].departure == "07:15"


def test_exclude_periods_are_read_in_local_time() -> None:
    out = parse_exclude([{"from": "2026-08-01 00:00", "to": "2026-08-15 00:00"}, {"from": "x"}], TZ,
                        strict=False)
    assert out == [(datetime(2026, 8, 1, tzinfo=TZ), datetime(2026, 8, 15, tzinfo=TZ))]


def test_summary_without_a_model() -> None:
    lr = HabitsLearner("ev1", capacity_kwh=77.0)
    assert lr.summary()["days"] == 0 and not lr.in_use


# ── plug-in forecast ─────────────────────────────────────────────────────────


def _plug_records(n_days: int = 28) -> dict[date, DayRecord]:
    """Workdays: leaves 07:00, back 18:00, 12 kWh. Plugged in when it came
    home below 60 %, not when above."""
    records = _records({i: 12.0 for i in range(n_days)})
    for i, r in enumerate(records.values()):
        r.departure_min, r.arrival_min = 7 * 60, 18 * 60
        r.evening_soc_pct = 40.0 if i % 2 else 75.0
        r.plugged_evening = r.evening_soc_pct < 60
    return records


def test_a_fuller_car_is_plugged_in_less_often() -> None:
    from nornwatt.core.ev.driving_habits import plug_in_probability
    habits = fit_habits(_plug_records(), TZ, NOW)
    assert habits is not None and habits.plug_slope < 0 and habits.plug_evenings == 28
    low, high = plug_in_probability(habits, 2, 35.0), plug_in_probability(habits, 2, 80.0)
    assert low > 0.7
    assert high < 0.3
    # Without a SoC: the weekday's (smoothed) share.
    assert plug_in_probability(habits, 2, None) == pytest.approx(0.5, abs=0.1)


def test_few_evenings_learn_no_slope() -> None:
    habits = fit_habits(_plug_records(4), TZ, NOW)
    assert habits is not None and habits.plug_slope == 0.0


def test_expected_arrival_takes_off_what_the_day_still_uses() -> None:
    from nornwatt.core.ev.driving_habits import expected_arrival, next_departure
    habits = fit_habits(_plug_records(), TZ, NOW)
    assert habits is not None
    wednesday_noon = datetime(2026, 12, 2, 12, 0, tzinfo=TZ).astimezone(UTC)
    # 60 % now, 4 kWh used since leaving: 8 of the 12 kWh still to go.
    arr = expected_arrival(habits, wednesday_noon, TZ, 60.0, 80.0, used_today_kwh=4.0)
    assert arr is not None
    assert arr.at == datetime(2026, 12, 2, 18, 0, tzinfo=TZ)
    assert arr.soc_pct == pytest.approx(50.0)
    assert arr.probability > 0.5
    # Late: still away after the usual arrival → expected now.
    late = datetime(2026, 12, 2, 19, 30, tzinfo=TZ).astimezone(UTC)
    assert expected_arrival(habits, late, TZ, 60.0, 80.0).at == late
    # Too late in the evening: no arrival expected any more.
    assert expected_arrival(habits, datetime(2026, 12, 2, 23, 30, tzinfo=TZ), TZ, 60.0, 80.0) is None
    assert next_departure(habits, arr.at, TZ) == datetime(2026, 12, 3, 7, 0, tzinfo=TZ)


async def test_an_expected_session_charges_only_after_the_arrival() -> None:
    now = _now()
    goal = _goal(now, soc=30.0, target=50.0)
    arrival = now + timedelta(hours=6)
    goal = replace(goal, available_from=arrival, predicted=True, plug_in_probability=0.8)
    # Cheapest before the arrival: the plan must still wait for the car.
    prices = [0.05] * 6 + [0.30] * 18
    total, plan = await _plan(now, goal, prices)
    assert total == pytest.approx(15.4, abs=0.1)
    ev = [i for i in plan.intents if i.device_id == "cp" and i.power_kw > 0]
    assert ev and min(i.timestep for i in ev) >= arrival
    assert all((i.reason or "").startswith("Expected:") for i in ev)


def _fake_app(habits, *, threshold: float = 0.7, weekly=None, status=None):
    from types import SimpleNamespace

    from nornwatt.assets.loader import vehicle_assets
    from nornwatt.core.device_model import DeviceCategory, DeviceSpec

    vehicle = DeviceSpec(id="ev1", category=DeviceCategory.VEHICLE, type="homeassistant_vehicle",
                         params={"capacity_kwh": 80.0, "charge_limit_soc_pct": 90.0})
    charger = DeviceSpec(id="cp", category=DeviceCategory.CHARGER, type="openwb_mqtt",
                         params={"max_power_kw": 11.0, "min_power_kw": 4.14, "default_vehicle": "ev1"})
    learner = SimpleNamespace(habits=habits, in_use=True, tz=TZ, plug_in_threshold=threshold,
                              need_quantile=80, reserve_soc_pct=20.0, lookahead_days=7)
    sessions = SimpleNamespace(status=lambda vid: status or {"charger_id": "cp", "state": "default"})
    app = SimpleNamespace(
        _habits_learners={"ev1": learner}, _ev_left_soc={}, _ev_used_today={},
        _optimizer=SimpleNamespace(step_minutes=15), _ev_feasibility_margin=1.2,
        _fleet=SimpleNamespace(sessions=sessions, chargers={"cp": charger}, vehicles={"ev1": vehicle},
                               with_power_curve=lambda asset: asset),
        _ev_weekly_plans={"ev1": weekly or {}}, _ev_day_overrides={},
        _car_days=lambda vid, now=None: None, _reserve_soc_pct=lambda vid: 20.0,
    )
    from nornwatt.server import Application
    app._expected_target = lambda *a: Application._expected_target(app, *a)
    app._override_deadlines = lambda *a: Application._override_deadlines(app, *a)
    app._used_today_kwh = lambda *a: Application._used_today_kwh(app, *a)
    return app, vehicle_assets({"ev1": vehicle})["ev1"]


def _unchanged_today(app, now, socs) -> None:
    """Each car's recorded SoC of today has stayed where it is now: it has
    used nothing yet today, the whole day's use is still ahead."""
    from nornwatt.core.ev.driving_habits import DayUse
    for vid, soc in socs.items():
        use = DayUse(now.astimezone(TZ).date())
        use.add(now - timedelta(hours=1), soc)
        app._ev_used_today[vid] = use


def _expected(app, template, now, soc=60.0):
    from nornwatt.server import Application
    _unchanged_today(app, now, {"ev1": soc})
    states = {"ev1": DeviceState(device_id="ev1", soc_pct=soc)}
    return Application._expected_sessions(app, [template], states, set(), now + timedelta(hours=24), now=now)


def test_the_server_expects_a_session_at_the_default_charger() -> None:
    from nornwatt.assets.ev import EvWeeklyTarget
    habits = fit_habits(_plug_records(), TZ, NOW)
    weekly = {4: EvWeeklyTarget(4, True, 80.0, "06:30")}  # Thursday
    app, template = _fake_app(habits, weekly=weekly)
    now = datetime(2026, 12, 2, 12, 0, tzinfo=TZ).astimezone(UTC)  # Wednesday noon
    (goal,) = _expected(app, template, now, soc=45.0)
    assert goal.predicted and goal.device_id == "cp"
    assert goal.available_from == datetime(2026, 12, 2, 18, 0, tzinfo=TZ)
    assert goal.current_soc_pct == pytest.approx(30.0)   # 45 % − 12 kWh of 80
    assert goal.target_soc_pct == 80.0
    assert goal.target_by == datetime(2026, 12, 3, 6, 30, tzinfo=TZ)
    # Without a weekly target: the learned need by the usual departure.
    app, template = _fake_app(habits)
    (goal,) = _expected(app, template, now, soc=45.0)
    assert goal.target_soc_pct == pytest.approx(20.0 + 12.0 / 80.0 * 100.0)
    assert goal.target_by == datetime(2026, 12, 3, 7, 0, tzinfo=TZ)


def test_no_session_is_expected_when_unlikely_or_the_charger_is_taken() -> None:
    habits = fit_habits(_plug_records(), TZ, NOW)
    now = datetime(2026, 12, 2, 12, 0, tzinfo=TZ).astimezone(UTC)
    # Comes home nearly full: rarely plugged in then.
    app, template = _fake_app(habits)
    assert _expected(app, template, now, soc=95.0) == []
    app, template = _fake_app(habits, status={"charger_id": "cp", "state": "taken", "by": "guest"})
    assert _expected(app, template, now, soc=45.0) == []


# ── a car that is away: evening by evening to its first likely one ──────────
# The fixture's car uses 12 kWh (15 % of 80 kWh) a day and comes home at
# 18:00; its plug-in probability is about 0.76 at 50 %, 0.21 at 66 %.

WEDNESDAY_NOON = datetime(2026, 12, 2, 12, 0, tzinfo=TZ).astimezone(UTC)


def _walk(soc: float, threshold: float = 0.7, *, now: datetime = WEDNESDAY_NOON, days: int = 3, **kw):
    from nornwatt.core.ev.driving_habits import likely_arrival
    habits = fit_habits(_plug_records(), TZ, NOW)
    return likely_arrival(habits, now, TZ, soc, 80.0, until=now + timedelta(days=days),
                          threshold=threshold, **kw)


def test_an_evening_at_the_threshold_is_likely_just_above_it_is_skipped() -> None:
    from nornwatt.core.ev.driving_habits import plug_in_probability
    p = plug_in_probability(fit_habits(_plug_records(), TZ, NOW), 3, 50.0)  # 65 % − 15 % tonight
    for threshold in (p - 0.001, p):
        walk = _walk(65.0, threshold)
        assert walk.arrival is not None and not walk.skipped
        assert walk.arrival.at == datetime(2026, 12, 2, 18, 0, tzinfo=TZ)
        assert walk.arrival.soc_pct == pytest.approx(50.0)
    walk = _walk(65.0, p + 0.001)
    # Tonight skipped: tomorrow it comes home with another day's use less.
    assert [e.probability for e in walk.skipped] == [p]
    assert walk.arrival is not None and walk.arrival.at == datetime(2026, 12, 3, 18, 0, tzinfo=TZ)
    assert walk.arrival.soc_pct == pytest.approx(35.0)


def test_tonight_unlikely_tomorrow_likely_because_of_the_lower_soc() -> None:
    walk = _walk(80.0)
    assert len(walk.skipped) == 1 and walk.skipped[0].soc_pct == pytest.approx(65.0)
    assert walk.skipped[0].probability < 0.7 and not walk.skipped[0].likely
    assert walk.arrival is not None and walk.arrival.soc_pct == pytest.approx(50.0)
    assert walk.arrival.at == datetime(2026, 12, 3, 18, 0, tzinfo=TZ) and not walk.arrival.for_override


def test_no_likely_evening_before_the_end_gives_no_arrival() -> None:
    walk = _walk(95.0, days=1)
    assert walk.arrival is None and [e.soc_pct for e in walk.skipped] == [80.0]


def test_a_late_car_is_expected_now_also_after_23_00() -> None:
    for hhmm in (time(19, 30), time(23, 30)):
        late = datetime.combine(date(2026, 12, 2), hhmm, TZ).astimezone(UTC)
        walk = _walk(60.0, now=late)
        assert walk.arrival is not None and walk.arrival.at == late
        assert walk.arrival.soc_pct == pytest.approx(45.0)


def test_the_evening_before_a_day_override_counts_as_likely() -> None:
    deadline = datetime(2026, 12, 3, 6, 0, tzinfo=TZ).astimezone(UTC)
    walk = _walk(80.0, sure_before=[deadline])
    assert walk.arrival is not None and walk.arrival.for_override and not walk.skipped
    assert walk.arrival.at == datetime(2026, 12, 2, 18, 0, tzinfo=TZ)
    assert walk.arrival.probability < 0.7
    # A deadline after the next evening leaves tonight to the threshold.
    walk = _walk(80.0, sure_before=[datetime(2026, 12, 3, 20, 0, tzinfo=TZ)])
    assert walk.arrival is not None and walk.arrival.at == datetime(2026, 12, 3, 18, 0, tzinfo=TZ)
    assert not walk.arrival.for_override


def _sessions(app, templates, now, socs, busy=frozenset(), hours=48):
    from nornwatt.server import Application
    _unchanged_today(app, now, socs)
    states = {vid: DeviceState(device_id=vid, soc_pct=soc) for vid, soc in socs.items()}
    return Application._expected_sessions(app, templates, states, set(busy), now + timedelta(hours=hours),
                                          now=now)


def test_an_away_car_is_expected_on_a_later_evening_towards_the_target_after_it() -> None:
    from nornwatt.assets.ev import EvWeeklyTarget
    habits = fit_habits(_plug_records(), TZ, NOW)
    # Thursday 06:30 falls before Thursday evening: the target after it is Friday's.
    weekly = {4: EvWeeklyTarget(4, True, 70.0, "06:30"), 5: EvWeeklyTarget(5, True, 80.0, "07:00")}
    app, template = _fake_app(habits, weekly=weekly)
    (goal,) = _sessions(app, [template], WEDNESDAY_NOON, {"ev1": 80.0})
    assert goal.available_from == datetime(2026, 12, 3, 18, 0, tzinfo=TZ)
    assert goal.current_soc_pct == pytest.approx(50.0)
    assert (goal.target_soc_pct, goal.target_by) == (80.0, datetime(2026, 12, 4, 7, 0, tzinfo=TZ))
    assert goal.expected_basis == "habits" and goal.expected_target_source == "weekly"
    assert [soc for _, soc, _ in goal.expected_skipped] == [65.0]


def test_a_late_car_is_expected_from_the_next_step() -> None:
    habits = fit_habits(_plug_records(), TZ, NOW)
    app, template = _fake_app(habits)
    late = datetime(2026, 12, 2, 23, 30, tzinfo=TZ).astimezone(UTC)
    (goal,) = _sessions(app, [template], late, {"ev1": 60.0})
    assert goal.available_from == late + timedelta(minutes=15)
    assert goal.expected_target_source == "learned"


def test_without_habits_the_car_is_assumed_plugged_in_from_now() -> None:
    from nornwatt.assets.ev import EvWeeklyTarget
    habits = fit_habits(_plug_records(), TZ, NOW)
    weekly = {4: EvWeeklyTarget(4, True, 80.0, "06:30")}
    app, template = _fake_app(habits, weekly=weekly)
    app._habits_learners["ev1"].in_use = False
    (goal,) = _sessions(app, [template], WEDNESDAY_NOON, {"ev1": 66.0})
    assert goal.available_from == WEDNESDAY_NOON + timedelta(minutes=15)
    assert goal.current_soc_pct == 66.0 and goal.plug_in_probability is None
    assert goal.expected_basis == "assumed" and goal.target_by == datetime(2026, 12, 3, 6, 30, tzinfo=TZ)
    # Nothing to charge towards: no learned need without habits, no session.
    app, template = _fake_app(habits)
    app._habits_learners.clear()
    assert _sessions(app, [template], WEDNESDAY_NOON, {"ev1": 66.0}) == []
    assert app._expected_why["ev1"]["reason"] == "no_target"


def test_no_session_when_the_charger_is_busy_or_no_evening_is_likely() -> None:
    habits = fit_habits(_plug_records(), TZ, NOW)
    app, template = _fake_app(habits)
    assert _sessions(app, [template], WEDNESDAY_NOON, {"ev1": 45.0}, busy={"cp"}) == []
    assert app._expected_why["ev1"]["reason"] == "charger_taken"
    assert _sessions(app, [template], WEDNESDAY_NOON, {"ev1": 95.0}, hours=24) == []
    why = app._expected_why["ev1"]
    assert why["reason"] == "unlikely" and why["evenings"][0]["soc_pct"] == 80.0


def test_two_cars_expecting_one_charger_the_earlier_target_gets_it() -> None:
    from types import SimpleNamespace

    from nornwatt.assets.ev import EvWeeklyTarget
    from nornwatt.assets.loader import vehicle_assets
    from nornwatt.core.device_model import DeviceCategory, DeviceSpec
    habits = fit_habits(_plug_records(), TZ, NOW)
    app, ev1 = _fake_app(habits, weekly={5: EvWeeklyTarget(5, True, 80.0, "07:00")})  # Friday
    ev2_spec = DeviceSpec(id="ev2", category=DeviceCategory.VEHICLE, type="homeassistant_vehicle",
                          params={"capacity_kwh": 80.0, "charge_limit_soc_pct": 90.0})
    app._fleet.vehicles["ev2"] = ev2_spec
    app._habits_learners["ev2"] = SimpleNamespace(**vars(app._habits_learners["ev1"]))
    app._ev_weekly_plans["ev2"] = {4: EvWeeklyTarget(4, True, 80.0, "06:30")}  # Thursday
    ev2 = vehicle_assets({"ev2": ev2_spec})["ev2"]
    (goal,) = _sessions(app, [ev1, ev2], WEDNESDAY_NOON, {"ev1": 40.0, "ev2": 40.0})
    assert goal.asset_id == "ev2"
    assert app._expected_why["ev1"]["reason"] == "charger_claimed" and app._expected_why["ev1"]["by"] == "ev2"


async def test_reference_case_away_with_an_override_by_6_gets_a_plan() -> None:
    """Built from the facts of the reference case (no live data): a car away
    at 17:30 on a Thursday with 66 %, a day override of 100 % by 06:00 the
    next morning; its plug-in probability for tonight is below 70 %."""
    from nornwatt.assets.ev import EvDayOverride
    habits = fit_habits(_plug_records(), TZ, NOW)
    app, template = _fake_app(habits)
    app._ev_day_overrides = {"ev1": {date(2026, 12, 18): EvDayOverride(
        date=date(2026, 12, 18), target_soc_pct=100.0, target_by="06:00")}}
    now = datetime(2026, 12, 17, 17, 30, tzinfo=TZ).astimezone(UTC)
    # It left at 70 % this morning: 8.8 of its 12 kWh still to go → 55 %.
    app._ev_left_soc = {"ev1": (70.0, datetime(2026, 12, 17, 7, 0, tzinfo=TZ))}
    (goal,) = _sessions(app, [template], now, {"ev1": 66.0}, hours=30)
    assert goal.expected_basis == "override" and goal.plug_in_probability < 0.7
    assert goal.available_from == datetime(2026, 12, 17, 18, 0, tzinfo=TZ)  # its usual arrival
    assert goal.current_soc_pct == pytest.approx(55.0)
    deadline = datetime(2026, 12, 18, 6, 0, tzinfo=TZ)
    assert (goal.target_soc_pct, goal.target_by) == (100.0, deadline)
    assert goal.expected_target_source == "override"
    # The plan charges it before 06:00, and says why.
    goal = replace(goal, device_id="cp", charge_limit_soc_pct=100.0)
    ctx_now = now.replace(minute=0)
    _total, plan = await _plan(ctx_now, goal, [0.30] * 6 + [0.10] * 6 + [0.30] * 12)
    ev = [i for i in plan.intents if i.device_id == "cp" and i.power_kw > 0]
    assert ev and max(i.timestep for i in ev) < deadline
    assert "day override" in (ev[0].reason or "") and "100% by" in (ev[0].reason or "")


def test_control_and_savings_never_see_an_expected_session() -> None:
    from types import SimpleNamespace

    from nornwatt.server import Application
    now = _now()
    real = _goal(now)
    expected = replace(_goal(now), asset_id="ev2", device_id="cp2", predicted=True,
                       available_from=now + timedelta(hours=2))
    got: dict[str, object] = {}
    targets: dict[str, object] = {}

    def contrib(cid, vid):
        return SimpleNamespace(device_id=cid, asset=SimpleNamespace(asset_id=vid),
                               update_goal=lambda g: got.__setitem__(cid, g))

    app = SimpleNamespace(
        _update_savings_ev_needs=lambda goals, states: got.__setitem__("savings", list(goals)),
        _ev_contributors=[contrib("cp", "ev1"), contrib("cp2", "ev2")],
        _ev_assets=[], _ev_force_charge={},
        _registry=SimpleNamespace(get=lambda cid: SimpleNamespace(
            update_target_soc=lambda soc: targets.__setitem__(cid, soc))),
    )
    out = Application._hand_over_real_sessions(app, [real, expected], {}, [])
    assert out == [real] and got["savings"] == [real]
    assert got["cp"] is real and got["cp2"] is None
    assert targets["cp2"] is None


# ── what a car that is away has used today already ───────────────────────────
# The fixture's car (80 kWh) leaves at 07:00 and is back at 18:00 on a
# workday, using 12 kWh (15 %) a day.

def _wed(hour: int, minute: int = 0) -> datetime:
    """Wednesday, local *hour*, as UTC."""
    return datetime(2026, 12, 2, hour, minute, tzinfo=TZ).astimezone(UTC)


def test_the_use_of_a_day_counts_drops_and_not_rises_or_noise() -> None:
    from nornwatt.core.ev.driving_habits import DayUse
    use = DayUse(date(2026, 12, 2))
    assert use.used_kwh(80.0, 50.0) is None  # nothing recorded yet: unknown
    for hour, soc in [(0, 60.0), (1, 59.0), (2, 60.0), (8, 50.0), (13, 70.0), (15, 65.0)]:
        use.add(_wed(hour), soc)
    use.add(_wed(15), 10.0)  # not after the last reading: ignored
    # 60 → 50 (8 kWh), charged elsewhere to 70 (no use), → 65 (4 kWh); 59 is noise.
    assert use.used_kwh(80.0) == pytest.approx(12.0)
    # The live reading counts as the latest, without being kept.
    assert use.used_kwh(80.0, 64.0) == pytest.approx(12.0)  # within the deadband
    assert use.used_kwh(80.0, 60.0) == pytest.approx(16.0)
    assert use.used_kwh(80.0) == pytest.approx(12.0)


def test_without_a_soc_of_today_the_use_is_estimated_by_the_time_of_day() -> None:
    from nornwatt.core.ev.driving_habits import estimated_use_today
    habits = fit_habits(_plug_records(), TZ, NOW)
    assert estimated_use_today(habits, _wed(6, 59), TZ) == 0.0      # before its departure
    assert estimated_use_today(habits, _wed(7), TZ) == 0.0          # at it
    assert estimated_use_today(habits, _wed(12, 30), TZ) == pytest.approx(6.0)  # half way
    assert estimated_use_today(habits, _wed(17, 59), TZ) == pytest.approx(12.0, abs=0.1)
    assert estimated_use_today(habits, _wed(18), TZ) is None        # late: the whole day counts


def _history(readings: list[tuple[datetime, float]]):
    """A store with the car's recorded SoC (5-minute rows)."""
    from types import SimpleNamespace

    async def query_history(device_id, start, end, *, hourly=False):
        return [SimpleNamespace(timestamp=t, soc_pct=s) for t, s in readings if start <= t <= end]
    return SimpleNamespace(query_history=query_history)


async def _expected_from_history(app, template, now, soc):
    from nornwatt.server import Application
    await Application._track_used_today(app, [template], now)
    states = {"ev1": DeviceState(device_id="ev1", soc_pct=soc)}
    return Application._expected_sessions(app, [template], states, set(), now + timedelta(hours=24), now=now)


# Not plugged in overnight at 60 %, down to 55 % (4 kWh) after the morning drive.
MORNING_DRIVE = [(_wed(0), 60.0), (_wed(6), 60.0), (_wed(7, 30), 58.0), (_wed(8), 55.0), (_wed(11, 50), 55.0)]


async def test_a_car_not_plugged_in_takes_off_only_the_rest_of_the_day() -> None:
    habits = fit_habits(_plug_records(), TZ, NOW)
    app, template = _fake_app(habits)
    app._storage = _history(MORNING_DRIVE)
    # Planned before the drive: the whole day is still ahead.
    (goal,) = await _expected_from_history(app, template, _wed(6, 30), 60.0)
    assert goal.current_soc_pct == pytest.approx(45.0)
    # Planned at noon, read on from the last reading: 8 of the 12 kWh to go.
    (goal,) = await _expected_from_history(app, template, _wed(12), 55.0)
    assert goal.current_soc_pct == pytest.approx(45.0)
    assert goal.available_from == datetime(2026, 12, 2, 18, 0, tzinfo=TZ)


async def test_after_a_restart_the_use_of_today_comes_from_the_history() -> None:
    habits = fit_habits(_plug_records(), TZ, NOW)
    app, template = _fake_app(habits)  # nothing in memory
    app._storage = _history(MORNING_DRIVE)
    (goal,) = await _expected_from_history(app, template, _wed(12), 55.0)
    assert goal.current_soc_pct == pytest.approx(45.0)
    # A row still filling is left for later; the live SoC counts at once.
    app._ev_used_today.clear()
    app._storage = _history([*MORNING_DRIVE[:2], (_wed(11, 58), 55.0)])
    (goal,) = await _expected_from_history(app, template, _wed(12), 55.0)
    assert goal.current_soc_pct == pytest.approx(45.0)


async def test_a_car_unplugged_in_the_morning_is_expected_as_before() -> None:
    habits = fit_habits(_plug_records(), TZ, NOW)
    app, template = _fake_app(habits)
    app._ev_left_soc = {"ev1": (60.0, _wed(7))}
    # Without its history (the unplug alone) and with it: the same.
    (alone,) = _sessions(app, [template], _wed(12), {"ev1": 55.0}, hours=24)
    app._ev_used_today.clear()
    app._storage = _history([(_wed(0), 60.0), (_wed(7), 60.0), (_wed(8), 55.0)])
    (both,) = await _expected_from_history(app, template, _wed(12), 55.0)
    assert alone.current_soc_pct == both.current_soc_pct == pytest.approx(45.0)


async def test_a_car_charged_elsewhere_uses_at_most_the_rest_of_the_day() -> None:
    habits = fit_habits(_plug_records(), TZ, NOW)
    app, template = _fake_app(habits, threshold=0.1)
    # 60 → 50 % (8 kWh), charged elsewhere to 70 %: 4 kWh to go, not 12 + the rise.
    app._storage = _history([(_wed(0), 60.0), (_wed(8), 50.0), (_wed(10), 70.0)])
    (goal,) = await _expected_from_history(app, template, _wed(12), 70.0)
    assert goal.current_soc_pct == pytest.approx(65.0)
    # Used more than its typical day already: nothing left to take off.
    app._ev_used_today.clear()
    app._storage = _history([(_wed(0), 60.0), (_wed(8), 40.0), (_wed(10), 70.0)])
    (goal,) = await _expected_from_history(app, template, _wed(12), 70.0)
    assert goal.current_soc_pct == pytest.approx(70.0)


async def test_without_a_soc_of_today_the_time_of_day_decides() -> None:
    habits = fit_habits(_plug_records(), TZ, NOW)
    app, template = _fake_app(habits, threshold=0.1)
    app._storage = _history([])
    # Before its departure: the whole day (12 kWh = 15 %).
    (goal,) = await _expected_from_history(app, template, _wed(6), 60.0)
    assert goal.current_soc_pct == pytest.approx(45.0)
    # Half way between departure and arrival: half of it.
    (goal,) = await _expected_from_history(app, template, _wed(12, 30), 60.0)
    assert goal.current_soc_pct == pytest.approx(52.5)
    # After its arrival, still away (late): the whole day, expected from now on.
    (goal,) = await _expected_from_history(app, template, _wed(19), 60.0)
    assert goal.current_soc_pct == pytest.approx(45.0)
    assert goal.available_from == _wed(19, 15)
