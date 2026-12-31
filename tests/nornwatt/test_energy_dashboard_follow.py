"""Following Home Assistant's Energy dashboard: ids that stay, the watcher that
takes a change over without a restart, the button that fetches it now."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from helpers.fake_ha_client import FakeHAClient

from nornwatt.config.yaml import YamlConfigLoader
from nornwatt.core.device_model import Capability, DeviceCategory, DeviceSpec
from nornwatt.loader.energy_dashboard import (
    CACHE_FILE,
    IDS_FILE,
    DashboardStatus,
    add_dashboard_consumers,
    dashboard_entries,
    dashboard_sources,
    import_energy_dashboard,
)
from nornwatt.server.app import dashboard_watch
from nornwatt.server.app.dashboard_watch import DashboardWatchMixin

CONFIG = """\
energy_dashboard:
  import_consumers: true
devices:
  wallbox:
    category: consumer
    type: homeassistant_sensor
    capabilities:
      power_w: {entity: sensor.wallbox_power}
"""


def _entry(stat: str, name: str, rate: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"stat_consumption": stat, "name": name, **({"stat_rate": rate} if rate else {}), **extra}


def _prefs(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"energy_sources": [], "device_consumption": list(entries)}


FRIDGE = _entry("sensor.fridge_energy", "Fridge")
DRYER = _entry("sensor.dryer_energy", "Dryer", "sensor.dryer_power")


class _App(DashboardWatchMixin):
    """What the watcher needs of the application; a reload builds the
    dashboard's devices like ``_build_runtime`` does."""

    def __init__(self, tmp_path: Path, ha: FakeHAClient, text: str = CONFIG) -> None:
        self._config_path = tmp_path / "config.yaml"
        self._config_path.write_text(text)
        self._config_text = text
        self._config_problems: list[str] = []
        self._build_ctx = type("Ctx", (), {"ha_client": ha, "data_dir": tmp_path / "data"})()
        self._reload_lock = asyncio.Lock()
        self._dashboard_status = DashboardStatus()
        self._dashboard_lock = asyncio.Lock()
        self._dashboard_empty_reads = 0
        self._device_forecast_providers: dict[str, Any] = {}
        self.reloads = 0

    async def build(self) -> None:
        cfg = YamlConfigLoader(self._config_path).load_text(self._config_text)
        await import_energy_dashboard(cfg, self._build_ctx.ha_client, self._build_ctx.data_dir,
                                      self._dashboard_status)
        self._cfg = cfg

    async def reload_config(self, *, running: bool = False) -> None:
        assert running
        async with self._reload_lock:
            self.reloads += 1
            await self.build()

    def imported(self) -> dict[str, DeviceSpec]:
        return {s.id: s for s in self._cfg.devices.values() if s.energy_dashboard}


async def _started(tmp_path: Path, prefs: dict[str, Any] | None, text: str = CONFIG) -> tuple[_App, FakeHAClient]:
    ha = FakeHAClient()
    ha.energy_prefs = prefs
    app = _App(tmp_path, ha, text)
    await app.build()
    return app, ha


async def _two_rounds(app: _App) -> None:
    """Two looks of the watcher: a difference is taken over at the second."""
    for _ in range(2):
        found = await app._dashboard_check()
        if found is not None and found == getattr(app, "_pending", None):
            await app._dashboard_take_over()
            found = None
        app._pending = found


# ── ids ────────────────────────────────────────────────────────────────────


async def test_a_meter_only_device_keeps_its_id_when_it_gets_a_power_sensor(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE))
    assert app.imported()["fridge"].bound_entity(Capability.POWER_W) is None

    ha.energy_prefs = _prefs(_entry("sensor.fridge_energy", "Fridge", "sensor.fridge_power"))
    await _two_rounds(app)

    assert app.reloads == 1
    assert app.imported()["fridge"].bound_entity(Capability.POWER_W) == "sensor.fridge_power"


