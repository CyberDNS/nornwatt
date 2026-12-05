"""Browser test: the learned spot price forecast (#205).

Serves the real frontend with mocked API answers:

* the Learning page lists the price forecast like every other model, with
  its accuracy and status, and the row opens its page: the estimates and how
  far off it was per day after the published ones, measured against the
  prices published later and next to repeating the last day;
* the plan's price chart says how the dotted prices were estimated and draws
  the range most errors stayed in;
* the plan shows its outlook (#110): what it expects to do in the days after
  it, on the estimated prices.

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

from test_savings_ranges import FRONTEND, page  # noqa: F401

NOW = datetime.now().astimezone().replace(minute=0, second=0, microsecond=0)
MIDNIGHT = NOW.replace(hour=0)
QUARTER = timedelta(minutes=15)


def _price(i: int) -> float:
    """EUR/MWh of the *i*-th quarter hour of a day."""
    return 110.0 + 60.0 * math.sin((i - 28) / 96 * 2 * math.pi)


def learned(status: str = "fitted", scored_days: int = 12) -> dict:
    published = [{"t": (MIDNIGHT + i * QUARTER).isoformat(), "price": _price(i % 96)} for i in range(192)]
    estimates = [
        {"t": (MIDNIGHT + (192 + i) * QUARTER).isoformat(), "lead": 1 + i // 96,
         "price": _price(i % 96) * 0.9,
         "low": _price(i % 96) * 0.9 - 30 if status == "fitted" else None,
         "high": _price(i % 96) * 0.9 + 25 if status == "fitted" else None}
        for i in range(4 * 96)
    ]
    accuracy = [
        {"lead": lead, "days": scored_days, "model_days": scored_days, "mae": 20.0 + 3 * lead,
         "repeat_mae": 34.0 + 4 * lead, "mean_price": 115.0}
        for lead in (1, 2, 3, 4)
    ] if scored_days else []
    recent = [
        {"date": (MIDNIGHT - timedelta(days=d)).date().isoformat(),
         "real": [_price(i) for i in range(96)],
         "leads": {"1": [_price(i) * 0.93 for i in range(96)], "2": [_price(i) * 1.1 for i in range(96)]}}
        for d in (3, 2, 1)
    ]
    return {
        "id": "spot_price_forecast", "kind": "price", "category": "price", "label": "Spot price forecast",
        "device_id": None, "zone": "DE-LU", "status": status, "has_weather_model": True,
        "refitting": False, "refit_interval_h": 24.0, "last_error": None,
        "last_published_day": (MIDNIGHT + timedelta(days=1)).date().isoformat(),
        "model": {"fitted_at": NOW.isoformat(), "first_day": "2025-01-08", "last_day": "2026-12-05",
                  "leads": [{"lead": lead, "mae": 18.0 + 3 * lead, "n_days": 600} for lead in (1, 2, 3, 4)]}
        if status == "fitted" else None,
        "accuracy": accuracy,
        "forecast": {"source": "model" if status == "fitted" else "weekly_mean",
                     "published": published, "estimates": estimates},
        "days": [], "recent": recent if scored_days else [],
    }


def forecast() -> dict:
    """Published prices to the end of tomorrow, estimated ones after that."""
    steps = [NOW + i * QUARTER for i in range(192)]
    published_until = MIDNIGHT + timedelta(days=2)
    estimated = [t >= published_until for t in steps]
    prices = [0.30 + _price(i % 96) / 1000 for i in range(192)]
    return {
        "timestamps": [t.isoformat() for t in steps], "step_minutes": 15,
        "prices": prices, "variable_prices": prices, "export_prices": [0.08] * 192,
        "price_is_estimated": estimated, "variable_price_is_estimated": estimated,
        "price_estimate_source": "spot_forecast", "variable_price_estimate_source": "spot_forecast",
        "price_low": [p - 0.04 if e else None for p, e in zip(prices, estimated)],
        "price_high": [p + 0.03 if e else None for p, e in zip(prices, estimated)],
        "variable_price_low": [p - 0.04 if e else None for p, e in zip(prices, estimated)],
        "variable_price_high": [p + 0.03 if e else None for p, e in zip(prices, estimated)],
        "pv_kw": [0.0] * 192, "consumption_kw": [0.5] * 192, "consumption_by_device": [],
    }


def outlook() -> list[dict]:
    """Three days after the plan in hourly steps: a car charging in the
    cheap night of the second day, the battery filled before an expensive day."""
    start = NOW + timedelta(hours=48)
    flows = []
    for h in range(72):
        t = start + timedelta(hours=h)
        night = t.hour < 5
        car = 11.0 if night and 24 <= h < 48 else 0.0
        battery = 2.0 if night else -0.8 if 17 <= t.hour < 21 else 0.0
        load = 0.6
        flows.append({
            "timestep": t.isoformat(), "hours": 1.0, "pv_kw": 0.0,
            "grid_import_kw": max(0.0, load + car + battery), "grid_export_kw": 0.0,
            "load_kw": load, "storage_kw": battery, "stored_kwh": {"bat": 5.0},
            "ev_kw": {"cp": car} if car else {}, "secondary_kw": [], "secondary_prices": [],
            "import_price": 0.30 + _price(t.hour * 4) / 1000 * 0.9, "export_price": 0.08,
            "marginal_price_eur_per_kwh": None,
        })
    return flows


STATE: dict = {"learned": learned(), "refits": 0, "outlook": []}


def _answer(path: str, query: dict | None = None) -> object:
    if path == "/api/status":
        return {"configuration": {"state": "running", "problems": [], "devices": 0, "homeassistant": None},
                "timestamp": NOW.isoformat(), "grid_power_w": 0.0, "control": {}, "setpoints": [],
                "ledger": [], "devices": []}
    if path == "/api/learned":
        # As the server: a forecast is filed under its id without "_forecast".
        wanted = (query or {}).get("device_id", [None])[0]
        return [STATE["learned"]] if wanted in (None, "spot_price") else []
    if path == "/api/forecast":
        return forecast()
    if path == "/api/plan":
        return {"timestamps": [], "intents": [], "devices": {}, "outlook": STATE["outlook"]}
    if path == "/api/controllable":
        return {"devices": []}
    if path in ("/api/vehicles", "/api/chargers", "/api/ledger"):
        return []
    return {}


@pytest.fixture
def server():
    if not (FRONTEND / "index.html").exists():
        pytest.skip("frontend not built (npm run build in frontend/)")
    STATE.update(learned=learned(), refits=0, outlook=[])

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
            if urlparse(self.path).path == "/api/learned/spot_price_forecast/refit":
                STATE["refits"] += 1
                self._json({"ok": True, "fitted_at": NOW.isoformat()})
                return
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


def test_learning_shows_the_price_forecast_and_how_far_off_it_was(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/learning")
    group = page.get_by_test_id("learned-price")
    expect(group.locator("h2")).to_have_text("Electricity prices")
    # A row like every other model: what, how good, whether it is in use. No charts here.
    row = group.locator(".link-row")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("DE-LU")
    expect(row).to_contain_text("Spot price forecast")
    expect(row).to_contain_text("±2.3 ct/kWh one day ahead, measured")
    expect(row.locator(".pill")).to_have_text("Model active")
    expect(group.locator(".js-plotly-plot")).to_have_count(0)
    row.click()
    page.wait_for_url("**/#/learning/prices/spot_price_forecast")
    panel = page.get_by_test_id("price-learning")
    expect(panel).to_be_visible()
    expect(panel.locator(".pill").first).to_have_text("Model active")
    expect(panel.get_by_test_id("price-forecast-chart").locator(".js-plotly-plot")).to_be_visible()
    legend = panel.get_by_test_id("price-forecast-chart").locator(".legendtext")
    assert sorted(legend.all_text_contents()) == ["Estimated", "Published", "Where 8 of 10 prices landed"]

    rows = panel.get_by_test_id("price-forecast-accuracy").locator("tbody tr")
    expect(rows).to_have_count(4)
    # Measured error in ct/kWh and % of the mean price, the repeat's, the training days'.
    expect(rows.nth(0)).to_contain_text("1st day")
    expect(rows.nth(0)).to_contain_text("± 2.3 ct (20 %) · 12 days")
    expect(rows.nth(0)).to_contain_text("± 3.8 ct")
    expect(rows.nth(0)).to_contain_text("± 2.1 ct")
    expect(rows.nth(3)).to_contain_text("4th day")
    expect(panel).to_contain_text("The last days: published and what was estimated before")

    panel.get_by_role("button", name="Refit now").click()
    expect(panel.get_by_role("button", name="Refit now")).to_be_enabled()
    assert STATE["refits"] == 1
    # And back to the overview.
    page.get_by_role("link", name="Learning", exact=True).last.click()
    page.wait_for_url("**/#/learning")
    assert page.errors == []


def test_until_days_are_scored_it_shows_the_training_error_and_the_weekly_mean(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    STATE["learned"] = learned(scored_days=0)
    page.goto(f"{server}/#/learning")
    expect(page.get_by_test_id("learned-price").locator(".link-row")).to_contain_text(
        "±2.1 ct/kWh one day ahead")
    page.goto(f"{server}/#/learning/prices/spot_price_forecast")
    panel = page.get_by_test_id("price-learning")
    expect(panel.get_by_test_id("price-forecast-accuracy").locator("tbody tr").first).to_contain_text("not yet")
    expect(panel).not_to_contain_text("The last days: published")

    STATE["learned"] = learned(status="learning", scored_days=0)
    page.reload()
    panel = page.get_by_test_id("price-learning")
    expect(panel.locator(".pill").first).to_have_text("Learning, history is being fetched")
    expect(panel).to_contain_text("Until the model is fitted")
    assert page.errors == []


def test_the_plan_says_how_prices_were_estimated_and_draws_the_band(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/plan")
    prices = page.locator(".panel", has_text="Electricity prices")
    expect(prices).to_contain_text("estimated by the learned price forecast; 8 of 10 of its estimates "
                                   "landed inside the shaded range")
    expect(prices.locator(".legendtext")).to_have_count(3)
    # The band: an area filled down to the low edge.
    expect(prices.locator(".js-plotly-plot .fills path")).not_to_have_count(0)
    assert page.errors == []


def test_the_plan_shows_its_outlook(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/plan")
    # Without a price forecast that reaches further there is no outlook.
    expect(page.locator(".panel", has_text="Electricity prices")).to_be_visible()
    expect(page.get_by_test_id("plan-outlook")).to_have_count(0)

    STATE["outlook"] = outlook()
    page.reload()
    panel = page.get_by_test_id("plan-outlook")
    first = (NOW + timedelta(hours=48)).strftime("%A")
    last = (NOW + timedelta(hours=119)).strftime("%A")
    expect(panel.locator("h2")).to_have_text(f"Outlook: {first} to {last}")
    expect(panel).to_contain_text("every new plan decides these days again")
    legend = panel.locator(".legendtext")
    assert sorted(legend.all_text_contents()) == [
        "Cars", "From the batteries", "From the grid", "House", "Import price, estimated",
        "Into the batteries", "Solar",
    ]
    # One bar per step and series that has a value: the car charges in 5 hours.
    expect(panel.locator(".js-plotly-plot .trace.bars").nth(4).locator(".point path")).to_have_count(72)
    assert page.errors == []
