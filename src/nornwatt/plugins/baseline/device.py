"""BaselineDevice — the household baseline as a device (``core/baseline.py``)."""

from __future__ import annotations

from typing import Any

from ...core.baseline import BaselineInputs, Smoother, consumption_w, loads_w
from ...core.device_model import DeviceCategory
from ...core.models import DeviceCommand, DeviceState


class BaselineDevice:
    """A read-only consumer whose power is what the other devices leave of
    the consumption behind the meter.

    It reads the latest readings from the device registry (nothing is
    polled twice).  ``configure`` tells it which devices count; until then,
    and while the meter has no reading, it is unavailable.
    """

    def __init__(self, device_id: str, registry: Any, *, tariff_id: str | None = None,
                 smoother: Smoother | None = None) -> None:
        self._device_id = device_id
        self._registry = registry
        self._tariff_id = tariff_id
        self._inputs: BaselineInputs | None = None
        self._smoother = smoother or Smoother()

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def category(self) -> DeviceCategory:
        return DeviceCategory.CONSUMER

    @property
    def tariff_id(self) -> str | None:
        return self._tariff_id

    @property
    def inputs(self) -> BaselineInputs | None:
        return self._inputs

    def configure(self, inputs: BaselineInputs) -> None:
        """Set the devices the baseline is computed from."""
        if inputs != self._inputs:
            self._smoother.reset()
        self._inputs = inputs

    async def get_state(self) -> DeviceState:
        inputs = self._inputs
        if inputs is None:
            return DeviceState(device_id=self._device_id, power_w=None, available=False)
        ids = (*inputs.meter_ids, *inputs.producer_ids, *inputs.storage_ids, *inputs.load_ids)
        states = {d: s for d in ids if (s := self._registry.latest_state(d)) is not None}
        total = consumption_w(states, inputs)
        if total is None:
            self._smoother.reset()
            return DeviceState(device_id=self._device_id, power_w=None, available=False)
        loads = loads_w(states, inputs)
        return DeviceState(
            device_id=self._device_id,
            power_w=round(self._smoother.add(total - loads), 1),
            available=True,
            extra={"consumption_w": round(total, 1), "taken_off_w": round(loads, 1)},
        )

    async def send_command(self, command: DeviceCommand) -> None:
        """Nothing to command."""
