"""Day types (core/ev/day_types): people, public holidays, cars, habits and targets per day type.

A neutral example household: Alex works Monday to Friday with the holidays of
Bavaria (DE-BY), Robin works Tuesday to Saturday with those of Zurich (CH-ZH),
and both share the car ``ev1``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from helpers.fleet_app import fleet_app

from nornwatt.assets.ev import EvChargingAsset, EvDayOverride, EvWeeklyTarget
from nornwatt.assets.loader import (
    CarDays,
    build_journey,
    effective_day_target,
    upcoming_days,
)
from nornwatt.core.ev.day_types import (
    AWAY,
    DAY_OFF,
    HOME_OFFICE,
    HOUSEHOLD,
    JOURNEY,
    PUBLIC_HOLIDAY,
    WORKING_AWAY,
    DayType,
    DayTypeResolver,
    DayTypeTarget,
    car_owner,
    day_type_targets,
    parse_people,
    parse_weekdays,
    person_owner,
)
from nornwatt.core.ev.driving_habits import DayRecord, DrivingHabits, fit_habits

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)

PEOPLE = [
    {"id": "alex", "name": "Alex", "holiday_country": "DE", "holiday_region": "BY", "cars": ["ev1"]},
    {"id": "robin", "name": "Robin", "working_weekdays": ["tue-sat"], "holiday_country": "CH",
     "holiday_region": "ZH", "cars": ["ev1"]},
]


def _resolver(entries=None, people=PEOPLE) -> DayTypeResolver:
    return DayTypeResolver(parse_people(people), entries if entries is not None else {})


# ---------------------------------------------------------------------------
# People and the resolver
# ---------------------------------------------------------------------------


def test_working_weekdays_parse_names_ranges_and_default() -> None:
    assert parse_weekdays(None) == {1, 2, 3, 4, 5}
    assert parse_weekdays([]) == {1, 2, 3, 4, 5}
    assert parse_weekdays(["tue-sat"]) == {2, 3, 4, 5, 6}
    assert parse_weekdays(["fri-mon", "wed"]) == {5, 6, 7, 1, 3}
    assert parse_weekdays(["mon-sun"]) == set(range(1, 8))


def test_two_people_get_the_holidays_of_their_own_region() -> None:
    r = _resolver()
    epiphany = date(2027, 1, 6)       # Wednesday: Bavaria, not Zurich
    labour_day = date(2027, 5, 1)     # Saturday: Zurich, and Robin works Saturdays
    assert r.for_person("alex", epiphany).type == PUBLIC_HOLIDAY
    assert r.for_person("alex", epiphany).source == "holiday"
    assert r.for_person("robin", epiphany) == DayType(WORKING_AWAY, "default")
    assert r.for_person("robin", labour_day).type == PUBLIC_HOLIDAY
    assert r.for_person("alex", labour_day) is None            # not a working day for Alex


def test_a_person_with_other_working_weekdays() -> None:
    r = _resolver()
    saturday, monday = date(2026, 12, 12), date(2026, 12, 14)
    assert r.for_person("robin", saturday).type == WORKING_AWAY
    assert r.for_person("robin", monday) is None
    assert r.for_person("alex", saturday) is None
    assert r.for_person("alex", monday).type == WORKING_AWAY


def test_a_holiday_on_a_day_off_changes_nothing_and_past_years_have_holidays() -> None:
    r = _resolver()
    assert r.for_person("alex", date(2029, 1, 6)) is None     # Epiphany on a Saturday
    assert r.for_person("alex", date(2021, 1, 6)).type == PUBLIC_HOLIDAY


def test_a_manual_entry_comes_before_holiday_and_default() -> None:
    day, holiday = date(2026, 12, 15), date(2027, 1, 6)
    r = _resolver({person_owner("alex"): {day: HOME_OFFICE, holiday: WORKING_AWAY}})
    assert r.for_person("alex", day) == DayType(HOME_OFFICE, "manual")
    assert r.for_person("alex", holiday) == DayType(WORKING_AWAY, "manual")


def test_a_shared_car_commutes_as_soon_as_one_of_its_people_works_away() -> None:
    tuesday = date(2026, 12, 15)
    r = _resolver({person_owner("alex"): {tuesday: HOME_OFFICE}})
    assert r.for_car("ev1", tuesday) == DayType(WORKING_AWAY, "people", "Robin")
    r = _resolver({person_owner("alex"): {tuesday: HOME_OFFICE},
                   person_owner("robin"): {tuesday: DAY_OFF}})
    assert r.for_car("ev1", tuesday) == DayType(HOME_OFFICE, "people", "Alex")


def test_a_car_takes_its_peoples_type_in_the_fixed_order() -> None:
    tuesday = date(2026, 12, 15)
    r = _resolver({person_owner("alex"): {tuesday: DAY_OFF},
                   person_owner("robin"): {tuesday: PUBLIC_HOLIDAY}})
    assert r.for_car("ev1", tuesday).type == PUBLIC_HOLIDAY
    r = _resolver({person_owner("alex"): {tuesday: HOME_OFFICE},
                   person_owner("robin"): {tuesday: JOURNEY}})
    assert r.for_car("ev1", tuesday).type == JOURNEY


def test_the_cars_own_entry_and_the_household_away_come_first() -> None:
    tuesday, wednesday = date(2026, 12, 15), date(2026, 12, 16)
    r = _resolver({HOUSEHOLD: {tuesday: AWAY, wednesday: AWAY},
                   car_owner("ev1"): {wednesday: HOME_OFFICE}})
    assert r.for_car("ev1", tuesday) == DayType(AWAY, "household")
    assert r.for_car("ev1", wednesday) == DayType(HOME_OFFICE, "manual")
    assert r.for_car("ev2", tuesday) == DayType(AWAY, "household")   # a car without people


def test_no_people_and_no_entries_type_nothing() -> None:
    r = DayTypeResolver([], {})
    assert r.car_function("ev1") is None
    assert r.for_car("ev1", date(2026, 12, 15)) is None


# ---------------------------------------------------------------------------
# Habits per day type
# ---------------------------------------------------------------------------

def _week_records(weeks: int, typed: dict[date, str], first: date = date(2026, 9, 7)) -> dict[date, DayRecord]:
    """Weekdays: 14 kWh, out 07:00 to 17:30 (working away); home office days
    4 kWh, out 12:30 to 13:30; weekends 5 kWh at 10:00."""
    out = {}
    for k in range(weeks * 7):
        day = first + timedelta(days=k)
        t = typed.get(day, WORKING_AWAY if day.isoweekday() <= 5 else None)
        if t == HOME_OFFICE:
            kwh, dep, arr = 4.0, 12 * 60 + 30, 13 * 60 + 30
        elif t == WORKING_AWAY:
            kwh, dep, arr = 14.0, 7 * 60, 17 * 60 + 30
        else:
            kwh, dep, arr = 5.0, 10 * 60, 12 * 60
        out[day] = DayRecord(day=day, kwh=kwh, source="soc", departure_min=dep, arrival_min=arr,
                             plugged_evening=True, day_type=t)
    return out


def test_home_office_days_are_learned_apart_from_the_commuting_days() -> None:
    tuesdays = [date(2026, 9, 8) + timedelta(weeks=k) for k in range(8)]
    typed = {d: HOME_OFFICE for d in tuesdays[:4]}
    habits = fit_habits(_week_records(8, typed), TZ, NOW)
    commute = habits.by_type[WORKING_AWAY][2]
    office = habits.by_type[HOME_OFFICE][2]
    assert (commute.p50_kwh, commute.departure, commute.days) == (14.0, "07:00", 4)
    assert (office.p50_kwh, office.departure, office.days) == (4.0, "12:30", 4)
    # The weekday model still holds both (as before day types).
    assert habits.weekdays[2].days == 8
    assert habits.habit_on(tuesdays[0], HOME_OFFICE) is office
    assert habits.habit_on(tuesdays[0], WORKING_AWAY) is commute
    assert habits.habit_on(tuesdays[0]) is habits.weekdays[2]


def test_too_few_days_fall_back_to_the_day_type_then_the_weekday() -> None:
    # Home office: two Tuesdays and one Thursday: none has 3 of its own weekday.
    typed = {date(2026, 9, 8): HOME_OFFICE, date(2026, 9, 15): HOME_OFFICE,
             date(2026, 9, 10): HOME_OFFICE}
    habits = fit_habits(_week_records(6, typed), TZ, NOW)
    assert HOME_OFFICE not in habits.by_type
    assert habits.resolve(date(2026, 12, 15), HOME_OFFICE) == (habits.types[HOME_OFFICE], "type")
    # Only two home office days: a habit from those few days, with a wide
    # spread (its busiest day as P80, the P95 of working days as P95).
    typed = {date(2026, 9, 8): HOME_OFFICE, date(2026, 9, 15): HOME_OFFICE}
    records = _week_records(6, typed)
    records[date(2026, 9, 15)].kwh = 9.0
    habits = fit_habits(records, TZ, NOW)
    few = habits.types[HOME_OFFICE]
    assert habits.resolve(date(2026, 12, 15), HOME_OFFICE) == (few, "type")
    assert (few.few_days, few.departure, few.p50_kwh, few.p80_kwh, few.p95_kwh) == \
        (True, "12:30", 6.5, 9.0, 14.0)
    # One home office day: the weekday model.
    typed = {date(2026, 9, 8): HOME_OFFICE}
    habits = fit_habits(_week_records(6, typed), TZ, NOW)
    assert habits.resolve(date(2026, 12, 15), HOME_OFFICE) == (habits.weekdays[2], "weekday")
    # A public holiday or day off without learned days: no trip.
    assert habits.resolve(date(2026, 12, 15), PUBLIC_HOLIDAY) == (None, "none")
    assert habits.resolve(date(2026, 12, 15), DAY_OFF) == (None, "none")


def test_a_type_weekday_without_departure_takes_the_types_and_keeps_its_trip() -> None:
    records = _week_records(8, {})
    tuesdays = [date(2026, 9, 8) + timedelta(weeks=k) for k in range(8)]
    for d in tuesdays[:6]:            # seen leaving on only 2 of 8 Tuesdays
        records[d].departure_min = None
    habits = fit_habits(records, TZ, NOW)
    tue = habits.by_type[WORKING_AWAY][2]
    assert (tue.departure, tue.arrival, tue.p50_kwh) == ("07:00", "17:30", 14.0)
    assert tue.origin == {"departure": "type"}
    # The weekday model takes it from its kind of day.
    assert (habits.weekdays[2].departure, habits.weekdays[2].origin) == ("07:00", {"departure": "kind"})
    assert habits.weekdays[3].origin == {}
    # Three seen departures (fewer than half the days) while it drives: its own.
    records[tuesdays[5]].departure_min = 7 * 60
    assert fit_habits(records, TZ, NOW).by_type[WORKING_AWAY][2].origin == {}


def test_a_type_weekday_without_arrival_takes_the_types_and_keeps_its_trip() -> None:
    records = _week_records(4, {})
    for r in records.values():
        if r.weekday == 1:
            r.arrival_min = None
    habits = fit_habits(records, TZ, NOW)
    mon = habits.by_type[WORKING_AWAY][1]
    assert (mon.departure, mon.arrival, mon.origin) == ("07:00", "17:30", {"arrival": "type"})
    start = datetime(2026, 12, 20, 20, tzinfo=TZ)       # Sunday evening
    journey = build_journey(WEEKLY, {}, habits, TZ, start=start, after=start,
                            end=start + timedelta(days=1), charge_limit_soc_pct=100.0,
                            days=_days({date(2026, 12, 21): DayType(WORKING_AWAY, "default")}))
    (trip,) = journey.trips
    assert trip.arrive.astimezone(TZ).strftime("%H:%M") == "17:30"


def test_a_day_type_on_which_the_car_rarely_drives_borrows_no_trip() -> None:
    tuesdays = [date(2026, 9, 8) + timedelta(weeks=k) for k in range(4)]
    records = _week_records(4, {d: HOME_OFFICE for d in tuesdays})
    for d in tuesdays:                 # stays home: no departure, no energy
        records[d].departure_min = records[d].arrival_min = None
        records[d].kwh = 0.2
    habits = fit_habits(records, TZ, NOW)
    office = habits.by_type[HOME_OFFICE][2]
    assert (office.departure, office.arrival, office.origin) == (None, None, {})
    # Seen leaving once in four: still mostly at home, no departure.
    records[tuesdays[0]].departure_min, records[tuesdays[0]].arrival_min = 9 * 60, 10 * 60
    assert fit_habits(records, TZ, NOW).by_type[HOME_OFFICE][2].departure is None
    assert habits.types[HOME_OFFICE].departure is None
    # A day off without days of its own still has no trip.
    assert habits.resolve(date(2026, 12, 15), DAY_OFF) == (None, "none")


def test_a_type_without_observed_evenings_takes_the_plug_in_share_from_its_kind() -> None:
    tuesdays = [date(2026, 9, 8) + timedelta(weeks=k) for k in range(4)]
    records = _week_records(4, {d: HOME_OFFICE for d in tuesdays})
    for r in records.values():
        r.plugged_evening = False if r.day_type == WORKING_AWAY else r.plugged_evening
    for d in tuesdays:
        records[d].plugged_evening = None
        records[d].departure_min = records[d].arrival_min = None
    habits = fit_habits(records, TZ, NOW)
    office = habits.types[HOME_OFFICE]
    assert (office.plug_in_share, office.origin["plug_in_share"]) == (0.0, "kind")
    assert office.drives_share is None
    # Its energy (4 kWh: it drives) brings the times along, from the kind.
    assert (office.origin["departure"], office.p50_kwh) == ("kind", 4.0)


def test_replay_every_working_day_of_the_coming_week_has_a_trip() -> None:
    """The shape of a live history: 18 working days over five weeks, the
    working Tuesdays seen leaving once in three, no arrival on Mondays."""
    first = date(2026, 11, 16)                       # Monday
    office = {first + timedelta(days=k) for k in (0, 1, 8, 16, 24, 31, 32)}
    records = _week_records(5, {d: HOME_OFFICE for d in office}, first=first)
    working_tuesdays = [r for r in records.values() if r.weekday == 2 and r.day_type == WORKING_AWAY]
    for r in working_tuesdays[1:]:
        r.departure_min = None
    for r in records.values():
        if r.weekday == 1:
            r.arrival_min = None
    habits = fit_habits(records, TZ, NOW)
    assert sum(1 for r in records.values() if r.day_type == WORKING_AWAY) == 18
    assert len(working_tuesdays) == 3
    week = [date(2026, 12, 21) + timedelta(days=k) for k in range(5)]
    start = datetime(2026, 12, 20, 20, tzinfo=TZ)
    journey = build_journey(WEEKLY, {}, habits, TZ, start=start, after=start,
                            end=start + timedelta(days=5), charge_limit_soc_pct=100.0,
                            days=_days({d: DayType(WORKING_AWAY, "default") for d in week}))
    assert [t.depart.astimezone(TZ).date() for t in journey.trips] == week


def test_replay_departures_on_fewer_than_half_of_all_days_still_give_every_working_day_a_trip() -> None:
    """Departures seen on fewer than half of the days at every level (8 of the
    18 working days, the working Tuesdays once in three, 8 of 25 days Monday to
    Friday): the times that were seen still give each working day its trip."""
    first = date(2026, 11, 16)                       # Monday
    office = {first + timedelta(days=k) for k in (0, 1, 8, 16, 24, 31, 32)}
    records = _week_records(5, {d: HOME_OFFICE for d in office}, first=first)
    working = sorted((r for r in records.values() if r.day_type == WORKING_AWAY), key=lambda r: r.day)
    tuesdays = [r for r in working if r.weekday == 2]
    keep = {tuesdays[0].day} | {r.day for r in [w for w in working if w.weekday != 2][:7]}
    for r in records.values():
        if r.weekday <= 5 and r.day not in keep:      # Monday to Friday: 8 of 25 seen
            r.departure_min = None
    habits = fit_habits(records, TZ, NOW)
    assert (len(working), len(tuesdays), sum(1 for r in working if r.departure_min is not None)) == (18, 3, 8)
    alone, tue = habits.types[WORKING_AWAY], habits.by_type[WORKING_AWAY][2]
    assert (alone.departure, alone.origin) == ("07:00", {})
    assert (tue.departure, tue.origin) == ("07:00", {"departure": "type"})
    week = [date(2026, 12, 21) + timedelta(days=k) for k in range(5)]
    start = datetime(2026, 12, 20, 20, tzinfo=TZ)
    journey = build_journey(WEEKLY, {}, habits, TZ, start=start, after=start,
                            end=start + timedelta(days=5), charge_limit_soc_pct=100.0,
                            days=_days({d: DayType(WORKING_AWAY, "default") for d in week}))
    assert [t.depart.astimezone(TZ).date() for t in journey.trips] == week


def test_days_away_are_not_learned() -> None:
    away = date(2026, 9, 8)
    records = _week_records(4, {away: AWAY})
    records[away].kwh = 80.0
    habits = fit_habits(records, TZ, NOW)
    assert records[away].excluded
    assert habits.weekdays[2].p95_kwh == 14.0


def test_habits_without_day_types_are_the_same_and_old_models_load() -> None:
    plain = _week_records(4, {})
    for r in plain.values():
        r.day_type = None
    habits = fit_habits(plain, TZ, NOW)
    assert habits.by_type == {} and habits.types == {}
    old = habits.to_dict()
    del old["by_type"], old["types"]
    for v in old["weekdays"].values():
        del v["day_type"], v["origin"], v["few_days"]
    loaded = DrivingHabits.from_dict(old)
    assert loaded.weekdays == habits.weekdays
    assert DrivingHabits.from_dict(habits.to_dict()) == habits


# ---------------------------------------------------------------------------
# Targets and journeys
# ---------------------------------------------------------------------------

WEEKLY = {wd: EvWeeklyTarget(weekday=wd, enabled=True, target_soc_pct=80.0, target_by="07:00")
          for wd in range(1, 8)}


def _days(types: dict[date, DayType], templates=None) -> CarDays:
    return CarDays(types.get, day_type_targets(templates))


def test_precedence_override_then_day_type_then_weekly() -> None:
    tue, wed, thu = date(2026, 12, 15), date(2026, 12, 16), date(2026, 12, 17)
    days = _days({tue: DayType(HOME_OFFICE, "manual"), wed: DayType(HOME_OFFICE, "manual"),
                  thu: DayType(WORKING_AWAY, "default")})
    overrides = {wed: EvDayOverride(date=wed, skip=False, target_soc_pct=60.0, target_by="09:00")}
    assert effective_day_target(WEEKLY, overrides, tue, days) is None          # home office: none
    assert effective_day_target(WEEKLY, overrides, wed, days) == (60.0, "09:00", "override")
    assert effective_day_target(WEEKLY, overrides, thu, days) == (80.0, "07:00", "weekly")
    custom = _days({tue: DayType(HOME_OFFICE, "manual")},
                   {HOME_OFFICE: DayTypeTarget(HOME_OFFICE, "target", 50.0, "12:00")})
    assert effective_day_target(WEEKLY, {}, tue, custom) == (50.0, "12:00", "day_type")
    assert effective_day_target(WEEKLY, {}, tue, None) == (80.0, "07:00", "weekly")


def _habits_with_types() -> DrivingHabits:
    tuesdays = [date(2026, 9, 8) + timedelta(weeks=k) for k in range(8)]
    return fit_habits(_week_records(8, {d: HOME_OFFICE for d in tuesdays[:4]}), TZ, NOW)


def test_a_public_holiday_on_a_working_day_has_no_commute_and_no_target() -> None:
    habits = _habits_with_types()
    r = _resolver()
    days = CarDays(lambda d: r.for_car("ev1", d), day_type_targets(None))
    start = datetime(2027, 5, 5, 20, tzinfo=TZ)         # Wednesday evening
    journey = build_journey(WEEKLY, {}, habits, TZ, start=start, after=start,
                            end=start + timedelta(days=2), charge_limit_soc_pct=100.0, days=days)
    # Thursday 6 May 2027, Ascension: a holiday on a working day for both people.
    assert r.for_car("ev1", date(2027, 5, 6)).type == PUBLIC_HOLIDAY
    # No trip and no target on the holiday; the working day after it has both.
    assert [t.depart.astimezone(TZ).date() for t in journey.trips] == [date(2027, 5, 7)]
    assert [t.by.astimezone(TZ).date() for t in journey.targets] == [date(2027, 5, 7)]


def test_a_home_office_day_has_its_learned_trip_and_the_explanation_names_it() -> None:
    habits = _habits_with_types()
    tue = date(2026, 12, 15)
    r = _resolver({person_owner("alex"): {tue: HOME_OFFICE}, person_owner("robin"): {tue: DAY_OFF}})
    days = CarDays(lambda d: r.for_car("ev1", d), day_type_targets(None))
    start = datetime(2026, 12, 14, 20, tzinfo=TZ)
    journey = build_journey(WEEKLY, {}, habits, TZ, start=start, after=start,
                            end=start + timedelta(days=1), charge_limit_soc_pct=100.0,
                            quantile=50, days=days)
    (trip,) = journey.trips
    assert trip.depart.astimezone(TZ).strftime("%H:%M") == "12:30"
    assert trip.use_kwh == 4.0
    assert trip.day_type == "Home office, from its people: Alex"
    assert journey.targets == ()


def test_upcoming_days_show_the_day_type_and_stay_the_same_without() -> None:
    asset = EvChargingAsset(asset_id="ev1", device_id="", label="Car", capacity_kwh=60.0,
                            max_charge_kw=11.0, min_charge_kw=1.4, timezone="Europe/Berlin")
    now = datetime(2026, 12, 21, 5, tzinfo=UTC)       # Monday
    plain = upcoming_days(asset, WEEKLY, {}, now, days=3)
    assert [d["day_type"] for d in plain] == [None, None, None]
    r = _resolver({person_owner("alex"): {date(2026, 12, 22): HOME_OFFICE},
                   person_owner("robin"): {date(2026, 12, 22): HOME_OFFICE}})
    typed = upcoming_days(asset, WEEKLY, {}, now, days=3,
                          car_days=CarDays(lambda d: r.for_car("ev1", d), day_type_targets(None)))
    assert [d["day_type"]["type"] for d in typed] == [WORKING_AWAY, HOME_OFFICE, WORKING_AWAY]
    assert [d["source"] for d in typed] == ["weekly", "none", "weekly"]
    assert {k: v for k, v in plain[0].items() if k != "day_type"} == \
        {k: v for k, v in typed[0].items() if k != "day_type"}


# ---------------------------------------------------------------------------
# Migration of the old exclude list
# ---------------------------------------------------------------------------

CONFIG = """\
devices:
  - id: ev1
    category: vehicle
    type: homeassistant_vehicle
    capabilities:
      soc_pct: { entity: sensor.car_soc }
    params:
      capacity_kwh: 60
      habits_learning:
        min_days: 10
        exclude:
          - { from: "2026-08-01 00:00", to: "2026-08-03 12:00" }
