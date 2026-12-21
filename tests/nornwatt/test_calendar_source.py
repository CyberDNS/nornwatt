"""Day types from Home Assistant calendars (core/ev/calendar_source, server/calendars).

Neutral example data: Alex works Monday to Friday with the holidays of
Bavaria (DE-BY) and drives ``ev1``; ``calendar.alex_work`` is Alex's,
``calendar.family`` the household's.  Titles are made up, in several languages.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from nornwatt.assets.ev import EvWeeklyTarget
from nornwatt.assets.loader import CarDays, effective_day_target
from nornwatt.core.ev.calendar_source import (
    CalendarEvent,
    calendar_matches,
    car_named,
    event_dates,
    event_matches,
    normalize_title,
    parse_calendars,
    parse_events,
    preview,
    rules_errors,
    suggested_rule,
    title_suggestions,
)
from nornwatt.core.ev.day_types import (
    AWAY,
    DAY_OFF,
    HOME_OFFICE,
    HOUSEHOLD,
    JOURNEY,
    PUBLIC_HOLIDAY,
    WORKING_AWAY,
    DayTypeResolver,
    day_type_targets,
    parse_people,
    person_owner,
)
from nornwatt.core.health import (
    CALENDAR_UNREADABLE,
    CalendarHealth,
    HealthChecks,
    HealthSnapshot,
)

TZ = ZoneInfo("Europe/Berlin")
WORK = "calendar.alex_work"
FAMILY = "calendar.family"
ALEX = person_owner("alex")
PEOPLE = parse_people([{"id": "alex", "name": "Alex", "holiday_country": "DE",
                        "holiday_region": "BY", "cars": ["ev1"]}])
CARS = {"ev1": "Blue car", "ev2": "Van"}


def _cfg(rules, sources=((WORK, "alex"), (FAMILY, "household")), ignored=()):
    return parse_calendars({"sources": [{"entity": e, "owner": o} for e, o in sources],
                            "rules": list(rules), "ignored_titles": list(ignored)})


def _day(cal: str, title: str, start: date, end: date | None = None, description: str = "") -> CalendarEvent:
    return CalendarEvent(cal, title, start, end or start + timedelta(days=1), description)


def _timed(cal: str, title: str, start: datetime, end: datetime) -> CalendarEvent:
    return CalendarEvent(cal, title, start, end)


def _types(matches) -> dict[date, str]:
    resolver = DayTypeResolver(PEOPLE)
    resolver.set_calendar(matches)
    return {d: found[0].day_type for d, found in resolver.calendar.get(ALEX, {}).items()}


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def test_titles_are_compared_by_unicode_form_case_and_spaces() -> None:
    assert normalize_title("  Home   Office ") == "home office"
    assert normalize_title("ＨＯＭＥ") == "home"                       # full-width
    assert normalize_title("Télétravail") == normalize_title("Télétravail")
    assert normalize_title("STRASSE") == normalize_title("straße")


@pytest.mark.parametrize(("rule", "title", "hit"), [
    ({"match": "equals", "title": "télétravail"}, " TÉLÉTRAVAIL ", True),
    ({"match": "equals", "title": "télétravail"}, "télétravail matin", False),
    ({"match": "contains", "title": "在宅"}, "本日は在宅勤務", True),
    ({"match": "contains", "title": "picnic"}, "Pic nic", False),
    ({"match": "starts_with", "title": "Reise"}, "reise nach Graz", True),
    ({"match": "starts_with", "title": "Reise"}, "Dienstreise", False),
    ({"match": "regex", "title": r"^(ho|wfh)\b"}, "WFH all day", True),
    ({"match": "regex", "title": r"^(ho|wfh)\b"}, "shower", False),
    ({"match": "regex", "title": r"κατ.{0,2}οίκον"}, "Εργασία ΚΑΤ' ΟΊΚΟΝ", True),
])
def test_each_rule_kind(rule, title, hit) -> None:
    cfg = _cfg([{**rule, "day_type": HOME_OFFICE}])
    event = _day(WORK, title, date(2026, 12, 15))
    assert bool(event_matches(event, ALEX, cfg.rules, TZ, person=PEOPLE[0])) is hit


def test_the_rule_highest_in_the_list_wins_and_the_others_are_kept() -> None:
    cfg = _cfg([
        {"match": "contains", "title": "trip", "day_type": JOURNEY},
        {"match": "contains", "title": "office", "day_type": HOME_OFFICE},
    ])
    tuesday = date(2026, 12, 15)
    one = _day(WORK, "Home office before the trip", tuesday)
    other = _day(FAMILY, "Office party", tuesday)
    matches = calendar_matches({WORK: [one]}, cfg, TZ, people=PEOPLE)[WORK]
    assert [m.rule for m in matches] == [0, 1]
    resolver = DayTypeResolver(PEOPLE)
    resolver.set_calendar([*calendar_matches({FAMILY: [other]}, cfg, TZ)[FAMILY], *reversed(matches)])
    found = resolver.for_person("alex", tuesday)
    assert (found.type, found.source, found.detail) == (JOURNEY, "calendar", one.title)
    assert [m.day_type for m in found.matches] == [JOURNEY, HOME_OFFICE]
    assert resolver.for_household(tuesday).type == HOME_OFFICE


def test_every_event_of_a_calendar_is_one_day_type() -> None:
    cfg = _cfg([{"match": "calendar", "calendar": FAMILY, "day_type": AWAY}])
    away = _day(FAMILY, "Whatever it says", date(2026, 12, 15))
    elsewhere = _day(WORK, "Whatever it says", date(2026, 12, 15))
    found = calendar_matches({FAMILY: [away], WORK: [elsewhere]}, cfg, TZ, people=PEOPLE)
    assert [(m.owner, m.day_type) for m in found[FAMILY]] == [(HOUSEHOLD, AWAY)]
    assert found[WORK] == []


def test_an_event_no_rule_matches_gives_nothing() -> None:
    cfg = _cfg([{"title": "Home office", "day_type": HOME_OFFICE}])
    assert calendar_matches({WORK: [_day(WORK, "Team lunch", date(2026, 12, 15))]}, cfg, TZ) == {WORK: []}


def test_rules_that_cannot_work_are_rejected() -> None:
    raw = {"sources": [{"entity": WORK, "owner": "nobody"}], "rules": [
        {"match": "regex", "title": "(unclosed", "day_type": HOME_OFFICE},
        {"match": "regex", "title": "a" * 201, "day_type": HOME_OFFICE},
        {"match": "regex", "title": "a" * 200, "day_type": HOME_OFFICE},
        {"match": "equals", "title": " ", "day_type": HOME_OFFICE},
        {"match": "calendar", "day_type": AWAY},
        {"match": "equals", "title": "x", "day_type": "office"},
    ]}
    errors = rules_errors(raw, ["alex"])
    assert [e.split(":")[1].strip() for e in errors] == [
        "rule 1", "rule 2", "rule 4", "rule 5", "rule 6", WORK]
    assert "not valid" in errors[0] and "longer than 200" in errors[1]
    assert len(parse_calendars(raw).rules) == 1


def test_the_rules_are_checked_when_the_config_is_validated() -> None:
    from nornwatt.loader.config_validation import validate_sections

    assert validate_sections({}) == []
    raw = {"household": {"people": [{"id": "alex"}]},
           "calendars": {"sources": [{"entity": WORK, "owner": "alex"}],
                         "rules": [{"match": "regex", "title": "(", "day_type": HOME_OFFICE}]}}
    assert [e for e in validate_sections(raw) if "rule 1" in e]
    raw["calendars"]["rules"][0]["title"] = "^ho$"
    assert validate_sections(raw) == []


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

def test_a_leave_across_a_weekend_and_a_public_holiday() -> None:
    # Mon 2026-12-21 to Mon 2026-12-28 (exclusive end): 24th, 25th and 26th…
    cfg = _cfg([{"title": "Leave", "day_type": DAY_OFF}, {"title": "Trip", "day_type": AWAY}])
    leave = _day(WORK, "Leave", date(2026, 12, 21), date(2026, 12, 28))
    types = _types(calendar_matches({WORK: [leave]}, cfg, TZ, people=PEOPLE)[WORK])
    # Christmas (Fri 25th) is a public holiday and the weekend is no working day:
    # they keep their own type.
    assert sorted(types) == [date(2026, 12, d) for d in (21, 22, 23, 24)]
    resolver = DayTypeResolver(PEOPLE)
    resolver.set_calendar(calendar_matches({WORK: [leave]}, cfg, TZ, people=PEOPLE)[WORK])
    assert resolver.for_person("alex", date(2026, 12, 25)).type == PUBLIC_HOLIDAY
    assert resolver.for_person("alex", date(2026, 12, 27)) is None
    assert resolver.for_person("alex", date(2026, 12, 28)).type == WORKING_AWAY

    trip = _day(WORK, "Trip", date(2026, 12, 24), date(2026, 12, 28))
    assert sorted(_types(calendar_matches({WORK: [trip]}, cfg, TZ, people=PEOPLE)[WORK])) == [
        date(2026, 12, d) for d in (24, 25, 26, 27)]


def test_a_single_day_off_on_a_weekend_counts() -> None:
    cfg = _cfg([{"title": "Leave", "day_type": DAY_OFF}])
    saturday = _day(WORK, "Leave", date(2026, 12, 19))
    assert list(_types(calendar_matches({WORK: [saturday]}, cfg, TZ, people=PEOPLE)[WORK])) == [
        date(2026, 12, 19)]


def test_dates_across_a_daylight_saving_change() -> None:
    # Clocks go back on Sunday 2026-10-25 (Europe/Berlin).
    all_day = _day(WORK, "x", date(2026, 10, 24), date(2026, 10, 27))
    assert event_dates(all_day, TZ) == [date(2026, 10, 24), date(2026, 10, 25), date(2026, 10, 26)]
    timed = _timed(WORK, "x", datetime(2026, 10, 24, 0, tzinfo=TZ), datetime(2026, 10, 27, 0, tzinfo=TZ))
    assert event_dates(timed, TZ) == event_dates(all_day, TZ)
    # A 24-hour step from local midnight would land on 23:00 of the 25th.
    one = _timed(WORK, "x", datetime(2026, 10, 25, 0, tzinfo=TZ), datetime(2026, 10, 26, 0, tzinfo=TZ))
    assert event_dates(one, TZ) == [date(2026, 10, 25)]


def test_a_timed_event_touches_each_date_and_keeps_its_start() -> None:
    cfg = _cfg([{"match": "starts_with", "title": "Drive", "day_type": JOURNEY}])
    start = datetime(2026, 12, 15, 21, 30, tzinfo=TZ)
    night = _timed(WORK, "Drive north", start, start + timedelta(hours=4))
    matches = calendar_matches({WORK: [night]}, cfg, TZ, people=PEOPLE)[WORK]
    assert [m.date for m in matches] == [date(2026, 12, 15), date(2026, 12, 16)]
    assert {m.start for m in matches} == {start.isoformat()}
    assert event_dates(_timed(WORK, "x", start, start), TZ) == [date(2026, 12, 15)]
    # Ending exactly at midnight does not touch the next day.
    assert event_dates(_timed(WORK, "x", start, datetime(2026, 12, 16, tzinfo=TZ)), TZ) == [
        date(2026, 12, 15)]


def test_the_service_response_is_parsed() -> None:
    response = {WORK: {"events": [
        {"start": "2026-12-15", "end": "2026-12-16", "summary": "Home office", "location": "x"},
        {"start": "2026-12-15T08:00:00+01:00", "end": "2026-12-15T09:00:00+01:00",
         "summary": "Stand-up", "description": "notes"},
        {"start": "garbage", "end": "2026-12-16", "summary": "skipped"},
    ]}}
    events = parse_events(response, WORK, TZ)
    assert [(e.title, e.all_day) for e in events] == [("Home office", True), ("Stand-up", False)]
    assert parse_events({}, WORK, TZ) == []


# ---------------------------------------------------------------------------
# One event through two calendars
# ---------------------------------------------------------------------------

def test_one_event_seen_through_two_calendars_counts_once() -> None:
    shared = "calendar.alex_shared"
    cfg = _cfg([{"title": "Home office", "day_type": HOME_OFFICE}],
               sources=((WORK, "alex"), (shared, "alex")))
    day = date(2026, 12, 15)
    found = calendar_matches({WORK: [_day(WORK, "Home office", day)],
                              shared: [_day(shared, "Home office", day)]}, cfg, TZ, people=PEOPLE)
    assert len(found[WORK]) == 1 and found[shared] == []
    # Stored by earlier reads under both: the view lists it once.
    resolver = DayTypeResolver(PEOPLE)
    again = calendar_matches({shared: [_day(shared, "Home office", day)]}, cfg, TZ, people=PEOPLE)
    resolver.set_calendar([*found[WORK], *again[shared]])
    assert len(resolver.for_person("alex", day).matches) == 1
    events = [_day(WORK, "Home office", day), _day(shared, "Home office", day),
              _day(WORK, "Home office", day + timedelta(days=1))]
    assert title_suggestions(events, cfg)[0]["count"] == 2


@pytest.mark.parametrize("rule", [
    {"match": "calendar", "calendar": "calendar.alex_leave", "day_type": DAY_OFF},
    {"title": "Out of office", "calendar": "calendar.alex_leave", "day_type": DAY_OFF},
])
def test_an_event_both_calendars_show_counts_for_the_rule_of_the_second(rule) -> None:
    leave = "calendar.alex_leave"
    cfg = _cfg([rule], sources=((WORK, "alex"), (leave, "alex")))
    day = date(2026, 12, 15)
    found = calendar_matches({WORK: [_day(WORK, "Out of office", day)],
                              leave: [_day(leave, "Out of office", day)]}, cfg, TZ, people=PEOPLE)
    assert found[WORK] == []
    assert [(m.date, m.day_type, m.calendar) for m in found[leave]] == [(day, DAY_OFF, leave)]
    # The title suggestion names both calendars, so its rule is for both.
    events = [_day(WORK, "Out of office", day), _day(leave, "Out of office", day),
              _day(WORK, "Out of office", day + timedelta(days=1))]
    suggestion = title_suggestions(events, _cfg([], sources=((WORK, "alex"), (leave, "alex"))))[0]
    assert suggestion["count"] == 2 and suggestion["calendars"] == {WORK: 2, leave: 1}
    assert "calendar" not in suggested_rule(suggestion, DAY_OFF)


# ---------------------------------------------------------------------------
# Title suggestions and the preview
# ---------------------------------------------------------------------------

def test_titles_that_occur_often_are_suggested_by_count() -> None:
    first = date(2026, 9, 1)
    events = (
        [_day(WORK, "Home office" if i % 3 else "home  office", first + timedelta(days=i)) for i in range(9)]
        + [_day(WORK, "Garden leave", first + timedelta(days=100 + i)) for i in range(5)]
        + [_day(FAMILY, "Weekly sync", first + timedelta(days=7 * i)) for i in range(6)]
        + [_day(WORK, "Dentist", first)]
    )
    cfg = _cfg([{"title": "garden LEAVE", "day_type": DAY_OFF}], ignored=["WEEKLY SYNC"])
    found = title_suggestions(events, cfg)
    assert [(s["title"], s["count"]) for s in found] == [("Home office", 9), ("Garden leave", 5)]
    assert found[0]["rule"] is None and found[1]["day_type"] == DAY_OFF
    assert found[0]["calendars"] == {WORK: 9}
    shown = title_suggestions(events, cfg, include_ignored=True)
    assert [s["title"] for s in shown if s["ignored"]] == ["Weekly sync"]
    # Picking a day type makes a simple rule; with it the title maps.
    rule = suggested_rule(found[0], HOME_OFFICE)
    assert rule == {"match": "equals", "title": "Home office", "day_type": HOME_OFFICE, "calendar": WORK}
    cfg = _cfg([rule])
    assert title_suggestions(events, cfg)[0]["day_type"] == HOME_OFFICE
    both = suggested_rule({"title": "x", "calendars": {WORK: 2, FAMILY: 1}}, AWAY)
    assert "calendar" not in both


def test_the_preview_lists_what_a_rule_would_match() -> None:
    events = [_day(WORK, "WFH", date(2026, 12, 16)), _day(WORK, "wfh", date(2026, 12, 15)),
              _day(WORK, "Lunch", date(2026, 12, 15))]
    found = preview({"match": "equals", "title": "wfh", "day_type": HOME_OFFICE}, events, TZ)
    assert [(p["date"], p["title"]) for p in found] == [("2026-12-15", "wfh"), ("2026-12-16", "WFH")]
    assert preview({"match": "regex", "title": "(", "day_type": HOME_OFFICE}, events, TZ) == []


# ---------------------------------------------------------------------------
# Cars
# ---------------------------------------------------------------------------

def test_the_car_comes_from_the_rule_the_event_or_the_day() -> None:
    cfg = _cfg([{"match": "starts_with", "title": "Trip", "day_type": JOURNEY, "car": "ev1"}])
    tue, wed = date(2026, 12, 15), date(2026, 12, 16)
    events = [_day(WORK, "Trip to the coast", tue),
              _day(WORK, "Trip with the van", wed),
              _day(WORK, "Trip", date(2026, 12, 17), description="Taking the VAN.")]
    matches = calendar_matches({WORK: events}, cfg, TZ, people=PEOPLE, cars=CARS)[WORK]
    assert [m.car for m in matches] == ["ev1", "ev2", "ev2"]
    assert car_named(_day(WORK, "Vanessa's birthday", tue), CARS) is None

    resolver = DayTypeResolver(PEOPLE)
    resolver.set_calendar(matches)
    assert resolver.for_car("ev1", tue).type == JOURNEY
    assert (resolver.for_car("ev2", wed).type, resolver.for_car("ev2", wed).source) == (JOURNEY, "named")
    # Alex travels in the van: says nothing about ev1 that day.
    assert resolver.for_car("ev1", wed) is None
    # Picked in Nornwatt: wins over the event.
    resolver.cars[ALEX] = {wed: "ev1"}
    assert resolver.for_car("ev1", wed).type == JOURNEY and resolver.for_car("ev2", wed) is None


def test_a_manual_entry_wins_over_the_calendar_which_wins_over_a_holiday() -> None:
    cfg = _cfg([{"title": "Home office", "day_type": HOME_OFFICE}])
    christmas, monday = date(2026, 12, 25), date(2026, 12, 21)
    events = [_day(WORK, "Home office", christmas), _day(WORK, "Home office", monday)]
    resolver = DayTypeResolver(PEOPLE, {ALEX: {monday: DAY_OFF}})
    resolver.set_calendar(calendar_matches({WORK: events}, cfg, TZ, people=PEOPLE)[WORK])
    assert resolver.for_person("alex", christmas).source == "calendar"
    assert resolver.for_person("alex", monday).source == "manual"


def test_a_home_office_from_the_calendar_drops_the_cars_commute() -> None:
    cfg = _cfg([{"title": "Home office", "day_type": HOME_OFFICE}])
    tue = date(2026, 12, 15)
    weekly = {d: EvWeeklyTarget(weekday=d, target_soc_pct=80, target_by="07:00", enabled=True)
              for d in range(1, 8)}
    resolver = DayTypeResolver(PEOPLE)
    days = CarDays(resolver.car_function("ev1"), day_type_targets(None))
    assert effective_day_target(weekly, {}, tue, days) == (80, "07:00", "weekly")
    resolver.set_calendar(calendar_matches({WORK: [_day(WORK, "Home office", tue)]}, cfg, TZ,
                                           people=PEOPLE)[WORK])
    assert effective_day_target(weekly, {}, tue, days) is None


# ---------------------------------------------------------------------------
# Reading: a calendar that fails, the alert, nothing configured
# ---------------------------------------------------------------------------

class _FakeHA:
    """Home Assistant with calendars of made-up events; ``failing`` ones raise."""

    def __init__(self, events: dict[str, list[dict]]) -> None:
        self.events = events
        self.failing: set[str] = set()
        self.calls: list[dict] = []

    async def list_entities(self):
        return [{"entity_id": e, "name": e.split(".")[1].replace("_", " ").title()} for e in self.events]

    async def call_service_with_response(self, domain, service, data, timeout=None):
        assert (domain, service) == ("calendar", "get_events")
        self.calls.append(data)
        entity = data["entity_id"]
        if entity in self.failing:
            raise httpx.HTTPStatusError("500", request=httpx.Request("POST", "http://ha"),
                                        response=httpx.Response(500))
        start = datetime.fromisoformat(data["start_date_time"]).date()
        end = datetime.fromisoformat(data["end_date_time"]).date()
        return {entity: {"events": [e for e in self.events[entity]
                                    if start <= date.fromisoformat(e["start"][:10]) < end]}}


async def _sync_app(tmp_path, ha, calendars):
    from nornwatt.server import Application
    from nornwatt.server.calendars import CalendarSync
    from nornwatt.storage.sqlite import SqliteStorageBackend

    db = SqliteStorageBackend(tmp_path / "h.db")
    await db.start()
    app = Application.__new__(Application)
    app._storage = db
    app._ev_assets = []
    app._day_types = DayTypeResolver(PEOPLE)
    app._habits_learners = {}
    app.ha_client = lambda: ha
    app._house_tz = lambda: TZ
    planned: list[int] = []

    async def run_plan():
        planned.append(1)
    app._run_plan = run_plan
    app._calendar_sync = CalendarSync(app)
    await app._calendar_sync.configure(parse_calendars(calendars))
    return app, db, planned


def _ha_day(title: str, day: date) -> dict:
    return {"start": day.isoformat(), "end": (day + timedelta(days=1)).isoformat(), "summary": title,
            "description": "not stored", "location": "not stored"}


async def test_a_calendar_that_fails_keeps_its_day_types_and_raises_an_alert(tmp_path) -> None:
    today = datetime.now(TZ).date()
    old = today - timedelta(days=400)
    ha = _FakeHA({WORK: [_ha_day("Home office", today), _ha_day("Home office", old),
                         _ha_day("Lunch", today)]})
    calendars = {"sources": [{"entity": WORK, "owner": "alex"}],
                 "rules": [{"title": "Home office", "day_type": HOME_OFFICE}]}
    app, db, planned = await _sync_app(tmp_path, ha, calendars)
    sync = app._calendar_sync
    try:
        result = await sync.read_all()
        await asyncio.sleep(0)
        assert result["changed"] and planned
        # The first read goes back as far as the calendar has events.
        assert app._day_types.for_person("alex", old).type == HOME_OFFICE
        assert app._day_types.for_person("alex", today).type == HOME_OFFICE
        stored = await db.load_calendar_matches()
        assert {m.title for m in stored} == {"Home office"}
        assert "not stored" not in repr(stored)

        # Later reads cover the window only.
        ha.calls.clear()
        await sync.read_all()
        assert len(ha.calls) == 1

        ha.failing.add(WORK)
        await sync.read_all()
        assert app._day_types.for_person("alex", today).type == HOME_OFFICE
        unreadable = sync.unreadable()
        assert [s.entity for s in unreadable] == [WORK] and "500" in unreadable[0].error
        snapshot = HealthSnapshot(now=datetime.now(UTC), uptime_s=1000.0, calendars=(
            CalendarHealth(WORK, "Alex Work", unreadable[0].error),))
        findings = [f for f in HealthChecks().run(snapshot) if f.kind == CALENDAR_UNREADABLE]
        assert [f.device_id for f in findings] == [WORK] and "Alex Work" in findings[0].title

        # After a restart the stored day types are there before any read.
        app2, db2, _ = await _sync_app(tmp_path, ha, calendars)
        assert app2._day_types.for_person("alex", old).type == HOME_OFFICE
        assert app2._calendar_sync.status[WORK].error
        await db2.stop()

        ha.failing.clear()
        ha.events[WORK] = [_ha_day("Lunch", today)]
        await sync.read_all()
        assert sync.unreadable() == []
        assert not app._day_types.calendar_matches(ALEX, today)
        assert app._day_types.for_person("alex", old).type == HOME_OFFICE   # outside the window

        # A calendar no longer selected is forgotten.
        await sync.configure(parse_calendars({"sources": []}))
        assert await db.load_calendar_matches() == []
        assert not app._day_types.calendar_matches(ALEX, old)
    finally:
        await db.stop()


async def test_a_calendar_gone_from_home_assistant_is_unreadable(tmp_path) -> None:
    ha = _FakeHA({})
    app, db, _ = await _sync_app(tmp_path, ha, {"sources": [{"entity": WORK, "owner": "alex"}]})
    try:
        await app._calendar_sync.read_all()
        assert "not in Home Assistant" in app._calendar_sync.status[WORK].error
        assert ha.calls == []
    finally:
        await db.stop()


def test_without_calendars_nothing_changes() -> None:
    cfg = parse_calendars({})
    assert not cfg.active and cfg.rules == ()
    resolver = DayTypeResolver([])
    assert not resolver.active and resolver.car_function("ev1") is None
    assert parse_calendars(None) == cfg


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

async def test_the_setup_help_and_the_calendar_view(tmp_path) -> None:
    from helpers.fleet_app import fleet_app

    from nornwatt.core.config import AppConfig
    from nornwatt.server.calendars import mount_calendar_api

    async def _noop() -> None:
        return None

    today = datetime.now(TZ).date()
    ha = _FakeHA({WORK: [_ha_day("Home office", today - timedelta(days=i)) for i in range(3)]
                  + [_ha_day("Team lunch", today)]})
    calendars = {"sources": [{"entity": WORK, "owner": "alex"}],
                 "rules": [{"title": "Home office", "day_type": HOME_OFFICE, "car": "ev1"}]}
    app = fleet_app()
    sync_app, db, _ = await _sync_app(tmp_path, ha, calendars)
    try:
        app._cfg = AppConfig(calendars=calendars)
        app._storage = db
        app._day_types = sync_app._day_types
        app._calendar_sync = sync_app._calendar_sync
        app._calendar_sync._app = app
        app.ha_client = lambda: ha
        app._house_tz = lambda: TZ
        app._ev_weekly_plans, app._ev_day_overrides, app._ev_day_type_targets = {}, {}, {}
        app._run_plan = _noop
        assert mount_calendar_api is not None
        transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
            body = (await c.get("/api/calendar/sources")).json()
            assert [(x["entity"], x["selected"], x["owner"]) for x in body["calendars"]] == [
                (WORK, True, ALEX)]
            assert [o["owner"] for o in body["owners"]] == [ALEX, HOUSEHOLD]

            body = (await c.get("/api/calendar/suggestions")).json()
            assert [(s["title"], s["count"], s["day_type"]) for s in body["suggestions"]] == [
                ("Home office", 3, HOME_OFFICE)]

            r = await c.post("/api/calendar/preview", json={"rule": {
                "match": "contains", "title": "lunch", "day_type": DAY_OFF}})
            assert [m["title"] for m in r.json()["matches"]] == ["Team lunch"]
            r = await c.post("/api/calendar/preview", json={"rule": {
                "match": "regex", "title": "(", "day_type": DAY_OFF}})
            assert r.json()["problem"]

            assert (await c.post("/api/calendar/read")).status_code == 200
            body = (await c.get("/api/calendar", params={"start": today.isoformat(),
                                                         "end": today.isoformat()})).json()
            alex = next(o for o in body["owners"] if o["owner"] == ALEX)["days"][0]
            assert (alex["type"], alex["source"], alex["calendar"]["title"]) == (
                HOME_OFFICE, "calendar", "Home office")
            assert alex["car"] == "ev1" and body["calendars"][WORK] == "Alex Work"

            r = await c.put("/api/calendar/car", json={"owner": ALEX, "date": today.isoformat(),
                                                       "car": "nope"})
            assert r.status_code == 404
            r = await c.put("/api/calendar/car", json={"owner": ALEX, "date": today.isoformat(),
                                                       "car": None})
            assert r.status_code == 200
            assert await db.load_day_type_cars() == {}
    finally:
        await db.stop()
