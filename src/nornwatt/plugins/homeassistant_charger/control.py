"""How a ``homeassistant_charger`` is commanded: the ``power_setpoint`` binding.

The control loop sends a watt value and a behaviour (``core.models.Behaviour``):
``charge`` at the power, ``absorb_surplus`` (the watt value is Nornwatt's estimate
of the PV surplus the charger could take) or ``stop``.

Setpoint control — Nornwatt decides the power every tick:

``control: current``   a charging-current number (A) and an optional ``enable``
                        switch; W → A with the charger's ``phases`` × ``voltage_v``
``control: power``     a power number (W or kW) and an optional ``enable`` switch
``control: action``    an action with the power in its data (0 = stop)

Below ``min_current_a`` the charger is switched off (``enable`` off, or the
number to 0 without a switch).  Following the surplus, a charger that is
charging keeps the minimum current for ``stop_delay_s`` before it stops, so a
passing cloud does not switch it off and on.

Mode control — the charger follows the surplus itself:

``control: modes``     a ``mode`` select and ``modes: {charge | absorb_surplus |
                        stop: {option, current, power, set}}``
    ``current`` / ``power``  get the commanded power (as A or W) in that mode
    ``set``                  fixed values to write with it, ``{entity: value}``

Any variant: ``soc_limit`` — a number that gets the target SoC (force charge,
the goal's target) whenever the charger is told to charge.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import Any

from ...core.device_model import ParamSpec
from ...core.models import BEHAVIOUR_LABELS, Behaviour
from .._homeassistant.actuators import (
    NUMBER_DOMAINS,
    SELECT_DOMAINS,
    SWITCH_DOMAINS,
    ActionActuator,
    NumberActuator,
    SwitchActuator,
)
from .._homeassistant.modes import (
    ActuatorCache,
    Mode,
    ModeTable,
    parse_control_kind,
    unique_actuators,
)
from .._homeassistant.modes import control_when as _when

_log = logging.getLogger(__name__)

CONTROLS = ("current", "power", "action", "modes")
_POWER, _CURRENT, _PERCENT = ("W", "kW"), ("A",), ("%",)
CONTROL_LABELS = {
    "current": "Charging current (A)",
    "power": "Charging power",
    "action": "A script or action",
    "modes": "The charger's own modes (PV / instant / stop)",
}
_MODE_LABELS = {**BEHAVIOUR_LABELS, "charge": "Charge (instant)",
                "absorb_surplus": "PV surplus only"}
_BEHAVIOURS = (Behaviour.CHARGE.value, Behaviour.ABSORB_SURPLUS.value, Behaviour.STOP.value)


_MODE_ENTRY = ParamSpec(dict, fields={
    "option": ParamSpec(str, required=True, label="Option", options_from=("mode", "options"), 
                        description="Option of the mode select for this behaviour"),
    "current": ParamSpec(str, entity=True, domains=NUMBER_DOMAINS, units=_CURRENT,
                         label="Current number",
                         description="Number entity that takes the charging current in this "
                                     "mode, in A"),
    "power": ParamSpec(str, entity=True, domains=NUMBER_DOMAINS, units=_POWER,
                       label="Power number",
                       description="Number entity that takes the charging power in this "
                                   "mode, in W or kW"),
    "set": ParamSpec(dict, values=ParamSpec(object), label="Also set",
                     keys=ParamSpec(str, entity=True, domains=NUMBER_DOMAINS + SELECT_DOMAINS),
                     description="Other entities set together with the mode, each with a "
                                 "fixed value"),
})

#: Keys of the ``power_setpoint`` binding (validation and config UI).
POWER_SETPOINT_BINDING: dict[str, ParamSpec] = {
    "control": ParamSpec(str, required=True, choices=CONTROLS, choice_labels=CONTROL_LABELS,
                         label="Controlled through",
                         description="How Nornwatt tells the charger what to do"),
    "current": ParamSpec(str, required=True, entity=True, domains=NUMBER_DOMAINS,
                         units=_CURRENT, label="Current number", when=_when("current"),
                         description="Number entity that takes the charging current, in A"),
    "power": ParamSpec(str, required=True, entity=True, domains=NUMBER_DOMAINS,
                       units=_POWER, label="Power number", when=_when("power"),
                       description="Number entity that takes the charging power, in W or kW"),
    "enable": ParamSpec(str, entity=True, domains=SWITCH_DOMAINS, label="Charging switch",
                        when=_when("current", "power"),
                        description="Switch that starts and stops charging. Without it, "
                                    "Nornwatt sets the number to 0 to stop"),
    "action": ParamSpec(str, required=True, label="Action", when=_when("action"),
                        description="Script or action Nornwatt calls with the charging power "
                                    "in W, e.g. script.set_wallbox_power. A power of 0 stops "
                                    "charging"),
    "data": ParamSpec(dict, values=ParamSpec(object), advanced=True, label="Extra data",
                      when=_when("action"),
                      description="Other fields sent with every call of the action"),
    "power_key": ParamSpec(str, default="power_w", advanced=True, label="Power variable",
                           when=_when("action"),
                           description="Name of the field in which the action gets the "
                                       "power"),
    "mode": ParamSpec(str, required=True, entity=True, domains=SELECT_DOMAINS,
                      label="Mode select", when=_when("modes"),
                      description="Select entity that sets the charger's charge mode"),
    "modes": ParamSpec(dict, required=True, label="Modes", when=_when("modes"),
                       values=_MODE_ENTRY,
                       keys=ParamSpec(str, choices=_BEHAVIOURS, choice_labels=_MODE_LABELS),
                       description="For every behaviour the charger has a mode for: the "
                                   "option of the mode select and, where needed, a current or "
                                   "power number and other values to set"),
    "release": ParamSpec(str, label="When released", choices=_BEHAVIOURS,
                         choice_labels=_MODE_LABELS, when=_when("modes"),
                         description="Behaviour set when Nornwatt stops or lets go of the "
                                     "charger. Left empty: PV surplus only, when the charger "
                                     "has a mode for it"),
    "soc_limit": ParamSpec(str, entity=True, domains=NUMBER_DOMAINS, units=_PERCENT,
                           label="Charge limit of the charger",
                           description="Number entity of the charger's SoC limit. Nornwatt "
                                       "writes the car's target SoC to it whenever it tells "
                                       "the charger to charge"),
    "min_current_a": ParamSpec(float, default=6.0, minimum=0, advanced=True,
                               label="Lowest current (A)",
                               description="Lowest current a car charges with. Below it, "
                                           "Nornwatt stops charging"),
    "max_current_a": ParamSpec(float, default=16.0, minimum=0, exclusive_minimum=True,
                               advanced=True, label="Highest current (A)",
                               description="Highest current Nornwatt sets on the charger"),
    "stop_delay_s": ParamSpec(float, default=60.0, minimum=0, advanced=True,
                              label="Stop delay (s)",
                              description="While following the PV surplus, the charger keeps "
                                          "the lowest current this long before it stops, so a "
                                          "passing cloud does not interrupt charging"),
}


class ChargerControl:
    """Turns charger commands (watt value + behaviour) into writes."""

    def __init__(
        self,
        where: str,
        control: str,
        *,
        phases: int = 3,
        voltage_v: float = 230.0,
        min_current_a: float = 6.0,
        max_current_a: float = 16.0,
        stop_delay_s: float = 60.0,
        current: NumberActuator | None = None,
        power: NumberActuator | None = None,
        enable: SwitchActuator | None = None,
        action: ActionActuator | None = None,
        modes: ModeTable | None = None,
        soc_limit: NumberActuator | None = None,
    ) -> None:
        self.where = where
        self.control = control
        self.phases = phases
        self.voltage_v = voltage_v
        self.min_current_a = min_current_a
        self.max_current_a = max_current_a
        self.stop_delay_s = stop_delay_s
        self._current = current
        self._power = power
        self._enable = enable
        self._action = action
        self._modes = modes or ModeTable(None)
        # A charger never writes a current or power of 0 with a mode.
        self._modes.write_values = self._write_mode_values
        self._soc_limit = soc_limit
        self._target_soc: float | None = None
        self._charging = False
        self._below_since: float | None = None
        self._warned: set[Behaviour] = set()
        self._clock = time.monotonic

    @property
    def supported_behaviours(self) -> frozenset[Behaviour] | None:
        return self._modes.behaviours if self.control == "modes" else None

    @property
    def _release(self) -> Behaviour | None:
        """The behaviour set when the charger is released."""
        return self._modes.release_behaviour

    @property
    def actuators(self) -> list[Any]:
        out: list[Any] = [a for a in (self._current, self._power, self._enable, self._action,
                                      self._modes.select, self._soc_limit) if a is not None]
        return unique_actuators([*out, *self._modes.actuators])

    def update_target_soc(self, soc_pct: float | None) -> None:
        self._target_soc = soc_pct

    def _amps(self, power_w: float) -> float:
        return power_w / (self.voltage_v * self.phases)

    def _watts(self, amps: float) -> float:
        return amps * self.voltage_v * self.phases

    async def apply(self, power_w: float, behaviour: Behaviour) -> None:
        if behaviour is Behaviour.CHARGE:
            await self._write_soc_limit()
        if self.control == "modes":
            await self._apply_mode(power_w, behaviour)
            return
        target_w = 0.0 if behaviour is Behaviour.STOP else max(0.0, power_w)
        amps = min(self._amps(target_w), self.max_current_a)
        if amps < self.min_current_a:
            now = self._clock()
            if behaviour is Behaviour.ABSORB_SURPLUS and self._charging and target_w > 0:
                # Following the surplus: hold the minimum for stop_delay_s.
                if self._below_since is None:
                    self._below_since = now
                if now - self._below_since < self.stop_delay_s:
                    amps = self.min_current_a
            if amps < self.min_current_a:
                await self._stop()
                return
        else:
            self._below_since = None
        if self.control == "action":
            assert self._action is not None
            await self._action.apply(round(self._watts(amps)))
        elif self._current is not None:
            await self._current.apply(round(amps))
        elif self._power is not None:
            await self._power.apply(self._watts(amps))
        if self._enable is not None:
            await self._enable.apply(True)
        self._charging = True

    async def _stop(self) -> None:
        self._below_since = None
        if self.control == "action":
            assert self._action is not None
            await self._action.apply(0.0)
        elif self._enable is not None:
            await self._enable.apply(False)
        elif self._current is not None:
            await self._current.apply(0.0)
        elif self._power is not None:
            await self._power.apply(0.0)
        self._charging = False

    async def _apply_mode(self, power_w: float, behaviour: Behaviour) -> None:
        mode = self._modes.get(behaviour)
        if mode is None:
            if behaviour not in self._warned:
                self._warned.add(behaviour)
                _log.warning("%s: no mode for %s — commands skipped", self.where, behaviour.value)
            return
        await self._modes.set(mode, power_w)

    async def _write_mode_values(self, mode: Mode, power_w: float) -> None:
        """The current (within the charger's limits) and the power of a mode;
        nothing at 0 W: the mode itself stops, the numbers keep their value."""
        if power_w <= 0:
            return
        if mode.current is not None:
            amps = max(self.min_current_a, min(self.max_current_a, self._amps(power_w)))
            await mode.current.apply(round(amps))
        if mode.power is not None:
            await mode.power.apply(power_w)

    async def _write_soc_limit(self) -> None:
        if self._soc_limit is not None and self._target_soc is not None:
            await self._soc_limit.apply(float(round(self._target_soc)))

    async def release(self) -> None:
        if self.control == "modes":
            await self._modes.release()


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _mode_numbers(
    entry: Mapping[str, Any], cache: ActuatorCache,
) -> tuple[NumberActuator | None, NumberActuator | None]:
    current = cache.number(str(entry["current"])) if entry.get("current") else None
    power = (cache.number(str(entry["power"]), power=True, tolerance=50.0)
             if entry.get("power") else None)
    return current, power


def parse_control(
    where: str, client: Any, raw: Any, *, phases: int = 3, voltage_v: float = 230.0,
) -> ChargerControl:
    """A ``ChargerControl`` from the ``power_setpoint`` binding."""
    control, need = parse_control_kind(where, raw, CONTROLS)
    cache = ActuatorCache(where, client, power=False, tolerance=0.5)

    common: dict[str, Any] = {
        "phases": phases, "voltage_v": voltage_v,
        "min_current_a": float(raw.get("min_current_a", 6.0)),
        "max_current_a": float(raw.get("max_current_a", 16.0)),
        "stop_delay_s": float(raw.get("stop_delay_s", 60.0)),
        "soc_limit": cache.number(str(raw["soc_limit"])) if raw.get("soc_limit") else None,
    }
    enable = SwitchActuator(where, client, str(raw["enable"])) if raw.get("enable") else None
    if control == "current":
        return ChargerControl(where, control, current=cache.number(need("current")),
                              enable=enable, **common)
    if control == "power":
        return ChargerControl(where, control,
                              power=cache.number(need("power"), power=True, tolerance=50.0),
                              enable=enable, **common)
    if control == "action":
        return ChargerControl(where, control, action=ActionActuator(
            where, client, need("action"), data=raw.get("data") or {},
            value_key=str(raw.get("power_key") or "power_w"), tolerance=50.0), **common)
    table = ModeTable.parse(
        where, raw, cache.select(need("mode")), cache,
        behaviours=_BEHAVIOURS,
        unknown=f"must be one of {', '.join(_BEHAVIOURS)}",
        numbers=_mode_numbers,
        default_release=Behaviour.ABSORB_SURPLUS,
    )
    return ChargerControl(where, control, modes=table, **common)
