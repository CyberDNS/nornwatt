"""A car over several days: every target of the week and the learned driving
between them in one plan (``assets/ev.EvJourney``)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nornwatt.assets.ev import (
    EvJourney,
    EvLaterTarget,
    EvTrip,
    EvWeeklyTarget,
    build_goal_from_parts,
    later_topoffs,
)
from nornwatt.assets.loader import build_journey, journey_soc_pct
from nornwatt.core.ev.driving_habits import DrivingHabits, WeekdayHabit
from nornwatt.core.learning.power_curve import PowerCurve
from nornwatt.core.models import (
    DeviceState,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
)
from nornwatt.core.optimizer import OptimizationContext
from nornwatt.plugins.milp_highs import MilpHigsOptimizer
from nornwatt.replay.inputs import dump_inputs, load_inputs

TZ = ZoneInfo("UTC")
# A Sunday evening; the car is plugged in.
NOW = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
MONDAY_6 = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
CAPACITY = 77.0


def _habits(kwh: float = 18.0, *, plugged_days: int = 8, weekend: bool = False) -> DrivingHabits:
    days = {}
    for wd in range(1, 8):
        drives = wd <= 5 or weekend
        days[wd] = WeekdayHabit(
            weekday=wd, days=8, pooled=False, mean_kwh=kwh, p50_kwh=kwh, p80_kwh=kwh if drives else 0.0,
            p95_kwh=kwh, departure="06:20" if drives else None, arrival="17:00" if drives else None,
            observed_days=8, plugged_days=plugged_days,
        )
    return DrivingHabits(fitted_at=NOW.isoformat(), days=56, first_day=None, last_day=None,
                         weekdays=days, confident=True)


def _weekly(days: dict[int, float]) -> dict[int, EvWeeklyTarget]:
    return {wd: EvWeeklyTarget(weekday=wd, enabled=True, target_soc_pct=soc, target_by="06:00")
            for wd, soc in days.items()}


def _journey(weekly, habits=None, *, end_h: float = 48.0, **kw) -> EvJourney:
    return build_journey(
        weekly, {}, habits or _habits(), TZ, start=NOW, after=MONDAY_6,
        end=NOW + timedelta(hours=end_h), charge_limit_soc_pct=90.0, **kw,
    )


# ---------------------------------------------------------------------------
# The journey from the weekly plan and the habits
# ---------------------------------------------------------------------------


def test_the_journey_has_the_trips_and_the_targets_after_the_next_one() -> None:
    journey = _journey(_weekly({1: 50, 2: 60, 3: 50}), end_h=72)
    assert [(t.depart.isoformat()[:16], t.arrive.isoformat()[:16], t.use_kwh) for t in journey.trips] == [
        ("2026-12-07T06:20", "2026-12-07T17:00", 18.0),
        ("2026-12-08T06:20", "2026-12-08T17:00", 18.0),
        ("2026-12-09T06:20", "2026-12-09T17:00", 18.0),
    ]
    # Monday's own target is the goal's; Tuesday's and Wednesday's follow.
    assert [(t.by.isoformat()[:16], t.soc_pct) for t in journey.targets] == [
        ("2026-12-08T06:00", 60.0), ("2026-12-09T06:00", 50.0),
    ]
    assert journey.reserve_soc_pct == 20.0


def test_a_trip_never_starts_before_the_target_of_its_day_is_due() -> None:
    weekly = {1: EvWeeklyTarget(weekday=1, enabled=True, target_soc_pct=50, target_by="08:00")}
    journey = build_journey(weekly, {}, _habits(), TZ, start=NOW, after=MONDAY_6 + timedelta(hours=2),
                            end=NOW + timedelta(hours=24), charge_limit_soc_pct=90.0)
    assert journey.trips[0].depart == MONDAY_6 + timedelta(hours=2)


def test_a_departure_that_has_passed_is_no_trip() -> None:
    # Monday 07:00, the car is still at home: no trip today.
    journey = build_journey({}, {}, _habits(), TZ, start=MONDAY_6 + timedelta(hours=1),
                            after=MONDAY_6 + timedelta(hours=1), end=MONDAY_6 + timedelta(hours=30),
                            charge_limit_soc_pct=90.0)
    assert [t.depart.day for t in journey.trips] == [8]


def test_a_car_rarely_plugged_in_stays_away_unless_a_target_is_due() -> None:
    rarely = _habits(plugged_days=1)   # 2 of 10 evenings (smoothed)
    journey = _journey({}, rarely, end_h=72)
    assert [t.plugged for t in journey.trips] == [False, False, False]
    assert journey.away() == [(journey.trips[0].depart, None)]
    # A target on Wednesday morning: it is plugged in on Tuesday evening.
    journey = _journey(_weekly({3: 80}), rarely, end_h=72)
    assert [t.plugged for t in journey.trips] == [False, True, False]
    assert journey.away() == [
        (journey.trips[0].depart, journey.trips[1].arrive), (journey.trips[2].depart, None),
    ]


def test_a_car_plugged_in_on_some_evenings_is_counted_on() -> None:
    # 4 of 8 evenings (5 of 10 smoothed): the cheaper night after the trip
    # is planned with, not charged for up front.
    sometimes = _journey({}, _habits(plugged_days=4), end_h=72)
    assert [t.plugged for t in sometimes.trips] == [True, True, True]
    # 2 of 8 evenings (3 of 10 smoothed) is the limit.
    assert all(t.plugged for t in _journey({}, _habits(plugged_days=2), end_h=72).trips)


def test_a_target_above_the_charge_limit_keeps_its_soc() -> None:
    journey = _journey(_weekly({2: 100}))
    assert journey.targets[0].soc_pct == 100
    # What is worth charging before the next deadline stays at the limit:
    # nothing above it is charged early.
    assert journey_soc_pct(journey, MONDAY_6, CAPACITY, 90.0) == 90.0


def test_the_soc_worth_having_covers_the_trips_the_targets_and_the_reserve() -> None:
    # Two trips of 18 kWh (23.4 % each) and the reserve of 20 %: 66.8 %.
    journey = _journey({}, end_h=48)
    assert journey_soc_pct(journey, MONDAY_6, CAPACITY, 90.0) == pytest.approx(66.75, abs=0.1)
    # Tuesday's target of 80 % after Monday's trip: 103 %, cut to the limit.
    journey = _journey(_weekly({2: 80}), end_h=48)
    assert journey_soc_pct(journey, MONDAY_6, CAPACITY, 90.0) == 90.0
    assert journey_soc_pct(EvJourney(), MONDAY_6, CAPACITY, 90.0) == 0.0


def test_a_slot_knows_the_hours_at_home_and_the_energy_used() -> None:
    journey = _journey({})
    trip = journey.trips[0]
    assert journey.home_hours(MONDAY_6, 1.0) == pytest.approx(20 / 60)
    assert journey.home_hours(trip.depart, 1.0) == 0.0
    assert journey.home_hours(trip.arrive, 1.0) == 1.0
    total = sum(journey.use_kwh(MONDAY_6 + timedelta(hours=h), 1.0) for h in range(12))
    assert total == pytest.approx(18.0)


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


def _goal(journey: EvJourney | None, *, soc: float = 40.0, target: float = 50.0, by: datetime = MONDAY_6):
    goal = build_goal_from_parts(
        asset_id="ev1", device_id="cp", capacity_kwh=CAPACITY,
        max_charge_kw=11.0, min_charge_kw=4.14, charge_limit_soc_pct=90.0,
        target_soc_pct=target, target_by=by, charge_curve=[],
        current_soc_pct=soc, connected=True, now=NOW,
    )
    return replace(goal, journey=journey)


async def _plan(goal, prices: list[float], *, hours: int = 48, outlook: int = 0, step: int = 60):
    ctx = OptimizationContext(
        device_states={"cp": DeviceState(device_id="cp", soc_pct=goal.current_soc_pct, available=True),
                       "bat": DeviceState(device_id="bat", soc_pct=10.0)},
        # A small battery kept empty (the plan needs one).
        storage_constraints=[StorageConstraints(device_id="bat", capacity_kwh=1.0, max_charge_kw=0.1,
                                                max_discharge_kw=0.1, min_soc_pct=10.0, max_soc_pct=11.0)],
        now=NOW,
        forecasts={ForecastQuantity.PRICE: [ForecastPoint(timestamp=NOW + timedelta(hours=i), value=p)
                                            for i, p in enumerate(prices)]},
        horizon=timedelta(hours=hours),
        outlook=timedelta(hours=outlook),
        ev_charging_goals=[goal],
    )
    plan = await MilpHigsOptimizer(step_minutes=step, precision=0.5).optimize(ctx)
    return plan


def _kwh(plan, start: datetime, end: datetime) -> float:
    flows = list(plan.flows) + list(plan.outlook)
    return sum(f.ev_kw.get("cp", 0.0) * f.hours for f in flows if start <= f.timestep < end)


TUESDAY_6 = MONDAY_6 + timedelta(days=1)
MONDAY_17 = datetime(2026, 12, 7, 17, 0, tzinfo=UTC)
END = NOW + timedelta(hours=48)
# Sunday night cheap, Monday night expensive — and the other way round.
CHEAP_NOW = [0.10] * 12 + [0.40] * 36
CHEAP_LATER = [0.40] * 12 + [0.30] * 14 + [0.10] * 22


async def test_without_a_journey_the_plan_ends_with_the_next_target() -> None:
    plan = await _plan(_goal(None), CHEAP_NOW)
    assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(7.7, abs=0.1)
    assert _kwh(plan, MONDAY_6, END) == 0.0


async def test_tomorrows_target_is_charged_tonight_when_tonight_is_cheaper() -> None:
    # 50 % on Monday, 18 kWh of driving, 50 % again on Tuesday.
    plan = await _plan(_goal(_journey(_weekly({1: 50, 2: 50}))), CHEAP_NOW)
    assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(7.7 + 18.0, abs=0.2)
    assert _kwh(plan, MONDAY_6, END) == pytest.approx(0.0, abs=0.05)
    reasons = [i.reason or "" for i in plan.intents if i.device_id == "cp"]
    assert any("18.0 kWh ahead for the next days" in r for r in reasons), reasons


async def test_tomorrows_target_is_charged_tomorrow_when_that_is_cheaper() -> None:
    plan = await _plan(_goal(_journey(_weekly({1: 50, 2: 50}))), CHEAP_LATER)
    assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(7.7, abs=0.1)
    # Nothing while it is away, the rest after it is back and before the deadline.
    assert _kwh(plan, MONDAY_6, MONDAY_17) == 0.0
    assert _kwh(plan, MONDAY_17, TUESDAY_6) == pytest.approx(18.0, abs=0.2)
    # The charger gets its intents for Monday night too, and they say what for.
    later = [i.reason or "" for i in plan.intents if i.device_id == "cp" and i.timestep >= MONDAY_17]
    assert later and all("to have 50% by" in r for r in later), later


async def test_a_higher_target_tomorrow_is_charged_where_it_is_cheapest() -> None:
    # 80 % on Tuesday: 30 points more than Monday's 50 %, plus the driving.
    plan = await _plan(_goal(_journey(_weekly({1: 50, 2: 80}))), CHEAP_NOW)
    # Tonight up to the charge limit (90 %): 38.5 kWh; the rest tomorrow.
    assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(38.5, abs=0.2)
    assert _kwh(plan, MONDAY_17, TUESDAY_6) == pytest.approx(7.7 + 18.0 + 23.1 - 38.5, abs=0.3)


async def test_the_car_comes_home_with_its_reserve() -> None:
    # No target after Monday's; Monday's trip takes 30 kWh (39 %) of the 50 %.
    journey = _journey(_weekly({1: 50}), _habits(30.0), end_h=30)
    plan = await _plan(_goal(journey), CHEAP_LATER)
    # 9 points more than the target before it leaves, for 20 % on arrival.
    assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(7.7 + 30.0 - 0.30 * CAPACITY, abs=0.2)
    assert _kwh(plan, MONDAY_6, END) == pytest.approx(0.0, abs=0.05)


async def test_a_day_without_a_target_is_charged_for_its_driving() -> None:
    # Target on Monday only; Tuesday has a trip but no target: on Monday
    # night the car charges what Tuesday's trip and the reserve need.
    journey = _journey(_weekly({1: 50}), end_h=48)
    plan = await _plan(_goal(journey), CHEAP_LATER)
    monday_evening = 50.0 - 18.0 / CAPACITY * 100.0
    need = (20.0 + 18.0 / CAPACITY * 100.0 - monday_evening) / 100.0 * CAPACITY
    assert _kwh(plan, MONDAY_17, TUESDAY_6 + timedelta(minutes=20)) == pytest.approx(need, abs=0.3)
    later = [i.reason or "" for i in plan.intents if i.device_id == "cp" and i.timestep >= MONDAY_17]
    assert later and all("for the trip expected" in r and "come home with 20%" in r for r in later), later


async def test_a_target_that_cannot_be_reached_leaves_a_plan() -> None:
    # 90 % by Tuesday 06:00 from a car that is not plugged in on Monday.
    trips = (EvTrip(MONDAY_6, MONDAY_6 + timedelta(hours=23, minutes=30), 30.0),)
    journey = EvJourney(trips=trips, targets=(EvLaterTarget(TUESDAY_6, 90.0),), reserve_soc_pct=20.0,
                        charge_limit_soc_pct=90.0)
    plan = await _plan(_goal(journey), CHEAP_NOW)
    assert plan.flows
    # As much as it can: full to the limit before it leaves, full power after.
    assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(38.5, abs=0.2)
    assert _kwh(plan, TUESDAY_6 - timedelta(hours=1), TUESDAY_6) == pytest.approx(5.5, abs=0.1)


async def test_a_trip_before_the_deadline_is_charged_for_too() -> None:
    # Saturday-like: the target is Tuesday's, Monday's trip comes first.
    journey = build_journey(_weekly({2: 50}), {}, _habits(), TZ, start=NOW, after=TUESDAY_6,
                            end=END, charge_limit_soc_pct=90.0)
    plan = await _plan(_goal(journey, by=TUESDAY_6), CHEAP_NOW)
    assert _kwh(plan, MONDAY_6 + timedelta(minutes=20), MONDAY_17) == 0.0
    assert _kwh(plan, NOW, TUESDAY_6) == pytest.approx(7.7 + 18.0, abs=0.3)


async def test_a_trip_that_would_make_the_next_target_unreachable_is_left_out() -> None:
    # The car is expected away until an hour before the deadline: it needs
    # more than that hour gives, so the habit is not believed.
    trips = (EvTrip(NOW + timedelta(hours=1), MONDAY_6 - timedelta(hours=1), 10.0),)
    plan = await _plan(_goal(EvJourney(trips=trips, charge_limit_soc_pct=90.0), soc=20.0), CHEAP_NOW)
    assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(0.30 * CAPACITY, abs=0.2)


async def test_targets_in_the_outlook_are_planned_for() -> None:
    # 24 h of plan and 48 h of outlook: Wednesday's 80 % is in the outlook.
    journey = _journey(_weekly({1: 50, 3: 80}), end_h=72)
    prices = [0.10] * 12 + [0.40] * 60
    plan = await _plan(_goal(journey), prices, hours=24, outlook=48)
    # Tonight is the only cheap time: up to the limit.
    assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(38.5, abs=0.2)
    assert plan.outlook and all(i.timestep < NOW + timedelta(hours=24) for i in plan.intents)


async def test_the_top_off_above_the_limit_stays_a_fixed_block() -> None:
    # 100 % by Monday 06:00, then a trip and 50 % on Tuesday.
    journey = _journey(_weekly({1: 100, 2: 50}))
    plan = await _plan(_goal(journey, target=100.0), CHEAP_NOW)
    assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(0.60 * CAPACITY, abs=0.2)
    assert _kwh(plan, MONDAY_6, END) == pytest.approx(0.0, abs=0.05)


# A later target above the limit: 90 % on Monday (the next target), 100 % on
# Tuesday.  Monday evening is cheap, the hours before Tuesday 06:00 are not.
MONDAY_22 = MONDAY_17 + timedelta(hours=5)
CHEAP_EVENING = [0.10] * 12 + [0.40] * 11 + [0.05] * 5 + [0.40] * 20
TOP_OFF_H = 0.10 * CAPACITY / 11.0   # 7.7 kWh at 11 kW: 42 minutes


def _topoff_journey(**kw) -> EvJourney:
    return _journey(_weekly({1: 90, 2: 100}), **kw)


async def test_a_later_target_above_the_limit_is_topped_off_just_before_it() -> None:
    plan = await _plan(_goal(_topoff_journey(), target=90.0), CHEAP_EVENING)
    # Up to the limit in the cheapest hours: Monday's driving (18 kWh) on
    # Monday evening, nothing above the limit there.
    assert _kwh(plan, MONDAY_17, MONDAY_22) == pytest.approx(18.0, abs=0.2)
    # The 10 points above the limit in the last 42 minutes before Tuesday
    # 06:00, at full power, also though that hour is dear.
    assert _kwh(plan, MONDAY_22, TUESDAY_6 - timedelta(hours=1)) == pytest.approx(0.0, abs=0.05)
    last = next(f for f in plan.flows if f.timestep == TUESDAY_6 - timedelta(hours=1))
    assert last.ev_kw["cp"] * last.hours == pytest.approx(7.7, abs=0.05)
    # The SoC reaches the real target, and the energy is in the plan's grid
    # import (and so in its cost).
    assert last.ev_soc_pct["cp"] == pytest.approx(100.0, abs=0.5)
    assert last.grid_import_kw >= 7.7 - 0.05
    before = next(f for f in plan.flows if f.timestep == TUESDAY_6 - timedelta(hours=2))
    assert before.ev_soc_pct["cp"] == pytest.approx(90.0, abs=0.5)
    # The charger gets the block as an intent with what it is for.
    block = [i for i in plan.intents if i.device_id == "cp" and i.timestep == last.timestep]
    assert block and block[0].power_kw == pytest.approx(11.0)
    assert "100% by" in (block[0].reason or "") and "90% charge limit" in block[0].reason


async def test_charging_for_a_later_target_above_the_limit_names_the_target() -> None:
    plan = await _plan(_goal(_topoff_journey(), target=90.0), CHEAP_EVENING)
    evening = [i.reason or "" for i in plan.intents
               if i.device_id == "cp" and MONDAY_17 <= i.timestep < MONDAY_22]
    assert evening and all("to have 100% by" in r and "90% charge limit" in r for r in evening), evening
    assert not any("90% by" in (i.reason or "") and i.timestep >= MONDAY_6
                   for i in plan.intents if i.device_id == "cp")


async def test_a_later_top_off_in_the_outlook_is_planned_for() -> None:
    plan = await _plan(_goal(_topoff_journey(), target=90.0), CHEAP_EVENING, hours=24, outlook=24)
    last = next(f for f in plan.outlook if f.timestep <= TUESDAY_6 - timedelta(hours=1)
                < f.timestep + timedelta(hours=f.hours))
    assert last.ev_soc_pct["cp"] == pytest.approx(100.0, abs=0.5)


@pytest.mark.parametrize(("soc", "blocks"), [(89.0, 0), (90.0, 0), (91.0, 1)])
def test_only_a_later_target_above_the_limit_gets_a_top_off(soc: float, blocks: int) -> None:
    goal = _goal(_journey(_weekly({1: 90, 2: soc})), target=90.0)
    out = later_topoffs(goal)
    assert len(out) == blocks
    if blocks:
        assert out[0].end == TUESDAY_6 and out[0].from_soc_pct == 90.0
        assert out[0].battery_kwh == pytest.approx(0.01 * CAPACITY)


def test_a_later_top_off_starts_once_the_car_is_back() -> None:
    # Back from a trip only 20 minutes before the target: the block is cut.
    trips = (EvTrip(MONDAY_6 + timedelta(hours=1), TUESDAY_6 - timedelta(minutes=20), 5.0),)
    journey = EvJourney(trips=trips, targets=(EvLaterTarget(TUESDAY_6, 100.0),),
                        charge_limit_soc_pct=90.0)
    (block,) = later_topoffs(_goal(journey, target=90.0))
    assert block.start == TUESDAY_6 - timedelta(minutes=20)
    assert block.battery_kwh == pytest.approx(0.10 * CAPACITY * (20 / 60) / TOP_OFF_H, rel=1e-3)


def test_a_later_target_already_held_from_an_earlier_one_needs_no_top_off() -> None:
    # 100 % on Monday, no driving, 95 % on Tuesday: the car is still above it.
    journey = EvJourney(targets=(EvLaterTarget(TUESDAY_6, 95.0),), charge_limit_soc_pct=90.0)
    assert later_topoffs(_goal(journey, target=100.0)) == []


async def test_without_targets_above_the_limit_the_plan_is_unchanged() -> None:
    # The same plan with the later target at the limit as without any top-off.
    journey = _journey(_weekly({1: 90, 2: 90}))
    plan = await _plan(_goal(journey, target=90.0), CHEAP_EVENING)
    assert later_topoffs(_goal(journey, target=90.0)) == []
    assert _kwh(plan, MONDAY_17, MONDAY_22) == pytest.approx(18.0, abs=0.2)
    assert _kwh(plan, MONDAY_22, TUESDAY_6) == pytest.approx(0.0, abs=0.05)


# ---------------------------------------------------------------------------
# A car short of its limit by less than one minimum-power step
# ---------------------------------------------------------------------------

# 0.86 kWh short of 90 %, less than one quarter hour at the charger's
# minimum of 4.14 kW (1.035 kWh).
JUST_SHORT = 90.0 - 0.86 / CAPACITY * 100.0
MIN_STEP_KWH = 4.14 / 4
# Tapers from 10 kW at 60 % to 2 kW at the top: near 90 % a quarter hour
# takes a little less than the minimum step.
TAPER = PowerCurve(
    rated_kw=11.0, limits=(None,) * 12 + (10.0, 9.0, 8.0, 6.5, 5.0, 4.0, 3.0, 2.0), any_limit=True)


def _short_goal(journey: bool, curve: PowerCurve | None = None, *, soc: float = JUST_SHORT,
                limit: float = 90.0, target: float = 90.0):
    goal = build_goal_from_parts(
        asset_id="ev1", device_id="cp", capacity_kwh=CAPACITY,
        max_charge_kw=11.0, min_charge_kw=4.14, charge_limit_soc_pct=limit,
        target_soc_pct=target, target_by=MONDAY_6, charge_curve=[],
        current_soc_pct=soc, connected=True, now=NOW, power_curve=curve,
    )
    if journey:
        goal = replace(goal, journey=build_journey(
            _weekly({1: target, 2: target}), {}, _habits(), TZ, start=NOW, after=MONDAY_6,
            end=NOW + timedelta(hours=14), charge_limit_soc_pct=limit))
    return goal


def _charging(plan) -> list:
    return [i for i in plan.intents if i.device_id == "cp" and i.power_kw > 0]


@pytest.mark.parametrize("journey", [True, False], ids=["journey", "no-journey"])
async def test_a_car_short_of_its_limit_by_less_than_a_minimum_step_is_planned(journey: bool) -> None:
    goal = _short_goal(journey)
    assert goal.phase1_required_kwh == pytest.approx(0.86)
    plan = await _plan(goal, CHEAP_NOW, hours=14, step=15)
    assert plan.solve is not None and plan.solve.dropped_car_goals == []
    # One step, the charger told its minimum at least.
    [step] = _charging(plan)
    assert step.power_kw >= 4.14
    # It gets to the target, and at most one minimum step past it.
    assert 0.86 - 0.01 <= _kwh(plan, NOW, MONDAY_6) <= 0.86 + MIN_STEP_KWH
    if journey:
        # Followed over its journey: it stops at its limit.
        assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(0.86, abs=0.01)
        assert step.reserved_kwh == pytest.approx(0.86, abs=0.01)


@pytest.mark.parametrize("journey", [True, False], ids=["journey", "no-journey"])
async def test_a_car_whose_curve_gives_less_than_a_minimum_step_is_planned(journey: bool) -> None:
    plan = await _plan(_short_goal(journey, TAPER), CHEAP_NOW, hours=14, step=15)
    assert plan.solve is not None and plan.solve.dropped_car_goals == []
    steps = _charging(plan)
    # Each step at the curve, below the minimum step; the charger is still
    # told its minimum.
    assert steps and all(s.power_kw >= 4.14 for s in steps)
    assert all((s.reserved_kwh or 0.0) < MIN_STEP_KWH for s in steps)
    assert 0.86 - 0.01 <= _kwh(plan, NOW, MONDAY_6) <= 0.86 + MIN_STEP_KWH
    if journey:
        assert _kwh(plan, NOW, MONDAY_6) == pytest.approx(0.86, abs=0.01)


async def test_a_car_with_learned_extra_energy_short_of_its_limit_is_planned() -> None:
    goal = replace(_short_goal(False), learned_extra_kwh=0.5, learned_value_eur_per_kwh=0.2)
    plan = await _plan(goal, CHEAP_NOW, hours=14, step=15)
    assert all(s.power_kw >= 4.14 for s in _charging(plan))
    assert _kwh(plan, NOW, MONDAY_6) >= 0.86 - 0.01


@pytest.mark.parametrize("journey", [True, False], ids=["journey", "no-journey"])
@pytest.mark.parametrize(("soc", "limit", "target"), [
    (89.99, 90.0, 90.0),        # next to nothing short
    (90.0, 90.0, 90.0),         # at its limit
    (95.0, 90.0, 90.0),         # above limit and target
    (JUST_SHORT, 90.0, 100.0),  # a top-off above the limit follows
    (JUST_SHORT, 100.0, 90.0),  # the limit leaves room
    (89.0, 80.0, 90.0),         # already above its limit, below the target
])
async def test_a_car_at_the_edges_of_limit_and_target_is_planned(journey, soc, limit, target) -> None:
    plan = await _plan(_short_goal(journey, TAPER, soc=soc, limit=limit, target=target),
                       CHEAP_NOW, hours=14, step=15)
    assert plan.solve is not None and plan.solve.dropped_car_goals == []
    # The top-off above the charge limit runs at its own mean power, outside the plan.
    planned = [s for s in _charging(plan) if "ev_mandatory" not in s.binding_constraints]
    assert all(s.power_kw >= 4.14 - 1e-6 for s in planned)


async def test_quarter_hour_steps_solve_in_time() -> None:
    import time

    journey = _journey(_weekly({1: 50, 2: 80, 3: 50}), end_h=72)
    prices = [0.30, 0.25, 0.10, 0.12, 0.35, 0.28] * 12
    began = time.monotonic()
    plan = await _plan(_goal(journey), prices, hours=48, outlook=24, step=15)
    assert time.monotonic() - began < 20
    assert _kwh(plan, NOW, MONDAY_6) >= 7.6


def test_a_journey_survives_the_recorded_plan_inputs() -> None:
    goal = _goal(_journey(_weekly({1: 50, 2: 80})))
    ctx = OptimizationContext(device_states={}, storage_constraints=[], forecasts={},
                              horizon=timedelta(hours=24), ev_charging_goals=[goal], now=NOW)
    again, _site = load_inputs(dump_inputs(ctx))
    assert again.ev_charging_goals[0].journey == goal.journey


# ---------------------------------------------------------------------------
# The server gives a goal its journey
# ---------------------------------------------------------------------------


def _app(habits, weekly, *, in_use: bool = True, lookahead_days: int = 7):
    from types import SimpleNamespace

    async def no_slots(*_a, **_k):
        return []

    learner = SimpleNamespace(habits=habits, in_use=in_use, tz=TZ, plug_in_threshold=0.7,
                              need_quantile=80, reserve_soc_pct=20.0, lookahead_days=lookahead_days)
    return SimpleNamespace(
        _habits_learners={"ev1": learner},
        _ev_assets=[SimpleNamespace(asset_id="ev1", charge_limit_soc_pct=90.0)],
        _ev_weekly_plans={"ev1": weekly}, _ev_day_overrides={}, _car_days=lambda vid, now=None: None,
        _storage=SimpleNamespace(query_savings_slots=no_slots),
    )


# The server builds the journey from the clock: these tests pin it to an
# evening, after the day's learned trip (06:20–17:00), so that trip is over.
# (Before 06:20 it would still be ahead and count as one more trip.)
SERVER_NOW = datetime(2026, 12, 9, 19, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _server_clock(monkeypatch):
    from nornwatt.server import application
    from nornwatt.server.app import ev_plans, ev_sessions, planning

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return SERVER_NOW if tz is None else SERVER_NOW.astimezone(tz)

    for module in (application, ev_plans, ev_sessions, planning):
        monkeypatch.setattr(module, "datetime", _Clock)


async def _applied(app, goal, hours: float = 120.0):
    from nornwatt.server import Application

    (out,) = await Application._apply_learned_habits(
        app, [goal], SERVER_NOW + timedelta(hours=hours), [0.1, 0.3]
    )
    return out


def _future_goal(**kw):
    """A goal for tomorrow 06:00 as seen from the server's (pinned) now."""
    now = SERVER_NOW
    by = (now + timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
    goal = build_goal_from_parts(
        asset_id="ev1", device_id="cp", capacity_kwh=CAPACITY, max_charge_kw=11.0, min_charge_kw=4.14,
        charge_limit_soc_pct=90.0, target_soc_pct=50.0, target_by=by, charge_curve=[],
        current_soc_pct=40.0, connected=True, now=now, **kw,
    )
    return goal, now


async def test_the_server_gives_a_car_with_learned_habits_its_journey() -> None:
    every_day = _weekly(dict.fromkeys(range(1, 8), 50))
    goal, _now = _future_goal()
    out = await _applied(_app(_habits(weekend=True), every_day), goal)
    assert out.journey is not None and out.journey.charge_limit_soc_pct == 90.0
    # Up to the end of the plan (120 h): the trips and the targets of the days in it.
    assert 4 <= len(out.journey.trips) <= 5
    assert 3 <= len(out.journey.targets) <= 4
    assert all(t.by > goal.target_by for t in out.journey.targets)
    # The charger may go beyond the target for them: up to the charge limit.
    assert out.learned_soc_pct == 90.0 and out.stop_soc_pct == 90.0
    assert out.learned_extra_kwh == pytest.approx(0.40 * CAPACITY)
    assert out.learned_value_eur_per_kwh > 0
    # Fewer days to look ahead: a shorter journey.
    short = await _applied(_app(_habits(weekend=True), every_day, lookahead_days=0), goal)
    assert len(short.journey.trips) == 1 and short.journey.targets == ()


async def test_no_journey_without_learned_habits_or_for_a_pv_only_car() -> None:
    every_day = _weekly(dict.fromkeys(range(1, 8), 50))
    goal, _now = _future_goal()
    assert (await _applied(_app(_habits(weekend=True), every_day, in_use=False), goal)).journey is None
    pv_only, _now = _future_goal(pv_only=True)
    assert (await _applied(_app(_habits(weekend=True), every_day), pv_only)).journey is None


async def test_a_journey_soc_reaches_the_target_when_all_of_it_is_mandatory() -> None:
    """A late start merges both phases; the journey's SoC model counts the
    mandatory energy from the current SoC, not only above the charge limit."""
    by = NOW + timedelta(hours=2, minutes=30)
    goal = build_goal_from_parts(
        asset_id="ev1", device_id="cp", capacity_kwh=CAPACITY,
        max_charge_kw=11.0, min_charge_kw=4.14, charge_limit_soc_pct=90.0,
        target_soc_pct=100.0, target_by=by, charge_curve=[],
        current_soc_pct=65.0, connected=True, now=NOW,
    )
    assert goal.phase1_required_kwh == 0.0
    goal = replace(goal, journey=_journey(_weekly({1: 50, 2: 50})))
    plan = await _plan(goal, CHEAP_NOW, step=15)
    at = next(f for f in plan.flows if f.timestep + timedelta(hours=f.hours) >= by)
    assert at.ev_soc_pct["cp"] == pytest.approx(100.0, abs=1.0)


def test_the_vehicle_api_shows_the_real_soc_of_later_targets() -> None:
    from types import SimpleNamespace

    from nornwatt.server import Application

    app = SimpleNamespace(_habits_learners={"ev1": SimpleNamespace(summary=dict)})
    goal = _goal(_topoff_journey(), target=90.0)
    out = Application._vehicle_habits(app, "ev1", goal)
    assert [t["soc_pct"] for t in out["journey"]["targets"]] == [100]
