"""Browser test: a car that is not plugged in shows the plan it is expected
to get, like a plugged-in car's, with a note that it is expected.

Serves the real frontend with mocked API answers (the house of
test_time_sections) and the car away: expected plugged in this evening at
18:00 with 55 % (by its habits 80 % likely) and charging before 06:00
tomorrow.  The embedded car card draws the chart with the note and the
expected arrival in it; the car page marks the arrival in its timeline.
With nothing to plan the chart still shows (prices, horizon) and the note
says why.  ``EXPECTED_SCREENSHOTS=<dir>`` saves a screenshot of each view.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_car_targets_ui import timeline as car_timeline
from test_plan_page import house_timeline
from test_time_sections import CHARGERS, VEHICLES, server  # noqa: F401

NOW = datetime.now().astimezone().replace(second=0, microsecond=0)
START = NOW.replace(minute=NOW.minute - NOW.minute % 15)
ARRIVAL = START + timedelta(hours=2)
SHOTS = os.environ.get("EXPECTED_SCREENSHOTS")

EXPECTED = {"charger_id": "cp", "from": ARRIVAL.isoformat(), "soc_pct": 55.0, "probability": 0.8,
            "target_soc_pct": 100.0, "target_by": (START + timedelta(hours=12)).isoformat(),
            "basis": "habits", "target_source": "override",
            "skipped": []}


def _steps(charging: bool) -> list[dict]:
    out, soc = [], 55.0
    for k in range(4 * 24):
        t = START + k * timedelta(minutes=15)
        kw = 11.0 if charging and ARRIVAL + timedelta(hours=6) <= t < ARRIVAL + timedelta(hours=9) else 0.0
        soc = min(100.0, soc + kw * 0.25 / 80 * 100)
        out.append({"ts": t.isoformat(), "mode": "charge_from_grid" if kw else "idle", "planned_kw": kw,
                    "soc_pct": round(soc, 1), "price": 0.32 if 4 <= (k // 4) % 24 <= 8 else 0.18,
                    "reason": "Expected: the car is usually plugged in from 18:00 (80% likely)" if kw else None})
    return out


def _car(expected: dict | None, not_expected: dict | None) -> dict:
    return {"device_id": "car", "vehicle_id": "car", "charger_id": None, "label": "Family car",
            "category": "vehicle", "capacity_kwh": 80.0, "soc_pct": 66.0, "connected": False, "power_w": None,
            "plan": {"current_mode": "idle", "current_reason": None, "next_change": None,
                     "steps": _steps(expected is not None)},
            "expected": expected, "not_expected": not_expected}


def _open(page, server, url: str, car: dict) -> None:  # noqa: F811
    vehicles = [{**VEHICLES[0], "soc_pct": 66.0, "expected": car["expected"],
                 "not_expected": car["not_expected"]}]
    page.route("**/api/controllable", lambda route: route.fulfill(json={"devices": [car], "step_minutes": 15}))
    page.route("**/api/vehicles", lambda route: route.fulfill(json=vehicles))
    page.route("**/api/chargers", lambda route: route.fulfill(json=CHARGERS))
    tl = {**car_timeline(), "expected": {"from": ARRIVAL.isoformat(), "soc_pct": 55.0, "probability": 0.8,
                                         "basis": "habits"} if car["expected"] else None}
    page.route("**/api/devices/*/timeline*", lambda route: route.fulfill(json=tl))
    page.goto(f"{server}{url}")


def _shot(page, name: str) -> None:  # noqa: F811
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=True)


def test_the_embedded_card_draws_the_expected_plan_with_the_note(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.set_viewport_size({"width": 520, "height": 720})
    _open(page, server, "/#/cars/car?embed=1", _car(EXPECTED, None))
    note = page.get_by_test_id("expected-session")
    expect(note).to_contain_text("Not plugged in, expected")
    expect(note).to_contain_text("80 % likely")
    chart = page.get_by_test_id("plan-chart")
    chart.locator(".main-svg").first.wait_for()
    layout = chart.evaluate("el => el.layout")
    kinds = [(s.get("type"), (s.get("line") or {}).get("dash")) for s in layout.get("shapes", [])]
    assert ("line", "dash") in kinds
    expect(page.get_by_test_id("ev-expected")).to_contain_text("80% likely")
    _shot(page, "embedded-card-expected")
    assert page.errors == []


def test_with_nothing_to_plan_the_chart_shows_with_the_note(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.set_viewport_size({"width": 520, "height": 720})
    _open(page, server, "/#/cars/car?embed=1", _car(None, {"reason": "no_target", "charger_id": "cp"}))
    expect(page.get_by_test_id("expected-session")).to_contain_text("Not plugged in: nothing to charge.")
    page.get_by_test_id("plan-chart").locator(".main-svg").first.wait_for()
    expect(page.get_by_test_id("nothing-planned")).to_have_count(0)
    _shot(page, "embedded-card-nothing-to-plan")
    assert page.errors == []


def _dashed(page, testid: str) -> list[str]:  # noqa: F811
    """The labels of the dashed lines' annotations in a timeline."""
    page.get_by_test_id(testid).locator(".main-svg").first.wait_for()
    return page.evaluate(
        f"[...document.querySelectorAll('[data-testid={testid}] .js-plotly-plot')]"
        ".flatMap(p => (p.layout.annotations || []).map(a => a.text))")


