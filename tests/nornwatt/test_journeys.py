"""Planned journeys and away days of a car (``core/ev/journeys``): the target a
journey sets and how the plan treats the days a car is gone."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from nornwatt.assets.ev import EvDayOverride, EvWeeklyTarget
from nornwatt.assets.loader import (
    CarDays,
    build_journey,
    effective_day_target,
    upcoming_days,
)
from nornwatt.core.ev.day_types import (
    AWAY,
    JOURNEY,
    WORKING_AWAY,
    CalendarMatch,
    DayType,
)
from nornwatt.core.ev.driving_habits import (
    DayRecord,
    DrivingHabits,
    WeekdayHabit,
    likely_arrival,
)
from nornwatt.core.ev.journeys import (
    Consumption,
    JourneyEntry,
    away_dates,
    away_periods,
    consumption,
    find_journeys,
    parse_distance_km,
    plan_journey,
    recent_kwh_per_km,
)

TZ = ZoneInfo("Europe/Berlin")
# Monday 2026-12-21; the journey is on Wednesday.
TODAY = date(2026, 12, 21)
WED = date(2026, 12, 23)
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=TZ)
CAPACITY = 77.0


# ---------------------------------------------------------------------------
# The distance in a title
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("title, km", [
    ("Example 380 km", 380.0),
    ("380km Example", 380.0),
    ("Example 380 KM", 380.0),
    ("Example 12,5 km", 12.5),
    ("Example 12.5km", 12.5),
])
def test_the_distance_is_read_from_a_title(title: str, km: float) -> None:
    assert parse_distance_km(title) == km


@pytest.mark.parametrize("title", [
    "Example 130 km/h",           # a speed
    "Example 5 km²",              # an area
    "Example 5 km2",
    "Example 380 km and 20 km",   # several figures
    "Example 10:30",              # a time
    "Example 2026-12-24",         # a date
    "Example 380",                # a number without a unit
    "Example",                    # nothing
    "Example 0 km",               # no distance
    "A380km",                     # part of a word
])
def test_no_distance_where_a_number_means_something_else(title: str) -> None:
    assert parse_distance_km(title) is None


# ---------------------------------------------------------------------------
# The target of a journey
# ---------------------------------------------------------------------------


def _usual_departure(day: date) -> tuple[str, str]:
    return "07:30", "weekly"


def _usual_arrival(day: date) -> time | None:
    return time(17, 30)


def _span(first: date = WED, last: date | None = None, title: str | None = "Example 100 km",
          start: datetime | None = None, end: datetime | None = None):
    days = {}
    day = first
    while day <= (last or first):
        days[day] = DayType(JOURNEY, "calendar", title, matches=(CalendarMatch(
            owner="household", date=day, day_type=JOURNEY, rule=0, calendar="calendar.example",
            title=title or "", start=start.isoformat() if start else None,
            end=end.isoformat() if end else None),))
        day += timedelta(days=1)
    spans = find_journeys(days.get, TODAY, TODAY + timedelta(days=16), TZ)
    assert len(spans) == 1
    return spans[0], days


SETTING = Consumption(20.0, "setting")


def _plan(span, entry=None, *, reserve=20.0, use=SETTING):
    return plan_journey(span, entry, tz=TZ, capacity_kwh=CAPACITY, reserve_soc_pct=reserve,
                        charge_limit_soc_pct=80.0, consumption=use,
                        usual_departure=_usual_departure, usual_arrival=_usual_arrival)


def test_the_target_is_the_reserve_plus_the_distance_times_the_consumption() -> None:
    span, _ = _span(title="Example 100 km")
    journey = _plan(span)
    # One day: there and back, 200 km × 20 kWh/100 km = 40 kWh = 51.9 % of 77 kWh.
    assert journey.round_trip and journey.round_trip_source == "default"
    assert journey.covered_km == 200.0
    assert journey.need_kwh == pytest.approx(40.0)
    assert journey.need_soc_pct == pytest.approx(20.0 + 40.0 / 77.0 * 100.0)
    assert journey.target_soc_pct == 72.0
    assert not journey.capped
    assert journey.use_kwh == pytest.approx((72.0 - 20.0) / 100.0 * CAPACITY)


def test_a_journey_that_needs_more_than_a_full_battery_is_capped() -> None:
    span, _ = _span(title="Example 380 km")
    journey = _plan(span)
    assert journey.need_soc_pct > 100.0
    assert journey.target_soc_pct == 100.0
    assert journey.capped
    assert "charging on the way will be needed" in (journey.note() or "")


def test_a_journey_just_within_a_full_battery_is_not_capped() -> None:
    # 80 % of 77 kWh = 61.6 kWh = 308 km at 20 kWh/100 km, one way over two days.
    span, _ = _span(first=WED, last=WED + timedelta(days=1), title="Example 308 km")
    journey = _plan(span)
    assert not journey.round_trip
    assert journey.target_soc_pct == 100.0
    assert not journey.capped


def test_a_journey_over_several_days_is_one_way_unless_entered() -> None:
    span, _ = _span(first=WED, last=WED + timedelta(days=2), title="Example 100 km")
    assert _plan(span).covered_km == 100.0
    entered = _plan(span, JourneyEntry(round_trip=True))
    assert entered.covered_km == 200.0 and entered.round_trip_source == "entered"


def test_a_journey_without_a_distance_is_incomplete_until_one_is_entered() -> None:
    span, _ = _span(title="Example")
    assert not _plan(span).complete
    assert _plan(span).target_soc_pct is None
    entered = _plan(span, JourneyEntry(distance_km=50.0))
    assert entered.complete and entered.distance_source == "entered"
    assert entered.target_soc_pct == 46.0   # 20 + 20 kWh / 77 kWh


def test_the_departure_is_the_events_start_else_the_usual_one_else_as_entered() -> None:
    start = datetime(2026, 12, 23, 6, 15, tzinfo=TZ)
    timed, _ = _span(start=start, end=datetime(2026, 12, 23, 21, 0, tzinfo=TZ))
    journey = _plan(timed)
    assert (journey.hhmm, journey.departure_source) == ("06:15", "event")
    assert journey.back == datetime(2026, 12, 23, 21, 0, tzinfo=TZ)
    all_day, _ = _span()
    journey = _plan(all_day)
    assert (journey.hhmm, journey.departure_source) == ("07:30", "weekly")
    assert journey.back == datetime(2026, 12, 23, 17, 30, tzinfo=TZ)
    entered = _plan(timed, JourneyEntry(departure="05:00"))
    assert (entered.hhmm, entered.departure_source) == ("05:00", "entered")


def _records(days: int, kwh: float = 15.0, km: float = 100.0) -> list[DayRecord]:
    return [DayRecord(day=TODAY - timedelta(days=k + 1), kwh=kwh, km=km, source="soc")
            for k in range(days)]


def test_the_consumption_comes_from_the_recent_days_else_learned_else_the_setting() -> None:
    assert recent_kwh_per_km(_records(4), TODAY) is None
    assert recent_kwh_per_km(_records(5), TODAY) == (pytest.approx(0.15), 5)
    assert consumption(recent_kwh_per_km(_records(5), TODAY), 0.18, 20.0) == \
        Consumption(pytest.approx(15.0), "recent", 5)
    assert consumption(None, 0.18, 20.0) == Consumption(pytest.approx(18.0), "learned")
    assert consumption(None, None, 22.0) == Consumption(22.0, "setting")


def test_old_days_and_short_drives_do_not_count_for_the_recent_consumption() -> None:
    old = [DayRecord(day=TODAY - timedelta(days=40 + k), kwh=30.0, km=100.0, source="soc")
           for k in range(10)]
    short = [DayRecord(day=TODAY - timedelta(days=k + 1), kwh=1.0, km=4.0, source="soc")
             for k in range(10)]
    assert recent_kwh_per_km(old + short, TODAY) is None


# ---------------------------------------------------------------------------
# A day's target: override, journey, weekly plan
# ---------------------------------------------------------------------------

WEEKLY = {wd: EvWeeklyTarget(weekday=wd, enabled=True, target_soc_pct=60.0, target_by="07:00")
          for wd in range(1, 8)}


def _car_days(days: dict[date, DayType], entries: dict[date, JourneyEntry] | None = None) -> CarDays:
    spans = find_journeys(days.get, TODAY, TODAY + timedelta(days=16), TZ)
    journeys = {s.first: _plan(s, (entries or {}).get(s.first)) for s in spans}
    periods = away_periods(days.get, journeys.values(), TODAY, TODAY + timedelta(days=16), TZ,
                           usual_departure=_usual_departure, usual_arrival=_usual_arrival)
    return CarDays(days.get, journeys=journeys, away=periods,
                   away_days=frozenset(away_dates(periods, journeys)))


def test_a_journey_sets_the_target_of_its_day() -> None:
    _, days = _span(title="Example 100 km")
    assert effective_day_target(WEEKLY, {}, WED, _car_days(days)) == (72.0, "07:30", "journey")


def test_a_day_override_and_a_skip_win_over_the_journey() -> None:
    _, days = _span(title="Example 100 km")
    car = _car_days(days)
    override = {WED: EvDayOverride(date=WED, skip=False, target_soc_pct=90.0, target_by="06:00")}
    assert effective_day_target(WEEKLY, override, WED, car) == (90.0, "06:00", "override")
    skip = {WED: EvDayOverride(date=WED, skip=True)}
    assert effective_day_target(WEEKLY, skip, WED, car) is None
    # An override of the SoC only keeps the journey's departure.
    half = {WED: EvDayOverride(date=WED, skip=False, target_soc_pct=90.0)}
    assert effective_day_target(WEEKLY, half, WED, car) == (90.0, "07:30", "override")


def test_an_incomplete_journey_follows_the_template_of_its_day_type() -> None:
    _, days = _span(title="Example")
    assert effective_day_target(WEEKLY, {}, WED, _car_days(days)) == (60.0, "07:00", "weekly")


def test_without_journeys_or_away_days_a_day_is_as_before() -> None:
    days = {WED: DayType(WORKING_AWAY, "default")}
    car = _car_days(days)
    assert not car.journeys and not car.away
    assert effective_day_target(WEEKLY, {}, WED, car) == effective_day_target(WEEKLY, {}, WED, None)
    entry = upcoming_days(_asset(), WEEKLY, {}, now=NOW, days=4, car_days=car)[2]
    assert entry["source"] == "weekly" and entry["journey"] is None and not entry["away"]


def _asset():
    from nornwatt.assets.ev import EvChargingAsset
    return EvChargingAsset(asset_id="car", device_id="charger", label="Car", capacity_kwh=CAPACITY,
                           max_charge_kw=11.0, timezone="Europe/Berlin")


def test_the_upcoming_days_show_the_journey() -> None:
    _, days = _span(title="Example 100 km")
    entry = upcoming_days(_asset(), WEEKLY, {}, now=NOW, days=4, car_days=_car_days(days))[2]
    assert entry["source"] == "journey" and entry["target_soc_pct"] == 72.0
    assert entry["journey"]["covered_km"] == 200.0


# ---------------------------------------------------------------------------
# Away over several days
# ---------------------------------------------------------------------------


def _habits() -> DrivingHabits:
    days = {wd: WeekdayHabit(weekday=wd, days=8, pooled=False, mean_kwh=10.0, p50_kwh=10.0,
                             p80_kwh=10.0, p95_kwh=10.0, departure="07:00", arrival="17:30",
                             observed_days=8, plugged_days=8) for wd in range(1, 8)}
    return DrivingHabits(fitted_at=NOW.isoformat(), days=56, first_day=None, last_day=None,
                         weekdays=days, confident=True)


def _away(first: date, last: date) -> dict[date, DayType]:
    days = {}
    day = first
    while day <= last:
        days[day] = DayType(AWAY, "manual")
        day += timedelta(days=1)
    return days


def test_days_away_have_no_target_no_trip_and_the_car_is_back_at_their_end() -> None:
    days = _away(TODAY + timedelta(days=1), TODAY + timedelta(days=3))   # Tue to Thu
    car = _car_days(days)
    (period,) = car.away
    assert period.leave == datetime(2026, 12, 22, 7, 30, tzinfo=TZ)
    assert period.back == datetime(2026, 12, 24, 17, 30, tzinfo=TZ)
    for k in (1, 2, 3):
        assert effective_day_target(WEEKLY, {}, TODAY + timedelta(days=k), car) is None
    assert effective_day_target(WEEKLY, {}, TODAY + timedelta(days=4), car) is not None
    journey = build_journey(
        WEEKLY, {}, _habits(), TZ, start=NOW.astimezone(UTC), after=NOW.astimezone(UTC),
        end=NOW.astimezone(UTC) + timedelta(days=6), charge_limit_soc_pct=80.0, days=car,
    )
    # Nothing learned is expected once it is gone, and nothing after it is counted on.
    gone = [t for t in journey.trips if t.depart >= period.leave]
    assert [t.use_kwh for t in gone] == [0.0] and not gone[0].plugged
    assert all(t.by <= period.leave for t in journey.targets)


def test_an_away_car_is_expected_back_at_the_end_with_its_reserve() -> None:
    days = _away(TODAY, TODAY + timedelta(days=2))   # Mon to Wed, gone now
    (period,) = _car_days(days).away
    walk = likely_arrival(
        _habits(), NOW, TZ, 60.0, CAPACITY, until=NOW + timedelta(days=5), threshold=0.7,
        away=[(period.leave, period.back)], back_soc_pct=20.0,
    )
    assert walk.arrival is not None and walk.arrival.for_return
    assert walk.arrival.at == period.back
    assert walk.arrival.soc_pct == 20.0
    # A lower SoC than the reserve stays.
    low = likely_arrival(
        _habits(), NOW, TZ, 12.0, CAPACITY, until=NOW + timedelta(days=5), threshold=0.7,
        away=[(period.leave, period.back)], back_soc_pct=20.0,
    )
    assert low.arrival is not None and low.arrival.soc_pct <= 12.0


def test_an_away_car_back_after_the_horizon_is_not_expected() -> None:
    days = _away(TODAY, TODAY + timedelta(days=6))
    (period,) = _car_days(days).away
    walk = likely_arrival(
        _habits(), NOW, TZ, 60.0, CAPACITY, until=NOW + timedelta(days=2), threshold=0.7,
        away=[(period.leave, period.back)], back_soc_pct=20.0,
    )
    assert walk.arrival is None


def test_a_journey_over_several_days_is_one_trip_and_its_later_days_are_away() -> None:
    start = datetime(2026, 12, 23, 6, 0, tzinfo=TZ)
    end = datetime(2026, 12, 25, 19, 0, tzinfo=TZ)
    _, days = _span(first=WED, last=WED + timedelta(days=2), title="Example 200 km",
                    start=start, end=end)
    car = _car_days(days)
    journey = car.journeys[WED]
    assert not journey.round_trip
    assert car.away_days == {WED + timedelta(days=1), WED + timedelta(days=2)}
    assert effective_day_target(WEEKLY, {}, WED, car)[2] == "journey"
    assert effective_day_target(WEEKLY, {}, WED + timedelta(days=1), car) is None
    plan = build_journey(
        WEEKLY, {}, _habits(), TZ, start=NOW.astimezone(UTC), after=NOW.astimezone(UTC),
        end=NOW.astimezone(UTC) + timedelta(days=7), charge_limit_soc_pct=80.0, days=car,
    )
    trips = [t for t in plan.trips if start <= t.depart < end]
    assert len(trips) == 1
    assert trips[0].arrive == end and trips[0].use_kwh == pytest.approx(journey.use_kwh, abs=1e-3)
    # The night after it is back is planned again.
    assert any(t.by > end for t in plan.targets)


# ---------------------------------------------------------------------------
# The server: from a calendar event to the car's target and its car page
# ---------------------------------------------------------------------------


def _server(matches=(), entries=None, *, learner=None):
    from types import SimpleNamespace

    from nornwatt.assets.loader import vehicle_assets
    from nornwatt.core.device_model import DeviceCategory, DeviceSpec
    from nornwatt.core.ev.day_types import DayTypeResolver
    from nornwatt.server import Application

    vehicle = DeviceSpec(id="ev1", category=DeviceCategory.VEHICLE, type="homeassistant_vehicle",
                         params={"capacity_kwh": CAPACITY, "charge_limit_soc_pct": 80.0,
                                 "max_charge_kw": 11.0, "timezone": "Europe/Berlin",
                                 "habits_learning": {"journey_kwh_per_100km": 18.0}})
    charger = DeviceSpec(id="cp", category=DeviceCategory.CHARGER, type="openwb_mqtt",
                         params={"max_power_kw": 11.0, "default_vehicle": "ev1"})
    resolver = DayTypeResolver()
    resolver.set_calendar(matches)
    asset = vehicle_assets({"ev1": vehicle})["ev1"]
    sessions = SimpleNamespace(status=lambda vid: {"charger_id": "cp", "state": "default"})
    app = SimpleNamespace(
        _day_types=resolver, _ev_day_type_targets={}, _ev_assets=[asset],
        _habits_learners={"ev1": learner} if learner else {}, _ev_journeys={"ev1": entries or {}},
        _ev_weekly_plans={"ev1": WEEKLY}, _ev_day_overrides={}, _ev_left_soc={},
        _optimizer=SimpleNamespace(step_minutes=15), _ev_feasibility_margin=1.2,
        _fleet=SimpleNamespace(vehicles={"ev1": vehicle}, chargers={"cp": charger},
                               sessions=sessions, with_power_curve=lambda a: a),
    )
    for name in ("_car_days", "_reserve_soc_pct", "_journey_settings", "_journey_consumption",
                 "_journey_times", "_journeys_json", "_expected_target", "_override_deadlines"):
        setattr(app, name, getattr(Application, name).__get__(app))
    return app, asset


def _match(day: date, title: str, day_type: str = JOURNEY) -> CalendarMatch:
    return CalendarMatch(owner="household", date=day, day_type=day_type, rule=0,
                         calendar="calendar.example", title=title)


def test_a_calendar_journey_sets_the_cars_target_and_the_car_page_explains_it() -> None:
    app, asset = _server([_match(WED, "Example 380 km")], entries={WED: JourneyEntry(round_trip=False)})
    days = app._car_days("ev1", NOW)
    # 380 km one way (entered) × 18 kWh/100 km (the setting) = 68.4 kWh: 20 % + 88.8 %.
    assert effective_day_target(WEEKLY, {}, WED, days) == (100.0, "07:00", "journey")
    (item,) = app._journeys_json(asset, 40.0, NOW)
    assert item["consumption"] == {"kwh_per_100km": 18.0, "source": "setting", "days": 0}
    assert item["covered_km"] == 380.0 and item["round_trip_source"] == "entered"
    assert item["capped"] and item["target_soc_pct"] == 100.0
    assert item["day_source"] == "journey"
    # 60 % of 77 kWh at 11 kW: 4.2 h, with about 43 h left.
    assert item["reach"]["reachable"] and item["reach"]["hours_needed"] == pytest.approx(4.2)


def test_an_incomplete_journey_asks_for_its_distance() -> None:
    app, asset = _server([_match(WED, "Example")])
    (item,) = app._journeys_json(asset, 40.0, NOW)
    assert not item["complete"] and item["distance_km"] is None and item["day_source"] == "weekly"


def test_no_session_is_expected_while_the_car_is_away() -> None:
    from nornwatt.core.models import DeviceState
    from nornwatt.server import Application

    away = [_match(TODAY + timedelta(days=k), "Example", AWAY) for k in range(3)]
    app, asset = _server(away)
    state = {"ev1": DeviceState(device_id="ev1", soc_pct=55.0)}
    now = NOW.astimezone(UTC)
    # Back on Wednesday at the evening, after a two-day horizon: nothing expected.
    assert Application._expected_sessions(app, [asset], state, set(), now + timedelta(hours=24),
                                          now=now) == []
    assert app._expected_why["ev1"]["reason"] == "away"
    # With a longer horizon: from its return, with its reserve.
    (goal,) = Application._expected_sessions(app, [asset], state, set(),
                                             now + timedelta(hours=72), now=now)
    assert goal.expected_basis == "return"
    assert goal.available_from == datetime(2026, 12, 23, 18, 0, tzinfo=TZ)
    assert goal.current_soc_pct == 20.0


def test_a_journey_under_way_keeps_the_car_away_until_it_is_back() -> None:
    from nornwatt.core.models import DeviceState
    from nornwatt.server import Application

    # Monday 06:00 to Wednesday 19:00; it is Tuesday noon (and then Wednesday).
    start, end = "2026-12-21T06:00:00+01:00", "2026-12-23T19:00:00+01:00"
    matches = [CalendarMatch(owner="household", date=TODAY + timedelta(days=k), day_type=JOURNEY,
                             rule=0, calendar="calendar.example", title="Example 200 km",
                             start=start, end=end) for k in range(3)]
    app, asset = _server(matches)
    state = {"ev1": DeviceState(device_id="ev1", soc_pct=55.0)}
    tue, wed = TODAY + timedelta(days=1), TODAY + timedelta(days=2)
    for now in (NOW + timedelta(days=1), NOW + timedelta(days=2)):
        days = app._car_days("ev1", now)
        # Departed: no target of its own and not on the car page, but away.
        assert days.journeys == {} and app._journeys_json(asset, 40.0, now) == []
        assert {tue, wed} <= days.away_days
        assert effective_day_target(WEEKLY, {}, wed, days) is None
        utc = now.astimezone(UTC)
        (goal,) = Application._expected_sessions(app, [asset], state, set(),
                                                 utc + timedelta(hours=72), now=utc)
        assert goal.expected_basis == "return"
        assert goal.available_from == datetime.fromisoformat(end)
        assert goal.current_soc_pct == 20.0
    # The day after it is back is a usual day again.
    assert TODAY + timedelta(days=3) not in app._car_days("ev1", NOW + timedelta(days=3)).away_days
