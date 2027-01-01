"""Browser test: a switch's learned power while on (plugins/learned/on_power)
on the device page and in its settings, and the hint for a power sensor that
is not bound.  Status and learned data are mocked; the rest is the real app.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py (one error when asked for, one skip under --slow).  ``NORNWATT_SHOTS=<dir>`` also saves screenshots there.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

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
  - id: cooler_plug
    category: switch
    label: Cooler plug
    type: homeassistant_switch
    metered_by: grid_meter
    capabilities:
      switch: { entity: switch.cooler_plug }
      power_w: { entity: sensor.cooler_plug_power }
    params: { rated_power_w: 150 }
  - id: lamp_plug
    category: switch
    label: Lamp plug
    type: homeassistant_switch
    metered_by: grid_meter
    capabilities:
      switch: { entity: switch.lamp_plug }
    params: { rated_power_w: 60 }
"""

LEARNED = {
    "id": "on_power:cooler_plug", "kind": "on_power", "category": "switched",
    "device_id": "cooler", "switch_id": "cooler_plug", "label": "Cooler plug",
    "status": "learned", "last_error": None,
    "entities": {"switch": "switch.cooler_plug", "power": ["sensor.cooler_plug_power"]},
    "settle_min": 3.0, "tail_min": 1.0,
    "power_w": 182.0, "source": "learned", "in_use": True, "configured_w": 150.0,
    "learned_w": 182.0, "low_w": 176.0, "high_w": 189.0, "on_hours": 6.4, "runs": 15,
    "fitted_at": "2026-12-18T14:02:00+00:00", "min_on_hours": 2.0, "min_runs": 3,
    "recent_runs": [
        {"start": f"2026-12-{d:02d}T{h:02d}:00:00+00:00", "end": f"2026-12-{d:02d}T{h:02d}:40:00+00:00",
         "running_h": 0.6, "median_w": 182 + ((d * 7 + h) % 9) - 4}
        for d in (16, 17, 18) for h in (2, 9, 14, 20, 23)
    ],
}

def _dev(did, cat, label, **kw):
    base = {"device_id": did, "label": label, "category": cat, "power_w": 183.0, "soc_pct": None,
            "forced_charge_w": None, "available": True, "timestamp": "2026-12-18T15:00:00+00:00",
            "is_virtual": False, "purpose": None, "controlled_by": None, "controls": [],
            "control": "active", "control_targets": [], "forecast_power_w": None,
            "calculated_from": None, "unbound_power_sensor": None}
    base.update(kw)
    return base

def _mock(pg) -> None:
    """Status with a switched cooler and a plug whose power sensor is not
    bound, and the cooler plug's learned power while on."""
    def status(route) -> None:
        resp = route.fetch()
        data = resp.json()
        mine = ("cooler", "cooler_plug", "lamp_plug")
        data["devices"] = [d for d in data.get("devices", []) if d["device_id"] not in mine] + [
            _dev("cooler", "thermal_load", "Cooler", controlled_by="cooler_plug",
                 control_targets=["cooler"]),
            _dev("cooler_plug", "switch", "Cooler plug", controls=["cooler"]),
            _dev("lamp_plug", "switch", "Lamp plug", power_w=58.0,
                 unbound_power_sensor="sensor.lamp_plug_power"),
        ]
        route.fulfill(response=resp, json=data)

    def learned(route) -> None:
        url = route.request.url
        route.fulfill(json=[LEARNED] if "cooler" in url or "summary" in url else [])

    pg.route("**/api/stream*", lambda r: r.abort())   # status comes from the poll
    pg.route("**/api/status", status)
    pg.route("**/api/learned*", learned)


SHOTS = Path(os.environ["NORNWATT_SHOTS"]) if os.environ.get("NORNWATT_SHOTS") else None


def _shot(target, name: str) -> None:
    if SHOTS is not None:
        target.screenshot(path=str(SHOTS / name))


def test_learned_power_while_on_and_unbound_sensor(tmp_path: Path, monkeypatch, page) -> None:  # noqa: F811
    expect = sync_api.expect
    (tmp_path / "config.yaml").write_text(CONFIG)
    with _app_in_thread(tmp_path, monkeypatch) as base:
        _mock(page)
        page.goto(base + "/#/devices/cooler")
        # What was learned is behind Details of its panel.
        page.locator("#learned").get_by_test_id("details-toggle").click(timeout=20_000)
        learned = page.get_by_test_id("on-power")
        expect(learned.get_by_test_id("on-power-learned")).to_have_text("182 W", timeout=20_000)
        expect(learned).to_contain_text("from 6.4 h on in 15 runs")
        expect(learned.get_by_test_id("on-power-used")).to_have_text("182 W")
        expect(page.locator("#learned")).to_contain_text("Learned value in plan")
        _shot(page.locator("#learned"), "device-learned.png")

        page.goto(base + "/#/devices/lamp_plug")
        hint = page.get_by_test_id("unbound-power-sensor")
        expect(hint).to_contain_text("sensor.lamp_plug_power", timeout=20_000)
        _shot(page.locator(".device-now"), "unbound-hint.png")

        page.set_viewport_size({"width": 1280, "height": 3000})
        page.goto(base + "/#/settings/devices?device=cooler_plug")
        page.get_by_test_id("section-main").get_by_role("button", name="Plug").click()
        field = page.get_by_test_id("on-power-hint")
        expect(field).to_contain_text("Learned: 182 W", timeout=20_000)
        expect(page.get_by_text("Power while on (W), optional")).to_be_visible()
        page.wait_for_timeout(300)
        _shot(field.locator("xpath=.."), "settings.png")
