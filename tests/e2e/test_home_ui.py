"""Browser test: Home on a phone, two parts: Savings and the next 24 hours.

Serves the real frontend with mocked API answers (the server of
test_time_sections) of made-up houses, shaped like the sketch's two
examples: a winter morning (solar, one battery, a car plugged in and one
away, a cooler with a long name) and a summer day with four batteries.

* Home has only the two parts; the page is at most two phone screens long,
  nothing is wider than the phone and a long name wraps;
* Savings: the last 30 days, the share of the electricity cost, the curve
  and the baseline it is compared with; fewer days say since when, none
  says "Not measured yet";
* the house's consumption in what covers it with the shares as its key; the
  batteries in one row; a row per car and heating or cooling device with
  its state now and what comes next; an away car's line dashed, its
  expected charging pale and outlined; a guest car's row while plugged in;
  a car that will miss its goal says so on its row;
* dragging a finger or moving the mouse shows the time and the values at the
  line, and nothing else moves; the arrow keys do the same;
* a fixed price has no cheapest hours, a negative price has a zero line; a
  house without solar and batteries, many resting devices.

``HOME_SCREENSHOTS=<dir>`` saves screenshots.
Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import copy
import os
import re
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


def _when(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _steps(blocks: dict[range, tuple[str, float]], idle: str = "idle", soc: float | None = None) -> list[dict]:
    """A plan of 24 hours in quarter hours: *blocks* maps quarters to (mode, kW)."""
    out = []
    for q in range(96):
        mode, kw = next(((m, k) for r, (m, k) in blocks.items() if q in r), (idle, 0.0))
        out.append({"ts": _at(q), "mode": mode, "planned_kw": kw, "reason": None,
                    **({"soc_pct": soc} if soc is not None else {})})
    return out


def _battery(device_id: str, label: str, soc: float, blocks: dict) -> dict:
    return {"device_id": device_id, "label": label, "category": "battery", "soc_pct": soc,
            "max_charge_kw": 5.0, "max_discharge_kw": 5.0,
            "plan": {"current_mode": "idle", "current_reason": None, "next_change": None, "steps": _steps(blocks)}}


def _car(vehicle_id: str, label: str, connected: bool, blocks: dict, expected: dict | None = None) -> dict:
    return {"device_id": vehicle_id, "vehicle_id": vehicle_id, "charger_id": "cp" if connected else None,
            "label": label, "category": "vehicle", "capacity_kwh": 60.0, "soc_pct": 40.0, "connected": connected,
            "power_w": 0.0, "expected": expected, "not_expected": None,
            "plan": {"current_mode": "idle", "current_reason": None, "next_change": None,
                     "steps": _steps(blocks, soc=40.0)}}


EXPECTED = {"charger_id": "cp2", "from": _at(56), "soc_pct": 35.0, "probability": 0.8, "target_soc_pct": 80.0,
            "target_by": _at(90), "basis": "habits", "target_source": "weekly", "skipped": []}
COOLER = {"device_id": "aq", "label": LONG_NAME, "category": "thermal_load", "unit": "°C", "current_value": 18.7,
          "direction": "reduces", "rated_power_kw": 0.15, "power_w": 150.0,
          "plan": {"current_mode": "run", "current_reason": None, "next_change": None,
                   "steps": _steps({range(0, 6): ("run", 0.15), range(30, 40): ("run", 0.15)}, idle="standby")}}

# The winter morning: one battery that powers the house this morning, a car
# charging tonight, a car away expected this evening, the cooler.
WINTER = [
    _battery("bat", "Battery", 62.0, {range(0, 12): ("discharge", -0.42), range(48, 60): ("charge_from_grid", 3.0)}),
    _car("car", "Family car", True, {range(24, 36): ("charge_from_grid", 11.0)}),
    _car("car2", "Second car", False, {range(60, 72): ("charge_from_grid", 11.0)}, EXPECTED),
    COOLER,
]
# The summer day: four batteries that fill from solar at noon.
SUMMER = [_battery(f"b{i}", f"Battery {i}", 40.0 + 10 * i, {range(8, 30): ("charge_from_pv", 2.0)}) for i in range(1, 5)]


def _status(devices: list[dict] | None = None, batteries: int = 1) -> dict:
    status = copy.deepcopy(STATUS)
    bats = [_device("bat", "Battery", "battery", "storage", soc_pct=62.0, power_w=-420.0)] if batteries == 1 else [
        _device(f"b{i}", f"Battery {i}", "battery", "storage", soc_pct=40.0 + 10 * i, power_w=0.0)
        for i in range(1, batteries + 1)]
    status["devices"] = devices if devices is not None else [
        _device("grid", "Grid meter", "meter", "metering", power_w=2500.0),
        _device("pv", "Roof", "pv", "generation", power_w=-300.0),
        *bats,
        _device("aq", LONG_NAME, "thermal_load", "heating_cooling", power_w=150.0),
        _device("cp", "Wallbox", "charger", "mobility"),
    ]
    status["grid_power_w"] = 2500.0
    status["ledger"] = []
    return status


VEHICLES = [
    {"vehicle_id": "car", "label": "Family car", "charger_id": "cp", "charger_label": "Wallbox", "connected": True,
     "soc_pct": 40.0, "next_days": [], "charge_limit_soc_pct": 90.0,
     "goal": {"target_soc_pct": 80.0, "target_by": _at(80)}},
    {"vehicle_id": "car2", "label": "Second car", "charger_id": None, "connected": False, "soc_pct": 46.0,
     "next_days": [], "charge_limit_soc_pct": 90.0, "expected": EXPECTED},
]


def _house(prices: list[float] | None = None, variable: bool = True, summer: bool = False,
           battery: bool = True, solar: bool = True, meter: bool = False) -> dict:
    """The house timeline: the price, the house's consumption split by what
    covers it (as the server splits it), the batteries; with *meter* (a power
    charge) also everything through the meter, a car charging 3 kW from
    quarter 40 to 44."""
    prices = prices or [0.34 - (0.12 if 8 <= q < 32 else 0.0) + 0.002 * (q % 7) for q in range(96)]
    rows = []
    for q, p in enumerate(prices):
        sun = (3.2 if summer else 0.9) * max(0.0, 1 - abs(q - 20) / 16) if solar else 0.0
        house = 0.8 if summer else 3.0 - 1.5 * (q >= 8)
        bat = (-0.42 if q < 12 else 0.0) if battery and not summer else (min(sun, 2.0) if battery else 0.0)
        from_sun = min(sun, house)
        from_bat = min(max(-bat, 0.0), house - from_sun)
        row = {"t": _at(q), "price": p, "solar_kw": sun, "household_kw": house, "battery_kw": bat,
               "soc_pct": 62.0 if battery else None, "cover_solar_kw": from_sun, "cover_battery_kw": from_bat,
               "cover_grid_kw": house - from_sun - from_bat, "solar_left_kw": sun - from_sun}
        if meter:
            car = 3.0 if 40 <= q < 44 else 0.0
            total = house + car + max(bat, 0.0)
            m_sun = min(sun, total)
            m_bat = min(max(-bat, 0.0), total - m_sun)
            row.update(mobility_kw=car, meter_solar_kw=m_sun, meter_battery_kw=m_bat,
                       meter_grid_kw=total - m_sun - m_bat, meter_left_kw=sun - m_sun)
        rows.append(row)
    total = sum(r["household_kw"] for r in rows) / 4
    share = {k: sum(r[f"cover_{k}_kw"] for r in rows) / 4 / total for k in ("solar", "battery", "grid")}
    extra = {}
    if meter:
        through = sum(r["meter_solar_kw"] + r["meter_battery_kw"] + r["meter_grid_kw"] for r in rows) / 4
        extra["meter"] = {"start": _at(0), "end": _at(96), "house_kwh": through,
                          "solar_left_kwh": sum(r["meter_left_kw"] for r in rows) / 4,
                          **{k: sum(r[f"meter_{k}_kw"] for r in rows) / 4 / through for k in ("solar", "battery", "grid")}}
    return {"device_id": None, "view": "short", "now": NOW.isoformat(), "start": _at(0), "end": _at(96),
            "plan_end": _at(96), "outlook_end": None, "derived": False,
            "tariff": {"id": "t", "label": "Tariff", "variable": variable}, "band": None, "car_targets": [],
            "car_charge_limit_pct": None,
            "columns": ["price", "solar_kw", "household_kw", "battery_kw", "soc_pct", "cover_solar_kw",
                        "cover_battery_kw", "cover_grid_kw", "solar_left_kw"],
            "cover": {"start": _at(0), "end": _at(96), "house_kwh": total,
                      "solar_left_kwh": sum(r["solar_left_kw"] for r in rows) / 4, **share}, **extra,
            "segments": [{"kind": "plan", "start": _at(0), "end": _at(96), "step_minutes": 15, "rows": rows}]}


PROFILES = {"default": 1, "profiles": [
    {"id": 1, "name": "No battery, car charges at once", "kind": "builtin", "key": "b", "entity_id": "sensor.x",
     "entities": [], "created_at": _at(-9000), "since": _at(-9000)}]}


def _saving(saved: float | None = 12.4, cost: float | None = 96.0, state: str = "measured",
            since: str | None = None) -> dict:
    start = (NOW - timedelta(days=29)).replace(hour=0, minute=0).isoformat()
    window = {"days": 30, "start": start, "saved": saved, "state": state, "since": since or _at(-9000),
              "open": 0.0, "open_by_kind": {}, "by_group": {}, "cost": cost,
              "share": (saved / cost if saved is not None and cost else None),
              "curve": [] if saved is None else [{"date": f"d{i}", "saved": saved * i / 29} for i in range(30)]}
    return {"start": start, "end": NOW.isoformat(), "totals": {}, "figures": [], "window": window, "days": [],
            "recomputed": None, "groups": [], "profile": 1}


def _open(page, server, *, controllable=None, status=None, house=None, chargers=None,  # noqa: F811
          vehicles=VEHICLES, saving=None) -> None:
    page.route("**/api/controllable", lambda route: route.fulfill(
        json={"devices": WINTER if controllable is None else controllable, "step_minutes": 15}))
    page.route("**/api/status", lambda route: route.fulfill(json=status or _status()))
    page.route("**/api/timeline/house*", lambda route: route.fulfill(json=house or _house()))
    page.route("**/api/vehicles", lambda route: route.fulfill(json=vehicles))
    page.route("**/api/chargers", lambda route: route.fulfill(json=CHARGERS if chargers is None else chargers))
    page.route("**/api/savings/profiles", lambda route: route.fulfill(json=PROFILES))
    page.route("**/api/savings?days=30*", lambda route: route.fulfill(json=saving or _saving()))
    page.goto(f"{server}/#/")
    sync_api.expect(page.get_by_test_id("day-picture")).to_be_visible()
    sync_api.expect(page.get_by_test_id("house-chart")).to_be_visible()


@pytest.fixture
def phone(open_page):
    return open_page(viewport=PHONE, has_touch=True, is_mobile=True, device_scale_factor=2)


def _row(page, row: str):
    return page.locator(f'[data-testid=picture-row][data-row="{row}"]')


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / name), full_page=True)


def _fits(page) -> None:
    """At most two screens, nothing wider than the phone, no name cut off."""
    size = page.evaluate("() => ({h: document.documentElement.scrollHeight, w: document.documentElement.scrollWidth,"
                         " ih: innerHeight, iw: innerWidth})")
    assert size["h"] <= 2 * size["ih"], size
    assert size["w"] <= size["iw"], size
    cut = page.evaluate("""() => [...document.querySelectorAll('.home .who *')]
      .filter(el => el.scrollWidth > el.clientWidth + 1 || getComputedStyle(el).textOverflow === 'ellipsis')
      .map(el => el.textContent)""")
    assert cut == []
    wide = page.evaluate("""() => [...document.querySelectorAll('.home *')]
      .filter(el => el.getBoundingClientRect().right > innerWidth + 0.5 && !el.closest('.sr-only'))
      .map(el => el.className.baseVal ?? el.className)""")
    assert wide == []


def test_home_has_two_parts_like_the_sketch(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    _open(phone, server)
    phone.wait_for_timeout(300)
    _shot(phone, "home-winter-phone.png")
    home = phone.locator(".home")
    expect(home.locator("section")).to_have_count(2)
    expect(phone.get_by_role("heading", name="Savings")).to_be_visible()
    expect(phone.get_by_role("heading", name="The next 24 hours")).to_be_visible()
    expect(phone.get_by_test_id("home-savings-link")).to_have_attribute("href", "#/savings")
    expect(phone.get_by_test_id("home-plan-link")).to_have_attribute("href", "#/plan")
    for gone in ("home-now", "home-also", "today-figures", "home-details", "answer-line"):
        expect(phone.get_by_test_id(gone)).to_have_count(0)
    _fits(phone)

    # Savings: the last 30 days, the share of the cost, the curve, the baseline.
    expect(phone.get_by_test_id("saving-amount")).to_have_text("12.40 €")
    expect(phone.get_by_test_id("saving-sentence")).to_have_text(
        "saved in the last 30 days, 12.9 % of your electricity cost")
    expect(phone.get_by_test_id("saving-curve")).to_be_visible()
    dot = phone.get_by_test_id("saving-curve-end").bounding_box()
    assert dot and abs(dot["width"] - dot["height"]) < 0.5
    expect(phone.get_by_test_id("saving-baseline")).to_have_text("Compared with: No battery, car charges at once")
    # The baseline is chosen on Savings: Home's header has the title only.
    expect(phone.get_by_test_id("page-title")).to_have_text("Home")
    expect(phone.get_by_test_id("profile-selector")).to_have_count(0)

    # The rows: price, house, the battery, the cars, the cooler.
    rows = phone.get_by_test_id("picture-row")
    assert [rows.nth(i).get_attribute("data-row") for i in range(rows.count())] == \
        ["price", "house", "batteries", "car", "car2", "aq"]
    expect(phone.get_by_test_id("price-cheap").first).to_be_visible()
    house = _row(phone, "house")
    expect(house).to_contain_text("expected, without cars")
    for key in ("solar", "battery", "grid"):
        expect(house.get_by_test_id(f"house-key-{key}")).to_contain_text("%")
    expect(house.get_by_test_id("house-grid")).to_be_visible()

    # The battery: its power and level now, what comes next.
    bat = _row(phone, "batteries")
    expect(bat.get_by_test_id("row-power")).to_have_text("420 W")
    expect(bat).to_contain_text("62 %")
    expect(bat.get_by_test_id("row-next")).to_contain_text("powers house until")
    # One battery: its name leads to its own page.
    expect(bat.get_by_test_id("row-name")).to_have_attribute("href", "#/devices/bat")
    # The car: its block at the plan's times, what comes next.
    car = _row(phone, "car")
    block = car.get_by_test_id("row-block")
    expect(block).to_have_count(1)
    assert _when(block.get_attribute("data-at")) == _when(_at(24))
    assert _when(block.get_attribute("data-end")) == _when(_at(36))
    expect(car.get_by_test_id("row-next")).to_contain_text("charges")
    # The car that is away: dashed, its charging expected and outlined.
    away = _row(phone, "car2")
    expect(away.get_by_test_id("row-away")).to_have_count(1)
    assert away.get_by_test_id("row-block").get_attribute("class").split() == ["block", "expected"]
    expect(away.get_by_test_id("row-next")).to_contain_text("expected")
    # The cooler: its temperature, the long name wraps.
    aq = _row(phone, "aq")
    expect(aq).to_contain_text("18.7 °C")
    name = aq.get_by_test_id("row-name")
    expect(name).to_have_text(LONG_NAME)
    assert name.bounding_box()["height"] > 30
    assert name.get_attribute("aria-label").startswith(LONG_NAME)

    _row(phone, "car").get_by_test_id("row-name").click()
    expect(phone).to_have_url(f"{server}/#/cars/car")
    assert phone.errors == []


def test_the_summer_house_with_four_batteries_has_one_battery_row(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    _open(phone, server, controllable=SUMMER, status=_status(batteries=4), house=_house(summer=True),
          vehicles=[], chargers=[])
    phone.wait_for_timeout(300)
    _shot(phone, "home-summer-phone.png")
    rows = phone.get_by_test_id("picture-row")
    assert [rows.nth(i).get_attribute("data-row") for i in range(rows.count())] == ["price", "house", "batteries"]
    bat = _row(phone, "batteries")
    expect(bat.get_by_test_id("row-name")).to_have_text("Batteries")
    # Several: the name leads to the batteries page.
    expect(bat.get_by_test_id("row-name")).to_have_attribute("href", "#/batteries")
    expect(bat.get_by_test_id("row-next")).to_contain_text("charges")
    expect(_row(phone, "house").get_by_test_id("house-key-left")).to_have_text("Solar left over")
    _fits(phone)
    assert phone.errors == []


def test_the_batteries_line_has_a_value_for_the_charge_and_for_a_long_discharge(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    house = _house(summer=True)
    # a charge in the morning, a sliver at noon, a discharge of several hours in the evening
    for q, row in enumerate(house["segments"][0]["rows"]):
        row["battery_kw"] = 1.7 if 8 <= q < 20 else 0.08 if 40 <= q < 42 else -0.88 if 64 <= q < 88 else 0.0
    _open(phone, server, controllable=SUMMER, status=_status(batteries=4), house=house, vehicles=[], chargers=[])
    phone.wait_for_timeout(300)
    _shot(phone, "home-battery-values-phone.png")
    bat = _row(phone, "batteries")
    above = bat.locator("[data-testid=row-label][data-side=above]")
    below = bat.locator("[data-testid=row-label][data-side=below]")
    expect(above).to_have_count(1)
    expect(below).to_have_count(1)
    assert above.text_content() == "1.7 kW"
    assert below.text_content() == "880 W"
    # Above the line and below it, inside the chart, and the sliver has none.
    chart = bat.locator("svg").bounding_box()
    a, b = above.bounding_box(), below.bounding_box()
    assert a["y"] < b["y"]
    for box in (a, b):
        assert box["x"] >= chart["x"] - 1 and box["x"] + box["width"] <= chart["x"] + chart["width"] + 1
    assert phone.errors == []


def _layout(page) -> list:
    return page.evaluate("""() => [document.documentElement.scrollHeight,
      ...[...document.querySelectorAll('.home section, [data-testid=picture-row], .home .who')]
        .map(el => { const r = el.getBoundingClientRect(); return [r.x, r.y + scrollY, r.width, r.height].map(Math.round) })]""")


def _pointer(page, kind: str, x: float, y: float, pointer: str = "touch") -> None:
    page.evaluate("""([kind, x, y, pointer]) => {
      const el = document.elementFromPoint(x, y)
      el.dispatchEvent(new PointerEvent(kind, {clientX: x, clientY: y, pointerType: pointer, bubbles: true, isPrimary: true}))
    }""", [kind, x, y, pointer])


def test_dragging_a_finger_shows_the_values_at_the_line_and_nothing_moves(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    _open(phone, server)
    phone.wait_for_timeout(300)
    picture = phone.get_by_test_id("day-picture")
    assert picture.evaluate("el => getComputedStyle(el).touchAction") == "pan-y"   # the page still scrolls
    _row(phone, "price").evaluate("el => el.scrollIntoView({block: 'start'})")
    phone.wait_for_timeout(100)
    before = _layout(phone)
    chart = _row(phone, "price").locator(".chart").bounding_box()
    y = chart["y"] + chart["height"] / 2
    _pointer(phone, "pointerdown", chart["x"] + 5, y)
    # Into the car's charging block (quarters 24..36 of 96).
    x = chart["x"] + chart["width"] * 30 / 96
    _pointer(phone, "pointermove", x, y)
    moment = phone.get_by_test_id("moment")
    expect(moment).to_be_visible()
    expect(moment).to_have_text(re.compile(r"\d\d:\d\d"))
    expect(_row(phone, "car").get_by_test_id("pill")).to_contain_text("charges 11 kW")
    expect(_row(phone, "price").get_by_test_id("pill")).to_contain_text("ct")
    expect(_row(phone, "house").get_by_test_id("pill")).to_contain_text("uses")
    expect(_row(phone, "car2").get_by_test_id("pill")).to_have_text("away")
    _pointer(phone, "pointermove", chart["x"] + chart["width"] * 0.9, y)
    expect(_row(phone, "car").get_by_test_id("pill")).to_have_text("rests · 40 %")
    _pointer(phone, "pointermove", x, y)
    _pointer(phone, "pointerup", x, y)
    phone.wait_for_timeout(100)
    assert _layout(phone) == before
    expect(moment).to_be_visible()                          # a finger's values stay …
    _shot(phone, "home-drag-phone.png")
    for pill in phone.get_by_test_id("pill").all():         # every value inside the phone
        box = pill.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= PHONE["width"], pill.text_content()
    phone.get_by_role("heading", name="Savings").dispatch_event("pointerdown")
    expect(moment).to_have_count(0)                         # … until a tap elsewhere
    assert _layout(phone) == before
    assert phone.errors == []


def test_the_mouse_and_the_keys_show_the_values_too(server, open_page) -> None:  # noqa: F811
    expect = sync_api.expect
    page = open_page(viewport={"width": 1200, "height": 900})
    _open(page, server)
    page.wait_for_timeout(300)
    before = _layout(page)
    chart = _row(page, "batteries").locator(".chart").bounding_box()
    page.mouse.move(chart["x"] + 10, chart["y"] + chart["height"] / 2)
    expect(_row(page, "batteries").get_by_test_id("pill")).to_contain_text("gives 420 W · 62 %")
    _shot(page, "home-mouse-desktop.png")
    assert _layout(page) == before
    page.mouse.move(chart["x"] + 10, 5)                     # out of the picture: the values go
    expect(page.get_by_test_id("moment")).to_have_count(0)
    page.get_by_test_id("moment-range").focus()
    page.keyboard.press("ArrowRight")
    expect(page.get_by_test_id("moment")).to_be_visible()
    assert _layout(page) == before
    assert page.errors == []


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


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_away_car_line_shows_dashes(server, phone, scheme) -> None:  # noqa: F811
    """The line of a car that is away has visible gaps on the rendered pixels, not only a dashed style."""
    phone.emulate_media(color_scheme=scheme)
    _open(phone, server)
    phone.wait_for_timeout(300)
    svg = _row(phone, "car2").locator(".chart svg")
    line = _row(phone, "car2").get_by_test_id("row-away")
    svg.evaluate("el => el.scrollIntoView({block: 'center'})")   # clear of the bar at the bottom
    phone.wait_for_timeout(100)
    y = round(float(line.get_attribute("y1")) * 2)
    rows = _pixel_rows(phone.screenshot(clip=svg.bounding_box()))
    width = len(rows[y])
    row = rows[y][:width * 40 // 100]                       # before the expected block (quarters 60..72)
    bg = rows[1][2]
    far = lambda p: sum(abs(p[i] - bg[i]) for i in range(3)) > 40  # noqa: E731
    marks = [far(p) for p in row]
    switches = sum(1 for a, b in zip(marks, marks[1:]) if a != b)
    assert any(marks) and not all(marks), "the line is solid or missing"
    assert switches >= 4, f"expected several dashes, found {switches} changes"
    _shot(phone, f"home-phone-{scheme}.png")


def test_a_car_that_will_miss_its_goal_says_so_on_its_row(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    short = [{**VEHICLES[0], "goal": {**VEHICLES[0]["goal"], "expected_soc_pct": 72.0}}, VEHICLES[1]]
    _open(phone, server, vehicles=short)
    car = _row(phone, "car")
    expect(car.get_by_test_id("row-warning")).to_contain_text("will miss its goal: 72 %")
    assert "will miss its goal" in car.get_by_test_id("row-name").get_attribute("aria-label")
    expect(phone.get_by_test_id("strip")).to_contain_text("Family car will miss its goal: 72 %", timeout=20_000)
    # One percent short is not a miss yet.
    close = [{**VEHICLES[0], "goal": {**VEHICLES[0]["goal"], "expected_soc_pct": 79.5}}, VEHICLES[1]]
    phone.unroute("**/api/vehicles")
    phone.route("**/api/vehicles", lambda route: route.fulfill(json=close))
    phone.reload()
    expect(_row(phone, "car")).to_be_visible()
    expect(phone.get_by_test_id("row-warning")).to_have_count(0)
    assert phone.errors == []


def test_a_guest_car_has_its_own_row_while_plugged_in(server, phone) -> None:  # noqa: F811
    chargers = [{**CHARGERS[0], "plugged": True, "power_w": 3700.0,
                 "session": {"vehicle_id": None, "guest": True, "since": NOW.isoformat()}}]
    status = _status()
    next(d for d in status["devices"] if d["device_id"] == "cp")["power_w"] = 3700.0
    _open(phone, server, chargers=chargers, status=status)
    guest = _row(phone, "guest")
    sync_api.expect(guest).to_contain_text("Guest")
    sync_api.expect(guest.get_by_test_id("row-power")).to_have_text("3.7 kW")
    assert phone.errors == []


def _power_charges(thresholds: list[float] = (), peak: float | None = None, minimum: float = 0.0) -> dict:
    """The status with power charges: *thresholds* (kW) and a month's peak so far."""
    status = _status()
    status["power_charges"] = {
        "interval_start": NOW.isoformat(), "interval_import_kwh": 0.5, "interval_average_kw": 2.0,
        "month": NOW.strftime("%Y-%m"), "month_peak_kw": peak or 0.0, "month_peak_at": None, "free_kw": 3.0,
        "thresholds": [{"threshold_kw": th, "excess_per_kwh": 0.11} for th in thresholds],
        "peaks": [] if peak is None else [{"price_per_kw_month": 4.2, "minimum_kw": minimum}],
        "allowed_import_w": 3000, "planned_import_kw": 2.0, "curtailed": {},
    }
    return status


