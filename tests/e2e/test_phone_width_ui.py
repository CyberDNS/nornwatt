"""Browser test: every page of the new design reads on a phone.

Serves the real frontend with mocked API answers of a house with a battery
named "SMA Battery", a car, a heat pump, an aquarium and an appliance, whose
plan has more than three coming changes:

* at 360 px no element of Home, Plan, Savings, Learning, the group pages, All
  devices, a device page, a car page and Alerts is wider than the window, and
  the page does not scroll sideways;
* every list of the plan's reasons shows three rows, "more" opens the rest
  in place and "less" folds them again;
* at 375 px the header shows the whole title of Savings, Batteries and of
  the battery's own page next to or above the "Without Nornwatt" chooser.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import copy
import functools
import http.server
import json
import threading
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

import test_time_sections as sections
from test_savings_ranges import FRONTEND, _profiles
from test_time_sections import STATUS, _device

PHONE = {"width": 360, "height": 780}

ALERTS = {
    "active": [{"key": "dev:hp:unavailable", "severity": "warning", "source": "device", "device_id": "hp",
                "title": "Heat pump does not answer",
                "detail": "No reading from the heat pump for 20 minutes; its plan is kept as it was.",
                "since": datetime.now().astimezone().isoformat(), "link": "/devices/hp"}],
    "recent": [],
}


def _status() -> dict:
    status = copy.deepcopy(STATUS)
    for d in status["devices"]:
        if d["device_id"] == "bat":
            d["label"] = "SMA Battery"
    status["devices"].append(_device("dw", "Dishwasher", "consumer", "appliance", power_w=1200.0))
    return status


def _controllable() -> dict:
    """A battery with five changes and a car with two in the next hours."""
    start = datetime.now().astimezone().replace(second=0, microsecond=0)
    at = lambda h: (start + timedelta(hours=h)).isoformat()
    modes = ["charge_from_grid", "idle", "discharge", "idle", "charge_from_grid", "idle"]
    battery = {"device_id": "bat", "label": "SMA Battery", "category": "battery", "max_charge_kw": 5.0,
               "max_discharge_kw": 5.0, "plan": {"current_mode": "idle", "steps": [
                   {"ts": at(0), "mode": "idle", "planned_kw": 0.0, "reason": None},
                   *[{"ts": at(h + 1), "mode": m, "planned_kw": 2.0 if m != "idle" else 0.0,
                      "reason": f"Reason {h + 1}: the price at 18:00 tomorrow is 0.12 € higher (estimated)"}
                     for h, m in enumerate(modes)]]}}
    car = {"device_id": "cp", "vehicle_id": "car", "label": "Family car", "category": "vehicle", "plan": {
        "current_mode": "idle", "steps": [
            {"ts": at(0), "mode": "idle", "planned_kw": 0.0, "reason": None},
            {"ts": at(2), "mode": "charge_from_grid", "planned_kw": 11.0, "reason": "Cheapest hours"},
            {"ts": at(4), "mode": "idle", "planned_kw": 0.0, "reason": "Target reached"}]}}
    return {"devices": [battery, car]}


def _answer(path: str, query: dict) -> object:
    if path == "/api/status":
        return _status()
    if path == "/api/controllable":
        return _controllable()
    if path == "/api/savings/profiles":
        return _profiles()
    if path == "/api/alerts":
        return ALERTS
    return sections._answer(path, query)


@pytest.fixture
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
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(FRONTEND)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def phone():
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001 — no browser installed
            pytest.skip(f"Chromium not available: {exc}")
        context = browser.new_context(viewport=PHONE, has_touch=True, is_mobile=True, device_scale_factor=2)
        pg = context.new_page()
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.errors = errors
        yield pg
        browser.close()


# Elements whose right edge lies beyond the window, or the page's own width,
# except what is inside a box that scrolls sideways by itself (a wide table in
# its own scroll box) or lies off screen (the closed sidebar).  A box that
# only hides what sticks out does not count: that is cut off.
_TOO_WIDE = """() => {
  const w = window.innerWidth
  const clipped = el => {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const s = getComputedStyle(p)
      if (/(auto|scroll)/.test(s.overflowX)) {
        const r = p.getBoundingClientRect()
        if (r.right <= w + 1) return true
      }
      if (s.position === 'fixed' && p.getBoundingClientRect().right <= 0) return true
    }
    return false
  }
  const out = []
  for (const el of document.querySelectorAll('body *')) {
    const r = el.getBoundingClientRect()
    if (!r.width || !r.height || r.right <= w + 1) continue
    if (getComputedStyle(el).visibility === 'hidden' || r.left >= w || r.right <= 0) continue
    if (clipped(el)) continue
    const id = el.dataset.testid ? `[${el.dataset.testid}]` : ''
    out.push(`${el.tagName.toLowerCase()}${id}.${[...el.classList].slice(0, 3).join('.')} right=${Math.round(r.right)}`)
  }
  return {scroll: document.documentElement.scrollWidth, inner: w, wide: out.slice(0, 12)}
}"""

PAGES = [
    ("/", "Home"), ("/plan", "Plan"), ("/savings", "Savings"), ("/learning", "Learning"),
    ("/cars", "Cars"), ("/cars/car", "Family car"), ("/batteries", "Batteries"), ("/heating", "Heating"),
    ("/appliances", "Appliances"), ("/devices", "All devices"), ("/devices/bat", "SMA Battery"),
    ("/devices/hp", "Heat pump"), ("/alerts", "Alerts"),
]


@pytest.mark.parametrize(("path", "title"), PAGES, ids=[p for p, _ in PAGES])
def test_nothing_is_wider_than_a_phone(server, phone, path, title) -> None:
    phone.goto(f"{server}/#{path}")
    sync_api.expect(phone.get_by_test_id("page-title")).to_contain_text(title)
    phone.wait_for_load_state("networkidle")
    phone.wait_for_timeout(300)  # charts draw after their data
    # Open every fold of the page, so what is behind it fits too.
    for toggle in phone.get_by_test_id("details-toggle").all():
        if toggle.get_attribute("aria-expanded") == "false":
            toggle.click()
    for more in phone.get_by_test_id("reasons-more").all():
        more.click()
    phone.wait_for_timeout(200)
    found = phone.evaluate(_TOO_WIDE)
    assert found["scroll"] <= found["inner"], found
    assert found["wide"] == [], found
    assert phone.errors == []


@pytest.mark.parametrize(("path", "testid", "rows"), [
    ("/plan", "plan-coming-next", 8), ("/batteries", "batteries-coming-next", 6),
], ids=["plan", "batteries"])
def test_a_list_of_reasons_shows_three_rows_and_folds_the_rest(server, phone, path, testid, rows) -> None:
    expect = sync_api.expect
    phone.goto(f"{server}/#{path}")
    scope = phone.get_by_test_id(testid)
    items = scope.get_by_test_id("coming-item")
    expect(items).to_have_count(3)
    more = scope.get_by_test_id("reasons-more")
    expect(more).to_have_attribute("aria-expanded", "false")
    more.click()
    expect(items).to_have_count(rows)
    expect(more).to_have_attribute("aria-expanded", "true")
    more.click()
    expect(items).to_have_count(3)


@pytest.mark.parametrize(("path", "title"), [
    ("/savings", "Savings"), ("/batteries", "Batteries"), ("/devices/bat", "SMA Battery"),
], ids=["savings", "batteries", "device"])
def test_the_title_stays_whole_beside_the_chooser(server, phone, path, title) -> None:
    phone.set_viewport_size({"width": 375, "height": 780})
    phone.goto(f"{server}/#{path}")
    heading = phone.get_by_test_id("page-title")
    sync_api.expect(heading).to_have_text(title)
    sync_api.expect(phone.get_by_test_id("profile-selector")).to_be_visible()
    assert heading.evaluate("e => e.scrollWidth <= e.clientWidth"), "the title is cut off"
    box = heading.bounding_box()
    assert box["x"] + box["width"] <= 375
