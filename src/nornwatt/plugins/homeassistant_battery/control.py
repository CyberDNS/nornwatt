"""How a ``homeassistant_battery`` is commanded: the ``power_setpoint`` binding.

Setpoint control (Nornwatt sends a watt value every tick, + = charge):

``control: number``            A — one signed power number
                                ``number``, ``invert_sign``
``control: charge_discharge``  B — a charge power and a discharge power number
                                ``charge``, ``discharge``
``control: mode_power``        C — a mode select and one unsigned power number
                                ``mode``, ``power``, ``charge_option``,
                                ``discharge_option``, ``hold_option``,
                                ``release_option``; or a charge and a
                                discharge power number instead of ``power``:
                                ``charge_power``, ``discharge_power``
``control: action``            D — an action with the power in its data
                                ``action``, ``data``, ``power_key``

Mode control (Nornwatt picks the mode for the behaviour, the battery follows
surplus and load itself; see ``core.models.Behaviour``):

``control: modes``             ``mode`` and ``modes: {<behaviour>: {option,
                                power, set}}``, ``release``
    ``option``  the select option for the behaviour
    ``power``   a power number that gets the commanded |W| (charge/discharge)
    ``set``     fixed values to write with it, ``{entity: value}`` (numbers
                to number entities, text to select entities), e.g. a
                discharge limit of 0 for ``absorb_surplus``

Behaviours the battery has no mode for: the control loop first narrows
them to ``charge`` / ``discharge`` / ``hold`` by the watt value
(``resolve_behaviour``); if there is no mode for that either, the closest
one is used (``_FALLBACK``: hold → absorb_surplus → charge at 0 W,
discharge → self_consumption, charge → absorb_surplus).

Power numbers in kW are converted.  Writes go through the shared actuators
(write on mismatch, rate limit, read-back health).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from ...core.device_model import DeviceConfigError, ParamSpec
from ...core.models import BEHAVIOUR_LABELS, Behaviour
from .._homeassistant.actuators import (
    NUMBER_DOMAINS,
    SELECT_DOMAINS,
    ActionActuator,
    NumberActuator,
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

CONTROLS = ("number", "charge_discharge", "mode_power", "action", "modes")
_POWER = ("W", "kW")
CONTROL_LABELS = {
    "number": "One power setpoint (+ charge / − discharge)",
    "charge_discharge": "Separate charge and discharge power",
    "mode_power": "Working mode + power",
    "action": "A script or action",
    "modes": "The battery's own modes, per behaviour",
}

#: Mode control: the modes tried, in order, for a behaviour without one.
_FALLBACK: dict[Behaviour, tuple[Behaviour, ...]] = {
    Behaviour.HOLD: (Behaviour.ABSORB_SURPLUS, Behaviour.CHARGE),
    Behaviour.DISCHARGE: (Behaviour.SELF_CONSUMPTION,),
    Behaviour.CHARGE: (Behaviour.ABSORB_SURPLUS,),
    Behaviour.ABSORB_SURPLUS: (Behaviour.SELF_CONSUMPTION,),
    Behaviour.SELF_CONSUMPTION: (),
}
_BEHAVIOURS = tuple(b.value for b in Behaviour if b is not Behaviour.STOP)


def _number(label: str, description: str, *controls: str, required: bool = True) -> ParamSpec:
    return ParamSpec(str, required=required, entity=True, domains=NUMBER_DOMAINS, units=_POWER,
                     label=label, description=description, when=_when(*controls))


_MODE_ENTRY = ParamSpec(dict, fields={
    "option": ParamSpec(str, required=True, label="Option", options_from=("mode", "options"), 
                        description="Option of the mode select for this behaviour"),
    "power": ParamSpec(str, entity=True, domains=NUMBER_DOMAINS, units=_POWER,
                       label="Power number",
                       description="Number entity that takes the power in this mode, in W or "
                                   "kW, always positive"),
    "set": ParamSpec(dict, values=ParamSpec(object), label="Also set",
                     keys=ParamSpec(str, entity=True, domains=NUMBER_DOMAINS + SELECT_DOMAINS),
                     description="Other entities set together with the mode, each with a "
                                 "fixed value, e.g. a discharge limit of 0"),
})

#: Keys of the ``power_setpoint`` binding (validation and config UI).
POWER_SETPOINT_BINDING: dict[str, ParamSpec] = {
    "control": ParamSpec(str, required=True, choices=CONTROLS, choice_labels=CONTROL_LABELS,
                         label="Controlled through",
                         description="How Nornwatt tells the battery what to do"),
    "number": _number("Power number", "Number entity that takes the power, in W or kW: "
                      "positive charges, negative discharges", "number"),
    "invert_sign": ParamSpec(bool, default=False, label="Invert sign", when=_when("number"),
                             description="Turn on when the number takes discharging as "
                                         "positive"),
    "charge": _number("Charge power number", "Number entity that takes the charge power, in "
                      "W or kW", "charge_discharge"),
    "discharge": _number("Discharge power number", "Number entity that takes the discharge "
                         "power, in W or kW", "charge_discharge"),
    "mode": ParamSpec(str, required=True, entity=True, domains=SELECT_DOMAINS,
                      label="Mode select",
                      description="Select entity that sets the battery's working mode",
                      when=_when("mode_power", "modes")),
    "power_numbers": ParamSpec(
        str, selector=True, choices=("single", "split"), default="single",
        choice_labels={"single": "One power number", "split": "Separate charge and discharge"},
        label="Power through", when=_when("mode_power"),
        description="Whether the battery has one power number for both directions, or one "
                    "for charging and one for discharging"),
    "power": ParamSpec(str, required=True, entity=True, domains=NUMBER_DOMAINS, units=_POWER,
                       label="Power number",
                       description="Number entity that takes the power for charging and for "
                                   "discharging, in W or kW, always positive",
                       when={"control": "mode_power", "power_numbers": "single"}),
    "charge_power": ParamSpec(str, required=True, entity=True, domains=NUMBER_DOMAINS,
                              units=_POWER, label="Charge power number",
                              description="Number entity that takes the power while "
                                          "charging, in W or kW, always positive",
                              when={"control": "mode_power", "power_numbers": "split"}),
    "discharge_power": ParamSpec(str, required=True, entity=True, domains=NUMBER_DOMAINS,
                                 units=_POWER, label="Discharge power number",
                                 description="Number entity that takes the power while "
                                             "discharging, in W or kW, always positive",
                                 when={"control": "mode_power", "power_numbers": "split"}),
    "charge_option": ParamSpec(str, required=True, label="Charge option", options_from=("mode", "options"), 
                               when=_when("mode_power"),
                               description="Option of the mode select that makes the battery "
                                           "charge"),
    "discharge_option": ParamSpec(str, required=True, label="Discharge option", options_from=("mode", "options"), 
                                  when=_when("mode_power"),
                                  description="Option of the mode select that makes the "
                                              "battery discharge"),
    "hold_option": ParamSpec(str, required=True, label="Hold option", options_from=("mode", "options"), when=_when("mode_power"),
                             description="Option of the mode select in which the battery "
                                         "neither charges nor discharges"),
    "release_option": ParamSpec(str, label="Release option", options_from=("mode", "options"), when=_when("mode_power"),
                                description="Option set when Nornwatt stops or lets go of "
                                            "the battery, usually its own self-consumption "
                                            "mode. Left empty, the mode stays as it is"),
    "action": ParamSpec(str, required=True, label="Action", when=_when("action"),
                        description="Script or action Nornwatt calls with the power in W "
                                    "(positive charges), e.g. script.set_battery_power"),
    "data": ParamSpec(dict, values=ParamSpec(object), advanced=True, label="Extra data",
                      when=_when("action"),
                      description="Other fields sent with every call of the action"),
    "power_key": ParamSpec(str, default="power_w", advanced=True, label="Power variable",
                           when=_when("action"),
                           description="Name of the field in which the action gets the "
                                       "power"),
    "modes": ParamSpec(dict, required=True, label="Modes", when=_when("modes"),
                       values=_MODE_ENTRY,
                       keys=ParamSpec(str, choices=_BEHAVIOURS, choice_labels=BEHAVIOUR_LABELS),
                       description="For every behaviour the battery has a mode for: the "
                                   "option of the mode select and, where needed, a power "
                                   "number and other values to set"),
    "release": ParamSpec(str, label="When released", choices=_BEHAVIOURS,
                         choice_labels=BEHAVIOUR_LABELS, when=_when("modes"),
                         description="Behaviour set when Nornwatt stops or lets go of the "
                                     "battery. Left empty: self-consumption, when the "
                                     "battery has a mode for it"),
    "deadband_w": ParamSpec(float, default=25.0, minimum=0, advanced=True,
                            label="Ignore changes up to (W)",
                            description="A new power that differs from the one set on the "
                                        "battery by no more than this is not sent"),
}


class BatteryControl:
    """Turns ``set_power_w`` commands (watt value + behaviour) into writes."""

    def __init__(
        self,
        where: str,
        control: str,
        *,
        numbers: dict[str, NumberActuator] | None = None,
        invert_sign: bool = False,
        modes: ModeTable | None = None,
        release_option: str | None = None,
        action: ActionActuator | None = None,
    ) -> None:
        self.where = where
        self.control = control
        self._numbers = numbers or {}
        self._invert = invert_sign
        self._modes = modes or ModeTable(None)
        self._release_option = release_option
        self._action = action
        self._warned: set[Behaviour] = set()

    @property
    def supported_behaviours(self) -> frozenset[Behaviour] | None:
        """Mode control: the behaviours with a mode.  Setpoint control: None."""
        return self._modes.behaviours if self.control == "modes" else None

    @property
    def actuators(self) -> list[Any]:
        out: list[Any] = [*self._numbers.values(), *self._modes.actuators]
        if self._action is not None:
            out.append(self._action)
        return unique_actuators(out)

    async def apply(self, power_w: float, behaviour: Behaviour | None) -> None:
        if self.control == "number":
            await self._numbers["number"].apply(-power_w if self._invert else power_w)
        elif self.control == "charge_discharge":
            await self._numbers["charge"].apply(max(0.0, power_w))
            await self._numbers["discharge"].apply(max(0.0, -power_w))
        elif self.control == "action":
            assert self._action is not None
            await self._action.apply(power_w)
        else:
            if self.control == "mode_power" or behaviour is None:
                behaviour = _by_sign(power_w)
            chosen = self._mode_for(behaviour)
            if chosen is None:
                if behaviour not in self._warned:
                    self._warned.add(behaviour)
                    _log.warning("%s: no mode for %s (or a fallback) — commands skipped",
                                 self.where, behaviour.value)
                return
            _used, mode = chosen
            # A hold that ended up in the charge mode charges at 0 W.
            await self._modes.set(mode, 0.0 if behaviour is Behaviour.HOLD else abs(power_w))

    def _mode_for(self, behaviour: Behaviour) -> tuple[Behaviour, Mode] | None:
        for candidate in (behaviour, *_FALLBACK.get(behaviour, ())):
            mode = self._modes.get(candidate)
            if mode is not None:
                return candidate, mode
        return None

    async def release(self) -> None:
        """Hand the battery back to its own operation (if a release mode is set)."""
        if self.control == "mode_power" and self._release_option is not None:
            assert self._modes.select is not None
            await self._modes.select.apply(self._release_option)
        elif self.control == "modes":
            await self._modes.release()


def _by_sign(power_w: float) -> Behaviour:
    if power_w > 0.5:
        return Behaviour.CHARGE
    return Behaviour.DISCHARGE if power_w < -0.5 else Behaviour.HOLD


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _mode_numbers(
    entry: Mapping[str, Any], cache: ActuatorCache,
) -> tuple[NumberActuator | None, NumberActuator | None]:
    power = entry.get("power")
    return None, cache.number(str(power)) if power else None


def parse_control(where: str, client: Any, raw: Any) -> BatteryControl:
    """A ``BatteryControl`` from the ``power_setpoint`` binding."""
    control, need = parse_control_kind(where, raw, CONTROLS)
    deadband = float(raw.get("deadband_w", 25.0))
    # The numbers of a battery take the power, never below zero (one signed
    # number is made apart, below).
    cache = ActuatorCache(where, client, power=True, tolerance=deadband, minimum=0.0)

    if control == "number":
        return BatteryControl(where, control, numbers={"number": NumberActuator(
            where, client, need("number"), power=True, tolerance=deadband)},
            invert_sign=bool(raw.get("invert_sign", False)))
    if control == "charge_discharge":
        return BatteryControl(where, control, numbers={
            "charge": cache.number(need("charge")),
            "discharge": cache.number(need("discharge"))})
    if control == "action":
        return BatteryControl(where, control, action=ActionActuator(
            where, client, need("action"), data=raw.get("data") or {},
            value_key=str(raw.get("power_key") or "power_w"), tolerance=deadband))
    mode_select = cache.select(need("mode"))
    if control == "mode_power":
        split = raw.get("charge_power") or raw.get("discharge_power")
        if split and raw.get("power"):
            raise DeviceConfigError([(f"{where}: set either 'power' or 'charge_power' + "
                                      "'discharge_power', not both")])
        if split:
            charge = cache.number(need("charge_power"))
            discharge = cache.number(need("discharge_power"))
        else:
            charge = discharge = cache.number(need("power"))
        modes = {
            Behaviour.CHARGE: Mode(need("charge_option"), charge),
            Behaviour.DISCHARGE: Mode(need("discharge_option"), discharge),
            Behaviour.HOLD: Mode(need("hold_option")),
        }
        return BatteryControl(where, control, modes=ModeTable(mode_select, modes),
                              release_option=raw.get("release_option") or None)
    table = ModeTable.parse(
        where, raw, mode_select, cache,
        behaviours=tuple(b.value for b in Behaviour),
        unknown=f"not a behaviour ({', '.join(_BEHAVIOURS)})",
        without_mode=(Behaviour.STOP,),
        numbers=_mode_numbers,
        default_release=Behaviour.SELF_CONSUMPTION,
    )
    return BatteryControl(where, control, modes=table)
