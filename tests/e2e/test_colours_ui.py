"""Browser test: a group or device has one colour wherever it is drawn.

Serves the real frontend with mocked API answers of a house with two
batteries and two cars:

* each battery and each car has the same colour on its group page (lane and
  row), on its own page and, for the cars, on the Savings timeline; the two
  batteries and the two cars differ from each other;
* a colour set for a device in its Settings form shows on all those pages,
  without a reload and in the light and the dark theme;
* a group's colour is set on the Colours page of Settings; the default swatch
  is marked and "Default" restores it.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import copy
import functools
import http.server
import json
import re
import threading
from urllib.parse import parse_qs, urlparse

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import FRONTEND  # noqa: F401
from test_savings_ranges import _timeline as _savings_timeline
from test_time_sections import STATUS as _STATUS
from test_time_sections import _group, _timeline

from nornwatt.config.store import entry_to_form
from nornwatt.core.appearance import PALETTE, appearance_state, palette_payload
from nornwatt.server.config_api import config_schema

BATTERIES = [("bat_garage", "Garage battery"), ("bat_cellar", "Cellar battery")]
CARS = [("car_a", "Family car"), ("car_b", "Runabout")]


def _dev(device_id: str, label: str, category: str, purpose: str, **extra) -> dict:
    return {"device_id": device_id, "label": label, "category": category, "purpose": purpose, "power_w": 300.0,
            "soc_pct": None, "available": True, "is_virtual": False, "control": "active",
            "control_targets": [device_id], "controlled_by": None, "controls": [], **extra}


DEVICES = [
    _dev("grid", "Grid meter", "meter", "metering", control=None, control_targets=[]),
    *[_dev(i, label, "battery", "storage", soc_pct=50.0) for i, label in BATTERIES],
    *[_dev(i, label, "vehicle", "mobility", soc_pct=40.0) for i, label in CARS],
]
PURPOSE = {"meter": "metering", "battery": "storage", "vehicle": "mobility"}
TYPE = {"meter": "tasmota", "battery": "zendure", "vehicle": "homeassistant_vehicle"}

# What config.yaml holds: the colours of the groups and of the devices.
STATE: dict = {"groups": {}, "colors": {}}


def _appearance() -> dict:
    return appearance_state(STATE["groups"], [(d["device_id"], PURPOSE[d["category"]], d["category"],
                                               STATE["colors"].get(d["device_id"])) for d in DEVICES])


def _status() -> dict:
    return {**copy.deepcopy(_STATUS), "devices": DEVICES, "appearance": _appearance(),
            "control": {d["device_id"]: "active" for d in DEVICES}}


def _savings() -> dict:
    data = _savings_timeline(7, 96)
    for lane in data["lanes"]:
        if lane["kind"] == "car":
            for s, (i, label) in zip(lane["series"], CARS, strict=True):
                s["id"], s["label"] = i, label
    data["lanes"] = [lane for lane in data["lanes"] if lane["kind"] != "device"]
    return data


def _config_file() -> dict:
    devices = [entry_to_form(d["device_id"], {"category": d["category"], "label": d["label"],
                                              "type": TYPE[d["category"]],
                                              **({"color": STATE["colors"][d["device_id"]]}
                                                 if d["device_id"] in STATE["colors"] else {})})
               for d in DEVICES]
    return {"revision": "r1", "configuration": _STATUS["configuration"], "pending_reload": False,
            "devices": devices, "imported": [], "tariffs": [], "forecasts": [],
            "sections": {"appearance": dict(STATE["groups"])}, "secrets": []}


def _answer(path: str, query: dict) -> object:
    if path == "/api/status":
        return _status()
    if path == "/api/appearance":
        return {**palette_payload(), "configured": _appearance()}
    if path == "/api/vehicles":
        return [{"vehicle_id": i, "label": label, "charger_id": None, "connected": False, "soc_pct": 40.0,
                 "next_days": [], "charge_limit_soc_pct": 90.0} for i, label in CARS]
    if path == "/api/savings/timeline":
        return _savings()
    if path.startswith("/api/devices/") and path.endswith("/timeline"):
        return _timeline(path.split("/")[3], query.get("view", ["short"])[0])
    if path == "/api/timeline/group":
        return _group(query.get("devices", [""])[0].split(","), query.get("view", ["short"])[0])
    if path == "/api/config/schema":
        return config_schema()
    if path == "/api/config/file":
        return _config_file()
    if path == "/api/config/state":
        return {"pending_reload": False}
    if path in ("/api/chargers", "/api/learned", "/api/ledger", "/api/config/entities"):
        return []
    if path == "/api/controllable":
        return {"devices": []}
    return {}


def _change(path: str, body: dict) -> dict:
    value = body.get("value") or {}
    if path == "/api/config/sections/appearance":
        STATE["groups"] = {k: v for k, v in value.items() if v}
    elif path.startswith("/api/config/devices/"):
        device_id = path.rsplit("/", 1)[1]
        if value.get("color"):
            STATE["colors"][device_id] = value["color"]
        else:
            STATE["colors"].pop(device_id, None)
    return {"ok": True, "revision": "r2", "applied": True, "problems": [], "restart_required": []}


@pytest.fixture(autouse=True)
def _fresh_state() -> None:
    """Each test starts from the same answers (the server is the module's)."""
    STATE.update(groups={}, colors={})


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

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def do_POST(self) -> None:
            self._body()
            self._json({"ok": True, "errors": [], "other_problems": []})

        def do_PUT(self) -> None:
            self._json(_change(urlparse(self.path).path, self._body()))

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
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(FRONTEND)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _hex(name: str, dark: bool = False) -> str:
    s = next(s for s in PALETTE if s.name == name)
    return s.dark if dark else s.light


def _lanes(pg, url: str, first: str) -> dict[str, str]:
    """The colour of each device's lane on the page at *url* (*first*: the first lane's device)."""
    pg.goto(url)
    timeline = pg.get_by_test_id("device-timeline")
    timeline.locator(".main-svg").first.wait_for()
    sync_api.expect(timeline).to_have_attribute("data-colours", re.compile(f"(^|,){first}="))
    raw = timeline.get_attribute("data-colours")
    return dict(p.split("=") for p in raw.split(","))


def _tone(pg, device_id: str) -> str:
    style = pg.get_by_test_id(f"device-now-{device_id}").get_attribute("style") or ""
    return style.split("--tone:")[1].split(";")[0].strip()


def _seen(pg, server: str) -> dict[str, set[str]]:
    """Every colour each battery and car is drawn in, over its pages."""
    seen: dict[str, set[str]] = {}
    add = lambda i, c: seen.setdefault(i, set()).add(c.lower())
    for i, c in _lanes(pg, f"{server}/#/batteries", BATTERIES[0][0]).items():
        add(i, c)
        add(i, _tone(pg, i))
    for i, c in _lanes(pg, f"{server}/#/cars", CARS[0][0]).items():
        add(i, c)
    for i, _ in BATTERIES:
        for j, c in _lanes(pg, f"{server}/#/devices/{i}", i).items():
            add(j, c)
    for i, _ in CARS:
        for j, c in _lanes(pg, f"{server}/#/cars/{i}", i).items():
            add(j, c)
    pg.goto(f"{server}/#/savings")
    legend = pg.locator(".lane-legend-item[data-id]")
    legend.first.wait_for()
    for k in range(legend.count()):
        add(legend.nth(k).get_attribute("data-id"), legend.nth(k).get_attribute("data-colour"))
    return seen


def test_a_device_has_one_colour_on_every_page(server, page) -> None:  # noqa: F811
    seen = _seen(page, server)
    ids = [i for i, _ in BATTERIES + CARS]
    # One colour per device, everywhere (group page, own page, Savings).
    assert all(len(seen[i]) == 1 for i in ids), seen
    colours = {i: next(iter(seen[i])) for i in ids}
    assert colours["bat_garage"] != colours["bat_cellar"]
    assert colours["car_a"] != colours["car_b"]
    assert not page.errors


def test_a_colour_set_in_settings_shows_everywhere_in_both_themes(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/cars")
    page.get_by_test_id("device-timeline").locator(".main-svg").first.wait_for()
    # Set in the car's form.
    page.goto(f"{server}/#/settings/devices?device=car_a")
    page.get_by_test_id("section-basics").get_by_role("button", name="Name and colour").click()
    picker = page.get_by_test_id("swatch-picker")
    expect(picker.locator("[data-swatch=auto]")).to_have_attribute("aria-checked", "true")
    picker.locator("[data-swatch=magenta]").click()
    page.get_by_role("button", name="Save").click()
    expect(page.locator(".cfg-notice")).to_contain_text("saved")
    assert STATE["colors"] == {"car_a": "magenta"}

    seen = _seen(page, server)
    assert seen["car_a"] == {_hex("magenta")}, seen
    page.evaluate("localStorage.setItem('nornwatt.theme', 'dark')")
    page.goto("about:blank")
    seen = _seen(page, server)
    assert seen["car_a"] == {_hex("magenta", dark=True)}, seen
    assert not page.errors


def test_a_group_colour_is_set_and_restored_on_the_colours_page(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/settings/colours")
    row = page.get_by_role("group", name="Batteries")
    expect(row.locator("[data-swatch=blue] .swatch-default")).to_have_text("Default")
    row.locator("[data-swatch=teal]").click()
    page.get_by_role("button", name="Save").click()
    expect(page.locator(".cfg-notice")).to_contain_text("saved")
    assert STATE["groups"] == {"battery": "teal"}
    # "Default" restores the default swatch: the file keeps no colour for it.
    row.get_by_test_id("swatch-default").click()
    expect(row.get_by_test_id("swatch-default")).to_have_count(0)
    page.get_by_role("button", name="Save").click()
    page.wait_for_function("() => document.querySelectorAll('.cfg-notice').length > 0")
    page.wait_for_timeout(300)
    assert STATE["groups"] == {}
