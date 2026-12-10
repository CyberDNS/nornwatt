#!/usr/bin/env python3
"""A small OCPP 1.6J charge point simulator for trying the ``ocpp`` device.

    uv run python scripts/ocpp_sim.py ws://localhost:9000/sim1 [--password …]

It boots, reports its connector Available and, after ``--plug-after``
seconds, Preparing (a car is plugged in).  It accepts RemoteStartTransaction
and starts a transaction; then it charges at the limit of the last charging
profile (until its validTo; without a profile at ``--max-current``) and sends
MeterValues every ``--interval`` seconds with power, energy and the current
per phase.  At 0 A the car pauses (SuspendedEVSE).  Every message it gets is
printed.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import logging
from datetime import UTC, datetime

import websockets
from ocpp.routing import after, on
from ocpp.v16 import ChargePoint, call, call_result
from ocpp.v16.enums import Action

log = logging.getLogger("ocpp_sim")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_time(s: str) -> datetime:
    return datetime.fromisoformat(s)


class SimChargePoint(ChargePoint):
    def __init__(self, cp_id: str, ws, args: argparse.Namespace) -> None:
        super().__init__(cp_id, ws)
        self.args = args
        self.status = "Available"
        self.transaction_id: int | None = None
        self.profile: dict | None = None
        self.energy_wh = 0.0
        self.interval = args.interval

    # -- requests from the central system ---------------------------------

    @on(Action.change_configuration)
    def on_change_configuration(self, key: str, value: str) -> call_result.ChangeConfiguration:
        log.info("ChangeConfiguration %s = %s", key, value)
        if key == "MeterValueSampleInterval":
            self.interval = max(1, int(value))
        return call_result.ChangeConfiguration(status="Accepted")

    @on(Action.trigger_message)
    def on_trigger_message(self, requested_message: str, **_) -> call_result.TriggerMessage:
        log.info("TriggerMessage %s", requested_message)
        return call_result.TriggerMessage(status="Accepted")

    @after(Action.trigger_message)
    async def after_trigger_message(self, requested_message: str, **_) -> None:
        if requested_message == "StatusNotification":
            asyncio.create_task(self.send_status(self.status))

    @on(Action.set_charging_profile)
    def on_set_charging_profile(self, connector_id: int, cs_charging_profiles: dict) \
            -> call_result.SetChargingProfile:
        period = cs_charging_profiles["charging_schedule"]["charging_schedule_period"][0]
        log.info("SetChargingProfile connector %d: %s A, %s phases, purpose %s, validTo %s",
                 connector_id, period["limit"], period.get("number_phases", "?"),
                 cs_charging_profiles["charging_profile_purpose"],
                 cs_charging_profiles.get("valid_to"))
        self.profile = cs_charging_profiles
        return call_result.SetChargingProfile(status="Accepted")

    @on(Action.clear_charging_profile)
    def on_clear_charging_profile(self, **kwargs) -> call_result.ClearChargingProfile:
        log.info("ClearChargingProfile %s", kwargs)
        found = self.profile is not None
        self.profile = None
        return call_result.ClearChargingProfile(status="Accepted" if found else "Unknown")

    @on(Action.remote_start_transaction)
    def on_remote_start(self, id_tag: str, **_) -> call_result.RemoteStartTransaction:
        log.info("RemoteStartTransaction tag %s", id_tag)
        ok = self.transaction_id is None and self.status == "Preparing"
        if ok:
            asyncio.create_task(self.start_transaction(id_tag))
        return call_result.RemoteStartTransaction(status="Accepted" if ok else "Rejected")

    @on(Action.remote_stop_transaction)
    def on_remote_stop(self, transaction_id: int) -> call_result.RemoteStopTransaction:
        log.info("RemoteStopTransaction %d", transaction_id)
        asyncio.create_task(self.stop_transaction())
        return call_result.RemoteStopTransaction(status="Accepted")

    # -- to the central system ---------------------------------------------

    async def send_status(self, status: str) -> None:
        self.status = status
        await self.call(call.StatusNotification(
            connector_id=1, error_code="NoError", status=status, timestamp=_now()))
        log.info("status %s", status)

    async def start_transaction(self, id_tag: str) -> None:
        res = await self.call(call.StartTransaction(
            connector_id=1, id_tag=id_tag, meter_start=int(self.energy_wh), timestamp=_now()))
        log.info("StartTransaction → %s (id %s)", res.id_tag_info["status"], res.transaction_id)
        if res.id_tag_info["status"] == "Accepted":
            self.transaction_id = res.transaction_id

    async def stop_transaction(self) -> None:
        if self.transaction_id is None:
            return
        await self.call(call.StopTransaction(
            meter_stop=int(self.energy_wh), timestamp=_now(), transaction_id=self.transaction_id))
        self.transaction_id = None
        await self.send_status("Finishing")

    def limit_a(self) -> float:
        p = self.profile
        if p is None or (p.get("valid_to") and _parse_time(p["valid_to"]) < datetime.now(UTC)):
            return self.args.max_current
        return float(p["charging_schedule"]["charging_schedule_period"][0]["limit"])

    async def run(self) -> None:
        res = await self.call(call.BootNotification(
            charge_point_model="Sim", charge_point_vendor="Nornwatt"))
        log.info("BootNotification → %s, heartbeat %s s", res.status, res.interval)
        await self.send_status("Available")
        await asyncio.sleep(self.args.plug_after)
        await self.send_status("Preparing")
        while True:
            await asyncio.sleep(self.interval)
            amps = self.limit_a() if self.transaction_id is not None else 0.0
            if amps < 6:
                amps = 0.0
            if self.transaction_id is not None:
                want = "Charging" if amps > 0 else "SuspendedEVSE"
                if self.status != want:
                    await self.send_status(want)
            power = amps * self.args.voltage * self.args.phases
            self.energy_wh += power * self.interval / 3600.0
            phases = ["L1", "L2", "L3"][: self.args.phases]
            sampled = [
                {"measurand": "Power.Active.Import", "unit": "W", "value": f"{power:.0f}"},
                {"measurand": "Energy.Active.Import.Register", "unit": "Wh",
                 "value": f"{self.energy_wh:.0f}"},
                *({"measurand": "Current.Import", "unit": "A", "phase": ph,
                   "value": f"{amps:.1f}"} for ph in phases),
            ]
            await self.call(call.MeterValues(
                connector_id=1, transaction_id=self.transaction_id,
                meter_value=[{"timestamp": _now(), "sampledValue": sampled}]))
            log.info("meter: %.1f A × %d → %.0f W, %.2f kWh", amps, self.args.phases, power,
                     self.energy_wh / 1000)


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("url", help="ws://host:port/<charge point id>")
    p.add_argument("--password", help="HTTP Basic auth (Security Profile 1)")
    p.add_argument("--phases", type=int, default=3)
    p.add_argument("--voltage", type=float, default=230.0)
    p.add_argument("--max-current", type=float, default=16.0,
                   help="current without a profile (A)")
    p.add_argument("--plug-after", type=float, default=5.0, help="seconds until plugged in")
    p.add_argument("--interval", type=int, default=10, help="meter values every … s")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cp_id = args.url.rstrip("/").rsplit("/", 1)[-1]
    headers = {}
    if args.password:
        token = base64.b64encode(f"{cp_id}:{args.password}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"
    async with websockets.connect(args.url, subprotocols=["ocpp1.6"],
                                  additional_headers=headers) as ws:
        cp = SimChargePoint(cp_id, ws, args)
        await asyncio.gather(cp.start(), cp.run())


if __name__ == "__main__":
    asyncio.run(main())
