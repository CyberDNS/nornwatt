"""Browser test: purchase and feed-in tariffs in Settings → Tariffs.

An old config (one tariff with a purchase and a feed-in price) is migrated at
startup; the page lists the purchase and the feed-in tariffs apart, and adding
a feed-in tariff offers only the types that can be one.  Needs the built
frontend, Playwright and its Chromium; skips itself without them.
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
    export_price_eur_per_kwh: 0.08
    default: true

devices:
  - id: grid
    category: meter
    label: Grid
    type: homeassistant_sensor
    capabilities:
      power_w: { entity: sensor.grid }
"""


@pytest.fixture
def tariff_app(tmp_path: Path, monkeypatch) -> Iterator[tuple[str, Path]]:
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)
    with _app_in_thread(tmp_path, monkeypatch) as base:
        yield base, config


def test_purchase_and_feed_in_tariffs_are_listed_apart(tariff_app, page) -> None:  # noqa: F811
    base, config = tariff_app
    expect = sync_api.expect
    assert "export_tariff: grid_feed_in" in config.read_text()   # migrated at startup

    page.goto(base + "/#/settings/tariffs")
    purchase = page.locator(".panel").nth(0)
    feed_in = page.locator(".panel").nth(1)
    expect(page.get_by_role("heading", name="Purchase tariffs")).to_be_visible()
    expect(page.get_by_role("heading", name="Feed-in tariffs")).to_be_visible()
    expect(purchase.get_by_role("button", name="grid")).to_be_visible()
    expect(purchase.get_by_text("default meter")).to_be_visible()
    expect(feed_in.get_by_role("button", name="grid_feed_in")).to_be_visible()
    expect(feed_in.get_by_text("pays the feed-in")).to_be_visible()

    page.get_by_role("button", name="+ Add feed-in tariff").click()
    kind = page.get_by_role("radiogroup", name="Kind")
    expect(kind.get_by_role("radio", name="Feed-in")).to_have_attribute("aria-checked", "true")
    types = page.locator("select").first
    expect(types.locator("option", has_text="Tibber")).to_have_count(0)
    expect(types.locator("option", has_text="Fixed price")).to_have_count(1)