async def test_a_renamed_device_keeps_its_id(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE))
    ha.energy_prefs = _prefs(_entry("sensor.fridge_energy", "Kitchen fridge"))
    await _two_rounds(app)
    assert app.reloads == 1
    assert {i: s.label for i, s in app.imported().items()} == {"fridge": "Kitchen fridge"}


async def test_two_devices_of_the_same_name_keep_their_ids_in_another_order(tmp_path) -> None:
    a, b = _entry("sensor.lamp_a", "Lamp"), _entry("sensor.lamp_b", "Lamp")
    app, ha = await _started(tmp_path, _prefs(a, b))
    ids = {s.energy_dashboard: i for i, s in app.imported().items()}
    assert ids == {"sensor.lamp_a": "lamp", "sensor.lamp_b": "lamp_2"}

    ha.energy_prefs = _prefs(b, a)
    await _two_rounds(app)
    # The same devices: nothing is taken over, and a restart keeps the ids.
    assert app.reloads == 0
    await app.build()
    assert {s.energy_dashboard: i for i, s in app.imported().items()} == ids


async def test_names_without_latin_letters_get_ids_that_stay(tmp_path) -> None:
    a, b = _entry("sensor.a", "冷蔵庫"), _entry("sensor.b", "洗濯機")
    app, ha = await _started(tmp_path, _prefs(a, b))
    ids = {s.energy_dashboard: i for i, s in app.imported().items()}
    assert sorted(ids.values()) == ["consumer", "consumer_2"]
    ha.energy_prefs = _prefs(b)
    await app.build()
    assert {s.energy_dashboard: i for i, s in app.imported().items()} == {"sensor.b": ids["sensor.b"]}


async def test_a_removed_device_keeps_its_id_reserved(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(_entry("sensor.lamp_a", "Lamp")))
    ha.energy_prefs = _prefs(_entry("sensor.lamp_b", "Lamp"))
    await app.build()
    assert list(app.imported()) == ["lamp_2"]
    ha.energy_prefs = _prefs(_entry("sensor.lamp_a", "Lamp"), _entry("sensor.lamp_b", "Lamp"))
    await app.build()
    assert {s.energy_dashboard: i for i, s in app.imported().items()} == {
        "sensor.lamp_a": "lamp", "sensor.lamp_b": "lamp_2"}


async def test_an_existing_installation_keeps_the_ids_it_runs_with(tmp_path) -> None:
    # Before the id memory: ids from the names, in the order of the copy read last.
    data = tmp_path / "data"
    data.mkdir()
    (data / CACHE_FILE).write_text(json.dumps(_prefs(_entry("sensor.lamp_b", "Lamp"), _entry("sensor.lamp_a", "Lamp"))))
    # The dashboard now answers in another order.
    app, _ha = await _started(tmp_path, _prefs(_entry("sensor.lamp_a", "Lamp"), _entry("sensor.lamp_b", "Lamp")))
    assert {s.energy_dashboard: i for i, s in app.imported().items()} == {
        "sensor.lamp_b": "lamp", "sensor.lamp_a": "lamp_2"}
    assert json.loads((data / IDS_FILE).read_text())["ids"] == {"sensor.lamp_b": "lamp", "sensor.lamp_a": "lamp_2"}


def test_without_the_memory_ids_are_made_as_before() -> None:
    cfg = YamlConfigLoader(Path("config.yaml")).load_text(CONFIG)
    assert add_dashboard_consumers(cfg, _prefs(_entry("sensor.x", "Wallbox")), {}) == ["wallbox_2"]


# ── the watcher ────────────────────────────────────────────────────────────


async def test_a_new_device_is_taken_over_once_after_several_edits(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE))
    ha.energy_prefs = _prefs(FRIDGE, _entry("sensor.dryer_energy", "Dryer"))
    assert await app._dashboard_check() is not None
    # Another edit before it settled: the first one is not taken over alone.
    ha.energy_prefs = _prefs(FRIDGE, DRYER)
    await _two_rounds(app)
    assert app.reloads == 1
    assert app.imported()["dryer"].bound_entity(Capability.POWER_W) == "sensor.dryer_power"
    # Nothing left to do afterwards.
    await _two_rounds(app)
    assert app.reloads == 1


