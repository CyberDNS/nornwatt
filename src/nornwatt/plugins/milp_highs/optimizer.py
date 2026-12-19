"""MilpHigsOptimizer — cost-minimising MILP optimizer using the HiGHS solver.

Algorithm overview
------------------
Time is discretised into fixed-length steps of ``step_minutes`` (default 60).
For each storage device *b* (taken from ``context.storage_constraints``) and
each time step *t* the model introduces four groups of decision variables:

    c[b,t]  — AC energy charged into the battery   (Wh, ≥ 0)
    d[b,t]  — AC energy discharged from the battery (Wh, ≥ 0)
    u[b,t]  — direction: 1 = charging, 0 = discharging/idle; binary only
              where charging and discharging at once could pay (prices
              ≤ 0, no_grid_charge), continuous elsewhere (relax_direction)
    e[b,t]  — stored energy at END of step *t*       (Wh)

All LP variables use Wh (not kWh) for better numerical conditioning: whole-watt
power values produce exact integer Wh coefficients (e.g. 4140 W × 0.25 h = 1035 Wh
exactly, vs 4.14 kW × 0.25 h = 1.0350000000000001 kWh with float rounding).
Prices are scaled to €/Wh internally. Public APIs (ControlIntent, StorageConstraints)
still use kW and kWh; conversion happens at the _build_model boundary.

Grid energy consumed per step (positive = import, negative = export):

    g[t] = net_load[t] + Σ_b c[b,t] − Σ_b d[b,t]

SoC dynamics (with charge efficiency ηc and discharge efficiency ηd):

    e[b,t] = e[b,t−1] + ηc · c[b,t] − d[b,t] / ηd

Grid energy split into import and export (both ≥ 0):

    g_imp[t]  — energy drawn from the grid  (Wh, ≥ 0)
    g_exp[t]  — energy fed into the grid    (Wh, ≥ 0)
    g_imp[t] − g_exp[t] = net_load[t] + Σ_b c[b,t] − Σ_b d[b,t]

Objective (minimise net electricity cost over the horizon):

    min Σ_t [ import_price[t] · g_imp[t] − export_price[t] · g_exp[t] ]

Because ``import_price[t] > export_price[t] ≥ 0`` always holds in practice,
the solver will never simultaneously import and export in the same step
(no extra binary variable is needed to prevent this).

The export price is resolved from the tariff in ``context.tariffs`` that
is the site's feed-in tariff (``OptimizationContext.feed_in_tariff_id``).

Separately billed loads (``context.secondary_loads``)
-----------------------------------------------------
A load on its own tariff behind a cascaded meter (e.g. a heat pump) is not
part of ``net_load``.  The site is then modelled as two zones:

    primary    g_imp[t] − x[t]          = net_load[t] + Σ_b c − Σ_b d + …
    secondary  Σ_k s_imp[k,t] + x[t]    = Σ_k load[k,t] + g_exp[t]

``x[t] ≥ 0`` is the primary zone's surplus; it feeds the secondary loads
first and only the remainder ``g_exp`` is exported.  ``g_imp`` is priced at
the primary tariff, ``s_imp[k]`` at load *k*'s own tariff.  This is what
makes the economics right: every extra kWh a battery or car draws costs the
primary price no matter how large the heat pump load is, while surplus used
by the heat pump only saves the (usually lower) heat pump price.

Inputs from OptimizationContext
 --------------------------------
* ``storage_constraints`` — physical limits of every storage device.
* ``device_states``        — initial SoC (``soc_pct``) per device.
* ``forecasts``            — ``ForecastQuantity.PRICE``,
                             ``ForecastQuantity.PV_GENERATION``,
                             ``ForecastQuantity.CONSUMPTION`` (all in kW).
* ``tariffs``              — used as a fallback for prices when no PRICE
                             forecast is present.
* ``horizon``              — planning window (default 24 h).
* ``outlook``              — time after the horizon planned in coarse steps.

Outlook (#110)
--------------
The steps of ``step_minutes`` cover ``context.horizon``; this is the plan the
control loop follows.  ``context.outlook`` adds the days after it in steps of
``outlook_step_minutes`` to the same model, on the estimated prices and the
forecasts that reach that far: a deadline after the horizon is then a hard
constraint whose energy goes to the cheapest slots of the whole span, and the
batteries' end value applies at the end of the outlook instead of the end of
the horizon.  An outlook step takes the mean of the fine steps it covers
(price, PV, load); the charger minimum and the on/off steps of threshold
devices are not modelled there (a car may charge any energy in an hour, a
cooler runs a share of it).  Only the horizon's part is returned as intents
and flows; the outlook's flows are ``EnergyPlan.outlook``.

End value
---------
Energy left in a battery at the end of the plan (the horizon, or the outlook
when there is one) is worth its cost basis (``context.battery_cost_basis``,
the planner ledger) plus the battery's wear per stored kWh
(``degradation_cost_per_kwh``).  Energy the next day's PV surplus would
replace (``context.battery_refill_kwh``) is worth less, see ``terminal_split``.
Inside the solver the end value also carries the battery's planning margin.

Planning margin
---------------
Energy charged from the grid (beyond the site's forecast PV surplus of the
step) pays the battery's planning margin (``planning_margin_per_kwh``) per
stored kWh on top of wear, so a grid trade is only planned when its expected
gain clears it.  The margin is a hurdle of the plan, never a booked cost.

Estimated prices
----------------
A price the forecast estimates (one with a range, ``context.price_low`` /
``price_high``) is planned with caution (``estimated_price_caution``, a share
of the range): a battery charging from the grid (the grid share, as for the
margin) at an estimated price pays the distance to the upper edge on top,
and energy bought from the grid within the plan that is used at an estimated
price is worth the distance to the lower edge less.  Energy the battery holds
at the start, or stores from PV surplus, is used at the estimate: each
battery keeps a second account of the grid-bought energy it holds
(``eg``), and only what it takes from that account (``dg``) is counted at
the lower edge.  A grid purchase is planned only if it still pays when the
estimated prices move against it at both ends.  Like the margin, this only
steers the plan: nothing books these edges, and the end value of stored
energy stays as above.

Output
------
An ``EnergyPlan`` whose ``intents`` contain one ``ControlIntent`` per
(device, timestep) pair.  Modes used:

* ``"charge_from_pv"``   — absorb PV surplus only; never increase grid import.
* ``"charge_from_grid"`` — charge at planned power; grid import is allowed.
* ``"discharge"``        — reduce import at site level; no export crossing.
* ``"grid_feed_in"``     — actively push stored energy into the grid.
"""

from __future__ import annotations

import asyncio
import bisect
import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pulp

from ...assets.ev import EvChargingGoal, EvTopOff, compute_wall_kwh, later_topoffs
from ...core.models import (
    ControlIntent,
    EnergyPlan,
    ForecastPoint,
    ForecastQuantity,
    PlanFlow,
    SolveStats,
    StorageConstraints,
    TariffPoint,
    ThresholdConstraints,
)
from ...core.optimizer import OptimizationContext
from ...core.power_charge import (
    INTERVAL_H,
    PowerChargeContext,
    interval_start,
    month_key,
)
from ...core.power_curve import CHARGE, DISCHARGE
from ...core.tariff import direction_of, feed_in_schedule
from ...core.thermal_model import ThermalModel, device_mode
from .explain import ExplainInputs, explain, solve_duals

_log = logging.getLogger(__name__)

# Default electricity price used when no tariff or forecast is available.
_DEFAULT_PRICE_EUR_KWH = 0.30

# Internal LP unit scale: all energy variables are in Wh, not kWh.
# Prices are divided by this factor (€/kWh → €/Wh); energies are multiplied
# by it (kWh → Wh) at the _build_model boundary and divided back in the
# extract functions. Using Wh lets whole-watt power values produce exact
# integer energy coefficients, improving LP numerical conditioning.
_WH = 1000.0

# Premium on a battery's self-consumption taken from the grid (€/Wh, on top
# of the import price) — see the SoC dynamics in _build_model.
_SELF_GRID_PREMIUM = 0.25 / _WH

# Cost of importing beyond the grid connection limit (€/kWh).  A
# lexicographic priority far above any energy price: flexible loads are
# always planned below the limit; only a forecast inflexible load above it
# is allowed through (instead of making the model infeasible).
_GRID_LIMIT_PENALTY_EUR_PER_KWH = 10.0


# The solver's absolute gap floor (€): it stops once the plan is provably
# within this much of the best one, however small the relative gap that
# ``precision`` asks for (except at precision 1.0).  Forecast errors are
# far larger; proving the last cents took most of the solve time (#72).
_GAP_ABS_EUR = 0.01

# Rounds of re-solving where a relaxed battery direction charged and
# discharged in the same step (see _build_model, relax_direction).
_MAX_REPAIR_ROUNDS = 2

# Energy (Wh) below which a battery step counts as not charging / not
# discharging when checking the relaxed direction.
_DIRECTION_EPS_WH = 0.5


