"""Browser tests: the Savings tab — the timeline, the figures, the groups
and the days, and switching the timeline's ranges.

Serves the real frontend with a mocked ``/api/savings`` and
``/api/savings/timeline`` in Chromium.  Guards also against a slow range
switch (Plotly.react with changed date-axis tick settings took 4–15 s even
for a few points; a translated label per point of the chart, 1–3 s).

Needs the built frontend and Playwright 1.65.3 (pinned in pyproject.toml) with
its Chromium build 1255; ``pytest tests/e2e`` stops with one clear error
without them, ``--slow`` alone (CI) skips the browser tests.  Locally::

    (cd frontend && npm ci && npm run build)
    uv run --with playwright==1.65.3 playwright install chromium   # once
    uv run --with playwright pytest tests/e2e -v

A newer Playwright is a deliberate change of the pin plus one browser install.
"""

from __future__ import annotations

import functools
import http.server
import json
import statistics
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from nornwatt.core.appearance import appearance_state, palette_payload
from nornwatt.core.savings import window_start
from nornwatt.core.savings.profiles import (
    NEEDS_PV,
    NEEDS_PV_REASON,
    Site,
    level_figures,
    options_json,
)

sync_api = pytest.importorskip("playwright.sync_api")

# Where `npm run build` puts the UI (frontend/vite.config.ts).
FRONTEND = Path(__file__).resolve().parents[2] / "src" / "nornwatt" / "frontend"
RANGES = ["Today", "3 d", "7 d", "30 d", "90 d", "1 y"]
DAYS = {"Today": 1, "3 d": 3, "7 d": 7, "30 d": 30, "90 d": 90, "1 y": 365}
# A switch takes 0.1–0.3 s.  The typical switch (the median) must stay below
# MAX_MEDIAN_S; a single one may meet a busy machine, but not exceed MAX_SWITCH_S.
MAX_MEDIAN_S = 2.0
MAX_SWITCH_S = 5.0


GROUPS = [
    {"id": "batteries", "kind": "batteries", "label": "Batteries", "wear": True,
     "baseline": [{"device_id": "bat", "label": "Home battery",
                   "text": "stores the PV surplus and covers the load at the grid connection"}]},
    {"id": "cp", "kind": "car", "label": "Family car",
     "baseline": [{"device_id": "cp", "label": "Wallbox",
                   "text": "charges at once when the car is plugged in, up to the planned level"}]},
    {"id": "aq", "kind": "device", "label": "Aquarium", "unit": "°C",
     "bottom_threshold": 18.0, "top_threshold": 20.5},
]


def _profiles() -> dict:
    """A /api/savings/profiles response: user profile 1 and two built-ins."""
    dev = lambda did, kind, label, setting, text: {
        "device_id": did, "kind": kind, "label": label, "setting": setting, "added": False, "text": text}
    first = (_now() - timedelta(days=200)).isoformat()
    new = (_now() - timedelta(hours=30)).isoformat()
    profile = lambda pid, name, kind, key, entity, since, devices: {
        "id": pid, "name": name, "kind": kind, "key": key, "entity_id": entity, "entities": [],
        "created_at": since, "since": since, "pending": False, "devices": devices, "settings": {}}
    return {
        "default": 1, "max_user_profiles": 5,
        "profiles": [
            profile(1, "Without Nornwatt", "user", None, "savings", first, [
                dev("pv", "pv", "Roof", "present", "produces as measured"),
                dev("bat", "battery", "Home battery", "present",
                    "stores the PV surplus and covers the load at the grid connection"),
                dev("cp", "charger", "Wallbox", "plug_in",
                    "charges at once when the car is plugged in, up to the planned level")]),
            profile(3, "No PV/battery, cars charge at plug-in", "builtin", "without_pv_and_battery",
                    "savings_without_pv_and_battery", new, [
                dev("pv", "pv", "Roof", "absent", "not there: no production, no feed-in"),
                dev("bat", "battery", "Home battery", "absent", "not there: no storage, no wear"),
                dev("cp", "charger", "Wallbox", "plug_in",
                    "charges at once when the car is plugged in, up to the planned level")]),
            profile(4, "PV only, cars charge at plug-in", "builtin", "pv_only", "savings_pv_only", new, []),
        ],
        "devices": [
            {"device_id": did, "kind": kind, "label": label, "fields": options_json(kind),
             "default": default,
             **({"needs_pv": {"choices": sorted(NEEDS_PV), "reason": NEEDS_PV_REASON}}
                if kind == "charger" else {})}
            for did, kind, label, default in (
                ("pv", "pv", "Roof", {"mode": "present"}),
                ("bat", "battery", "Home battery", {"mode": "present"}),
                ("cp", "charger", "Wallbox", {"baseline": "plug_in"}))],
    }


def _now() -> datetime:
    now = datetime.now().astimezone().replace(second=0, microsecond=0)
    return now - timedelta(minutes=now.minute % 15)


def _figure(days: int, saved: float, by_group: dict) -> dict:
    since = (_now() - timedelta(hours=2)).isoformat()
    return {"days": days, "start": _now().isoformat(), "saved": saved, "open": 0.77,
            "open_by_kind": {"batteries": 0.5, "car": 0.3, "device": -0.03},
            "held_by_group": {"batteries": {"kind": "batteries", "open": 0.5, "kwh": 2.0, "cost": 0.5,
                                            "since": since},
                              "cp": {"kind": "car", "open": 0.3, "kwh": 1.5, "cost": 0.3, "since": since},
                              "aq": {"kind": "device", "open": -0.03, "kwh": -0.6, "cost": -0.03,
                                     "delta": 0.8, "since": since}},
            "by_group": by_group}