"""


def test_the_exclude_list_is_taken_out_before_validation() -> None:
    from nornwatt.config.yaml import YamlConfigLoader

    cfg = YamlConfigLoader("config.yaml").load_text(CONFIG)
    assert cfg.habit_excludes == {"ev1": [{"from": "2026-08-01 00:00", "to": "2026-08-03 12:00"}]}
    assert "exclude" not in cfg.devices["ev1"].params["habits_learning"]


async def test_the_exclude_list_becomes_away_days_of_the_car(tmp_path) -> None:
    from nornwatt.config.yaml import YamlConfigLoader
    from nornwatt.server import Application
    from nornwatt.storage.sqlite import SqliteStorageBackend

    path = tmp_path / "config.yaml"
    path.write_text(CONFIG)
    cfg = YamlConfigLoader(path).load_text(CONFIG)
    db = SqliteStorageBackend(tmp_path / "h.db")
    await db.start()
    try:
        await db.set_day_types(car_owner("ev1"), {date(2026, 8, 2): HOME_OFFICE})
        app = Application.__new__(Application)
        app._storage, app._config_path = db, path
        await app._migrate_habit_excludes(cfg)
        entries = (await db.load_day_types())[car_owner("ev1")]
    finally:
        await db.stop()
    # Every day the period touches; a day with an entry keeps it.
    assert entries == {date(2026, 8, 1): AWAY, date(2026, 8, 2): HOME_OFFICE, date(2026, 8, 3): AWAY}
    text = path.read_text()
    assert "exclude" not in text and "min_days: 10" in text


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def _client(app) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
    return httpx.AsyncClient(transport=transport, base_url="http://ea")


class _Store:
    def __init__(self) -> None:
        self.day_types: list = []
        self.targets: dict = {}

    async def set_day_types(self, owner, days) -> None:
        self.day_types.append((owner, dict(days)))

    async def set_ev_day_type_targets(self, asset_id, targets) -> None:
        self.targets[asset_id] = targets


def _app(people=PEOPLE):
    from nornwatt.core.config import AppConfig

    app = fleet_app()
    app._cfg = AppConfig()
    app._ev_weekly_plans = {"ev1": WEEKLY}
    app._ev_day_overrides = {}
    app._last_ev_goals = []
    app._ev_feasibility_margin = 1.2
    app._day_types = _resolver(people=people)
    app._ev_day_type_targets = {}
    app._storage = _Store()
    app._run_plan = _noop
    return app


async def _noop() -> None:
    return None


async def test_the_calendar_sets_and_removes_day_types_also_in_the_past() -> None:
    app = _app()
    async with _client(app) as c:
        r = await c.get("/api/calendar", params={"start": "2026-12-14", "end": "2026-12-27"})
        assert r.status_code == 200, r.text
        body = r.json()
        owners = {o["owner"]: o for o in body["owners"]}
        assert list(owners) == ["person:alex", "person:robin", "household", "car:ev1"]
        alex = {d["date"]: d for d in owners["person:alex"]["days"]}
        assert (alex["2026-12-14"]["type"], alex["2026-12-14"]["source"]) == (WORKING_AWAY, "default")
        assert alex["2026-12-26"]["holiday"] and alex["2026-12-26"]["type"] is None   # Saturday
        assert body["day_types"][0]["label"] == "Working day"

        r = await c.put("/api/calendar", json={"owner": "person:alex", "start": "2026-11-02",
                                               "end": "2026-11-04", "day_type": HOME_OFFICE})
        assert r.status_code == 200, r.text
        assert app._day_types.for_person("alex", date(2026, 11, 3)) == DayType(HOME_OFFICE, "manual")
        r = await c.put("/api/calendar", json={"owner": "person:alex", "start": "2026-11-03",
                                               "day_type": None})
        assert r.status_code == 200, r.text
        assert app._day_types.for_person("alex", date(2026, 11, 3)).source == "default"
        assert app._storage.day_types[-1] == ("person:alex", {date(2026, 11, 3): None})

        assert (await c.put("/api/calendar", json={"owner": "person:nobody", "start": "2026-11-03",
                                                   "day_type": AWAY})).status_code == 404
        assert (await c.put("/api/calendar", json={"owner": "household", "start": "2026-11-03",
                                                   "day_type": "office"})).status_code == 400


async def test_the_vehicle_plan_shows_day_types_and_takes_templates() -> None:
    app = _app()
    async with _client(app) as c:
        r = await c.get("/api/vehicles/ev1/plan")
        assert r.status_code == 200, r.text
        body = r.json()
        assert all(d["day_type"] is not None for d in body["days"] if d["weekday"] in (2, 3, 4, 5))
        templates = {t["day_type"]: t["mode"] for t in body["day_type_targets"]}
        assert templates[HOME_OFFICE] == "none" and templates[WORKING_AWAY] == "weekly"

        r = await c.put("/api/vehicles/ev1/day_type_targets", json={"targets": [
            {"day_type": HOME_OFFICE, "mode": "target", "target_soc_pct": 50, "target_by": "12:00"}]})
        assert r.status_code == 200, r.text
        assert app._ev_day_type_targets["ev1"][HOME_OFFICE].target_soc_pct == 50
        r = await c.put("/api/vehicles/ev1/day_type_targets", json={"targets": [
            {"day_type": HOME_OFFICE, "mode": "target"}]})
        assert r.status_code == 400


async def test_without_people_the_vehicle_plan_has_no_day_types() -> None:
    app = _app(people=[])
    async with _client(app) as c:
        body = (await c.get("/api/vehicles/ev1/plan")).json()
        assert all(d["day_type"] is None for d in body["days"])
        assert {d["source"] for d in body["days"]} == {"weekly"}


async def test_the_vehicles_goal_deadline_skips_a_day_whose_target_the_day_type_removed() -> None:
    from nornwatt.core.models import DeviceState

    app = _app()
    app._registry.update_state(DeviceState(device_id="ev1", soc_pct=40.0))
    today = datetime.now(TZ).date()
    # The next two days are home office for both people: no target on them.
    office = {today + timedelta(days=k): HOME_OFFICE for k in (0, 1)}
    app._day_types = _resolver({person_owner("alex"): office, person_owner("robin"): office})
    async with _client(app) as c:
        (v,) = (await c.get("/api/vehicles")).json()
        days = (await c.get("/api/vehicles/ev1/plan")).json()["days"]
    first = next(d for d in days if d["deadline_utc"] and not d["passed"])
    assert date.fromisoformat(first["date"]) > today + timedelta(days=1)
    assert datetime.fromisoformat(v["goal"]["target_by"]) == datetime.fromisoformat(first["deadline_utc"])
