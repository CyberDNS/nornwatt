"""HABatteryDevice — a battery read and commanded through Home Assistant.

State reported
--------------
``power_w``          the ``power_w`` binding (+ = charging)
``soc_pct``          the ``soc_pct`` binding
``available``        both readings are there
``extra["actuators"]``  whether each written entity follows (``ActuatorHealth``)

Commands
--------
``set_power_w`` with its ``behaviour`` → ``BatteryControl.apply``.
``release()`` (start, reload, stop of Nornwatt) → the release mode.
"""

from __future__ import annotations

import logging

from ...core.device_model import Capability, DeviceCategory
from ...core.models import DeviceCommand, DeviceState
from .._homeassistant.device import HAModeDevice
from .control import BatteryControl

_log = logging.getLogger(__name__)


class HABatteryDevice(HAModeDevice[BatteryControl]):
    CATEGORY = DeviceCategory.BATTERY

    async def get_state(self) -> DeviceState:
        power = (await self._readings[Capability.POWER_W].read(self._client)).value
        soc = (await self._readings[Capability.SOC_PCT].read(self._client)).value
        battery_side = self._readings.get(Capability.BATTERY_POWER_W)
        return DeviceState(
            device_id=self._device_id,
            power_w=power,
            soc_pct=soc,
            battery_power_w=(await battery_side.read(self._client)).value
            if battery_side is not None else None,
            available=power is not None and soc is not None,
            extra=self._with_actuators({}),
        )

    async def send_command(self, command: DeviceCommand) -> None:
        """``set_power_w`` (W, + charge / − discharge) with its behaviour.
        Raises when a write fails; the control loop logs it and retries."""
        if command.command != "set_power_w" or self._control is None:
            return
        await self._control.apply(float(command.value or 0.0), command.behaviour)
