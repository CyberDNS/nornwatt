"""Browser test: devices that belong together, and pages in the order of time.

Serves the real frontend with mocked API answers of a house with a cooler on
a plug, a heat pump that is only measured, and a car at a charger:

* a plug and the device it switches are one device (one row, one page);
* a device is listed under what it is for (the heat pump under heating and
  cooling although Nornwatt only measures it);
* every device page reads now, future, past, and a section a device has
  nothing for says why;
* every device and group page opens with the timeline: a group page with a
  Combined lane, a lane per device and the price once, and no other charts;
* a row of the savings opens the page that shows it (a car's savings are kept
  per charger and shown with the car; battery wear as part of the batteries' saving).

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import functools
import http.server
import json
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import FIGURES, FRONTEND, _savings  # noqa: F401
from test_savings_ranges import _timeline as _savings_timeline

# The `groups` of every /api/savings/timeline request the fake server got.
TIMELINE_GROUPS: list[str] = []


def _device(device_id: str, label: str, category: str, purpose: str, **extra) -> dict:
    return {
        "device_id": device_id, "label": label, "category": category, "purpose": purpose,
        "power_w": 0.0, "soc_pct": None, "available": True, "is_virtual": False,
        "control": None, "control_targets": [], "controlled_by": None, "controls": [], **extra,
    }


STATUS = {
    "configuration": {"state": "running", "problems": [], "devices": 7, "homeassistant": None},
    "timestamp": datetime.now().astimezone().isoformat(),
    "grid_power_w": 420.0, "current_price_per_kwh": 0.3, "pv_opportunity_price_per_kwh": 0.08,
    "control": {"aq": "active", "cp": "active", "bat": "active"},
    "setpoints": [], "ledger": [],
    "devices": [
        _device("grid", "Grid meter", "meter", "metering", power_w=420.0),
        _device("bat", "Battery", "battery", "storage", soc_pct=50.0, control="active", control_targets=["bat"]),
        _device("aq", "Aquarium", "thermal_load", "heating_cooling", control="active",
                control_targets=["aq"], controlled_by="aq_plug"),
        _device("aq_plug", "Aquarium plug", "switch", "heating_cooling", control="active",
                control_targets=["aq"], controls=["aq"]),
        _device("hp", "Heat pump", "consumer", "heating_cooling", power_w=900.0),
        _device("car", "Family car", "vehicle", "mobility", soc_pct=40.0, power_w=None,
                control="active", control_targets=["cp"]),
        _device("cp", "Wallbox", "charger", "mobility", available=False, control="active",
                control_targets=["cp"]),
    ],
}
VEHICLES = [{"vehicle_id": "car", "label": "Family car", "charger_id": None, "connected": False,
             "soc_pct": 40.0, "next_days": [], "charge_limit_soc_pct": 90.0}]
CHARGERS = [{"charger_id": "cp", "label": "Wallbox", "plugged": False, "power_w": 0.0,
             "default_vehicle": "car", "session": None, "vehicles": [{"vehicle_id": "car", "label": "Family car"}]}]
GROUPS = [
    {"id": "batteries", "kind": "batteries", "label": "Batteries", "wear": True},
    # Kept per charger, shown with its default car.
    {"id": "cp", "kind": "car", "label": "Family car", "vehicle_id": "car", "charger_id": "cp"},
    {"id": "aq", "kind": "device", "label": "Aquarium", "unit": "°C",
     "bottom_threshold": 18.0, "top_threshold": 20.5},
]


def _answer(path: str, query: dict) -> object:
    if path == "/api/status":
        return STATUS
    if path == "/api/vehicles":
        return VEHICLES
    if path == "/api/chargers":
        return CHARGERS
    if path == "/api/savings":
        data = _savings(24 * float(query.get("days", ["1"])[0]), 96)
        data["groups"] = GROUPS
        for holder in [data["totals"], data["all_time"]]:
            holder["real_wear"], holder["uncontrolled_wear"] = 0.05, 0.03
        return data
    if path == "/api/savings/timeline":
        wanted = [g for g in query.get("groups", [""])[0].split(",") if g]
        TIMELINE_GROUPS.append(",".join(wanted))
        data = _savings_timeline(float(query.get("days", ["7"])[0]), 96)
        if wanted:  # as the endpoint: only these groups' lanes and series
            lanes = [{**lane, "series": [x for x in lane["series"] if x["id"] in wanted]} for lane in data["lanes"]]
            data["lanes"] = [lane for lane in lanes if lane["series"]]
        return data
    if path == "/api/savings/slots":
        return {"totals": None, "slots": []}
    if path == "/api/history":
        now = datetime.now().astimezone().replace(second=0, microsecond=0)
        rows = [{"t": (now - timedelta(minutes=5 * i)).isoformat(), "power_w": 100.0, "soc_pct": None,
                 "pos_w": 100.0, "neg_w": 0.0} for i in range(12)]
        ids = [d for d in query.get("device_ids", [""])[0].split(",") if d]
        return {"resolution": "5m", "bucket_minutes": 5, "measurements": {d: rows for d in ids},
                "derived": [], "ledger": {}}
    if path == "/api/devices/energy":
        return {"devices": {"hp": {"in_kwh": 4.2, "out_kwh": 0.0, "peak_w": 1800.0},
                            "bat": {"in_kwh": 1.5, "out_kwh": 0.75, "peak_w": 900.0},
                            "cp": {"in_kwh": 6.0, "out_kwh": 0.0, "peak_w": 11000.0}}}
    if path == "/api/forecast":
        start = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
        return {"timestamps": [(start + timedelta(minutes=15 * i)).isoformat() for i in range(8)],
                "step_minutes": 15,
                "consumption_by_device": [{"device_id": "hp", "label": "Heat pump",
                                           "purpose": "heating_cooling", "kw": [1.0] * 8}]}
    if path.startswith("/api/devices/") and path.endswith("/timeline"):
        return _timeline(path.split("/")[3], query.get("view", ["short"])[0])
    if path == "/api/timeline/group":
        return _group(query.get("devices", [""])[0].split(","), query.get("view", ["short"])[0])
    if path in ("/api/learned", "/api/ledger"):
        return []
    if path == "/api/controllable":
        return {"devices": []}
    return {}


def _timeline(device_id: str, view: str) -> dict:
    """A device's timeline: an hour measured, two hours planned and, in the
    mid view, three outlook hours after them."""
    now = datetime.now().astimezone().replace(second=0, microsecond=0)
    plan_start = now.replace(minute=now.minute - now.minute % 15)
    plan_end = plan_start + timedelta(hours=2)
    iso = lambda t: t.isoformat()
    head = {"device_id": device_id, "view": view, "now": iso(now), "derived": False,
            "tariff": {"id": "spot", "label": "Spot", "variable": True}, "band": None, "car_targets": [], "car_charge_limit_pct": None}
    if view == "long":
        days = [now.replace(hour=0, minute=0) - timedelta(days=d) for d in range(3)][::-1]
        return {**head, "start": iso(days[0]), "end": iso(days[-1] + timedelta(days=1)),
                "plan_end": None, "outlook_end": None, "columns": ["in_kwh", "out_kwh"],
                "segments": [{"kind": "past", "start": iso(days[0]), "end": iso(now), "step_minutes": 1440,
                              "rows": [{"t": iso(d), "in_kwh": 2.0, "out_kwh": 1.0} for d in days]}]}
    mid = view == "mid"
    step = timedelta(hours=1) if mid else timedelta(minutes=5)
    start = now - (timedelta(days=7) if mid else timedelta(hours=12))
    past = [{"t": iso(now - step * i), "kw": 0.5, "soc_pct": 50.0, "price": 0.2, "price_source": "actual"}
            for i in range(12)][::-1]
    plan = [{"t": iso(plan_start + timedelta(minutes=15 * i)), "kw": 1.0, "soc_pct": 55.0, "reason": "Cheap hour",
             "mode": "charge", "price": 0.25, "price_source": "estimated" if i > 4 else "day_ahead"}
            for i in range(8)]
    segments = [
        {"kind": "past", "start": iso(start), "end": iso(now), "step_minutes": 60 if mid else 5, "rows": past},
        {"kind": "plan", "start": iso(plan_start), "end": iso(plan_end), "step_minutes": 15, "rows": plan},
    ]
    if mid:
        segments.append({"kind": "outlook", "start": iso(plan_end), "end": iso(plan_end + timedelta(hours=3)),
                         "step_minutes": None, "rows": [
                             {"t": iso(plan_end + timedelta(hours=h)), "hours": 1.0, "kw": -0.8, "soc_pct": 40.0,
                              "price": 0.3, "price_source": "estimated"} for h in range(3)]})
    return {**head, "start": iso(start), "end": iso(plan_end + (timedelta(hours=3) if mid else timedelta(0))),
            "plan_end": iso(plan_end), "outlook_end": iso(plan_end + timedelta(hours=3)) if mid else None,
            "columns": ["kw", "soc_pct", "price"], "segments": segments}


def _group(ids: list[str], view: str) -> dict:
    """The timelines of *ids* without price, and the group's: their sum with each part."""
    devices = [_timeline(i, view) for i in ids]
    group = _timeline("", view)
    group["device_id"] = None
    for s in group["segments"]:
        for r in s["rows"]:
            r["parts"] = {i: r.get("kw") or 0.0 for i in ids}
            if r.get("kw") is not None:
                r["kw"] *= len(ids)
    for t in devices:
        t["columns"] = [c for c in t["columns"] if c != "price"]
        for s in t["segments"]:
            for r in s["rows"]:
                r.pop("price", None)
                r.pop("price_source", None)
    return {"group": group, "devices": devices}


