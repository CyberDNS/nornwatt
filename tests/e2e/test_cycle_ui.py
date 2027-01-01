"""Browser test: the on/off cycle of a heat pump that runs and pauses, on its
device page (timeline and Learning card), on the Heating & cooling page, and
not on Home.

The heat pump's learned forecast is the real one (``LearnedConsumptionForecast``
on a faked history, running for 55 minutes now); its timeline is built from
that forecast like the server does, the rest is the mocked house of
test_time_sections.  ``CYCLE_SCREENSHOTS=<dir>`` saves a screenshot of each
view.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from helpers.fake_ha_client import FakeHAClient
from test_first_start import run_async
from test_plan_page import house_timeline
from test_time_sections import server  # noqa: F401

from nornwatt.plugins.learned.forecast import LearnedConsumptionForecast

NOW = datetime.now().astimezone().replace(second=0, microsecond=0)
# The 5-minute buckets of the history start on the grid.
GRID = NOW.replace(minute=NOW.minute - NOW.minute % 5)
POWER = "sensor.heatpump_power"
STEP = timedelta(minutes=5)
SHOTS = os.environ.get("CYCLE_SCREENSHOTS")
RUN, PAUSE = (12, 15, 18), (15, 18, 21)   # 5-minute steps


def _rows() -> list[tuple[datetime, float]]:
    """Five days of runs (60–90 min at 3 kW) and pauses (75–105 min), the
    last run started 55 minutes ago."""
    rows: list[tuple[datetime, float]] = []
    ts = GRID.astimezone(UTC) - timedelta(minutes=55) - timedelta(days=5)
    i = 0
    while ts < GRID - timedelta(minutes=55):
        for k in range(PAUSE[i % 3]):
            rows.append((ts + STEP * k, 40.0))
        ts += STEP * PAUSE[i % 3]
        for k in range(RUN[(i + 1) % 3]):
            rows.append((ts + STEP * k, 3000.0))
        ts += STEP * RUN[(i + 1) % 3]
        i += 1
    ts = GRID.astimezone(UTC) - timedelta(minutes=55)
    rows = [r for r in rows if r[0] < ts - STEP * 18]
    rows += [(ts - STEP * (18 - k), 40.0) for k in range(18)]
    rows += [(ts + STEP * k, 3000.0) for k in range(11)]
    return rows


def _ha() -> FakeHAClient:
    ha = FakeHAClient()
    today = NOW.date()
    power = []
    for d in range(40, 0, -1):
        day = today - timedelta(days=d)
        for h in range(24):
            ts = datetime(day.year, day.month, day.day, h).astimezone(UTC)
            w = 1100.0 + 300.0 * (h < 7)
            power.append({"start": ts, "mean": w, "min": w - 1.0, "max": w + 1.0})
    ha.statistics = {POWER: power}
    return ha


@pytest.fixture(scope="module")
def heat_pump() -> dict:
    rows = _rows()

    async def recent(begin: datetime, end: datetime) -> list[tuple[datetime, float]]:
        return [(t, w) for t, w in rows if begin <= t <= end]

    provider = LearnedConsumptionForecast("hp_forecast", _ha(), POWER, recent_source=recent,
                                          clock=lambda: NOW + timedelta(minutes=3))

    async def build() -> tuple:
        await provider.get_forecast(timedelta(hours=1))
        if provider._refit_task is not None:
            await provider._refit_task
        points = await provider.get_forecast(timedelta(hours=12))
        return points, await provider.diagnostics(detail=True)

    points, learned = run_async(build())
    cycle = provider.cycle_now()
    assert cycle is not None, learned["cycle"]
    return {"points": points, "learned": {**learned, "kind": "consumption", "device_id": "hp",
                                          "label": "Heat pump"}, "cycle": cycle}


def _timeline(hp: dict, view: str) -> dict:
    """The heat pump's timeline as the server builds it: measured, and ahead
    its forecast (not controlled) with the slots the cycle corrects."""
    iso = lambda t: t.isoformat()
    plan_start = NOW.replace(minute=NOW.minute - NOW.minute % 15)
    mid = view == "mid"
    step = timedelta(hours=1) if mid else timedelta(minutes=15)
    first = plan_start.replace(minute=0) if mid else plan_start
    plan_end = first + timedelta(hours=12)
    cycle = dict(hp["cycle"])
    slots = {datetime.fromisoformat(s["t"]): s for s in cycle.pop("slots")}

    def mean(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 3) if values else None

    def at(t0: datetime, key: str | None) -> float | None:
        t1 = t0 + step
        if key is None:
            vals = [p.value for p in hp["points"] if t0 <= p.timestamp < t1]
            if not vals:
                vals = [p.value for p in hp["points"] if p.timestamp <= t0][-1:]
            return mean(vals)
        return mean([s[key] for t, s in slots.items() if t0 <= t < t1])

    plan = []
    t = first
    while t < plan_end:
        plan.append({"t": iso(t), "forecast_kw": at(t, None), "cycle_hold": at(t, "hold"),
                     "cycle_on": at(t, "on"), "reason": None, "mode": None,
                     "price": 0.25, "price_source": "day_ahead"})
        t += step
    past_step = timedelta(hours=1) if mid else STEP
    start = NOW - (timedelta(days=2) if mid else timedelta(hours=6))
    past = []
    t = start
    while t < NOW:
        vals = [w for ts, w in _rows() if t <= ts < t + past_step]
        past.append({"t": iso(t), "kw": round(sum(vals) / len(vals) / 1000, 3) if vals else None,
                     "price": 0.2, "price_source": "actual"})
        t += past_step
    return {
        "device_id": "hp", "view": view, "now": iso(NOW), "start": iso(start), "end": iso(plan_end),
        "plan_end": iso(plan_end), "outlook_end": None, "derived": False,
        "tariff": {"id": "spot", "label": "Spot", "variable": True}, "band": None,
        "car_targets": [], "car_charge_limit_pct": None, "reasons_until": None, "cycle": cycle,
        "columns": ["kw", "forecast_kw", "cycle_hold", "cycle_on", "price"],
        "segments": [
            {"kind": "past", "start": iso(start), "end": iso(NOW), "step_minutes": 60 if mid else 5, "rows": past},
            {"kind": "plan", "start": iso(first), "end": iso(plan_end), "step_minutes": 60 if mid else 15,
             "rows": plan},
        ],
    }


def _route(page, hp: dict) -> None:  # noqa: F811
    def device(route) -> None:
        view = "mid" if "view=mid" in route.request.url else "short"
        if "/devices/hp/" in route.request.url:
            route.fulfill(json=_timeline(hp, view))
        else:
            route.fallback()

    def group(route) -> None:
        data = route.fetch().json()
        view = "mid" if "view=mid" in route.request.url else "short"
        for k, d in enumerate(data.get("devices", [])):
            if d.get("device_id") == "hp":
                mine = _timeline(hp, view)
                mine["columns"] = [c for c in mine["columns"] if c != "price"]
                data["devices"][k] = mine
        route.fulfill(json=data)

    def learned(route) -> None:
        route.fulfill(json=[hp["learned"]] if "hp" in route.request.url else [])

    page.route("**/api/devices/*/timeline*", device)
    page.route("**/api/timeline/group*", group)
    page.route("**/api/learned*", learned)


def _url(server: str, path: str) -> str:  # noqa: F811
    return f"{server}/#{path}"


def _shot(page, name: str, target=None) -> None:  # noqa: F811
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        (target or page).screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _layouts(page, testid: str) -> list[dict]:  # noqa: F811
    page.get_by_test_id(testid).locator(".main-svg").first.wait_for()
    page.wait_for_timeout(300)
    return page.evaluate(
        f"[...document.querySelectorAll('[data-testid={testid}] .js-plotly-plot')]"
        ".map(p => ({annotations: (p.layout.annotations || []).map(a => a.text),"
        " shapes: (p.layout.shapes || []).length, hovers: p.data.flatMap(t => t.customdata || [])}))")


def test_the_device_page_says_when_the_heat_pump_likely_stops(server, page, heat_pump) -> None:  # noqa: F811
    expect = sync_api.expect
    _route(page, heat_pump)
    page.goto(_url(server, "/devices/hp"))
    (chart,) = _layouts(page, "device-timeline")
    assert any(a.startswith("likely stops ~") for a in chart["annotations"])
    assert any("on/off cycle:" in str(h) for h in chart["hovers"])
    _shot(page, "device-timeline", page.get_by_test_id("device-timeline"))
    # What was learned (the on/off cycle) and the forecast model are on the
    # details page under Learning; the forecast model is folded.
    page.goto(_url(server, "/learning/devices/hp"))
    page.get_by_test_id("details-forecast").locator("summary").click()
    times = page.get_by_test_id("cycle-times")
    expect(times).to_contain_text("likely stops around")
    expect(page.get_by_test_id("cycle-forecast-note")).to_contain_text("Running since")
    page.get_by_test_id("cycle-forecast-note").scroll_into_view_if_needed()
    _shot(page, "learning-forecast", page.get_by_test_id("cycle-forecast-note").locator(".."))
    times.scroll_into_view_if_needed()
    _shot(page, "learning-cycle-card", times.locator("xpath=ancestor::div[contains(@class,'subpanel')][1]"))
    assert page.errors == []


def test_the_heating_page_marks_it_in_the_heat_pumps_lane_and_home_does_not(server, page, heat_pump) -> None:  # noqa: F811
    _route(page, heat_pump)
    page.goto(_url(server, "/heating"))
    charts = _layouts(page, "device-timeline")
    assert any(a.startswith("likely stops ~") for c in charts for a in c["annotations"])
    _shot(page, "heating-timeline", page.get_by_test_id("device-timeline"))
    page.route("**/api/timeline/house*", lambda route: route.fulfill(json=house_timeline("short")))
    page.goto(_url(server, "/"))
    page.get_by_role("button", name="Details", exact=True).click()  # the house timeline is under Details
    charts = _layouts(page, "house-timeline")
    # Nor does any line of the next 24 hours name the cycle.
    assert "likely" not in page.get_by_test_id("day-threads").inner_text()
    assert not any(a.startswith("likely") for c in charts for a in c["annotations"])
    assert not any("on/off cycle" in str(h) for c in charts for h in c["hovers"])
    assert page.errors == []
