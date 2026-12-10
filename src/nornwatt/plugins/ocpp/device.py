"""OcppChargerDevice — one connector of a wallbox connected over OCPP 1.6J.

Read (kept by the shared central system, ``plugins/_ocpp``): the connector's
status from StatusNotification (plugged = Preparing, Charging, SuspendedEV,
SuspendedEVSE or Finishing), power and energy from MeterValues (without a
power reading: current × voltage summed over the phases) and the open
transaction.  ``available`` = the box is online (connected, a message within
three heartbeats) and a car is plugged in, as for the other chargers.

``set_power_w`` (``charger_behaviour``: charge and absorb_surplus charge at
the commanded power, stop pauses):

- the current is ``power / (phases × voltage)``, rounded down to 0.1 A and
  capped at ``max_current_a``; below ``min_current_a`` it is 0 A, which
  pauses the car and keeps the transaction open (no RemoteStop is ever sent);
- it goes to the box as our TxDefaultProfile with ``validTo`` 15 minutes
  ahead, when it changes and again every 5 minutes.  When Nornwatt stops
  sending, the profile runs out and the box falls back to its own default;
- with a car plugged in, no transaction and a current above 0 A, a
  RemoteStartTransaction with ``id_tag`` (at most every 2 minutes).

``release()`` clears our profile, so the box charges as it would on its own
(offline: nothing to do, the profile runs out at its validTo).
"""

from __future__ import annotations

import logging
import math
import time
from datetime import timedelta
from typing import Any

from ...core.device_model import DeviceCategory
from ...core.models import Behaviour, DeviceCommand, DeviceState, charger_behaviour
from .._ocpp import ChargePointSession, ConnectorState, OcppCentralSystem

_log = logging.getLogger(__name__)

PROFILE_VALID_FOR = timedelta(minutes=15)
PROFILE_REFRESH_S = 5 * 60
REMOTE_START_RETRY_S = 2 * 60


class OcppChargerDevice:
    def __init__(
        self,
        device_id: str,
        central: OcppCentralSystem,
        *,
        charge_point_id: str,
        connector_id: int = 1,
        phases: int = 3,
        voltage_v: float = 230.0,
        min_current_a: float = 6.0,
        max_current_a: float = 16.0,
        id_tag: str = "nornwatt",
    ) -> None:
        self._device_id = device_id
        self._central = central
        self._cp_id = str(charge_point_id)
        self._connector_id = int(connector_id)
        self._phases = int(phases)
        self._voltage_v = float(voltage_v)
        self._min_current_a = float(min_current_a)
        self._max_current_a = float(max_current_a)
        self._id_tag = id_tag
        central.claim(self._cp_id, id_tag)

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def category(self) -> DeviceCategory:
        return DeviceCategory.CHARGER

    @property
    def charge_point_id(self) -> str:
        return self._cp_id

    def _state(self) -> ConnectorState:
        return self._central.connector(self._cp_id, self._connector_id)

    async def get_state(self) -> DeviceState:
        self._central.ensure_started()
        st = self._state()
        online = self._central.online(self._cp_id)
        # Unknown (None) while offline or before the first StatusNotification:
        # False would end the car's charging session at every reconnect or restart.
        plugged: bool | None = st.plugged if online and st.status is not None else None
        if not online:
            power: float | None = None
        elif plugged:
            power = st.power(self._voltage_v)
        else:
            power = 0.0
        extra: dict[str, Any] = {
            "plugged": plugged, "online": online, "status": st.status,
            "transaction": st.transaction_id is not None,
        }
        if st.limit_a is not None:
            extra["current_limit_a"] = st.limit_a
        if st.current_a:
            extra["current_a"] = dict(st.current_a)
        if st.error_code not in (None, "NoError"):
            extra["error_code"] = st.error_code
        return DeviceState(
            device_id=self._device_id,
            power_w=power,
            energy_kwh=st.energy_kwh if online else None,
            available=plugged is True,
            extra=extra,
        )

    def current_for(self, power_w: float, behaviour: Behaviour) -> float:
        """The current limit (A) for charging at *power_w*."""
        if behaviour is Behaviour.STOP or power_w <= 0.0:
            return 0.0
        amps = power_w / (self._phases * self._voltage_v)
        if amps < self._min_current_a:
            return 0.0
        return math.floor(min(amps, self._max_current_a) * 10.0) / 10.0

    async def send_command(self, command: DeviceCommand) -> None:
        """Raises when the box is offline or refuses; the control loop retries."""
        if command.command != "set_power_w":
            return
        self._central.ensure_started()
        value = float(command.value) if command.value is not None else 0.0
        limit_a = self.current_for(value, charger_behaviour(command))
        session = self._central.session(self._cp_id)
        if session is None:
            raise ConnectionError(f"charge point {self._cp_id!r} is not connected")
        st = self._state()
        async with st.lock:  # two commands at once would both send
            await self._apply(session, st, limit_a, value)

    async def _apply(self, session: ChargePointSession, st: ConnectorState,
                     limit_a: float, value: float) -> None:
        now = time.monotonic()
        if (st.limit_a != limit_a or st.profile_sent_at is None
                or now - st.profile_sent_at >= PROFILE_REFRESH_S):
            await session.set_current_limit(
                self._connector_id, limit_a, self._phases, PROFILE_VALID_FOR)
            if st.limit_a != limit_a:
                _log.info("OCPP %r: current limit %s → %.1f A (%.0f W)", self._device_id,
                          "—" if st.limit_a is None else f"{st.limit_a:.1f} A", limit_a, value)
            st.limit_a, st.profile_sent_at = limit_a, now
        if (limit_a > 0.0 and st.plugged and st.transaction_id is None
                and (st.remote_start_at is None
                     or now - st.remote_start_at >= REMOTE_START_RETRY_S)):
            st.remote_start_at = now
            if await session.remote_start(self._connector_id, self._id_tag):
                _log.info("OCPP %r: remote start accepted", self._device_id)
            else:
                _log.info("OCPP %r: remote start rejected by the box", self._device_id)

    async def release(self) -> None:
        """Clear our charging profile.  Nothing to do while the box is offline:
        a profile it still has runs out at its validTo."""
        self._central.ensure_started()
        session = self._central.session(self._cp_id)
        if session is None:
            return
        st = self._state()
        async with st.lock:
            await session.clear_current_limit(self._connector_id)
            st.limit_a = st.profile_sent_at = None
        _log.info("OCPP %r: released (charging profile cleared)", self._device_id)
