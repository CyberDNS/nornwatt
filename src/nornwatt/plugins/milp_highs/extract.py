"""A solution turned into control intents per device."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

import pulp

from ...assets.ev import EvChargingGoal
from ...core.models import ControlIntent, StorageConstraints, ThresholdConstraints
from .constants import _WH
from .ev_terms import _has_journey
from .threshold_terms import ShownPath


def _extract_threshold_intents(
    threshold_devices: list[ThresholdConstraints],
    variables: dict,
    timestamps: list[datetime],
    shown_values: Mapping[str, ShownPath] | None = None,
) -> list[ControlIntent]:
    """Convert threshold device solver values into ``ControlIntent`` objects.

    *shown_values*: per device, the predicted value to show per step instead
    of the solver's (a device planned with a simpler model than its learned
    one, ``optimizer._shown_threshold_values``).

    Modes emitted:
    ``"run"``      — optimizer scheduled the device to run this step.
    ``"standby"``  — optimizer scheduled the device to be off this step.
    """
    run = variables.get("run", {})
    val = variables.get("val", {})
    intents: list[ControlIntent] = []
    for tc in threshold_devices:
        d = tc.device_id
        shown = (shown_values or {}).get(d)
        for t, ts in enumerate(timestamps):
            run_val = pulp.value(run.get((d, t))) or 0.0
            is_running = run_val > 0.5
            predicted_value = shown.values[t] if shown is not None else pulp.value(val.get((d, t)))
            intents.append(ControlIntent(
                device_id=d,
                timestep=ts,
                power_kw=round(tc.rated_power_kw, 4) if is_running else 0.0,
                grid_allowed=True,
                # stored_energy_kwh repurposed here to carry the predicted
                # measured value at end of step (°C, %RH, etc.) for UI display.
                stored_energy_kwh=round(predicted_value, 4) if predicted_value is not None else None,
            ))
    return intents


def _extract_ev_intents(
    ev_goals: list[EvChargingGoal],
    variables: dict,
    timestamps: list[datetime],
    dur_h: list[float],
) -> list[ControlIntent]:
    """Convert EV solver values into ``ControlIntent`` objects (phase-1 only).

    Phase-2 intents (mandatory top-off) are appended by the caller.

    ``grid_allowed`` comes directly from the solved ``ev_grid`` decision
    binary: 1 = grid-sourced slot (Instant Charging), 0 = PV slot where the
    planned energy was constrained to the forecast PV surplus (executes as
    openWB PV mode tracking the real surplus).  pv_only goals have the
    binary fixed to 0.  Unplanned steps fall through to PV mode in
    EvChargerContributor.
    """
    ev = variables.get("ev", {})
    ev_grid = variables.get("ev_grid", {})
    ev_stop = variables.get("ev_stop", {})
    intents: list[ControlIntent] = []

    for goal in ev_goals:
        if not goal.connected:
            continue
        for t, ts in enumerate(timestamps):
            if goal.phase2_start_time <= ts < goal.target_by or (
                ts >= goal.phase2_start_time and not _has_journey(goal)
            ):
                continue  # phase2 intents added separately
            # ev variables are in Wh — convert to kWh for ControlIntent
            key = (goal.asset_id, t)
            ev_wh = pulp.value(ev.get(key)) or 0.0
            ev_kwh = ev_wh / _WH
            if ev_kwh > 0.01:
                grid_allowed = (pulp.value(ev_grid.get(key)) or 0.0) > 0.5
                power_kw = ev_wh / dur_h[t] / _WH   # Wh/h / 1000 = kW
                if key in ev_stop:
                    # A car that stops at its limit within the step takes
                    # less than the minimum: the charger is told the minimum
                    # (never less), the reservation is what the car takes.
                    power_kw = max(power_kw, goal.min_charge_kw)
                intents.append(ControlIntent(
                    device_id=goal.device_id,
                    timestep=ts,
                    power_kw=round(power_kw, 4),
                    grid_allowed=grid_allowed,
                    reserved_kwh=round(ev_kwh, 4),
                ))
    return intents


def _extract_intents(
    batteries: list[StorageConstraints],
    variables: dict,
    timestamps: list[datetime],
    dur_h: list[float],
) -> list[ControlIntent]:
    """Convert solver values into ``ControlIntent`` objects.

    A charge intent is ``grid_allowed`` only when the plan imports in that
    step (primary-zone ``g_imp`` above ~1 W on average).  Without import the
    planned charge is met from forecast PV surplus: the intent is PV-only, so
    the control loop charges from live surplus and never buys from the grid
    what the plan did not (e.g. under a passing cloud).
    """
    c = variables["c"]
    d = variables["d"]
    e = variables["e"]
    g_imp = variables["g_imp"]
    g_exp = variables["g_exp"]
    intents: list[ControlIntent] = []
    # Steps in which the plan draws from the grid (≥ 1 W average).
    imports = [
        (pulp.value(g_imp[t]) or 0.0) > 1.0 * dur_h[t] for t in range(len(timestamps))
    ]

    for sc in batteries:
        b = sc.device_id
        for t, ts in enumerate(timestamps):
            # All LP energy variables are in Wh — convert to kW/kWh for ControlIntent.
            c_wh = pulp.value(c[(b, t)]) or 0.0
            d_wh = pulp.value(d[(b, t)]) or 0.0
            e_wh = pulp.value(e[(b, t)]) or 0.0
            # Wh / h = W (average power over the step)
            c_w = c_wh / dur_h[t]
            d_w = d_wh / dur_h[t]
            c_kwh = c_wh / _WH
            d_kwh = d_wh / _WH
            e_kwh = e_wh / _WH

            if c_w > 1.0:
                intents.append(
                    ControlIntent(
                        device_id=b,
                        timestep=ts,
                        power_kw=round(c_w / _WH, 4),
                        grid_allowed=not sc.no_grid_charge and imports[t],
                        reserved_kwh=round(c_kwh, 4),
                        stored_energy_kwh=round(e_kwh, 4),
                    )
                )
            elif d_w > 1.0:
                g_exp_wh = pulp.value(g_exp[t]) or 0.0
                is_feed_in = g_exp_wh > 1.0   # > 1 Wh per step ≈ 4 W average
                intents.append(
                    ControlIntent(
                        device_id=b,
                        timestep=ts,
                        power_kw=round(-d_w / _WH, 4),
                        grid_allowed=False,
                        export_allowed=is_feed_in,
                        reserved_kwh=round(-d_kwh, 4),
                        stored_energy_kwh=round(e_kwh, 4),
                    )
                )
            else:
                # Idle: absorb whatever PV surplus arrives (power_kw=0, grid_allowed=False).
                intents.append(
                    ControlIntent(
                        device_id=b,
                        timestep=ts,
                        power_kw=0.0,
                        grid_allowed=False,
                        reserved_kwh=0.0,
                        stored_energy_kwh=round(e_kwh, 4),
                    )
                )

    return intents
