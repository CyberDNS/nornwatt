"""Browser test: Settings → Calendars, from selecting a calendar to working rules.

Serves the real frontend (the house of test_time_sections) and answers the
calendar setup API from the real matching code (core/ev/calendar_source) over
neutral example events: a work calendar of Alex with recurring "Remote day"
and "Vacation" entries and a weekly "Team sync" that says nothing about the
day, and a shared family calendar.  The user selects the work calendar,
maps the frequent titles, hides one, checks a rule's preview (also an invalid
regular expression), and saves.

With ``NORNWATT_SCREENSHOTS=<dir>`` the steps are saved as PNG.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import page  # noqa: F401
from test_time_sections import server  # noqa: F401

from nornwatt.core.ev.calendar_source import (
    RULE_KIND_LABELS,
    RULE_KINDS,
    CalendarEvent,
    parse_calendars,
    preview,
    title_suggestions,
)
from nornwatt.core.ev.day_types import DAY_TYPE_LABELS, DAY_TYPES

TZ = ZoneInfo("Europe/Berlin")
TODAY = date.today()
WORK, FAMILY = "calendar.alex_work", "calendar.family"
NAMES = {WORK: "Alex work", FAMILY: "Family"}
SHOTS = os.environ.get("NORNWATT_SCREENSHOTS")


def _events() -> list[CalendarEvent]:
    out: list[CalendarEvent] = []
    start = TODAY - timedelta(days=200)
    for i in range(240):
        d = start + timedelta(days=i)
        if d.isoweekday() in (2, 4) and i % 3:
            out.append(CalendarEvent(WORK, "Remote day", d, d + timedelta(days=1)))
        if d.isoweekday() == 1:
            out.append(CalendarEvent(WORK, "Team sync", d, d + timedelta(days=1)))
    for k in range(7):
        d = start + timedelta(days=30 * k + 2)
        out.append(CalendarEvent(WORK, "Vacation", d, d + timedelta(days=2)))
        out.append(CalendarEvent(FAMILY, "Grandparents visit", d, d + timedelta(days=1)))
    return out


def _setup_api(page, section: dict | None = None) -> list[dict]:  # noqa: F811
    """Route the config and calendar setup API, starting from the stored
    *section*; returns the saved sections."""
    events = _events()
    state = {"section": dict(section or {}), "revision": 1}
    saved: list[dict] = []

    def cfg():
        raw = dict(state["section"])
        return parse_calendars(raw)

    def handle(route) -> None:
        req = route.request
        path = req.url.split("#")[0].split("/api/", 1)[1]
        if path.startswith("config/file"):
            route.fulfill(json={"revision": str(state["revision"]), "devices": [], "imported": [],
                                "tariffs": [], "forecasts": [],
                                "sections": {"calendars": state["section"]}})
        elif path.startswith("config/schema"):
            route.fulfill(json={"sections": [], "categories": {}, "collections": {}, "plugins": {}})
        elif path.startswith("config/sections/calendars"):
            body = json.loads(req.post_data or "{}")
            saved.append(body["value"])
            state["section"] = body["value"]
            state["revision"] += 1
            route.fulfill(json={"ok": True, "revision": str(state["revision"])})
        elif path.startswith("calendar/sources"):
            selected = {s["entity"]: s.get("owner") for s in state["section"].get("sources", [])}
            route.fulfill(json={
                "connected": True,
                "calendars": [{"entity": e, "name": n, "selected": e in selected,
                               "owner": selected.get(e), "in_home_assistant": True}
                              for e, n in NAMES.items()],
                "owners": [{"owner": "person:alex", "id": "alex", "label": "Alex"},
                           {"owner": "household", "id": "household", "label": "Household"}],
                "cars": [{"id": "family_car", "label": "Family car"}],
                "rules": state["section"].get("rules", []),
                "ignored_titles": state["section"].get("ignored_titles", []),
                "day_types": [{"type": t, "label": DAY_TYPE_LABELS[t]} for t in DAY_TYPES],
                "rule_kinds": [{"kind": k, "label": RULE_KIND_LABELS[k]} for k in RULE_KINDS],
            })
        elif path.startswith("calendar/suggestions"):
            query = req.url.split("?", 1)[1] if "?" in req.url else ""
            wanted = next((p.split("=", 1)[1] for p in query.split("&") if p.startswith("calendars=")), "")
            cals = [c for c in wanted.replace("%2C", ",").replace("%2E", ".").split(",") if c] or list(NAMES)
            found = title_suggestions([e for e in events if e.calendar in cals], cfg(), include_ignored=True)
            route.fulfill(json={"calendars": cals, "errors": {}, "events": len(events), "suggestions": found})
        elif path.startswith("calendar/preview"):
            body = json.loads(req.post_data or "{}")
            from nornwatt.core.ev.calendar_source import rule_problem
            problem = rule_problem(body["rule"])
            route.fulfill(json={"problem": problem, "errors": {},
                                "matches": [] if problem else preview(body["rule"], events, TZ),
                                "from": (TODAY - timedelta(days=90)).isoformat(),
                                "to": (TODAY + timedelta(days=90)).isoformat()})
        else:
            route.fallback()

    page.route("**/api/**", handle)
    return saved


def _shot(page, name: str) -> None:  # noqa: F811
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=True)


def test_from_selecting_a_calendar_to_working_rules(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    saved = _setup_api(page)
    page.goto(f"{server}/#/settings/calendars")
    picker = page.get_by_test_id("calendar-picker")
    expect(picker).to_contain_text("Alex work")
    picker.get_by_test_id(f"cal-src-{WORK}").locator("input[type=checkbox]").check()
    picker.get_by_label("Owner of Alex work").select_option("alex")
    _shot(page, "calendars-1-select")
    page.get_by_role("button", name="Next: the titles").click()

    rows = page.get_by_test_id("title-suggestions")
    expect(rows.get_by_test_id("suggestion-remote day")).to_contain_text("Remote day")
    titles = rows.locator(".ts-title").all_inner_texts()
    assert titles[:3] == ["Remote day", "Team sync", "Vacation"]
    rows.get_by_label("Meaning of Remote day").select_option("home_office")
    rows.get_by_label("Meaning of Vacation").select_option("day_off")
    rows.get_by_label("Meaning of Team sync").select_option("-")
    _shot(page, "calendars-2-titles")
    page.get_by_role("button", name="Next: rules and order").click()

    rules = page.get_by_test_id("rule-list")
    expect(rules.get_by_test_id("rule-0")).to_contain_text("Remote day")
    expect(rules.get_by_test_id("rule-1")).to_contain_text("Vacation")

    # A new rule: its preview lists what it would match before it is used.
    rules.get_by_test_id("add-rule").click()
    editor = page.get_by_test_id("rule-editor")
    editor.get_by_test_id("rule-kind").select_option("regex")
    editor.get_by_test_id("rule-title").fill("(vacation")
    expect(editor.get_by_test_id("rule-problem")).to_contain_text("regular expression")
    expect(editor.get_by_test_id("rule-done")).to_be_disabled()
    editor.get_by_test_id("rule-title").fill("^vaca")
    editor.get_by_test_id("rule-day-type").select_option("away")
    expect(editor.get_by_test_id("rule-preview")).to_contain_text("Matches 7 events")
    expect(editor.get_by_test_id("rule-preview")).to_contain_text("Vacation")
    _shot(page, "calendars-3-rule-preview")
    editor.get_by_test_id("rule-done").click()
    # Moved to the top: it wins over the simple rule for "Vacation".
    rules.get_by_test_id("rule-2").get_by_role("button", name="Up").click()
    rules.get_by_test_id("rule-1").get_by_role("button", name="Up").click()
    expect(rules.get_by_test_id("rule-0")).to_contain_text("^vaca")
    _shot(page, "calendars-3-rules")

    page.get_by_test_id("save-calendars").click()
    expect(page.get_by_test_id("read-calendars")).to_be_visible()
    assert saved[-1] == {
        "sources": [{"entity": WORK, "owner": "alex"}],
        "rules": [{"match": "regex", "title": "^vaca", "day_type": "away"},
                  {"title": "Remote day", "day_type": "home_office", "calendar": WORK},
                  {"title": "Vacation", "day_type": "day_off", "calendar": WORK}],
        "ignored_titles": ["Team sync"],
    }
    assert page.errors == []


SAVED = {
    "sources": [{"entity": WORK, "owner": "alex"}],
    "rules": [{"title": "Remote day", "day_type": "home_office", "calendar": WORK},
              {"match": "starts_with", "title": "Vaca", "day_type": "day_off"}],
    "ignored_titles": ["Team sync"],
}


def _expect_saved_setup(page) -> None:  # noqa: F811
    expect = sync_api.expect
    picker = page.get_by_test_id("calendar-picker")
    expect(picker.get_by_test_id(f"cal-src-{WORK}").locator("input[type=checkbox]")).to_be_checked()
    expect(picker.get_by_test_id(f"cal-src-{FAMILY}").locator("input[type=checkbox]")).not_to_be_checked()
    expect(picker.get_by_label("Owner of Alex work")).to_have_value("alex")
    expect(page.get_by_test_id("save-calendars")).to_have_count(0)        # nothing unsaved
    expect(page.get_by_text("Unsaved changes")).to_have_count(0)
    expect(page.get_by_test_id("read-calendars")).to_be_visible()


def test_reopening_shows_the_saved_setup(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    saved = _setup_api(page, SAVED)
    page.goto(f"{server}/#/settings/calendars")
    _expect_saved_setup(page)
    page.get_by_role("button", name="Next: the titles").click()
    rows = page.get_by_test_id("title-suggestions")
    expect(rows.get_by_label("Meaning of Remote day")).to_have_value("home_office")
    page.get_by_role("button", name="Next: rules and order").click()
    rules = page.get_by_test_id("rule-list")
    expect(rules.get_by_test_id("rule-0")).to_contain_text("Remote day")
    expect(rules.get_by_test_id("rule-1")).to_contain_text("Vaca")
    _shot(page, "calendars-reopened")
    expect(page.get_by_test_id("save-calendars")).to_have_count(0)

    # Away to another page and back, and a full reload: still the stored setup.
    page.goto(f"{server}/#/settings/people")
    page.goto(f"{server}/#/settings/calendars")
    _expect_saved_setup(page)
    page.reload()
    _expect_saved_setup(page)

    # A change and back again leaves nothing to save; a real change saves on top
    # of the stored setup, not over it.
    picker = page.get_by_test_id("calendar-picker")
    picker.get_by_test_id(f"cal-src-{FAMILY}").locator("input[type=checkbox]").check()
    page.get_by_test_id("save-calendars").click()
    expect(page.get_by_test_id("read-calendars")).to_be_visible()
    assert saved[-1] == {**SAVED, "sources": [*SAVED["sources"], {"entity": FAMILY, "owner": "household"}]}
    assert page.errors == []
