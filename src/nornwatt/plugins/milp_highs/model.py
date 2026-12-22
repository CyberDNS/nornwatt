"""The optimisation model of one plan (see the formulation in ``optimizer.py``)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pulp

from ...assets.ev import EvChargingGoal
from ...core.learning.power_curve import CHARGE, DISCHARGE
from ...core.learning.thermal_model import ThermalModel, device_mode
from ...core.models import StorageConstraints, ThresholdConstraints
from ...core.power_charge import PowerChargeContext
from .constants import (
    _EV_RESERVE_MISS_EUR_PER_KWH,
    _EV_STOP_EUR_PER_KWH,
    _EV_TARGET_MISS_EUR_PER_KWH,
    _GRID_LIMIT_PENALTY_EUR_PER_KWH,
    _SELF_GRID_PREMIUM,
    _START_TIEBREAK_EUR,
    _WH,
)
from .ev_terms import (
    _ev_efficiency,
    _has_journey,
    _journey_steps,
    _step_containing,
    _step_ending_by,
    _topoff_kwh,
    _topoffs,
)
from .model_terms import _direction_needs_binary, _power_charge_cost
from .slots import _steps_covering
from .threshold_terms import (
    _drift_terms,
    _forced_hold_steps,
    _start_loss_shares,
    _starts_without_loss,
)


class ModelBuilder:
    """Builds the PuLP problem of one plan: variables, objective and constraints, section by section.

    Each section method takes what it needs from the sections before it and
    leaves what later sections need; ``build()`` runs them in the order the
    model is written in (the order of variables and constraints is part of
    what the solver sees, so it does not change)."""

    def __init__(
        self,
        step_min: int,
        n_steps: int,
        step_h: float,
        batteries: list[StorageConstraints],
        net_load: list[float],
        prices: list[float],
        export_prices: list[float],
        initial_energy: dict[str, float],
        battery_cost_basis: dict[str, float] | None = None,
        terminal_value_basis: dict[str, float] | None = None,
        terminal_split: dict[str, tuple[float, float]] | None = None,
        ev_goals: list[EvChargingGoal] | None = None,
        timestamps: list[datetime] | None = None,
        threshold_devices: list[ThresholdConstraints] | None = None,
        initial_threshold_values: dict[str, float] | None = None,
        initial_threshold_running: dict[str, bool] | None = None,
        initial_threshold_hold_h: dict[str, float] | None = None,
        thermal_models: dict[str, ThermalModel] | None = None,
        ambient_series: dict[str, list[float]] | None = None,
        dur_h: list[float] | None = None,
        slot_starts: list[datetime] | None = None,
        secondary_load: list[list[float]] | None = None,
        secondary_prices: list[list[float]] | None = None,
        max_import_w: float | None = None,
        power_charges: PowerChargeContext | None = None,
        tail_from: int | None = None,
        forced_charge_w: dict[str, float] | None = None,
        relax_direction: bool = False,
        price_caution: tuple[list[float], list[float]] | None = None,
        money_scale: float = 1.0,
    ) -> None:
        """Construct the PuLP problem and return (problem, variables dict).

        Parameters
        ----------
        secondary_load / secondary_prices:
            Per separately billed load: energy per step (kWh) and its import
            price (€/kWh).  ``net_load`` must NOT include these loads.  See
            the module docstring for the two-zone formulation.
        battery_cost_basis:
            Cost basis (€/kWh) for energy *already stored* — used as the
            discharge threshold (the optimizer won't discharge below this).
        terminal_value_basis:
            Value (€/kWh) of energy left in the battery at the END of the
            horizon: cost basis + wear (``degradation_cost_per_kwh``) +
            planning margin (``planning_margin_per_kwh``, solver only).
            Storing PV pays when it is above export_price/η_c + wear,
            i.e. when the PV is worth less exported than what the stored
            energy cost.  If None, falls back to battery_cost_basis.
        terminal_split:
            Per battery ``(keep_kwh, low_value)``: end energy up to
            ``keep_kwh`` is worth ``terminal_value_basis``, energy above it
            only ``low_value`` €/kWh (it would displace the next day's PV).
            The value is concave in the end energy, so the LP stays exact.
        max_import_w:
            Grid connection limit (W) on the import at the connection point
            (all tariffs together).  Soft: exceeding it costs
            ``_GRID_LIMIT_PENALTY_EUR_PER_KWH``, so a forecast inflexible load
            above the limit cannot make the model infeasible, while flexible
            loads (batteries, EVs, threshold devices) are always shifted
            below it.  None = no limit.
        power_charges:
            Power-dependent charges on the site import (``core/power_charge``),
            see ``_power_charge_cost``.
        relax_direction:
            Model a battery's direction ``u`` as continuous where charging
            and discharging at once cannot pay (see below); the caller
            repairs the steps where the solution still does both.
        tail_from:
            First step of the outlook (None = none).  From there on the steps
            are coarse: a car's charger minimum and a threshold device's
            on/off decision are not modelled (continuous), and neither are
            minimum run and off times.
        price_caution:
            Per slot ``(up, down)`` in €/kWh: what a battery's grid charging
            pays on top of the import price, and what grid-bought energy
            used in the slot is worth less (see "Estimated prices" in the
            module docstring).  None = no caution.
        money_scale:
            Factor on the euro-calibrated amounts of the model (penalties,
            tie-breaks; ``core/money_scale``): 1.0 for the euro.
        """
        self.n_steps = n_steps
        self.step_h = step_h
        self.batteries = batteries
        self.net_load = net_load
        self.prices = prices
        self.export_prices = export_prices
        self.initial_energy = initial_energy
        self.battery_cost_basis = battery_cost_basis
        self.terminal_value_basis = terminal_value_basis
        self.terminal_split = terminal_split
        self.ev_goals = ev_goals
        self.timestamps = timestamps
        self.threshold_devices = threshold_devices
        self.initial_threshold_values = initial_threshold_values
        self.initial_threshold_running = initial_threshold_running
        self.initial_threshold_hold_h = initial_threshold_hold_h
        self.thermal_models = thermal_models
        self.ambient_series = ambient_series
        self.dur_h = dur_h
        self.slot_starts = slot_starts
        self.secondary_load = secondary_load
        self.secondary_prices = secondary_prices
        self.max_import_w = max_import_w
        self.power_charges = power_charges
        self.tail_from = tail_from
        self.forced_charge_w = forced_charge_w
        self.relax_direction = relax_direction
        self.price_caution = price_caution
        self.money_scale = money_scale
        self.step_min = step_min

    def build(self) -> tuple[pulp.LpProblem, dict]:
        """Construct the problem and return (problem, variables dict)."""
        self._problem()
        self._inputs()
        self._battery_variables()
        self._ev_variables()
        self._threshold_variables()
        self._grid_variables()
        self._objective()
        self._balance_constraints()
        self._ev_min_current()
        self._ev_journeys()
        self._ev_power_curve()
        self._ev_pv_cap()
        self._ev_deadlines()
        self._zone_direction()
        self._battery_constraints()
        self._ev_pv_no_import()
        self._threshold_dynamics()
        self._threshold_run_times()
        return self._variables()

    def _problem(self) -> None:
        """The problem and its steps."""
        n_steps = self.n_steps
        prob = pulp.LpProblem("energy_cost_optimizer", pulp.LpMinimize)
        T = range(n_steps)
        self.T, self.prob = T, prob

    def _inputs(self) -> None:
        """Input boundary: kW → W, kWh → Wh, €/kWh → €/Wh."""
        T, batteries, dur_h, ev_goals = self.T, self.batteries, self.dur_h, self.ev_goals
        export_prices, initial_energy = self.export_prices, self.initial_energy
        initial_threshold_hold_h, initial_threshold_running, initial_threshold_values, n_steps = self.initial_threshold_hold_h, self.initial_threshold_running, self.initial_threshold_values, self.n_steps
        net_load, prices = self.net_load, self.prices
        secondary_load, secondary_prices, slot_starts, step_h = self.secondary_load, self.secondary_prices, self.slot_starts, self.step_h
        tail_from, threshold_devices = self.tail_from, self.threshold_devices
        timestamps = self.timestamps
        # Everything inside the model uses W (power) and Wh (energy).
        # Inputs are converted here once; extract functions convert back.
        net_load_wh = [nl * _WH for nl in net_load]
        p_imp = [p / _WH for p in prices]          # €/kWh → €/Wh
        p_exp = [p / _WH for p in export_prices]   # €/kWh → €/Wh

        # Separately billed loads (zone k): Wh per step and €/Wh.
        sec_wh = [[v * _WH for v in load] for load in (secondary_load or [])]
        sec_p = [[v / _WH for v in pr] for pr in (secondary_prices or [])]
        K = range(len(sec_wh))
        sec_total_wh = [sum(sec_wh[k][t] for k in K) for t in T]
        # Net load at the grid connection point.  Surplus rules that mirror
        # what devices measure at the grid point (PV-mode EV charging, PV-only
        # batteries) use this, not the primary zone's net load.
        site_net_load_wh = [net_load_wh[t] + sec_total_wh[t] for t in T]

        active_ev_goals = [g for g in (ev_goals or []) if g.connected]
        active_threshold_devices = list(threshold_devices or [])
        initial_vals = initial_threshold_values or {}
        initial_running = initial_threshold_running or {}
        initial_hold_h = initial_threshold_hold_h or {}
        ts_list = timestamps or []
        # Per-slot duration (h): slot 0 may be partial, see optimize().
        dur = dur_h if dur_h is not None else [step_h] * n_steps
        starts = slot_starts if slot_starts is not None else list(ts_list)
        n_plan = tail_from if tail_from is not None else n_steps   # steps before the outlook

        # Per-battery W / Wh limits (power_w × step_h = energy_wh)
        bat_max_charge_w    = {sc.device_id: sc.max_charge_kw    * _WH for sc in batteries}
        bat_max_discharge_w = {sc.device_id: sc.max_discharge_kw * _WH for sc in batteries}
        bat_e_min_wh        = {sc.device_id: sc.capacity_kwh * sc.min_soc_pct / 100.0 * _WH for sc in batteries}
        bat_e_max_wh        = {sc.device_id: sc.capacity_kwh * sc.max_soc_pct / 100.0 * _WH for sc in batteries}
        bat_e_init_wh       = {b: e * _WH for b, e in initial_energy.items()}

        # Per-EV W / Wh limits
        ev_min_w          = {g.asset_id: g.min_charge_kw      * _WH for g in active_ev_goals}
        ev_max_w          = {g.asset_id: g.max_charge_kw      * _WH for g in active_ev_goals}
        ev_phase1_req_wh  = {g.asset_id: g.phase1_required_kwh * _WH for g in active_ev_goals}

        # Per-threshold device W
        thresh_rated_w = {tc.device_id: tc.rated_power_kw * _WH for tc in active_threshold_devices}
        self.K, self.active_ev_goals, self.active_threshold_devices, self.bat_e_init_wh = K, active_ev_goals, active_threshold_devices, bat_e_init_wh
        self.bat_e_max_wh, self.bat_e_min_wh = bat_e_max_wh, bat_e_min_wh
        self.bat_max_charge_w, self.bat_max_discharge_w, self.dur, self.ev_max_w = bat_max_charge_w, bat_max_discharge_w, dur, ev_max_w
        self.ev_min_w, self.ev_phase1_req_wh = ev_min_w, ev_phase1_req_wh
        self.initial_hold_h, self.initial_running, self.initial_vals, self.n_plan = initial_hold_h, initial_running, initial_vals, n_plan
        self.net_load_wh, self.p_exp = net_load_wh, p_exp
        self.p_imp, self.sec_p, self.sec_total_wh, self.sec_wh = p_imp, sec_p, sec_total_wh, sec_wh
        self.site_net_load_wh, self.starts = site_net_load_wh, starts
        self.thresh_rated_w, self.ts_list = thresh_rated_w, ts_list

    def _battery_variables(self) -> None:
        """Decision variables (all energy in Wh)."""
        T, bat_e_max_wh, bat_e_min_wh, bat_max_charge_w = self.T, self.bat_e_max_wh, self.bat_e_min_wh, self.bat_max_charge_w
        bat_max_discharge_w, batteries = self.bat_max_discharge_w, self.batteries
        dur, export_prices, net_load_wh, prices = self.dur, self.export_prices, self.net_load_wh, self.prices
        relax_direction = self.relax_direction
        c: dict[tuple[str, int], pulp.LpVariable] = {}  # charge energy (Wh)
        d: dict[tuple[str, int], pulp.LpVariable] = {}  # discharge energy (Wh)
        u: dict[tuple[str, int], pulp.LpVariable] = {}  # binary: 1 = charging
        e: dict[tuple[str, int], pulp.LpVariable] = {}  # stored energy (Wh)

        # Constant self-consumption (StorageConstraints.self_consumption_w):
        # drawn from the stored energy every step.  At its minimum SoC the
        # battery cannot supply it; then it comes from the grid (sg[b, t], at
        # the import price — the inverter recharges the battery).  "Only at
        # the minimum" is not linear (a binary per step made the model several
        # times slower), so the grid part carries a premium instead
        # (_SELF_GRID_PREMIUM): running the battery management from the grid
        # to keep stored energy would only pay where the stored energy is
        # worth that much more than the import, and reaching the minimum
        # costs the plan little (25 W × 0.25 €/kWh ≈ 0.6 ct/h).
        sg: dict[tuple[str, int], pulp.LpVariable] = {}
        self_wh = {(sc.device_id, t): sc.self_consumption_w * dur[t]
                   for sc in batteries if sc.self_consumption_w > 0 for t in T}

        # Fixed loss while converting (StorageConstraints.charge_loss_w /
        # discharge_loss_w): a
        # loss per hour the inverter runs, so the share lost depends on the
        # power.  Exact, that needs a binary "this battery converts in this
        # step" for both directions; measured on a 48 h plan with two
        # batteries (#169) that took the model from 0.9 s to the time limit
        # (33 s) at 15-minute steps, and from 0.14 s to 2.5 s at hourly
        # steps: the loss per step is a fraction of a cent, far too small
        # for the branch and bound to prune on.
        #
        # So the loss is linear instead, as a per-step efficiency at the
        # power the battery is expected to run at in that step:
        #   discharging: the zone's forecast deficit (a battery covers the
        #     load), at most its discharge power; with a surplus (feeding
        #     in) its discharge power;
        #   charging: the forecast surplus, at most its charge power; from
        #     the grid its charge power.
        # Several batteries share the deficit or the surplus by their
        # discharge / charge power, as they do when they regulate on the
        # same meter.
        #   stored = η_c × (1 − loss/P_charge) × charged
        #          − (1 + loss/P_discharge) / η_d × discharged
        # This is exact when the battery runs at that power for the step,
        # and makes a night at 300 W less attractive than an evening at
        # 2 kW.  A battery running below the expected power (part of a
        # step) loses more than planned; one that takes the whole load
        # because the other is empty loses less.
        conv: dict[tuple[str, int], tuple[float, float]] = {}
        total_discharge_w = sum(bat_max_discharge_w.values())
        total_charge_w = sum(bat_max_charge_w.values())
        for sc in batteries:
            if sc.charge_loss_w <= 0 and sc.discharge_loss_w <= 0:
                continue
            b = sc.device_id
            share_d = bat_max_discharge_w[b] / total_discharge_w if total_discharge_w > 0 else 1.0
            share_c = bat_max_charge_w[b] / total_charge_w if total_charge_w > 0 else 1.0
            for t in T:
                demand_w = net_load_wh[t] / dur[t] if dur[t] > 0 else 0.0
                p_d = bat_max_discharge_w[b]
                if demand_w > 0:
                    p_d = min(p_d, demand_w * share_d)
                p_c = bat_max_charge_w[b]
                if demand_w < 0:
                    p_c = min(p_c, -demand_w * share_c)
                conv[(b, t)] = (
                    max(0.0, 1.0 - sc.charge_loss_w / max(p_c, 1.0)),
                    1.0 + sc.discharge_loss_w / max(p_d, 1.0),
                )

        # The direction u[b,t] only has to be binary where charging and
        # discharging in the same step could pay: with efficiencies below 1
        # doing both only burns energy, which is worth something when
        # importing is paid for (import price ≤ 0) or exporting costs money
        # (export price < 0).  A battery that may not charge from the grid
        # needs it for its big-M (no_grid_charge below).  Everywhere else
        # u is continuous in [0, 1] (c/c_max + d/d_max ≤ 1); the caller
        # checks the solution and makes a step binary where it does both.
        u_relaxed: set[tuple[str, int]] = set()
        for sc in batteries:
            b = sc.device_id
            for t in T:
                c[(b, t)] = pulp.LpVariable(f"c__{b}__{t}", lowBound=0)
                d[(b, t)] = pulp.LpVariable(f"d__{b}__{t}", lowBound=0)
                if relax_direction and not _direction_needs_binary(sc, prices[t], export_prices[t]):
                    u[(b, t)] = pulp.LpVariable(f"u__{b}__{t}", lowBound=0, upBound=1)
                    u_relaxed.add((b, t))
                else:
                    u[(b, t)] = pulp.LpVariable(f"u__{b}__{t}", cat="Binary")
                e[(b, t)] = pulp.LpVariable(f"e__{b}__{t}", lowBound=bat_e_min_wh[b], upBound=bat_e_max_wh[b])
                if (b, t) in self_wh:
                    sg[(b, t)] = pulp.LpVariable(f"self_grid__{b}__{t}", lowBound=0,
                                                 upBound=self_wh[(b, t)])
        self.c, self.conv, self.d, self.e = c, conv, d, e
        self.self_wh, self.sg = self_wh, sg
        self.u, self.u_relaxed = u, u_relaxed

    def _ev_variables(self) -> None:
        """EV charging variables (energy in Wh)."""
        T, active_ev_goals, dur, ev_max_w = self.T, self.active_ev_goals, self.dur, self.ev_max_w
        n_plan, starts = self.n_plan, self.starts
        ts_list = self.ts_list
        # ev[asset_id, t]      — AC energy charged into the EV in step t (Wh).
        # ev_on[asset_id, t]   — binary: 1 = charger is active this step.
        # ev_grid[asset_id, t] — binary: 1 = grid-sourced slot (executes as
        #                        Instant Charging); 0 = PV slot, where the EV
        #                        energy is capped to the forecast PV surplus
        #                        because execution (openWB PV mode) can only
        #                        track the real live surplus.
        #
        # Semi-continuous constraint: ev is either 0 (charger off) or in
        # [ev_min_w * step_h, ev_max_w * step_h] (charger on).
        # This prevents the optimizer from planning sub-minimum currents that
        # the charger cannot physically deliver (openWB requires ≥ 6 A).
        #
        # Phase-2 slots are excluded: they are fixed loads in net_load already.
        ev:      dict[tuple[str, int], pulp.LpVariable] = {}
        ev_on:   dict[tuple[str, int], pulp.LpVariable] = {}
        ev_grid: dict[tuple[str, int], pulp.LpVariable] = {}
        # Cars with a journey (assets/ev.EvJourney): per step the hours at
        # home and the battery energy the trips use.  Such a car can also
        # charge after its next deadline.
        journeys = {
            g.asset_id: _journey_steps(g, starts, dur, ev_max_w[g.asset_id])
            for g in active_ev_goals if _has_journey(g) and ts_list
        }
        for goal in active_ev_goals:
            steps = journeys.get(goal.asset_id)
            blocks = _topoffs(goal)
            for t in T:
                ts = ts_list[t] if t < len(ts_list) else None
                key = (goal.asset_id, t)
                max_wh = ev_max_w[goal.asset_id] * dur[t]
                free = ts is not None and (
                    ts < goal.phase2_start_time or (steps is not None and ts >= goal.target_by)
                )
                if free and steps is not None and steps.home_h[t] <= 1e-6:
                    free = False   # away
                if free:
                    # A boundary slot that is partly inside the mandatory
                    # window already carries that forced energy in net_load;
                    # only the remaining charger capacity is free for phase 1.
                    slot_max_wh = max_wh
                    if steps is not None:
                        slot_max_wh = ev_max_w[goal.asset_id] * min(steps.home_h[t], dur[t])
                    if goal.available_from is not None:
                        # An expected session: only from the expected arrival on.
                        end = starts[t] + timedelta(hours=dur[t])
                        h = max(0.0, (end - max(starts[t], goal.available_from)).total_seconds() / 3600.0)
                        slot_max_wh = min(slot_max_wh, ev_max_w[goal.asset_id] * min(h, dur[t]))
                    if blocks:
                        slot_max_wh = min(slot_max_wh, max(
                            0.0, max_wh - _WH * _topoff_kwh(blocks, starts[t], dur[t]),
                        ))
                    ev[key]    = pulp.LpVariable(f"ev__{goal.asset_id}__{t}",    lowBound=0, upBound=slot_max_wh)
                    # Outlook steps: no on/off decision (a share of the step).
                    cat = "Binary" if t < n_plan else "Continuous"
                    ev_on[key] = pulp.LpVariable(
                        f"ev_on__{goal.asset_id}__{t}", cat=cat, lowBound=0, upBound=1)
                    # pv_only goals may never use the grid → fix the binary to 0.
                    ev_grid[key] = pulp.LpVariable(
                        f"ev_grid__{goal.asset_id}__{t}", cat=cat, lowBound=0,
                        upBound=0 if goal.pv_only else 1,
                    )
                else:
                    ev[key] = pulp.LpVariable(f"ev__{goal.asset_id}__{t}", lowBound=0, upBound=0.0)
        self.ev, self.ev_grid, self.ev_on, self.journeys = ev, ev_grid, ev_on, journeys

    def _threshold_variables(self) -> None:
        """Threshold device variables."""
        T, active_threshold_devices, n_plan = self.T, self.active_threshold_devices, self.n_plan
        # run[device_id, t] — binary: 1 = device is running this step
        # val[device_id, t] — measured value at END of this step
        run: dict[tuple[str, int], pulp.LpVariable] = {}
        val: dict[tuple[str, int], pulp.LpVariable] = {}
        for tc in active_threshold_devices:
            td_id = tc.device_id
            for t in T:
                run[(td_id, t)] = pulp.LpVariable(
                    f"run__{td_id}__{t}", cat="Binary" if t < n_plan else "Continuous",
                    lowBound=0, upBound=1)
                val[(td_id, t)] = pulp.LpVariable(
                    f"val__{td_id}__{t}",
                    lowBound=tc.bottom_threshold,
                    upBound=tc.top_threshold,
                )
        self.run, self.val = run, val

    def _grid_variables(self) -> None:
        """Grid variables: import and export per step, separately billed loads, the connection limit."""
        K, T, dur, max_import_w = self.K, self.T, self.dur, self.max_import_w
        power_charges, prob = self.power_charges, self.prob
        sec_wh, starts, step_min = self.sec_wh, self.starts, self.step_min
        # Grid energy per step: split into import (≥0) and export (≥0) — Wh
        g_imp = {t: pulp.LpVariable(f"g_imp__{t}", lowBound=0) for t in T}
        g_exp = {t: pulp.LpVariable(f"g_exp__{t}", lowBound=0) for t in T}

        # Two-zone variables (only with separately billed loads):
        #   s_imp[k, t] — grid energy bought for load k at its own tariff
        #   x[t]        — primary-zone surplus flowing on to those loads
        #                 (and, beyond them, to the grid as g_exp)
        s_imp: dict[tuple[int, int], pulp.LpVariable] = {}
        x: dict[int, pulp.LpVariable] = {}
        for t in T:
            for k in K:
                s_imp[(k, t)] = pulp.LpVariable(
                    f"s_imp__{k}__{t}", lowBound=0, upBound=sec_wh[k][t]
                )
            if sec_wh:
                x[t] = pulp.LpVariable(f"x__{t}", lowBound=0)
        # Import at the grid connection point, all tariffs together.
        site_imp = {
            t: g_imp[t] + pulp.lpSum(s_imp[(k, t)] for k in K) for t in T
        }
        # Grid connection limit (soft, see max_import_w).
        limit_excess: dict[int, pulp.LpVariable] = {}
        if max_import_w is not None:
            for t in T:
                limit_excess[t] = pulp.LpVariable(f"grid_limit_excess__{t}", lowBound=0)
                prob += (
                    site_imp[t] <= max_import_w * dur[t] + limit_excess[t],
                    f"grid_limit__{t}",
                )
        grid_limit_cost = (
            self.money_scale * _GRID_LIMIT_PENALTY_EUR_PER_KWH / _WH
            * pulp.lpSum(limit_excess.values())
            if limit_excess else 0
        )

        power_cost = (
            _power_charge_cost(prob, power_charges, site_imp, starts, dur, step_min)
            if power_charges is not None and power_charges.charges and starts
            else 0
        )
        self.g_exp, self.g_imp, self.grid_limit_cost, self.power_cost = g_exp, g_imp, grid_limit_cost, power_cost
        self.prob, self.s_imp = prob, s_imp
        self.site_imp, self.x = site_imp, x

    def _objective(self) -> None:
        """Objective."""
        K, T, bat_e_min_wh, bat_max_charge_w = self.K, self.T, self.bat_e_min_wh, self.bat_max_charge_w
        batteries, battery_cost_basis = self.batteries, self.battery_cost_basis
        c, conv, d, dur = self.c, self.conv, self.d, self.dur
        e, ev = self.e, self.ev
        ev_grid, ev_on, g_exp, g_imp = self.ev_grid, self.ev_on, self.g_exp, self.g_imp
        grid_limit_cost, n_steps = self.grid_limit_cost, self.n_steps
        p_exp, p_imp, power_cost, price_caution = self.p_exp, self.p_imp, self.power_cost, self.price_caution
        prob, s_imp = self.prob, self.s_imp
        sec_p, self_wh, sg, site_net_load_wh = self.sec_p, self.self_wh, self.sg, self.site_net_load_wh
        terminal_split, terminal_value_basis = self.terminal_split, self.terminal_value_basis
        m = self.money_scale   # euro-calibrated amounts below (core/money_scale)
        # Grid cost: p_imp/p_exp are €/Wh, g_imp/g_exp are Wh → product is €.
        grid_cost = pulp.lpSum(
            p_imp[t] * g_imp[t] - p_exp[t] * g_exp[t] for t in T
        ) + pulp.lpSum(sec_p[k][t] * s_imp[(k, t)] for k in K for t in T)
        # Terminal value: energy remaining at end of horizon is worth
        # tv_basis €/kWh — subtract it (it reduces net cost).
        # tv_basis is cost basis + wear (see optimize()), separate from
        # battery_cost_basis: energy is not used below what it cost, and the
        # wear of storing it again is counted too.
        # e is in Wh, tv_basis in €/kWh → coefficient = tv_basis / _WH (€/Wh).
        tv_basis = terminal_value_basis if terminal_value_basis is not None else (battery_cost_basis or {})
        split = terminal_split or {}
        terminal_terms = []
        for sc in batteries:
            b = sc.device_id
            e_end = e[(b, n_steps - 1)]
            if b not in split:
                terminal_terms.append(tv_basis.get(b, 0.0) / _WH * e_end)
                continue
            keep_kwh, low_value = split[b]
            e_keep = pulp.LpVariable(f"e_end_keep__{b}", lowBound=0, upBound=keep_kwh * _WH)
            e_above = pulp.LpVariable(f"e_end_above__{b}", lowBound=0)
            prob += e_end == e_keep + e_above, f"terminal_split__{b}"
            terminal_terms.append(tv_basis.get(b, 0.0) / _WH * e_keep + low_value / _WH * e_above)
        terminal_value = pulp.lpSum(terminal_terms)
        # Degradation cost: each Wh stored costs degradation_cost_per_kwh / _WH per Wh.
        # Applied to the Wh actually stored: η_c × c[b,t], less the fixed loss.
        degradation_cost = pulp.lpSum(
            sc.degradation_cost_per_kwh / _WH * sc.charge_efficiency
            * conv.get((sc.device_id, t), (1.0, 1.0))[0] * c[(sc.device_id, t)]
            for sc in batteries
            for t in T
        )
        # Planning margin (planning_margin_per_kwh): a hurdle on grid trades,
        # not a cost that is booked anywhere.  It applies to the energy
        # charged beyond the site's forecast PV surplus of the step, so
        # storing PV that would otherwise be fed in never pays it:
        #   Σ_b gc[b,t] ≥ Σ_b c[b,t] − surplus[t],   0 ≤ gc[b,t] ≤ c[b,t]
        # over the batteries that may charge from the grid (a PV-only
        # battery charges from the surplus by its own constraint).  The
        # solver puts the grid share where the margin is lowest.
        # The same grid share carries the upper edge of an estimated price
        # (price_caution, see the module docstring).
        up, down = price_caution if price_caution is not None else ([0.0] * n_steps, [0.0] * n_steps)
        grid_charge_ids = [sc for sc in batteries if not sc.no_grid_charge]
        margin_ids = [sc for sc in grid_charge_ids if sc.planning_margin_per_kwh > 0]
        caution = bool(grid_charge_ids) and (any(x > 0 for x in up) or any(x > 0 for x in down))
        # Per (battery, step): the energy it charges from the grid (Wh, AC).
        grid_share: dict[tuple[str, int], Any] = {}
        if margin_ids or caution:
            for t in T:
                surplus_wh = max(0.0, -site_net_load_wh[t])
                if sum(bat_max_charge_w[sc.device_id] for sc in batteries) * dur[t] <= surplus_wh:
                    continue   # the surplus covers any charging: no grid share
                if surplus_wh <= 0.0:
                    # No surplus: all charge is from the grid (no variables needed).
                    for sc in grid_charge_ids:
                        grid_share[(sc.device_id, t)] = c[(sc.device_id, t)]
                    continue
                gc = {}
                for sc in grid_charge_ids:
                    b = sc.device_id
                    gc[b] = grid_share[(b, t)] = pulp.LpVariable(f"gc__{b}__{t}", lowBound=0)
                    prob += gc[b] <= c[(b, t)], f"grid_charge_cap__{b}__{t}"
                prob += (
                    pulp.lpSum(gc.values())
                    >= pulp.lpSum(c[(sc.device_id, t)] for sc in batteries) - surplus_wh
                ), f"grid_charge__{t}"
        margin_cost = pulp.lpSum(
            sc.planning_margin_per_kwh / _WH * sc.charge_efficiency
            * conv.get((sc.device_id, t), (1.0, 1.0))[0] * grid_share[(sc.device_id, t)]
            for sc in margin_ids for t in T if (sc.device_id, t) in grid_share
        ) if margin_ids else 0
        # Caution with estimated prices.  Charging: the grid share pays the
        # distance to the upper edge.  Using: each battery keeps an account
        # of the grid-bought energy it holds,
        #   eg[b,t] = eg[b,t−1] + η_c·f_c·gs[b,t] − f_d·dg[b,t]/η_d − sxg[b,t],
        #   eg[b,−1] = 0,  0 ≤ eg[b,t] ≤ e[b,t] − e_min,
        #   0 ≤ dg[b,t] ≤ d[b,t],  0 ≤ sxg[b,t] ≤ its standby drain,
        # and only what it discharges from it (dg) is worth the distance to
        # the lower edge less.  Energy held at the start or stored from PV
        # is the rest of e and is used at the estimate.  Which energy a
        # discharge takes is the solver's choice, so grid-bought energy goes
        # to the published hours first.
        caution_terms = []
        eg: dict[tuple[str, int], pulp.LpVariable] = {}
        if caution:
            caution_terms += [
                up[t] / _WH * grid_share[(sc.device_id, t)]
                for sc in grid_charge_ids for t in T
                if up[t] > 0 and (sc.device_id, t) in grid_share
            ]
        if caution and any(x > 0 for x in down):
            for sc in grid_charge_ids:
                b = sc.device_id
                for t in T:
                    eg[(b, t)] = pulp.LpVariable(f"eg__{b}__{t}", lowBound=0)
                    dg = pulp.LpVariable(f"dg__{b}__{t}", lowBound=0)
                    prob += dg <= d[(b, t)], f"bought_use_cap__{b}__{t}"
                    out = sc.discharge_efficiency
                    f_c, f_d = conv.get((b, t), (1.0, 1.0))
                    flow = -f_d * dg / out
                    if (b, t) in grid_share:
                        flow += sc.charge_efficiency * f_c * grid_share[(b, t)]
                    if (b, t) in sg:
                        sxg = pulp.LpVariable(f"bought_drain__{b}__{t}", lowBound=0)
                        prob += sxg <= self_wh[(b, t)] - sg[(b, t)], f"bought_drain_cap__{b}__{t}"
                        flow -= sxg
                    prev = eg[(b, t - 1)] if t > 0 else 0
                    prob += eg[(b, t)] == prev + flow, f"bought__{b}__{t}"
                    prob += eg[(b, t)] <= e[(b, t)] - bat_e_min_wh[b], f"bought_held__{b}__{t}"
                    if down[t] > 0:
                        caution_terms.append(down[t] / _WH * dg)
        caution_cost = pulp.lpSum(caution_terms) if caution_terms else 0
        # Priority-dispatch tiebreak: when batteries are economically degenerate
        # (swapping which battery fires at which step leaves the total objective
        # unchanged, because Σ deg×d is order-invariant), we need a term that IS
        # sensitive to ordering.
        #
        # Solution: penalise the time-integral of the priority battery's SoC:
        #   +ε × Σ_t  e[priority, t]
        # Minimising this forces the priority battery (lowest degradation cost)
        # to hold as little energy as possible across the horizon, i.e. it
        # discharges first and fastest.
        #
        # Scale ε = 1e-5 / _WH = 1e-8 (e now in Wh, not kWh):
        #   • Benefit of one step of early Zendure discharge:
        #       1e-8 × (0.175/0.95) × 1000 Wh × 48  ≈  8.8e-5 € — above gapAbs=1e-9.
        #   • Well below price economics (~1e-3 €/step) → no real decisions changed.
        sorted_by_deg = sorted(batteries, key=lambda sc: sc.degradation_cost_per_kwh)
        if len(sorted_by_deg) >= 2:
            pb = sorted_by_deg[0].device_id   # cheapest-to-wear battery
            priority_tiebreak = m * 1e-5 / _WH * pulp.lpSum(e[(pb, t)] for t in T)
        else:
            priority_tiebreak = 0

        # PV-first charging tiebreak for mixed battery capabilities:
        # when there is PV surplus in a step and at least one battery is
        # ``no_grid_charge`` (e.g. SMA) while others may charge from grid
        # (e.g. Zendure), prefer allocating that surplus to the constrained
        # batteries first. This keeps flexible batteries available for later
        # grid charging windows.
        # Scale 1e-4 / _WH = 1e-7 (c now in Wh, not kWh).
        no_grid_ids = [sc.device_id for sc in batteries if sc.no_grid_charge]
        flexible_ids = [sc.device_id for sc in batteries if not sc.no_grid_charge]
        if no_grid_ids and flexible_ids:
            pv_priority_tiebreak = m * 1e-4 / _WH * pulp.lpSum(
                pulp.lpSum(c[(b, t)] for b in flexible_ids)
                - pulp.lpSum(c[(b, t)] for b in no_grid_ids)
                for t in T
                if site_net_load_wh[t] < 0.0
            )
        else:
            pv_priority_tiebreak = 0

        # Tiny penalty on grid-sourced EV slots so the solver labels a slot
        # PV whenever the surplus cap alone would satisfy it (without this,
        # ev_grid=1 is free and labels become arbitrary when ev ≤ surplus).
        ev_grid_tiebreak = m * 1e-3 * pulp.lpSum(ev_grid.values()) if ev_grid else 0

        # EV urgency tiebreak: a tiny cost growing with slot index on phase-1
        # EV energy, so among equally priced slots the earliest wins. Without
        # it, flat price windows are fully degenerate and each 15-minute
        # replan could pick different, later slots — deferring charging
        # right up to the deadline. 2e-8 €/Wh per slot ≈ 0.1 ct/kWh per 12 h
        # of delay: large enough to clear the solver's gap for multi-kWh
        # shifts, small enough that a genuinely cheaper later slot still wins.
        ev_urgency = (
            m * 2e-8 * pulp.lpSum(t * ev[(g, t)] for (g, t) in ev_on)
            if ev_on else 0
        )

        self_grid_cost = pulp.lpSum(m * _SELF_GRID_PREMIUM * v for v in sg.values()) if sg else 0

        prob += (
            grid_cost
            + grid_limit_cost
            + power_cost
            + degradation_cost
            + margin_cost
            + caution_cost
            + self_grid_cost
            + priority_tiebreak
            + pv_priority_tiebreak
            + ev_grid_tiebreak
            + ev_urgency
            - terminal_value
        ), "total_cost"
        self.eg, self.prob = eg, prob

    def _balance_constraints(self) -> None:
        """Constraints."""
        K, T, active_ev_goals, active_threshold_devices = self.K, self.T, self.active_ev_goals, self.active_threshold_devices
        batteries, c = self.batteries, self.c
        d, dur, ev, g_exp = self.d, self.dur, self.ev, self.g_exp
        g_imp, net_load_wh = self.g_imp, self.net_load_wh
        prob, run, s_imp, sec_total_wh = self.prob, self.run, self.s_imp, self.sec_total_wh
        sec_wh, sg = self.sec_wh, self.sg
        thresh_rated_w, x = self.thresh_rated_w, self.x
        for t in T:
            # Grid energy balance: import − export = net demand (all Wh).
            # With separately billed loads the primary zone hands its surplus
            # x[t] to them instead of exporting it directly.
            prob += (
                g_imp[t] - (x[t] if sec_wh else g_exp[t])
                == net_load_wh[t]
                + pulp.lpSum(c[(sc.device_id, t)] for sc in batteries)
                - pulp.lpSum(d[(sc.device_id, t)] for sc in batteries)
                + pulp.lpSum(ev[(goal.asset_id, t)] for goal in active_ev_goals)
                + pulp.lpSum(
                    run[(tc.device_id, t)] * thresh_rated_w[tc.device_id] * dur[t]
                    for tc in active_threshold_devices
                )
                + pulp.lpSum(sg[(sc.device_id, t)] for sc in batteries if (sc.device_id, t) in sg),
                f"grid_balance__{t}",
            )
            if sec_wh:
                # Secondary zone: own import + primary surplus = loads + export
                prob += (
                    pulp.lpSum(s_imp[(k, t)] for k in K) + x[t]
                    == sec_total_wh[t] + g_exp[t],
                    f"secondary_balance__{t}",
                )
        self.prob = prob

    def _ev_min_current(self) -> None:
        """EV semi-continuous constraints (min current)."""
        T, active_ev_goals, dur, ev = self.T, self.active_ev_goals, self.dur, self.ev
        ev_grid, ev_max_w = self.ev_grid, self.ev_max_w
        ev_min_w, ev_on, n_plan, prices = self.ev_min_w, self.ev_on, self.n_plan, self.prices
        prob = self.prob
        # ev is either 0 or ≥ ev_min_w × slot duration (no sub-minimum charging).
        #
        # The minimum is a power, not an energy the car must take: charging
        # at the minimum, a car that reaches its limit (charge limit, the SoC
        # its journey may hold, its learned curve) stops by itself part way
        # through the step.  ``ev_stop`` is the part of a minimum step such a
        # car does not take: ev ≥ minimum − ev_stop.  The charger is still
        # told the minimum (_extract_ev_intents), and the grid only carries
        # what the car takes (ev).  The plan pays for the stopped part as if
        # it were drawn, plus a little: real charging is never dearer, so the
        # stop only fills in where the car cannot take a whole minimum step —
        # otherwise a car short of its target by less than one minimum step,
        # with its target at its limit, could not be planned at all.  Not in
        # a PV step (there the charger follows the real surplus), nor in a
        # step the car is not there for a whole minimum step (it leaves or
        # arrives, a top-off takes part of it): that is no stop by itself.
        ev_stop: dict[tuple[str, int], pulp.LpVariable] = {}
        stop_cost = []
        for goal in active_ev_goals:
            for t in T:
                key = (goal.asset_id, t)
                if key not in ev_on:
                    continue
                # No charger minimum in the outlook: a step there is not one session.
                min_wh = ev_min_w[goal.asset_id] * dur[t] if t < n_plan else 0.0
                max_wh = ev_max_w[goal.asset_id] * dur[t]
                floor = min_wh * ev_on[key]
                if min_wh > 0 and not goal.pv_only and (ev[key].upBound or 0.0) >= min_wh - 1e-6:
                    stop = pulp.LpVariable(f"ev_stop__{goal.asset_id}__{t}", lowBound=0, upBound=min_wh)
                    prob += stop <= min_wh * ev_grid[key], f"ev_stop_grid__{goal.asset_id}__{t}"
                    ev_stop[key] = stop
                    stop_cost.append(
                        (max(0.0, prices[t]) + self.money_scale * _EV_STOP_EUR_PER_KWH) / _WH * stop)
                    floor = floor - stop
                prob += ev[key] >= floor, f"ev_min__{goal.asset_id}__{t}"
                prob += ev[key] <= max_wh * ev_on[key], f"ev_max__{goal.asset_id}__{t}"
        if stop_cost:
            prob.setObjective(prob.objective + pulp.lpSum(stop_cost))
        self.ev_stop, self.prob = ev_stop, prob

    def _ev_journeys(self) -> None:
        """EV journey: the car's SoC over the plan."""
        T, active_ev_goals, dur, ev = self.T, self.active_ev_goals, self.dur, self.ev
        journeys, prob = self.journeys, self.prob
        starts = self.starts
        # A car with a journey has a stored energy per step (battery Wh at
        # the END of the step): what it charged, less what its trips use.
        #   * Every later target is a floor on it when it is due, and so is
        #     the next one when a trip comes before it.
        #   * It comes home from every trip with the reserve.
        #   * It stays within the charge limit (or where it is already, or
        #     gets to by a top-off above the limit).
        # The floors are soft at a price no tariff reaches, so a target that
        # cannot be met any more leaves the model feasible; each is cut to
        # what the car can hold then.  Energy a trip needs beyond what the
        # car has is charged elsewhere (``unmet``), at the same price.
        ev_soc: dict[tuple[str, int], pulp.LpVariable] = {}
        ev_miss: dict[tuple[str, str], pulp.LpVariable] = {}
        journey_cost = []
        miss_price = self.money_scale * _EV_TARGET_MISS_EUR_PER_KWH
        for goal in active_ev_goals:
            steps = journeys.get(goal.asset_id)
            if steps is None:
                continue
            a = goal.asset_id
            cap_wh = goal.capacity_kwh * _WH
            limit_wh = cap_wh * goal.journey.charge_limit_soc_pct / 100.0
            s0 = cap_wh * goal.current_soc_pct / 100.0
            eta = _ev_efficiency(goal)
            blocks = _topoffs(goal)
            ceiling: list[float] = []
            prev: Any = s0
            prev_ceiling = max(limit_wh, s0)
            for t in T:
                fixed = sum(b.battery_wh_in(starts[t], dur[t]) for b in blocks)
                use = steps.use_wh[t]
                prev_ceiling = max(limit_wh, prev_ceiling + fixed - use)
                ceiling.append(prev_ceiling)
                soc = pulp.LpVariable(f"ev_soc__{a}__{t}", lowBound=0, upBound=prev_ceiling + 1.0)
                balance = prev + eta * ev[(a, t)] + fixed - use
                if use > 0:
                    unmet = pulp.LpVariable(f"ev_unmet__{a}__{t}", lowBound=0)
                    ev_miss[(a, f"unmet__{t}")] = unmet
                    journey_cost.append(miss_price / _WH * unmet)
                    balance = balance + unmet
                prob += soc == balance, f"ev_soc_balance__{a}__{t}"
                ev_soc[(a, t)] = soc
                prev = soc

            # (name, step, SoC wanted at its end, price of a kWh short)
            floors: list[tuple[str, int | None, float, float]] = []
            if steps.use_before_deadline:
                floors.append((
                    "target0", _step_ending_by(starts, dur, goal.phase2_start_time),
                    min(goal.target_soc_pct, goal.charge_limit_soc_pct),
                    miss_price,
                ))
            floors += [
                (f"target{k + 1}", _step_ending_by(starts, dur, target.by),
                 target.soc_pct, miss_price)
                for k, target in enumerate(goal.journey.targets)
            ]
            if goal.journey.reserve_soc_pct > 0:
                floors += [
                    (f"reserve{k}", _step_containing(starts, dur, trip.arrive),
                     goal.journey.reserve_soc_pct, self.money_scale * _EV_RESERVE_MISS_EUR_PER_KWH)
                    for k, trip in enumerate(goal.journey.trips)
                ]
            for name, t, soc_pct, price in floors:
                if t is None:
                    continue
                want = min(cap_wh * soc_pct / 100.0, ceiling[t])
                miss = pulp.LpVariable(f"ev_miss__{a}__{name}", lowBound=0)
                prob += ev_soc[(a, t)] + miss >= want, f"ev_floor__{a}__{name}"
                ev_miss[(a, name)] = miss
                journey_cost.append(price / _WH * miss)
        if journey_cost:
            prob.setObjective(prob.objective + pulp.lpSum(journey_cost))
        self.ev_miss, self.ev_soc, self.prob = ev_miss, ev_soc, prob

    def _ev_power_curve(self) -> None:
        """EV learned power curve (core/learning/power_curve, #203)."""
        T, active_ev_goals, dur, ev = self.T, self.active_ev_goals, self.dur, self.ev
        ev_on, ev_soc = self.ev_on, self.ev_soc
        journeys, prob = self.journeys, self.prob
        # A car with a learned curve gains each slot at most what it reaches
        # at its most power from the SoC it has by then: the SoC it starts
        # the plan with plus what the plan charged before.
        for goal in active_ev_goals:
            curve = goal.power_curve
            if curve is None or goal.capacity_kwh <= 0:
                continue
            first = min(goal.charge_curve, key=lambda p: p.soc_pct) if goal.charge_curve else None
            eff = first.efficiency if first else 1.0
            pct_per_wh = 100.0 * eff / (goal.capacity_kwh * _WH)
            lines_by_h: dict[float, list[tuple[float, float]]] = {}
            charged = 0
            for t in T:
                key = (goal.asset_id, t)
                if key not in ev_on:
                    continue
                key_h = round(dur[t], 6)
                if key_h not in lines_by_h:
                    lines_by_h[key_h] = curve.step_lines(dur[t], goal.capacity_kwh, eff, CHARGE)
                if goal.asset_id in journeys:
                    # The SoC the car has by then, its trips included.
                    soc_start = (
                        ev_soc[(goal.asset_id, t - 1)] * (100.0 / (goal.capacity_kwh * _WH))
                        if t > 0 else goal.current_soc_pct
                    )
                else:
                    soc_start = goal.current_soc_pct + pct_per_wh * charged
                for k, (a_pct, s_pct) in enumerate(lines_by_h[key_h]):
                    prob += (
                        pct_per_wh * ev[key] <= a_pct + s_pct * soc_start,
                        f"ev_curve__{goal.asset_id}__{t}__{k}",
                    )
                charged = charged + ev[key]
        self.prob = prob

    def _ev_pv_cap(self) -> None:
        """EV source constraint: PV slot ⇒ capped to forecast surplus."""
        T, active_ev_goals, dur, ev = self.T, self.active_ev_goals, self.dur, self.ev
        ev_grid, ev_max_w = self.ev_grid, self.ev_max_w
        prob, site_net_load_wh = self.prob, self.site_net_load_wh
        # A slot is either grid-sourced (ev_grid=1 → Instant Charging, power
        # up to max) or PV-sourced (ev_grid=0 → openWB PV mode).  PV mode can
        # only track the real live surplus, so the plan must not assign more
        # than the forecast surplus — otherwise the planned energy silently
        # never materialises (and battery discharge would appear to "fill"
        # PV slots, mislabelling grid/battery energy as PV in the UI).
        for goal in active_ev_goals:
            for t in T:
                key = (goal.asset_id, t)
                if key not in ev_grid:
                    continue
                max_wh = ev_max_w[goal.asset_id] * dur[t]
                pv_surplus_wh = max(0.0, -site_net_load_wh[t])
                prob += (
                    ev[key] <= pv_surplus_wh + max_wh * ev_grid[key],
                    f"ev_pv_surplus__{goal.asset_id}__{t}",
                )
        self.prob = prob

    def _ev_deadlines(self) -> None:
        """EV phase-1 deadline constraints."""
        T, active_ev_goals, bat_max_charge_w, batteries = self.T, self.active_ev_goals, self.bat_max_charge_w, self.batteries
        dur, ev = self.dur, self.ev
        ev_max_w, ev_phase1_req_wh, export_prices, journeys = self.ev_max_w, self.ev_phase1_req_wh, self.export_prices, self.journeys
        net_load_wh, prices = self.net_load_wh, self.prices
        prob, sec_total_wh, step_h, tail_from = self.prob, self.sec_total_wh, self.step_h, self.tail_from
        ts_list = self.ts_list
        # Deadline inside the horizon: all of phase 1 must be delivered in
        # time.  What cannot be delivered any more (``ev_late``) costs
        # _EV_TARGET_MISS_EUR_PER_KWH, a price no tariff reaches: the plan
        # still charges whatever it can, and one car's target never makes
        # the whole plan infeasible (which would freeze every device).
        #
        # Deadline beyond the horizon (a far-off weekly target, or a
        # no-schedule pv_only goal whose target_by is ~7 days out): only the
        # part that can't physically fit after the horizon ends stays hard
        # (usually nothing). The rest is soft — each undelivered Wh is valued
        # halfway between the best export price and the cheapest import
        # price. PV surplus that would otherwise be exported still goes into
        # the car, but buying grid energy early for a deadline the plan
        # can't see yet never pays, and neither does draining the house
        # battery into the car (its stored energy is valued near the import
        # price). Forcing all of it into the horizon charged too early, and
        # for pv_only goals without enough forecast PV it made the whole
        # model infeasible, freezing every device on the previous plan.
        horizon_end = (
            ts_list[-1] + timedelta(hours=dur[-1] if tail_from is not None else step_h)
            if ts_list else None
        )
        future_value_per_wh = 0.0
        if prices:
            best_export = max(export_prices) if export_prices else 0.0
            future_value_per_wh = max(0.0, (min(prices) + best_export) / 2.0) / _WH
        ev_shortfall: dict[str, pulp.LpVariable] = {}
        # Learned driving habits: energy beyond the target, charged before a
        # deadline inside the horizon, is worth what charging it later is
        # expected to cost (goal.learned_value_eur_per_kwh, per wall kWh) up
        # to goal.learned_extra_kwh.  Only on hard deadlines: beyond the
        # horizon the soft phase-1 value above already covers the car.
        ev_ahead: dict[str, pulp.LpVariable] = {}
        ev_late: dict[str, pulp.LpVariable] = {}
        ahead_value = []

        def late(goal: EvChargingGoal) -> pulp.LpVariable:
            var = pulp.LpVariable(f"ev_late__{goal.asset_id}", lowBound=0)
            ev_late[goal.asset_id] = var
            return var

        for goal in active_ev_goals:
            req_wh = ev_phase1_req_wh[goal.asset_id]
            phase1_slots = [
                t for t in T
                if t < len(ts_list) and ts_list[t] < goal.phase2_start_time
            ]
            if not phase1_slots:
                continue
            hard_deadline = horizon_end is None or goal.phase2_start_time <= horizon_end
            ahead_wh = goal.learned_extra_kwh * _WH
            if (hard_deadline and ahead_wh > 10.0 and goal.learned_value_eur_per_kwh > 0
                    and not goal.pv_only and goal.asset_id not in journeys):
                delivered = pulp.lpSum(ev[(goal.asset_id, t)] for t in phase1_slots)
                ahead = pulp.LpVariable(f"ev_ahead__{goal.asset_id}", lowBound=0, upBound=ahead_wh)
                prob += (delivered + late(goal) >= max(0.0, req_wh) + ahead,
                         f"ev_phase1_deadline__{goal.asset_id}")
                ev_ahead[goal.asset_id] = ahead
                ahead_value.append(goal.learned_value_eur_per_kwh / _WH * ahead)
                continue
            if req_wh <= 10.0:   # < 10 Wh ≈ negligible
                continue
            delivered = pulp.lpSum(ev[(goal.asset_id, t)] for t in phase1_slots)
            if hard_deadline:
                prob += delivered + late(goal) >= req_wh, f"ev_phase1_deadline__{goal.asset_id}"
                continue
            hours_after = (goal.phase2_start_time - horizon_end).total_seconds() / 3600.0
            hard_wh = req_wh - ev_max_w[goal.asset_id] * hours_after
            if hard_wh > 10.0:
                prob += delivered + late(goal) >= hard_wh, f"ev_phase1_deadline__{goal.asset_id}"
            shortfall = pulp.LpVariable(f"ev_shortfall__{goal.asset_id}", lowBound=0)
            prob += delivered + shortfall >= req_wh, f"ev_phase1_soft__{goal.asset_id}"
            ev_shortfall[goal.asset_id] = shortfall
        if ev_shortfall:
            prob.setObjective(
                prob.objective + future_value_per_wh * pulp.lpSum(ev_shortfall.values())
            )
        if ahead_value:
            prob.setObjective(prob.objective - pulp.lpSum(ahead_value))
        if ev_late:
            prob.setObjective(
                prob.objective + self.money_scale * _EV_TARGET_MISS_EUR_PER_KWH / _WH
                * pulp.lpSum(ev_late.values())
            )

        # Tight per-step big-M (Wh): max possible grid import = consumption surplus
        # + max charge capacity of all batteries + max charge capacity of all EVs.
        # Used for the no_grid_charge constraints below.
        big_m = [
            max(0.0, net_load_wh[t])
            + sec_total_wh[t]
            + sum(bat_max_charge_w[s.device_id] * dur[t] for s in batteries)
            + sum(ev_max_w[g.asset_id] * dur[t] for g in active_ev_goals)
            for t in T
        ]
        self.big_m, self.ev_ahead, self.ev_late, self.prob = big_m, ev_ahead, ev_late, prob

    def _zone_direction(self) -> None:
        """Two-zone: no import and surplus at the same time."""
        K, T, bat_max_discharge_w, batteries = self.K, self.T, self.bat_max_discharge_w, self.batteries
        big_m, dur = self.big_m, self.dur
        g_imp, net_load_wh, p_imp, prob = self.g_imp, self.net_load_wh, self.p_imp, self.prob
        sec_p, sec_wh = self.sec_p, self.sec_wh
        x = self.x
        # The primary metering point carries one net flow.  When the primary
        # price is at least the secondary price, importing while passing
        # surplus on only costs money, so the LP never does it.  In steps
        # where the primary price is *lower* (a cheap spot hour vs. a flat
        # heat pump tariff) it would otherwise "buy" primary energy for the
        # secondary load — a path that does not exist — so those steps get a
        # binary that picks one direction.
        zone_dir: dict[int, pulp.LpVariable] = {}
        if sec_wh:
            x_max = [
                max(0.0, -net_load_wh[t])
                + sum(bat_max_discharge_w[s.device_id] * dur[t] for s in batteries)
                for t in T
            ]
            for t in T:
                if p_imp[t] >= max(sec_p[k][t] for k in K):
                    continue
                z = zone_dir[t] = pulp.LpVariable(f"zone_dir__{t}", cat="Binary")
                prob += g_imp[t] <= big_m[t] * z, f"zone_import__{t}"
                prob += x[t] <= x_max[t] * (1 - z), f"zone_surplus__{t}"
        self.prob, self.zone_dir = prob, zone_dir

    def _battery_constraints(self) -> None:
        """Battery constraints: forced charging, energy balance, limits."""
        T, bat_e_init_wh, bat_e_max_wh, bat_max_charge_w = self.T, self.bat_e_init_wh, self.bat_e_max_wh, self.bat_max_charge_w
        bat_max_discharge_w, batteries = self.bat_max_discharge_w, self.batteries
        big_m, c, conv, d = self.big_m, self.c, self.conv, self.d
        dur, e = self.dur, self.e
        forced_charge_w, n_plan, prob, self_wh = self.forced_charge_w, self.n_plan, self.prob, self.self_wh
        sg, site_imp = self.sg, self.site_imp
        u = self.u
        forced_steps: set[tuple[str, int]] = set()
        for sc in batteries:
            b = sc.device_id
            eta_c = sc.charge_efficiency
            eta_d = sc.discharge_efficiency
            e_init_wh = bat_e_init_wh[b]
            cap_wh = sc.capacity_kwh * _WH
            charge_curve = sc.charge_curve() if sc.charge_limits and cap_wh > 0 else None
            discharge_curve = sc.discharge_curve() if sc.discharge_limits and cap_wh > 0 else None
            charge_lines: dict[float, list[tuple[float, float]]] = {}
            discharge_lines: dict[float, list[tuple[float, float]]] = {}
            # A battery that charges on its own, whatever it is sent (it
            # calibrates its state of charge): the plan has it charge with
            # that power from the first step on until it is full, then it is
            # free again.  The steps are worked out here, on the same limits
            # as the model, and asked for with a small margin so that the
            # model stays feasible.
            forced_w = min((forced_charge_w or {}).get(b) or 0.0, bat_max_charge_w[b])
            e_forced_wh = e_init_wh

            for t in T:
                # Charge only when u=1; discharge only when u=0
                c_max_wh = bat_max_charge_w[b] * dur[t]
                d_max_wh = bat_max_discharge_w[b] * dur[t]
                prob += c[(b, t)] <= c_max_wh * u[(b, t)], f"c_max__{b}__{t}"
                prob += d[(b, t)] <= d_max_wh * (1 - u[(b, t)]), f"d_max__{b}__{t}"
                if forced_w > 0 and t < n_plan:
                    share = eta_c * conv.get((b, t), (1.0, 1.0))[0]
                    gain_wh = bat_e_max_wh[b] - e_forced_wh
                    if charge_curve is not None:
                        key_h = round(dur[t], 6)
                        if key_h not in charge_lines:
                            charge_lines[key_h] = charge_curve.step_lines(
                                dur[t], sc.capacity_kwh, eta_c, CHARGE)
                        soc_forced = e_forced_wh * (100.0 / cap_wh)
                        gain_wh = min([gain_wh] + [
                            cap_wh / 100.0 * (a_pct + s_pct * soc_forced)
                            for a_pct, s_pct in charge_lines[key_h]])
                    forced_wh = min(forced_w * dur[t], gain_wh / share) if share > 0 else 0.0
                    if forced_wh > 1.0:
                        prob += c[(b, t)] >= 0.98 * forced_wh, f"forced_charge__{b}__{t}"
                        forced_steps.add((b, t))
                        e_forced_wh += share * forced_wh
                    else:
                        forced_w = 0.0   # full: the device is done
                # PV-only charging: when this battery is charging (u=1), grid import must
                # be zero.  Via the energy balance this automatically caps total battery
                # charging to the available PV surplus and correctly accounts for all other
                # batteries competing for that surplus — unlike a static cap on c[b,t].
                # At night (u=0 because no economic incentive) the constraint is inactive,
                # so other batteries may still charge from the grid freely.
                if sc.no_grid_charge and (b, t) not in forced_steps:
                    prob += site_imp[t] <= big_m[t] * (1 - u[(b, t)]), f"no_grid_charge__{b}__{t}"

                # SoC dynamics (all in Wh; efficiency η is dimensionless — unchanged),
                # with the fixed loss while converting as the step's share
                # (conv, above), minus the constant self-consumption the
                # grid does not cover.
                e_prev = e_init_wh if t == 0 else e[(b, t - 1)]
                drain = (self_wh[(b, t)] - sg[(b, t)]) if (b, t) in sg else 0
                f_c, f_d = conv.get((b, t), (1.0, 1.0))
                prob += (
                    e[(b, t)] == e_prev + eta_c * f_c * c[(b, t)]
                    - f_d * d[(b, t)] / eta_d - drain,
                    f"soc__{b}__{t}",
                )
                # Learned power curve (core/learning/power_curve, #203): the stored
                # energy a step gains / loses is at most how far the battery
                # gets at its most power from the SoC it starts the step at.
                if charge_curve is not None or discharge_curve is not None:
                    soc_prev = e_prev * (100.0 / cap_wh)
                    key_h = round(dur[t], 6)
                    if charge_curve is not None:
                        if key_h not in charge_lines:
                            charge_lines[key_h] = charge_curve.step_lines(
                                dur[t], sc.capacity_kwh, eta_c, CHARGE)
                        for k, (a_pct, s_pct) in enumerate(charge_lines[key_h]):
                            prob += (
                                eta_c * f_c * c[(b, t)] <= cap_wh / 100.0 * (a_pct + s_pct * soc_prev),
                                f"c_curve__{b}__{t}__{k}",
                            )
                    if discharge_curve is not None:
                        if key_h not in discharge_lines:
                            discharge_lines[key_h] = discharge_curve.step_lines(
                                dur[t], sc.capacity_kwh, eta_d, DISCHARGE)
                        for k, (a_pct, s_pct) in enumerate(discharge_lines[key_h]):
                            prob += (
                                f_d * d[(b, t)] / eta_d <= cap_wh / 100.0 * (a_pct + s_pct * soc_prev),
                                f"d_curve__{b}__{t}__{k}",
                            )
        self.forced_steps, self.prob = forced_steps, prob

    def _ev_pv_no_import(self) -> None:
        """EV PV slots: no grid import while the car charges from PV."""
        T, active_ev_goals, big_m, dur = self.T, self.active_ev_goals, self.big_m, self.dur
        ev_grid, ev_min_w = self.ev_grid, self.ev_min_w
        ev_on, prob, site_imp, site_net_load_wh = self.ev_on, self.prob, self.site_imp, self.site_net_load_wh
        # A PV-labelled slot (ev_on=1, ev_grid=0) executes as openWB PV mode,
        # which only takes the real surplus left at the grid point. The
        # ev ≤ forecast-surplus cap alone let a battery charge from the same
        # surplus in the same slot (topping up from the grid), so the plan
        # counted PV energy for the car that the battery actually took.
        # Forbidding grid import in such slots makes car and batteries share
        # the real surplus — same approach as battery no_grid_charge.
        # pv_only goals have ev_grid fixed to 0, so this covers them too.
        # Only slots whose forecast surplus reaches the charger minimum can
        # be PV-labelled at all (ev ≥ min on one side, ev ≤ surplus on the
        # other), so the constraint is skipped elsewhere — adding it to every
        # slot made the model markedly slower for no effect.
        for goal in active_ev_goals:
            for t in T:
                key = (goal.asset_id, t)
                if key not in ev_on:
                    continue
                if max(0.0, -site_net_load_wh[t]) < ev_min_w[goal.asset_id] * dur[t]:
                    continue
                prob += (
                    site_imp[t] <= big_m[t] * (1 - ev_on[key] + ev_grid[key]),
                    f"no_grid_charge_ev__{goal.asset_id}__{t}",
                )
        self.prob = prob

    def _threshold_dynamics(self) -> None:
        """Threshold device value dynamics."""
        T, active_threshold_devices, ambient_series, dur = self.T, self.active_threshold_devices, self.ambient_series, self.dur
        initial_running, initial_vals = self.initial_running, self.initial_vals
        n_plan, prob, run, thermal_models = self.n_plan, self.prob, self.run, self.thermal_models
        val = self.val
        # First-order thermal model (core/learning/thermal_model.py), explicit Euler:
        #   v[t] = v[t-1] + dur × (c[t] − k × v[t-1] + gain × run[t])
        # with the drift c − k·v from ``ThermalModel.drift_terms``: relaxation
        # towards the ambient (forecast) or the learned equilibrium, so a
        # value held at the edge of its band drifts faster there and costs
        # more to hold.  gain < 0 for a cooling device ("reduces"), > 0 for
        # heating.  Without a pull (k = 0) this is the configured pair of
        # constant rates: +drift when off, −active when on (for "reduces").
        #
        # Start-up loss: a start (start[t] = 1 exactly when run[t] = 1 and the
        # device was off before; the t=0 transition uses its live state, so a
        # device found running has paid its start) loses
        # ``model.start_loss_h`` hours of running, taken from the steps from
        # the start on (``_start_loss_shares``).  A short run then costs what
        # it really costs, and the plan only makes one when the price
        # difference pays for it.  No loss: no start variables, today's model.
        models = thermal_models or {}
        ambients = ambient_series or {}
        start: dict[tuple[str, int], pulp.LpVariable] = {}
        for tc in active_threshold_devices:
            td_id = tc.device_id
            model = models.get(td_id) or ThermalModel.from_constraints(tc)
            gain = model.gains.get(device_mode(tc), 0.0)
            amb = ambients.get(td_id)
            v_init = initial_vals.get(td_id, (tc.bottom_threshold + tc.top_threshold) / 2.0)
            lost: dict[int, list[tuple[int, float]]] = {}
            loss_h = model.start_loss_h(device_mode(tc))
            if loss_h > 0.0 and abs(gain) > 0.0:
                run_init = 1.0 if initial_running.get(td_id) else 0.0
                free = 0 if run_init else _starts_without_loss(
                    tc, model, v_init, loss_h, dur, amb)
                for t in range(free, n_plan):
                    r_prev = run_init if t == 0 else run[(td_id, t - 1)]
                    s = pulp.LpVariable(f"start__{td_id}__{t}", lowBound=0, upBound=1)
                    start[(td_id, t)] = s
                    prob += s >= run[(td_id, t)] - r_prev, f"start_on__{td_id}__{t}"
                    prob += s <= run[(td_id, t)], f"start_runs__{td_id}__{t}"
                    prob += s <= 1 - r_prev, f"start_was_off__{td_id}__{t}"
                    for k, share in _start_loss_shares(loss_h, dur, t):
                        lost.setdefault(k, []).append((t, share))
            for t in T:
                v_prev = v_init if t == 0 else val[(td_id, t - 1)]
                c_t, k_t = _drift_terms(model, amb, t)
                drift = dur[t] * c_t - dur[t] * k_t * v_prev if k_t else dur[t] * c_t
                acting = dur[t] * run[(td_id, t)] - pulp.lpSum(
                    share * start[(td_id, s)] for s, share in lost.get(t, []))
                prob += (
                    val[(td_id, t)] == v_prev + drift + gain * acting,
                    f"val_dynamics__{td_id}__{t}",
                )
        if start:
            # Tie-break: of two plans that cost the same (the slots round a
            # run up to whole steps either way), the one with fewer starts.
            prob.setObjective(prob.objective + self.money_scale * _START_TIEBREAK_EUR
                              * pulp.lpSum(start.values()))
        self.ambients, self.models, self.prob, self.start = ambients, models, prob, start

    def _threshold_run_times(self) -> None:
        """Threshold min-runtime / min-offtime."""
        active_threshold_devices, ambients, dur, initial_hold_h = self.active_threshold_devices, self.ambients, self.dur, self.initial_hold_h
        initial_running, initial_vals = self.initial_running, self.initial_vals
        models, n_plan, prob, run = self.models, self.n_plan, self.prob, self.run
        # Compressor protection at the plan level (mirrors the live
        # ``ThresholdControlContributor`` safeguards), counted in hours over
        # the real slot lengths: a start at step t forces run=1 on the
        # following steps until min_runtime_h has passed since the start of
        # step t, a stop forces run=0 until min_offtime_h has.  Slot 0 is
        # partial (often well under a minute), so counting steps would let a
        # start in slot 0 meet the minimum with one real slot and the
        # contributor would then hold the device on past the plan.
        #
        # Standard min up/down-time formulation on the run[] binaries:
        #   start at t (run[t] − run[t−1] = 1) ⇒ run[t+k] ≥ 1  for k < up[t]
        #   stop  at t (run[t−1] − run[t] = 1) ⇒ run[t+k] ≤ 0  for k < down[t]
        # The t=0 transition uses the device's live on/off state, so a
        # plan-start blip is caught too.  What is left of a run or off time
        # that began before the plan (``initial_hold_h``, from the
        # contributor) is forced from step 0 on, see _forced_hold_steps.
        hold_steps: dict[str, int] = {}
        for tc in active_threshold_devices:
            td_id = tc.device_id
            run_init = 1.0 if initial_running.get(td_id) else 0.0
            for t in range(n_plan):
                r_prev = run_init if t == 0 else run[(td_id, t - 1)]
                for k in range(1, min(_steps_covering(dur, t, tc.min_runtime_h), n_plan - t)):
                    prob += (
                        run[(td_id, t + k)] >= run[(td_id, t)] - r_prev,
                        f"min_runtime__{td_id}__{t}__{k}",
                    )
                for k in range(1, min(_steps_covering(dur, t, tc.min_offtime_h), n_plan - t)):
                    prob += (
                        run[(td_id, t + k)] <= 1 - r_prev + run[(td_id, t)],
                        f"min_offtime__{td_id}__{t}__{k}",
                    )
            hold_h = initial_hold_h.get(td_id, 0.0)
            if hold_h <= 0.0:
                continue
            model = models.get(td_id) or ThermalModel.from_constraints(tc)
            n_hold = _forced_hold_steps(
                tc, model, initial_vals.get(td_id, (tc.bottom_threshold + tc.top_threshold) / 2.0),
                bool(run_init), hold_h, dur, ambients.get(td_id),
            )
            for t in range(n_hold):
                prob += (run[(td_id, t)] == run_init, f"initial_hold__{td_id}__{t}")
            if n_hold:
                hold_steps[td_id] = n_hold
        self.hold_steps, self.prob = hold_steps, prob

    def _variables(self) -> tuple[pulp.LpProblem, dict]:
        """The variables the caller reads the solution from."""
        c, conv, d, e = self.c, self.conv, self.d, self.e
        eg, ev = self.eg, self.ev
        ev_ahead, ev_grid, ev_late, ev_miss = self.ev_ahead, self.ev_grid, self.ev_late, self.ev_miss
        ev_on, ev_soc = self.ev_on, self.ev_soc
        ev_stop, forced_steps, g_exp, g_imp = self.ev_stop, self.forced_steps, self.g_exp, self.g_imp
        hold_steps, prob = self.hold_steps, self.prob
        run, s_imp, start, u = self.run, self.s_imp, self.start, self.u
        u_relaxed, val = self.u_relaxed, self.val
        x, zone_dir = self.x, self.zone_dir
        variables = {"c": c, "d": d, "u": u, "e": e, "g_imp": g_imp, "g_exp": g_exp, "s_imp": s_imp, "x": x, "ev": ev, "ev_on": ev_on, "ev_grid": ev_grid, "ev_ahead": ev_ahead, "ev_soc": ev_soc, "ev_miss": ev_miss, "ev_late": ev_late, "ev_stop": ev_stop, "run": run, "val": val, "start": start,
                     "zone_dir": zone_dir, "u_relaxed": u_relaxed,
                     "hold_steps": hold_steps,
                     "forced_steps": forced_steps,
                     "conversion": conv, "bought": eg}
        return prob, variables

