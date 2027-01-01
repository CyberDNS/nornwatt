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


def _full_status(base_status: dict, *, alerts: int, dry_run: bool) -> dict:
    """The status of a home that shows every value of the bottom bar."""
    def device(device_id: str, category: str, power: float, **more) -> dict:
        return {"device_id": device_id, "label": device_id, "category": category,
                "power_w": power, "available": True, **more}

    return {
        **base_status,
        "dry_run": dry_run,
        "grid_power_w": 2500.0,
        "current_price_per_kwh": 0.31,
        "pv_opportunity_price_per_kwh": 0.08,
        "alerts": {"count": alerts, "severity": "warning", "active": []},
        "devices": [
            device("pv", "pv", -3200.0),
            device("bat", "battery", -1800.0, soc_pct=62.0),
            device("wb", "charger", 0.0),
            device("hp", "thermal_load", 800.0, purpose="heating_cooling"),
        ],
        "ledger": [],
    }


@pytest.mark.parametrize("width", [375, 768, 1024, 1280, 1920])
@pytest.mark.parametrize("alerts", [1, 12])
@pytest.mark.parametrize("dry_run", [False, True])
def test_the_status_bar_shows_the_alerts_count_whole(alerting_app, page, width, alerts, dry_run) -> None:  # noqa: F811
    """With every value in the bar the alerts bell and its number are never
    cut off, and nothing else is clipped or scrolled away."""
    base = alerting_app
    expect = sync_api.expect

    def status(route) -> None:
        route.fulfill(json=_full_status(route.fetch().json(), alerts=alerts, dry_run=dry_run))

    page.route("**/api/stream", lambda route: route.abort())
    page.route("**/api/status", status)
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(base + "/")

    pill = page.get_by_test_id("status-alerts")
    expect(pill).to_contain_text(str(alerts), timeout=20_000)
    if dry_run:
        expect(page.get_by_test_id("status-dry-run")).to_be_visible()

    geometry = page.evaluate("""() => {
        const bar = document.querySelector('[data-testid="status-bar"]')
        const row = bar.firstElementChild
        const limit = bar.getBoundingClientRect()
        const box = el => { const r = el.getBoundingClientRect(); return { l: r.left, r: r.right } }
        const shown = el => el.getClientRects().length > 0
        const values = row.firstElementChild
        return {
            viewport: document.documentElement.clientWidth,
            bar: { l: limit.left, r: limit.right },
            rowOverflow: row.scrollWidth - row.clientWidth,
            valuesOverflow: values.scrollWidth - values.clientWidth,
            pill: box(document.querySelector('[data-testid="status-alerts"]')),
            pillOverflow: document.querySelector('[data-testid="status-alerts"]').scrollWidth
                - document.querySelector('[data-testid="status-alerts"]').clientWidth,
            shownValues: [...values.children].filter(shown).length,
        }
    }""")
    assert geometry["rowOverflow"] <= 0, geometry
    # Nothing of the values is hidden behind the edge of their group.
    # (On a phone with a dry run on top, the few values there scroll; the
    # alerts and the dry-run pill stay whole.)
    if width >= 640 or not dry_run:
        assert geometry["valuesOverflow"] <= 0, geometry
    assert geometry["pillOverflow"] <= 0, geometry
    assert geometry["pill"]["l"] >= geometry["bar"]["l"], geometry
    assert geometry["pill"]["r"] <= geometry["bar"]["r"], geometry
    assert geometry["pill"]["r"] <= geometry["viewport"], geometry
    # The bar keeps its single row of values (three on a phone, all above it).
    assert geometry["shownValues"] >= (3 if width < 640 else 6), geometry
