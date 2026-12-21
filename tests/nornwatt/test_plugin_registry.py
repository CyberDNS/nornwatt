"""core/plugin_registry: what a factory does when it cannot build
(``PluginUnavailable``), the plugins' ``source`` and the shared connections."""

from __future__ import annotations

import gc
import logging

import pytest

from nornwatt.core.config import BackendsConfig
from nornwatt.core.device import ChargerDevice, Device, Releasable, SwitchedLoad
from nornwatt.core.device_model import DeviceConfigError
from nornwatt.core.plugin_registry import (
    BuildContext,
    PluginRegistry,
    PluginUnavailable,
    SharedPool,
)
from nornwatt.plugins import BUILTIN_PLUGINS, registry

CTX = BuildContext(backends=BackendsConfig())


def _raising(exc: Exception):
    def factory(item_id, cfg, ctx):
        raise exc
    return factory


# ── PluginUnavailable ────────────────────────────────────────────────────────


def test_unavailable_entry_is_logged_and_left_out(caplog) -> None:
    reg = PluginRegistry()
    unavailable = _raising(PluginUnavailable("Device 'd' (x) requires Home Assistant backend"))
    reg.register_device("x", unavailable)
    reg.register_tariff("x", unavailable)
    reg.register_forecast("x", unavailable)
    with caplog.at_level(logging.WARNING):
        assert reg.build_device("d", {"type": "x"}, CTX) is None
        assert reg.build_tariff("t", {"type": "x"}, CTX) is None
        assert reg.build_forecast("f", {"type": "x"}, CTX) is None
    assert [r.getMessage() for r in caplog.records] == [
        "Device 'd' (x) requires Home Assistant backend — skipping"] * 3


def test_fatal_and_config_errors_are_raised_on() -> None:
    reg = PluginRegistry()
    reg.register_device("fatal", _raising(PluginUnavailable("needs the OCPP server", fatal=True)))
    reg.register_device("config", _raising(DeviceConfigError(["device 'd': bad"])))
    with pytest.raises(PluginUnavailable, match="needs the OCPP server") as exc:
        reg.build_device("d", {"type": "fatal"}, CTX)
    assert isinstance(exc.value, RuntimeError) and exc.value.fatal
    with pytest.raises(DeviceConfigError):
        reg.build_device("d", {"type": "config"}, CTX)


def test_homeassistant_device_without_the_backend_is_left_out(caplog) -> None:
    cfg = {"type": "homeassistant_sensor", "category": "meter",
           "capabilities": {"power_w": {"entity": "sensor.grid"}}}
    with caplog.at_level(logging.WARNING):
        assert registry.build_device("grid", cfg, CTX) is None
    assert caplog.messages == [
        "Device 'grid' (homeassistant_sensor) requires Home Assistant backend — skipping"]


# ── source ───────────────────────────────────────────────────────────────────


def test_source_of_every_kind_and_of_an_unknown_type() -> None:
    assert registry.source_of("homeassistant_battery") == "homeassistant"
    assert registry.source_of("generic_homeassistant") == "homeassistant"   # the old name
    assert registry.source_of("openwb_homeassistant") == "homeassistant"
    assert registry.source_of("modbus") == "native"
    assert registry.source_of("generic_consumer") == "virtual"
    assert registry.source_of("differential") == "derived"
    assert registry.source_of("baseline") == "derived"
    assert registry.source_of("nope") is None and registry.source_of(None) is None
    # The name says where a Home Assistant plugin reads from.
    for info in registry.device_infos():
        assert ("homeassistant" in info.type_name) == (info.source == "homeassistant")


def test_every_builtin_plugin_is_listed_once() -> None:
    assert len(set(BUILTIN_PLUGINS)) == len(BUILTIN_PLUGINS)
    assert {"modbus", "learned", "homeassistant_battery"} <= set(BUILTIN_PLUGINS)


# ── shared connections ───────────────────────────────────────────────────────


class _Conn:
    def __init__(self, fail: bool = False) -> None:
        self.stopped, self.fail = 0, fail

    async def stop(self) -> None:
        self.stopped += 1
        if self.fail:
            raise OSError("gone")


async def test_sweep_keeps_what_the_new_configuration_uses() -> None:
    pool: SharedPool[str, _Conn] = SharedPool(stop=lambda c: c.stop())
    kept, dropped = pool.get("a", _Conn), pool.get("b", _Conn)
    SharedPool.begin_build()
    assert pool.get("a", _Conn) is kept   # asked for again
    await SharedPool.sweep()
    assert (kept.stopped, dropped.stopped) == (0, 1) and pool.items() == [kept]
    assert pool.get("b", _Conn) is not dropped   # made anew


async def test_stop_all_stops_every_connection_of_every_pool(caplog) -> None:
    one: SharedPool[str, _Conn] = SharedPool(stop=lambda c: c.stop())
    two: SharedPool[str, _Conn] = SharedPool(stop=lambda c: c.stop())
    a, failing, b = one.get("a", _Conn), one.get("f", lambda: _Conn(fail=True)), two.get("b", _Conn)
    await SharedPool.stop_all()
    assert (a.stopped, failing.stopped, b.stopped) == (1, 1, 1)   # one failure stops nothing else
    assert one.items() == [] and two.items() == [] and "Could not stop" in caplog.text
    await SharedPool.stop_all()   # nothing left: not stopped twice
    assert a.stopped == 1
    assert one.get("a", _Conn) is not a
    await SharedPool.stop_all()


async def test_a_dropped_pool_is_forgotten() -> None:
    pool: SharedPool[str, _Conn] = SharedPool(stop=lambda c: c.stop())
    conn = pool.get("a", _Conn)
    del pool
    gc.collect()
    await SharedPool.stop_all()
    assert conn.stopped == 0


async def test_modbus_connections_follow_the_shared_pools() -> None:
    from nornwatt.plugins._modbus.client import ModbusConnectionPool

    pool = ModbusConnectionPool()
    used, unused = pool.get("192.0.2.10"), pool.get("192.0.2.11")
    assert pool.get("192.0.2.10", 502) is used and pool.get("192.0.2.10", 1502) is not used
    closed: list = []
    for client in (used, unused):
        async def close(client=client) -> None:
            closed.append(client)
        client.close = close   # type: ignore[method-assign]
    SharedPool.begin_build()
    pool.get("192.0.2.10")
    await SharedPool.sweep()
    assert closed == [unused] and pool.get("192.0.2.10") is used
    await SharedPool.stop_all()
    assert used in closed


# ── optional members ─────────────────────────────────────────────────────────


def test_protocols_name_the_optional_members() -> None:
    from helpers.fake_ha_client import FakeHAClient

    ctx = BuildContext(backends=BackendsConfig(), ha_client=FakeHAClient())
    charger = registry.build_device("wb", {
        "type": "homeassistant_charger", "category": "charger",
        "capabilities": {"power_w": {"entity": "sensor.wb"}}}, ctx)
    assert isinstance(charger, Device) and isinstance(charger, Releasable)
    assert isinstance(charger, ChargerDevice) and not isinstance(charger, SwitchedLoad)