async def test_a_removed_device_goes(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE, DRYER))
    ha.energy_prefs = _prefs(FRIDGE)
    await _two_rounds(app)
    assert list(app.imported()) == ["fridge"]


async def test_other_changes_of_the_dashboard_do_nothing(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE, DRYER))
    ha.energy_prefs = {"energy_sources": [{"type": "solar", "stat_energy_from": "sensor.pv"}],
                       "device_consumption": [DRYER, FRIDGE]}
    await _two_rounds(app)
    assert app.reloads == 0


async def test_a_left_out_device_stays_out_and_one_set_up_by_hand_wins(tmp_path) -> None:
    text = CONFIG.replace("  import_consumers: true\n", "  import_consumers: true\n  exclude: [sensor.fridge_energy]\n")
    app, ha = await _started(tmp_path, _prefs(DRYER), text)
    ha.energy_prefs = _prefs(DRYER, FRIDGE, _entry("sensor.wallbox_energy", "Wallbox", "sensor.wallbox_power"))
    await _two_rounds(app)
    assert app.reloads == 0
    assert list(app.imported()) == ["dryer"]
    states = {e["name"]: e["state"] for e in dashboard_entries(
        ha.energy_prefs, app._cfg.energy_dashboard, app._cfg.devices.values())}
    assert states == {"Dryer": "measured", "Fridge": "left_out", "Wallbox": "own"}


async def test_a_dashboard_not_readable_at_the_start_is_read_later(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE))
    ha.energy_prefs = None   # Home Assistant does not answer at the next start
    await app.build()
    assert list(app.imported()) == ["fridge"]           # the cached copy
    assert app.dashboard_status()["fresh"] is False
    assert app.dashboard_status()["problem"] == "unreachable"

    ha.energy_prefs = _prefs(FRIDGE)                   # back, unchanged
    await _two_rounds(app)
    assert app.reloads == 0
    assert app.dashboard_status()["fresh"] is True

    ha.energy_prefs = None
    await app.build()
    ha.energy_prefs = _prefs(FRIDGE, DRYER)            # back, with a new device
    await _two_rounds(app)
    assert app.reloads == 1
    assert sorted(app.imported()) == ["dryer", "fridge"]
    assert app.dashboard_status()["fresh"] is True


async def test_an_empty_answer_removes_nothing_until_it_stays(tmp_path, monkeypatch) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE))
    ha.energy_prefs = _prefs()
    await app.build()                                   # a start while HA answers empty
    assert list(app.imported()) == ["fridge"]
    assert app.dashboard_status()["problem"] == "empty"
    await _two_rounds(app)
    assert app.reloads == 0 and list(app.imported()) == ["fridge"]
    # Still empty at the third look in a row: believed.
    await _two_rounds(app)
    assert app.reloads == 1
    assert app.imported() == {}


async def test_the_watch_loop_takes_a_difference_over_once(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(dashboard_watch, "POLL_S", 0.0)
    monkeypatch.setattr(dashboard_watch, "QUIET_S", 0.0)
    app, ha = await _started(tmp_path, _prefs(FRIDGE))
    ha.energy_prefs = _prefs(FRIDGE, DRYER)
    task = asyncio.create_task(app._dashboard_watch())
    try:
        async with asyncio.timeout(2):
            while app.reloads == 0:
                await asyncio.sleep(0.01)
        for _ in range(20):
            await asyncio.sleep(0)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert app.reloads == 1


async def test_the_watcher_waits_for_a_reload_under_way(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE))
    ha.energy_prefs = _prefs(FRIDGE, DRYER)
    async with app._reload_lock:
        assert await app._dashboard_take_over() is False
    assert app.reloads == 0


async def test_nothing_is_watched_without_the_switch(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE), CONFIG.replace("true", "false"))
    ha.energy_prefs = _prefs(FRIDGE, DRYER)
    await _two_rounds(app)
    assert app.reloads == 0


