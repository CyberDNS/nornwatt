"""Browser test: the Details fold under "What it saved" on the group pages
(Cars, Heating & cooling, Appliances) and its absence on All devices.

The fold only appears when the savings groups say what their devices do in
the comparison house.  The real app runs a wallbox and a thermostat-driven
heat pump, so Cars and Heating & cooling get real groups with real behaviour
lines.  No real configuration gives the Appliances page a savings group (a
device with a threshold is always heating or cooling, and a switch only
switches), so for that page alone the status and the savings groups are
extended in the browser with one planned appliance.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py (one error when asked for, one skip under --slow).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_first_start import _app_in_thread, _free_port, context_options, fake_ha  # noqa: F401

CONFIG = """\
backends:
  homeassistant:
    url: HA_URL
    token: ha-test-token
  ocpp:
    port: OCPP_PORT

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
  - id: garage
    category: charger
    type: ocpp
    label: Garage
    charge_point_id: garage
    params: { default_vehicle: car }
  - id: car
    category: vehicle
    type: homeassistant_vehicle
    label: Family car
    capabilities:
      soc_pct: { entity: sensor.car_soc }
    params: { capacity_kwh: 60 }
  - id: heatpump
    category: thermal_load
    type: homeassistant_thermal
    label: Heat pump
    controlled_by: heatpump_plug
    capabilities:
      temperature_c: { entity: sensor.living_room_temperature }
    params:
      bottom_threshold: 19.0
      top_threshold: 21.0
      active_rate_per_h: 0.4
      drift_rate_per_h: 0.2
  - id: heatpump_plug
    category: switch
    type: homeassistant_switch
    capabilities:
      switch: { entity: switch.heatpump }
    params: { rated_power_w: 2000 }
"""

APPLIANCE = "dryer"
APPLIANCE_GROUP = {
    "id": APPLIANCE, "kind": "device", "label": "Dryer", "unit": "°C",
    "bottom_threshold": 18.0, "top_threshold": 20.5,
    "baseline": [{"device_id": APPLIANCE, "label": "Dryer", "setting": None,
                  "text": "runs whenever it is switched on"}],
}


@pytest.fixture
def app(tmp_path: Path, monkeypatch, fake_ha: str) -> Iterator[str]:  # noqa: F811
    (tmp_path / "config.yaml").write_text(CONFIG.replace("OCPP_PORT", str(_free_port())).replace("HA_URL", fake_ha))
    with _app_in_thread(tmp_path, monkeypatch) as base:
        yield base


def _with_appliance(route) -> None:
    """Add one planned appliance and its savings group to the answers."""
    resp = route.fetch()
    body = resp.json()
    url = route.request.url
    if "/api/status" in url:
        body["devices"].append({
            "device_id": APPLIANCE, "label": "Dryer", "category": "consumer", "purpose": "appliance",
            "power_w": 0.0, "soc_pct": None, "available": True, "is_virtual": False,
            "control": "active", "control_targets": [APPLIANCE], "controlled_by": None, "controls": [],
        })
    else:
        body["groups"] = [*body.get("groups", []), APPLIANCE_GROUP]
    route.fulfill(response=resp, json=body)


def _check_fold(page, path: str, behaviour: str) -> None:
    """Closed on arrival, the behaviour line behind "Details"."""
    expect = sync_api.expect
    # The fold is remembered per browser (one id on every page): start closed.
    page.goto(path)
    page.evaluate("localStorage.clear()")
    page.reload()
    saved = page.locator('[data-details="savings.device"]')
    expect(saved).to_be_visible(timeout=15_000)
    toggle = saved.get_by_test_id("details-toggle")
    expect(toggle).to_have_text("Details")
    expect(page.get_by_test_id("device-savings-profile")).to_have_count(0)
    toggle.click()
    expect(page.get_by_test_id("device-savings-profile")).to_contain_text(behaviour)
    expect(toggle).to_have_text("Hide details")


def test_details_fold_on_group_pages_and_none_on_all_devices(app, page) -> None:
    expect = sync_api.expect
    _check_fold(page, app + "/#/cars", "charges at once when the car is plugged in")
    _check_fold(page, app + "/#/heating", "a plain thermostat")

    # The appliance is only added in the browser, to the status the page
    # reads (the live stream would replace it) and to the savings groups.
    page.route("**/api/stream*", lambda r: r.abort())
    page.route("**/api/status*", _with_appliance)
    page.route("**/api/savings?*", _with_appliance)
    _check_fold(page, app + "/#/appliances", "runs whenever it is switched on")

    # All devices: the answer line and the groups, but no savings and no fold.
    page.goto(app + "/#/devices")
    expect(page.get_by_test_id("answer-line")).to_be_visible(timeout=15_000)
    expect(page.get_by_test_id("devices-groups")).to_be_visible()
    expect(page.get_by_test_id("details-toggle")).to_have_count(0)
