"""Browser test: the device self-test (#218) — the last result on the device
page, and the note in the hand-over confirmation.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py (one error when asked for, one skip under --slow).  See ``test_savings_ranges.py`` for how to run it locally.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

# The app-in-a-thread and browser fixtures of the first-start test.
from test_first_start import _app_in_thread, context_options, run_async  # noqa: F401

from nornwatt.core.self_test import SelfTest, StepContext, battery_steps
from nornwatt.storage.sqlite import SqliteStorageBackend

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
  - id: home_battery
    category: battery
    label: Home battery
    type: modbus
    profile: sma_sunny_boy_storage
    host: 127.0.0.1:9
    metered_by: grid_meter
    params:
      capacity_kwh: 7.4
      max_charge_kw: 3.0
      max_discharge_kw: 3.0
    control: observe
"""


def _failed_test() -> SelfTest:
    """Hold passes, charge and discharge go the wrong way (a reversed sign)."""
    t0 = datetime.now(UTC) - timedelta(hours=1)
    test = SelfTest("home_battery", "battery", battery_steps(3.0, 3.0), started_at=t0)
    ctx = StepContext(soc_pct=50.0, house_load_w=2000.0)
    now, sent, command = t0, None, None
    while True:
        if command is not None:
            sent = (command.token, command.setpoint_w, now)
        measured = -(command.setpoint_w if command is not None else 0.0)
        command = test.tick(now, ctx, measured_w=measured, measured_at=now, sent=sent)
        if command is None:
            return test
        now += timedelta(seconds=5)


async def _store(db: Path, test: SelfTest) -> None:
    storage = SqliteStorageBackend(db)
    await storage.start()
    await storage.save_self_test(None, test.device_id, test.started_at, test.finished_at,
                                 test.to_dict())
    await storage.stop()


@pytest.fixture
def tested_app(tmp_path: Path, monkeypatch) -> Iterator[str]:
    (tmp_path / "config.yaml").write_text(CONFIG)
    (tmp_path / "data").mkdir()
    run_async(_store(tmp_path / "data" / "history.db", _failed_test()))
    with _app_in_thread(tmp_path, monkeypatch) as base:
        yield base


def test_the_device_page_shows_the_last_self_test(tested_app, page) -> None:  # noqa: F811
    expect = sync_api.expect

    page.goto(tested_app + "/#/devices/home_battery")
    # The page knows the device only from the first status that lists it,
    # which takes a while when the machine is busy (other e2e tests before).
    expect(page.get_by_test_id("device-control")).to_be_visible(timeout=30_000)
    panel = page.get_by_test_id("self-test")
    expect(panel.get_by_test_id("self-test-result")).to_have_text("Failed")
    expect(panel.get_by_test_id("self-test-start")).to_have_text("Test again")
    steps = panel.get_by_test_id("self-test-steps")
    expect(steps.locator('tr[data-step="hold"]')).to_contain_text("Passed")
    expect(steps.locator('tr[data-step="charge"]')).to_contain_text(
        "Wrong direction: it discharged when told to charge")

    # Handing it over still works, but the confirmation says it failed.
    control = page.get_by_test_id("device-control")
    control.get_by_test_id("control-switch").click()
    expect(control.get_by_test_id("control-test-note")).to_contain_text(
        "failed its last self-test (charge, discharge)")
    expect(control.get_by_test_id("control-confirm")).not_to_contain_text("stops sending commands")

    # A dry run sends nothing: the test is refused with the reason.
    panel.get_by_test_id("self-test-start").click()
    expect(panel).to_contain_text("dry-run")
