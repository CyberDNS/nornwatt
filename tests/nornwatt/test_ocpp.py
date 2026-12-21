"""OCPP 1.6J central system and the ``ocpp`` wallbox device, against an
in-process charge point built on the ``ocpp`` library."""

from __future__ import annotations

import asyncio
import base64
import socket
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import websockets
from ocpp.routing import on
from ocpp.v16 import ChargePoint, call, call_result
from ocpp.v16.enums import Action

from nornwatt.config.yaml import _parse_backends
from nornwatt.core.config import OcppConfig
from nornwatt.core.ev.vehicles import MANUAL, ChargingSession, SessionManager
from nornwatt.core.models import Behaviour, DeviceCommand
from nornwatt.loader.config_validation import validate_sections
from nornwatt.plugins._ocpp import OcppCentralSystem, server
from nornwatt.plugins.ocpp import _build
from nornwatt.plugins.ocpp.device import OcppChargerDevice


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _now() -> str:
    return datetime.now(UTC).isoformat()


class FakeBox(ChargePoint):
    """A charge point that accepts everything and records what it got."""

    def __init__(self, cp_id: str, ws: Any) -> None:
        super().__init__(cp_id, ws)
        self.received: list[tuple[str, dict[str, Any]]] = []
        self.got = asyncio.Event()

    def _record(self, action: str, **kwargs: Any) -> None:
        self.received.append((action, kwargs))
        self.got.set()

    def of(self, action: str) -> list[dict[str, Any]]:
        return [kw for a, kw in self.received if a == action]

    async def wait_for(self, action: str, count: int = 1) -> list[dict[str, Any]]:
        async with asyncio.timeout(5):
            while len(self.of(action)) < count:
                self.got.clear()
                await self.got.wait()
        return self.of(action)

    @on(Action.change_configuration)
    def on_change_configuration(self, **kw: Any) -> call_result.ChangeConfiguration:
        self._record("ChangeConfiguration", **kw)
        return call_result.ChangeConfiguration(status="Accepted")

    @on(Action.trigger_message)
    def on_trigger_message(self, **kw: Any) -> call_result.TriggerMessage:
        self._record("TriggerMessage", **kw)
        return call_result.TriggerMessage(status="Accepted")

    @on(Action.set_charging_profile)
    def on_set_charging_profile(self, **kw: Any) -> call_result.SetChargingProfile:
        self._record("SetChargingProfile", **kw)
        return call_result.SetChargingProfile(status="Accepted")

    @on(Action.clear_charging_profile)
    def on_clear_charging_profile(self, **kw: Any) -> call_result.ClearChargingProfile:
        self._record("ClearChargingProfile", **kw)
        return call_result.ClearChargingProfile(status="Accepted")

    @on(Action.remote_start_transaction)
    def on_remote_start(self, **kw: Any) -> call_result.RemoteStartTransaction:
        self._record("RemoteStartTransaction", **kw)
        return call_result.RemoteStartTransaction(status="Accepted")

    async def status(self, status: str, connector_id: int = 1) -> None:
        await self.call(call.StatusNotification(
            connector_id=connector_id, error_code="NoError", status=status))

    async def meter(self, *sampled: dict[str, str], connector_id: int = 1) -> None:
        await self.call(call.MeterValues(
            connector_id=connector_id,
            meter_value=[{"timestamp": _now(), "sampledValue": list(sampled)}]))


@pytest.fixture
async def central() -> AsyncIterator[OcppCentralSystem]:
    cs = OcppCentralSystem(OcppConfig(port=_free_port(), host="127.0.0.1"))
    cs.ensure_started()
    async with asyncio.timeout(5):
        await cs.listening.wait()
    yield cs
    await cs.stop()


async def _connect(cs: OcppCentralSystem, cp_id: str = "box1",
                   headers: dict[str, str] | None = None) -> tuple[FakeBox, Any, asyncio.Task]:
    ws = await websockets.connect(f"ws://127.0.0.1:{cs.port}/ocpp/{cp_id}",
                                  subprotocols=["ocpp1.6"], additional_headers=headers or {})
    box = FakeBox(cp_id, ws)
    task = asyncio.create_task(box.start())
    return box, ws, task


