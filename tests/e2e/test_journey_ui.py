"""Browser test: the car page explains a planned journey (``core/ev/journeys``).

Serves the real frontend with mocked API answers (the house of
test_time_sections) and a car with two coming journeys: one whose title has
a distance (its target capped at a full battery), one without (incomplete,
asking for the distance).  The page shows the numbers behind the target and
saves an entered distance.  With ``NW_SCREENSHOTS=<dir>`` it saves a
screenshot of the card.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_car_targets_ui import timeline
from test_savings_ranges import page  # noqa: F401
from test_time_sections import VEHICLES, server  # noqa: F401

TODAY = date.today()
FIRST = TODAY + timedelta(days=2)
SECOND = TODAY + timedelta(days=4)


def _journey(day: date, title: str, distance: float | None, **kw) -> dict:
    dep = datetime.combine(day, datetime.min.time()).astimezone().replace(hour=7)
    covered = None if distance is None else distance * 2
    need = None if covered is None else covered * 0.18
    need_soc = None if need is None else 20 + need / 77 * 100
    out = {
        "date": day.isoformat(), "last": day.isoformat(), "title": title, "source": "calendar",
        "multi_day": False, "complete": distance is not None,
        "departure": dep.isoformat(), "departure_hhmm": "07:00", "departure_source": "weekly",
        "back": dep.replace(hour=18).isoformat(), "distance_km": distance,
        "distance_source": "title" if distance is not None else None, "title_distance_km": distance,
        "round_trip": True, "round_trip_source": "default", "covered_km": covered,
        "consumption": {"kwh_per_100km": 18.0, "source": "recent", "days": 9},
        "need_kwh": need, "reserve_soc_pct": 20.0, "need_soc_pct": need_soc,
        "target_soc_pct": None if need_soc is None else min(100.0, round(need_soc + 0.5)),
        "capped": need_soc is not None and need_soc > 100, "max_target_soc_pct": 100.0,
        "charge_limit_soc_pct": 90.0, "capacity_kwh": 77.0, "entry": None,
        "day_source": "journey" if distance is not None else "weekly",
        "day_target_soc_pct": None,
        "reach": ({"soc_pct": 40.0, "kwh": 46.2, "hours_needed": 4.2, "hours_left": 43.0,
                   "max_charge_kw": 11.0, "reachable": True} if distance is not None else None),
    }
    return {**out, **kw}


def _vehicles() -> list[dict]:
    first = _journey(FIRST, "Example 380 km", 380.0)
    second = _journey(SECOND, "Example", None)
    days = []
    for k in range(7):
        day = TODAY + timedelta(days=k)
        entry = {"date": day.isoformat(), "weekday": day.isoweekday(), "source": "weekly",
                 "target_soc_pct": 80.0, "target_by": "07:00", "deadline_utc": None, "passed": False,
                 "day_type": None, "away": False, "journey": None}
        if day == FIRST:
            entry.update(source="journey", target_soc_pct=100.0, journey=first,
                         day_type={"type": "journey", "label": "Journey", "source": "calendar",
                                   "detail": first["title"]})
        if day == SECOND:
            entry.update(journey=second, day_type={"type": "journey", "label": "Journey",
                                                   "source": "calendar", "detail": "Example"})
        days.append(entry)
    return [{**VEHICLES[0], "next_days": days, "journeys": [first, second], "max_charge_kw": 11.0}]


def _open(page, url: str, saved: list) -> None:  # noqa: F811
    page.route("**/api/devices/*/timeline*", lambda route: route.fulfill(json=timeline()))
    page.route("**/api/vehicles", lambda route: route.fulfill(json=_vehicles()))

    def put(route) -> None:
        saved.append((route.request.method, route.request.url, route.request.post_data))
        route.fulfill(json={"status": "ok"})
    page.route("**/api/vehicles/car/journeys/*", put)
    page.set_viewport_size({"width": 900, "height": 1100})
    page.goto(url)


def _shot(page, name: str, locator=None) -> None:  # noqa: F811
    out = os.environ.get("NW_SCREENSHOTS")
    if out:
        target = locator or page
        target.screenshot(path=str(Path(out) / name))


def test_the_journey_card_explains_the_target_and_asks_for_a_distance(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    saved: list = []
    _open(page, f"{server}/#/cars/car", saved)
    card = page.get_by_test_id("journey-card")
    expect(card).to_be_visible()
    first, second = card.get_by_test_id("journey").nth(0), card.get_by_test_id("journey").nth(1)
    expect(first).to_contain_text("380 km, there and back = 760 km")
    expect(first).to_contain_text("charging on the way will be needed")
    expect(first.get_by_test_id("journey-reach")).to_contain_text("Reachable")
    expect(second.get_by_test_id("journey-incomplete")).to_be_visible()
    # The strip marks the journey's day.
    expect(page.locator(".ev-day-chip.src-journey")).to_have_count(1)
    _shot(page, "journey-card.png", page.locator(".ev-card").first)
    second.get_by_test_id("journey-distance").fill("120")
    second.get_by_test_id("journey-one-way").click()
    second.get_by_test_id("journey-save").click()
    page.wait_for_timeout(200)
    assert saved and saved[0][0] == "PUT" and saved[0][1].endswith(f"/journeys/{SECOND.isoformat()}")
    assert json.loads(saved[0][2]) == {"distance_km": 120, "round_trip": False, "departure": None}
    assert page.errors == []

