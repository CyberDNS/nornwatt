"""Browser test: "Change ID" in a device's expert settings, against the app
running with a real HTTP server — the answer of the rename arrives, the
editor closes and the notice says the new id.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py.  See ``test_savings_ranges.py`` for how to run it locally.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_first_start import _app_in_thread, context_options  # noqa: E402, F401
from test_observe_mode_ui import CONFIG  # noqa: E402


@pytest.fixture
def running_app(tmp_path: Path, monkeypatch) -> Iterator[tuple[str, Path]]:
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)
    with _app_in_thread(tmp_path, monkeypatch) as base:
        yield base, config


def test_change_id_answers_and_the_page_says_so(running_app, page) -> None:  # noqa: F811
    base, config = running_app
    expect = sync_api.expect

    page.goto(base + "/#/settings/devices?device=home_battery&section=expert")
    editor = page.get_by_test_id("change-id")
    editor.get_by_role("button", name="Change ID").click()
    editor.get_by_label("New ID").fill("cellar_battery")
    editor.get_by_role("button", name="Change to cellar_battery").click()

    expect(page.get_by_text("now has the id cellar_battery")).to_be_visible()
    expect(page.get_by_test_id("change-id")).to_have_count(0)   # the editor closed with the form
    assert "id: cellar_battery\n" in config.read_text()

    # The request itself, over the same server: 200 with the new id.
    r = page.request.post(base + "/api/config/devices/cellar_battery/rename",
                          data={"new_id": "home_battery"})
    assert r.status == 200, r.text()
    assert r.json()["device_id"] == "home_battery" and r.json()["ok"] is True
    assert "id: home_battery\n" in config.read_text()