@pytest.fixture
async def box(central: OcppCentralSystem) -> AsyncIterator[FakeBox]:
    b, ws, task = await _connect(central)
    res = await b.call(call.BootNotification(charge_point_model="M", charge_point_vendor="V"))
    assert res.status == "Accepted" and res.interval == server.HEARTBEAT_S
    yield b
    task.cancel()
    await ws.close()


def _device(cs: OcppCentralSystem, **kw: Any) -> OcppChargerDevice:
    return OcppChargerDevice("wallbox", cs, charge_point_id="box1", **kw)


def _cmd(value: float, behaviour: Behaviour | None = Behaviour.CHARGE) -> DeviceCommand:
    return DeviceCommand(device_id="wallbox", command="set_power_w", value=value,
                         behaviour=behaviour)


async def test_boot_configures_meter_values(box: FakeBox) -> None:
    changes = await box.wait_for("ChangeConfiguration", 2)
    assert {c["key"]: c["value"] for c in changes} == {
        "MeterValueSampleInterval": "10",
        "MeterValuesSampledData": server.MEASURANDS,
    }
    trig = await box.wait_for("TriggerMessage")
    assert trig[0]["requested_message"] == "StatusNotification"


async def test_status_and_meter_values(central: OcppCentralSystem, box: FakeBox) -> None:
    dev = _device(central)
    await box.status("Available")
    state = await dev.get_state()
    assert state.extra["plugged"] is False and state.available is False
    assert state.extra["online"] is True and state.power_w == 0.0

    await box.status("Preparing")
    await box.meter({"measurand": "Power.Active.Import", "unit": "W", "value": "4200"},
                    {"measurand": "Energy.Active.Import.Register", "unit": "Wh",
                     "value": "12345"})
    state = await dev.get_state()
    assert state.extra["plugged"] is True and state.available is True
    assert state.power_w == 4200.0
    assert state.energy_kwh == pytest.approx(12.345)

    await box.meter({"measurand": "Power.Active.Import", "unit": "kW", "value": "7.4"})
    assert (await dev.get_state()).power_w == pytest.approx(7400.0)

    # Only currents: power from current × voltage per phase.
    await box.meter(*({"measurand": "Current.Import", "unit": "A", "phase": ph, "value": "10"}
                      for ph in ("L1", "L2", "L3")))
    state = await dev.get_state()
    assert state.power_w == pytest.approx(3 * 10 * 230.0)
    assert state.extra["current_a"] == {"L1": 10.0, "L2": 10.0, "L3": 10.0}


async def test_set_power_sends_profile(central: OcppCentralSystem, box: FakeBox) -> None:
    dev = _device(central, phases=3)
    await box.status("Charging")
    central.connector("box1", 1).transaction_id = 1  # no remote start here
    await dev.send_command(_cmd(7000))
    kw = (await box.wait_for("SetChargingProfile"))[0]
    assert kw["connector_id"] == 1
    profile = kw["cs_charging_profiles"]
    assert profile["charging_profile_purpose"] == "TxDefaultProfile"
    assert profile["charging_profile_id"] == server.profile_id(1)
    sched = profile["charging_schedule"]
    assert sched["charging_rate_unit"] == "A"
    period = sched["charging_schedule_period"][0]
    assert float(period["limit"]) == pytest.approx(10.1) and period["number_phases"] == 3
    valid_to = datetime.fromisoformat(profile["valid_to"])
    assert timedelta(minutes=14) < valid_to - datetime.now(UTC) <= timedelta(minutes=15)

    # Two commands at once: sent once.
    await asyncio.gather(dev.send_command(_cmd(9000)), dev.send_command(_cmd(9000)))
    assert len(await box.wait_for("SetChargingProfile", 2)) == 2
    await dev.send_command(_cmd(7000))
    assert len(await box.wait_for("SetChargingProfile", 3)) == 3
    del box.received[:]

    # Unchanged: not sent again.  Below the minimum (6 A): 0 A.
    await dev.send_command(_cmd(7000))
    await dev.send_command(_cmd(2000))
    profiles = await box.wait_for("SetChargingProfile", 1)
    assert len(profiles) == 1
    assert profiles[0]["cs_charging_profiles"]["charging_schedule"][
        "charging_schedule_period"][0]["limit"] == 0
    # Stop: 0 A too, already set; never a RemoteStop.
    await dev.send_command(_cmd(0, Behaviour.STOP))
    assert len(box.of("SetChargingProfile")) == 1
    assert (await dev.get_state()).extra["current_limit_a"] == 0


