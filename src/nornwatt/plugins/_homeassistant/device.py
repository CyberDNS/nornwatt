"""What the controlled Home Assistant devices have in common: an id, a
category, capability readings and an optional control with actuators."""

from __future__ import annotations

from typing import Any, ClassVar

from ...core.device_model import Capability, DeviceCategory
from ...core.models import Behaviour
from .bindings import ReadBinding


class HAControlledDevice[C]:
    """A device read through capability bindings and set through *control*
    (None: read only).  A subclass sets ``CATEGORY`` and adds ``get_state``
    and ``send_command``."""

    CATEGORY: ClassVar[DeviceCategory]

    def __init__(
        self,
        device_id: str,
        client: Any,
        readings: dict[Capability, ReadBinding],
        control: C | None,
    ) -> None:
        self._device_id = device_id
        self._client = client
        self._readings = dict(readings)
        self._control = control

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def category(self) -> DeviceCategory:
        return self.CATEGORY

    @property
    def control(self) -> C | None:
        return self._control

    def _with_actuators(self, extra: dict[str, Any]) -> dict[str, Any]:
        """*extra* with the health of the control's actuators (``actuators``)."""
        if self._control is not None:
            extra["actuators"] = [a.health.to_dict() for a in self._control.actuators]  # type: ignore[attr-defined]
        return extra


class HAModeDevice[C](HAControlledDevice[C]):
    """A controlled device whose control knows which behaviours it can do
    and how to hand the device back (battery, charger)."""

    @property
    def supported_behaviours(self) -> frozenset[Behaviour] | None:
        return self._control.supported_behaviours if self._control is not None else None  # type: ignore[attr-defined]

    async def release(self) -> None:
        if self._control is not None:
            await self._control.release()  # type: ignore[attr-defined]
