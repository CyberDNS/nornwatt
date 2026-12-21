"""Control strategies — how a ``DeviceCommand`` becomes Modbus register writes.

Reading a device is plain data (see ``profile.py``).  Commanding one is not:
vendors differ in *logic* — a percentage limit here, a mode register plus a
watt setpoint there, a keep-alive somewhere else.  So a profile does not
describe control as a mapping; it selects one of the strategies implemented
here and tells it which registers to use::

    control:
      strategy: discharge_limit_pct
      register: active_power_limit

A strategy is a pure translator: ``plan(command)`` returns the register
values to write and performs no I/O.  ``ModbusDevice`` encodes and sends
them.  Adding a vendor with a new control scheme means adding one class here
and registering it in ``STRATEGIES``.
"""

from __future__ import annotations

import math
from typing import Any, Protocol

from ...core.category_schemas import BATTERY_PARAMS
from ...core.models import DeviceCommand
from ...core.param_spec import spec_value
from . import SETTINGS


class ControlConfigError(ValueError):
    """The device config lacks something the selected strategy needs."""


class ControlStrategy(Protocol):
    #: False when the hardware offers no way to command charge power.
    controls_charge: bool

    def plan(self, command: DeviceCommand) -> list[tuple[str, float]]:
        """Translate *command* into ``(register name, value)`` writes."""
        ...


# Optional strategy attributes (read with getattr by ``ModbusDevice``):
#
# * ``refresh_s: float`` — write a command only when its register values
#   change, and repeat unchanged values at most this often.  Without it every
#   command is written.
# * ``release() -> list[tuple[str, float]]`` — writes that hand the device
#   back to its own operation; sent when Nornwatt starts, reloads and
#   stops.


class DischargeLimitPct:
    """Cap discharge power through one "percent of rated power" register.

    Used by the SMA Sunny Boy Storage, whose only cyclic control point is the
    active power limit (register 40016): X % lets the inverter feed out up to
    X % of its rated power, 0 % stops discharging.  Charging cannot be
    commanded — the inverter charges on its own from surplus.

    ``set_power_w`` (platform sign: negative = discharge) becomes::

        pct = |power_w| / (max_discharge_w × voltage_max_v / voltage_nominal_v) × 100

    clamped to 0–100 and rounded.  A charge or idle request writes 0 %.

    The voltage factor (default 253 V / 230 V) accounts for the inverter's
    rated power being specified at the upper grid-voltage limit.

    ``release()`` writes 100 %: no limit, the inverter's own operation.

    Device config keys: ``max_discharge_kw`` (required), ``voltage_max_v``,
    ``voltage_nominal_v``.
    """

    controls_charge = False

    def __init__(self, registers: dict[str, str], device_cfg: dict[str, Any]) -> None:
        self._register = registers["register"]
        max_discharge_w = float(device_cfg.get("max_discharge_kw") or 0.0) * 1000.0
        if max_discharge_w <= 0:
            raise ControlConfigError("'max_discharge_kw' must be set and positive")
        v_factor = float(spec_value(SETTINGS, device_cfg, "voltage_max_v")) / float(
            spec_value(SETTINGS, device_cfg, "voltage_nominal_v")
        )
        self._full_scale_w = max_discharge_w * v_factor

    def plan(self, command: DeviceCommand) -> list[tuple[str, float]]:
        if command.command != "set_power_w":
            raise NotImplementedError(
                f"discharge_limit_pct does not support command {command.command!r}"
            )
        power_w = float(command.value)
        if power_w >= 0:
            pct = 0
        else:
            pct = int(round(min(100.0, max(0.0, -power_w / self._full_scale_w * 100.0))))
        return [(self._register, pct)]

    def release(self) -> list[tuple[str, float]]:
        """100 %: the inverter discharges as it would without a limit."""
        return [(self._register, 100)]