# ── the button ─────────────────────────────────────────────────────────────


async def test_fetch_now_says_what_came_of_it(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE, _entry("sensor.old", "Old lamp")))
    ha.energy_prefs = _prefs(
        _entry("sensor.fridge_energy", "Fridge", "sensor.fridge_power"), DRYER,
        _entry("sensor.wallbox_energy", "Wallbox", "sensor.wallbox_power"))
    got = await app.sync_energy_dashboard()
    assert got == {
        "reachable": True, "enabled": True, "applied": True,
        "new": ["Dryer"], "measured": ["Fridge"], "changed": [], "gone": ["Old lamp"],
        "not_used": [{"name": "Wallbox", "reason": "own", "device_id": "wallbox"}],
    }
    assert app.reloads == 1
    got = await app.sync_energy_dashboard()
    assert got["applied"] is False and got["new"] == got["gone"] == got["measured"] == []
    assert app.reloads == 1


async def test_fetch_now_without_home_assistant_changes_nothing(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE))
    ha.energy_prefs = None
    assert await app.sync_energy_dashboard() == {"reachable": False, "enabled": True}
    ha.energy_prefs = _prefs()
    assert (await app.sync_energy_dashboard())["empty"] is True
    assert app.reloads == 0 and list(app.imported()) == ["fridge"]


# ── grid, solar and batteries are offered ──────────────────────────────────


@pytest.mark.parametrize(("capabilities", "missing"), [({}, True), ({Capability.POWER_W: {"entity": "sensor.pv"}}, False)])
def test_a_power_sensor_for_a_solar_system_is_offered(capabilities, missing) -> None:
    pv = DeviceSpec(id="roof", category=DeviceCategory.PV, type="homeassistant_sensor", capabilities=capabilities,
                    params={"energy": "sensor.pv_energy"})
    prefs = {"energy_sources": [{"type": "solar", "stat_energy_from": "sensor.pv_energy", "stat_rate": "sensor.pv"}]}
    (source,) = dashboard_sources(prefs, [pv], [])
    assert source["device_id"] == "roof"
    assert source["power_missing"] is missing


@pytest.mark.parametrize("type_", ["sma", "calculated", "some_integration"])
def test_no_power_sensor_is_offered_to_a_device_that_reads_its_own_power(type_) -> None:
    battery = DeviceSpec(id="bat", category=DeviceCategory.BATTERY, type=type_, capabilities={},
                         params={"energy": "sensor.bat_energy"})
    prefs = {"energy_sources": [{"type": "battery", "stat_energy_from": "sensor.bat_energy",
                                 "stat_energy_to": "sensor.bat_in", "stat_rate": "sensor.bat_power"}]}
    (source,) = dashboard_sources(prefs, [battery], [])
    assert source["device_id"] == "bat"
    assert source["power_missing"] is False


def test_an_offer_without_a_friendly_name_is_not_shown_by_its_sensor_id() -> None:
    prefs = {"energy_sources": [{"type": "grid", "stat_energy_from": "sensor.grid_import_household_energy"}]}
    (unknown,) = dashboard_sources(prefs, [], [])
    (nameless,) = dashboard_sources(prefs, [], [{"entity_id": "sensor.grid_import_household_energy"}])
    assert unknown["sensor"] == nameless["sensor"] == "Grid import household energy"


async def test_a_new_solar_system_is_offered_not_added(tmp_path) -> None:
    app, ha = await _started(tmp_path, _prefs(FRIDGE))
    ha.energy_prefs = {**_prefs(FRIDGE), "energy_sources": [
        {"type": "solar", "stat_energy_from": "sensor.pv_energy", "stat_rate": "sensor.pv"}]}
    await _two_rounds(app)
    assert app.reloads == 0
    assert not any(s.category == DeviceCategory.PV for s in app._cfg.devices.values())
    (source,) = dashboard_sources(ha.energy_prefs, app._cfg.devices.values(), [])
    assert source["device_id"] is None and source["power"] == {"entity": "sensor.pv", "invert_sign": True}