EXPECTED_ORDER = ["device-timeline", "section-now", "section-future", "section-past"]


def _timeline_first(pg, expected: list[str] = EXPECTED_ORDER) -> None:
    """The timeline is the first thing on the page, above Now (*expected*:
    the timeline and the page's sections, in their order)."""
    sync_api.expect(pg.get_by_test_id("device-timeline")).to_be_visible()
    # Read the order once the page has settled: right after a hash navigation
    # the previous page can be on its way out while this one mounts.
    query = (
        "[...document.querySelectorAll('[data-testid^=\"section-\"], [data-testid=device-timeline]')]"
        ".map(e => e.dataset.testid)"
    )
    deadline = time.monotonic() + 10
    while (order := pg.evaluate(query)) != expected and time.monotonic() < deadline:
        pg.wait_for_timeout(100)
    assert order == expected, order
    # No other chart of its own: no history, no group charts, no plan charts in Future.
    for gone in ("device-history", "purpose-history", "purpose-forecast"):
        sync_api.expect(pg.get_by_test_id(gone)).to_have_count(0)
    sync_api.expect(pg.get_by_test_id("section-future").locator(".js-plotly-plot")).to_have_count(0)


@pytest.fixture(scope="module")
def server():
    if not (FRONTEND / "index.html").exists():
        pytest.skip("frontend not built (npm run build in frontend/)")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args) -> None:  # quiet
            pass

        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path == "/api/stream":
                self.send_response(404)
                self.end_headers()
                return
            if url.path.startswith("/api/"):
                body = json.dumps(_answer(url.path, parse_qs(url.query))).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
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