def test_current_for() -> None:
    dev = OcppChargerDevice("w", OcppCentralSystem(OcppConfig()), charge_point_id="x",
                            phases=1, min_current_a=6, max_current_a=16)
    assert dev.current_for(2300, Behaviour.CHARGE) == 10.0
    assert dev.current_for(11000, Behaviour.ABSORB_SURPLUS) == 16.0
    assert dev.current_for(1000, Behaviour.CHARGE) == 0.0
    assert dev.current_for(5000, Behaviour.STOP) == 0.0


async def test_profile_refreshed(central: OcppCentralSystem, box: FakeBox,
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    dev = _device(central)
    central.connector("box1", 1).transaction_id = 1
    await dev.send_command(_cmd(7000))
    await box.wait_for("SetChargingProfile")
    central.connector("box1", 1).profile_sent_at -= 301  # type: ignore[operator]
    await dev.send_command(_cmd(7000))
    assert len(await box.wait_for("SetChargingProfile", 2)) == 2


async def test_plugged_without_transaction_starts_remotely(
        central: OcppCentralSystem, box: FakeBox) -> None:
    dev = _device(central, id_tag="mytag")
    await box.status("Preparing")
    await dev.send_command(_cmd(0, Behaviour.STOP))
    assert box.of("RemoteStartTransaction") == []  # nothing planned: no start
    await dev.send_command(_cmd(7000))
    start = (await box.wait_for("RemoteStartTransaction"))[0]
    assert start == {"id_tag": "mytag", "connector_id": 1}
    # The box starts the transaction with our tag: accepted, also with an allow-list.
    central.allowed_tags = ["AABB"]
    res = await box.call(call.StartTransaction(connector_id=1, id_tag="mytag", meter_start=0,
                                               timestamp=_now()))
    assert res.id_tag_info["status"] == "Accepted"
    assert central.connector("box1", 1).transaction_id == res.transaction_id
    await dev.send_command(_cmd(8000))
    assert len(box.of("RemoteStartTransaction")) == 1
    await box.call(call.StopTransaction(meter_stop=10, timestamp=_now(),
                                        transaction_id=res.transaction_id))
    assert central.connector("box1", 1).transaction_id is None


async def test_release_clears_profile(central: OcppCentralSystem, box: FakeBox) -> None:
    dev = _device(central)
    central.connector("box1", 1).transaction_id = 1
    await dev.send_command(_cmd(7000))
    await dev.release()
    clear = (await box.wait_for("ClearChargingProfile"))[0]
    assert clear == {"id": server.profile_id(1)}
    assert central.connector("box1", 1).limit_a is None


async def test_allow_list(central: OcppCentralSystem, box: FakeBox) -> None:
    res = await box.call(call.Authorize(id_tag="whatever"))
    assert res.id_tag_info["status"] == "Accepted"  # empty list: every tag
    central.allowed_tags = ["AABBCC"]
    assert (await box.call(call.Authorize(id_tag="aabbcc"))).id_tag_info["status"] == "Accepted"
    assert (await box.call(call.Authorize(id_tag="DEAD"))).id_tag_info["status"] == "Invalid"
    res = await box.call(call.StartTransaction(connector_id=1, id_tag="DEAD", meter_start=0,
                                               timestamp=_now()))
    assert res.id_tag_info["status"] == "Invalid"
    assert central.connector("box1", 1).transaction_id is None


async def test_password(central: OcppCentralSystem) -> None:
    central.password = "s3cret"

    def auth(user: str, pw: str) -> dict[str, str]:
        return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}

    for headers in (None, auth("box1", "wrong"), auth("other", "s3cret")):
        with pytest.raises(websockets.InvalidStatus) as exc:
            await _connect(central, "box1", headers)
        assert exc.value.response.status_code == 401
    _, ws, task = await _connect(central, "box1", auth("box1", "s3cret"))
    task.cancel()
    await ws.close()


