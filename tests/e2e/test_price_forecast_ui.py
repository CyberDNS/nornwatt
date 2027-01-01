"""Browser test: the learned spot price forecast (#205).

Serves the real frontend with mocked API answers:

* the Learning page compares the forecasts the plan used with what happened
  (prices, solar, consumption), and lists the price forecast like every
  other model under "Learned models", collapsed, with its accuracy and
  status; the row opens its page: the estimates and how
  far off it was per day after the published ones, measured against the
  prices published later and next to repeating the last day.

The range on the timeline of the plan and the house: test_plan_page.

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
        "estimate_problem": None, "weather_at": NOW.isoformat(),
        "plan": {"state": "used", "source": "spot_forecast", "outlook": True, "reason": None},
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


def accuracy() -> dict:
    """/api/forecast/accuracy: two hours, forecasts made 0 and 1 day ahead."""
    t = [(MIDNIGHT - timedelta(hours=2)).isoformat(), (MIDNIGHT - timedelta(hours=1)).isoformat()]

    def metric(actual: list, fc: list, dev: float) -> dict:
        return {"actual": actual, "forecast": {"0": fc, "1": fc},
                "deviation": {"0": {"value": dev, "days": 3}, "1": {"value": dev * 2, "days": 3}}}

    return {"start": t[0], "end": MIDNIGHT.isoformat(), "days": 7, "t": t, "leads": [0, 1],
            "price": metric([0.2, 0.25], [0.21, None], 0.01),
            "solar": metric([0.0, 0.0], [0.0, 0.0], 1.2),
            "load": metric([0.4, 0.5], [0.45, 0.5], 0.8)}


STATE: dict = {"learned": learned(), "refits": 0}


def _answer(path: str, query: dict | None = None) -> object:
    if path == "/api/status":
        return {"configuration": {"state": "running", "problems": [], "devices": 0, "homeassistant": None},
                "timestamp": NOW.isoformat(), "grid_power_w": 0.0, "control": {}, "setpoints": [],
                "ledger": [], "devices": []}
    if path == "/api/learned":
        # As the server: a forecast is filed under its id without "_forecast".
        wanted = (query or {}).get("device_id", [None])[0]
        return [STATE["learned"]] if wanted in (None, "spot_price") else []
    if path == "/api/forecast/accuracy":
        return accuracy()
    if path == "/api/forecast":
        return forecast()
    if path == "/api/plan":
        return {"timestamps": [], "intents": [], "devices": {}, "outlook": []}
    if path == "/api/controllable":
        return {"devices": []}
    if path in ("/api/vehicles", "/api/chargers", "/api/ledger"):
        return []
    return {}


@pytest.fixture(autouse=True)
def _fresh_state() -> None:
    """Each test starts from the same answers (the server is the module's)."""
    STATE.update(learned=learned(), refits=0)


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
    # First the forecasts against what happened, one day ahead by default.
    sections = page.locator("[data-testid^='accuracy-'].panel")
    expect(sections).to_have_count(3)
    assert [s.get_attribute("data-testid") for s in sections.all()] == [
        "accuracy-price", "accuracy-solar", "accuracy-load"]
    expect(page.get_by_test_id("lead-switch").locator(".active")).to_have_text("1 day ahead")
    expect(page.get_by_test_id("accuracy-price").get_by_test_id("accuracy-figure")).to_have_text(
        "Off by 2.0 ct/kWh on average · 3 days")
    page.get_by_test_id("lead-switch").get_by_role("button", name="Same day").click()
    expect(page.get_by_test_id("accuracy-load").get_by_test_id("accuracy-figure")).to_have_text(
        "Off by 0.8 kWh per day on average · 3 days")
    expect(page.get_by_test_id("accuracy-solar").locator(".js-plotly-plot")).to_be_visible()

    # The models are under "Learned models", collapsed.
    models = page.get_by_test_id("learned-models")
    group = page.get_by_test_id("learned-price")
    expect(group).to_be_hidden()
    models.locator("summary").click()
    expect(group.locator("h3")).to_have_text("Electricity prices")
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
    page.get_by_test_id("learned-models").locator("summary").click()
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
    # Why: behind the "i" of the chart.
    panel.get_by_test_id("price-forecast").locator("h3").first.get_by_test_id("info-hint").click()
    expect(panel.get_by_test_id("price-chart-note")).to_contain_text("Until the model is fitted")
    assert page.errors == []


def test_the_page_says_when_the_plan_does_not_use_the_estimates(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    reason = "ENTSO-E is not reachable: HTTP 599 Unable to access service within time limit"
    STATE["learned"] = {**learned(), "last_error": "HTTP 599 Unable to access service within time limit",
                        "estimate_problem": reason,
                        "plan": {"state": "weekly_mean", "source": "spot_weekly_mean", "outlook": False,
                                 "reason": reason}}
    page.goto(f"{server}/#/learning")
    page.get_by_test_id("learned-models").locator("summary").click()
    expect(page.get_by_test_id("learned-price").locator(".pill")).to_have_text(
        "Model fitted, not used by the plan")
    page.goto(f"{server}/#/learning/prices/spot_price_forecast")
    use = page.get_by_test_id("price-plan-use")
    expect(use).to_contain_text("Not used by the plan")
    expect(use).to_contain_text(reason)
    legend = page.get_by_test_id("price-forecast-chart").locator(".legendtext")
    assert sorted(legend.all_text_contents()) == ["Estimated, not used by the plan", "Published"]

    STATE["learned"] = learned()
    page.reload()
    expect(page.get_by_test_id("price-learning").locator(".pill").first).to_have_text("Model active")
    expect(page.get_by_test_id("price-plan-use")).to_have_count(0)
    assert page.errors == []