def _bottom(page, testid: str) -> float:
    box = page.get_by_test_id(testid).bounding_box()
    return box["y"] + box["height"]


def test_a_fixed_price_has_no_price_row(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    _open(phone, server, house=_house([0.30] * 96, variable=False))
    expect(_row(phone, "price")).to_have_count(0)
    expect(phone.get_by_test_id("price-chart")).to_have_count(0)
    expect(phone.get_by_test_id("picture-row")).to_have_count(5)
    # Without a power charge the house stays as it was: without cars, solar at the bottom, no line.
    expect(phone.get_by_test_id("house-sub")).to_have_text("expected, without cars")
    expect(phone.get_by_test_id("house-line")).to_have_count(0)
    expect(phone.get_by_test_id("house-key-line")).to_have_count(0)
    assert abs(_bottom(phone, "house-solar") - _bottom(phone, "house-chart")) < 4
    _fits(phone)
    _shot(phone, "home-fixed-phone.png")
    assert phone.errors == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_grid_limit_is_a_dashed_line_and_what_goes_above_it_is_red(server, phone, scheme) -> None:  # noqa: F811
    expect = sync_api.expect
    phone.emulate_media(color_scheme=scheme)
    _open(phone, server, status=_power_charges([3.0]), house=_house([0.30] * 96, variable=False, meter=True))
    expect(_row(phone, "price")).to_have_count(0)
    expect(phone.get_by_test_id("power-charges")).to_have_count(0)       # no panel of its own
    expect(phone.get_by_test_id("house-chart")).to_have_count(1)         # no second chart
    house = _row(phone, "house")
    expect(phone.get_by_test_id("house-sub")).to_have_text("everything, with cars")
    expect(phone.get_by_test_id("house-key-line")).to_have_text("Grid limit 3 kW")
    expect(phone.get_by_test_id("house-key-above")).to_have_text("Above the limit")
    expect(phone.get_by_test_id("house-line")).to_have_count(1)
    expect(phone.get_by_test_id("house-above")).to_have_count(1)
    expect(house).not_to_contain_text("€")                                # no price of the charge
    # The grid at the bottom, solar above it.
    assert abs(_bottom(phone, "house-grid") - _bottom(phone, "house-chart")) < 4
    assert _bottom(phone, "house-solar") < _bottom(phone, "house-chart") - 4
    _fits(phone)
    _shot(phone, f"home-threshold-phone-{scheme}.png")
    # Dragging over the car's charging: what is used, from where, and how much above the limit.
    chart = house.locator(".chart").bounding_box()
    y = chart["y"] + chart["height"] / 2
    x = chart["x"] + chart["width"] * 42 / 96
    _pointer(phone, "pointerdown", x, y)
    _pointer(phone, "pointermove", x, y)
    pill = house.get_by_test_id("pill")
    expect(pill).to_contain_text("uses 4.5 kW")
    expect(pill).to_contain_text("grid 4.5 kW")
    expect(pill).to_contain_text("1.5 kW above limit")
    box = pill.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= PHONE["width"]
    _shot(phone, f"home-threshold-drag-phone-{scheme}.png")
    assert phone.errors == []


def test_a_grid_limit_that_is_never_reached_has_no_red(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    # Both kinds at once: the lower line (the 6 kW threshold, below the 7 kW minimum peak).
    _open(phone, server, status=_power_charges([6.0], peak=2.0, minimum=7.0),
          house=_house([0.30] * 96, variable=False, meter=True))
    expect(phone.get_by_test_id("house-key-line")).to_have_text("Grid limit 6 kW")
    expect(phone.get_by_test_id("house-line")).to_have_count(1)
    expect(phone.get_by_test_id("house-key-above")).to_have_count(0)
    expect(phone.get_by_test_id("house-above")).to_have_count(0)
    assert phone.errors == []


def test_the_months_peak_is_the_line_and_a_new_peak_is_red(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    # Both kinds at once: the month's peak (4.1 kW) is below the 5 kW threshold.
    _open(phone, server, status=_power_charges([5.0], peak=4.1, minimum=2.5),
          house=_house([0.30] * 96, variable=False, meter=True))
    expect(phone.get_by_test_id("house-key-line")).to_have_text("Grid peak 4.1 kW")
    expect(phone.get_by_test_id("house-key-above")).to_have_text("New peak")
    _fits(phone)
    _shot(phone, "home-peak-phone.png")
    assert phone.errors == []


def test_a_power_charge_with_a_changing_price_keeps_the_price_row(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    _open(phone, server, status=_power_charges([3.0]), house=_house(meter=True))
    expect(phone.get_by_test_id("price-chart")).to_be_visible()
    expect(phone.get_by_test_id("price-cheap").first).to_be_visible()
    expect(phone.get_by_test_id("house-sub")).to_have_text("everything, with cars")
    expect(phone.get_by_test_id("house-key-line")).to_have_text("Grid limit 3 kW")
    expect(phone.get_by_test_id("picture-row")).to_have_count(6)
    _fits(phone)
    assert phone.errors == []


@pytest.mark.parametrize("prices", [
    [0.2] * 40 + [-0.05] * 8 + [0.25] * 48,
    [-0.02] * 40 + [-0.08] * 8 + [-0.04] * 48,  # every price below zero: the scale still reaches 0
], ids=["some", "all"])
def test_a_negative_price_has_a_zero_line(server, phone, prices) -> None:  # noqa: F811
    _open(phone, server, house=_house(prices))
    zero = phone.locator("[data-testid=price-chart] .grid.zero")
    sync_api.expect(zero).to_have_count(1)
    y = float(zero.get_attribute("y1"))
    assert 0 <= y <= float(phone.get_by_test_id("price-chart").get_attribute("height"))
    _fits(phone)


def test_a_house_without_solar_and_battery_shows_no_empty_parts(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    devices = [_device("grid", "Grid meter", "meter", "metering", power_w=600.0),
               _device("hp", "Heat pump", "consumer", "heating_cooling", power_w=600.0)]
    _open(phone, server, controllable=[], status=_status(devices), vehicles=[], chargers=[],
          house=_house(battery=False, solar=False))
    rows = phone.get_by_test_id("picture-row")
    assert [rows.nth(i).get_attribute("data-row") for i in range(rows.count())] == ["price", "house"]
    house = _row(phone, "house")
    expect(house.get_by_test_id("house-key-solar")).to_have_count(0)
    expect(house.get_by_test_id("house-key-battery")).to_have_count(0)
    expect(house.get_by_test_id("house-key-grid")).to_have_text("Grid 100 %")
    assert phone.errors == []


def test_home_follows_the_baseline_chosen_on_savings(server, phone) -> None:  # noqa: F811
    """A profile stored by the Savings picker sets figure, share, curve and name on Home, with no picker there."""
    expect = sync_api.expect
    second = {**PROFILES["profiles"][0], "id": 2, "name": "No PV or battery", "key": "c"}
    profiles = {"default": 1, "profiles": [*PROFILES["profiles"], second]}
    phone.add_init_script("localStorage.setItem('nornwatt.savingsProfile', '2')")
    asked: list[str] = []

    def saving(route) -> None:
        asked.append(route.request.url)
        route.fulfill(json=_saving(saved=30.0, cost=100.0) if "profile=2" in route.request.url else _saving())

    _open(phone, server)
    phone.unroute("**/api/savings/profiles")
    phone.unroute("**/api/savings?days=30*")
    phone.route("**/api/savings/profiles", lambda route: route.fulfill(json=profiles))
    phone.route("**/api/savings?days=30*", saving)
    phone.reload()
    expect(phone.get_by_test_id("saving-baseline")).to_have_text("Compared with: No PV or battery")
    expect(phone.get_by_test_id("saving-amount")).to_have_text("30.00 €")
    expect(phone.get_by_test_id("saving-sentence")).to_contain_text("30.0 % of your electricity cost")
    expect(phone.get_by_test_id("saving-curve")).to_be_visible()
    expect(phone.get_by_test_id("profile-selector")).to_have_count(0)
    assert any("profile=2" in url for url in asked)
    assert phone.errors == []


def test_savings_not_measured_or_for_fewer_days(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    _open(phone, server, saving=_saving(saved=None, cost=None, state="not_measured"))
    expect(phone.get_by_test_id("saving-amount")).to_have_text("Not measured yet")
    expect(phone.get_by_test_id("saving-curve")).to_have_count(0)
    expect(phone.get_by_test_id("saving-curve-end")).to_have_count(0)
    expect(phone.get_by_test_id("saving-sentence")).to_have_count(0)
    phone.unroute("**/api/savings?days=30*")
    since = (NOW - timedelta(days=10)).isoformat()
    phone.route("**/api/savings?days=30*", lambda route: route.fulfill(json=_saving(saved=-1.2, cost=30.0, since=since)))
    phone.reload()
    # A loss: the word "lost" says it, the figure and the share carry no minus.
    expect(phone.get_by_test_id("saving-amount")).to_have_text("1.20 €")
    expect(phone.get_by_test_id("saving-sentence")).to_contain_text("lost since ")
    expect(phone.get_by_test_id("saving-sentence")).to_contain_text(", 4.0 % of your electricity cost")
    assert "−" not in phone.get_by_test_id("saving-sentence").inner_text()
    assert phone.errors == []


def test_many_resting_devices_fold_together(server, phone) -> None:  # noqa: F811
    expect = sync_api.expect
    resting = [{**COOLER, "device_id": f"r{i}", "label": f"Resting {i}", "power_w": 0.0,
                "plan": {**COOLER["plan"], "steps": _steps({}, idle="standby")}} for i in range(6)]
    _open(phone, server, controllable=[*WINTER, *resting])
    fold = phone.get_by_test_id("picture-fold")
    expect(fold).to_contain_text("6 more, resting")
    expect(phone.get_by_test_id("picture-row")).to_have_count(6)
    fold.click()
    expect(phone.get_by_test_id("picture-row")).to_have_count(12)
    assert phone.errors == []


def test_overlapping_timeline_requests_do_not_leave_the_price_row_empty(server, phone) -> None:  # noqa: F811
    """Timeline requests that overlap (the plan changes while one is out) and
    answer in turn with a timeline and with nothing: the price stays."""
    expect = sync_api.expect
    _stream(phone, {"status": _status()}, delay_ms=1000)
    house = _house()
    empty = {**house, "segments": []}
    pending: list = []
    phone.route("**/api/controllable", lambda route: route.fulfill(json={"devices": WINTER, "step_minutes": 15}))
    phone.route("**/api/status", lambda route: route.fulfill(json=_status()))
    phone.route("**/api/timeline/house*", lambda route: pending.append(route))
    phone.route("**/api/vehicles", lambda route: route.fulfill(json=VEHICLES))
    phone.route("**/api/chargers", lambda route: route.fulfill(json=CHARGERS))
    phone.route("**/api/savings/profiles", lambda route: route.fulfill(json=PROFILES))
    phone.route("**/api/savings?days=30*", lambda route: route.fulfill(json=_saving()))
    phone.goto(f"{server}/#/")
    phone.wait_for_timeout(1500)
    for i, route in enumerate(list(pending)):
        route.fulfill(json=house if i == 0 else empty)
    expect(phone.get_by_test_id("price-cheap").first).to_be_visible(timeout=10_000)
    phone.wait_for_timeout(1000)
    expect(phone.get_by_test_id("price-cheap").first).to_be_visible()
    assert phone.errors == []


def _routes_but_house(page) -> None:
    page.route("**/api/controllable", lambda route: route.fulfill(json={"devices": WINTER, "step_minutes": 15}))
    page.route("**/api/status", lambda route: route.fulfill(json=_status()))
    page.route("**/api/vehicles", lambda route: route.fulfill(json=VEHICLES))
    page.route("**/api/chargers", lambda route: route.fulfill(json=CHARGERS))
    page.route("**/api/savings/profiles", lambda route: route.fulfill(json=PROFILES))
    page.route("**/api/savings?days=30*", lambda route: route.fulfill(json=_saving()))


def test_a_failed_timeline_request_is_asked_again_soon(server, phone) -> None:  # noqa: F811
    """The first timeline request fails: the price row says it waits, and the
    picture comes a moment later, not only on the next poll."""
    expect = sync_api.expect
    _routes_but_house(phone)
    asked: list[int] = []

    def house(route) -> None:
        asked.append(1)
        if len(asked) == 1:
            route.fulfill(status=500, json={"detail": "boom"})
        else:
            route.fulfill(json=_house())
    phone.route("**/api/timeline/house*", house)
    phone.goto(f"{server}/#/")
    expect(phone.get_by_test_id("picture-loading")).to_have_text("Waiting for the plan…")
    expect(phone.get_by_test_id("house-chart")).to_be_visible(timeout=2500)
    expect(phone.get_by_test_id("picture-loading")).to_have_count(0)
    assert len(asked) == 2


def test_a_timeline_request_that_never_answers_does_not_block_the_next(server, phone) -> None:  # noqa: F811
    """The first timeline request never answers: it is given up after a while
    and asked again, and the picture comes."""
    expect = sync_api.expect
    phone.clock.install()
    _routes_but_house(phone)
    hung: list = []

    def house(route) -> None:
        if not hung:
            hung.append(route)  # never answered
        else:
            route.fulfill(json=_house())
    phone.route("**/api/timeline/house*", house)
    phone.goto(f"{server}/#/")
    expect(phone.get_by_test_id("picture-loading")).to_have_text("Waiting for the plan…")
    phone.clock.run_for(12_000)
    expect(phone.get_by_test_id("house-chart")).to_be_visible(timeout=2000)
