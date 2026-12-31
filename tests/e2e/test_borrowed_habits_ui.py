"""Browser test: a car's driving habits that borrowed a value from a wider
level are marked as borrowed on the car page (what was learned), and a day
type learned from only a few days says so.

The habits are the real ones (``fit_habits`` on neutral example days): five
weeks of working days, the working Tuesdays seen leaving only once in three,
no arrival seen on Mondays, two home office days.
``BORROWED_SCREENSHOTS=<dir>`` saves a screenshot of the habit tables.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import page  # noqa: F401
from test_time_sections import server  # noqa: F401

from nornwatt.core.ev.day_types import HOME_OFFICE, WORKING_AWAY
from nornwatt.core.ev.driving_habits import DayRecord, fit_habits

TZ = ZoneInfo("Europe/Berlin")
SHOTS = os.environ.get("BORROWED_SCREENSHOTS")


def _records() -> dict[date, DayRecord]:
    today = datetime.now(TZ).date()
    first = today - timedelta(days=today.weekday() + 35)          # a Monday five weeks back
    office = {first + timedelta(days=k) for k in (2, 23)}
    out = {}
    for k in range(35):
        day = first + timedelta(days=k)
        if day.isoweekday() > 5:
            kind, kwh, dep, arr = None, 5.0, 10 * 60, 12 * 60
        elif day in office:
            kind, kwh, dep, arr = HOME_OFFICE, 4.0 + k / 10, 8 * 60 + 10 * k, 13 * 60
        else:
            kind, kwh, dep, arr = WORKING_AWAY, 14.0 + k % 3, 7 * 60, 17 * 60 + 30
        if kind == WORKING_AWAY and day.isoweekday() == 2 and k > 1:
            dep = None
        if day.isoweekday() == 1:
            arr = None
        out[day] = DayRecord(day=day, kwh=kwh, source="soc", departure_min=dep, arrival_min=arr,
                             plugged_evening=True, presence="recorder", day_type=kind)
    return out


@pytest.fixture(scope="module")
def item() -> dict:
    records = _records()
    habits = fit_habits(records, TZ, datetime.now(TZ))
    assert habits is not None
    return {
        "id": "habits:car", "kind": "habits", "device_id": "car", "label": "Family car",
        "category": "vehicle", "status": "learned", "use_in_plan": True, "in_use": True,
        "min_days": 14, "capacity_kwh": 60.0, "history_days": 35,
        "settings": {"lookahead_days": 3, "reserve_soc_pct": 20, "need_quantile": 80,
                     "plug_in_threshold_pct": 50},
        "model": habits.to_dict(),
        "days": [r.to_dict() for r in records.values()],
    }


def test_borrowed_times_and_a_few_days_type_are_marked(server, page, item) -> None:  # noqa: F811
    expect = sync_api.expect
    page.route("**/api/learned*", lambda route: route.fulfill(json=[item]))
    page.goto(f"{server}/#/cars/car")
    expect(page.get_by_test_id("answer-line")).to_be_visible()
    # What was learned about the car is behind Details.
    page.locator("#learned").get_by_test_id("details-toggle").click()
    types = page.get_by_test_id("habits-day-types")
    types.scroll_into_view_if_needed()
    # The working Tuesday's departure and the working Monday's arrival come
    # from the working days over all weekdays.
    tuesday = types.locator("tr", has_text="Tuesday")
    expect(tuesday.get_by_test_id("borrowed")).to_have_attribute(
        "title", "Borrowed from the same day type over all weekdays: too few of these days showed it")
    expect(types.locator("tr", has_text="Monday").get_by_test_id("borrowed")).to_have_count(1)
    expect(types.locator("tr", has_text="Home office")).to_contain_text("few")
    weekdays = page.get_by_test_id("habits-weekdays")
    expect(weekdays.locator("tr", has_text="Monday").get_by_test_id("borrowed")).to_have_count(1)
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.set_viewport_size({"width": 1100, "height": 1400})
        box = weekdays.locator("xpath=ancestor::div[contains(@class,'subpanel')][1]")
        box.evaluate("el => el.scrollIntoView({block: 'center'})")
        both = types.locator("xpath=ancestor::div[contains(@class,'subpanel')][1]")
        name = "habits-borrowed"
        box.screenshot(path=str(Path(SHOTS) / f"{name}-weekdays.png"))
        both.screenshot(path=str(Path(SHOTS) / f"{name}-day-types.png"))
    assert page.errors == []
