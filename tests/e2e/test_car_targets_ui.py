"""Browser test: the car's timeline marks every target of its charge plan.

Serves the real frontend with mocked API answers (the house of
test_time_sections) and a car whose charge limit is 90 %: 90 % tomorrow
06:00 from the weekly plan, 100 % the day after 06:00 as a day override.
The planned charge level reaches 90 % tomorrow morning and 100 % the morning
after, with the top-off right before it.  Both targets are marked, apart
from the charge level line, the override told apart from the weekly target,
and the limit shows as a reference because a target is above it.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import page  # noqa: F401
from test_time_sections import server  # noqa: F401

NOW = datetime.now().astimezone().replace(second=0, microsecond=0)
TOMORROW_6 = (NOW + timedelta(days=1)).replace(hour=6, minute=0)
NEXT_6 = TOMORROW_6 + timedelta(days=1)
PLAN_START = NOW.replace(minute=NOW.minute - NOW.minute % 15)
PLAN_END = TOMORROW_6 + timedelta(hours=15)
END = NEXT_6 + timedelta(hours=6)
TOP_OFF = NEXT_6 - timedelta(minutes=42)


def _soc(t: datetime) -> tuple[float, float]:
    """(kW, SoC at the end of the step starting at *t*) of the plan."""
    if t < TOMORROW_6 - timedelta(hours=3):
        return 0.0, 60.0
    if t < TOMORROW_6:
        return 11.0, min(90.0, 60.0 + (t - (TOMORROW_6 - timedelta(hours=3))) / timedelta(hours=3) * 30.0 + 2.5)
    if t < TOMORROW_6 + timedelta(hours=11):
        return 0.0, 67.0 if t >= TOMORROW_6 + timedelta(hours=10) else 90.0
    if t < NEXT_6 - timedelta(hours=6):
        return 0.0, 67.0
    if t < NEXT_6 - timedelta(hours=4):
        return 9.0, 90.0
    if t < TOP_OFF - timedelta(minutes=18):
        return 0.0, 90.0
    if t < NEXT_6:
        return 11.0, 100.0
    return 0.0, 100.0


def timeline(device_id: str = "car") -> dict:
    iso = lambda t: t.isoformat()
    start = NOW - timedelta(hours=12)
    past = [{"t": iso(start + k * timedelta(minutes=5)), "kw": 0.0, "car_soc_pct": 60.0,
             "price": 0.30, "price_source": "actual"} for k in range(144)]
    plan, t = [], PLAN_START
    while t < PLAN_END:
        kw, soc = _soc(t)
        plan.append({"t": iso(t), "kw": kw, "car_soc_pct": soc, "price": 0.25, "price_source": "day_ahead",
                     "mode": "charge" if kw else "idle", "reason": None})
        t += timedelta(minutes=15)
    outlook, t = [], PLAN_END
    while t < END:
        kw, soc = _soc(t)
        outlook.append({"t": iso(t), "hours": 1.0, "kw": kw, "car_soc_pct": soc, "price": 0.28,
                        "price_source": "estimated"})
        t += timedelta(hours=1)
    return {
        "device_id": device_id, "view": "short", "now": iso(NOW), "start": iso(start), "end": iso(END),
        "plan_end": iso(PLAN_END), "outlook_end": iso(END), "derived": False,
        "tariff": {"id": "spot", "label": "Spot", "variable": True}, "band": None,
        "car_targets": [
            {"soc_pct": 90.0, "by": iso(TOMORROW_6), "source": "weekly"},
            {"soc_pct": 100.0, "by": iso(NEXT_6), "source": "override"},
            {"soc_pct": 80.0, "by": iso(NEXT_6 + timedelta(days=1)), "source": "weekly"},
        ],
        "car_charge_limit_pct": 90.0,
        "columns": ["kw", "car_soc_pct", "price"],
        "segments": [
            {"kind": "past", "start": iso(start), "end": iso(NOW), "step_minutes": 5, "rows": past},
            {"kind": "plan", "start": iso(PLAN_START), "end": iso(PLAN_END), "step_minutes": 15, "rows": plan},
            {"kind": "outlook", "start": iso(PLAN_END), "end": iso(END), "step_minutes": None, "rows": outlook},
        ],
    }


def open_car(page, url: str):  # noqa: F811
    page.route("**/api/devices/*/timeline*", lambda route: route.fulfill(json=timeline()))
    page.goto(url)
    chart = page.get_by_test_id("device-timeline")
    chart.locator(".main-svg").first.wait_for()
    return chart


def _traces(page) -> list[dict]:  # noqa: F811
    return page.evaluate(
        "[...document.querySelectorAll('[data-testid=device-timeline] .js-plotly-plot')]"
        ".flatMap(p => p.data.map(t => ({name: t.name, x: t.x, y: t.y, mode: t.mode,"
        " customdata: t.customdata, marker: t.marker && {symbol: t.marker.symbol, color: t.marker.color}})))"
    )


def test_both_targets_are_marked_and_the_top_off_reaches_the_second(server, page) -> None:  # noqa: F811
    open_car(page, f"{server}/#/cars/car")
    traces = _traces(page)
    by_name = {t["name"]: t for t in traces}
    weekly, override = by_name["Weekly target"], by_name["Day override"]
    # Both targets in range, at their SoC; the one after the range is not drawn.
    assert weekly["y"] == [90] and override["y"] == [100]
    assert weekly["mode"] == "markers"
    assert (weekly["marker"]["symbol"], override["marker"]["symbol"]) == ("diamond-open", "diamond")
    line = by_name["Planned car charge level"]
    assert weekly["marker"]["color"] != (line.get("marker") or {}).get("color")
    assert "Weekly target" in weekly["customdata"][0]
    assert "Day override" in override["customdata"][0] and "90 % limit" in override["customdata"][0]
    assert 90 in by_name["Charge limit"]["y"]
    # The plan reaches 100 % only with the top-off right before the second morning.
    planned = [y for y in by_name["Planned car charge level"]["y"]
               + by_name["Outlook car charge level"]["y"] if y is not None]
    assert max(planned) == 100 and 90 in planned
    # No text on the page claims 90 % for the 100 % day.
    assert "90% by " + NEXT_6.strftime("%a") not in page.inner_text("body")
    assert page.errors == []
