"""Browser test: today's energy and "Where the energy went" are on the Savings
page, below the saving (they left Home's Details).

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py.  See ``test_savings_ranges.py`` for how to run it locally.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

# The app-in-a-thread and browser fixtures of the first-start test.
from test_first_start import _app_in_thread, context_options  # noqa: F401

CONFIG = """\
tariffs:
  grid:
    type: flat_rate
    import_price_eur_per_kwh: 0.30
    default: true

devices:
  - id: grid_meter
    category: meter
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175
"""

TARIFFS = [
    {"tariff_id": "grid", "label": "Household", "default": True, "devices": [], "import_kwh": 3.2, "cost": 0.96},
    {"tariff_id": "hp", "label": "Heat pump", "default": False, "devices": ["Heat pump"],
     "import_kwh": 5.5, "cost": 1.21},
]


@pytest.fixture
def app(tmp_path: Path, monkeypatch) -> Iterator[str]:
    (tmp_path / "config.yaml").write_text(CONFIG)
    with _app_in_thread(tmp_path, monkeypatch) as base:
        yield base


def _patched(tariffs: list[dict]):
    """A measured day (8.7 kWh used) with the given tariffs."""
    def handler(route) -> None:
        resp = route.fetch()
        body = resp.json()
        body["tariffs"] = tariffs
        body["series"] = body.get("series") or [{"t": "2027-01-02T00:00:00+00:00"}]
        body["totals"] = {**body.get("totals", {}), "used_kwh": 8.7, "import_kwh": 8.7,
                          "export_kwh": 0.0, "solar_kwh": 0.0}
        route.fulfill(response=resp, json=body)
    return handler


def test_today_and_flows_are_below_the_saving(app, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.route("**/api/energy?*", _patched(TARIFFS))
    page.goto(app + "/#/savings")

    today = page.get_by_test_id("savings-today")
    expect(today).to_be_visible(timeout=15_000)
    for word in ("Used in the house", "From the grid", "To the grid", "Cost"):
        expect(today).to_contain_text(word)
    expect(today.get_by_test_id("today-used")).to_contain_text("8.70 kWh")
    # No solar in this house: no solar figures.
    expect(today.get_by_test_id("today-solar")).to_have_count(0)
    expect(today.get_by_test_id("today-own-solar")).to_have_count(0)
    # Two tariffs: the grid energy and its cost per tariff.
    tariffs = today.get_by_test_id("today-tariffs")
    expect(tariffs).to_contain_text("Heat pump")
    expect(tariffs).to_contain_text("5.50 kWh")

    # The saving stays first: "Saved" is above the new parts.
    saved = page.get_by_test_id("savings-summary").bounding_box()
    assert saved["y"] < today.bounding_box()["y"]
    assert today.bounding_box()["y"] < page.get_by_test_id("energy-flows").bounding_box()["y"]
    expect(page.get_by_test_id("energy-flows")).to_contain_text("Where the energy went")


def test_one_tariff_has_no_table_and_an_empty_day_says_so(app, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(app + "/#/savings")
    today = page.get_by_test_id("savings-today")
    expect(today).to_be_visible(timeout=15_000)
    expect(today.get_by_test_id("today-tariffs")).to_have_count(0)
    # Nothing measured behind the figures: the words, not a 0.
    expect(today.get_by_test_id("today-used")).to_contain_text("Not measured yet", timeout=15_000)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_flows_switch_their_period(app, page) -> None:  # noqa: F811
    expect = sync_api.expect
    requests: list[str] = []
    page.on("request", lambda r: requests.append(r.url) if "/api/energy" in r.url else None)
    page.goto(app + "/#/savings")
    panel = page.get_by_test_id("energy-flows")
    expect(panel).to_be_visible(timeout=15_000)
    before = len(requests)
    panel.get_by_role("button", name="7 days").click()
    expect(panel.get_by_role("button", name="7 days")).to_have_attribute("aria-pressed", "true")
    assert len(requests) > before
