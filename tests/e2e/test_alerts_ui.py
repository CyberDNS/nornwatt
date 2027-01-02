"""Browser test: alerts (#67) — a device that does not answer shows up as a
notice on every page, in the status bar and on the Alerts page, and the
settings offer where alerts are sent.  ``NORNWATT_SHOTS=<dir>`` also saves
screenshots of the bar there.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py (one error when asked for, one skip under --slow).  See ``test_savings_ranges.py`` for how to run it locally.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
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

    # A strip just above the bar, on every page; the number in the bar.
    page.goto(base + "/")
    strip = page.get_by_test_id("strip")
    expect(strip).to_contain_text("Grid meter is not responding.", timeout=20_000)
    expect(strip).to_have_attribute("data-alert", "device_unavailable")
    expect(page.get_by_test_id("nav-badge-alerts")).to_have_text("1")
    expect(page.get_by_test_id("status-alerts")).to_contain_text("2")  # with the dry run
    # Nothing of it stands in the page.
    expect(page.locator("main [data-alert], [data-testid=attention]")).to_have_count(0)

    # Closed, it stays away on the other pages; the number stays.
    # (This app runs a dry run: its notice follows as the next strip.)
    page.get_by_test_id("strip-close").click()
    expect(strip).not_to_contain_text("Grid meter")
    page.goto(base + "/#/plan")
    page.reload()
    expect(page.get_by_test_id("status-alerts")).to_contain_text("2", timeout=20_000)
    expect(strip).to_have_attribute("data-notice", "dry-run")

    # Enter opens the bar: the warning with the way to the device.
    toggle = page.get_by_test_id("bar-toggle")
    toggle.focus()
    page.keyboard.press("Enter")
    warning = page.locator('[data-testid="bar-warning"][data-alert="device_unavailable"]')
    expect(warning).to_contain_text("Grid meter is not responding.")
    expect(warning.get_by_role("link", name="Open")).to_have_attribute("href", "#/devices/grid_meter")
    # Escape closes it, and the focus is back on the bar.
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("bar-sheet")).to_have_count(0)
    expect(toggle).to_be_focused()

    toggle.click()
    page.get_by_role("link", name="All alerts").click()
    expect(page.get_by_test_id("page-title")).to_have_text("Alerts")
    active = page.get_by_test_id("alerts-active")
    expect(active).to_contain_text("Grid meter is not responding")
    expect(active).to_contain_text("Warning")
    expect(page.get_by_test_id("alerts-devices")).to_contain_text("Grid meter")
    # A dry run keeps its alerts out of Home Assistant, and says so.
    expect(page.get_by_test_id("alerts-channels")).to_contain_text("Dry run: alerts show here only")
    expect(page.get_by_test_id("alerts-history")).to_contain_text("No alerts in this time.")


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


SHOTS = Path(os.environ["NORNWATT_SHOTS"]) if os.environ.get("NORNWATT_SHOTS") else None


def _shot(page, name: str) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{name}.png"))


def _alert(key: str, severity: str = "warning", title: str = "Heat pump is not responding.") -> dict:
    return {"key": key, "kind": "device_unavailable", "severity": severity, "title": title, "message": "",
            "device_id": "hp", "link": "/devices/hp", "since": "2027-01-01T08:00:00+00:00",
            "raised_at": "2027-01-01T08:00:00+00:00", "cleared_at": None, "active": True}


def _full_status(base_status: dict, *, alerts: list[dict], dry_run: bool = False, solar_and_batteries: bool = True,
                 power_charges: dict | None = None) -> dict:
    """The status of a home that shows every value of the bottom bar."""
    def device(device_id: str, category: str, power: float, **more) -> dict:
        return {"device_id": device_id, "label": device_id, "category": category,
                "power_w": power, "available": True, **more}

    devices = [
        device("wb", "charger", 7400.0),
        device("hp", "thermal_load", 800.0, purpose="heating_cooling", label="Heat pump"),
        device("base", "consumer", 250.0, calculated_from={"meters": [], "solar": [], "batteries": [], "taken_off": []}),
    ]
    if solar_and_batteries:
        devices += [device("pv", "pv", -3200.0), device("bat", "battery", 1800.0, soc_pct=62.0)]
    severity = "critical" if any(a["severity"] == "critical" for a in alerts) else "warning" if alerts else None
    return {
        **base_status,
        "dry_run": dry_run,
        "grid_power_w": 7050.0 if solar_and_batteries else 8450.0,
        "current_price_per_kwh": 0.31,
        "pv_opportunity_price_per_kwh": 0.08,
        "alerts": {"count": len(alerts), "severity": severity, "active": alerts},
        "devices": devices,
        "ledger": [],
        "power_charges": power_charges,
    }


def _serve(page, base: str, holder: dict) -> None:
    """The status from *holder*, as a stream that reconnects every 300 ms,
    so a change to *holder* shows within a second."""
    base_status = httpx.get(f"{base}/api/status").json()

    def body() -> str:
        return json.dumps(_full_status(base_status, **holder))

    page.route("**/api/status", lambda route: route.fulfill(status=200, content_type="application/json", body=body()))
    page.route("**/api/stream*", lambda route: route.fulfill(
        status=200, content_type="text/event-stream", headers={"Cache-Control": "no-cache"},
        body=f"retry: 300\nevent: status\ndata: {body()}\n\n"))


def _geometry(page) -> dict:
    return page.evaluate("""() => {
        const bar = document.querySelector('[data-testid="status-bar"]')
        const box = el => { const r = el.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom } }
        const figures = [...bar.querySelectorAll('.figure')]
        return {
            viewport: document.documentElement.clientWidth,
            height: window.innerHeight,
            bar: box(bar),
            barOverflow: bar.scrollWidth - bar.clientWidth,
            cut: figures.filter(f => [...f.children].some(c => c.scrollWidth > c.clientWidth + 1)).map(f => f.textContent),
            figures: figures.length,
            badge: document.querySelector('[data-testid="status-alerts"]') && box(document.querySelector('[data-testid="status-alerts"]')),
            padding: parseFloat(getComputedStyle(document.body).paddingBottom),
        }
    }""")


@pytest.mark.parametrize("width", [375, 1280])
def test_the_bar_shows_five_figures_and_the_number_whole(alerting_app, page, width) -> None:  # noqa: F811
    """With every value, twelve warnings and a dry run, the five figures and
    the number are whole, nothing is wider than the screen, and the end of
    the page is clear of the bar."""
    base = alerting_app
    expect = sync_api.expect
    _serve(page, base, {"alerts": [_alert(f"a{i}") for i in range(12)], "dry_run": True})
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(base + "/")

    expect(page.get_by_test_id("status-alerts")).to_contain_text("13", timeout=20_000)
    expect(page.get_by_test_id("status-house")).to_contain_text("8.5 kW")
    expect(page.get_by_test_id("status-solar")).to_contain_text("3.2 kW")
    expect(page.get_by_test_id("status-battery")).to_contain_text("to battery")
    expect(page.get_by_test_id("status-grid")).to_contain_text("from grid")
    expect(page.get_by_test_id("strip")).to_be_visible()
    _shot(page, f"bar-warnings-{width}")
    g = _geometry(page)
    assert g["figures"] == 5, g
    assert g["cut"] == [], g
    assert g["barOverflow"] <= 0, g
    assert g["bar"]["l"] >= 0 and g["bar"]["r"] <= g["viewport"], g
    assert g["badge"]["r"] <= g["viewport"], g
    # The page keeps room for the bar and its strip.
    assert g["padding"] >= g["height"] - g["bar"]["t"] - 1, g


def test_a_house_without_solar_and_batteries_has_no_place_for_them(alerting_app, page) -> None:  # noqa: F811
    base = alerting_app
    expect = sync_api.expect
    _serve(page, base, {"alerts": [], "solar_and_batteries": False})
    page.set_viewport_size({"width": 375, "height": 800})
    page.goto(base + "/")
    expect(page.get_by_test_id("status-house")).to_contain_text("8.5 kW", timeout=20_000)
    expect(page.get_by_test_id("status-solar")).to_have_count(0)
    expect(page.get_by_test_id("status-battery")).to_have_count(0)
    expect(page.get_by_test_id("status-alerts")).to_have_count(0)
    expect(page.get_by_test_id("strip")).to_have_count(0)
    assert _geometry(page)["figures"] == 3
    _shot(page, "bar-no-solar-no-batteries")

    # A tap shows what draws power, the largest first, the baseline as "Everything else".
    page.get_by_test_id("bar-toggle").click()
    expect(page.get_by_test_id("bar-warnings")).to_have_count(0)
    rows = page.get_by_test_id("running-item")
    expect(rows).to_have_count(3)
    expect(rows.nth(0)).to_contain_text("wb")
    expect(rows.nth(0)).to_contain_text("7.4 kW")
    expect(rows.nth(1)).to_contain_text("Heat pump")
    expect(rows.nth(2)).to_contain_text("Everything else")
    expect(page.get_by_test_id("running-now").get_by_role("link", name="All devices")).to_have_attribute("href", "#/devices")
    # A tap outside closes it.
    page.mouse.click(180, 100)
    expect(page.get_by_test_id("bar-sheet")).to_have_count(0)


def test_info_alerts_keep_a_quiet_number_and_no_warning(alerting_app, page) -> None:  # noqa: F811
    """Info alerts are no warning (no strip, no warning number), but the bar
    keeps their number and leads to the Alerts page."""
    base = alerting_app
    expect = sync_api.expect
    info = [_alert("i1", severity="info", title="Car 1 charges slower than set."),
            _alert("i2", severity="info", title="Car 2 charges slower than set.")]
    holder: dict = {"alerts": info}
    _serve(page, base, holder)
    page.set_viewport_size({"width": 375, "height": 800})
    page.goto(base + "/")
    hints = page.get_by_test_id("status-hints")
    expect(hints).to_contain_text("2", timeout=20_000)
    expect(hints).to_contain_text("2 hints")
    expect(page.get_by_test_id("status-alerts")).to_have_count(0)
    expect(page.get_by_test_id("strip")).to_have_count(0)
    geometry = _geometry(page)
    assert geometry["cut"] == [] and geometry["barOverflow"] <= 0
    expect(page.get_by_test_id("home-next")).to_be_visible()
    _shot(page, "bar-info-hints")
    page.get_by_test_id("bar-toggle").click()
    expect(page.get_by_test_id("bar-warnings")).to_have_count(0)
    link = page.get_by_test_id("bar-hints")
    expect(link).to_contain_text("2 hints")
    _shot(page, "bar-info-hints-open")
    link.click()
    expect(page).to_have_url(re.compile(r"#/alerts"))
    expect(page.get_by_test_id("bar-sheet")).to_have_count(0)
    expect(page.get_by_role("heading", name="Active alerts")).to_be_visible()

    # One warning next to them: the warning number counts the warning, the hints stay in the open bar.
    holder["alerts"] = [*info, _alert("w")]
    expect(page.get_by_test_id("status-alerts")).to_contain_text("1", timeout=20_000)
    expect(hints).to_have_count(0)
    page.get_by_test_id("bar-toggle").click()
    expect(page.get_by_test_id("bar-hints")).to_contain_text("2 hints")


def test_a_closed_warning_stays_away_a_new_or_critical_one_comes(alerting_app, page) -> None:  # noqa: F811
    base = alerting_app
    expect = sync_api.expect
    holder: dict = {"alerts": [_alert("a")]}
    _serve(page, base, holder)
    page.set_viewport_size({"width": 375, "height": 800})
    page.goto(base + "/")

    strip = page.get_by_test_id("strip")
    expect(strip).to_contain_text("Heat pump is not responding.", timeout=20_000)
    expect(page.get_by_test_id("strip-announce")).to_contain_text("Heat pump is not responding.")
    page.get_by_test_id("strip-close").click()
    expect(strip).to_have_count(0)
    expect(page.get_by_test_id("status-alerts")).to_contain_text("1")

    # A new one shows as a strip; the closed one does not come back with it.
    holder["alerts"] = [_alert("a"), _alert("b", title="Battery does not follow.")]
    expect(strip).to_contain_text("Battery does not follow.", timeout=20_000)
    expect(strip).not_to_contain_text("Heat pump")
    expect(page.get_by_test_id("status-alerts")).to_contain_text("2")
    page.get_by_test_id("strip-close").click()
    expect(strip).to_have_count(0)

    # The closed one turned critical: red, with its word, and announced.
    holder["alerts"] = [_alert("a", severity="critical"), _alert("b", title="Battery does not follow.")]
    expect(strip).to_contain_text("Critical", timeout=20_000)
    expect(strip).to_contain_text("Heat pump is not responding.")
    expect(strip).to_have_class(re.compile(r"\bdanger\b"))
    _shot(page, "bar-critical-strip")
    expect(page.get_by_test_id("status-alerts")).to_have_class(re.compile(r"\bdanger\b"))
    # A tap on the strip opens the bar, warnings first, the critical one on top.
    strip.click()
    warnings = page.get_by_test_id("bar-warning")
    expect(warnings.first).to_contain_text("Critical")
    expect(warnings.first).to_contain_text("Heat pump")
    expect(strip).to_have_count(0)
    _shot(page, "bar-open-warnings")


def test_a_power_charge_shows_the_running_quarter_of_an_hour(alerting_app, page) -> None:  # noqa: F811
    base = alerting_app
    expect = sync_api.expect
    start = datetime.now(UTC).replace(second=0, microsecond=0)
    start = start.replace(minute=start.minute - start.minute % 15)
    _serve(page, base, {"alerts": [], "power_charges": {
        "interval_start": start.isoformat(), "interval_import_kwh": 0.95, "interval_average_kw": 3.8,
        "month": start.strftime("%Y-%m"), "month_peak_kw": 5.2, "month_peak_at": start.isoformat(),
        "free_kw": 4.1, "thresholds": [{"threshold_kw": 4.1, "excess_per_kwh": 0.12}],
        "peaks": [{"price_per_kw_month": 4.0, "minimum_kw": 2.5}], "allowed_import_w": 4100,
        "planned_import_kw": 3.5, "curtailed": {"hp": 1200},
    }})
    page.set_viewport_size({"width": 375, "height": 800})
    page.goto(base + "/#/plan")
    page.get_by_test_id("bar-toggle").click()

    quarter = page.get_by_test_id("power-charges-now")
    expect(quarter).to_contain_text("From grid, this quarter of an hour", timeout=20_000)
    expect(page.get_by_test_id("quarter-value")).to_have_text("3.8 of 4.1 kW")
    # 0.95 kWh of 1.025: near the limit, in words.
    expect(page.get_by_test_id("quarter-tone")).to_contain_text("near the limit")
    expect(page.get_by_test_id("power-charges-curtailed")).to_contain_text("Heat pump")
    quarter.get_by_test_id("details-toggle").click()
    details = page.get_by_test_id("power-charges-details")
    _shot(page, "bar-open-power-charge")
    for text in ("Peak this month", "5.2 kW", "Without charge up to", "Planned now: 3.5 kW", "Threshold",
                 "Billed at least", "2.5 kW"):
        expect(details).to_contain_text(text)
