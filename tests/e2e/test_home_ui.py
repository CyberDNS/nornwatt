"""Browser test: Home on a phone, the next 24 hours as a line per device.

Serves the real frontend with mocked API answers (the server of
test_time_sections) of a made-up house: three batteries (one with a long
name), a car plugged in and charging tonight, a car away that is expected
back, a cooler the plan runs, and appliances that are only measured.

* the page is at most two phone screens long; nothing is wider than the
  phone, and a long name wraps instead of being cut off;
* every device the plan controls has one line, its blocks at the times of
  its plan; the car that is away is unplugged, with its expected charging
  pale, outlined and named "expected"; each line has a name for a screen
  reader;
* a guest car has its own line while it is plugged in;
* a fixed price has no bars and no cheapest time, a negative price is a bar
  below the zero line;
* a house without solar and battery, with only measured devices, with
  nothing measured yet, or with many resting devices;
* everything else of the page is under Details.

``HOME_SCREENSHOTS=<dir>`` saves a screenshot of the made-up house.
Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import copy
import os
import struct
import zlib
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_time_sections import CHARGERS, STATUS, _device, server  # noqa: F401

PHONE = {"width": 375, "height": 812}
NOW = datetime.now().astimezone().replace(second=0, microsecond=0)
START = NOW.replace(minute=NOW.minute - NOW.minute % 15)
LONG_NAME = "Aquarium Cooler in the Living Room"
SHOTS = os.environ.get("HOME_SCREENSHOTS")


def _at(quarter: int) -> str:
    return (START + timedelta(minutes=15 * quarter)).isoformat()


def _steps(blocks: dict[range, tuple[str, float]], idle: str = "idle") -> list[dict]:
    """A plan of 24 hours in quarter hours: *blocks* maps quarters to (mode, kW)."""
    out = []
    for q in range(96):
        mode, kw = next(((m, k) for r, (m, k) in blocks.items() if q in r), (idle, 0.0))
        out.append({"ts": _at(q), "mode": mode, "planned_kw": kw, "reason": None})
    return out


def _battery(device_id: str, label: str, soc: float, blocks: dict) -> dict:
    return {"device_id": device_id, "label": label, "category": "battery", "soc_pct": soc,
            "max_charge_kw": 5.0, "max_discharge_kw": 5.0,
            "plan": {"current_mode": "idle", "current_reason": None, "next_change": None, "steps": _steps(blocks)}}


def _car(vehicle_id: str, label: str, connected: bool, blocks: dict, expected: dict | None = None) -> dict:
    return {"device_id": vehicle_id, "vehicle_id": vehicle_id, "charger_id": "cp" if connected else None,
            "label": label, "category": "vehicle", "capacity_kwh": 60.0, "soc_pct": 40.0, "connected": connected,
            "power_w": 0.0, "expected": expected, "not_expected": None,
            "plan": {"current_mode": "idle", "current_reason": None, "next_change": None, "steps": _steps(blocks)}}


EXPECTED = {"charger_id": "cp2", "from": _at(12), "soc_pct": 35.0, "probability": 0.8, "target_soc_pct": 80.0,
            "target_by": _at(90), "basis": "habits", "target_source": "weekly", "skipped": []}

CONTROLLABLE = [
    _battery("bat", "SMA Battery", 36.0, {range(8, 16): ("charge_from_grid", 3.0)}),
    _battery("bat2", "HA Battery A", 60.0, {range(20, 28): ("discharge", -2.0), range(40, 44): ("charge_from_grid", 5.0)}),
    _battery("bat3", "Zendure", 32.0, {range(0, 4): ("charge_from_pv", 1.0)}),
    _car("car", "Family car", True, {range(24, 36): ("charge_from_grid", 11.0)}),
    _car("car2", "Second car", False, {range(60, 72): ("charge_from_grid", 11.0)}, EXPECTED),
    {"device_id": "aq", "label": LONG_NAME, "category": "thermal_load", "unit": "°C", "current_value": 18.7,
     "direction": "reduces", "rated_power_kw": 0.15, "power_w": 150.0,
     "plan": {"current_mode": "run", "current_reason": None, "next_change": None,
              "steps": _steps({range(0, 6): ("run", 0.15), range(30, 40): ("run", 0.15)}, idle="standby")}},
]


def _status(devices: list[dict] | None = None) -> dict:
    status = copy.deepcopy(STATUS)
    status["devices"] = devices if devices is not None else [
        _device("grid", "Grid meter", "meter", "metering", power_w=24.0),
        _device("pv", "Roof", "pv", "generation", power_w=-1420.0),
        _device("bat", "SMA Battery", "battery", "storage", soc_pct=36.0),
        _device("bat2", "HA Battery A", "battery", "storage", soc_pct=60.0),
        _device("bat3", "Zendure", "battery", "storage", soc_pct=32.0, power_w=840.0),
        _device("aq", LONG_NAME, "thermal_load", "heating_cooling", power_w=150.0),
        _device("hp", "Heat pump", "consumer", "heating_cooling", power_w=24.0),
        _device("rack", "IT Rack", "consumer", "appliance", power_w=158.0),
        _device("tv", "Television", "consumer", "appliance", power_w=7.0),
        _device("cp", "Wallbox", "charger", "mobility"),
    ]
    status["grid_power_w"] = 24.0
    return status


VEHICLES = [
    {"vehicle_id": "car", "label": "Family car", "charger_id": "cp", "charger_label": "Wallbox", "connected": True,
     "soc_pct": 40.0, "next_days": [], "charge_limit_soc_pct": 90.0,
     "goal": {"target_soc_pct": 80.0, "target_by": _at(80)}},
    {"vehicle_id": "car2", "label": "Second car", "charger_id": None, "connected": False, "soc_pct": 46.0,
     "next_days": [], "charge_limit_soc_pct": 90.0, "expected": EXPECTED},
]


def _house(prices: list[float] | None = None, variable: bool = True) -> dict:
    prices = prices or [0.49 - (0.08 if 36 <= q < 60 else 0.0) + 0.002 * (q % 7) for q in range(96)]
    rows = [{"t": _at(q), "price": p} for q, p in enumerate(prices)]
    return {"device_id": None, "view": "short", "now": NOW.isoformat(), "start": _at(0), "end": _at(96),
            "plan_end": _at(96), "outlook_end": None, "derived": False,
            "tariff": {"id": "t", "label": "Tariff", "variable": variable}, "band": None, "car_targets": [],
            "car_charge_limit_pct": None, "columns": ["price"],
            "segments": [{"kind": "plan", "start": _at(0), "end": _at(96), "step_minutes": 15, "rows": rows}]}


ENERGY = {"totals": {"solar_kwh": 0.58, "import_kwh": 0.2, "export_kwh": 0.0, "used_kwh": 0.7},
          "series": [{"t": _at(0)}], "tariffs": []}


def _open(page, server, *, controllable=None, status=None, house=None, chargers=None,  # noqa: F811
          energy=ENERGY, vehicles=VEHICLES) -> None:
    page.route("**/api/controllable", lambda route: route.fulfill(
        json={"devices": CONTROLLABLE if controllable is None else controllable, "step_minutes": 15}))
    page.route("**/api/status", lambda route: route.fulfill(json=status or _status()))
    page.route("**/api/timeline/house*", lambda route: route.fulfill(json=house or _house()))
    page.route("**/api/vehicles", lambda route: route.fulfill(json=vehicles))
    page.route("**/api/chargers", lambda route: route.fulfill(json=CHARGERS if chargers is None else chargers))
    page.route("**/api/energy?*", lambda route: route.fulfill(json=energy))
    page.goto(f"{server}/#/")
    sync_api.expect(page.get_by_test_id("day-threads")).to_be_visible()


@pytest.fixture
def phone(open_page):
    return open_page(viewport=PHONE, has_touch=True, is_mobile=True, device_scale_factor=2)


def test_home_is_two_screens_with_a_line_per_planned_device(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    _open(phone, server)
    threads = phone.get_by_test_id("thread")
    expect(threads).to_have_count(len(CONTROLLABLE))
    phone.wait_for_timeout(300)
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        phone.screenshot(path=str(Path(SHOTS) / "home-phone.png"), full_page=True)

    # At most two screens, nothing wider than the phone.
    size = phone.evaluate("() => ({h: document.documentElement.scrollHeight, w: document.documentElement.scrollWidth,"
                          " ih: innerHeight, iw: innerWidth})")
    assert size["h"] <= 2 * size["ih"], size
    assert size["w"] <= size["iw"], size

    # No name is cut off: the long one wraps onto a second line.
    cut = phone.evaluate("""() => [...document.querySelectorAll('.home [data-testid=thread] .name, .home .also-name')]
      .filter(el => el.scrollWidth > el.clientWidth + 1 || getComputedStyle(el).textOverflow === 'ellipsis')
      .map(el => el.textContent)""")
    assert cut == []
    long = phone.locator('[data-testid=thread][data-device="aq"] .name')
    expect(long).to_have_text(LONG_NAME)
    assert long.bounding_box()["height"] > 30

    # The blocks sit at the times of the plan; giving is below the line.
    bat2 = phone.locator('[data-testid=thread][data-device="bat2"]')
    runs = bat2.get_by_test_id("thread-run")
    expect(runs).to_have_count(2)
    first = runs.nth(0)
    assert datetime.fromisoformat(first.get_attribute("data-at").replace("Z", "+00:00")) \
        == datetime.fromisoformat(_at(20))
    assert datetime.fromisoformat(first.get_attribute("data-end").replace("Z", "+00:00")) \
        == datetime.fromisoformat(_at(28))
    assert "down" in first.get_attribute("class")
    assert "up" in runs.nth(1).get_attribute("class")
    expect(phone.locator('[data-testid=thread][data-device="car"]').get_by_test_id("thread-run")).to_have_count(1)

    # The car that is away: unplugged, a pale outlined block named "expected", its return.
    away = phone.locator('[data-testid=thread][data-device="car2"]')
    expect(away.get_by_test_id("thread-unplugged")).to_be_visible()
    expect(away.get_by_test_id("thread-expected")).to_have_text("expected")
    block = away.get_by_test_id("thread-run")
    assert "expected" in block.get_attribute("class")
    assert block.evaluate("el => getComputedStyle(el).borderTopStyle") == "dashed"
    expect(away).to_contain_text("back")
    # A plugged-in car's block is solid and shows the car's target.
    solid = phone.locator('[data-testid=thread][data-device="car"]')
    assert "expected" not in solid.get_by_test_id("thread-run").get_attribute("class")
    expect(solid).to_contain_text("80 %")
    expect(solid.get_by_test_id("thread-place")).to_have_text("Wallbox")
    expect(solid.get_by_test_id("thread-warning")).to_have_count(0)
    expect(away.get_by_test_id("thread-place")).to_have_count(0)

    # Readable for a screen reader; a tap opens the device.
    assert phone.locator('[data-testid=thread][data-device="bat"]').get_attribute("aria-label").startswith("SMA Battery, 36 %")
    expect(phone.get_by_test_id("price-now")).to_be_visible()
    expect(phone.get_by_test_id("price-cheapest")).to_contain_text(" at ")
    expect(phone.get_by_test_id("price-bar").and_(phone.locator(".cheap")).first).to_be_visible()

    # Right now, also running (unplanned, the largest first), today.
    expect(phone.get_by_test_id("now-from")).to_contain_text("Solar")
    also = phone.get_by_test_id("also-item")
    expect(also.first).to_contain_text("IT Rack")
    expect(phone.get_by_test_id("home-also")).not_to_contain_text(LONG_NAME)
    expect(phone.get_by_test_id("today-solar")).to_contain_text("0.58 kWh")

    bat2.click()
    expect(phone).to_have_url(f"{server}/#/devices/bat2")
    assert phone.errors == []


def _pixel_rows(png: bytes) -> list[list[tuple[int, int, int]]]:
    """Decode an 8-bit RGB(A) PNG (what Playwright writes) into rows of RGB pixels."""
    pos, data, width, height, channels = 8, b"", 0, 0, 3
    while pos < len(png):
        size, kind = struct.unpack(">I4s", png[pos:pos + 8])
        body = png[pos + 8:pos + 8 + size]
        if kind == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", body[:10])
            assert depth == 8 and color in (2, 6)
            channels = 3 if color == 2 else 4
        elif kind == b"IDAT":
            data += body
        pos += 12 + size
    raw, stride, rows, prev = zlib.decompress(data), width * channels, [], bytearray(width * channels)
    for y in range(height):
        f, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - channels] if i >= channels else 0
            b = prev[i]
            c = prev[i - channels] if i >= channels else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append([tuple(line[x * channels:x * channels + 3]) for x in range(width)])
        prev = line
    return rows


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_unplugged_car_line_shows_dashes(server, phone, scheme) -> None:  # noqa: F811
    """The line of a car that is away has visible gaps on the rendered pixels, not only a dashed style."""
    phone.emulate_media(color_scheme=scheme)
    _open(phone, server)
    track = phone.locator('[data-testid=thread][data-device="car2"] .track')
    phone.wait_for_timeout(300)
    box = phone.locator('[data-testid=thread][data-device="car2"] .string').bounding_box()
    shot = track.screenshot()
    rows = _pixel_rows(shot)
    track_box = track.bounding_box()
    y = round((box["y"] + box["height"] / 2 - track_box["y"]) * 2)
    # After the unplugged icon (20 px), up to where the expected block starts to overlap nothing: the left part.
    row = rows[y][2 * 24:2 * 24 + 2 * 60]
    bg = rows[2][2 * 24]
    far = lambda p: sum(abs(p[i] - bg[i]) for i in range(3)) > 60  # noqa: E731
    marks = [far(p) for p in row]
    switches = sum(1 for a, b in zip(marks, marks[1:]) if a != b)
    assert any(marks) and not all(marks), "the line is solid or missing"
    assert switches >= 4, f"expected several dashes, found {switches} changes"
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        Path(SHOTS, f"home-away-line-{scheme}.png").write_bytes(shot)


def test_details_hold_the_rest(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    _open(phone, server)
    expect(phone.get_by_test_id("home-details")).to_have_count(0)
    phone.get_by_role("button", name="Details", exact=True).click()
    details = phone.get_by_test_id("home-details")
    for word in ("Used in the house", "From the grid", "To the grid", "Saved by planning"):
        expect(details).to_contain_text(word)
    expect(details.get_by_test_id("house-timeline")).to_be_visible()
    expect(details).to_contain_text("Where the energy went")
    assert phone.errors == []


def test_a_car_that_will_miss_its_goal_is_a_warning_of_the_bar(server, phone) -> None:  # noqa: F811
    """Home shows no warning in the page: a car that will miss its goal is a
    warning of the bar at the bottom, with a way to its page."""
    expect = sync_api.expect
    short = [{**VEHICLES[0], "goal": {**VEHICLES[0]["goal"], "expected_soc_pct": 72.0}}, VEHICLES[1]]
    _open(phone, server, vehicles=short)
    car = phone.locator('[data-testid=thread][data-device="car"]')
    expect(car).to_be_visible()
    expect(phone.get_by_test_id("thread-warning")).to_have_count(0)
    assert "will miss its goal" not in (car.get_attribute("aria-label") or "")
    strip = phone.get_by_test_id("strip")
    expect(strip).to_contain_text("Family car will miss its goal: 72 %", timeout=20_000)
    expect(strip).to_contain_text("8 % short")
    expect(phone.get_by_test_id("home-now")).to_be_visible()
    expect(phone.get_by_text("All fine")).to_have_count(0)
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        phone.screenshot(path=str(Path(SHOTS) / "home-car-will-miss-goal-strip.png"))
    phone.get_by_test_id("bar-toggle").click()
    notice = phone.locator('[data-testid=bar-warning][data-notice="car-goal"]')
    expect(notice).to_contain_text("8 % short")
    expect(notice.get_by_role("link", name="Open")).to_have_attribute("href", "#/cars/car")
    # One percent short is not a miss yet.
    close = [{**VEHICLES[0], "goal": {**VEHICLES[0]["goal"], "expected_soc_pct": 79.5}}, VEHICLES[1]]
    phone.unroute("**/api/vehicles")
    phone.route("**/api/vehicles", lambda route: route.fulfill(json=close))
    phone.reload()
    expect(phone.locator('[data-testid=thread][data-device="car"]')).to_contain_text("80 %")
    expect(phone.locator('[data-notice="car-goal"]')).to_have_count(0)
    assert phone.errors == []


def test_a_guest_car_has_its_own_line_while_plugged_in(server, phone) -> None:  # noqa: F811
    chargers = [{**CHARGERS[0], "plugged": True, "power_w": 3700.0,
                 "session": {"vehicle_id": None, "guest": True, "since": NOW.isoformat()}}]
    _open(phone, server, chargers=chargers)
    sync_api.expect(phone.locator('[data-testid=thread][data-device="guest"]')).to_contain_text("Guest")
    assert phone.errors == []


def test_a_fixed_price_has_no_bars_and_the_lines_stay(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    _open(phone, server, house=_house([0.30] * 96, variable=False))
    expect(phone.get_by_test_id("price-now")).to_be_visible()
    expect(phone.get_by_test_id("price-bar")).to_have_count(0)
    expect(phone.get_by_test_id("price-cheapest")).to_have_count(0)
    expect(phone.get_by_test_id("thread")).to_have_count(len(CONTROLLABLE))


def test_a_negative_price_is_a_bar_below_the_zero_line(server, phone) -> None:  # noqa: F811
    prices = [0.2] * 40 + [-0.05] * 8 + [0.25] * 48
    _open(phone, server, house=_house(prices))
    sync_api.expect(phone.locator("[data-testid=price-bar].negative")).to_have_count(8)
    sync_api.expect(phone.locator(".threads .zero")).to_have_count(1)


def test_a_house_without_solar_and_battery_shows_no_empty_parts(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    devices = [_device("grid", "Grid meter", "meter", "metering", power_w=600.0),
               _device("hp", "Heat pump", "consumer", "heating_cooling", power_w=600.0)]
    _open(phone, server, controllable=[], status=_status(devices), vehicles=[], chargers=[])
    expect(phone.get_by_test_id("thread")).to_have_count(0)
    expect(phone.get_by_test_id("price-now")).to_be_visible()          # the price stays
    expect(phone.get_by_test_id("now-part-solar")).to_have_count(0)
    expect(phone.get_by_test_id("now-part-battery")).to_have_count(0)
    expect(phone.get_by_test_id("today-solar")).to_have_count(0)
    expect(phone.get_by_test_id("also-item")).to_contain_text("Heat pump")  # only measured: also running
    assert phone.errors == []


def test_nothing_measured_yet_says_so(server, phone) -> None:  # noqa: F811
    _open(phone, server, energy={"totals": {}, "series": [], "tariffs": []})
    sync_api.expect(phone.get_by_test_id("today-solar")).to_contain_text("Not measured yet")


def test_many_resting_devices_fold_together(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    resting = [_battery(f"r{i}", f"Resting {i}", 50.0, {}) for i in range(4)]
    _open(phone, server, controllable=[*CONTROLLABLE, *resting])
    fold = phone.get_by_test_id("threads-fold")
    expect(fold).to_contain_text("4 more, resting")
    # The cooler runs now and stays; the four resting batteries fold together.
    expect(phone.get_by_test_id("thread")).to_have_count(len(CONTROLLABLE))
    fold.click()
    expect(phone.get_by_test_id("thread")).to_have_count(len(CONTROLLABLE) + 4)
    assert phone.errors == []


def _stream(page, holder: dict, delay_ms: int = 0) -> None:
    """Serve the status stream: one status per (re)connection, the current one of *holder* (after *delay_ms*)."""
    import json

    def serve(route):
        if delay_ms and not holder.get("served"):
            holder["served"] = True
            page.wait_for_timeout(delay_ms)
        route.fulfill(status=200, content_type="text/event-stream", headers={"Cache-Control": "no-cache"},
                      body=f"retry: 300\nevent: status\ndata: {json.dumps(holder['status'])}\n\n")
    page.route("**/api/stream*", serve)


def test_the_price_now_is_the_status_bars_price_even_when_the_plan_starts_later(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    status = _status()
    status["current_price_per_kwh"] = 0.4888
    house = _house()
    for seg in house["segments"]:      # the plan's first step starts 10 minutes from now, at another price
        seg["rows"] = [{"t": (NOW + timedelta(minutes=10 + 15 * q)).isoformat(), "price": 0.47} for q in range(96)]
    _open(phone, server, status=status, house=house)
    expect(phone.get_by_test_id("status-price")).to_contain_text("48.9 ct")
    expect(phone.get_by_test_id("price-now")).to_have_text("48.88 ct")
    assert phone.errors == []


def test_the_price_now_appears_without_a_reload(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    holder = {"status": {**_status(), "current_price_per_kwh": None}}
    _stream(phone, holder)
    _open(phone, server, status=holder["status"])
    expect(phone.get_by_test_id("price-line")).to_contain_text("No price yet")
    holder["status"] = {**_status(), "current_price_per_kwh": 0.31}
    expect(phone.get_by_test_id("price-now")).to_have_text("31.00 ct", timeout=10_000)
    assert phone.errors == []


def test_the_bars_appear_when_the_plan_gets_its_prices(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    empty = {**_house(), "segments": []}
    holder = {"status": {**_status(), "current_price_per_kwh": None}}
    current = {"house": empty}
    _stream(phone, holder)
    _open(phone, server, status=holder["status"], house=empty)
    phone.unroute("**/api/timeline/house*")
    phone.route("**/api/timeline/house*", lambda route: route.fulfill(json=current["house"]))
    expect(phone.get_by_test_id("price-bar")).to_have_count(0)
    current["house"] = _house()
    holder["status"] = {**_status(), "current_price_per_kwh": 0.31}
    expect(phone.get_by_test_id("price-bar").first).to_be_visible(timeout=10_000)
    assert phone.errors == []


def test_overlapping_timeline_requests_do_not_leave_the_price_row_empty(server, phone) -> None:  # noqa: F811
    """A status that keeps arriving with a price, a timeline shaped like a real one (a past segment
    without prices, the plan's first step after now): the bars and the cheapest time stay."""
    expect = sync_api.expect
    status = {**_status(), "current_price_per_kwh": 0.4599}
    _stream(phone, {"status": status}, delay_ms=1000)
    house = _house()
    plan = house["segments"][0]
    plan["rows"] = [{"t": (NOW + timedelta(minutes=5 + 15 * q)).isoformat(), "price": 0.41 + 0.001 * (q % 40)} for q in range(191)]
    house["segments"] = [
        {"kind": "past", "start": _at(-100), "end": NOW.isoformat(), "step_minutes": 5,
         "rows": [{"t": (NOW - timedelta(minutes=5 * q)).isoformat(), "price": None} for q in range(12, 0, -1)]},
        plan]
    empty = {**house, "segments": []}
    pending: list = []     # the requests for the timeline, held until the test answers them

    phone.route("**/api/controllable", lambda route: route.fulfill(json={"devices": CONTROLLABLE, "step_minutes": 15}))
    # The first status has no price yet; the stream brings it while the first timeline request is out.
    phone.route("**/api/status", lambda route: route.fulfill(json={**status, "current_price_per_kwh": None}))
    phone.route("**/api/timeline/house*", lambda route: pending.append(route))
    phone.route("**/api/vehicles", lambda route: route.fulfill(json=VEHICLES))
    phone.route("**/api/chargers", lambda route: route.fulfill(json=CHARGERS))
    phone.route("**/api/energy?*", lambda route: route.fulfill(json=ENERGY))
    phone.goto(f"{server}/#/")
    expect(phone.get_by_test_id("price-now")).to_have_text("45.99 ct", timeout=10_000)
    phone.wait_for_timeout(800)          # the status has come in while the first request is out
    # The server answers the first with the timeline and any other one after it with nothing.
    for i, route in enumerate(list(pending)):
        route.fulfill(json=house if i == 0 else empty)
    expect(phone.get_by_test_id("price-bar").first).to_be_visible(timeout=10_000)
    expect(phone.get_by_test_id("price-cheapest")).to_be_visible()
    phone.wait_for_timeout(1500)   # the stream keeps sending the same status
    expect(phone.get_by_test_id("price-bar").first).to_be_visible()
    assert phone.errors == []
