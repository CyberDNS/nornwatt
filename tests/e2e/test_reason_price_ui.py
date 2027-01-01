"""Browser test: on the Batteries page, the price a plan reason points to is
on the page, also when it lies after the plan.

Serves the real frontend with mocked API answers, shaped as the server gives
them: a battery charges tomorrow 03:30 for use the day after at 17:00, two
hours after the detailed plan ends, at an estimated price of 63 ct.  The
short view's price strip goes on into the outlook to the end of that day:
the 63 ct are on the dotted line, inside the shaded range, and its tooltip
names the range's edges.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import functools
import http.server
import json
import threading
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import FRONTEND  # noqa: F401

NOW = datetime.now().astimezone().replace(second=0, microsecond=0)
PLAN_START = NOW.replace(minute=NOW.minute - NOW.minute % 15)
DAY1 = (NOW + timedelta(days=1)).replace(hour=0, minute=0)
DAY2 = DAY1 + timedelta(days=1)
PLAN_END = DAY2.replace(hour=15)
CHARGE = DAY1.replace(hour=3, minute=30)
USE = DAY2.replace(hour=17)
REASON = (f"Charging from grid at €0.35/kWh for use from {USE.strftime('%a %H:%M')} (estimated €0.63/kWh): "
          "gain €0.18/kWh after losses and wear.")


def _price(t: datetime) -> float:
    return 0.63 if USE <= t < USE + timedelta(hours=3) else 0.35 if CHARGE <= t < CHARGE + timedelta(hours=2) else 0.30


def _row(t: datetime, source: str, **extra) -> dict:
    row = {"t": t.isoformat(), "price": _price(t), "price_source": source, **extra}
    if source == "estimated":
        row["price_low"], row["price_high"] = round(row["price"] - 0.085, 4), round(row["price"] + 0.024, 4)
    return row


def timeline() -> dict:
    start = NOW - timedelta(hours=12)
    past = [_row(start + k * timedelta(minutes=5), "actual", kw=0.0, soc_pct=40.0) for k in range(144)]
    plan = []
    t = PLAN_START
    while t < PLAN_END:
        charging = CHARGE <= t < CHARGE + timedelta(hours=2)
        plan.append(_row(t, "estimated" if t >= DAY2 else "day_ahead", kw=3.0 if charging else 0.0, soc_pct=40.0,
                         mode="charge_from_grid" if charging else "idle",
                         reason=REASON if charging else "Idle: holding the charge."))
        t += timedelta(minutes=15)
    # The short view: the outlook's price only, to the end of the day the reason points to.
    end = DAY2 + timedelta(days=1)
    outlook = [_row(PLAN_END + timedelta(hours=h), "estimated", hours=1.0)
               for h in range(int((end - PLAN_END) / timedelta(hours=1)))]
    return {
        "device_id": "bat", "view": "short", "now": NOW.isoformat(), "start": start.isoformat(),
        "end": end.isoformat(), "plan_end": PLAN_END.isoformat(), "outlook_end": end.isoformat(),
        "reasons_until": USE.isoformat(), "derived": False,
        "tariff": {"id": "spot", "label": "Spot", "variable": True, "estimate": "spot_forecast"},
        "band": None, "car_targets": [], "car_charge_limit_pct": None, "columns": ["kw", "soc_pct", "price"],
        "segments": [
            {"kind": "past", "start": start.isoformat(), "end": NOW.isoformat(), "step_minutes": 5, "rows": past},
            {"kind": "plan", "start": PLAN_START.isoformat(), "end": PLAN_END.isoformat(), "step_minutes": 15,
             "rows": plan},
            {"kind": "outlook", "start": PLAN_END.isoformat(), "end": end.isoformat(), "step_minutes": None,
             "rows": outlook},
        ],
    }


STATUS = {
    "configuration": {"state": "running", "problems": [], "devices": 1, "homeassistant": None},
    "timestamp": NOW.isoformat(), "planning": False, "grid_power_w": 300.0, "current_price_per_kwh": 0.3,
    "control": {"bat": "active"}, "setpoints": [], "ledger": [],
    "devices": [{"device_id": "bat", "label": "Home battery", "category": "battery", "purpose": "storage",
                 "power_w": 0.0, "soc_pct": 40.0, "available": True, "is_virtual": False, "control": "active",
                 "control_targets": ["bat"], "controlled_by": None, "controls": []}],
}


def _answer(path: str, query: dict) -> object:
    if path == "/api/status":
        return STATUS
    if path == "/api/devices/bat/timeline":
        return timeline()
    if path == "/api/controllable":
        return {"devices": [{"device_id": "bat", "label": "Home battery", "category": "battery",
                             "purpose": "storage", "plan": {"current_mode": "idle", "steps": [
                                 {"ts": CHARGE.isoformat(), "mode": "charge_from_grid", "planned_kw": 3.0,
                                  "reason": REASON}]}}]}
    if path in ("/api/vehicles", "/api/chargers", "/api/ledger", "/api/learned"):
        return []
    return {}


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
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(FRONTEND)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


# What the chart draws at the moment the reason points to (the local wall
# clock string Plotly is given, see frontend/src/lib/plotTime.ts): the
# start of its step, the last point there (the step before ends there too).
AT_USE = """(iso) => {
  const d = new Date(iso); const p = n => String(n).padStart(2, '0');
  const x = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:00`;
  const gd = document.querySelector('[data-testid=device-timeline] .js-plotly-plot');
  const at = name => gd.data.filter(t => t.name === name).map(t => {
    const i = t.x.lastIndexOf(x); return i < 0 ? null : {y: t.y[i], custom: t.customdata ? t.customdata[i] : null};
  }).find(Boolean) ?? null;
  return {price: at('Estimated price'), low: at('Price range'), high: at('Where 8 of 10 prices landed')};
}"""


def test_the_price_a_reason_points_to_after_the_plan_is_in_the_short_view(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/batteries")
    page.evaluate("localStorage.clear()")
    page.reload()
    timeline = page.get_by_test_id("device-timeline")
    timeline.locator(".main-svg").first.wait_for()
    expect(timeline).to_have_attribute("data-view", "short")
    expect(timeline).to_have_attribute("data-price", "shown")

    at = page.evaluate(AT_USE, USE.isoformat())
    # The estimated 63 ct, dotted, with its range around it and in its tooltip.
    assert at["price"]["y"] == pytest.approx(63.0)
    assert at["price"]["custom"] == "<br>range 54.5–65.4 ct/kWh"
    assert at["low"]["y"] == pytest.approx(54.5) and at["high"]["y"] == pytest.approx(65.4)
    expect(page.get_by_test_id("timeline-price-note")).to_contain_text("estimated by the learned price forecast")
    assert page.errors == []