# Today within 10 cents of zero, 3 days behind (mostly from the car), 7 days ahead.
FIGURES = [
    _figure(1, 0.04, {"batteries": 0.10, "cp": -0.06}),
    _figure(3, -1.30, {"batteries": 0.40, "cp": -1.60, "aq": -0.10}),
    _figure(7, 3.20, {"batteries": 2.50, "cp": 0.60, "aq": 0.10}),
]


def _window(days: int) -> dict:
    """The saved figure of *days* (what /api/savings gives as ``window``):
    the 7-day figure, scaled, so each range has figures of its own."""
    week = FIGURES[2]
    return _figure(days, round(week["saved"] * days / 7, 4),
                   {k: round(v * days / 7, 4) for k, v in week["by_group"].items()})


GROUP_IDS = ("batteries", "cp", "aq")


def _savings(hours: float = 168, n_slots: int = 0) -> dict:
    """A /api/savings response: the figures, the groups and the days, and
    *n_slots* recent 15-minute slots for a window of up to 3 days (*hours*)."""
    now = _now()
    slots = []
    for i in range(n_slots):
        start = now - timedelta(minutes=15 * (n_slots - i))
        slots.append({
            "slot_start": start.isoformat(), "hours": 0.25,
            "real_cost": 0.10, "uncontrolled_cost": 0.10 + 0.02 * ((i % 5) - 2),
            "saving": 0.02 * ((i % 5) - 2), "real_bill": 0.10, "uncontrolled_bill": 0.10,
            "ev_saving": 0.0, "real_battery_kwh": -0.1 if i % 2 else 0.0,
            "uncontrolled_battery_kwh": -0.2, "real_ev_kwh": 2.5 if i % 7 == 0 else 0.0,
            "uncontrolled_ev_kwh": 0.0, "real_stored_kwh": 3.0 - 0.01 * i,
            "uncontrolled_stored_kwh": max(1.0, 3.0 - 0.05 * i), "import_price": 0.45,
            "stored_detail": {"real": {"bat": 3.0}, "uncontrolled": {"bat": 2.0}},
            "components": {"batteries": 0.01, "cp": 0.0, "aq": 0.001},
            "detail": {
                "evs": {"cp": {"real_kwh": 2.5 if i % 7 == 0 else 0.0, "unc_kwh": 0.0}},
                "devices": {"aq": {"real_kwh": 0.04 if i % 3 == 0 else 0.0,
                                   "unc_kwh": 0.04 if i % 4 == 0 else 0.0,
                                   "real_value": 19.0 + 0.01 * (i % 50),
                                   "unc_value": 19.2 + 0.01 * (i % 40)}},
            },
        })
    # No slot: nothing measured yet; one slot: still measuring.  Every figure then
    # says so (the server sends no saved amount).
    figures = FIGURES
    window = _window(round(hours / 24))
    if n_slots <= 1:
        state = "not_measured" if n_slots == 0 else "measuring"
        first = now.isoformat() if n_slots else None
        states = {g: state for g in GROUP_IDS}
        figures = [{**f, "saved": None, "state": state, "since": first, "group_states": states}
                   for f in FIGURES]
        window = {**window, "saved": None, "state": state, "since": first, "group_states": states}
    totals = {"real": 3.2, "uncontrolled_cost": 10.0, "real_cost": 6.8, "real_wear": 0.05,
              "uncontrolled_wear": 0.03, "hours": 168, "components": FIGURES[2]["by_group"]}
    day = lambda d: (now + timedelta(days=d)).date().isoformat()
    return {
        "bucket": "day", "totals": totals, "buckets": [], "all_time": totals,
        "figures": figures,
        "window": window,
        # Yesterday is over, today is half realized and half planned, tomorrow is planned.
        "days": [
            {"date": day(-1), "realized": 0.31, "planned": None, "day_ahead": 0.40,
             "saved": 0.31, "open": 0.20,
             "components": {"batteries": {"realized": 0.21, "planned": None, "day_ahead": 0.33,
                                          "saved": 0.21, "open": 0.20}}},
            {"date": day(0), "realized": 0.12, "planned": 0.25, "day_ahead": 0.30,
             "saved": 0.12, "open": 0.77,
             "components": {"batteries": {"realized": 0.08, "planned": 0.19, "day_ahead": 0.24,
                                          "saved": 0.08, "open": 0.50},
                            "aq": {"realized": 0.0, "planned": 0.0, "day_ahead": 0.0,
                                   "saved": 0.0, "open": -0.03}}},
            {"date": day(1), "realized": None, "planned": 0.55, "day_ahead": None,
             "saved": None, "open": None, "components": {}},
        ],
        "planned": {"created_at": now.isoformat(), "total": 0.80, "stored_at_end": 0.10,
                    "days": [{"date": day(0), "planned": 0.25, "components": {}},
                             {"date": day(1), "planned": 0.55, "components": {}}]},
        "slots": slots if hours <= 72 else None,
        "groups": GROUPS,
    }


