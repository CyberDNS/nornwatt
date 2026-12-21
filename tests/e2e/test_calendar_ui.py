"""Browser test: the Calendar page sets and removes day types.

Serves the real frontend (the house of test_time_sections) and answers
``/api/calendar`` from the real resolver (core/ev/day_types) with entries kept
in memory: two people, Alex (Monday to Friday) and Robin (Tuesday to
Saturday), who share one car.  A type is set for one date, for a range and
for a past date, and removed again; the car's row follows its people.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import page  # noqa: F401
from test_time_sections import server  # noqa: F401

from nornwatt.core.ev.day_types import (
    DAY_TYPE_LABELS,
    DAY_TYPES,
    DayTypeResolver,
    Person,
    car_owner,
    expand_range,
    household_owner,
    person_owner,
)

TODAY = date.today()
MONDAY = TODAY - timedelta(days=TODAY.weekday())


def _calendar_api(page) -> list[dict]:  # noqa: F811
    """Route /api/calendar to an in-memory resolver; returns the PUT bodies."""
    resolver = DayTypeResolver(
        people=[Person("alex", "Alex", frozenset({1, 2, 3, 4, 5}), cars=("family_car",)),
                Person("robin", "Robin", frozenset({2, 3, 4, 5, 6}), cars=("family_car",))],
        entries={})
    puts: list[dict] = []

    def owners() -> list[dict]:
        out = [{"owner": person_owner(p.id), "kind": "person", "id": p.id, "label": p.display}
               for p in resolver.people]
        out.append({"owner": household_owner(), "kind": "household", "id": "household", "label": "Household"})
        out.append({"owner": car_owner("family_car"), "kind": "car", "id": "family_car",
                    "label": "Family car", "people": ["Alex", "Robin"]})
        return out

    def day(owner: dict, d: date) -> dict:
        if owner["kind"] == "person":
            found = resolver.for_person(owner["id"], d)
        elif owner["kind"] == "household":
            found = resolver.for_household(d)
        else:
            found = resolver.for_car(owner["id"], d)
        empty = {"type": None, "label": None, "source": None, "detail": None}
        return {"date": d.isoformat(), **(found.to_dict() if found else empty),
                "manual": resolver.manual(owner["owner"], d), "holiday": None}

    def handle(route) -> None:
        request = route.request
        if request.method == "PUT":
            body = json.loads(request.post_data or "{}")
            puts.append(body)
            days = resolver.entries.setdefault(body["owner"], {})
            for d in expand_range(date.fromisoformat(body["start"]), date.fromisoformat(body["end"])):
                if body["day_type"]:
                    days[d] = body["day_type"]
                else:
                    days.pop(d, None)
            route.fulfill(json={"status": "ok"})
            return
        query = dict(p.split("=") for p in request.url.split("?", 1)[1].split("&"))
        first, last = date.fromisoformat(query["start"]), date.fromisoformat(query["end"])
        route.fulfill(json={
            "today": TODAY.isoformat(), "start": first.isoformat(), "end": last.isoformat(),
            "day_types": [{"type": t, "label": DAY_TYPE_LABELS[t]} for t in DAY_TYPES],
            "owners": [{**o, "days": [day(o, d) for d in expand_range(first, last)]} for o in owners()],
        })

    page.route("**/api/calendar*", handle)
    return puts


def test_set_and_remove_day_types_for_a_date_a_range_and_the_past(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    puts = _calendar_api(page)
    page.goto(f"{server}/#/calendar")
    cell = lambda owner, d: page.get_by_test_id(f"cal-{owner}-{d.isoformat()}")
    alex, car = person_owner("alex"), car_owner("family_car")

    # Next Monday: Alex works, Robin does not; the car follows Alex.
    monday = MONDAY + timedelta(days=7)
    expect(cell(alex, monday)).to_contain_text("Working day")
    expect(cell(car, monday)).to_contain_text("Working day")
    cell(alex, monday).click()
    expect(page.get_by_test_id("calendar-editor")).to_contain_text("Alex")
    page.get_by_test_id("set-home_office").click()
    expect(cell(alex, monday)).to_contain_text("Home office")
    expect(cell(alex, monday)).to_have_class(_has("is-manual"))
    expect(cell(car, monday)).to_contain_text("Home office")
    assert puts[-1] == {"owner": alex, "start": monday.isoformat(), "end": monday.isoformat(),
                        "day_type": "home_office"}

    # A range: Monday to Friday of the week after, by clicking its first and last date.
    first, last = MONDAY + timedelta(days=14), MONDAY + timedelta(days=18)
    page.get_by_test_id("calendar-editor").get_by_role("button", name="Close").click()
    cell(alex, first).click()
    cell(alex, last).click()
    expect(page.get_by_test_id("calendar-editor")).to_contain_text("(5 days)")
    page.get_by_test_id("set-day_off").click()
    for d in expand_range(first, last):
        expect(cell(alex, d)).to_contain_text("Day off")
    # Robin still works Tuesday to Friday, so the car commutes then.
    expect(cell(car, first)).to_contain_text("Day off")
    expect(cell(car, first + timedelta(days=1))).to_contain_text("Working day")
    assert puts[-1] == {"owner": alex, "start": first.isoformat(), "end": last.isoformat(),
                        "day_type": "day_off"}

    # A past date, set and removed again: back to the working weekday.
    past = MONDAY - timedelta(days=5)        # last week's Wednesday
    page.get_by_test_id("calendar-editor").get_by_role("button", name="Close").click()
    cell(car, past).click()
    page.get_by_test_id("set-away").click()
    expect(cell(car, past)).to_contain_text("Away")
    expect(page.get_by_test_id("remove-day-type")).to_be_enabled()
    page.get_by_test_id("remove-day-type").click()
    expect(cell(car, past)).to_contain_text("Working day")
    expect(cell(car, past)).not_to_have_class(_has("is-manual"))
    assert puts[-2:] == [
        {"owner": car, "start": past.isoformat(), "end": past.isoformat(), "day_type": "away"},
        {"owner": car, "start": past.isoformat(), "end": past.isoformat(), "day_type": None},
    ]
    assert page.errors == []


def _has(cls: str) -> re.Pattern:
    return re.compile(rf"(^|\s){re.escape(cls)}(\s|$)")
