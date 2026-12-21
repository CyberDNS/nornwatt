"""EV charging asset models, charge-curve math, and the EvChargerContributor.

Charge curve
------------
A piecewise model of how charging efficiency (kWh delivered to battery /
kWh drawn from wall) decreases at high SoC due to CC/CV taper.  Each
``ChargeCurvePoint`` defines the efficiency for the *segment ending* at that
SoC.  The implicit first segment starts at 0 %.

Example config::

    charge_curve:
      - soc_pct: 80   # 0 → 80 %: full rate
        efficiency: 1.0
      - soc_pct: 100  # 80 → 100 %: ~1.8 × longer per kWh
        efficiency: 0.55

Charger behaviour
-----------------
``EvChargerContributor.desired_setpoint_w`` returns the charging power and
remembers what it is for (``behaviour_for``, sent with the command as
``DeviceCommand.behaviour``):

  ``CHARGE``          charge at the returned power (instant charging)
  ``ABSORB_SURPLUS``  charge from PV surplus only; the returned power is Nornwatt's
                      estimate of the surplus (the charger's power plus the
                      export at the grid meter) for chargers Nornwatt drives by
                      power; a charger with a PV mode follows the surplus itself
  ``STOP``            don't charge (0 W)
  ``None``            no command (car not connected, or chargepoint disabled)

A disabled chargepoint always returns None: the assistant is fully hands-off
so the wallbox (or the user via the openWB UI) controls charging itself.
Disabling does not stop an in-progress charge — the last commanded mode
simply remains under wallbox control.

PV priority between multiple EVs: when the optimizer allocated the PV
surplus of the current slot to one EV (``LiveSituation.ev_pv_planned_ids``),
EVs *without* a planned charging slot yield by commanding Stop instead of
opportunistic PV mode — otherwise both wallboxes sit in PV mode and openWB
splits the surplus by its own priority rules, overriding the plan.

"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..core.ev.models import (  # noqa: F401  (re-exported: the EV model as one import)
    FEASIBILITY_MARGIN,
    ChargeCurvePoint,
    EvChargingAsset,
    EvChargingGoal,
    EvDayOverride,
    EvJourney,
    EvLaterTarget,
    EvTopOff,
    EvTrip,
    EvWeeklyTarget,
    _hours_to_charge,
    build_goal_from_parts,
    compute_wall_kwh,
    default_weekly_target,
    later_topoffs,
    learned_charge_curve,
)
from ..core.models import Behaviour

if TYPE_CHECKING:
    from ..core.control.types import LiveSituation
    from ..core.models import ControlIntent

_log = logging.getLogger(__name__)

_STOP = Behaviour.STOP
_PV = Behaviour.ABSORB_SURPLUS

_FULL_STEP_TOLERANCE_KW = 0.05
"""A plan step within this of the car's most power at its SoC wants its
maximum: the charger is sent its full request."""



# ---------------------------------------------------------------------------
# Control contributor
# ---------------------------------------------------------------------------


class EvChargerContributor:
    """``ControlContributor`` for an openWB EV chargepoint.

    Translates optimizer intents into the three openWB modes:
    Instant Charging / PV Charging / Stop.

    The active goal is injected externally via ``update_goal()`` — the
    planning loop calls this after each optimizer run and whenever a UI
    override is applied.

    One contributor per charger.  The car it charges changes with the
    charging session (``set_asset``); for a car that is not a configured
    vehicle (a guest) ``set_guest_mode`` decides: ``pv_only`` charges from PV
    surplus only, ``instant`` charges at full power, ``off`` doesn't charge.
    """

    # Marks EV contributors for the control loop's PV-priority resolution
    # (see LiveSituation.ev_pv_planned_ids) without a core → assets import.
    kind = "ev"

    def __init__(self, asset: EvChargingAsset) -> None:
        self._asset = asset
        self._active_goal: EvChargingGoal | None = None
        self._disabled: bool = False
        self._force_target_soc: float | None = None
        self._guest_mode: str | None = None
        # (behaviour, reason) last logged — only log on change so the normal
        # 30 s control tick doesn't spam the log while nothing changed.
        self._last_logged: tuple[Behaviour | float | None, str] | None = None
        # What the last setpoint is for (see behaviour_for).
        self._behaviour: Behaviour | None = None
        # Nornwatt's estimate of the PV surplus this charger could take (W), set
        # at the start of each desired_setpoint_w.
        self._surplus_w = 0.0

    @property
    def device_id(self) -> str:
        return self._asset.device_id

    @property
    def asset(self) -> EvChargingAsset:
        return self._asset

    def set_asset(self, asset: EvChargingAsset) -> None:
        """The car now at this charger (its ``device_id`` must be this charger)."""
        if asset.device_id != self._asset.device_id:
            raise ValueError(f"asset {asset.asset_id!r} is not at charger {self.device_id!r}")
        if asset.asset_id != self._asset.asset_id:
            self._active_goal = None
        self._asset = asset

    def set_guest_mode(self, mode: str | None) -> None:
        """``pv_only`` / ``instant`` / ``off`` for a guest car; ``None`` for a known vehicle."""
        self._guest_mode = mode

    @property
    def car_present(self) -> bool:
        """A car is at this charger: one of the vehicles (with a goal; an
        expected session never reaches the contributor) or a guest."""
        return self._active_goal is not None or self._guest_mode is not None

    def update_goal(self, goal: EvChargingGoal | None) -> None:
        """Replace the current charging goal (called by the planning loop)."""
        self._active_goal = goal

    def set_disabled(self, disabled: bool) -> None:
        """When disabled the contributor sends no commands and is excluded from planning."""
        self._disabled = disabled

    def set_force_charge(self, target_soc_pct: float | None) -> None:
        """Activate (or clear with ``None``) forced full-speed charging.

        While active the contributor bypasses plan and goals entirely and
        commands Instant Charging until the target SoC is reached.  The
        Application clears the flag on vehicle unplug or target reached.
        """
        self._force_target_soc = target_soc_pct

    @property
    def force_charge_target_soc(self) -> float | None:
        return self._force_target_soc

    def _decide(
        self,
        value: float | Behaviour | None,
        reason: str,
        *,
        current_soc: float | None = None,
        goal: "EvChargingGoal | None" = None,
    ) -> float | None:
        """Turn a decision into the setpoint and remember its behaviour.

        *value*: a power (W) to charge at, ``STOP``, ``ABSORB_SURPLUS`` (the
        setpoint is then the surplus estimate) or ``None`` (no command).
        Logs a line whenever (decision, reason) changes, so the log carries
        a full audit trail of mode changes without spamming on every tick.
        """
        if value is None:
            self._behaviour, setpoint = None, None
        elif value is Behaviour.STOP:
            self._behaviour, setpoint = Behaviour.STOP, 0.0
        elif value is Behaviour.ABSORB_SURPLUS:
            self._behaviour, setpoint = Behaviour.ABSORB_SURPLUS, round(self._surplus_w, 1)
        else:
            self._behaviour, setpoint = Behaviour.CHARGE, float(value)
        key = (value, reason)
        if key != self._last_logged:
            self._last_logged = key
            detail = ""
            if goal is not None:
                detail = (
                    f" [target={goal.target_soc_pct:.0f}% by {goal.target_by.isoformat()}"
                    f" phase1={goal.phase1_required_kwh:.1f}kWh"
                    f" phase2={goal.phase2_required_kwh:.1f}kWh"
                    f" infeasible={goal.infeasible} overdue={goal.overdue}]"
                )
            soc_str = f"{current_soc:.0f}%" if current_soc is not None else "?"
            what = (self._behaviour.value if self._behaviour is not Behaviour.CHARGE
                    else f"charge {setpoint:.0f} W") if self._behaviour else "none"
            _log.info(
                "EV %r (%s): soc=%s → %s — %s%s",
                self._asset.asset_id, self.device_id, soc_str, what, reason, detail,
            )
        return setpoint

    def _estimate_surplus_w(self, live: LiveSituation) -> float:
        """PV surplus this charger could take: its own power plus the export
        at the grid meter (minus any import), within its power range (the
        car's learned power at its SoC, when the plan uses it)."""
        state = live.device_states.get(self.device_id)
        own_w = max(0.0, (state.power_w or 0.0) if state is not None else 0.0)
        grid_w = (live.default_zone_grid_power_w
                  if live.default_zone_grid_power_w is not None else live.grid_power_w)
        soc = state.soc_pct if state is not None else None
        cap_kw = (self._asset.charge_limit_kw(soc) if soc is not None
                  else self._asset.max_charge_kw)
        return max(0.0, min(cap_kw * 1000.0, own_w - grid_w))

    def desired_setpoint_w(
        self,
        intent: "ControlIntent | None",
        live: "LiveSituation",
    ) -> float | None:
        """Return the charging power; ``behaviour_for`` tells what it is for
        (see module docstring)."""
        self._surplus_w = self._estimate_surplus_w(live)
        if self._disabled:
            # Chargepoint disabled — hands off entirely, not even Stop.
            # The user hands control to the wallbox itself (manual mode
            # selection in openWB); the assistant must not intervene.
            return self._decide(None, "chargepoint disabled — hands off")
        state = live.device_states.get(self.device_id)
        if state is None or not state.available:
            # car not connected — don't send any command
            return self._decide(None, "not connected")

        if self._guest_mode == "off":
            return self._decide(_STOP, "guest car — guest_mode off")
        if self._guest_mode == "instant":
            return self._decide(
                self._asset.max_charge_kw * 1000.0, "guest car — guest_mode instant",
            )

        goal = self._active_goal
        current_soc = state.soc_pct if state.soc_pct is not None else 0.0

        # Force charge overrides everything: full speed until the chosen
        # target.  Stop (not PV) once reached — the Application clears the
        # flag shortly after, returning control to the normal plan.
        if self._force_target_soc is not None:
            if current_soc >= self._force_target_soc:
                return self._decide(
                    _STOP, f"force-charge target {self._force_target_soc:.0f}% reached",
                    current_soc=current_soc,
                )
            return self._decide(
                self._asset.max_charge_kw * 1000.0,
                f"force-charge instant → {self._force_target_soc:.0f}%",
                current_soc=current_soc,
            )

        # Target fully met → Stop (beyond it, only what the learned habits
        # make worth charging ahead, as planned)
        if goal is not None and current_soc >= goal.stop_soc_pct:
            return self._decide(
                _STOP, f"target {goal.stop_soc_pct:.0f}% reached",
                current_soc=current_soc, goal=goal,
            )

        # In forced top-off window (phase2) → Instant Charging, always
        if goal is not None and goal.phase2_required_kwh > 0.01:
            if live.timestamp >= goal.phase2_start_time:
                if goal.overdue:
                    reason = "forced full power — deadline already missed, catching up"
                elif goal.infeasible:
                    reason = "forced full power — target unreachable at max power, starting now"
                else:
                    reason = "phase2 top-off window — forced instant charging"
                return self._decide(
                    self._asset.max_charge_kw * 1000.0, reason,
                    current_soc=current_soc, goal=goal,
                )

        # At charge limit but phase2 window not yet open → hold (Stop)
        if goal is not None and current_soc >= goal.hold_soc_pct:
            return self._decide(
                _STOP,
                f"at charge_limit {goal.hold_soc_pct:.0f}% — holding until "
                f"phase2 opens at {goal.phase2_start_time.isoformat()}",
                current_soc=current_soc, goal=goal,
            )

        # When another EV holds the PV allocation for this slot, yield:
        # command Stop instead of opportunistic PV so openWB gives the whole
        # surplus to the chargepoint the optimizer planned it for.
        others_hold_pv = bool(live.ev_pv_planned_ids - {self.device_id})

        # No active goal → opportunistic PV charging (unless yielding)
        if goal is None:
            if others_hold_pv:
                return self._decide(
                    _STOP, "no goal — yielding PV to another EV", current_soc=current_soc,
                )
            return self._decide(
                _PV, "no goal — opportunistic PV", current_soc=current_soc,
            )

        # Optimizer planned a charging step
        if intent is not None and intent.power_kw > 0:
            if goal.pv_only or not intent.grid_allowed:
                # PV-sourced slot (or no-schedule goal): the plan shows an
                # estimated kW, but execution must not draw from the grid —
                # PV mode lets openWB track the real live surplus.  Instant
                # charging would pull the shortfall from the grid.
                return self._decide(
                    _PV, "plan: PV-sourced slot",
                    current_soc=current_soc, goal=goal,
                )
            planned = intent.power_kw
            # The plan knows the car's power (its learned curve): a step at
            # the car's most power at this SoC asks the charger for its full
            # request (the car limits itself, and the learner keeps seeing
            # it); a smaller step is capped by the curve.
            limit = self._asset.charge_limit_kw(current_soc)
            if planned >= limit - _FULL_STEP_TOLERANCE_KW:
                planned_kw = self._asset.max_charge_kw
            else:
                planned_kw = min(limit, planned)
            setpoint = max(self._asset.min_charge_kw, planned_kw) * 1000.0
            return self._decide(
                setpoint, f"plan: grid-sourced {planned:.1f} kW",
                current_soc=current_soc, goal=goal,
            )

        # Idle or no intent → opportunistic PV charging (unless yielding)
        if others_hold_pv:
            return self._decide(
                _STOP, "idle — yielding PV to another EV",
                current_soc=current_soc, goal=goal,
            )
        return self._decide(
            _PV, "idle — opportunistic PV",
            current_soc=current_soc, goal=goal,
        )

    def behaviour_for(
        self,
        setpoint_w: float | None,
        intent: ControlIntent | None,
        live: LiveSituation,
        *,
        curtailed: bool = False,
    ) -> Behaviour | None:
        """What the last setpoint is for (``STOP`` once curtailed to 0)."""
        if setpoint_w is None or self._behaviour is None:
            return None
        if self._behaviour is Behaviour.ABSORB_SURPLUS:
            return Behaviour.ABSORB_SURPLUS
        return Behaviour.CHARGE if setpoint_w > 0.0 else Behaviour.STOP

    # Grid limit participation (see core/control/grid_limit.py).

    def expected_draw_w(self, setpoint_w: float, live: "LiveSituation") -> float | None:
        """Charging draws the commanded power, Stop draws nothing; a charger
        following the PV surplus decides itself (unknown)."""
        if self._behaviour is Behaviour.ABSORB_SURPLUS:
            return None
        return max(0.0, setpoint_w)

    def curtail_setpoint_w(
        self, setpoint_w: float, reduce_by_w: float, live: "LiveSituation"
    ) -> float:
        """Lower the charging power; below the minimum charge power, Stop."""
        if self._behaviour is not Behaviour.CHARGE or setpoint_w <= 0.0:
            return setpoint_w
        new_w = setpoint_w - reduce_by_w
        min_w = max(self._asset.min_charge_kw * 1000.0, 1.0)
        return new_w if new_w >= min_w else 0.0

    def charge_price_eur_per_kwh(
        self,
        intent: "ControlIntent | None",
        live: "LiveSituation",
    ) -> float:
        return live.market_price_eur_per_kwh
