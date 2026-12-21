"""Mode control shared by the Home Assistant devices that are set through a
mode select (``homeassistant_battery``, ``homeassistant_charger``).

A device with ``control: modes`` has one select entity for its working mode
and, per behaviour, an option of that select, optionally a number that takes
the power (or current) in this mode, and other entities set to fixed values::

    power_setpoint:
      control: modes
      mode: select.battery_mode
      modes:
        charge:    { option: "Force charge", power: number.charge_power }
        discharge: { option: "Force discharge", set: { number.limit: 0 } }
      release: self_consumption

``ModeTable`` parses the ``modes:`` / ``release:`` part and writes a mode;
``ActuatorCache`` makes one actuator per entity; ``control_when`` builds the
``when=`` of a binding key.  What the devices do differently on purpose is a
hook: which values are written with a mode (``write_values``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

from ...core.device_model import DeviceConfigError
from ...core.models import Behaviour
from .actuators import NUMBER_DOMAINS, SELECT_DOMAINS, NumberActuator, SelectActuator


def control_when(*controls: str) -> dict[str, Any]:
    """``when=`` of a binding key that applies to *controls* only."""
    return {"control": controls if len(controls) > 1 else controls[0]}


def parse_control_kind(where: str, raw: Any, controls: Collection[str]) -> tuple[str, Callable[[str], str]]:
    """The ``control:`` of a ``power_setpoint`` binding and a ``need(key)``
    that returns a required text key of it (``DeviceConfigError`` otherwise)."""
    if not isinstance(raw, dict):
        raise DeviceConfigError([f"{where}: must be a mapping with 'control: …'"])
    control = raw.get("control")
    if control not in controls:
        raise DeviceConfigError([(f"{where}: control must be one of {', '.join(controls)}, "
                                  f"got {control!r}")])

    def need(key: str) -> str:
        value = raw.get(key)
        if not isinstance(value, str) or not value:
            raise DeviceConfigError([f"{where}: control {control} needs '{key}'"])
        return value

    return control, need


class ActuatorCache:
    """One actuator per entity.

    Two modes writing the same entity must share its write state (rate
    limit, read-back), or one would hold back the value the other just
    changed.  *number_defaults*: how a number actuator is made unless the
    caller says otherwise; an entity that has an actuator keeps it.
    """

    def __init__(self, where: str, client: Any, **number_defaults: Any) -> None:
        self._where = where
        self._client = client
        self._number_defaults = number_defaults
        self._actuators: dict[str, Any] = {}

    def number(self, entity: str, **options: Any) -> NumberActuator:
        if entity not in self._actuators:
            self._actuators[entity] = NumberActuator(
                self._where, self._client, entity, **{**self._number_defaults, **options})
        return self._actuators[entity]

    def select(self, entity: str) -> SelectActuator:
        if entity not in self._actuators:
            self._actuators[entity] = SelectActuator(self._where, self._client, entity)
        return self._actuators[entity]


def unique_actuators(actuators: list[Any]) -> list[Any]:
    """*actuators* without the repeats of an entity, in order."""
    unique: dict[str, Any] = {}
    for a in actuators:
        unique.setdefault(a.entity_id, a)
    return list(unique.values())


@dataclass
class Mode:
    """What is written for one behaviour."""

    option: str | None
    power: NumberActuator | None = None
    current: NumberActuator | None = None
    fixed: list[tuple[Any, Any]] = field(default_factory=list)  # (actuator, value)


async def write_power(mode: Mode, power_w: float) -> None:
    """The default ``write_values``: the mode's power number takes *power_w*
    (0 W included: a hold in a charge mode charges at 0 W)."""
    if mode.power is not None:
        await mode.power.apply(power_w)


class ModeTable:
    """The modes of a device by behaviour, and how one is set.

    *write_values(mode, power_w)* writes the values that go with a mode
    (default: ``write_power``).  *release*: the behaviour set when the device
    is handed back (None: nothing is written).
    """

    def __init__(
        self,
        select: SelectActuator | None,
        modes: Mapping[Behaviour, Mode] | None = None,
        *,
        release: Behaviour | None = None,
        write_values: Callable[[Mode, float], Awaitable[None]] = write_power,
    ) -> None:
        self.select = select
        self.modes: dict[Behaviour, Mode] = dict(modes or {})
        self.release_behaviour = release
        self.write_values = write_values

    def __bool__(self) -> bool:
        return bool(self.modes)

    def __contains__(self, behaviour: object) -> bool:
        return behaviour in self.modes

    def get(self, behaviour: Behaviour) -> Mode | None:
        return self.modes.get(behaviour)

    @property
    def behaviours(self) -> frozenset[Behaviour]:
        return frozenset(self.modes)

    @property
    def actuators(self) -> list[Any]:
        """The select and every actuator of the modes (with repeats)."""
        out: list[Any] = [self.select] if self.select is not None else []
        for m in self.modes.values():
            out.extend(a for a in (m.current, m.power) if a is not None)
            out.extend(a for a, _v in m.fixed)
        return out

    async def set(self, mode: Mode, power_w: float | None) -> None:
        """Write *mode*: its values first, then the option, so the device
        never starts a mode with the previous values.  ``power_w=None``
        writes no power (release)."""
        if power_w is not None:
            await self.write_values(mode, power_w)
        for actuator, value in mode.fixed:
            await actuator.apply(value)
        if mode.option is not None:
            assert self.select is not None
            await self.select.apply(mode.option)

    async def release(self) -> None:
        """Set the release behaviour's mode, if there is one."""
        if self.release_behaviour is None:
            return
        mode = self.modes.get(self.release_behaviour)
        if mode is not None:
            await self.set(mode, None)

    @classmethod
    def parse(
        cls,
        where: str,
        raw: Mapping[str, Any],
        select: SelectActuator,
        cache: ActuatorCache,
        *,
        behaviours: Collection[str],
        unknown: str,
        without_mode: Collection[Behaviour] = (),
        numbers: Callable[[Mapping[str, Any], ActuatorCache],
                          tuple[NumberActuator | None, NumberActuator | None]],
        default_release: Behaviour,
        write_values: Callable[[Mode, float], Awaitable[None]] = write_power,
    ) -> ModeTable:
        """The table of a ``control: modes`` binding (``modes:``, ``release:``).

        *behaviours*: the names a mode can be given for; another name is the
        error *unknown*.  *without_mode*: behaviours among them that cannot
        have a mode.  *numbers(entry, cache)*: the ``(current, power)``
        actuators of one entry.  *default_release*: the release behaviour
        when ``release:`` is not set and it has a mode.  Every problem is
        collected into one ``DeviceConfigError``.
        """
        modes_raw = raw.get("modes")
        if not isinstance(modes_raw, dict) or not modes_raw:
            raise DeviceConfigError([(f"{where}: control modes needs "
                                      "'modes: {<behaviour>: {option: …}}'")])
        errors: list[str] = []
        modes: dict[Behaviour, Mode] = {}
        for name, entry in modes_raw.items():
            if name not in behaviours:
                errors.append(f"{where}: modes.{name}: {unknown}")
                continue
            behaviour = Behaviour(name)
            if behaviour in without_mode or not isinstance(entry, dict) or not entry.get("option"):
                errors.append(f"{where}: modes.{name}: needs 'option: <select option>'")
                continue
            fixed: list[tuple[Any, Any]] = []
            for entity, value in (entry.get("set") or {}).items():
                domain = str(entity).split(".", 1)[0]
                if domain in SELECT_DOMAINS:
                    fixed.append((cache.select(str(entity)), str(value)))
                elif domain in NUMBER_DOMAINS and isinstance(value, (int, float)):
                    fixed.append((cache.number(str(entity)), float(value)))
                else:
                    errors.append(f"{where}: modes.{name}.set: {entity}: needs a number or "
                                  "select entity with a number / option")
            current, power = numbers(entry, cache)
            modes[behaviour] = Mode(str(entry["option"]), power=power, current=current, fixed=fixed)
        release_raw = raw.get("release")
        release = Behaviour(release_raw) if release_raw else (
            default_release if default_release in modes else None)
        if release is not None and release not in modes:
            errors.append(f"{where}: release {release.value!r} has no mode in 'modes'")
        if errors:
            raise DeviceConfigError(errors)
        return cls(select, modes, release=release, write_values=write_values)
