"""Browser test: the settings list in groups, tabs, expert settings and connections."""

from __future__ import annotations

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_first_start import _app_in_thread, _free_port, context_options  # noqa: F401

CONFIG = """\
devices:
  - id: grid
    category: meter
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175
  - id: garage
    category: charger
    type: openwb_mqtt
    label: Garage
    chargepoint_id: 1

controller:
  plan_lead_s: 45
"""


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """One app for the tests that only read its settings; a test that
    changes something starts its own."""
    tmp_path = tmp_path_factory.mktemp("settings")
    (tmp_path / "config.yaml").write_text(CONFIG)
    with pytest.MonkeyPatch.context() as monkeypatch, _app_in_thread(tmp_path, monkeypatch) as base:
        yield base


def test_settings_list_tabs_and_expert_settings(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/settings")
    for name in ("My home", "Notifications", "Display", "Connections & backup", "Expert"):
        expect(page.get_by_role("region", name=name, exact=True)).to_be_visible()

    # The devices of the Energy dashboard are chosen on a page of their own,
    # opened from the devices.
    page.get_by_test_id("settings-devices").click()
    page.get_by_test_id("dashboard-devices").get_by_role("link", name="Choose devices").click()
    page.wait_for_url("**/#/settings/energy-dashboard")
    expect(page.get_by_test_id("page-title")).to_have_text("From Home Assistant")
    expect(page.get_by_test_id("dashboard-switch")).to_be_visible()

    # An old link; the fold says how many expert settings are changed, closed.
    page.goto(f"{server}/#/settings/system")
    page.wait_for_url("**/#/settings/planning")
    page.get_by_test_id("settings-tabs").get_by_role("link", name="Control").click()
    fold = page.locator("details.cfg-advanced")
    expect(fold.locator("summary")).to_contain_text("1 changed")
    expect(page.get_by_label("Planning lead (s)")).to_be_hidden()
    fold.locator("summary").click()
    expect(page.get_by_label("Planning lead (s)")).to_have_value("45")


def test_connection_names_the_devices_that_need_it(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/settings/connections")
    mqtt = page.get_by_test_id("connection-mqtt")
    expect(mqtt.get_by_test_id("connection-state")).to_have_text("Not set up")
    expect(mqtt).to_contain_text("Needed by Garage")
    expect(page.get_by_test_id("connection-ocpp")).not_to_contain_text("Needed by")


def test_search_opens_a_setting_where_it_is(server, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/settings")
    box = page.get_by_test_id("settings-search")
    box.fill("planning lead")
    page.get_by_test_id("search-results").get_by_role("link", name="Planning lead").click()
    # It is an expert setting: the fold is open and the setting marked.
    expect(page.get_by_label("Planning lead (s)")).to_be_visible()
    expect(page.locator(".cfg-focus")).to_contain_text("Planning lead")

    page.goto(f"{server}/#/settings")
    box.fill("guest garage")
    page.get_by_test_id("search-results").get_by_role("link", name="Guest car charging").click()
    expect(page.get_by_test_id("section-main").get_by_label("Guest car charging")).to_be_visible()
    expect(page.get_by_test_id("section-connection").get_by_label("Connected through")).to_have_count(0)


def test_checklist_names_what_is_missing_and_can_be_put_aside(tmp_path, monkeypatch, page) -> None:  # noqa: F811
    # A valid configuration: the wallbox needs no broker, only its server.
    (tmp_path / "config.yaml").write_text(
        f"backends:\n  ocpp:\n    port: {_free_port()}\n" + CONFIG.replace("openwb_mqtt", "ocpp").replace(
            "chargepoint_id: 1", "charge_point_id: garage"))
    with _app_in_thread(tmp_path, monkeypatch) as server:
        _checklist(server, page)


def _checklist(server: str, page) -> None:  # noqa: F811
    expect = sync_api.expect
    page.goto(f"{server}/#/settings")
    items = page.get_by_test_id("setup-checklist").get_by_role("listitem")
    expect(items).to_have_count(2)   # no price, a charger without a car
    page.get_by_role("button", name="Put aside: Add your electricity price").click()
    expect(items).to_have_count(1)
    page.reload()
    expect(items).to_have_count(1)
    items.get_by_role("link", name="Add car").click()
    expect(page.get_by_text("New device")).to_be_visible()
    expect(page.get_by_test_id("section-main")).to_contain_text("Capacity")