class BmsOperatingMode:
    """Command charge and discharge power through the battery management
    (``CmpBMS``) registers of the SMA Sunny Boy Storage.

    The registers (all U32 holding, write-only) and their use follow the
    evcc template for the SBS 3.7/5.0/6.0 and were verified on an SBS 3.7
    (2026-11-24: a 500 W charge command was followed within 2 s, from the
    grid as well; 2026-11-28: step test of both directions, 200 W to 3 kW):

    ========== =================================== ==========================
    role       register                            values
    ========== =================================== ==========================
    mode       40236 CmpBMS.OpMod                  2424 default, 2289 charge
    charge_min 40793 CmpBMS.BatChaMinW             W
    charge_max 40795 CmpBMS.BatChaMaxW             W
    dsch_min   40797 CmpBMS.BatDschMinW            W
    dsch_max   40799 CmpBMS.BatDschMaxW            W
    grid       40801 CmpBMS.GridWSpt               W (target at its meter)
    power_limit 40016 active power limit           % (kept at 100)
    ========== =================================== ==========================

    ``set_power_w`` (platform sign: positive = charge), rounded to
    ``bms_step_w`` (default 50 W) so small changes of a tracking setpoint do
    not cause writes:

    * ``> 0`` — charge mode with charge min = max: from PV or the grid.  The
      charge window is battery-side like the discharge limit (measured: a
      window of 2000 W draws 2167 W at the AC connection), so the AC
      setpoint is translated with the battery model::

          window = (P − charge_loss_w − self_consumption_w) × charge_efficiency

      rounded **down** to the step, so the AC draw stays within P: a battery
      absorbing a PV surplus must not take the conversion loss from the grid.
      A window that rounds to nothing holds.
    * ``< 0`` — default mode, no charging, discharge up to |P|: the inverter
      covers the load at its own meter up to that cap.  The cap is a
      battery-side (DC) limit, so the AC setpoint is translated with the
      battery model (``StorageConstraints``: the fixed loss while
      converting and the constant self-consumption)::

          cap = (|P| + discharge_loss_w) / discharge_efficiency + self_consumption_w

      rounded **up** to the next step, so the AC output reaches |P| instead
      of falling short by the conversion loss and the system's own draw.
      A setpoint below half a step still holds.  ``bms_discharge_offset_w``
      (deprecated, from before the battery model) replaces the translation
      by ``|P| + offset`` when it is set.
    * ``0`` — default mode with charge and discharge max 0: hold.

    ``release()`` — default mode with the full limits: the inverter's own
    self-consumption, as without Nornwatt.  It is sent at every start, reload
    and stop.  The inverter also goes back to it on its own when a command
    is not repeated: a hold ended after 339 s, 357 s and 380 s (2026-11-28
    and -29).  Its own operation covers the load at its own meter, which can
    mean discharging at full power.

    Unchanged commands are therefore repeated every ``refresh_s``, well
    inside that time.

    The registers take effect as a set: one limit written on its own changes
    nothing, and neither do the first writes of a command without the rest
    (tested 2026-11-29).  The five limit registers can also be written in one
    request.

    Device config keys: ``max_charge_kw`` and ``max_discharge_kw`` (required),
    ``charge_efficiency``, ``discharge_efficiency``, ``charge_loss_w``,
    ``discharge_loss_w`` and ``self_consumption_w``; once the inverter's
    efficiency and fixed loss are measured on the device itself they replace
    these (``set_battery_model``) (the battery's configured values, else the
    profile's ``battery:`` defaults), ``bms_step_w``,
    ``bms_discharge_offset_w``.
    """

    controls_charge = True
    refresh_s = 120.0

    MODE_DEFAULT = 2424
    MODE_CHARGE = 2289

    def __init__(self, registers: dict[str, str], device_cfg: dict[str, Any]) -> None:
        self._r = registers
        self._max_charge_w = float(device_cfg.get("max_charge_kw") or 0.0) * 1000.0
        self._max_discharge_w = float(device_cfg.get("max_discharge_kw") or 0.0) * 1000.0
        if self._max_charge_w <= 0 or self._max_discharge_w <= 0:
            raise ControlConfigError("'max_charge_kw' and 'max_discharge_kw' must be set and positive")
        self._step_w = float(spec_value(SETTINGS, device_cfg, "bms_step_w"))
        if self._step_w <= 0:
            raise ControlConfigError("'bms_step_w' must be positive")
        legacy = device_cfg.get("bms_discharge_offset_w")
        self._dsch_offset_w = float(legacy) if legacy is not None else None
        if self._dsch_offset_w is not None and self._dsch_offset_w < 0:
            raise ControlConfigError("'bms_discharge_offset_w' must not be negative")
        self._eta_d = float(spec_value(BATTERY_PARAMS, device_cfg, "discharge_efficiency"))
        if not 0 < self._eta_d <= 1:
            raise ControlConfigError("'discharge_efficiency' must be in (0, 1]")
        self._eta_c = float(spec_value(BATTERY_PARAMS, device_cfg, "charge_efficiency"))
        if not 0 < self._eta_c <= 1:
            raise ControlConfigError("'charge_efficiency' must be in (0, 1]")
        self._self_w = max(0.0, float(device_cfg.get("self_consumption_w", 0.0)))
        self._loss_c = max(0.0, float(device_cfg.get("charge_loss_w", 0.0)))
        self._loss_d = max(0.0, float(device_cfg.get("discharge_loss_w", 0.0)))
        self._configured = self._model()

    def _model(self) -> dict[str, float]:
        return {
            "charge_efficiency": self._eta_c, "discharge_efficiency": self._eta_d,
            "charge_loss_w": self._loss_c, "discharge_loss_w": self._loss_d,
            "self_consumption_w": self._self_w,
        }

    def set_battery_model(self, model: dict[str, float] | None) -> bool:
        """Convert with *model* (the keys of ``_model``; missing ones keep
        their configured value), or with the configured values again
        (None).  Returns whether anything changed."""
        new = {**self._configured, **(model or {})}
        if not 0 < new["charge_efficiency"] <= 1 or not 0 < new["discharge_efficiency"] <= 1:
            return False
        if new == self._model():
            return False
        self._eta_c, self._eta_d = new["charge_efficiency"], new["discharge_efficiency"]
        self._loss_c, self._loss_d = max(0.0, new["charge_loss_w"]), max(0.0, new["discharge_loss_w"])
        self._self_w = max(0.0, new["self_consumption_w"])
        return True

    def _discharge_cap_w(self, ac_w: float) -> float:
        """Battery-side discharge limit for an AC output of *ac_w* (> 0)."""
        if self._dsch_offset_w is not None:
            dc = ac_w + self._dsch_offset_w
        else:
            dc = (ac_w + self._loss_d) / self._eta_d + self._self_w
        return math.ceil(dc / self._step_w - 1e-9) * self._step_w

    def _charge_window_w(self, ac_w: float) -> float:
        """Battery-side charge window for an AC draw of at most *ac_w* (> 0)."""
        dc = max(0.0, ac_w - self._loss_c - self._self_w) * self._eta_c
        return math.floor(dc / self._step_w + 1e-9) * self._step_w

    def _writes(
        self, mode: int, cha_min: float, cha_max: float, dsch_min: float, dsch_max: float
    ) -> list[tuple[str, float]]:
        r = self._r
        return [
            (r["mode"], mode),
            (r["charge_min"], cha_min),
            (r["charge_max"], cha_max),
            (r["discharge_min"], dsch_min),
            (r["discharge_max"], dsch_max),
            (r["grid_setpoint"], 0),
            (r["power_limit"], 100),
        ]

    def plan(self, command: DeviceCommand) -> list[tuple[str, float]]:
        if command.command != "set_power_w":
            raise NotImplementedError(
                f"bms_operating_mode does not support command {command.command!r}"
            )
        value = float(command.value)
        power_w = round(value / self._step_w) * self._step_w
        if power_w > 0:
            p = min(self._charge_window_w(value), self._max_charge_w)
            if p > 0:
                return self._writes(self.MODE_CHARGE, p, p, 0, 0)
            return self._writes(self.MODE_DEFAULT, 0, 0, 0, 0)
        if power_w < 0:
            cap = self._discharge_cap_w(-value)
            return self._writes(self.MODE_DEFAULT, 0, 0, 0, min(cap, self._max_discharge_w))
        return self._writes(self.MODE_DEFAULT, 0, 0, 0, 0)

    def release(self) -> list[tuple[str, float]]:
        return self._writes(
            self.MODE_DEFAULT, 0, self._max_charge_w, 0, self._max_discharge_w
        )


# strategy name -> (class, register roles the profile must supply)
STRATEGIES: dict[str, tuple[type, tuple[str, ...]]] = {
    "discharge_limit_pct": (DischargeLimitPct, ("register",)),
    "bms_operating_mode": (
        BmsOperatingMode,
        ("mode", "charge_min", "charge_max", "discharge_min", "discharge_max",
         "grid_setpoint", "power_limit"),
    ),
}


def build_strategy(
    name: str, registers: dict[str, str], device_cfg: dict[str, Any]
) -> ControlStrategy:
    """Instantiate strategy *name* for one device."""
    cls, _roles = STRATEGIES[name]
    return cls(registers, device_cfg)
