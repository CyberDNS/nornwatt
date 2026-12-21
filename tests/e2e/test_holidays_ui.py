"""Browser test: Settings → People, public holidays chosen by country and region name.

Serves the real frontend (the house of test_time_sections) and answers the
config, the list of places and the holiday preview from the real code
(core/ev/public_holidays):

* a person stored with codes shows the country and region by name, and the
  coming holidays of that choice;
* picking a country by name (typed in part) saves its code, without the
  region of the country before, and lists that country's holidays;
* a stored region the country does not have is reported at the field.

With ``NORNWATT_SCREENSHOTS=<dir>`` the steps are saved as PNG.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import page  # noqa: F401
from test_time_sections import server  # noqa: F401

from nornwatt.core.ev import public_holidays as ph
from nornwatt.server.config_api import config_schema

SHOTS = os.environ.get("NORNWATT_SCREENSHOTS")


def _setup_api(page, person: dict) -> list[dict]:  # noqa: F811
    """Route the config and holiday API with one stored *person*; returns the
    saved ``household`` sections."""
    state = {"section": {"people": [person]}, "revision": 1}
    saved: list[dict] = []
    schema = config_schema()

    def handle(route) -> None:
        req = route.request
        url = urlparse(req.url.split("#")[0])
        path = url.path.split("/api/", 1)[1]
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if path == "config/file":
            route.fulfill(json={"revision": str(state["revision"]), "devices": [], "imported": [],
                                "tariffs": [], "forecasts": [], "sections": {"household": state["section"]}})
        elif path == "config/schema":
            route.fulfill(json=schema)
        elif path == "config/validate":
            value = json.loads(req.post_data or "{}").get("value") or {}
            errors = ph.config_errors(value.get("people"))
            route.fulfill(json={"ok": not errors, "errors": errors, "other_problems": []})
        elif path == "config/sections/household":
            body = json.loads(req.post_data or "{}")
            saved.append(body["value"])
            state["section"] = body["value"]
            state["revision"] += 1
            route.fulfill(json={"ok": True, "revision": str(state["revision"])})
        elif path == "calendar/holiday-places":
            route.fulfill(json={"locale": "en", "countries": [
                {"code": c, "name": n, "regions": [{"code": r, "name": m} for r, m in ph.regions(c).items()]}
                for c, n in ph.countries().items()]})
        elif path == "calendar/holiday-preview":
            country, region = query.get("country"), query.get("region")
            route.fulfill(json={
                "country": country, "region": region, "region_code": ph.region_code(country, region),
                "country_name": ph.country_name(country) if ph.country_code(country) else None,
                "region_name": ph.region_name(country, region) if ph.region_code(country, region) else None,
                "problem": ph.problem(country, region),
                "holidays": [{"date": d.isoformat(), "name": n}
                             for d, n in ph.next_holidays(country, region, date.today())],
            })
        else:
            route.fallback()

    page.route("**/api/**", handle)
    return saved


def _shot(page, name: str) -> None:  # noqa: F811
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=True)


def _editor(page):  # noqa: F811
    return page.get_by_test_id("holiday-place")


def test_a_stored_country_and_region_show_by_name_with_their_holidays(server, page) -> None:  # noqa: F811
    _setup_api(page, {"id": "alex", "name": "Alex", "holiday_country": "DE", "holiday_region": "BY"})
    page.goto(f"{server}/#/settings/people")
    editor = _editor(page)
    sync_api.expect(editor.get_by_role("combobox", name="Public holidays of")).to_have_value("Germany")
    sync_api.expect(editor.get_by_label("Region")).to_have_value("BY")
    sync_api.expect(editor.get_by_label("Region").locator("option:checked")).to_have_text("Bavaria")
    preview = editor.get_by_test_id("holiday-preview")
    sync_api.expect(preview).to_contain_text("Next public holidays in Germany, Bavaria")
    first = ph.next_holidays("DE", "BY", date.today())[0][1]
    sync_api.expect(preview).to_contain_text(first)
    _shot(page, "holidays-germany-bavaria")


def test_picking_a_country_by_name_saves_its_code(server, page) -> None:  # noqa: F811
    saved = _setup_api(page, {"id": "alex", "name": "Alex", "holiday_country": "DE", "holiday_region": "BY"})
    page.goto(f"{server}/#/settings/people")
    editor = _editor(page)
    box = editor.get_by_role("combobox", name="Public holidays of")
    box.click()
    box.fill("lux")
    editor.get_by_role("option", name="Luxembourg").click()
    sync_api.expect(box).to_have_value("Luxembourg")
    sync_api.expect(editor.get_by_label("Region")).to_have_count(0)      # no regions
    sync_api.expect(editor.get_by_test_id("holiday-preview")).to_contain_text("Next public holidays in Luxembourg")
    _shot(page, "holidays-luxembourg")
    page.get_by_role("button", name="Save and apply").click()
    page.wait_for_function("() => document.querySelector('.cfg-actions')?.textContent.includes('No changes')")
    assert saved[-1]["people"] == [{"id": "alex", "name": "Alex", "holiday_country": "LU"}]


def test_a_region_of_another_country_is_reported(server, page) -> None:  # noqa: F811
    _setup_api(page, {"id": "alex", "holiday_country": "DE", "holiday_region": "ZH"})
    page.goto(f"{server}/#/settings/people")
    sync_api.expect(_editor(page).get_by_test_id("holiday-problem")).to_contain_text(
        "'ZH' is not a region of Germany")
    _shot(page, "holidays-wrong-region")