def _timeline(days: int, n_slots: int) -> dict:
    """A /api/savings/timeline response: *n_slots* recent 15-minute steps
    (no more than the window holds) and a day of the plan's prices."""
    now = _now()
    n = max(1, min(n_slots, days * 96))
    t = [(now - timedelta(minutes=15 * (n - 1 - i))).isoformat() for i in range(n)]
    saved = [0.02 * i - 0.5 + 0.3 * ((i % 9) - 4) / 4 for i in range(n)]
    plan_t = [(now + timedelta(minutes=15 * (i + 1))).isoformat() for i in range(96)]
    since = (now - timedelta(hours=2)).isoformat()
    series = lambda sid, label, base, unit=None: {
        "id": sid, "label": label, "unit": unit,
        "open": [round(0.25 * base + 0.002 * (i % 30), 4) for i in range(n)],
        "kwh": [base + 0.01 * (i % 30) for i in range(n)],
        "cost": [round(0.25 * base, 4)] * n, "since": [since] * n,
        **({"delta": [0.8] * n} if unit else {}),
    }
    lane = lambda kind, items: {"kind": kind, "series": items,
                                "open": [round(sum(x["open"][i] for x in items), 4) for i in range(n)]}
    return {
        "groups": GROUPS, "t": t, "saved": saved, "price": [0.30 + 0.05 * (i % 4) for i in range(n)],
        "plan": {"t": plan_t, "price": [0.28] * 96},
        "lanes": [
            lane("batteries", [series("batteries", "Batteries", 2.0)]),
            lane("car", [series("cp", "Family car", 1.5), series("cp2", "Runabout", -0.4)]),
            lane("device", [series("aq", "Aquarium", -0.6, "°C")]),
        ],
        "figures": FIGURES,
    }