async def test_disconnect_makes_unavailable(central: OcppCentralSystem, box: FakeBox) -> None:
    dev = _device(central)
    await box.status("Charging")
    assert (await dev.get_state()).available is True
    await box._connection.close()
    async with asyncio.timeout(5):
        while central.session("box1") is not None:
            await asyncio.sleep(0.01)
    state = await dev.get_state()
    assert state.available is False and state.extra["online"] is False
    assert state.extra["plugged"] is None  # unknown, not unplugged
    assert state.power_w is None
    with pytest.raises(ConnectionError):
        await dev.send_command(_cmd(7000))
    await dev.release()  # offline: nothing to clear, no error


async def test_plug_state_unknown_before_first_status(central: OcppCentralSystem) -> None:
    dev = _device(central)
    state = await dev.get_state()  # never connected
    assert state.extra["plugged"] is None and state.available is False
    b, ws, task = await _connect(central)
    await b.call(call.BootNotification(charge_point_model="M", charge_point_vendor="V"))
    state = await dev.get_state()  # online, no StatusNotification yet
    assert state.extra["online"] is True
    assert state.extra["plugged"] is None and state.available is False
    await b.status("Available")
    assert (await dev.get_state()).extra["plugged"] is False
    task.cancel()
    await ws.close()


async def test_session_survives_restart_and_reconnect(central: OcppCentralSystem) -> None:
    """A restored or running session is kept while the box is away; only an
    unplug reported by the box ends it."""
    dev = _device(central)
    sm = SessionManager(default_vehicles={"wallbox": "ev"}, vehicles=frozenset({"ev", "other"}))
    sm.restore([ChargingSession("wallbox", "other", datetime.now(UTC), MANUAL)])

    async def poll() -> list[Any]:
        st = await dev.get_state()
        return sm.update({"wallbox": st.extra["plugged"]}, datetime.now(UTC))

    assert await poll() == []  # after a restart, before the box reconnects
    b, ws, task = await _connect(central)
    await b.call(call.BootNotification(charge_point_model="M", charge_point_vendor="V"))
    assert await poll() == []  # connected, status not yet known
    await b.status("Charging")
    assert await poll() == []
    await ws.close()
    async with asyncio.timeout(5):
        while central.session("box1") is not None:
            await asyncio.sleep(0.01)
    assert await poll() == []  # connection dropped
    task.cancel()
    b, ws, task = await _connect(central)
    await b.call(call.BootNotification(charge_point_model="M", charge_point_vendor="V"))
    assert await poll() == []  # back, still the manually chosen vehicle
    assert sm.sessions["wallbox"].vehicle_id == "other"
    assert sm.sessions["wallbox"].source == MANUAL
    await b.status("Available")
    changes = await poll()
    assert [(c.vehicle_id, c.unplugged) for c in changes] == [("other", True)]
    assert "wallbox" not in sm.sessions
    task.cancel()
    await ws.close()


async def test_silent_box_goes_offline(central: OcppCentralSystem, box: FakeBox) -> None:
    await box.status("Charging")
    assert central.online("box1")
    central.session("box1").last_seen -= server.OFFLINE_AFTER_S + 1  # type: ignore[union-attr]
    assert not central.online("box1")


def test_config_round_trip() -> None:
    b = _parse_backends({"ocpp": {"port": 9100, "allowed_tags": ["A1", 42],
                                  "password": "pw"}})
    assert b.ocpp == OcppConfig(port=9100, allowed_tags=["A1", "42"], password="pw")
    assert _parse_backends({"ocpp": None}).ocpp == OcppConfig()
    assert _parse_backends({}).ocpp is None
    assert validate_sections({"backends": {"ocpp": {"port": 9100, "allowed_tags": ["A1"],
                                                    "password": "pw"}}}) == []
    assert validate_sections({"backends": {"ocpp": {"port": 0}}}) != []
    assert validate_sections({"backends": {"ocpp": {}}}) == []


def test_build_needs_backend() -> None:
    from nornwatt.core.config import BackendsConfig
    from nornwatt.core.plugin_registry import BuildContext

    with pytest.raises(RuntimeError, match="OCPP server"):
        _build("w", {"charge_point_id": "x"}, BuildContext(backends=BackendsConfig()))
    dev = _build("w", {"charge_point_id": "x", "connector_id": 2},
                 BuildContext(backends=BackendsConfig(ocpp=OcppConfig(port=_free_port()))))
    assert dev.charge_point_id == "x"