def test_a_plug_and_its_device_are_one_and_devices_are_listed_by_purpose(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/devices")
    heating = page.get_by_test_id("devices-heating_cooling")
    expect(heating).to_be_visible()
    rows = heating.locator(".now-row")
    # The cooler with its plug named on its row, and the heat pump that is only measured.
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("Aquarium")
    expect(rows.nth(0).locator(".now-badge")).to_contain_text(["Through Aquarium plug"])
    expect(rows.nth(1)).to_contain_text("Heat pump")
    # The same head as the cards on Home, with the group's page.
    expect(heating.locator(".section-link")).to_have_attribute("href", "#/heating")
    # Cars first, then the chargers no car is plugged in at.
    mobility = page.get_by_test_id("devices-mobility")
    expect(mobility.locator(".now-row .now-name")).to_have_text(["Family car", "Wallbox"])
    # A charger without a car is not a fault.
    charger = mobility.get_by_test_id("device-now-cp")
    expect(charger).to_have_attribute("data-kind", "charger")
    expect(charger.locator(".now-badge")).to_have_text(["Idle", "No car plugged in"])
    expect(charger.locator(".now-badge.warn")).to_have_count(0)

    # The plug has no page of its own: it opens the cooler's.
    page.goto(f"{server}/#/devices/aq_plug")
    page.wait_for_url("**/#/devices/aq")
    expect(page.get_by_test_id("switched-through")).to_contain_text("Aquarium plug")
    assert page.errors == []


def test_a_device_page_reads_now_future_past_and_says_why_a_part_is_empty(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/devices/hp")
    for when in ("now", "future", "past"):
        expect(page.get_by_test_id(f"section-{when}")).to_be_visible()
    order = page.evaluate(
        "[...document.querySelectorAll('[data-testid^=\"section-\"]')].map(e => e.dataset.testid)"
    )
    assert order == ["section-now", "section-future", "section-past"]
    expect(page.get_by_test_id("control-level")).to_have_text("Measured only")
    # Nothing is planned, saved or learned for a device that is only measured: each part says so.
    expect(page.get_by_test_id("device-future-none")).to_be_visible()
    expect(page.get_by_test_id("device-savings-none")).to_contain_text("only measures this device")
    expect(page.get_by_test_id("device-learned-none")).to_be_visible()
    # One timeline on top, one lane, instead of a separate history chart.
    _timeline_first(page)
    expect(page.get_by_test_id("device-timeline")).to_have_attribute("data-lanes", "hp")
    assert page.errors == []


def test_the_timeline_remembers_its_view_and_the_plan_panel_has_no_chart(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    start = datetime.now().astimezone().replace(second=0, microsecond=0)
    battery = {"device_id": "bat", "label": "Battery", "category": "battery", "capacity_kwh": 10.0,
               "soc_pct": 50.0, "power_w": 500.0, "plan": {
                   "current_mode": "charge", "current_reason": "Cheap hour", "next_change": None,
                   "steps": [{"ts": (start + timedelta(minutes=15 * i)).isoformat(), "mode": "charge",
                              "planned_kw": 1.0, "soc_pct": 55.0, "reason": "Cheap hour"} for i in range(8)]}}
    page.route("**/api/controllable", lambda route: route.fulfill(json={"devices": [battery], "step_minutes": 15}))
    page.goto(f"{server}/#/devices/bat")
    timeline = page.get_by_test_id("device-timeline")
    expect(timeline).to_have_attribute("data-view", "short")
    # The Future section says what the plan does and why, without a chart of its own.
    plan = page.get_by_test_id("device-plan")
    expect(plan).to_contain_text("charge")
    expect(plan.locator(".js-plotly-plot")).to_have_count(0)
    # SoC and price are on, plan vs. measured is not offered without data.
    expect(timeline.get_by_test_id("timeline-chip-soc")).to_have_attribute("aria-pressed", "true")
    expect(timeline.get_by_test_id("timeline-chip-price")).to_have_attribute("aria-pressed", "true")

    timeline.get_by_role("button", name="Mid", exact=True).click()
    expect(timeline).to_have_attribute("data-view", "mid")
    page.reload()
    timeline = page.get_by_test_id("device-timeline")
    expect(timeline).to_have_attribute("data-view", "mid")
    expect(timeline.get_by_role("button", name="Mid", exact=True)).to_have_attribute("aria-pressed", "true")
    # The now line and the parts of time named on the chart.
    for text in ("now", "measured", "plan", "outlook"):
        expect(timeline.locator(".annotation-text", has_text=text)).to_have_count(1)
    expect(timeline.locator(".barlayer .point").first).to_be_attached()
    # Mid: power as bars per hour (12 measured, 2 planned, 3 outlook hours).
    assert timeline.locator(".barlayer .point").count() >= 3

    # Long: energy per day, without the parts of time.
    timeline.get_by_role("button", name="Long", exact=True).click()
    expect(timeline).to_have_attribute("data-view", "long")
    expect(timeline.locator(".annotation-text", has_text="now")).to_have_count(0)
    expect(timeline.locator(".barlayer .point").first).to_be_attached()
    timeline.get_by_role("button", name="Mid", exact=True).click()
    expect(timeline).to_have_attribute("data-view", "mid")

    # The choice holds on another device's page too.
    page.goto(f"{server}/#/devices/hp")
    expect(page.get_by_test_id("device-timeline")).to_have_attribute("data-view", "mid")
    assert page.errors == []


def test_savings_rows_open_the_page_that_shows_them(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/savings")
    breakdown = page.get_by_test_id("savings-breakdown")
    # A car's savings are kept per charger: the row opens the car, not the charger as a car.
    breakdown.locator(".link-row", has_text="Family car").click()
    page.wait_for_url("**/#/cars/car#saved")
    expect(page.get_by_text("Unknown car")).to_have_count(0)
    expect(page.get_by_test_id("device-savings")).to_be_visible()

    page.goto(f"{server}/#/savings")
    # Battery wear is part of what the batteries saved, named behind Details of the
    # table and of their page.
    breakdown = page.get_by_test_id("savings-breakdown")
    expect(breakdown.get_by_test_id("savings-breakdown-wear")).to_have_count(0)
    breakdown.get_by_test_id("details-toggle").click()
    wear = breakdown.get_by_test_id("savings-details-batteries").get_by_test_id("savings-breakdown-wear")
    expect(wear).to_contain_text("of which wear")
    expect(wear).to_contain_text("0.02")
    breakdown.locator(".link-row", has_text="Batteries").click()
    page.wait_for_url("**/#/batteries#saved")
    page.get_by_test_id("device-savings").get_by_test_id("details-toggle").click()
    expect(page.get_by_test_id("device-savings-wear")).to_contain_text("Of which battery wear")
    assert page.errors == []


def test_a_device_page_shows_the_savings_timeline_of_its_own_group(server, page) -> None:  # noqa: F811
    """The same timeline and figures as the Savings page, for that group only."""
    expect = sync_api.expect
    page.goto(f"{server}/#/savings")
    week = {g: FIGURES[2]["by_group"][g] for g in ("batteries", "cp")}
    expect(page.get_by_test_id("savings-timeline").get_by_test_id("savings-lane-car")).to_be_visible()

    TIMELINE_GROUPS.clear()
    page.goto(f"{server}/#/batteries")
    box = page.get_by_test_id("device-savings")
    timeline = box.get_by_test_id("savings-timeline")
    expect(timeline.get_by_test_id("savings-lane-batteries")).to_be_visible()
    expect(timeline.get_by_test_id("savings-lane-car")).to_have_count(0)
    expect(timeline.get_by_test_id("savings-lane-device")).to_have_count(0)
    assert set(TIMELINE_GROUPS) == {"batteries"}
    # The figures are the group's part of the Savings page's: today within 10 cents, 3 and 7 days.
    expect(box.get_by_test_id("device-savings-figure-1d")).to_contain_text("0.10 €")
    expect(box.get_by_test_id("device-savings-figure-3d")).to_contain_text("+0.40 €")
    expect(box.get_by_test_id("device-savings-figure-7d")).to_contain_text(f"+{week['batteries']:.2f} €")

    TIMELINE_GROUPS.clear()
    page.goto(f"{server}/#/cars/car")
    box = page.get_by_test_id("device-savings")
    timeline = box.get_by_test_id("savings-timeline")
    expect(timeline.get_by_test_id("savings-lane-car")).to_be_visible()
    expect(timeline.get_by_test_id("savings-lane-batteries")).to_have_count(0)
    assert set(TIMELINE_GROUPS) == {"cp"}
    expect(box.get_by_test_id("device-savings-figure-3d")).to_contain_text("−1.60 €")
    assert page.errors == []


def test_a_car_and_the_charger_it_is_plugged_in_at_are_shown_together(server, page) -> None:  # noqa: F811
    """Plugged in, the car says where, as on Home; the charger is not listed again."""
    expect = sync_api.expect
    plugged = [{**CHARGERS[0], "plugged": True, "session": {"vehicle_id": "car", "guest": False}}]
    car = [{**VEHICLES[0], "connected": True, "charger_id": "cp", "charger_label": "Wallbox"}]
    page.route("**/api/chargers", lambda route: route.fulfill(json=plugged))
    page.route("**/api/vehicles", lambda route: route.fulfill(json=car))
    page.goto(f"{server}/#/devices")
    rows = page.get_by_test_id("devices-mobility").locator(".now-row")
    expect(rows).to_have_count(1)
    expect(rows.nth(0).locator(".now-name")).to_have_text("Family car")
    expect(rows.nth(0).locator(".now-badge")).to_contain_text(["Wallbox"])
    rows.nth(0).click()
    page.wait_for_url("**/#/cars/car")
    assert page.errors == []


def test_heating_and_appliances_show_their_own_devices_when_switching(server, page) -> None:  # noqa: F811
    """Each page lists its own devices, also when one is opened from the other."""
    expect = sync_api.expect
    appliance = _device("tv", "Television", "consumer", "appliance", power_w=80.0)
    status = {**STATUS, "devices": [*STATUS["devices"], appliance]}
    page.route("**/api/status", lambda route: route.fulfill(json=status))
    page.goto(f"{server}/#/heating")
    rows = page.get_by_test_id("heating-rows")
    expect(rows.locator("[data-kind]")).to_have_count(2)
    cards = page.locator(".dev-card .dev-label")
    for _ in range(2):
        page.get_by_role("link", name="Appliances").click()
        expect(page.get_by_test_id("appliances-rows").locator('[data-testid^="device-now-"][data-kind]')).to_have_count(1)
        expect(page.get_by_test_id("device-now-tv")).to_contain_text("Television")
        expect(page.get_by_test_id("heating-rows")).to_have_count(0)
        page.get_by_role("link", name="Heating & cooling", exact=True).click()
        expect(rows.locator("[data-kind]")).to_have_count(2)
        expect(cards).to_have_count(0)
    assert page.errors == []


def test_the_appliances_page_is_a_glance_like_the_cars_page(server, page) -> None:  # noqa: F811
    """One row per appliance (running or not, measured or planned), what the
    appliances do next beside them, the timeline and the savings below; no sections."""
    expect = sync_api.expect
    start = datetime.now().astimezone().replace(second=0, microsecond=0)
    at = lambda h: (start + timedelta(hours=h)).isoformat()
    tv = _device("tv", "Television", "consumer", "appliance", power_w=80.0)
    washer = _device("washer", "Washer", "switch", "appliance", control="active", power_w=0.0)
    appliances = [tv, washer]
    page.route("**/api/status", lambda route: route.fulfill(json={**STATUS, "devices": [*STATUS["devices"], *appliances]}))
    plan = lambda dev_id, label, category, steps: {"device_id": dev_id, "label": label, "category": category, "plan": {
        "current_mode": steps[0][1], "steps": [{"ts": at(h), "mode": m, "planned_kw": kw, "reason": why}
                                               for h, m, kw, why in steps]}}
    washer_plan = plan("washer", "Washer", "switch", [(0, "off", 0.0, None), (2, "run", 2.0, "Cheapest hours")])
    battery_plan = plan("bat", "Battery", "battery", [(0, "idle", 0.0, None), (1, "charge_from_grid", 2.0, "Cheap")])
    page.route("**/api/controllable", lambda route: route.fulfill(json={"devices": [washer_plan, battery_plan]}))

    def savings_with_the_washer(route) -> None:
        url = urlparse(route.request.url)
        data = _answer(url.path, parse_qs(url.query))
        data["groups"] = [*GROUPS, {"id": "washer", "kind": "device", "label": "Washer"}]
        route.fulfill(json=data)

    page.route(lambda url: urlparse(url).path == "/api/savings", savings_with_the_washer)
    page.set_viewport_size({"width": 1400, "height": 1000})
    page.goto(f"{server}/#/appliances")
    rows = page.get_by_test_id("appliances-rows")
    expect(rows.locator('[data-testid^="device-now-"][data-kind]')).to_have_count(2)
    expect(rows.get_by_test_id("device-now-tv")).to_contain_text("Television")
    expect(rows.get_by_test_id("device-now-washer")).to_contain_text("Washer")
    expect(rows.locator("button, select")).to_have_count(0)  # no actions
    coming = page.get_by_test_id("appliances-coming-next").get_by_test_id("coming-item")
    expect(coming).to_have_count(1)
    expect(coming).to_contain_text("Washer starts running")
    expect(page.get_by_test_id("answer-line")).to_contain_text("Washer starts running")
    expect(page.locator('[data-testid^="section-"]')).to_have_count(0)
    expect(page.get_by_test_id("purpose-plan")).to_have_count(0)
    expect(page.get_by_test_id("device-timeline")).to_be_visible()
    rows_box, next_box = rows.bounding_box(), page.get_by_test_id("appliances-coming-next").bounding_box()
    timeline_box = page.get_by_test_id("device-timeline").bounding_box()
    assert next_box["x"] + next_box["width"] <= rows_box["x"], "Coming next is left of the rows"
    assert timeline_box["y"] >= rows_box["y"] + rows_box["height"], "the timeline is below the rows"
    savings = page.get_by_test_id("device-savings")
    expect(savings).to_contain_text("Washer")
    expect(savings).not_to_contain_text("Television")
    # The name opens the appliance's page.
    rows.get_by_test_id("device-now-tv").click()
    page.wait_for_url("**/#/devices/tv")
    assert page.errors == []


def test_appliances_that_are_only_measured_say_nothing_is_planned(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    tv = _device("tv", "Television", "consumer", "appliance", power_w=80.0)
    page.route("**/api/status", lambda route: route.fulfill(json={**STATUS, "devices": [*STATUS["devices"], tv]}))
    page.goto(f"{server}/#/appliances")
    expect(page.get_by_test_id("device-now-tv")).to_be_visible()
    expect(page.get_by_test_id("appliances-coming-next")).to_contain_text("only measures these appliances")
    expect(page.get_by_test_id("appliances-savings-none")).to_contain_text("nothing to save")
    expect(page.get_by_test_id("device-savings")).to_have_count(0)
    page.route("**/api/status", lambda route: route.fulfill(json=STATUS))
    page.goto(f"{server}/#/heating")
    page.goto(f"{server}/#/appliances")
    page.reload()  # a new hash alone does not load the status again
    expect(page.get_by_text("No appliances yet")).to_be_visible()
    assert page.errors == []


def test_the_heating_page_is_a_glance_like_the_cars_page(server, page) -> None:  # noqa: F811
    """One row per device as on Home, what the plan changes next beside them
    (heating and cooling only), the timeline and the savings below; none of the
    old sections, cards or plan panel."""
    expect = sync_api.expect
    start = datetime.now().astimezone().replace(second=0, microsecond=0)
    at = lambda h: (start + timedelta(hours=h)).isoformat()
    steps = lambda mode: [{"ts": at(0), "mode": "idle", "planned_kw": 0.0, "reason": None},
                          {"ts": at(2), "mode": mode, "planned_kw": 1.0, "reason": "Cheap hours"}]
    aquarium = {"device_id": "aq", "label": "Aquarium", "category": "thermal_load",
                "plan": {"current_mode": "idle", "steps": steps("run")}}
    battery = {"device_id": "bat", "label": "Battery", "category": "battery",
               "plan": {"current_mode": "idle", "steps": steps("charge_from_grid")}}
    page.route("**/api/controllable", lambda route: route.fulfill(json={"devices": [aquarium, battery]}))
    page.goto(f"{server}/#/heating")
    rows = page.get_by_test_id("heating-rows")
    expect(rows.locator("[data-kind]")).to_have_count(2)
    expect(rows.get_by_test_id("device-now-aq")).to_contain_text("Aquarium")
    expect(rows.get_by_test_id("device-now-hp")).to_contain_text("Heat pump")
    # Coming next: the heating and cooling devices only.
    coming = page.get_by_test_id("heating-coming-next").get_by_test_id("coming-item")
    expect(coming).to_have_count(1)
    expect(coming).to_contain_text("Aquarium")
    # In short: what the plan changes next on them.
    expect(page.get_by_test_id("answer-line")).to_contain_text("Aquarium")
    # The old page is gone.
    expect(page.locator('[data-testid^="section-"]')).to_have_count(0)
    expect(page.locator(".dev-card, [data-testid=purpose-plan]")).to_have_count(0)
    expect(page.get_by_text("Today consumed")).to_have_count(0)
    # The timeline: the devices together, then one lane each, the price once.
    _timeline_first(page, ["device-timeline"])
    timeline = page.get_by_test_id("device-timeline")
    expect(timeline).to_have_attribute("data-lanes", "combined,aq,hp")
    expect(timeline).to_have_attribute("data-price", "shown")
    expect(timeline.locator(".annotation-text", has_text="Price ·")).to_have_count(1)
    # What comes next left of the rows, the timeline below them.
    page.set_viewport_size({"width": 1400, "height": 1000})
    rows_box = rows.bounding_box()
    next_box = page.get_by_test_id("heating-coming-next").bounding_box()
    assert next_box["x"] + next_box["width"] <= rows_box["x"], "Coming next is left of the rows"
    assert timeline.bounding_box()["y"] >= rows_box["y"] + rows_box["height"], "the timeline is below the rows"
    # The savings of the load Nornwatt runs.
    savings = page.get_by_test_id("device-savings")
    expect(savings.get_by_test_id("device-savings-row-aq")).to_contain_text("Aquarium")
    expect(savings.get_by_test_id("savings-timeline")).to_be_visible()
    # A lane's title, a row and a Coming next entry open the device's page.
    timeline.locator("g.annotation", has_text="Heat pump").click()
    page.wait_for_url("**/#/devices/hp")
    page.go_back()
    rows.get_by_test_id("device-now-hp").click()
    page.wait_for_url("**/#/devices/hp")
    page.go_back()
    coming.get_by_role("link", name="Aquarium").click()
    page.wait_for_url("**/#/devices/aq")
    assert page.errors == []


def test_the_baseline_says_what_it_is_calculated_from(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    baseline = _device("baseline", "Baseline", "consumer", "appliance", power_w=240.0, calculated_from={
        "meters": ["grid"], "solar": [], "batteries": ["bat"], "taken_off": ["hp", "cp"]})
    status = {**STATUS, "devices": [*STATUS["devices"], baseline]}
    page.route("**/api/status", lambda route: route.fulfill(json=status))
    page.goto(f"{server}/#/devices")
    expect(page.get_by_test_id("answer-line")).to_be_visible()
    row = page.get_by_test_id("devices-appliance").locator(".now-row", has_text="Baseline")
    expect(row.locator(".now-badge")).to_contain_text(["Calculated"])
    expect(row).to_contain_text("240 W")
    row.click()
    expect(page.get_by_test_id("control-level")).to_have_text("Calculated, not measured")
    # What the calculated consumption is made of is behind Details.
    expect(page.get_by_test_id("calculated-from")).to_have_count(0)
    page.get_by_test_id("details-toggle").first.click()
    expect(page.get_by_test_id("calculated-from")).to_contain_text("Grid meter")
    expect(page.get_by_test_id("calculated-from")).to_contain_text("battery power of Battery")
    expect(page.get_by_test_id("taken-off")).to_contain_text("Heat pump, Wallbox")
    assert page.errors == []


def test_every_device_row_says_what_it_did_today(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/devices")
    def row(group: str, name: str):
        return page.get_by_test_id(group).locator(".now-row", has_text=name)

    expect(row("devices-heating_cooling", "Heat pump")).to_contain_text("Today consumed 4.20 kWh · peak 1.80 kW")
    expect(row("devices-storage", "Battery")).to_contain_text("Today charged 1.50 kWh · discharged 0.75 kWh")
    # A car's charging is measured at its charger.
    expect(row("devices-mobility", "Family car")).to_contain_text("Today charged 6.00 kWh")
    assert page.errors == []


def test_the_cars_page_is_a_glance_with_actions(server, page) -> None:  # noqa: F811
    """One row per car with its charger and Charge now, the guest car, what the
    cars do next beside them; the timeline and the savings below; no sections."""
    expect = sync_api.expect
    start = datetime.now().astimezone().replace(second=0, microsecond=0)
    at = lambda h: (start + timedelta(hours=h)).isoformat()
    car = {"device_id": "cp", "vehicle_id": "car", "label": "Family car", "category": "vehicle", "plan": {
        "current_mode": "idle", "steps": [
            {"ts": at(0), "mode": "idle", "planned_kw": 0.0, "reason": None},
            {"ts": at(2), "mode": "charge_from_grid", "planned_kw": 11.0, "reason": "Cheapest hours"}]}}
    battery = {"device_id": "bat", "label": "Battery", "category": "battery", "plan": {
        "current_mode": "idle", "steps": [
            {"ts": at(0), "mode": "idle", "planned_kw": 0.0, "reason": None},
            {"ts": at(1), "mode": "charge_from_grid", "planned_kw": 2.0, "reason": "Cheap"}]}}
    page.route("**/api/controllable", lambda route: route.fulfill(json={"devices": [car, battery]}))
    page.goto(f"{server}/#/cars")
    rows = page.get_by_test_id("cars-rows")
    sync_api.expect(page.get_by_test_id("answer-line")).to_be_visible()
    row = rows.get_by_test_id("device-now-car")
    expect(row).to_contain_text("Family car")
    expect(row).to_contain_text("Not plugged in")
    actions = rows.get_by_test_id("car-row-car")
    expect(actions.locator("select")).to_have_value("none")
    expect(actions.get_by_test_id("charge-now-open")).to_be_disabled()
    expect(actions.get_by_test_id("charge-now-why")).to_have_text("Plug the car in to charge now")
    guest = rows.get_by_test_id("guest-row")
    expect(guest).to_contain_text("Guest car")
    expect(guest).to_contain_text("Not here")
    expect(guest.locator(".guest-mode")).to_have_text(["☀ PV", "⚡ Charge now"])
    # Coming next: the cars only.
    coming = page.get_by_test_id("cars-coming-next").get_by_test_id("coming-item")
    expect(coming).to_have_count(1)
    expect(coming).to_contain_text("Family car starts charging from the grid at 11 kW")
    # No sections, no plan editing: that is on each car's page.
    expect(page.locator('[data-testid^="section-"]')).to_have_count(0)
    expect(page.locator(".ev-card, .ev-days, .ev-weekly")).to_have_count(0)
    # The glance first: what comes next left of the cars, the timeline below them.
    expect(page.get_by_test_id("device-timeline")).to_be_visible()
    page.set_viewport_size({"width": 1400, "height": 1000})
    cars_box = rows.bounding_box()
    next_box = page.get_by_test_id("cars-coming-next").bounding_box()
    timeline_box = page.get_by_test_id("device-timeline").bounding_box()
    assert next_box["x"] + next_box["width"] <= cars_box["x"], "Coming next is left of the cars"
    assert timeline_box["y"] >= cars_box["y"] + cars_box["height"], "the timeline is below the cars"
    savings = page.get_by_test_id("device-savings")
    expect(savings).to_contain_text("Family car")
    expect(savings.get_by_test_id("savings-timeline")).to_have_count(1)  # one timeline for all cars
    # The name opens the car's page, which keeps its plan.
    row.click()
    page.wait_for_url("**/#/cars/car")
    assert page.errors == []


def test_the_batteries_page_is_a_glance_like_the_cars_page(server, page) -> None:  # noqa: F811
    """One row per battery as on Home, what the batteries do next beside them;
    the timeline and the savings below; no sections and no ledger table."""
    expect = sync_api.expect
    start = datetime.now().astimezone().replace(second=0, microsecond=0)
    at = lambda h: (start + timedelta(hours=h)).isoformat()
    car = {"device_id": "cp", "vehicle_id": "car", "label": "Family car", "category": "vehicle", "plan": {
        "current_mode": "idle", "steps": [
            {"ts": at(0), "mode": "idle", "planned_kw": 0.0, "reason": None},
            {"ts": at(2), "mode": "charge_from_grid", "planned_kw": 11.0, "reason": "Cheapest hours"}]}}
    battery = {"device_id": "bat", "label": "Battery", "category": "battery", "max_charge_kw": 5.0,
               "max_discharge_kw": 5.0, "plan": {"current_mode": "idle", "steps": [
                   {"ts": at(0), "mode": "idle", "planned_kw": 0.0, "reason": None},
                   {"ts": at(1), "mode": "charge_from_grid", "planned_kw": 2.0, "reason": "Cheap"}]}}
    two = [_device("bat2", "Second battery", "battery", "storage", soc_pct=60.0, power_w=-1500.0),
           *STATUS["devices"]]
    page.route("**/api/status", lambda route: route.fulfill(json={**STATUS, "devices": two}))
    page.route("**/api/controllable", lambda route: route.fulfill(json={"devices": [car, battery]}))
    page.goto(f"{server}/#/batteries")
    rows = page.get_by_test_id("batteries-rows")
    expect(page.get_by_test_id("answer-line")).to_be_visible()
    expect(rows.get_by_test_id("device-now-bat")).to_contain_text("Battery")
    expect(rows.get_by_test_id("device-now-bat")).to_contain_text("50")
    expect(rows.get_by_test_id("device-now-bat2")).to_contain_text("Discharging")
    # Coming next: the batteries only.
    coming = page.get_by_test_id("batteries-coming-next").get_by_test_id("coming-item")
    expect(coming).to_have_count(1)
    expect(coming).to_contain_text("Battery starts charging from the grid at 2.0 kW")
    # No sections, no plan cards, no ledger table: that is on each battery's page.
    expect(page.locator('[data-testid^="section-"]')).to_have_count(0)
    expect(page.locator(".ctrl-list, #ledger")).to_have_count(0)
    expect(page.get_by_text("Stored energy and its cost")).to_have_count(0)
    timeline = page.get_by_test_id("device-timeline")
    expect(timeline).to_have_attribute("data-lanes", "combined,bat,bat2")
    expect(page.get_by_test_id("device-savings")).to_have_attribute("id", "saved")
    # The glance first: what comes next left of the rows, the timeline and the savings below them.
    page.set_viewport_size({"width": 1400, "height": 1000})
    rows_box = rows.bounding_box()
    next_box = page.get_by_test_id("batteries-coming-next").bounding_box()
    timeline_box = timeline.bounding_box()
    saved_box = page.get_by_test_id("device-savings").bounding_box()
    assert next_box["x"] + next_box["width"] <= rows_box["x"], "Coming next is left of the batteries"
    assert timeline_box["y"] >= rows_box["y"] + rows_box["height"], "the timeline is below the batteries"
    assert saved_box["y"] >= timeline_box["y"] + timeline_box["height"], "the savings are below the timeline"
    # On a phone: the rows first, then what comes next.
    page.set_viewport_size({"width": 400, "height": 900})
    assert page.get_by_test_id("batteries-coming-next").bounding_box()["y"] > rows.bounding_box()["y"]
    # The name opens the battery's page.
    rows.get_by_test_id("device-now-bat").click()
    page.wait_for_url("**/#/devices/bat")
    assert page.errors == []


def test_without_a_battery_the_batteries_page_says_how_to_add_one(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    devices = [d for d in STATUS["devices"] if d["category"] != "battery"]
    page.route("**/api/status", lambda route: route.fulfill(json={**STATUS, "devices": devices}))
    page.goto(f"{server}/#/batteries")
    expect(page.get_by_role("heading", name="No batteries yet")).to_be_visible()
    expect(page.get_by_role("link", name="Open device settings")).to_be_visible()
    expect(page.locator(".group-grid")).to_have_count(0)
    assert page.errors == []


def test_the_value_for_planning_is_set_on_the_batterys_page(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    ledger = {"device_id": "bat", "stored_energy_kwh": 5.5, "capacity_kwh": 10.0,
              "paid_per_kwh": 0.1, "cost_basis_per_kwh": 0.12}
    sent: list[dict] = []

    def status(route) -> None:
        basis = sent[-1]["cost_basis_per_kwh"] if sent else 0.12
        route.fulfill(json={**STATUS, "ledger": [{**ledger, "cost_basis_per_kwh": basis}]})

    def set_basis(route) -> None:
        query = parse_qs(urlparse(route.request.url).query)
        sent.append({k: (float(v[0]) if k != "device_id" else v[0]) for k, v in query.items()})
        route.fulfill(json={"ok": True})

    page.route("**/api/status", status)
    page.route("**/api/ledger/set_basis*", set_basis)
    # The device page has no ledger facts, only the way to its details page.
    page.goto(f"{server}/#/devices/bat")
    expect(page.get_by_test_id("answer-line")).to_be_visible()
    expect(page.get_by_test_id("details-link")).to_be_visible()
    expect(page.get_by_test_id("ledger-paid")).to_have_count(0)
    page.get_by_test_id("details-link").click()
    page.wait_for_url("**/#/learning/devices/bat")
    expect(page.get_by_test_id("ledger-paid")).to_have_text("10.0 ct/kWh")
    basis = page.get_by_test_id("ledger-basis")
    expect(basis).to_contain_text("12.0 ct/kWh")
    expect(page.get_by_role("link", name="Ledger ›")).to_have_count(0)
    basis.get_by_role("button", name="Edit the value for planning of Battery").click()
    field = basis.get_by_label("Value for planning of Battery")
    expect(field).to_have_value("12.00")
    # A negative value is not sent; the field stays open.
    field.fill("-3")
    basis.get_by_role("button", name="Save").click()
    expect(field).to_be_visible()
    assert sent == []
    field.fill("8.5")
    basis.get_by_role("button", name="Save").click()
    expect(basis).to_contain_text("8.5 ct/kWh")
    assert sent == [{"device_id": "bat", "cost_basis_per_kwh": 0.085}]
    assert page.errors == []


def test_a_rejected_value_for_planning_says_why(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    ledger = {"device_id": "bat", "stored_energy_kwh": 5.5, "capacity_kwh": 10.0,
              "paid_per_kwh": 0.1, "cost_basis_per_kwh": 0.12}
    page.route("**/api/status", lambda route: route.fulfill(json={**STATUS, "ledger": [ledger]}))
    page.route("**/api/ledger/set_basis*", lambda route: route.fulfill(
        status=400, json={"detail": "cost_basis_per_kwh must be >= 0"}))
    page.goto(f"{server}/#/learning/devices/bat")
    basis = page.get_by_test_id("ledger-basis")
    basis.get_by_role("button", name="Edit the value for planning of Battery").click()
    basis.get_by_label("Value for planning of Battery").fill("5")
    basis.get_by_role("button", name="Save").click()
    expect(basis.get_by_role("alert")).to_contain_text("Could not save the value")


def test_every_device_and_group_page_opens_with_the_timeline(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    two = [_device("bat2", "Second battery", "battery", "storage", soc_pct=60.0), *STATUS["devices"]]
    page.route("**/api/status", lambda route: route.fulfill(json={**STATUS, "devices": two}))
    for path, lanes in [("/batteries", "combined,bat,bat2"), ("/cars", "car"), ("/heating", "combined,aq,hp"),
                        ("/devices/bat", "bat"), ("/devices/cp", "cp"), ("/cars/car", "car")]:
        page.goto(f"{server}/#{path}")
        # This page's lanes first: the previous page's timeline may still be up.
        timeline = page.get_by_test_id("device-timeline")
        expect(timeline).to_have_attribute("data-lanes", lanes)
        _timeline_first(page, ["device-timeline"] if path in ("/cars", "/batteries", "/heating") else EXPECTED_ORDER)
        expect(timeline.locator(".annotation-text", has_text="Price ·")).to_have_count(1)
    assert page.errors == []


def test_a_group_of_many_devices_opens_the_six_largest_lanes(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    plugs = [_device(f"p{i}", f"Plug {i}", "consumer", "appliance", power_w=10.0) for i in range(8)]
    page.route("**/api/status", lambda route: route.fulfill(json={**STATUS, "devices": [*STATUS["devices"], *plugs]}))
    page.goto(f"{server}/#/appliances")
    timeline = page.get_by_test_id("device-timeline")
    expect(timeline).to_have_attribute("data-lanes", "combined," + ",".join(f"p{i}" for i in range(6)))
    timeline.get_by_test_id("device-timeline-hint").get_by_test_id("info-hint").click()
    expect(timeline.get_by_test_id("timeline-hidden-lanes")).to_contain_text("counts all 8 devices")
    timeline.get_by_test_id("timeline-show-all").click()
    expect(timeline).to_have_attribute("data-lanes", "combined," + ",".join(f"p{i}" for i in range(8)))
    expect(timeline.get_by_test_id("timeline-hidden-lanes")).to_have_count(0)
    assert page.errors == []


def _battery_details(pg) -> None:
    """A battery with a plan, a recorded slot, a learned model and a ledger."""
    start = datetime.now().astimezone().replace(second=0, microsecond=0)
    start = start.replace(minute=start.minute - start.minute % 15)
    steps = [{"ts": (start + timedelta(minutes=15 * i)).isoformat(), "mode": mode, "planned_kw": kw,
              "reason": reason} for i, (mode, kw, reason) in enumerate(
        [("idle", 0, "Holding the charge: worth 0.30"), ("idle", 0, "Holding the charge: worth 0.31"),
         ("charge_from_grid", 3, "Cheapest hour"), ("idle", 0, "Full"), ("discharge", -2, "Evening peak")])]
    battery = {"device_id": "bat", "label": "Battery", "category": "battery", "capacity_kwh": 10.0,
               "soc_pct": 50.0, "power_w": 0.0, "plan": {"current_mode": "idle", "steps": steps}}
    slot = {"slot_start": (start - timedelta(minutes=15)).isoformat(), "device_id": "bat", "seconds": 900,
            "mode": "charge_from_grid", "planned_w": 3000.0, "setpoint_w": 3000.0, "measured_w": 2950.0,
            "plan_created_at": None, "observed": False}
    model = {"id": "power_curve:bat", "kind": "power_curve", "category": "power", "device_id": "bat",
             "device_kind": "battery", "label": "Battery", "status": "collecting", "mode": "configured",
             "in_use": False, "fitted_at": None, "min_limited_minutes": 10, "bin_count": 20, "directions": []}
    ledger = {"device_id": "bat", "stored_energy_kwh": 5.5, "capacity_kwh": 10.0, "paid_per_kwh": 0.1,
              "cost_basis_per_kwh": 0.12, "wear_per_kwh": 0.02, "trade_margin_per_kwh": 0.05}
    pg.route("**/api/status", lambda r: r.fulfill(json={**STATUS, "ledger": [ledger]}))
    pg.route("**/api/controllable", lambda r: r.fulfill(json={"devices": [battery]}))
    pg.route("**/api/execution*", lambda r: r.fulfill(json={"start": "", "end": "", "slots": [slot]}))
    pg.route("**/api/learned*", lambda r: r.fulfill(json=[model]))


def test_a_device_page_has_one_learning_line_instead_of_the_learned_panels(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    _battery_details(page)
    page.goto(f"{server}/#/devices/bat")
    expect(page.get_by_test_id("device-learned-line")).to_contain_text("Still learning")
    expect(page.get_by_test_id("details-link")).to_have_text("Details ›")
    expect(page.get_by_test_id("learned-model")).to_have_count(0)
    expect(page.get_by_test_id("ledger-paid")).to_have_count(0)
    # An old link to the learned section opens the details page.
    page.goto(f"{server}/#/devices/bat#learned")
    page.wait_for_url("**/#/learning/devices/bat")
    page.goto(f"{server}/#/cars/car#learned")
    page.wait_for_url("**/#/learning/devices/car")
    assert page.errors == []


def test_a_batterys_details_page_shows_every_section(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    _battery_details(page)
    page.set_viewport_size({"width": 375, "height": 900})
    page.goto(f"{server}/#/learning/devices/bat")
    for section in ("details-learned", "details-execution", "details-reasons", "details-ledger"):
        expect(page.get_by_test_id(section)).to_be_visible()
    expect(page.get_by_test_id("execution-summary")).to_have_text("All 1")
    # Two slots whose reasons differ only in a figure are one row; three rows, the rest folded.
    expect(page.get_by_test_id("reason-row")).to_have_count(3)
    page.get_by_test_id("reasons-more").click()
    expect(page.get_by_test_id("reason-row")).to_have_count(4)
    expect(page.get_by_test_id("ledger-paid")).to_have_text("10.0 ct/kWh")
    # Nothing is wider than a phone.
    assert page.evaluate("document.documentElement.scrollWidth") <= 375
    expect(page.get_by_test_id("details-forecast")).to_have_count(0)
    assert page.errors == []


def test_a_meters_details_page_shows_only_what_applies(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/learning/devices/grid")
    expect(page.get_by_test_id("details-nothing")).to_be_visible()
    for section in ("details-learned", "details-forecast", "details-execution", "details-reasons", "details-ledger"):
        expect(page.get_by_test_id(section)).to_have_count(0)
    page.goto(f"{server}/#/learning/devices/nope")
    expect(page.locator(".empty-state").get_by_role("link", name="Learning")).to_be_visible()
    assert page.errors == []