class _WarmHiGHS(pulp.HiGHS):
    """HiGHS with a (sparse) start: values of integer variables by name.

    pulp's HiGHS API class has no warm start; ``setSolution`` with the
    integers alone lets HiGHS complete the rest with an LP.  ``start_used``
    tells afterwards whether the solver took it: True when its first
    improving solution is the start, False when it rejected it, None when
    there was none to offer.
    """

    def __init__(self, *args: Any, start: dict[str, float] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.start = start or {}
        self.start_used: bool | None = None

    def callSolver(self, lp: pulp.LpProblem) -> None:
        model = lp.solverModel
        index: list[int] = []
        value: list[float] = []
        if self.start:
            for v in lp.variables():
                x = self.start.get(v.name)
                if x is not None and v.cat == pulp.LpInteger:
                    index.append(v.index)
                    value.append(float(x))
        if index:
            model.setSolution(len(index), index, value)
            self.start_used = False
            seen = False

            def first_solution(event: Any) -> None:
                nonlocal seen
                if seen:
                    return
                seen = True
                sol = event.data_out.mip_solution
                self.start_used = all(abs(sol[i] - x) < 0.5 for i, x in zip(index, value, strict=True))

            model.cbMipImprovingSolution.subscribe(first_solution)
        model.run()


class MilpHigsOptimizer:
    """Cost-minimising MILP optimizer backed by the HiGHS solver (via PuLP).

    Parameters
    ----------
    step_minutes:
        Duration of each planning time step in minutes.  Must be a divisor
        of 60 or a multiple of 60.  Default is 60 (one-hour steps).
    precision:
        Speed/accuracy trade-off in [0, 1], controlling two solver knobs:

        * MIP gap tolerance, log-linear: 0.0 → 1e-2 (may leave ~a cent on
          the table), 0.5 → ~3e-6, 1.0 → 1e-9 (nano-euro exact).  Below
          1.0 the solver also stops once the plan is provably within
          ``gap_abs_eur`` (default 1 cent) of the best one, however small
          the relative gap: proving the last cents took most of the solve
          time (#72), and forecasts are far less certain than that.
        * Solve time limit: 5 s at 0.0 rising linearly to 60 s at ~1.0;
          exactly 1.0 disables the limit. When the limit is reached HiGHS
          returns the best plan found so far (still typically within a few
          cents of optimal — good incumbents are found in the first
          seconds; the long tail is spent *proving* optimality).

        The ~1e-4 € tie-break terms (battery priority, PV first) are below
        either gap; the polish (below) makes them count again.
    gap_abs_eur:
        Absolute gap floor (€), see ``precision``.
    polish:
        Solve the plan once more as an LP with its on/off decisions fixed,
        to optimality: what the solver left within its gap among the
        continuous decisions (which battery, how much, when within the same
        on/off pattern) is decided exactly.
    relax_direction:
        Model a battery's charge/discharge direction as continuous where
        doing both at once cannot pay (see ``_build_model``), and repair the
        steps where the solution still does both.
    warm_start:
        Start each solve from the previous plan's on/off decisions (matched
        by device and slot time).
    outlook_step_minutes:
        Step length of the outlook (``context.outlook``), rounded to a
        multiple of ``step_minutes``.
    estimated_price_caution:
        Share (0 … 1) of an estimated price's range a battery's grid trade is
        counted with (see "Estimated prices" in the module docstring).  0 =
        the estimate itself.
    """

    def __init__(
        self,
        step_minutes: int = 60,
        precision: float = 0.5,
        outlook_step_minutes: int = 60,
        estimated_price_caution: float = 0.0,
        gap_abs_eur: float = _GAP_ABS_EUR,
        polish: bool = True,
        relax_direction: bool = True,
        warm_start: bool = True,
    ) -> None:
        self._step_min = step_minutes
        self._gap_abs_eur = gap_abs_eur
        self._polish = polish
        self._relax_direction = relax_direction
        self._warm_start = warm_start
        self._precision = min(max(float(precision), 0.0), 1.0)
        # An outlook step is a whole number of plan steps (it takes their mean).
        self._outlook_step_min = max(1, round(outlook_step_minutes / step_minutes)) * step_minutes
        self._price_caution = min(max(float(estimated_price_caution), 0.0), 1.0)
        # The last plan's on/off decisions (warm start of the next solve):
        # the devices it was made for and the value per (kind, device, slot).
        self._last_binaries: tuple[tuple, dict[tuple[str, str, datetime], float]] | None = None

    # ------------------------------------------------------------------
    # Public interface — Optimizer protocol
    # ------------------------------------------------------------------

    async def optimize(self, context: OptimizationContext) -> EnergyPlan:
        """Run the MILP optimisation and return the resulting EnergyPlan."""
        step_h = self._step_min / 60.0
        step_td = timedelta(minutes=self._step_min)
        horizon_h = int(context.horizon.total_seconds() / 3600)

        n_steps = max(0, int(context.horizon / step_td))
        if n_steps == 0:
            return EnergyPlan(horizon_hours=horizon_h, step_minutes=self._step_min)

        real_now = context.now or datetime.now(timezone.utc)
        _now = real_now.replace(second=0, microsecond=0)
        # Floor to the step boundary so timestamps align with price/PV forecasts
        now = _now - timedelta(minutes=_now.minute % self._step_min)
        timestamps = [now + step_td * t for t in range(n_steps)]
        # Slot 0 started up to a step ago — only the part still ahead of us is
        # plannable. Every energy bound and energy→power conversion uses
        # these per-slot durations, so the first slot neither over-promises
        # capacity nor under-states the live setpoint.
        first_slot_h = max(1 / 60, (now + step_td - real_now).total_seconds() / 3600.0)
        dur_h = [min(step_h, first_slot_h)] + [step_h] * (n_steps - 1)

        # ── Outlook: coarse steps after the horizon (see module docstring) ──
        n_fine = n_steps
        fine_end = now + step_td * n_fine
        samples = [1] * n_fine          # plan steps each slot covers
        for start, end in _outlook_slots(
            fine_end, fine_end + context.outlook, step_td,
            timedelta(minutes=self._outlook_step_min),
        ):
            timestamps.append(start)
            samples.append(round((end - start) / step_td))
            dur_h.append((end - start).total_seconds() / 3600.0)
        n_steps = len(timestamps)
        slot_starts = [max(timestamps[0], real_now)] + timestamps[1:]
        span = context.horizon + (context.outlook if n_steps > n_fine else timedelta(0))

        def series(points: list[ForecastPoint]) -> list[float]:
            return _interpolate_kw(points, timestamps, samples, step_td)

        # ── Prices ────────────────────────────────────────────────────
        prices = await self._resolve_prices(context, timestamps, samples, span)
        export_prices = await self._resolve_export_prices(context, timestamps, samples, span)
        # Caution with estimated prices: per slot, the share of the distance
        # from the estimate up to its range's upper edge (charging from the
        # grid) and down to its lower edge (grid-bought energy used).
        price_caution: tuple[list[float], list[float]] | None = None
        if self._price_caution > 0 and (context.price_low or context.price_high):
            base = context.forecasts.get(ForecastQuantity.PRICE, [])
            up = _edge_distance(context.price_high, base, timestamps, samples, step_td, +1)
            down = _edge_distance(context.price_low, base, timestamps, samples, step_td, -1)
            if any(up) or any(down):
                price_caution = (
                    [self._price_caution * x for x in up],
                    [self._price_caution * x for x in down],
                )

        # ── Net load (kWh per step) ────────────────────────────────────
        # net_load > 0  → home consumes from grid
        # net_load < 0  → PV surplus fed to grid (before battery action)
        consumption_kw = series(context.forecasts.get(ForecastQuantity.CONSUMPTION, []))
        pv_kw = series(context.forecasts.get(ForecastQuantity.PV_GENERATION, []))

        # ── Live-PV blend for the current hour ────────────────────────
        # Hourly PV forecasts (e.g. pvforecast iobroker) often return 0 or a
        # stale value for the current clock-hour.  Anchor the current slot to
        # the live device reading (ground truth), then approach the forecast
        # linearly so the series lands on the forecast value at the end of
        # the hour — correcting both under- and over-forecasts without
        # distorting anything beyond the current hour.
        storage_ids = {sc.device_id for sc in context.storage_constraints}
        ev_ids = {g.device_id for g in context.ev_charging_goals}
        producer_ids = context.producer_device_ids
        live_pv_kw = sum(
            abs(state.power_w) / 1000.0
            for device_id, state in context.device_states.items()
            if state.power_w is not None
            and state.power_w < -100          # meaningful production (>100 W)
            and device_id not in storage_ids
            and device_id not in ev_ids
            # When the context knows which devices are PV producers, restrict
            # to those only — bidirectional meters also report negative power
            # when the site is exporting, which would falsely inflate the floor.
            and (not producer_ids or device_id in producer_ids)
        )
        if live_pv_kw > 0.1:
            current_hour_end = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            # Forecast value we blend toward: the first slot at/after hour end.
            fc_end = next(
                (p for ts, p in zip(timestamps, pv_kw) if ts >= current_hour_end),
                None,
            )
            span_s = max(1.0, (current_hour_end - now).total_seconds())
            blended: list[float] = []
            for ts, p in zip(timestamps, pv_kw):
                if ts >= current_hour_end:
                    blended.append(p)
                elif fc_end is None:
                    blended.append(max(p, live_pv_kw))  # no anchor — legacy floor
                else:
                    frac = min(1.0, max(0.0, (ts - now).total_seconds() / span_s))
                    blended.append(live_pv_kw * (1.0 - frac) + fc_end * frac)
            pv_kw = blended

        # ── Separately billed loads (e.g. heat pump on its own tariff) ──
        # CONSUMPTION is the site total; carve these loads out of it so the
        # primary zone only carries what is billed at the primary price.
        secondary_kw = [series(sl.load) for sl in context.secondary_loads]
        secondary_prices = [series(sl.prices) for sl in context.secondary_loads]
        if secondary_kw:
            consumption_kw = [
                max(0.0, c - sum(kw[t] for kw in secondary_kw))
                for t, c in enumerate(consumption_kw)
            ]
        secondary_load = [
            [kw[t] * dur_h[t] for t in range(n_steps)] for kw in secondary_kw
        ]

        net_load = [(c - p) * d for c, p, d in zip(consumption_kw, pv_kw, dur_h)]

        # ── EV phase-2 top-off: add mandatory instant-charge load ─────
        # Phase 2 (charge_limit → target_soc) is scheduled just before the
        # deadline at max_charge_kw.  Adding it to net_load lets the MILP
        # plan house batteries and grid around this known demand.
        ev_goals: list[EvChargingGoal] = context.ev_charging_goals
        base_net_load = net_load
        net_load = _with_mandatory_load(base_net_load, ev_goals, slot_starts, dur_h)

        # ── Storage devices ────────────────────────────────────────────
        batteries = context.storage_constraints
        if not batteries:
            _log.info("MilpHigsOptimizer: no storage constraints — returning empty plan")
            return EnergyPlan(horizon_hours=horizon_h, step_minutes=self._step_min)

        initial_energy = self._initial_energy(batteries, context)

        # ── Terminal value: cost basis + wear ──────────────────────────
        # What 1 kWh left in the battery at the end of the plan is worth:
        # what it cost (the planner ledger's cost basis) plus the wear of
        # storing it again (degradation_cost_per_kwh).  The plan does not use
        # stored energy below what it cost, and refilling it later would cost
        # the wear on top.  The same rule for every battery, with and without
        # an outlook.  Wear is added here, not stored in the ledger: the
        # ledger's basis decays with the spot floor, wear does not.
        cost_bases = context.battery_cost_basis or {}
        terminal_value_basis: dict[str, float] = {
            sc.device_id: cost_bases.get(sc.device_id, 0.0) + sc.degradation_cost_per_kwh
            for sc in batteries
        }
        # Inside the solver only, the end value of a battery that may charge
        # from the grid also carries its planning margin
        # (planning_margin_per_kwh): refilling the energy would take a trade
        # that has to clear it, as charging does in the objective, so the
        # plan does not give up energy at its end more readily than a trade
        # would buy it.  A PV-only battery is refilled by PV, which pays no
        # margin.  Every value reported (explanation, planned saving) is
        # terminal_value_basis, without the margin.
        solver_terminal_value: dict[str, float] = {
            sc.device_id: terminal_value_basis[sc.device_id]
            + (0.0 if sc.no_grid_charge else sc.planning_margin_per_kwh)
            for sc in batteries
        }
        # ── Terminal value above the PV refill ─────────────────────────
        # Energy left at the end that the next day's PV surplus would have
        # stored anyway only pushes that PV out to the grid: above
        # max − refill it is worth the feed-in price per stored kWh
        # (export / η_c), floored at its cost basis and capped at the end
        # value above (cost basis + wear).
        terminal_split: dict[str, tuple[float, float]] = {}
        export_end = export_prices[-1] if export_prices else 0.0
        for sc in batteries:
            refill = context.battery_refill_kwh.get(sc.device_id)
            if refill is None or refill <= 0:
                continue
            e_min = sc.capacity_kwh * sc.min_soc_pct / 100.0
            e_max = sc.capacity_kwh * sc.max_soc_pct / 100.0
            keep = max(e_min, e_max - refill)
            low = max(cost_bases.get(sc.device_id, 0.0),
                      export_end / max(sc.charge_efficiency, 1e-6))
            low = min(low, solver_terminal_value[sc.device_id])
            terminal_split[sc.device_id] = (keep, low)
        if terminal_split:
            _log.debug(
                "MilpHigsOptimizer: terminal value above the PV refill: %s",
                {b: f"{v:.3f} €/kWh above {k:.2f} kWh" for b, (k, v) in terminal_split.items()},
            )
        _log.debug(
            "MilpHigsOptimizer: terminal value (cost basis + wear) €/kWh: %s",
            {sc.device_id: round(terminal_value_basis[sc.device_id], 4) for sc in batteries},
        )

        # ── Threshold devices ──────────────────────────────────────────
        threshold_devices = context.threshold_constraints
        initial_threshold_values = self._initial_threshold_values(threshold_devices, context)
        initial_threshold_running = self._initial_threshold_running(threshold_devices, context)
        initial_threshold_hold = self._initial_threshold_hold(
            threshold_devices, context, initial_threshold_running, real_now
        )
        thermal_models = {
            tc.device_id: context.thermal_models.get(tc.device_id) or ThermalModel.from_constraints(tc)
            for tc in threshold_devices
        }
        ambient_series = {
            device_id: series(points)
            for device_id, points in context.ambient_forecasts.items()
            if points
        }

        # ── Build and solve the MILP model ─────────────────────────────
        # Solving again without a car's goal (see below) builds the model
        # once more with the other goals.
        async def solve(ev_goals: list[EvChargingGoal], net_load: list[float]) -> Any:
            t_build = time.monotonic()
            prob, variables = self._build_model(
                n_steps, step_h, batteries, net_load, prices, export_prices,
                initial_energy, context.battery_cost_basis, solver_terminal_value,
                terminal_split=terminal_split,
                ev_goals=ev_goals, timestamps=timestamps,
                threshold_devices=threshold_devices,
                initial_threshold_values=initial_threshold_values,
                initial_threshold_running=initial_threshold_running,
                initial_threshold_hold_h=initial_threshold_hold,
                thermal_models=thermal_models, ambient_series=ambient_series,
                dur_h=dur_h, slot_starts=slot_starts,
                secondary_load=secondary_load, secondary_prices=secondary_prices,
                max_import_w=(
                    context.max_import_kw * _WH if context.max_import_kw is not None else None
                ),
                power_charges=context.power_charges,
                tail_from=n_fine if n_steps > n_fine else None,
                forced_charge_w={
                    sc.device_id: st.forced_charge_w for sc in batteries
                    if (st := context.device_states.get(sc.device_id)) is not None
                    and st.forced_charge_w is not None and st.forced_charge_w > 0
                },
                relax_direction=self._relax_direction,
                price_caution=price_caution,
            )
            stats = _model_stats(prob)
            stats.steps = n_steps
            stats.build_s = round(time.monotonic() - t_build, 3)
            # The gap is relative to the cost of the whole span: with an outlook
            # the same share would leave more of the horizon's cost undecided.
            gap_scale = sum(dur_h[:n_fine]) / sum(dur_h)
            binaries = _binary_vars(variables, timestamps)
            devices = _device_key(batteries, ev_goals, threshold_devices)
            start = self._warm_values(binaries, devices) if self._warm_start else {}
            relaxed: set[tuple[str, int]] = variables["u_relaxed"]
            status = pulp.LpStatusNotSolved
            t0 = time.monotonic()
            # A battery charging and discharging in the same step (only possible
            # where its direction is relaxed, see _build_model) is repaired by
            # making those steps binary again and solving once more; the second
            # repair makes every step binary (the exact model).
            for repair in range(_MAX_REPAIR_ROUNDS + 1):
                solver = self._get_solver(gap_scale, start=start)
                stats.time_limit_s = solver.timeLimit
                # Solve in a worker thread: prob.solve() blocks for up to the full
                # time limit, and running it on the event loop would freeze every
                # API endpoint (and the control loop) for the duration.
                status = await asyncio.to_thread(prob.solve, solver)
                if repair == 0 and start:
                    stats.warm_start = getattr(solver, "start_used", None)
                _solve_info(prob, stats)
                if pulp.LpStatus[status] not in ("Optimal", "Feasible") or not relaxed:
                    break
                both = _charging_and_discharging(variables, relaxed)
                if not both or repair == _MAX_REPAIR_ROUNDS:
                    break
                stats.repair_rounds = repair + 1
                to_fix = both if repair == 0 else set(relaxed)
                _log.info("MilpHigsOptimizer: %d battery steps charge and discharge at once — "
                          "solving again with them binary", len(both))
                for key in to_fix:
                    variables["u"][key].cat = pulp.LpInteger
                relaxed -= to_fix
                # The plan just found, with the repaired steps one way or the
                # other, is the next round's start.
                start = _solution_start(variables, relaxed)
            stats.solve_s = round(time.monotonic() - t0, 3)
            stats.binaries = sum(1 for v in prob.variables() if v.cat == pulp.LpInteger)
            _log.info(
                "MilpHigsOptimizer: solved in %.2fs — %d steps, %d batteries, %d EVs, status=%s%s "
                "(build %.2fs, %d variables, %d binaries, %d constraints%s%s)",
                stats.solve_s,
                n_steps,
                len(batteries),
                len([g for g in (ev_goals or []) if g.connected]),
                pulp.LpStatus[status],
                _quality_suffix(stats),
                stats.build_s, stats.variables, stats.binaries, stats.constraints,
                "" if stats.warm_start is None else
                ", warm start used" if stats.warm_start else ", warm start rejected",
                f", {stats.repair_rounds} repair rounds" if stats.repair_rounds else "",
            )
            return prob, variables, status, stats, binaries, devices, relaxed

        prob, variables, status, stats, binaries, devices, relaxed = await solve(ev_goals, net_load)
        dropped: list[str] = []
        if pulp.LpStatus[status] not in ("Optimal", "Feasible"):
            # No plan at all freezes every device: a car whose goal cannot
            # be planned must not take the batteries and the rest with it.
            # Planning again without one car's goal at a time (then without
            # all of them) finds the car; a model that stays infeasible
            # without any car goal fails as before.
            for ids, goals in _without_car_goals(ev_goals):
                _log.warning(
                    "MilpHigsOptimizer: solver returned %r — planning again without the "
                    "charging goal of %s", pulp.LpStatus[status], ", ".join(ids))
                retry = await solve(goals, _with_mandatory_load(base_net_load, goals, slot_starts, dur_h))
                if pulp.LpStatus[retry[2]] in ("Optimal", "Feasible"):
                    prob, variables, status, stats, binaries, devices, relaxed = retry
                    ev_goals, dropped = goals, list(ids)
                    _log.warning(
                        "MilpHigsOptimizer: planned without the charging goal of %s",
                        ", ".join(ids))
                    break
        stats.dropped_car_goals = dropped

        if pulp.LpStatus[status] not in ("Optimal", "Feasible"):
            # Do NOT emit an empty plan here: the caller (server._run_plan_inner)
            # publishes whatever this returns, and an empty plan would wipe
            # every device's intents — including any EV mandatory top-off
            # block — for the rest of this cycle. Raising instead makes the
            # caller keep the previous (still valid) plan in place while this
            # is investigated; the next planning cycle tries again.
            raise RuntimeError(
                f"MilpHigsOptimizer: solver returned {pulp.LpStatus[status]!r} — "
                f"keeping previous plan (n_steps={n_steps}, "
                f"batteries={len(batteries)}, "
                f"evs={len([g for g in (ev_goals or []) if g.connected])})"
            )

        # ── Starts: the on/off pattern of devices with a start-up loss ──
        # A start loses well under a cent of running, below the solver's
        # absolute gap, so the plan above may keep a start it does not need.
        # Deciding those devices' on/off steps once more, everything else as
        # solved, at a tight gap makes each start count.
        if variables.get("start"):
            await asyncio.to_thread(_refine_starts, prob, variables)

        # The next plan starts from this one's decisions.
        self._last_binaries = (devices, _solution_values(binaries, variables))

        # ── Polish: the on/off decisions as solved, everything else optimal ──
        # The solver stops once the plan is provably within its gap; the
        # tiny tie-break terms (battery priority, PV first) are below it.
        # Solving the LP with every on/off decision fixed makes them count
        # again, and gives the duals the plan's reasons come from.
        t_polish = time.monotonic()
        duals = await asyncio.to_thread(
            solve_duals, prob, self._polish, _direction_fixings(variables, relaxed))
        if self._polish and _charging_and_discharging(variables, relaxed):
            # An idle step left free took both directions (a tie): fix all.
            duals = await asyncio.to_thread(
                solve_duals, prob, True, _direction_fixings(variables, relaxed, idle=0.0))
        stats.polish_s = round(time.monotonic() - t_polish, 3)

        # ── Extract schedule → EnergyPlan ─────────────────────────────
        intents = _extract_intents(batteries, variables, timestamps, dur_h)
        ev_intents = _extract_ev_intents(
            ev_goals, variables, timestamps, dur_h
        )
        # Phase-2 intents (mandatory top-off slots, handled outside the MILP).
        # A slot counts if it *overlaps* the forced window, not only if it
        # starts inside it — otherwise the slot "now" falls in is dropped
        # whenever forcing begins mid-slot, and the plan shows charging
        # starting at the next slot while the control loop is already
        # charging. Power is the charger's actual draw; reserved_kwh is only
        # the overlapping part of the slot.
        for goal in ev_goals:
            blocks = _topoffs(goal)
            for t, ts in enumerate(timestamps):
                inside = [b for b in blocks if b.overlap_h(slot_starts[t], dur_h[t]) > 0]
                if not inside:
                    continue
                mandatory_kwh = _topoff_kwh(inside, slot_starts[t], dur_h[t])
                existing = next(
                    (i for i in ev_intents
                     if i.device_id == goal.device_id and i.timestep == ts),
                    None,
                )
                if existing is not None:
                    # Phase-1 energy was also planned in this boundary slot:
                    # merge into a single intent so the control loop sees one.
                    ev_intents.remove(existing)
                    mandatory_kwh += existing.reserved_kwh
                ev_intents.append(ControlIntent(
                    device_id=goal.device_id,
                    timestep=ts,
                    power_kw=round(max(b.power_kw for b in inside), 4),
                    grid_allowed=True,
                    reserved_kwh=round(mandatory_kwh, 4),
                ))
        for goal in ev_goals:
            if not goal.connected:
                continue
            scheduled_kwh = sum(
                i.reserved_kwh for i in ev_intents if i.device_id == goal.device_id
            )
            required_kwh = goal.phase1_required_kwh + goal.phase2_required_kwh
            # Overdue goals are handled entirely outside the MILP (the
            # contributor forces full power directly, see EvChargerContributor)
            # since target_by is already in the past — nothing to schedule here.
            # Tolerance: the phase-1 deadline constraint snaps to the step
            # grid, so up to ~1 step's worth of energy near the window
            # boundary can legitimately be "missing" here while still being
            # delivered in real time by the continuous control loop.
            tolerance_kwh = max(0.1, goal.max_charge_kw * step_h * 1.5)
            # Deadline beyond the horizon: only what's worth charging now is
            # planned (see the soft phase-1 constraint), the rest comes later.
            beyond_horizon = goal.phase2_start_time > timestamps[-1] + timedelta(hours=dur_h[-1])
            under_scheduled = (
                not goal.overdue and not beyond_horizon
                and scheduled_kwh < required_kwh - tolerance_kwh
            )
            _log.info(
                "MilpHigsOptimizer: EV %r scheduled %.1f/%.1f kWh (phase1=%.1f phase2=%.1f) "
                "by %s%s",
                goal.asset_id, scheduled_kwh, required_kwh,
                goal.phase1_required_kwh, goal.phase2_required_kwh,
                goal.target_by.isoformat(),
                " — deadline beyond planning horizon, rest planned later" if beyond_horizon
                else " — UNDER-SCHEDULED, target will likely be missed" if under_scheduled
                else "",
            )
        threshold_intents = _extract_threshold_intents(threshold_devices, variables, timestamps)

        # Solved site-level flows per step — includes internal adjustments
        # (live-PV floor, phase-2 loads) so the UI shows grid import/export
        # consistent with the plan instead of re-deriving from raw forecasts.
        g_imp_v = variables["g_imp"]
        g_exp_v = variables["g_exp"]
        s_imp_v = variables["s_imp"]

        def _site_import_wh(t: int) -> float:
            # Site import = primary zone + every separately billed load.
            return (pulp.value(g_imp_v[t]) or 0.0) + sum(
                pulp.value(v) or 0.0 for (_, tt), v in s_imp_v.items() if tt == t
            )

        # Slot economics for the savings accounting (core/savings.py): the
        # solved battery and EV energies plus the inputs the unplanned site
        # is simulated on.
        def _kw(var: pulp.LpVariable | None, t: int) -> float:
            return (pulp.value(var) or 0.0) / _WH / dur_h[t] if var is not None else 0.0

        blocks_by_car = {goal.asset_id: _topoffs(goal) for goal in ev_goals}

        def _ev_kw(t: int) -> dict[str, float]:
            out: dict[str, float] = {}
            for goal in ev_goals:
                if not goal.connected:
                    continue
                kw = _kw(variables["ev"].get((goal.asset_id, t)), t)
                kw += _topoff_kwh(blocks_by_car[goal.asset_id], slot_starts[t], dur_h[t]) / dur_h[t]
                if kw > 1e-6:
                    out[goal.device_id] = round(kw, 4)
            return out

        def _threshold_kw_by_device(t: int) -> dict[str, float]:
            # An outlook step runs a device for a share of the step.
            out: dict[str, float] = {}
            for tc in threshold_devices:
                share = pulp.value(variables["run"].get((tc.device_id, t))) or 0.0
                if t >= n_fine:
                    out[tc.device_id] = tc.rated_power_kw * share
                else:
                    out[tc.device_id] = tc.rated_power_kw if share > 0.5 else 0.0
            return out

        def _threshold_kw(t: int) -> float:
            return sum(_threshold_kw_by_device(t).values())

        def _battery_kw(sc: StorageConstraints, t: int) -> float:
            return _kw(variables["c"][(sc.device_id, t)], t) - _kw(variables["d"][(sc.device_id, t)], t)

        def _device_kw(t: int) -> dict[str, float]:
            # What each controlled device is planned to do in the step: the
            # device's own line in the outlook, where there are no intents.
            out = {sc.device_id: round(_battery_kw(sc, t), 4) for sc in batteries}
            out.update(_ev_kw(t))
            for device_id, kw in _threshold_kw_by_device(t).items():
                out[device_id] = round(out.get(device_id, 0.0) + kw, 4)
            return out

        # The car's SoC at the end of each step, per chargepoint: the
        # journey's SoC where the model follows it, else what the car started
        # with plus what the plan charges (the top-off included).
        ev_soc_v = variables["ev_soc"]
        ev_soc_pct: dict[str, list[float]] = {}
        for goal in ev_goals:
            if not goal.connected or goal.capacity_kwh <= 0:
                continue
            cap_wh = goal.capacity_kwh * _WH
            eta = _ev_efficiency(goal)
            blocks = blocks_by_car[goal.asset_id]
            stored = cap_wh * goal.current_soc_pct / 100.0
            series: list[float] = []
            for t in range(len(timestamps)):
                var = ev_soc_v.get((goal.asset_id, t))
                if var is not None:
                    stored = pulp.value(var) or 0.0
                else:
                    stored += eta * (pulp.value(variables["ev"].get((goal.asset_id, t))) or 0.0)
                    stored += sum(b.battery_wh_in(slot_starts[t], dur_h[t]) for b in blocks)
                    stored = min(stored, cap_wh)
                series.append(round(stored / cap_wh * 100.0, 1))
            ev_soc_pct[goal.device_id] = series

        flows = [
            PlanFlow(
                timestep=ts,
                pv_kw=round(pv_kw[t], 4),
                grid_import_kw=round(_site_import_wh(t) / _WH / dur_h[t], 4),
                grid_export_kw=round((pulp.value(g_exp_v[t]) or 0.0) / _WH / dur_h[t], 4),
                hours=dur_h[t],
                load_kw=round(consumption_kw[t] + _threshold_kw(t), 4),
                storage_kw=round(sum(_battery_kw(sc, t) for sc in batteries), 4),
                stored_kwh={
                    sc.device_id: round(
                        (pulp.value(variables["e"][(sc.device_id, t)]) or 0.0) / _WH, 4
                    )
                    for sc in batteries
                },
                ev_kw=_ev_kw(t),
                device_kw=_device_kw(t),
                ev_soc_pct={cid: soc[t] for cid, soc in ev_soc_pct.items()},
                secondary_kw=[round(kw[t], 4) for kw in secondary_kw],
                secondary_prices=[pr[t] for pr in secondary_prices],
                import_price=prices[t],
                export_price=export_prices[t],
            )
            for t, ts in enumerate(timestamps)
        ]

        all_intents = intents + ev_intents + threshold_intents
        self._explain(
            duals, all_intents, flows,
            ExplainInputs(
                variables=variables,
                batteries=batteries,
                ev_goals=ev_goals,
                threshold_devices=threshold_devices,
                start_loss_h={
                    tc.device_id: thermal_models[tc.device_id].start_loss_h(device_mode(tc))
                    for tc in threshold_devices
                },
                timestamps=timestamps,
                slot_starts=slot_starts,
                dur_h=dur_h,
                prices=prices,
                export_prices=export_prices,
                terminal_value=terminal_value_basis,
                price_up=price_caution[0] if price_caution else None,
                price_down=price_caution[1] if price_caution else None,
                price_estimated=_estimated_slots(
                    context.price_estimated, timestamps, samples, step_td) or None,
                mandatory_overlap_h={
                    (goal.device_id, t): h
                    for goal in ev_goals
                    for t in range(n_steps)
                    if (h := sum(b.overlap_h(slot_starts[t], dur_h[t])
                                 for b in blocks_by_car[goal.asset_id])) > 0
                },
                later_topoffs={
                    goal.device_id: [b.later for b in blocks_by_car[goal.asset_id] if b.later]
                    for goal in ev_goals
                    if any(b.later for b in blocks_by_car[goal.asset_id])
                },
            ),
        )

        # Charging the device does on its own: said so, whatever the prices.
        forced = {(b, timestamps[t]) for b, t in variables["forced_steps"]}
        for intent in intents:
            if (intent.device_id, intent.timestep) in forced and intent.power_kw > 0:
                intent.device_forced = True
                intent.grid_allowed = True
                intent.reason = (
                    f"The battery charges on its own with {intent.power_kw:.1f} kW until it is "
                    "full, whatever Nornwatt sends: it calibrates its state of charge."
                )
                intent.binding_constraints = []

        # Only the horizon is the plan; the outlook's flows go with it for display.
        return EnergyPlan(
            # A replayed plan is made at the recorded moment.
            **({"created_at": context.now} if context.now is not None else {}),
            horizon_hours=horizon_h,
            step_minutes=self._step_min,
            intents=[i for i in all_intents if i.timestep < fine_end],
            flows=flows[:n_fine],
            outlook=flows[n_fine:],
            solve=stats,
        )

    def _explain(
        self,
        duals: dict[str, float] | None,
        intents: list[ControlIntent],
        flows: list[PlanFlow],
        inputs: ExplainInputs,
    ) -> None:
        """Fill in the reasons, binding constraints and shadow prices of the
        plan (``explain.py``) from the *duals* of the polish.  Leaves them
        empty when the duals are unavailable; never fails the plan."""
        t0 = time.monotonic()
        if duals is None:
            return
        try:
            result = explain(duals, inputs)
        except Exception:  # noqa: BLE001 — explanations are optional
            _log.warning("MilpHigsOptimizer: explaining the plan failed", exc_info=True)
            return
        slot = {ts: t for t, ts in enumerate(inputs.timestamps)}
        for flow in flows:
            t = slot.get(flow.timestep)
            if t is not None and t < len(result.marginal):
                flow.marginal_price_eur_per_kwh = result.marginal[t]
        for intent in intents:
            r = result.reasons.get((intent.device_id, slot.get(intent.timestep, -1)))
            if r is None:
                continue
            intent.reason = r.reason
            intent.binding_constraints = r.binding
            intent.energy_value_eur_per_kwh = r.energy_value
        _log.debug("MilpHigsOptimizer: plan explained in %.2fs", time.monotonic() - t0)

    # ------------------------------------------------------------------
    # Model construction
    # ------------------------------------------------------------------

    def _build_model(
        self,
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
    ) -> tuple[pulp.LpProblem, dict]:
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
        """
        prob = pulp.LpProblem("energy_cost_optimizer", pulp.LpMinimize)
        T = range(n_steps)

        # ── Input boundary: kW → W, kWh → Wh, €/kWh → €/Wh ─────────────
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

        # ── Decision variables (all energy in Wh) ─────────────────────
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

        # ── EV charging variables (energy in Wh) ──────────────────────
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

        # ── Threshold device variables ─────────────────────────────────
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
            _GRID_LIMIT_PENALTY_EUR_PER_KWH / _WH * pulp.lpSum(limit_excess.values())
            if limit_excess else 0
        )

        power_cost = (
            _power_charge_cost(prob, power_charges, site_imp, starts, dur, self._step_min)
            if power_charges is not None and power_charges.charges and starts
            else 0
        )

        # ── Objective ─────────────────────────────────────────────────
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
            priority_tiebreak = 1e-5 / _WH * pulp.lpSum(e[(pb, t)] for t in T)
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
            pv_priority_tiebreak = 1e-4 / _WH * pulp.lpSum(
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
        ev_grid_tiebreak = 1e-3 * pulp.lpSum(ev_grid.values()) if ev_grid else 0

        # EV urgency tiebreak: a tiny cost growing with slot index on phase-1
        # EV energy, so among equally priced slots the earliest wins. Without
        # it, flat price windows are fully degenerate and each 15-minute
        # replan could pick different, later slots — deferring charging
        # right up to the deadline. 2e-8 €/Wh per slot ≈ 0.1 ct/kWh per 12 h
        # of delay: large enough to clear the solver's gap for multi-kWh
        # shifts, small enough that a genuinely cheaper later slot still wins.
        ev_urgency = (
            2e-8 * pulp.lpSum(t * ev[(g, t)] for (g, t) in ev_on)
            if ev_on else 0
        )

        self_grid_cost = pulp.lpSum(_SELF_GRID_PREMIUM * v for v in sg.values()) if sg else 0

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

        # ── Constraints ───────────────────────────────────────────────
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

        # ── EV semi-continuous constraints (min current) ───────────────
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
                    stop_cost.append((max(0.0, prices[t]) + _EV_STOP_EUR_PER_KWH) / _WH * stop)
                    floor = floor - stop
                prob += ev[key] >= floor, f"ev_min__{goal.asset_id}__{t}"
                prob += ev[key] <= max_wh * ev_on[key], f"ev_max__{goal.asset_id}__{t}"
        if stop_cost:
            prob.setObjective(prob.objective + pulp.lpSum(stop_cost))

        # ── EV journey: the car's SoC over the plan ────────────────────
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
                    journey_cost.append(_EV_TARGET_MISS_EUR_PER_KWH / _WH * unmet)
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
                    _EV_TARGET_MISS_EUR_PER_KWH,
                ))
            floors += [
                (f"target{k + 1}", _step_ending_by(starts, dur, target.by),
                 target.soc_pct, _EV_TARGET_MISS_EUR_PER_KWH)
                for k, target in enumerate(goal.journey.targets)
            ]
            if goal.journey.reserve_soc_pct > 0:
                floors += [
                    (f"reserve{k}", _step_containing(starts, dur, trip.arrive),
                     goal.journey.reserve_soc_pct, _EV_RESERVE_MISS_EUR_PER_KWH)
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

        # ── EV learned power curve (core/power_curve, #203) ────────────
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

        # ── EV source constraint: PV slot ⇒ capped to forecast surplus ─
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

        # ── EV phase-1 deadline constraints ───────────────────────────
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
                prob.objective + _EV_TARGET_MISS_EUR_PER_KWH / _WH * pulp.lpSum(ev_late.values())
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

        # ── Two-zone: no import and surplus at the same time ───────────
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
                # Learned power curve (core/power_curve, #203): the stored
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

        # ── EV PV slots: no grid import while the car charges from PV ────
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

        # ── Threshold device value dynamics ───────────────────────────
        # First-order thermal model (core/thermal_model.py), explicit Euler:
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
            prob.setObjective(prob.objective + _START_TIEBREAK_EUR * pulp.lpSum(start.values()))

        # ── Threshold min-runtime / min-offtime ────────────────────────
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

        variables = {"c": c, "d": d, "u": u, "e": e, "g_imp": g_imp, "g_exp": g_exp, "s_imp": s_imp, "x": x, "ev": ev, "ev_on": ev_on, "ev_grid": ev_grid, "ev_ahead": ev_ahead, "ev_soc": ev_soc, "ev_miss": ev_miss, "ev_late": ev_late, "ev_stop": ev_stop, "run": run, "val": val, "start": start,
                     "zone_dir": zone_dir, "u_relaxed": u_relaxed,
                     "hold_steps": hold_steps,
                     "forced_steps": forced_steps,
                     "conversion": conv, "bought": eg}
        return prob, variables

    # ------------------------------------------------------------------
    # Price resolution
    # ------------------------------------------------------------------

    async def _resolve_export_prices(
        self,
        context: OptimizationContext,
        timestamps: list[datetime],
        samples: list[int] | None = None,
        span: timedelta | None = None,
    ) -> list[float]:
        """Return an export (feed-in) price (€/kWh) for every timestamp: that
        of the site's feed-in tariff (``context.feed_in_tariff_id``), 0.0
        (no export revenue) without one."""
        sched = await feed_in_schedule(context.tariffs, context.feed_in_tariff_id,
                                       span or context.horizon)
        if not sched:
            return [0.0] * len(timestamps)
        points = [ForecastPoint(timestamp=tp.timestamp, value=tp.price_eur_per_kwh)
                  for tp in sched]
        return _interpolate_kw(points, timestamps, samples, self._step_td)

    async def _resolve_prices(
        self,
        context: OptimizationContext,
        timestamps: list[datetime],
        samples: list[int] | None = None,
        span: timedelta | None = None,
    ) -> list[float]:
        """Return a price (€/kWh) for every timestamp.

        Priority:
        1. ``ForecastQuantity.PRICE`` forecast points in the context.
        2. First purchase tariff in ``context.tariffs`` via ``price_schedule``.
        3. Hard-coded default (``_DEFAULT_PRICE_EUR_KWH``).
        """
        price_fc = context.forecasts.get(ForecastQuantity.PRICE, [])
        if price_fc:
            return _interpolate_kw(price_fc, timestamps, samples, self._step_td)

        for tariff in context.tariffs.values():
            if direction_of(tariff) == "export":
                continue
            try:
                sched: list[TariffPoint] = await tariff.price_schedule(span or context.horizon)
                if not sched or not any(tp.price_eur_per_kwh > 0.001 for tp in sched):
                    _log.debug(
                        "MilpHigsOptimizer: tariff %r has no non-zero import prices — skipping",
                        tariff.tariff_id,
                    )
                    continue
                points = [
                    ForecastPoint(timestamp=tp.timestamp, value=tp.price_eur_per_kwh)
                    for tp in sched
                ]
                _log.debug(
                    "MilpHigsOptimizer: using tariff %r for prices", tariff.tariff_id
                )
                return _interpolate_kw(points, timestamps)
            except Exception as exc:  # noqa: BLE001
                _log.warning(
                    "MilpHigsOptimizer: tariff %r failed: %s", tariff.tariff_id, exc
                )

        _log.warning(
            "MilpHigsOptimizer: no price data available — using default %.2f €/kWh",
            _DEFAULT_PRICE_EUR_KWH,
        )
        return [_DEFAULT_PRICE_EUR_KWH] * len(timestamps)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _initial_energy(
        batteries: list[StorageConstraints],
        context: OptimizationContext,
    ) -> dict[str, float]:
        """Return initial stored energy (kWh) keyed by device_id."""
        result: dict[str, float] = {}
        for sc in batteries:
            e_min = sc.capacity_kwh * sc.min_soc_pct / 100.0
            e_max = sc.capacity_kwh * sc.max_soc_pct / 100.0
            state = context.device_states.get(sc.device_id)
            if state is not None and state.soc_pct is not None:
                raw_energy = sc.capacity_kwh * state.soc_pct / 100.0
                result[sc.device_id] = max(e_min, min(e_max, raw_energy))
            else:
                default_soc_pct = (sc.min_soc_pct + sc.max_soc_pct) / 2.0
                result[sc.device_id] = sc.capacity_kwh * default_soc_pct / 100.0
                _log.warning(
                    "MilpHigsOptimizer: no SoC for %r — assuming %.0f%%",
                    sc.device_id,
                    default_soc_pct,
                )
        return result

    @staticmethod
    def _initial_threshold_values(
        threshold_devices: list[ThresholdConstraints],
        context: OptimizationContext,
    ) -> dict[str, float]:
        """Return initial measured value keyed by device_id.

        Reads ``DeviceState.extra["measured_value"]``; falls back to the
        midpoint of [bottom_threshold, top_threshold] when absent.
        """
        result: dict[str, float] = {}
        for tc in threshold_devices:
            state = context.device_states.get(tc.device_id)
            measured: float | None = None
            if state is not None:
                raw = state.extra.get("measured_value")
                if raw is not None:
                    measured = float(raw)
            if measured is None:
                measured = (tc.bottom_threshold + tc.top_threshold) / 2.0
                _log.warning(
                    "MilpHigsOptimizer: no measured_value for threshold device %r"
                    " — assuming midpoint %.2f %s",
                    tc.device_id,
                    measured,
                    tc.unit,
                )
            # Clamp into the allowed band: an out-of-bounds live value (sensor
            # overshoot past a threshold) would otherwise make the val[] bounds
            # infeasible and collapse the entire plan. The emergency override
            # in the contributor handles the real out-of-bounds correction.
            if not (tc.bottom_threshold <= measured <= tc.top_threshold):
                clamped = min(max(measured, tc.bottom_threshold), tc.top_threshold)
                _log.warning(
                    "MilpHigsOptimizer: measured value %.2f %s for %r is outside"
                    " [%.2f, %.2f] — clamping to %.2f for planning",
                    measured,
                    tc.unit,
                    tc.device_id,
                    tc.bottom_threshold,
                    tc.top_threshold,
                    clamped,
                )
                measured = clamped
            result[tc.device_id] = measured
        return result

    @staticmethod
    def _initial_threshold_running(
        threshold_devices: list[ThresholdConstraints],
        context: OptimizationContext,
    ) -> dict[str, bool]:
        """Return whether each threshold device is currently running.

        Uses the same >50%-of-rated-power heuristic as the control
        contributor. Needed so the min-runtime/offtime constraints see the
        correct on/off state at the plan boundary (step 0).
        """
        result: dict[str, bool] = {}
        for tc in threshold_devices:
            state = context.device_states.get(tc.device_id)
            result[tc.device_id] = (
                state is not None
                and state.power_w is not None
                and state.power_w > tc.rated_power_kw * 500.0
            )
        return result

    @staticmethod
    def _initial_threshold_hold(
        threshold_devices: list[ThresholdConstraints],
        context: OptimizationContext,
        running: dict[str, bool],
        now: datetime,
    ) -> dict[str, float]:
        """Hours left of each device's minimum run or off time.

        Counted from when the control loop last switched it
        (``context.threshold_state_since``), and only while the device is
        still in that state: the contributor holds it exactly that long.
        """
        result: dict[str, float] = {}
        for tc in threshold_devices:
            since = context.threshold_state_since.get(tc.device_id)
            if since is None or since[0] != running.get(tc.device_id, False):
                continue
            minimum = tc.min_runtime_h if since[0] else tc.min_offtime_h
            left = minimum - (now - since[1]).total_seconds() / 3600.0
            if left > 0.0:
                result[tc.device_id] = left
        return result

    @property
    def _step_td(self) -> timedelta:
        return timedelta(minutes=self._step_min)

    def _warm_values(
        self,
        binaries: list[tuple[tuple[str, str, datetime], pulp.LpVariable, pulp.LpVariable | None]],
        devices: tuple,
    ) -> dict[str, float]:
        """The last plan's decisions as a start for *binaries* (by variable
        name), matched by device and slot time; none when the devices
        changed since."""
        if self._last_binaries is None or self._last_binaries[0] != devices:
            return {}
        last = self._last_binaries[1]
        return {
            var.name: last[key] for key, var, _ in binaries
            if var.cat == pulp.LpInteger and key in last
        }

    def _get_solver(self, gap_scale: float = 1.0, start: dict[str, float] | None = None) -> pulp.LpSolver:
        """Return the HiGHS solver; fall back to CBC if unavailable.

        Both the MIP gap and the time limit follow ``precision`` (see class
        docstring). The time limit is the safety net: pulp maps a HiGHS
        time-limit stop to LpStatusOptimal with the best incumbent, so the
        plan degrades to "best found in N seconds" instead of going empty.
        The limit is only omitted at precision 1.0 (legacy exact mode).
        Below 1.0 the absolute gap is at least ``gap_abs_eur`` (default
        ``_GAP_ABS_EUR``).  *start*: values of integer variables by name
        (warm start, ``_WarmHiGHS``).
        """
        p = self._precision
        gap = 10.0 ** -(2.0 + 7.0 * p) * gap_scale
        time_limit = None if p >= 1.0 else 5.0 + 55.0 * p
        gap_abs = gap
        if p < 1.0:
            gap_abs = max(gap, self._gap_abs_eur)
        if "HiGHS" in pulp.listSolvers(onlyAvailable=True):
            return _WarmHiGHS(msg=False, gapAbs=gap_abs, gapRel=gap, timeLimit=time_limit, start=start)
        _log.warning("MilpHigsOptimizer: HiGHS not available — falling back to CBC")
        # No timeLimit for CBC: pulp maps its time-limit stop to "Not Solved",
        # which the caller would turn into an empty plan.
        return pulp.PULP_CBC_CMD(msg=False, gapRel=gap)


# ──────────────────────────────────────────────────────────────────────────────
# Module-level helpers
# ──────────────────────────────────────────────────────────────────────────────


def _with_mandatory_load(
    net_load: list[float], ev_goals: list[EvChargingGoal],
    slot_starts: list[datetime], dur_h: list[float],
) -> list[float]:
    """*net_load* (kWh per step) with the cars' mandatory top-off blocks
    (phase 2, at a fixed power just before the deadline) added."""
    net_load = list(net_load)
    for goal in ev_goals:
        blocks = _topoffs(goal)
        for b in blocks:
            if b.later is None:
                continue
            _log.info(
                "MilpHigsOptimizer: EV %r top-off to %.0f%% %.1f kWh from %s to %s",
                goal.asset_id, b.later.target_soc_pct, b.later.wall_kwh,
                b.start.isoformat(), b.end.isoformat(),
            )
        if not goal.connected or goal.phase2_required_kwh <= 0.01:
            for t in range(len(net_load)):
                net_load[t] += _topoff_kwh(blocks, slot_starts[t], dur_h[t])
            continue
        mandatory_slots = 0
        for t in range(len(net_load)):
            if _mandatory_overlap_h(goal, slot_starts[t], dur_h[t]) > 0:
                mandatory_slots += 1
            net_load[t] += _topoff_kwh(blocks, slot_starts[t], dur_h[t])
        # overdue goals have phase2_start_time == now, target_by in the
        # past — there's no sensible future window to inject, and the
        # contributor forces full power regardless (see EvChargerContributor).
        # A window narrower than one step can also legitimately land
        # between two grid points and register 0 slots even though it's
        # neither overdue nor infeasible — the continuous control loop
        # still executes it correctly, only this coarse-grid MILP view
        # can't represent it, so that case stays informational too.
        _log.info(
            "MilpHigsOptimizer: EV %r mandatory block %.1f kWh over %d slot(s) "
            "from %s to %s (infeasible=%s overdue=%s)",
            goal.asset_id, goal.phase2_required_kwh, mandatory_slots,
            goal.phase2_start_time.isoformat(), goal.target_by.isoformat(),
            goal.infeasible, goal.overdue,
        )
    return net_load


def _without_goal(goal: EvChargingGoal) -> EvChargingGoal:
    """*goal* with nothing to reach: the car stays in the plan (and is told
    not to charge where nothing pays for it), its target, top-off, journey
    and learned extra energy are left out."""
    return replace(
        goal, target_soc_pct=min(goal.target_soc_pct, goal.current_soc_pct),
        phase1_required_kwh=0.0, phase2_required_kwh=0.0, phase2_duration_h=0.0,
        infeasible=False, overdue=False, learned_extra_kwh=0.0, learned_value_eur_per_kwh=0.0,
        learned_soc_pct=None, learned_need_kwh=0.0, journey=None,
    )


def _without_car_goals(
    ev_goals: list[EvChargingGoal],
) -> Iterator[tuple[tuple[str, ...], list[EvChargingGoal]]]:
    """The goals to plan with when the plan with all of them is infeasible:
    without one car's goal at a time, then without every car's goal, each
    with the ids of the cars left out."""
    cars = [g.asset_id for g in ev_goals if g.connected]

    def without(ids: tuple[str, ...]) -> list[EvChargingGoal]:
        return [_without_goal(g) if g.connected and g.asset_id in ids else g for g in ev_goals]

    for car in cars:
        yield (car,), without((car,))
    if len(cars) > 1:
        yield tuple(cars), without(tuple(cars))


def _steps_covering(dur: list[float], t: int, hours: float) -> int:
    """Number of steps from *t* on (at least 1) whose real lengths add up to
    *hours*, capped at the end of the horizon."""
    total = 0.0
    k = 0
    while t + k < len(dur) and (k == 0 or total < hours - 1e-6):
        total += dur[t + k]
        k += 1
    return k


# The re-solve of the on/off steps of devices with a start-up loss
# (``_refine_starts``): its absolute gap (€; a start loses 0.1–1 ct, so the
# gap is far below one, and proving more takes the solver much longer) and
# time limit (s).
_STARTS_GAP_ABS_EUR = 5e-5
_STARTS_TIME_LIMIT_S = 5.0
# Tie-break per start (€): far below a start's real cost, above the gap of
# the re-solve.
_START_TIEBREAK_EUR = 1e-4


def _refine_starts(prob: pulp.LpProblem, variables: dict) -> bool:
    """Solve *prob* again with every integer fixed as solved except the
    on/off steps of the threshold devices that have start variables, to a
    tight gap, starting from the plan as solved.  Keeps the new values when
    they cost less; otherwise (or on any failure) the plan stays as it was.
    Returns whether it changed the plan."""
    if "HiGHS" not in pulp.listSolvers(onlyAvailable=True):
        return False
    devices = {d for d, _t in variables["start"]}
    free = {v.name for (d, _t), v in variables["run"].items() if d in devices}
    all_vars = prob.variables()
    values = {v.name: v.varValue for v in all_vars}
    before = pulp.value(prob.objective)
    fixed = [(v, v.lowBound, v.upBound) for v in all_vars
             if v.cat == pulp.LpInteger and v.name not in free]
    start = {name: float(round(values[name] or 0.0)) for name in free}
    keep = False
    try:
        for v, _lo, _hi in fixed:
            v.lowBound = v.upBound = float(round(v.varValue or 0.0))
        solver = _WarmHiGHS(msg=False, gapAbs=_STARTS_GAP_ABS_EUR, gapRel=1e-9,
                            timeLimit=_STARTS_TIME_LIMIT_S, start=start)
        status = prob.solve(solver)
        after = pulp.value(prob.objective)
        keep = (
            pulp.LpStatus[status] == "Optimal" and before is not None and after is not None
            and after < before - _STARTS_GAP_ABS_EUR
        )
        return keep
    except Exception:  # noqa: BLE001 — a refinement, never fail a plan
        _log.warning("MilpHigsOptimizer: re-solving the starts failed", exc_info=True)
        return False
    finally:
        for v, lo, hi in fixed:
            v.lowBound, v.upBound = lo, hi
        if not keep:
            for v in all_vars:
                v.varValue = values[v.name]


def _start_loss_shares(loss_h: float, dur: list[float], t: int) -> list[tuple[int, float]]:
    """``(step, hours)``: the running time a start at step *t* loses, taken
    from step *t* on, each step at most its length (a dead time longer than
    a step reaches into the next)."""
    out: list[tuple[int, float]] = []
    left, k = loss_h, t
    while left > 1e-9 and k < len(dur):
        share = min(left, dur[k])
        out.append((k, share))
        left -= share
        k += 1
    return out


def _ambient_at(ambient: list[float] | None, k: int) -> float | None:
    """The ambient forecast at step *k* (``None`` without one: the model then
    uses its fit's mean)."""
    return ambient[k] if ambient else None


def _drift_terms(model: ThermalModel, ambient: list[float] | None, k: int) -> tuple[float, float]:
    """``(c, k)`` of the drift ``c − k · value`` at step *k*."""
    return model.drift_terms(_ambient_at(ambient, k))


def _starts_without_loss(
    tc: ThresholdConstraints,
    model: ThermalModel,
    v_init: float,
    loss_h: float,
    dur: list[float],
    ambient: list[float] | None,
) -> int:
    """Steps from 0 on whose start carries no start-up loss in this plan.

    A device that is off at its threshold must start at once; with the loss
    its value would pass the threshold before it acts, and the plan would be
    infeasible.  The emergency override switches such a device whatever the
    plan says, so its first start is planned without the loss: 0 steps when
    a start at step 0 keeps the value within the band, else the steps the
    loss of that start reaches."""
    shares = dict(_start_loss_shares(loss_h, dur, 0))
    gain = model.gains.get(device_mode(tc), 0.0)
    value = v_init
    for k in range(len(shares)):
        value += dur[k] * model.drift_rate(value, _ambient_at(ambient, k)) + gain * (dur[k] - shares[k])
        if not tc.bottom_threshold - 1e-9 <= value <= tc.top_threshold + 1e-9:
            return len(shares)
    return 0


def _forced_hold_steps(
    tc: ThresholdConstraints,
    model: ThermalModel,
    v_init: float,
    running: bool,
    hold_h: float,
    dur: list[float],
    ambient: list[float] | None,
) -> int:
    """Steps from 0 on that a device must stay *running* (or off) for the
    *hold_h* hours left of its minimum run (or off) time.

    The value follows the same dynamics as in the model.  The hold ends
    early at the step where the value would pass a threshold: the
    contributor's emergency override switches the device there whatever the
    hold, and forcing the step would make the plan infeasible.
    """
    gain = model.gains.get(device_mode(tc), 0.0) if running else 0.0
    value = v_init
    elapsed = 0.0
    n = 0
    while n < len(dur) and elapsed < hold_h - 1e-6:
        value += dur[n] * (model.drift_rate(value, _ambient_at(ambient, n)) + gain)
        if not tc.bottom_threshold - 1e-9 <= value <= tc.top_threshold + 1e-9:
            break
        elapsed += dur[n]
        n += 1
    return n


def _extract_threshold_intents(
    threshold_devices: list[ThresholdConstraints],
    variables: dict,
    timestamps: list[datetime],
) -> list[ControlIntent]:
    """Convert threshold device solver values into ``ControlIntent`` objects.

    Modes emitted:
    ``"run"``      — optimizer scheduled the device to run this step.
    ``"standby"``  — optimizer scheduled the device to be off this step.
    """
    run = variables.get("run", {})
    val = variables.get("val", {})
    intents: list[ControlIntent] = []
    for tc in threshold_devices:
        d = tc.device_id
        for t, ts in enumerate(timestamps):
            run_val = pulp.value(run.get((d, t))) or 0.0
            is_running = run_val > 0.5
            predicted_value = pulp.value(val.get((d, t)))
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


def _power_charge_cost(
    prob: pulp.LpProblem,
    ctx: PowerChargeContext,
    site_imp: dict[int, pulp.LpAffineExpression],
    starts: list[datetime],
    dur: list[float],
    step_minutes: int,
) -> pulp.LpAffineExpression:
    """Add the power charges to *prob*; return their cost (€).

    The charges apply to the 15-minute average import at the grid
    connection.  With slots of up to 15 minutes (dividing 15) the slots are
    grouped into those intervals exactly, and the running interval includes
    what was already drawn in it (``ctx.interval_import_kwh``).  Longer
    slots (and the outlook's) can only see their own average, which assumes the import is flat
    within the slot (a 15-minute peak inside it is not visible).

    ``power_threshold``  per interval *i*:  ``x[i] ≥ E[i] − threshold × h[i]``,
                         cost ``excess price × x[i]``.
    ``monthly_peak``     per calendar month *m* in the horizon:
                         ``P[m] × h[i] ≥ E[i]`` for its intervals, with
                         ``P[m] ≥ max(this month's peak, minimum)``, cost
                         ``price × (P[m] − its lower bound)``: only raising
                         the peak costs.  A later month in the horizon (the
                         plan of a month's last evening) gets the same lower
                         bound: its first hours are all the plan sees of it,
                         and the rest of the month will most likely reach
                         this month's peak anyway.  Starting it at zero made
                         a plan raise this month's peak to charge the battery
                         and "shave" a peak of the next month's first hours
                         that would be set later in the month regardless.
    Both are linear: no binaries.
    """
    charges = ctx.charges
    exact = step_minutes <= 15 and 15 % step_minutes == 0
    # Interval → (slots, hours, energy already drawn in Wh)
    groups: dict[datetime, tuple[list[int], float, float]] = {}
    for t, start in enumerate(starts):
        if exact and dur[t] <= INTERVAL_H + 1e-9:
            iv = interval_start(start)
            prior = (
                ctx.interval_import_kwh * _WH
                if ctx.interval_start is not None and iv == interval_start(ctx.interval_start)
                else 0.0
            )
            slots, hours, _ = groups.get(iv, ([], INTERVAL_H, prior))
            groups[iv] = ([*slots, t], hours, prior)
        else:
            groups[start] = ([t], dur[t], 0.0)

    terms: list = []
    for n, (iv, (slots, hours, prior)) in enumerate(groups.items()):
        energy = pulp.lpSum(site_imp[t] for t in slots) + prior
        for k, th in enumerate(charges.thresholds):
            excess = pulp.LpVariable(f"power_excess__{k}__{n}", lowBound=0)
            prob += excess >= energy - th.threshold_kw * _WH * hours, f"power_threshold__{k}__{n}"
            terms.append(th.excess_eur_per_kwh / _WH * excess)

    by_month: dict[str, list[tuple[int, list[int], float, float]]] = {}
    for n, (iv, (slots, hours, prior)) in enumerate(groups.items()):
        by_month.setdefault(month_key(iv), []).append((n, slots, hours, prior))
    for k, pk in enumerate(charges.peaks):
        for m, items in enumerate(by_month.values()):
            # This month's peak so far; a later month is assumed to reach it too.
            floor_w = max(ctx.month_peak_kw, pk.minimum_kw) * _WH
            peak = pulp.LpVariable(f"power_peak__{k}__{m}", lowBound=floor_w)
            for n, slots, hours, prior in items:
                prob += (
                    peak * hours >= pulp.lpSum(site_imp[t] for t in slots) + prior,
                    f"power_peak__{k}__{m}__{n}",
                )
            terms.append(pk.eur_per_kw_month / _WH * (peak - floor_w))
    return pulp.lpSum(terms)


def _outlook_slots(
    start: datetime, end: datetime, step: timedelta, outlook_step: timedelta,
) -> list[tuple[datetime, datetime]]:
    """The outlook's slots ``(start, end)`` between *start* and *end*: on the
    clock grid of *outlook_step* (hourly forecasts and prices change there),
    so the first one is shorter when *start* is off that grid.  Every slot is
    a whole number of *step*; what is left of *end* below a step is dropped."""
    out: list[tuple[datetime, datetime]] = []
    end = start + step * int((end - start) / step)
    epoch = datetime(2000, 1, 1, tzinfo=UTC)
    cursor = start
    while cursor < end:
        nxt = epoch + outlook_step * (int((cursor - epoch) / outlook_step) + 1)
        nxt = min(nxt, end)
        out.append((cursor, nxt))
        cursor = nxt
    return out


def _estimated_slots(
    flags: dict[datetime, bool],
    timestamps: list[datetime],
    samples: list[int],
    step: timedelta,
) -> list[bool]:
    """Per slot, whether any plan step it covers has an estimated import
    price (*flags*: per tariff slot start, holding until the next one).
    Empty without flags."""
    if not flags or not any(flags.values()):
        return []
    starts = sorted(flags)
    out: list[bool] = []
    for ts, n in zip(timestamps, samples, strict=True):
        est = False
        for k in range(max(1, n)):
            j = bisect.bisect_right(starts, ts + step * k) - 1
            if j >= 0 and flags[starts[j]]:
                est = True
                break
        out.append(est)
    return out


def _edge_distance(
    edge: list[ForecastPoint],
    base: list[ForecastPoint],
    timestamps: list[datetime],
    samples: list[int],
    step: timedelta,
    sign: int,
) -> list[float]:
    """Per slot, how far the range's *edge* lies from the estimate (*base*,
    the import price), in the direction *sign* (+1: the upper edge above it,
    −1: the lower edge below it), as the mean over the plan steps the slot
    covers.  A step without an edge (a published price, or an estimate
    without a range) counts 0, and so does an edge on the wrong side of the
    estimate.  An edge holds for its tariff slot (an hour at most)."""
    if not edge or not base:
        return [0.0] * len(timestamps)
    pts = sorted(edge, key=lambda p: p.timestamp)
    starts = [p.timestamp for p in pts]
    steps = [ts + step * k for ts, n in zip(timestamps, samples) for k in range(max(1, n))]
    estimate = _interpolate_kw(base, steps)
    out: list[float] = []
    i = 0
    for n in samples:
        total = 0.0
        for _ in range(max(1, n)):
            ts = steps[i]
            j = bisect.bisect_right(starts, ts) - 1
            if j >= 0 and ts - starts[j] < timedelta(hours=1):
                total += max(0.0, sign * (float(pts[j].value) - estimate[i]))
            i += 1
        out.append(total / max(1, n))
    return out


def _interpolate_kw(
    points: list[ForecastPoint],
    timestamps: list[datetime],
    samples: list[int] | None = None,
    step: timedelta | None = None,
) -> list[float]:
    """Map forecast points onto *timestamps* via forward-fill (hold-previous).

    A point's value holds from its timestamp until the next point — the
    natural semantics of hourly forecasts and prices (the 13:00 value applies
    to the whole 13:00–14:00 hour) and the same convention the UI's
    ``/api/forecast`` series uses, so plan bars and forecast lines stay
    aligned.  (Nearest-neighbour shifted everything half a step early:
    12:45 took 13:00's value.)  Before the first point the first value is
    held.  Returns ``0.0`` for every timestamp when *points* is empty.

    *samples* (with *step*): how many steps of *step* each timestamp's slot
    covers; a slot of several takes the mean of their values (the outlook).
    """
    if not points:
        return [0.0] * len(timestamps)
    pts = sorted(points, key=lambda p: p.timestamp)
    out: list[float] = []
    j = 0
    prev = pts[0]

    def at(ts: datetime) -> float:
        nonlocal j, prev
        while j < len(pts) and pts[j].timestamp <= ts:
            prev = pts[j]
            j += 1
        return float(prev.value)

    for i, ts in enumerate(timestamps):  # timestamps are ascending
        n = samples[i] if samples is not None and step is not None else 1
        if n <= 1:
            out.append(at(ts))
        else:
            out.append(sum(at(ts + step * k) for k in range(n)) / n)
    return out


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


def _direction_needs_binary(sc: StorageConstraints, import_price: float, export_price: float) -> bool:
    """A battery's direction stays binary in a step where charging and
    discharging at once could pay (see ``_build_model``, relax_direction)."""
    return sc.no_grid_charge or import_price <= 0.0 or export_price < 0.0


def _binary_vars(
    variables: dict, timestamps: list[datetime],
) -> list[tuple[tuple[str, str, datetime], pulp.LpVariable, pulp.LpVariable | None]]:
    """The model's on/off decisions as ``((kind, device, slot time), variable,
    charge variable)``; the charge variable only for a battery direction
    (it tells a relaxed direction's value)."""
    out: list[tuple[tuple[str, str, datetime], pulp.LpVariable, pulp.LpVariable | None]] = []
    for (b, t), v in variables["u"].items():
        out.append((("u", b, timestamps[t]), v, variables["c"][(b, t)]))
    for kind in ("ev_on", "ev_grid", "run"):
        for (dev, t), v in variables[kind].items():
            if v.cat == pulp.LpInteger:
                out.append(((kind, dev, timestamps[t]), v, None))
    for t, v in variables["zone_dir"].items():
        out.append((("zone_dir", "", timestamps[t]), v, None))
    return out


def _device_key(
    batteries: list[StorageConstraints],
    ev_goals: list[EvChargingGoal] | None,
    threshold_devices: list[ThresholdConstraints] | None,
) -> tuple:
    """What a warm start belongs to: the devices with on/off decisions."""
    return (
        tuple(sorted(sc.device_id for sc in batteries)),
        tuple(sorted(g.asset_id for g in (ev_goals or []) if g.connected)),
        tuple(sorted(tc.device_id for tc in (threshold_devices or []))),
    )


def _solution_values(
    binaries: list[tuple[tuple[str, str, datetime], pulp.LpVariable, pulp.LpVariable | None]],
    variables: dict,
) -> dict[tuple[str, str, datetime], float]:
    """The solved on/off decisions (a relaxed direction: charging or not)."""
    out: dict[tuple[str, str, datetime], float] = {}
    for key, var, charge in binaries:
        if charge is not None and var.cat != pulp.LpInteger:
            out[key] = 1.0 if (charge.varValue or 0.0) > _DIRECTION_EPS_WH else 0.0
        elif var.varValue is not None:
            out[key] = float(round(var.varValue))
    return out


def _charging_and_discharging(variables: dict, relaxed: set[tuple[str, int]]) -> set[tuple[str, int]]:
    """Battery steps with a relaxed direction that charge and discharge."""
    c, d = variables["c"], variables["d"]
    return {
        key for key in relaxed
        if (c[key].varValue or 0.0) > _DIRECTION_EPS_WH and (d[key].varValue or 0.0) > _DIRECTION_EPS_WH
    }


def _solution_start(variables: dict, relaxed: set[tuple[str, int]]) -> dict[str, float]:
    """The solution just found as the start of a repair round: every integer
    variable as solved, a battery direction made binary by the larger of
    charging and discharging."""
    start: dict[str, float] = {}
    c, d = variables["c"], variables["d"]
    for key, v in variables["u"].items():
        if key not in relaxed:
            start[v.name] = 1.0 if (c[key].varValue or 0.0) > (d[key].varValue or 0.0) else 0.0
    for kind in ("ev_on", "ev_grid", "run"):
        for v in variables[kind].values():
            if v.cat == pulp.LpInteger and v.varValue is not None:
                start[v.name] = float(round(v.varValue))
    for v in variables["zone_dir"].values():
        if v.varValue is not None:
            start[v.name] = float(round(v.varValue))
    return start


def _direction_fixings(
    variables: dict, relaxed: set[tuple[str, int]], idle: float | None = None,
) -> dict[pulp.LpVariable, float]:
    """Relaxed battery directions as solved, to fix for the polish: charging
    (1) or discharging (0), the larger one where it does both.  An idle step
    is fixed at *idle*, or left free (None): its direction is the solver's
    arbitrary choice, and the plan's reasons should not depend on it."""
    c, d = variables["c"], variables["d"]
    out: dict[pulp.LpVariable, float] = {}
    for key in relaxed:
        cv, dv = c[key].varValue or 0.0, d[key].varValue or 0.0
        if max(cv, dv) > _DIRECTION_EPS_WH:
            out[variables["u"][key]] = 1.0 if cv > dv else 0.0
        elif idle is not None:
            out[variables["u"][key]] = idle
    return out


def _model_stats(prob: pulp.LpProblem) -> SolveStats:
    """The size of *prob*: variables, binaries and constraints."""
    variables = prob.variables()
    return SolveStats(
        variables=len(variables),
        binaries=sum(1 for v in variables if v.cat == pulp.LpInteger),
        constraints=len(prob.constraints),
    )


def _solve_info(prob: pulp.LpProblem, stats: SolveStats) -> None:
    """The gap HiGHS reached and whether it stopped at its time limit, into
    *stats* (HiGHS only; pulp reports a time-limit stop as Optimal, so
    without this a proven optimum and "best plan found before the limit"
    look the same)."""
    model = getattr(prob, "solverModel", None)
    if model is None or not hasattr(model, "getInfo"):
        return
    try:
        info = model.getInfo()
        stats.hit_time_limit = stats.hit_time_limit or "TimeLimit" in str(model.getModelStatus())
        if stats.binaries:
            stats.gap = round(float(info.mip_gap), 8)
            gap_eur = abs(float(info.objective_function_value) - float(info.mip_dual_bound))
            stats.gap_eur = round(gap_eur, 6) if gap_eur < float("inf") else None
        else:
            stats.gap, stats.gap_eur = 0.0, 0.0
    except Exception:  # noqa: BLE001 — diagnostics only, never fail a solve
        return


def _quality_suffix(stats: SolveStats) -> str:
    """", gap 0.012%, time limit reached" for the solve log."""
    if stats.gap is None:
        return ""
    return f", gap {stats.gap * 100:.3f}%" + (", time limit reached" if stats.hit_time_limit else "")


#: What a kWh short of a target (the next one or a later one), or a kWh a
#: trip needs that the car does not have, costs the plan (€/kWh): above
#: every tariff, so the plan charges for it whenever it can.
_EV_TARGET_MISS_EUR_PER_KWH = 5.0
#: The same for the reserve a car should come home with: below a target's.
_EV_RESERVE_MISS_EUR_PER_KWH = 1.0
#: What a kWh of a minimum charging step that the car does not take (it
#: stops at its limit, see ``ev_stop``) costs beyond the import price: a
#: little, so real charging always comes first.
_EV_STOP_EUR_PER_KWH = 0.01


def _has_journey(goal: EvChargingGoal) -> bool:
    """True when the plan follows *goal*'s car over its journey."""
    return (
        goal.journey is not None and goal.connected and goal.capacity_kwh > 0
        and not goal.pv_only and not goal.overdue and not goal.infeasible
        and bool(goal.journey.trips or goal.journey.targets)
    )


@dataclass
class _JourneySteps:
    home_h: list[float]
    """Hours of each step the car is at home."""
    use_wh: list[float]
    """Battery energy its trips use in each step (Wh)."""
    use_before_deadline: bool
    """True when a trip uses energy before the next deadline."""


def _journey_steps(
    goal: EvChargingGoal, starts: list[datetime], dur: list[float], max_w: float,
) -> _JourneySteps:
    """*goal*'s journey on the plan's steps.

    A trip before the next deadline that leaves too little time at home to
    charge what the target needs is left out (the car is taken to stay): the
    target is a hard constraint, and a habit must not make it unreachable.
    """
    journey = goal.journey
    assert journey is not None
    home = [journey.home_hours(starts[t], dur[t]) for t in range(len(starts))]
    use = [journey.use_kwh(starts[t], dur[t]) * _WH for t in range(len(starts))]
    before = [t for t in range(len(starts)) if starts[t] < goal.phase2_start_time]
    use_before = sum(use[t] for t in before)
    if use_before > 0 or any(home[t] < dur[t] - 1e-9 for t in before):
        can_wh = sum(max_w * min(home[t], dur[t]) for t in before)
        need_wh = goal.phase1_required_kwh * _WH + use_before / max(_ev_efficiency(goal), 0.01)
        if can_wh < need_wh * 1.25:
            for t in before:
                home[t], use[t] = dur[t], 0.0
            use_before = 0.0
    return _JourneySteps(home_h=home, use_wh=use, use_before_deadline=use_before > 0)


def _mandatory_battery_wh(goal: EvChargingGoal) -> float:
    """Battery energy (Wh) the mandatory phase of *goal* charges: the SoC span
    its ``phase2_required_kwh`` was computed for.  Normally that is the part
    above the car's charge limit; when the phases were merged (late start,
    instant charging: no phase 1 left), it is everything from the current
    SoC up to the target."""
    if goal.phase1_required_kwh > 0.01:
        start = max(goal.charge_limit_soc_pct, goal.current_soc_pct)
    else:
        start = goal.current_soc_pct
    return max(0.0, goal.target_soc_pct - start) / 100.0 * goal.capacity_kwh * _WH


def _ev_efficiency(goal: EvChargingGoal) -> float:
    """Battery energy per wall energy while *goal*'s car charges up to its
    charge limit: what the next target's energy is computed with, so the
    car's SoC over the plan agrees with it."""
    cap = goal.capacity_kwh
    upto = min(goal.target_soc_pct, goal.charge_limit_soc_pct)
    if goal.phase1_required_kwh > 0.01 and upto > goal.current_soc_pct:
        return (upto - goal.current_soc_pct) / 100.0 * cap / goal.phase1_required_kwh
    limit = goal.journey.charge_limit_soc_pct if goal.journey is not None else goal.charge_limit_soc_pct
    wall = compute_wall_kwh(0.0, limit, cap, goal.charge_curve)
    return limit / 100.0 * cap / wall if wall > 0 else 1.0


def _step_ending_by(starts: list[datetime], dur: list[float], when: datetime) -> int | None:
    """The last step that ends at or before *when* (None: none does)."""
    found = None
    for t, start in enumerate(starts):
        if start + timedelta(hours=dur[t]) <= when + timedelta(seconds=1):
            found = t
        else:
            break
    return found


def _step_containing(starts: list[datetime], dur: list[float], when: datetime) -> int | None:
    """The step *when* falls in (None: outside the plan)."""
    for t, start in enumerate(starts):
        if start < when <= start + timedelta(hours=dur[t]):
            return t
    return None


def _mandatory_overlap_h(goal: EvChargingGoal, slot_start: datetime, slot_h: float) -> float:
    """Hours of slot [slot_start, slot_start + step) inside the goal's forced
    window [phase2_start_time, target_by). 0.0 when they don't overlap."""
    slot_end = slot_start + timedelta(hours=slot_h)
    lo = max(goal.phase2_start_time, slot_start)
    hi = min(goal.target_by, slot_end)
    return max(0.0, (hi - lo).total_seconds() / 3600.0)


@dataclass(frozen=True)
class _TopOff:
    """A block of charging at a fixed power the plan does not decide on: the
    next target's mandatory top-off (``phase2_*``), or the top-off above the
    charge limit of a later target of the journey (``later``)."""

    start: datetime
    end: datetime
    power_kw: float
    battery_wh: float
    hours: float
    later: EvTopOff | None = None

    def overlap_h(self, slot_start: datetime, slot_h: float) -> float:
        lo = max(self.start, slot_start)
        hi = min(self.end, slot_start + timedelta(hours=slot_h))
        return max(0.0, (hi - lo).total_seconds() / 3600.0)

    def battery_wh_in(self, slot_start: datetime, slot_h: float) -> float:
        """Battery energy (Wh) the block adds in the slot."""
        if self.hours <= 1e-6:
            return 0.0
        return self.battery_wh * self.overlap_h(slot_start, slot_h) / self.hours


def _topoffs(goal: EvChargingGoal) -> list[_TopOff]:
    """*goal*'s fixed top-off blocks: its own (the next target's) and, for a
    car followed over its journey, the one of each later target above the
    charge limit (``assets/ev.later_topoffs``)."""
    out: list[_TopOff] = []
    if goal.connected and goal.phase2_required_kwh > 0.01:
        out.append(_TopOff(
            start=goal.phase2_start_time, end=goal.target_by, power_kw=goal.phase2_power_kw,
            battery_wh=_mandatory_battery_wh(goal), hours=goal.phase2_duration_h,
        ))
    if _has_journey(goal):
        out += [
            _TopOff(start=b.start, end=b.end, power_kw=b.power_kw,
                    battery_wh=b.battery_kwh * _WH, hours=b.hours, later=b)
            for b in later_topoffs(goal)
        ]
    return out


def _topoff_kwh(blocks: list[_TopOff], slot_start: datetime, slot_h: float) -> float:
    """Wall energy (kWh) the fixed blocks draw in the slot."""
    return sum(b.power_kw * b.overlap_h(slot_start, slot_h) for b in blocks)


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
