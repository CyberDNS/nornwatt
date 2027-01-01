"""Browser test: alerts (#67) — a device that does not answer shows up as a
notice on every page, in the status bar and on the Alerts page, and the
settings offer where alerts are sent.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py (one error when asked for, one skip under --slow).  See ``test_savings_ranges.py`` for how to run it locally.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

# The app-in-a-thread and browser fixtures of the first-start test.
from test_first_start import _app_in_thread, context_options  # noqa: F401

from nornwatt.server import alerting

CONFIG = """\
tariffs:
  grid:
    type: flat_rate
    import_price_eur_per_kwh: 0.30
    default: true

devices:
  - id: grid_meter
    category: meter
    label: Grid meter
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175

alerts:
  unavailable_after_min: 0.001
"""


@pytest.fixture(scope="module")
def alerting_app(tmp_path_factory) -> Iterator[str]:
    """One app for the module: its tests only read (a dismissed notice is the
    browser session's, and every test has a session of its own)."""
    tmp_path = tmp_path_factory.mktemp("alerts")
    (tmp_path / "config.yaml").write_text(CONFIG)
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(alerting, "_INTERVAL_S", 0.3)
        with _app_in_thread(tmp_path, monkeypatch) as base:
            yield base


def test_an_alert_is_shown_everywhere_and_listed_on_its_page(alerting_app, page) -> None:  # noqa: F811
    base = alerting_app
    expect = sync_api.expect

    # A notice on every page, with the way to the device.
    page.goto(base + "/")
    notice = page.locator('[data-alert="device_unavailable"]')
    expect(notice).to_contain_text("Grid meter is not responding.", timeout=20_000)
    expect(notice.get_by_role("link", name="Open")).to_have_attribute("href", "#/devices/grid_meter")
    # The count in the status bar and in the sidebar lead to the Alerts page.
    expect(page.get_by_test_id("nav-badge-alerts")).to_have_text("1")
    badge = page.get_by_test_id("status-alerts")
    expect(badge).to_contain_text("1")
    badge.click()

    expect(page.get_by_test_id("page-title")).to_have_text("Alerts")
    active = page.get_by_test_id("alerts-active")
    expect(active).to_contain_text("Grid meter is not responding")
    expect(active).to_contain_text("Warning")
    # Listed once here: the page replaces the notices.
    expect(page.locator('[data-testid="attention"] [data-alert]')).to_have_count(0)
    expect(page.get_by_test_id("alerts-devices")).to_contain_text("Grid meter")
    # A dry run keeps its alerts out of Home Assistant, and says so.
    expect(page.get_by_test_id("alerts-channels")).to_contain_text("Dry run: alerts show here only")
    expect(page.get_by_test_id("alerts-history")).to_contain_text("No alerts in this time.")

    # Dismissed notices stay away on the other pages; the alert stays.
    page.goto(base + "/#/plan")
    page.locator('[data-alert="device_unavailable"]').get_by_label("Dismiss").click()
    expect(page.locator('[data-alert="device_unavailable"]')).to_have_count(0)
    expect(page.get_by_test_id("status-alerts")).to_contain_text("1")


def test_alert_settings_are_a_form(alerting_app, page) -> None:  # noqa: F811
    base = alerting_app
    expect = sync_api.expect

    page.goto(base + "/#/settings")
    page.get_by_role("link", name="Which problems raise an alert").click()

    expect(page.get_by_test_id("page-title")).to_have_text("Alerts")
    for label in ("Home Assistant notifications", "Push to a phone", "Send to",
                  "Device not responding after (min)", "Devices without alerts"):
        expect(page.get_by_text(label, exact=True).first).to_be_visible()
    # The value of this configuration, the default of the others.
    expect(page.get_by_label("Device not responding after (min)")).to_have_value("0.001")
