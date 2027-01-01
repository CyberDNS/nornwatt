"""Browser test: the simple view of a main page — the answer line at the top
and the expert figures behind the one "Details" fold at the foot of a card,
which this browser remembers.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py (one error when asked for, one skip under --slow).  See ``test_savings_ranges.py`` for how to run it locally.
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

# Two tariffs used today: Home's table per tariff, an expert figure.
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


def _with_tariffs(route) -> None:
    resp = route.fetch()
    body = resp.json()
    body["tariffs"] = TARIFFS
    route.fulfill(response=resp, json=body)


def test_home_answer_line_and_details(app, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.route("**/api/energy?*", _with_tariffs)

    page.goto(app + "/")
    expect(page.get_by_test_id("answer-line")).to_be_visible(timeout=15_000)

    # The cost by tariff is under the page's Details, closed at first.
    toggle = page.get_by_role("button", name="Details", exact=True)
    expect(toggle).to_be_visible()
    expect(page.get_by_test_id("today-tariffs")).to_have_count(0)
    toggle.click()
    expect(page.get_by_test_id("home-details").get_by_test_id("today-tariffs")).to_contain_text("Heat pump")

    # This browser remembers the open fold.
    page.reload()
    expect(page.get_by_test_id("home-details").get_by_test_id("today-tariffs")).to_contain_text("Heat pump")