def test_the_car_page_timeline_shows_the_expected_arrival_and_the_note(server, page) -> None:  # noqa: F811
    _open(page, server, "/#/cars/car", _car(EXPECTED, None))
    sync_api.expect(page.get_by_test_id("timeline-expected")).to_contain_text("Not plugged in, expected")
    assert "expected" in _dashed(page, "device-timeline")
    names = page.evaluate(
        "[...document.querySelectorAll('[data-testid=device-timeline] .js-plotly-plot')]"
        ".flatMap(p => p.data.map(t => t.name))")
    assert "Expected plugged in" in names
    # The plan card under Future has no chart there: the note is the timeline's only.
    sync_api.expect(page.get_by_test_id("expected-session")).to_have_count(0)
    _shot(page, "car-page-timeline-expected")
    assert page.errors == []


def test_the_cars_page_and_home_name_the_expected_car(server, page) -> None:  # noqa: F811
    car = _car(EXPECTED, None)
    _open(page, server, "/#/cars", car)

    def group(route) -> None:
        data = route.fetch().json()
        for d in data.get("devices", []):
            if d.get("device_id") == "car":
                d["expected"] = EXPECTED
        route.fulfill(json=data)

    page.route("**/api/timeline/group*", group)
    page.goto(f"{server}/#/cars")
    sync_api.expect(page.get_by_test_id("timeline-expected").first).to_contain_text("Not plugged in, expected")
    _shot(page, "cars-page-expected")

    house = {**house_timeline("short"), "expected_cars": [
        {"vehicle_id": "car", "label": "Family car", "expected": EXPECTED, "not_expected": None}]}
    page.route("**/api/timeline/house*", lambda route: route.fulfill(json=house))
    page.goto(f"{server}/#/")
    # Its line of the next 24 hours: unplugged, the expected charging pale and outlined.
    line = page.locator('[data-testid=thread][data-device="car"]')
    sync_api.expect(line.get_by_test_id("thread-unplugged")).to_be_visible()
    sync_api.expect(line.get_by_test_id("thread-expected")).to_have_text("expected")
    page.get_by_role("button", name="Details", exact=True).click()
    sync_api.expect(page.get_by_test_id("timeline-expected")).to_contain_text("Family car: Not plugged in, expected")
    assert "Family car expected" in _dashed(page, "house-timeline")
    _shot(page, "home-expected")
    assert page.errors == []


def test_the_plan_page_shows_no_note_about_a_single_car(server, page) -> None:  # noqa: F811
    house = {**house_timeline("short"), "expected_cars": [
        {"vehicle_id": "car", "label": "Family car", "expected": None,
         "not_expected": {"reason": "no_target", "charger_id": "cp"}}]}
    page.route("**/api/timeline/house*", lambda route: route.fulfill(json=house))
    page.goto(f"{server}/#/plan")
    page.get_by_test_id("plan-timeline").locator(".main-svg").first.wait_for()
    sync_api.expect(page.get_by_test_id("timeline-expected")).to_have_count(0)
    assert page.errors == []
