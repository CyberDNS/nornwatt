"""Alerts of a running application (#67): the health checks see its devices,
the API and the status payload show the alerts, the history is stored."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from nornwatt.server import Application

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
    host: 127.0.0.1:9          # nothing listens here
    profile: iskra_mt175
  - id: plug
    category: consumer
    type: tasmota
    host: 127.0.0.1:9
    profile: energy
    metered_by: grid_meter

optimizer:
  horizon_hours: 4

alerts:
  unavailable_after_min: 0.0001
  ignore_devices: [plug]
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
async def running(tmp_path: Path, monkeypatch) -> AsyncIterator[tuple[Application, httpx.AsyncClient, Path]]:
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)
    monkeypatch.setenv("NORNWATT_PORT", str(_free_port()))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    app = Application(config_path=config, db_path=tmp_path / "data" / "history.db")
    await app.start()
    transport = httpx.ASGITransport(app=app._api, client=("127.0.0.1", 1))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client, config
    finally:
        await app.stop()


async def _ticks(app: Application, n: int = 2) -> None:
    await app._first_poll_done.wait()
    for _ in range(n):
        await app._alerts.tick()
        await asyncio.sleep(0.02)        # longer than unavailable_after_min


async def test_an_unreachable_device_is_an_alert_in_the_api_and_the_status(running) -> None:
    app, client, _config = running
    await _ticks(app)

    alerts = (await client.get("/api/alerts")).json()

    [alert] = alerts["active"]
    assert alert["key"] == "device_unavailable.grid_meter"
    assert alert["title"] == "Grid meter is not responding"
    assert (alert["severity"], alert["device_id"], alert["link"]) == (
        "warning", "grid_meter", "/devices/grid_meter")
    assert alert["active"] is True and alert["cleared_at"] is None
    assert (alerts["count"], alerts["severity"], alerts["history"]) == (1, "warning", [])
    keys = {d["key"] for d in alerts["catalog"]}
    assert {"device_unavailable.grid_meter", "planning", "control_released"} <= keys
    assert "device_unavailable.plug" not in keys          # ignore_devices
    # A dry run keeps its alerts to itself.
    assert alerts["channels"] == {"homeassistant": None, "push": None, "mqtt": False}

    status = (await client.get("/api/status")).json()
    assert [a["key"] for a in status["alerts"]["active"]] == ["device_unavailable.grid_meter"]
    assert status["alerts"]["count"] == 1


async def test_a_cleared_alert_moves_to_the_history(running) -> None:
    app, client, config = running
    await _ticks(app)
    assert app._alerts.registry.active

    # The meter is taken out of the checks: its alert clears (after its delay).
    config.write_text(CONFIG.replace("[plug]", "[plug, grid_meter]"))
    await app.reload_config()
    for alert in app._alerts.registry.active:
        alert.clear_after_s = 0.0
        alert.last_seen = alert.since
    await _ticks(app, 1)

    alerts = (await client.get("/api/alerts")).json()
    assert alerts["active"] == []
    [past] = alerts["history"]
    assert past["key"] == "device_unavailable.grid_meter" and past["cleared_at"] is not None


async def test_active_alerts_are_taken_over_at_the_next_start(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)
    monkeypatch.setenv("NORNWATT_PORT", str(_free_port()))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    first = Application(config_path=config, db_path=tmp_path / "data" / "history.db")
    await first.start()
    try:
        await _ticks(first)
        [alert] = first._alerts.registry.active
    finally:
        await first.stop()

    second = Application(config_path=config, db_path=tmp_path / "data" / "history.db")
    await second.start()
    try:
        [restored] = second._alerts.registry.active
        assert (restored.key, restored.since) == (alert.key, alert.since.replace(microsecond=0))
    finally:
        await second.stop()


async def test_a_broken_configuration_is_a_critical_alert(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("devices:\n  - id: x\n    category: meter\n    type: no_such_type\n")
    monkeypatch.setenv("NORNWATT_PORT", str(_free_port()))
    app = Application(config_path=config, db_path=tmp_path / "data" / "history.db")
    await app.start()
    try:
        await app._alerts.tick()
        [alert] = app._alerts.registry.active
        assert (alert.key, alert.severity.value) == ("configuration_needed", "critical")
        assert "no_such_type" in alert.message

        config.write_text(CONFIG)
        await app.reload_config()
        await app._first_poll_done.wait()
        await app._alerts.tick()
        assert "configuration_needed" not in {a.key for a in app._alerts.registry.active}
    finally:
        await app.stop()


async def test_alerts_section_is_validated(running) -> None:
    _app, client, _config = running
    schema = (await client.get("/api/config/schema")).json()
    section = next(s for s in schema["sections"] if s["name"] == "alerts")
    assert section["fields"]["push"]["fields"]["target"]["widget"] == "notify_target"
    assert section["fields"]["homeassistant"]["fields"]["min_severity"]["default"] == "warning"
    assert section["fields"]["push"]["fields"]["min_severity"]["default"] == "critical"

    listing = (await client.get("/api/config/file")).json()
    bad = await client.put("/api/config/sections/alerts", json={
        "value": {"push": {"min_severity": "urgent"}}, "revision": listing["revision"]})
    assert bad.status_code == 422 and "urgent" in bad.text
    assert (await client.get("/api/config/notify_targets")).json() == []   # no Home Assistant here
