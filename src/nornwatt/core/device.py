"""Device protocol — structural interface for any energy-system component."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .device_model import DeviceCategory
from .models import DeviceCommand, DeviceState


@runtime_checkable
class Device(Protocol):
    """Structural interface for any energy-system component.

    Plugins implement this protocol without inheriting from it — they only
    need to structurally match the interface (duck-typing via Protocol).
    """

    @property
    def device_id(self) -> str:
        """Stable, unique identifier for this device."""
        ...

    @property
    def category(self) -> DeviceCategory:
        """What this device *is* in the energy system (from ``category:``)."""
        ...

    async def get_state(self) -> DeviceState:
        """Read and return the device's current state snapshot."""
        ...

    async def send_command(self, command: DeviceCommand) -> None:
        """Send a control command to the device.

        Read-only devices may ignore commands silently.
        """
        ...


# ---------------------------------------------------------------------------
# Optional members
# ---------------------------------------------------------------------------
# What a device or a forecast provider may offer beyond ``Device``.  The
# application asks for these members with ``hasattr`` / ``getattr`` (a plugin
# offers what its hardware can do); the protocols below say which members
# belong together and what they mean.  ``isinstance(x, Releasable)`` checks
# for the member names only (``runtime_checkable``), not their signatures.


@runtime_checkable
class Releasable(Protocol):
    """A controlled device that can be handed back to its own logic."""

    async def release(self) -> None:
        """Put the device into the state it has without Nornwatt (its own
        regulation, its default mode): at start, on a reload, when control is
        switched off, by the fail-safe and at stop.  Must be safe to call
        more than once and while the device does not answer."""
        ...


@runtime_checkable
class BehaviourLimited(Protocol):
    """A controlled device that cannot do every behaviour."""

    @property
    def supported_behaviours(self) -> frozenset | None:
        """The ``Behaviour``s the device can be set to; None: all of them.
        The control loop maps a behaviour it cannot do to the nearest one."""
        ...


@runtime_checkable
class ChargerDevice(Protocol):
    """A charger that knows about the car at its plug."""

    def update_target_soc(self, soc_pct: float | None) -> None:
        """The state of charge the plugged-in car is charged to (None: no
        target), for chargers that stop by themselves."""
        ...


@runtime_checkable
class VehicleAssigningCharger(Protocol):
    """A charger that keeps which car is plugged in (openWB)."""

    @property
    def assigned_vehicle_id(self) -> int | None:
        """The charger's own id of the car it charges for."""
        ...

    async def assign_vehicle(self, vehicle_id: int | str) -> None:
        """Tell the charger which of its cars is plugged in."""
        ...


@runtime_checkable
class SwitchedLoad(Protocol):
    """A load that runs through a switch device (a thermal load)."""

    @property
    def switch_id(self) -> str:
        """The device id of the switch that runs this load."""
        ...


@runtime_checkable
class MeasuringSwitch(Protocol):
    """A switch whose power while on is learned (``plugins/learned/on_power``)."""

    def set_power_while_on_w(self, watts: float | None) -> None:
        """The power the load draws while on (None: not known), reported
        while the switch has no power reading of its own."""
        ...


@runtime_checkable
class BatteryModelAware(Protocol):
    """A battery whose control uses the measured conversion losses."""

    def set_battery_model(self, model: dict[str, float] | None) -> None:
        """The measured efficiencies and self-consumption (None: back to the
        configured values)."""
        ...


@runtime_checkable
class Refittable(Protocol):
    """A forecast provider or learner whose model can be fitted on request."""

    async def refit(self) -> object:
        """Fit now from the history; the new model, or None when there is
        not enough history (the previous model is kept)."""
        ...


@runtime_checkable
class Diagnosable(Protocol):
    """A forecast provider or learner the Learning pages can show."""

    async def diagnostics(self) -> dict:
        """The model, its training data and its status as JSON-ready data.
        Providers accept ``horizon`` and ``detail`` keywords."""
        ...
