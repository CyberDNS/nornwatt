"""Browser test: the setup from Home Assistant's Energy dashboard.

What the dashboard describes is mocked (the stand-in for Home Assistant has no
websocket); the devices and tariffs are written by the real application.
"""

from __future__ import annotations

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_first_start import _app_in_thread, context_options, fake_ha  # noqa: F401

SOURCES = [
    {"key": "sensor.grid_kwh", "kind": "grid", "name": None, "sensor": "Grid power", "power": {"entity": "sensor.grid_power"},
     "device_id": None, "price": {"import": 0.3, "import_entity": None, "export": 0.08, "export_entity": None}},
    {"key": "sensor.bat_kwh", "kind": "battery", "name": "Cellar", "sensor": None, "power": {"entity": "sensor.bat_power"},
     "device_id": None, "soc": "sensor.bat_soc", "capacity_kwh": 7.5},
]


def test_a_fresh_house_is_set_up_from_the_energy_dashboard(tmp_path, monkeypatch, fake_ha, page) -> None:  # noqa: F811
    expect = sync_api.expect
    config = tmp_path / "config.yaml"
    config.write_text(f"backends:\n  homeassistant:\n    url: {fake_ha}\n    token: ha-test-token\n")
    with _app_in_thread(tmp_path, monkeypatch) as base:
        page.route("**/api/config/energy_dashboard", lambda r: r.fulfill(
            json={"available": True, "entries": [], "sources": SOURCES}))
        page.goto(base + "/")
        page.get_by_test_id("setup-from-ha").click()
        setup = page.get_by_test_id("source-setup")
        # The first read waits a few seconds for Home Assistant's websocket, which the stand-in lacks.
        expect(setup.get_by_test_id("power-check").first).to_contain_text(
            "Now 420 W, drawing from the grid", timeout=20_000)
        # Only what the dashboard does not know is asked.
        expect(setup.get_by_test_id("setup-missing")).to_have_text(
            "Still needed: Cellar (Max charge power, Max discharge power)")
        add = setup.get_by_role("button", name="Add 2 devices")
        expect(add).to_be_disabled()
        setup.get_by_label("Max charge power").fill("3")
        setup.get_by_label("Max discharge power").fill("2.5")
        add.click()
        expect(page.get_by_role("status").filter(has_text="2 devices added and applied")).to_be_visible(timeout=20_000)
        text = config.read_text()
    for line in ("id: grid_meter", "import_tariff: electricity", "export_tariff: feed_in", "id: cellar",
                 "metered_by: grid_meter", "control: observe", "capacity_kwh: 7.5", "price_per_kwh: 0.3"):
        assert line in text, (line, text)


ENTRIES = [
    {"stat": "sensor.fridge_kwh", "power": None, "name": "Fridge", "keys": ["sensor.fridge_kwh", "fridge"],
     "use": "appliance", "device_id": "fridge", "state": "estimated"},
    {"stat": "sensor.dryer_kwh", "power": "sensor.dryer_w", "name": "Dryer", "keys": ["sensor.dryer_kwh", "dryer"],
     "use": "appliance", "device_id": None, "state": "pending"},
]


def test_the_devices_of_the_dashboard_are_fetched_now(tmp_path, monkeypatch, fake_ha, page) -> None:  # noqa: F811
    expect = sync_api.expect
    config = tmp_path / "config.yaml"
    config.write_text(f"backends:\n  homeassistant:\n    url: {fake_ha}\n    token: ha-test-token\n"
                      "energy_dashboard:\n  import_consumers: true\n")
    with _app_in_thread(tmp_path, monkeypatch) as base:
        status = {"fresh": True, "problem": None, "read_at": None}
        page.route("**/api/config/energy_dashboard", lambda r: r.fulfill(
            json={"available": True, "live": True, "status": status, "entries": ENTRIES, "sources": []}))
        page.route("**/api/config/energy_dashboard/sync", lambda r: r.fulfill(json={
            "reachable": True, "enabled": True, "applied": True, "new": ["Dryer"], "measured": ["Fridge"],
            "changed": [], "gone": [], "not_used": []}))
        page.goto(base + "/#/settings/energy-dashboard")
        rows = page.get_by_test_id("dashboard-entries")
        expect(rows).to_contain_text("Estimated from its energy meter. Add its power sensor", timeout=20_000)
        expect(rows).to_contain_text("Not running yet")
        page.get_by_test_id("dashboard-fetch").click()
        expect(page.get_by_test_id("dashboard-fetched")).to_have_text(
            "New: Dryer; measured now instead of estimated: Fridge.")