LEVEL_SITE = Site(pv="pv", batteries=["bat"], chargers={"cp": 1.4})
LEVEL_SAVING = {
    "without_pv_and_battery": lambda i: 0.30 + 0.10 * (i % 4),
    "pv_only": lambda i: 0.18 + 0.04 * (i % 4),
    "pv_battery": lambda i: 0.08 + 0.01 * (i % 3),
    # Some days the night timer does worse than plug-in: a step below zero.
    "pv_battery_cars_night": lambda i: 0.07 + (0.12 if (i // 96) % 3 == 1 else 0.0),
    "pv_battery_cars_pv_surplus": lambda i: 0.03 + 0.01 * (i % 2),
}


def _levels(days: int, n_slots: int) -> dict:
    """A /api/savings/levels response, made by the savings core itself from
    *n_slots* recent 15-minute slots of every built-in level."""
    now = _now().astimezone()
    n = max(1, n_slots)
    first = now - timedelta(minutes=15 * n)
    rows = {key: [{"slot_start": first + timedelta(minutes=15 * i), "saving": f(i),
                   "components": {}, "uncontrolled_cost": 1.0 + f(i), "real_cost": 1.0,
                   "held": {"bat": {"kind": "batteries", "open_eur": 0.05 * k}} if i == n - 1 else None}
                  for i in range(n)]
            for k, (key, f) in enumerate(LEVEL_SAVING.items())}
    since = dict.fromkeys(LEVEL_SAVING, first)
    out = level_figures(LEVEL_SITE, rows, since, window_start(days, now), 15, days > 7)
    return {**out, "now": now.isoformat(), "days": days}


STATUS_BATTERY = {"device_id": "bat", "label": "Home battery", "category": "battery", "purpose": "storage",
                  "power_w": 0.0, "soc_pct": 50.0, "available": True, "controls": []}


@pytest.fixture(scope="module")
def _servers():
    """The module's servers, one per number of slots, started when first asked for."""
    started: dict[int, tuple[http.server.ThreadingHTTPServer, list[str]]] = {}

    def get(n_slots: int) -> tuple[http.server.ThreadingHTTPServer, list[str]]:
        if n_slots not in started:
            started[n_slots] = _serve(n_slots)
        return started[n_slots]

    yield get
    for srv, _ in started.values():
        srv.shutdown()


@pytest.fixture
def server(request, _servers):
    if not (FRONTEND / "index.html").exists():
        pytest.skip("frontend not built (npm run build in frontend/)")
    srv, asked = _servers(request.param)
    asked.clear()   # what this test's pages asked for
    return _Url(f"http://127.0.0.1:{srv.server_address[1]}", asked)


def _serve(n_slots: int) -> tuple[http.server.ThreadingHTTPServer, list[str]]:
    asked: list[str] = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args) -> None:  # quiet
            pass

        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path.startswith("/api/"):
                body = b"{}"
                if url.path == "/api/savings":
                    days = int(parse_qs(url.query).get("days", ["7"])[0])
                    body = json.dumps(_savings(24 * days, n_slots)).encode()
                elif url.path == "/api/savings/timeline":
                    days = int(parse_qs(url.query).get("days", ["7"])[0])
                    profile = parse_qs(url.query).get("profile", ["1"])[0]
                    since = next(p["since"] for p in _profiles()["profiles"] if str(p["id"]) == profile)
                    body = json.dumps({**_timeline(days, n_slots), "since": since}).encode()
                elif url.path == "/api/savings/levels":
                    days = int(parse_qs(url.query).get("days", ["7"])[0])
                    asked.append(f"levels:{days}")
                    body = json.dumps(_levels(days, n_slots)).encode()
                elif url.path == "/api/status":
                    # The battery of the savings groups: the Batteries page
                    # shows its savings only for batteries it knows.
                    body = json.dumps({"devices": [STATUS_BATTERY], "setpoints": []}).encode()
                elif url.path == "/api/savings/profiles":
                    body = json.dumps(_profiles()).encode()
                elif url.path == "/api/appearance":
                    # The two cars of the Savings timeline, each with its own colour.
                    cars = [(i, "mobility", "vehicle", None) for i in ("cp", "cp2")]
                    body = json.dumps({**palette_payload(), "configured": appearance_state({}, cars)}).encode()
                if "profile" in parse_qs(url.query):
                    asked.extend(parse_qs(url.query)["profile"])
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
    return srv, asked


class _Url(str):
    """The server's address, with the profiles the pages asked for."""

    def __new__(cls, url: str, asked: list[str]):
        out = super().__new__(cls, url)
        out.profiles_asked = asked
        return out


# 3 slots: right after a (re)start — the case that was slowest live.
# 96 × 3 slots: three full days.
@pytest.mark.parametrize("server", [3, 288], indirect=True, ids=["fresh", "three_days"])
def test_switching_ranges_is_fast_and_draws_the_timeline(server, page) -> None:
    page.goto(f"{server}/#/savings")
    timeline = page.get_by_test_id("savings-timeline")
    timeline.locator(".main-svg").first.wait_for()

    took: list[tuple[str, float]] = []
    for label in RANGES + ["Today", "3 d"]:
        start = time.monotonic()
        timeline.locator(f'button.range-btn:text-is("{label}")').click()
        # Done when both charts show the range's data, not when the button is lit
        # and the chart before is still there.
        page.wait_for_function(
            """([label, days]) => {
                const t = document.querySelector('[data-testid="savings-timeline"]');
                const l = document.querySelector('[data-testid="savings-levels"]');
                return t.querySelector('button.range-btn.active')?.textContent.trim() === label
                    && t.dataset.days === days && l?.dataset.days === days
                    && t.querySelector('.js-plotly-plot .main-svg');
            }""",
            arg=[label, str(DAYS[label])],
            timeout=30_000,
        )
        took.append((label, time.monotonic() - start))

    times = ", ".join(f"{label} {s:.2f} s" for label, s in took)
    median = statistics.median(s for _, s in took)
    assert median < MAX_MEDIAN_S, f"a switch takes {median:.1f} s (median): {times}"
    slowest = max(took, key=lambda x: x[1])
    assert slowest[1] < MAX_SWITCH_S, f"switching to {slowest[0]} took {slowest[1]:.1f} s: {times}"

    # Two charts on the page: the timeline and what each level brought; the
    # groups' charts are on their pages.
    assert page.locator(".panel .js-plotly-plot").count() == 2
    assert page.errors == []


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_the_figures_and_the_lanes(server, page) -> None:
    """No sentence above the timeline, which comes first; today / 3 / 7 days
    next to the groups and the money held for later beside them, never in
    them; one lane per kind in € with its explanation, the price below; no
    stored-at-end text."""
    expect = sync_api.expect
    page.goto(f"{server}/#/savings")
    # The timeline shows the same: no sentence, no cause line, no held line.
    expect(page.get_by_test_id("savings-timeline")).to_be_visible()
    for gone in ("savings-sentence", "savings-cause"):
        expect(page.get_by_test_id(gone)).to_have_count(0)
    expect(page.get_by_test_id("savings-open")).to_contain_text("Held for later, not counted yet: +0.77 €")
    expect(page.get_by_test_id("savings-figure-1d")).to_contain_text("0.04 €")
    assert "about even" not in page.locator("body").inner_text()
    expect(page.get_by_test_id("savings-figure-3d")).to_contain_text("−1.30")
    expect(page.get_by_test_id("savings-figure-7d")).to_contain_text("+3.20")
    assert page.locator('[data-testid^="savings-held-"]').count() == 0

    timeline = page.get_by_test_id("savings-timeline")
    timeline.locator(".main-svg").first.wait_for()
    for kind, title in [("batteries", "Held for later: batteries"), ("car", "Held for later: cars"),
                        ("device", "Held for later: heating & cooling"), ("price", "Import price")]:
        expect(timeline.get_by_test_id(f"savings-lane-{kind}")).to_contain_text(title)
    lane = timeline.get_by_test_id("savings-lane-car")
    lane.get_by_test_id("info-hint").click()
    expect(page.get_by_text("Below zero: the house without Nornwatt paid first").first).to_be_visible()
    page.keyboard.press("Escape")
    # The money open in each lane at now is on the chart, in € (the saved
    # figure is the fourth); no kWh there, no forecast of the lanes or the line.
    expect(timeline.locator(".annotation-text", has_text="€")).to_have_count(4)
    expect(timeline.locator(".annotation-text", has_text="kWh")).to_have_count(0)
    names = page.evaluate("() => document.querySelector('.js-plotly-plot').data.map(t => t.name)")
    assert not any("plan" in n for n in names), names

    body = page.locator("body").inner_text()
    assert "pending" not in body.lower()
    assert "still stored" not in body.lower()
    assert page.locator('[data-testid="savings-stored-at-end"]').count() == 0
    assert page.errors == []


@pytest.mark.parametrize("server", [0, 1], indirect=True, ids=["not_measured", "measuring"])
def test_held_for_later_shows_no_amount_until_measured(server, page) -> None:
    """While nothing is measured (or only for a first moment) no Held for later
    cell and no Saved-card line shows an amount: a dash with its reason instead."""
    expect = sync_api.expect
    for size in ({"width": 1280, "height": 900}, {"width": 375, "height": 800}):
        page.set_viewport_size(size)
        page.goto(f"{server}/#/savings")
        expect(page.get_by_test_id("savings-breakdown")).to_be_visible()
        expect(page.get_by_test_id("savings-open")).to_have_count(0)
        for group in GROUP_IDS:
            values = page.get_by_test_id(f"savings-group-{group}").locator(".link-row-value")
            for i in range(2):
                expect(values.nth(i)).to_contain_text("—")
                expect(values.nth(i).get_by_test_id("info-hint")).to_have_count(1)
        # The table and the Saved card (not the charts' axes) show no amount at all.
        # The expert fold under the table holds no wear or held-energy line either.
        table = page.get_by_test_id("savings-breakdown")
        if table.get_by_test_id("details-toggle").count():
            table.get_by_test_id("details-toggle").first.click()
        for gone in ("savings-breakdown-wear", "savings-breakdown-held"):
            expect(table.get_by_test_id(gone)).to_have_count(0)
        cards = (table.inner_text()
                 + page.get_by_test_id("savings-summary").inner_text())
        assert "0.00 €" not in cards and "0,00 €" not in cards
        assert "Held for later, not counted yet" not in cards
    assert page.errors == []


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_groups_saved_and_held_for_later(server, page) -> None:
    """Where it comes from: saved, and the money held for later with its
    kWh, a device's own difference and since when, per group."""
    page.goto(f"{server}/#/savings")
    breakdown = page.get_by_test_id("savings-breakdown")
    breakdown.wait_for()
    batteries = breakdown.get_by_test_id("savings-group-batteries").inner_text()
    assert "+2.50" in batteries and "0.50" in batteries
    aquarium = breakdown.get_by_test_id("savings-group-aq").inner_text()
    assert "0.10 €" in aquarium and "about even" not in aquarium and "−0.03 €" in aquarium
    # The kWh, since when and the wear are behind Details.
    assert "2.00 kWh" not in batteries
    breakdown.get_by_test_id("details-toggle").click()
    batteries = breakdown.get_by_test_id("savings-details-batteries").inner_text()
    assert "2.00 kWh" in batteries and "since" in batteries
    assert "of which wear" in batteries and "0.02" in batteries
    aquarium = breakdown.get_by_test_id("savings-details-aq").inner_text()
    assert "0.60 kWh" in aquarium and "+0.8 °C" in aquarium
    assert "Expected" not in breakdown.inner_text()

    # No table per day: the timeline's bars show the days.
    assert page.get_by_test_id("savings-days").count() == 0
    assert page.errors == []


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_the_profile_compared_with_is_named_and_chosen(server, page) -> None:
    """The page names the comparison profile, what each device does in it
    and since when it has data; choosing another one in the header loads its
    figures, and the choice is kept in the browser."""
    page.goto(f"{server}/#/savings")
    panel = page.get_by_test_id("savings-profile")
    panel.wait_for()
    assert "Compared with: Without Nornwatt" in panel.inner_text()
    assert "at once when the car is plugged in" in page.get_by_test_id("savings-profile-device-cp").inner_text()
    page.get_by_test_id("profile-selector").locator("select").select_option("3")
    sync_api.expect(panel).to_contain_text("Compared with: No PV/battery")
    sync_api.expect(page.get_by_test_id("savings-profile-device-pv")).to_contain_text("not there")
    sync_api.expect(page.get_by_test_id("savings-no-data-before")).to_contain_text(
        "No data for this profile before")
    assert "3" in server.profiles_asked
    assert page.evaluate("localStorage.getItem('nornwatt.savingsProfile')") == "3"
    page.reload()
    sync_api.expect(page.get_by_test_id("savings-profile")).to_contain_text("No PV/battery")
    assert page.errors == []


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_profiles_are_made_on_their_settings_page(server, page) -> None:
    """Settings → Comparison profiles lists every profile (only your own can be
    deleted) and says before saving that a profile cannot be changed."""
    expect = sync_api.expect
    page.goto(f"{server}/#/savings")
    page.get_by_test_id("savings-profile-manage").click()
    page.wait_for_url("**/#/settings/comparison-profiles")
    editor = page.get_by_test_id("profile-editor")
    expect(editor.locator('[data-testid^="profile-row-"]')).to_have_count(3)
    expect(page.get_by_test_id("profile-delete-1")).to_be_visible()
    expect(page.get_by_test_id("profile-delete-3")).to_have_count(0)
    page.get_by_test_id("profile-new").click()
    expect(page.get_by_test_id("profile-form")).to_contain_text("cannot be changed once saved")
    page.get_by_test_id("profile-name").fill("No battery")
    expect(page.get_by_test_id("profile-entity")).to_have_value("no_battery")
    # Without PV, behaviours that need PV surplus are not offered.
    page.get_by_test_id("profile-form-pv").locator("select").first.select_option("absent")
    surplus = page.get_by_test_id("profile-form-cp").locator('option[value="pv_surplus"]')
    assert surplus.is_disabled()
    expect(surplus).to_contain_text("needs PV")
    # The fields of an option show only while it is chosen.
    battery = page.get_by_test_id("profile-form-bat")
    expect(battery).not_to_contain_text("Charges until")
    battery.locator("select").first.select_option("night_charge")
    expect(battery).to_contain_text("Charges until")
    expect(battery).to_contain_text("charges from the grid as fast as it can")
    assert page.errors == []


_X_RANGE = """() => {
    const g = document.querySelector('.js-plotly-plot');
    const a = g._fullLayout.xaxis;
    return [a.r2l(a.range[0]), a.r2l(a.range[1]), ...g._fullLayout.yaxis.range];
}"""


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_charts_zoom_and_pan_in_time_only(server, page) -> None:
    page.goto(f"{server}/#/savings")
    page.wait_for_selector(".js-plotly-plot .main-svg")
    box = page.locator(".js-plotly-plot").first.bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    full = page.evaluate(_X_RANGE)

    # A plain wheel scrolls the page and leaves the chart alone.
    page.mouse.move(cx, cy)
    page.mouse.wheel(0, 120)
    page.wait_for_timeout(200)
    assert page.evaluate(_X_RANGE) == full
    page.evaluate("window.scrollTo(0, 0)")

    # Ctrl + wheel (what a trackpad pinch sends) zooms in time, not in value.
    page.keyboard.down("Control")
    for _ in range(4):
        page.mouse.wheel(0, -100)
    page.keyboard.up("Control")
    page.wait_for_selector(".chart-reset")
    zoomed = page.evaluate(_X_RANGE)
    assert zoomed[1] - zoomed[0] < (full[1] - full[0]) * 0.6
    assert zoomed[2:] == full[2:]

    # Dragging moves in time and keeps the span, whatever the vertical movement.
    page.mouse.down()
    page.mouse.move(cx - 120, cy + 50, steps=5)
    page.mouse.up()
    page.wait_for_timeout(300)
    panned = page.evaluate(_X_RANGE)
    assert panned[0] > zoomed[0]
    assert panned[1] - panned[0] == pytest.approx(zoomed[1] - zoomed[0], rel=1e-6)
    assert panned[2:] == full[2:]

    # "Show all" brings the whole range back.
    page.click(".chart-reset")
    page.wait_for_function("!document.querySelector('.chart-reset')")
    assert page.evaluate(_X_RANGE)[:2] == pytest.approx(full[:2])
    assert page.errors == []


_SAVED_FITS = """() => {
    const g = document.querySelector('[data-testid="savings-timeline"] .js-plotly-plot');
    const ys = g.data.filter(t => (t.yaxis ?? 'y') === 'y').flatMap(t => t.y).filter(v => v != null);
    const [lo, hi] = g._fullLayout.yaxis.range;
    return {lo, hi, min: Math.min(...ys), max: Math.max(...ys)};
}"""


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_another_range_ends_the_zoom_and_scales_to_its_data(server, page) -> None:
    """A zoom belongs to the range it was made in: picking another range shows
    the whole new range, and the saved lane's scale fits its data."""
    page.goto(f"{server}/#/savings")
    timeline = page.get_by_test_id("savings-timeline")
    timeline.locator(".main-svg").first.wait_for()
    timeline.locator('button.range-btn:text-is("Today")').click()
    page.wait_for_function("document.querySelector('[data-testid=\"savings-timeline\"]').dataset.days === '1'")
    box = timeline.locator(".js-plotly-plot").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.keyboard.down("Control")
    for _ in range(4):
        page.mouse.wheel(0, -100)
    page.keyboard.up("Control")
    timeline.locator(".chart-reset").wait_for()

    timeline.locator('button.range-btn:text-is("1 y")').click()
    page.wait_for_function("document.querySelector('[data-testid=\"savings-timeline\"]').dataset.days === '365'")
    page.wait_for_timeout(200)
    assert timeline.locator(".chart-reset").count() == 0
    fit = page.evaluate(_SAVED_FITS)
    assert fit["max"] > 5  # the year's data reaches further than today's
    assert fit["lo"] <= fit["min"] and fit["hi"] >= fit["max"], fit
    assert page.errors == []


# ── On a phone ──────────────────────────────────────────────────────────────

@pytest.fixture
def phone(open_page):
    return open_page(viewport={"width": 400, "height": 800}, has_touch=True, is_mobile=True, device_scale_factor=2)


def _overlap(a: dict, b: dict) -> bool:
    return (a["x"] < b["x"] + b["width"] and b["x"] < a["x"] + a["width"]
            and a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"])


def _boxes(locator) -> list[dict]:
    return [box for box in (item.bounding_box() for item in locator.all()) if box and box["width"] > 0]


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_on_a_phone_titles_and_labels_keep_clear_of_each_other(server, phone) -> None:
    """Every lane has a title row of its own: no title lies on an axis label
    or on a value at "now"; the cars are named with their colours; the € axis
    counts whole euros once it spans two."""
    page = phone
    page.goto(f"{server}/#/savings")
    timeline = page.get_by_test_id("savings-timeline")
    timeline.locator(".main-svg").first.wait_for()
    titles = _boxes(timeline.locator(".lane-title-text"))
    assert len(titles) == 6          # saved, its change as bars, three kinds, the price
    sync_api.expect(timeline.get_by_test_id("savings-lane-change")).to_contain_text("Change per")
    # Every bar is in that lane; the saved lane has the line alone.
    assert timeline.locator(".subplot.xy .barlayer .point").count() == 0
    assert timeline.locator(".subplot.xy2 .barlayer .point").count() > 3
    chart = timeline.locator(".savings-timeline-chart").bounding_box()
    for title in titles:
        assert title["x"] >= chart["x"] and title["x"] + title["width"] <= chart["x"] + chart["width"]
    ticks = _boxes(timeline.locator('.cartesianlayer g[class$="tick"] text'))
    labels = _boxes(timeline.locator(".annotation-text"))
    assert len(ticks) > 8 and len(labels) == 4
    for title in titles:
        assert not any(_overlap(title, other) for other in ticks + labels), title
    # The values at "now" are inside the plot.
    plot = timeline.locator(".nsewdrag").first.bounding_box()
    for label in labels:
        assert label["x"] >= plot["x"] and label["x"] + label["width"] <= plot["x"] + plot["width"], label

    # A line per car, named with its colour.
    legend = timeline.get_by_test_id("savings-car-legend")
    sync_api.expect(legend).to_be_visible()
    assert legend.locator(".lane-legend-item").all_inner_texts() == ["Family car", "Runabout"]
    colours = legend.locator(".lane-legend-swatch").evaluate_all("els => els.map(e => getComputedStyle(e).backgroundColor)")
    assert len(set(colours)) == 2

    # The saved line spans more than 2 €: whole euros, no cents.
    euros = timeline.locator("g.ytick text").evaluate_all("els => els.map(e => e.textContent)")
    assert euros and all("." not in text for text in euros), euros
    assert page.errors == []


def _label_fill(page, hover) -> list[str]:
    """``[fill, fill opacity, opacity]`` of the hover label's box, once the
    chart has finished drawing it (it replaces the label while it draws, and a
    box that is being replaced has no style yet)."""
    fill = ["", "", ""]
    for _ in range(40):
        try:
            fill = hover.first.locator("path").first.evaluate(
                "e => [getComputedStyle(e).fill, getComputedStyle(e).fillOpacity, getComputedStyle(e).opacity]",
                timeout=1000)
        except Exception:  # noqa: BLE001 — replaced while it was read
            fill = ["", "", ""]
        if fill[0]:
            break
        page.wait_for_timeout(50)
    return fill


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_on_a_phone_a_tap_reads_a_rounded_value_on_an_opaque_label(server, phone) -> None:
    page = phone
    page.goto(f"{server}/#/savings")
    timeline = page.get_by_test_id("savings-timeline")
    timeline.locator(".main-svg").first.wait_for()
    # Tap on the batteries' line: at "now", where the lane's line ends.
    lane = timeline.locator(".nsewdrag").nth(2)
    lane.evaluate("e => e.scrollIntoView({block: 'center'})")
    box = lane.bounding_box()
    # Where "now" is on the screen: the chart's own line.  Its place in the
    # chart depends on the time of day, so the taps are placed from it.
    now_x = timeline.locator(".js-plotly-plot").first.evaluate(
        """gd => {
            const xa = gd._fullLayout.xaxis
            return gd.getBoundingClientRect().left + xa._offset + xa.d2p(gd.layout.shapes[0].x0)
        }""")
    past = now_x - box["x"]
    assert 0 < past <= box["width"] + 1, (now_x, box)
    page.touchscreen.tap(now_x - 2, box["y"] + box["height"] * 0.5)
    hover = timeline.locator(".hoverlayer .hovertext")
    hover.first.wait_for(timeout=5000)
    assert hover.count() == 1                            # the nearest point, not a list of all lanes
    text = hover.first.text_content()
    import re
    assert re.fullmatch(r"Batteries \d+\.\d\d € paid ahead( without Nornwatt)? · [+−]\d+\.\d kWh · since .+", text), text
    assert not re.search(r"\d\.\d{3,}", text), text     # nothing with three decimals or more
    fill = _label_fill(page, hover)
    assert fill[0] in ("rgb(255, 255, 255)", "rgb(31, 36, 48)") and float(fill[1]) == 1.0, fill

    # Opaque too on a car's line (in front of the lane's total area) and on a
    # change bar (drawn half transparent).
    for nth, words in ((3, r"Family car|Runabout"), (1, r"this (day|hour)")):
        lane = timeline.locator(".nsewdrag").nth(nth)
        lane.evaluate("e => e.scrollIntoView({block: 'center'})")
        box = lane.bounding_box()
        for fx, fy in ((0.9, 0.35), (0.9, 0.75), (0.6, 0.6), (0.9, 0.55), (0.75, 0.45), (0.4, 0.5)):
            page.touchscreen.tap(box["x"] + past * fx, box["y"] + box["height"] * fy)
            page.wait_for_timeout(150)
            if hover.count() and re.search(words, hover.first.text_content() or ""):
                break
        assert re.search(words, hover.first.text_content()), hover.first.text_content()
        fill = _label_fill(page, hover)
        assert fill[0] in ("rgb(255, 255, 255)", "rgb(31, 36, 48)") and float(fill[1]) == 1.0 == float(fill[2]), fill
    assert page.errors == []


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_on_a_phone_the_explanations_are_short(server, phone) -> None:
    """Each (i) says two or three sentences about its own thing, in a block
    that fits the screen."""
    page = phone
    page.goto(f"{server}/#/savings")
    page.get_by_test_id("savings-timeline").locator(".main-svg").first.wait_for()
    hints = page.get_by_test_id("info-hint")
    assert hints.count() >= 6
    for i in range(hints.count()):
        hints.nth(i).scroll_into_view_if_needed()
        hints.nth(i).click()
        note = page.locator(".info-hint-text")
        sync_api.expect(note).to_have_count(1)
        text = note.inner_text()
        assert 40 < len(text) <= 450, (i, len(text), text)
        box = note.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 400, box
        assert note.evaluate("e => getComputedStyle(e).display") == "block"
        page.keyboard.press("Escape")
    assert page.errors == []


def _box(page, testid: str) -> dict:
    return page.get_by_test_id(testid).bounding_box()


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_the_layout_follows_the_plan_page(server, page) -> None:
    """Wide: the timeline across the top, the groups left and the figures
    right below it.  Narrow: one column, no horizontal scrolling."""
    page.goto(f"{server}/#/savings")
    sync_api.expect(page.get_by_test_id("savings-breakdown")).to_be_visible()
    timeline, table, figures = (_box(page, t) for t in
                                ("savings-timeline-panel", "savings-breakdown", "savings-summary"))
    assert timeline["y"] < table["y"] and timeline["y"] < figures["y"]
    assert table["y"] < figures["y"] + 1 and figures["y"] < table["y"] + 1   # side by side
    assert table["x"] < figures["x"] and table["width"] > figures["width"]
    assert timeline["width"] >= table["width"] + figures["width"]
    page.set_viewport_size({"width": 400, "height": 800})
    page.wait_for_timeout(300)
    timeline, table, figures = (_box(page, t) for t in
                                ("savings-timeline-panel", "savings-breakdown", "savings-summary"))
    assert timeline["y"] < table["y"] and timeline["y"] < figures["y"]
    assert abs(table["x"] - figures["x"]) < 1 and figures["y"] < table["y"]  # stacked, figures first
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_what_each_level_brought(server, page) -> None:
    """The stacked steps between the built-in levels, their figures and open
    money, the total; the range buttons switch the window; never per profile."""
    page.goto(f"{server}/#/savings")
    panel = page.get_by_test_id("savings-levels-panel")
    panel.get_by_test_id("savings-levels-chart").locator(".main-svg").first.wait_for(timeout=10_000)
    table = panel.get_by_test_id("savings-levels-table")
    for sid in ("pv", "battery", "night_timer", "smart_wallbox", "nornwatt"):
        assert table.get_by_test_id(f"savings-level-{sid}").count() == 1
    assert 'against "No PV/battery, cars charge at plug-in"' in table.get_by_test_id("savings-level-total").inner_text()
    # The data starts after the 7-day window does: the panel says so.
    assert "the figures start there" in panel.get_by_test_id("savings-levels-note").inner_text()
    panel.get_by_role("button", name="3 d").click()
    page.wait_for_function("() => document.querySelector('[data-testid=savings-levels-panel] .range-btn.active')"
                           "?.textContent.trim() === '3 d'")
    assert "levels:3" in server.profiles_asked
    assert not page.errors


def _pick(page, scope: str, label: str) -> None:
    page.get_by_test_id(scope).locator(f'button.range-btn:text-is("{label}")').click()


def _active(page, scope: str) -> str:
    return page.get_by_test_id(scope).locator("button.range-btn.active").first.inner_text().strip()


@pytest.mark.parametrize("server", [288], indirect=True, ids=["three_days"])
def test_one_range_for_every_savings_view(server, page) -> None:
    """Picking a range in the timeline changes the levels panel and the table
    (its Saved column and its label) too; a group page opens at it, a pick
    there is shown back on the Savings page, and a reload keeps it."""
    expect = sync_api.expect
    page.goto(f"{server}/#/savings")
    table = page.get_by_test_id("savings-breakdown")
    table.wait_for()
    expect(page.get_by_test_id("savings-col-saved")).to_have_text("Saved, last 7 days")
    expect(page.get_by_test_id("savings-group-batteries")).to_contain_text("+2.50")

    _pick(page, "savings-timeline", "30 d")
    expect(page.get_by_test_id("savings-col-saved")).to_have_text("Saved, last 30 days")
    # 30 days: 2.50 × 30 / 7 per group, whatever the fixed 7-day figure says.
    expect(page.get_by_test_id("savings-group-batteries")).to_contain_text("+10.71")
    expect(page.get_by_test_id("savings-col-held")).to_contain_text("Held for later")
    table.get_by_test_id("details-toggle").click()
    expect(page.get_by_test_id("savings-details-batteries")).to_contain_text("2.00 kWh")
    assert _active(page, "savings-levels") == "30 d"
    assert _active(page, "savings-timeline") == "30 d"
    # The summary keeps its fixed windows.
    expect(page.get_by_test_id("savings-figure-7d")).to_contain_text("+3.20")
    assert page.evaluate("localStorage.getItem('nornwatt.savingsRange')") == "30"

    # The levels panel changes it as well.
    _pick(page, "savings-levels", "Today")
    expect(page.get_by_test_id("savings-col-saved")).to_have_text("Saved today")
    assert _active(page, "savings-timeline") == "Today"
    _pick(page, "savings-levels", "30 d")

    # A group page opens at it; a pick there is the range everywhere.
    page.get_by_test_id("savings-group-batteries").click()
    section = page.get_by_test_id("device-savings")
    section.wait_for()
    assert _active(page, "device-savings") == "30 d"
    section.get_by_test_id("details-toggle").click()   # the wear is behind Details
    expect(page.get_by_test_id("device-savings-wear")).to_contain_text("over the last 30 days")
    expect(page.get_by_test_id("device-savings-figure-7d")).to_be_visible()   # fixed windows stay
    _pick(page, "device-savings", "3 d")
    expect(page.get_by_test_id("device-savings-wear")).to_contain_text("over the last 3 days")
    page.goto(f"{server}/#/savings")
    page.get_by_test_id("savings-breakdown").wait_for()
    assert _active(page, "savings-timeline") == "3 d"
    expect(page.get_by_test_id("savings-col-saved")).to_have_text("Saved, last 3 days")

    page.reload()
    page.get_by_test_id("savings-breakdown").wait_for()
    assert _active(page, "savings-timeline") == "3 d"
    assert _active(page, "savings-levels") == "3 d"

    # Switching the comparison profile keeps the range.
    page.get_by_test_id("profile-selector").locator("select").select_option("3")
    expect(page.get_by_test_id("savings-profile")).to_contain_text("Compared with: No PV/battery")
    assert _active(page, "savings-timeline") == "3 d"
    expect(page.get_by_test_id("savings-col-saved")).to_have_text("Saved, last 3 days")
    assert page.errors == []
