"""Browser test: the Plan page and the price range of the shared timeline.

Serves the real frontend with mocked API answers of a house with a battery,
a car and a heat pump:

* the Plan page reads: a toolbar with when the plan was made, one timeline
  of the house with a lane per kind of device it has, what comes next and
  what the plan expects to save; the old charts are gone;
* "Coming next" lists every change of the plan in time order, each with its
  device's page and its reason;
* the price strip of the shared timeline shades where 8 of 10 real prices
  landed where the learned price forecast estimated them (here on Home), and
  a chip switches it off;
* the old links to the plan still work.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import functools
import http.server
import json
import math
import threading
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import FRONTEND  # noqa: F401

NOW = datetime.now().astimezone().replace(second=0, microsecond=0)
PLAN_START = NOW.replace(minute=NOW.minute - NOW.minute % 15)
PLAN_END = (PLAN_START + timedelta(days=1)).replace(hour=0, minute=0) + timedelta(days=1)
OUTLOOK_END = PLAN_END + timedelta(days=3)
# Published to the end of tomorrow; estimated after.
PUBLISHED_UNTIL = PLAN_END


def _device(device_id: str, label: str, category: str, purpose: str, **extra) -> dict:
    return {
        "device_id": device_id, "label": label, "category": category, "purpose": purpose,
        "power_w": 0.0, "soc_pct": None, "available": True, "is_virtual": False,
        "control": "active", "control_targets": [device_id], "controlled_by": None, "controls": [], **extra,
    }


STATUS = {
    "configuration": {"state": "running", "problems": [], "devices": 5, "homeassistant": None},
    "timestamp": NOW.isoformat(), "planning": False,
    "grid_power_w": 420.0, "current_price_per_kwh": 0.3, "pv_opportunity_price_per_kwh": 0.08,
    "control": {"bat": "active", "car": "active", "hp": "active"}, "setpoints": [], "ledger": [],
    "devices": [
        _device("grid", "Grid meter", "meter", "metering", control=None, control_targets=[]),
        _device("pv", "Roof", "pv", "generation", control=None, control_targets=[]),
        _device("bat", "Home battery", "battery", "storage", soc_pct=48.0),
        _device("car", "Family car", "vehicle", "mobility", soc_pct=40.0),
        _device("hp", "Heat pump", "thermal_load", "heating_cooling", power_w=900.0),
    ],
}


def _price(t: datetime) -> float:
    return 0.30 + 0.08 * math.sin((t.hour + t.minute / 60 - 7) / 24 * 2 * math.pi)


def _house_row(t: datetime, hours: float | None = None, past: bool = False) -> dict:
    h = t.hour + t.minute / 60
    solar = max(0.0, 6.0 * math.sin((h - 6) / 14 * math.pi)) if 6 <= h <= 20 else 0.0
    household = 0.5 + (0.6 if 7 <= h < 9 or 18 <= h < 22 else 0.0)
    heating = 1.4 if 5 <= h < 8 or 17 <= h < 19 else 0.2
    car = 11.0 if not past and 1 <= h < 4 and t.date() == (PLAN_START + timedelta(days=1)).date() else 0.0
    battery = min(3.0, solar * 0.6) if 10 <= h < 15 else -1.5 if 18 <= h < 22 else 0.0
    net = household + heating + car + battery - solar
    estimated = t >= PUBLISHED_UNTIL
    price = _price(t) * (0.95 if estimated else 1.0)
    row = {
        "t": t.isoformat(), "solar_kw": round(solar, 2), "household_kw": household,
        "heating_cooling_kw": heating, "mobility_kw": car, "battery_kw": round(battery, 2),
        "soc_pct": 50.0 + 20 * math.sin(h / 24 * 2 * math.pi),
        "import_kw": round(max(net, 0.0), 2), "export_kw": round(max(-net, 0.0), 2),
        "price": round(price, 4),
        "price_source": "actual" if past else "estimated" if estimated else "day_ahead",
    }
    if hours is not None:
        row["hours"] = hours
    if estimated and STATE["band"]:
        row["price_low"], row["price_high"] = round(price - 0.04, 4), round(price + 0.03, 4)
    return row


def house_timeline(view: str) -> dict:
    mid = view == "mid"
    step = timedelta(hours=1) if mid else timedelta(minutes=5)
    start = NOW - (timedelta(days=7) if mid else timedelta(hours=12))
    n_past = int((NOW - start) / step)
    past = [_house_row(start + i * step, past=True) for i in range(n_past)]
    plan = [_house_row(PLAN_START + i * timedelta(minutes=15))
            for i in range(int((PLAN_END - PLAN_START) / timedelta(minutes=15)))]
    segments = [
        {"kind": "past", "start": start.isoformat(), "end": NOW.isoformat(), "step_minutes": 60 if mid else 5,
         "rows": past},
        {"kind": "plan", "start": PLAN_START.isoformat(), "end": PLAN_END.isoformat(), "step_minutes": 15,
         "rows": plan},
    ]
    end = PLAN_END
    if mid:
        segments.append({"kind": "outlook", "start": PLAN_END.isoformat(), "end": OUTLOOK_END.isoformat(),
                         "step_minutes": None,
                         "rows": [_house_row(PLAN_END + timedelta(hours=h), hours=1.0) for h in range(72)]})
        end = OUTLOOK_END
    return {
        "device_id": None, "view": view, "now": NOW.isoformat(), "start": start.isoformat(),
        "end": end.isoformat(), "plan_end": PLAN_END.isoformat(),
        "outlook_end": OUTLOOK_END.isoformat() if mid else None, "derived": False,
        "tariff": {"id": "spot", "label": "Spot", "variable": True,
                   "estimate": "spot_forecast" if STATE["band"] else "weekly_mean"},
        "band": None, "car_targets": [], "car_charge_limit_pct": None,
        "columns": ["solar_kw", "household_kw", "heating_cooling_kw", "mobility_kw", "battery_kw", "soc_pct",
                    "import_kw", "export_kw", "price"],
        "segments": segments,
        "tariffs": [{"id": "spot", "label": "Spot", "default": True, "variable": True, "devices": []}],
    }


def _at(hours: float) -> str:
    return (PLAN_START + timedelta(hours=hours)).isoformat()


def controllable() -> list[dict]:
    """Plan steps from the start of the plan: the battery charges on solar at
    noon and gives in the evening, the car charges in the night, the heat pump
    runs in the morning."""
    night = (PLAN_START + timedelta(days=1)).replace(hour=1, minute=0)
    h = lambda t: (t - PLAN_START) / timedelta(hours=1)
    noon = PLAN_START.replace(hour=11, minute=0)
    noon = noon if noon > NOW else noon + timedelta(days=1)
    evening = noon.replace(hour=18)
    morning = night.replace(hour=5)
    return [
        {"device_id": "bat", "label": "Home battery", "category": "battery", "purpose": "storage",
         "plan": {"current_mode": "idle", "steps": [
             {"ts": _at(0), "mode": "idle", "planned_kw": 0.0, "reason": None},
             {"ts": _at(h(noon)), "mode": "charge_from_pv", "planned_kw": 3.0,
              "reason": "Solar surplus at noon, stored for the expensive evening."},
             {"ts": _at(h(noon) + 3), "mode": "idle", "planned_kw": 0.0, "reason": None},
             {"ts": _at(h(evening)), "mode": "discharge", "planned_kw": -1.5,
              "reason": "The evening is the most expensive time of the day."},
             {"ts": _at(h(evening) + 4), "mode": "idle", "planned_kw": 0.0, "reason": None},
         ]}},
        {"device_id": "car", "vehicle_id": "car", "charger_id": "cp", "label": "Family car",
         "category": "vehicle",
         "plan": {"current_mode": "idle", "steps": [
             {"ts": _at(0), "mode": "idle", "planned_kw": 0.0, "reason": None},
             {"ts": _at(h(night)), "mode": "charge_from_grid", "planned_kw": 11.0,
              "reason": "The cheapest hours before you leave at 07:00."},
             {"ts": _at(h(night) + 3), "mode": "idle", "planned_kw": 0.0, "reason": None},
         ]}},
        {"device_id": "hp", "label": "Heat pump", "category": "thermal_load", "purpose": "heating_cooling",
         "plan": {"current_mode": "idle", "steps": [
             {"ts": _at(0), "mode": "idle", "planned_kw": 0.0, "reason": None},
             {"ts": _at(h(morning)), "mode": "run", "planned_kw": 1.4,
              "reason": "Heats ahead of the morning price peak."},
             {"ts": _at(h(morning) + 3), "mode": "idle", "planned_kw": 0.0, "reason": None},
         ]}},
    ]


def savings() -> dict:
    today = NOW.date()
    return {"days": [
        {"date": (today - timedelta(days=1)).isoformat(), "realized": 1.2, "planned": None},
        {"date": today.isoformat(), "realized": 0.4, "planned": 0.92},
        {"date": (today + timedelta(days=1)).isoformat(), "realized": None, "planned": 1.65},
    ]}


STATE: dict = {"band": True, "devices": True}


def _answer(path: str, query: dict) -> object:
    if path == "/api/status":
        return STATUS
    if path == "/api/timeline/house":
        return house_timeline(query.get("view", ["short"])[0])
    if path == "/api/plan":
        return {"created_at": PLAN_START.isoformat(), "step_minutes": 15, "timestamps": [], "intents": [],
                "devices": {}, "outlook": []}
    if path == "/api/controllable":
        return {"devices": controllable() if STATE["devices"] else []}
    if path == "/api/savings":
        return savings()
    if path in ("/api/vehicles", "/api/chargers", "/api/ledger", "/api/learned"):
        return []
    return {}


@pytest.fixture(autouse=True)
def _fresh_state() -> None:
    """Each test starts from the same answers (the server is the module's)."""
    STATE.update(band=True, devices=True)


@pytest.fixture(scope="module")
def server():
    if not (FRONTEND / "index.html").exists():
        pytest.skip("frontend not built (npm run build in frontend/)")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args) -> None:  # quiet
            pass

        def _json(self, body: object) -> None:
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            self._json({})

        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path == "/api/stream":
                self.send_response(404)
                self.end_headers()
                return
            if url.path.startswith("/api/"):
                self._json(_answer(url.path, parse_qs(url.query)))
                return
            if "." not in url.path.rsplit("/", 1)[-1]:
                self.path = "/index.html"
            super().do_GET()

    Handler.extensions_map = {**Handler.extensions_map, ".js": "application/javascript"}
    srv = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(FRONTEND))
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_the_plan_page_reads_timeline_coming_next_and_planned_saving(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/plan")
    # In short: what happens next; when the plan was made is behind Details.
    expect(page.get_by_test_id("answer-line")).to_be_visible()
    expect(page.get_by_test_id("plan-meta")).to_have_count(0)
    page.get_by_test_id("plan-coming-next").get_by_test_id("details-toggle").click()
    expect(page.get_by_test_id("plan-meta")).to_contain_text("Plan made")
    expect(page.get_by_role("button", name="Refresh plan")).to_be_visible()

    timeline = page.get_by_test_id("plan-timeline")
    timeline.locator(".main-svg").first.wait_for()
    # A lane per kind of device the house has, the price below.
    expect(timeline).to_have_attribute("data-lanes", "household,battery,cars,heating")
    expect(timeline).to_have_attribute("data-price", "shown")
    # Opens on the whole plan and the outlook.
    expect(timeline.locator("button.range-btn.active")).to_have_text("Plan")

    # The old charts are gone.
    for gone in ("plan-flow", "plan-forecast", "plan-outlook", "plan-storage", "plan-mobility",
                 "plan-heating_cooling"):
        expect(page.get_by_test_id(gone)).to_have_count(0)
    expect(page.locator(".panel", has_text="Electricity prices")).to_have_count(0)

    # Coming next: every change in time order, the device's page, the reason.
    items = page.get_by_test_id("coming-item")
    expect(items.first).to_be_visible()
    # Three rows, the rest behind "more".
    expect(items).to_have_count(3)
    page.get_by_test_id("plan-coming-next").get_by_test_id("reasons-more").click()
    texts = items.all_text_contents()
    # Starts and stops of three devices in the next 24 hours (how many fall in depends on the clock).
    assert 4 <= len(texts) <= 10, texts
    assert any("Home battery" in t and "starts charging" in t for t in texts), texts
    assert any("stops charging" in t for t in texts), texts
    assert any("Family car" in t and "at 11 kW" in t for t in texts), texts
    car = items.filter(has_text="Family car").first
    assert car.get_by_role("link").get_attribute("href") == "#/cars/car"
    car.get_by_test_id("coming-why").click()
    expect(page.locator(".ctrl-reason")).to_have_text("The cheapest hours before you leave at 07:00.")
    page.keyboard.press("Escape")

    # Planned saving: the days to come, marked as a forecast, no total.
    saving = page.get_by_test_id("plan-saving")
    expect(saving.locator("dt")).to_have_text(["Rest of today", "Tomorrow"])
    expect(saving).to_contain_text("A forecast")
    expect(saving.get_by_role("link", name="Savings ›")).to_have_attribute("href", "#/savings")
    assert page.errors == []


def test_the_plan_timeline_on_a_phone_has_small_marks_between_its_time_labels(server, page) -> None:  # noqa: F811
    page.set_viewport_size({"width": 375, "height": 800})
    page.goto(f"{server}/#/plan")
    timeline = page.get_by_test_id("plan-timeline")
    timeline.locator(".main-svg").first.wait_for()
    plot = "document.querySelector('[data-testid=plan-timeline] .js-plotly-plot')"

    def marks(label: str) -> tuple[int, int]:
        timeline.locator(f'button.range-btn:text-is("{label}")').click()
        page.wait_for_timeout(800)
        return page.evaluate(
            f"(() => {{ const p = {plot}; const x = p && p.layout.xaxis; "
            "return x && x.tickvals ? [x.tickvals.length, ((x.minor || {}).tickvals || []).length] : [0, 0] })()")

    # Short: labels 6 or 12 hours apart, small marks every 3 hours between them.
    labels, minor = marks("Short")
    assert labels >= 2
    assert minor >= 2
    assert page.evaluate("document.documentElement.scrollWidth") <= 375
    # Mid (days) and the longest range: marks left out where they would run together.
    assert marks("Mid")[1] == 0
    assert marks("Long")[1] == 0
    assert page.evaluate("document.documentElement.scrollWidth") <= 375
    assert page.errors == []


def test_nothing_coming_says_so(server, page) -> None:  # noqa: F811
    STATE["devices"] = False
    page.goto(f"{server}/#/plan")
    sync_api.expect(page.get_by_test_id("coming-none")).to_be_visible()
    sync_api.expect(page.get_by_test_id("coming-item")).to_have_count(0)


def test_the_home_timeline_shades_the_price_range(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/")
    page.get_by_role("button", name="Details", exact=True).click()
    timeline = page.get_by_test_id("house-timeline")
    timeline.locator(".main-svg").first.wait_for()
    # The short view ends with the plan, before the estimated prices: the outlook has them.
    timeline.locator('button.range-btn:text-is("Mid")').click()
    expect(timeline.get_by_test_id("timeline-price-note")).to_contain_text(
        "8 of 10 of its estimates landed inside the shaded range")
    fills = timeline.locator(".js-plotly-plot .fills path")
    expect(fills).not_to_have_count(0)
    with_band = fills.count()
    # The range is a layer like the others.
    timeline.get_by_test_id("timeline-chip-price_range").click()
    page.wait_for_function(f"document.querySelectorAll('[data-testid=house-timeline] .fills path').length < {with_band}")
    assert page.errors == []


def test_without_a_learned_forecast_there_is_no_range(server, page) -> None:  # noqa: F811
    STATE["band"] = False
    page.goto(f"{server}/#/plan")
    timeline = page.get_by_test_id("plan-timeline")
    timeline.locator(".main-svg").first.wait_for()
    sync_api.expect(timeline.get_by_test_id("timeline-price-note")).to_contain_text("mean of the last week")
    sync_api.expect(timeline.get_by_test_id("timeline-chip-price_range")).to_have_count(0)


@pytest.mark.parametrize(("path", "landing"), [("/#/plan", "#/plan"), ("/#/plan/car", "#/cars/car")])
def test_old_links_to_the_plan_still_work(server, page, path, landing) -> None:  # noqa: F811
    page.goto(f"{server}{path}")
    page.wait_for_function(f"location.hash === {json.dumps(landing)}")
