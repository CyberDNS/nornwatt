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
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import pulp

from ...assets.ev import EvChargingGoal
from ...core.learning.thermal_model import ThermalModel, device_mode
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
from ...core.money_scale import money_scale
from ...core.optimizer import OptimizationContext
from ...core.tariff import direction_of, feed_in_schedule
from .constants import (
    _DEFAULT_PRICE_EUR_KWH,
    _GAP_ABS_EUR,
    _MAX_REPAIR_ROUNDS,
    _RETRY_MIN_S,
    _WH,
)
from .ev_terms import (
    _ev_efficiency,
    _topoff_kwh,
    _topoffs,
    _with_mandatory_load,
    _without_car_goals,
)
from .explain import ExplainInputs, explain, solve_duals
from .extract import _extract_ev_intents, _extract_intents, _extract_threshold_intents
from .model import ModelBuilder
from .slots import (
    _edge_distance,
    _estimated_slots,
    _interpolate_kw,
    _outlook_slots,
)
from .solve import (
    _binary_vars,
    _charging_and_discharging,
    _device_key,
    _direction_fixings,
    _model_stats,
    _quality_suffix,
    _refine_starts,
    _relaxed_car_start,
    _solution_start,
    _solution_values,
    _solve_info,
    _WarmHiGHS,
)
from .threshold_terms import ShownPath, _simulate_values, planning_model

_log = logging.getLogger(__name__)


@dataclass
class _PlanInputs:
    """What ``_prepare`` hands to the model and to the plan (see ``optimize``)."""

    ambient_series: Any
    base_net_load: Any
    batteries: Any
    consumption_kw: Any
    dur_h: Any
    ev_goals: Any
    export_prices: Any
    fine_end: Any
    horizon_h: Any
    initial_energy: Any
    initial_threshold_hold: Any
    initial_threshold_running: Any
    initial_threshold_values: Any
    n_fine: Any
    n_steps: Any
    net_load: Any
    price_caution: Any
    prices: Any
    pv_kw: Any
    samples: Any
    secondary_kw: Any
    secondary_load: Any
    secondary_prices: Any
    slot_starts: Any
    solver_terminal_value: Any
    step_h: Any
    step_td: Any
    terminal_split: Any
    terminal_value_basis: Any
    thermal_models: Any
    """Per threshold device: the model the plan uses (``planning_model``)."""
    learned_models: Any
    """Per threshold device: the learned (or configured) model, for the
    value the plan shows (``_shown_threshold_values``)."""
    threshold_devices: Any
    timestamps: Any
    money_scale: float = 1.0
    """Factor on the euro-calibrated amounts (``core/money_scale``): 1.0 for
    the euro."""


@dataclass
class _Solved:
    """A solved model: the variables with their values and how the solve went."""

    duals: Any
    ev_goals: Any
    stats: Any
    variables: Any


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
        inputs = await self._prepare(context)
        if isinstance(inputs, EnergyPlan):
            return inputs
        solved = await self._solve(context, inputs)
        if isinstance(solved, EnergyPlan):
            return solved
        return self._to_plan(context, inputs, solved)

    async def _prepare(self, context: OptimizationContext) -> _PlanInputs | EnergyPlan:
        """What the model is built from: slots, prices, loads, devices and their start values.

        Returns a plan directly when there is nothing to optimise."""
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
        export_prices = await self._resolve_export_prices(context, timestamps, samples, span)
        secondary_prices = [series(sl.prices) for sl in context.secondary_loads]
        # Money scale (core/money_scale): from the import prices of the plan;
        # without any, the default price takes the magnitude of the other
        # prices there are (feed-in, separately billed loads).
        fallback_scale = money_scale(
            export_prices[:n_fine] + [p for sp in secondary_prices for p in sp[:n_fine]])
        prices = await self._resolve_prices(
            context, timestamps, samples, span, default=_DEFAULT_PRICE_EUR_KWH * fallback_scale)
        scale = money_scale(prices[:n_fine])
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
        if scale != 1.0:
            # The default minimum gain of a trade (DEFAULT_TRADE_MARGIN_EUR_PER_KWH)
            # is in euros too; a margin the user set is in the currency already.
            batteries = [
                sc.model_copy(update={"trade_margin_eur_per_kwh": scale * sc.planning_margin_per_kwh})
                if sc.trade_margin_eur_per_kwh is None and sc.planning_margin_per_kwh > 0 else sc
                for sc in batteries
            ]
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
        learned_models = {
            tc.device_id: context.thermal_models.get(tc.device_id) or ThermalModel.from_constraints(tc)
            for tc in threshold_devices
        }
        # The plan uses a simple model unless a device asks for the detailed
        # one (``ThresholdConstraints.plan_model``); the savings and the value
        # the plan shows keep the learned model.
        thermal_models = {
            tc.device_id: planning_model(tc, learned_models[tc.device_id])
            for tc in threshold_devices
        }
        ambient_series = {
            device_id: series(points)
            for device_id, points in context.ambient_forecasts.items()
            if points
        }
        return _PlanInputs(
            ambient_series=ambient_series, base_net_load=base_net_load, batteries=batteries, consumption_kw=consumption_kw,
            dur_h=dur_h, ev_goals=ev_goals, export_prices=export_prices, fine_end=fine_end,
            horizon_h=horizon_h, initial_energy=initial_energy, initial_threshold_hold=initial_threshold_hold, initial_threshold_running=initial_threshold_running,
            initial_threshold_values=initial_threshold_values, n_fine=n_fine, n_steps=n_steps, net_load=net_load,
            price_caution=price_caution, prices=prices, pv_kw=pv_kw, samples=samples,
            secondary_kw=secondary_kw, secondary_load=secondary_load, secondary_prices=secondary_prices, slot_starts=slot_starts,
            solver_terminal_value=solver_terminal_value, step_h=step_h, step_td=step_td, terminal_split=terminal_split,
            terminal_value_basis=terminal_value_basis, thermal_models=thermal_models, threshold_devices=threshold_devices, timestamps=timestamps,
            learned_models=learned_models, money_scale=scale,
        )

    async def _solve(self, context: OptimizationContext, inputs: _PlanInputs) -> _Solved | EnergyPlan:
        """Build the model and solve it: direction repair, start refinement and polish.

        Returns a plan directly when no solution is found."""
        ambient_series, base_net_load, batteries, dur_h = inputs.ambient_series, inputs.base_net_load, inputs.batteries, inputs.dur_h
        ev_goals, export_prices, initial_energy, initial_threshold_hold = inputs.ev_goals, inputs.export_prices, inputs.initial_energy, inputs.initial_threshold_hold
        initial_threshold_running, initial_threshold_values, n_fine, n_steps = inputs.initial_threshold_running, inputs.initial_threshold_values, inputs.n_fine, inputs.n_steps
        net_load, price_caution, prices, secondary_load = inputs.net_load, inputs.price_caution, inputs.prices, inputs.secondary_load
        secondary_prices, slot_starts, solver_terminal_value, step_h = inputs.secondary_prices, inputs.slot_starts, inputs.solver_terminal_value, inputs.step_h
        terminal_split, thermal_models, threshold_devices, timestamps = inputs.terminal_split, inputs.thermal_models, inputs.threshold_devices, inputs.timestamps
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
                money_scale=inputs.money_scale,
            )
            stats = _model_stats(prob)
            stats.steps = n_steps
            stats.build_s = round(time.monotonic() - t_build, 3)
            binaries = _binary_vars(variables, timestamps)
            devices = _device_key(batteries, ev_goals, threshold_devices)
            start = self._warm_values(binaries, devices) if self._warm_start else {}
            status = await run(prob, variables, stats, start, ev_goals)
            return prob, variables, status, stats, binaries, devices, variables["u_relaxed"]

        # The gap is relative to the cost of the whole span: with an outlook
        # the same share would leave more of the horizon's cost undecided.
        gap_scale = sum(dur_h[:n_fine]) / sum(dur_h)

        async def run(
            prob: pulp.LpProblem, variables: dict, stats: SolveStats, start: dict[str, float],
            ev_goals: list[EvChargingGoal], time_limit: float | None = None,
        ) -> int:
            """Solve *prob* (built for *ev_goals*) from *start*, with the
            configured time limit or *time_limit*; the figures into *stats*."""
            relaxed: set[tuple[str, int]] = variables["u_relaxed"]
            status = pulp.LpStatusNotSolved
            t0 = time.monotonic()
            # A battery charging and discharging in the same step (only possible
            # where its direction is relaxed, see _build_model) is repaired by
            # making those steps binary again and solving once more; the second
            # repair makes every step binary (the exact model).
            for repair in range(_MAX_REPAIR_ROUNDS + 1):
                # A repair round of a solve with its own limit gets what is left of it.
                left = None if time_limit is None else max(time_limit - (time.monotonic() - t0), _RETRY_MIN_S)
                solver = self._get_solver(
                    gap_scale, start=start, money_scale=inputs.money_scale, time_limit=left)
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
            return status

        def solved(status: int) -> bool:
            return pulp.LpStatus[status] in ("Optimal", "Feasible")

        prob, variables, status, stats, binaries, devices, relaxed = await solve(ev_goals, net_load)
        # Solving time of the solves before the one the plan comes from.
        earlier_s = 0.0
        # A solve that stopped at its time limit before it found any plan
        # says nothing about the cars' goals: try once more with all of
        # them, from a start built for them (the model with the cars' on/off
        # decisions relaxed finds one far sooner).  The retry gets the time
        # limit once more, so the plan takes at most about twice as long.
        no_plan_by_time_limit = not solved(status) and stats.hit_time_limit
        retried, retry_found_plan = False, None
        has_car_decisions = any(v.cat == pulp.LpInteger for v in variables["ev_on"].values())
        if no_plan_by_time_limit and stats.time_limit_s is not None and has_car_decisions:
            retried, retry_found_plan = True, False
            _log.warning(
                "MilpHigsOptimizer: no plan found within the time limit of %.1fs — solving "
                "again from a start that keeps every car's goal", stats.time_limit_s)
            t_retry = time.monotonic()
            solver = self._get_solver(gap_scale, money_scale=inputs.money_scale)
            limit = solver.timeLimit if solver.timeLimit is not None else stats.time_limit_s
            start = await asyncio.to_thread(_relaxed_car_start, prob, variables, solver)
            earlier_s += time.monotonic() - t_retry
            if start is not None:
                earlier_s += stats.solve_s
                stats = stats.model_copy(update={
                    "hit_time_limit": False, "gap": None, "gap_eur": None, "warm_start": None,
                    "repair_rounds": 0,
                })
                left = max(limit - (time.monotonic() - t_retry), _RETRY_MIN_S)
                status = await run(prob, variables, stats, start, ev_goals, time_limit=left)
                retry_found_plan = solved(status)
                if retry_found_plan:
                    _log.warning("MilpHigsOptimizer: the retry found a plan with every car's goal")
                else:
                    earlier_s += stats.solve_s
                    stats.solve_s = 0.0
        dropped: list[str] = []
        if not solved(status):
            # No plan at all freezes every device: a car whose goal cannot
            # be planned must not take the batteries and the rest with it.
            # Planning again without one car's goal at a time (then without
            # all of them) finds the car; a model that stays infeasible
            # without any car goal fails as before.
            for ids, goals in _without_car_goals(ev_goals):
                _log.warning(
                    "MilpHigsOptimizer: solver returned %r%s — planning again without the "
                    "charging goal of %s", pulp.LpStatus[status],
                    " (time limit)" if no_plan_by_time_limit else "", ", ".join(ids))
                earlier_s += stats.solve_s
                stats.solve_s = 0.0
                retry = await solve(goals, _with_mandatory_load(base_net_load, goals, slot_starts, dur_h))
                if not solved(retry[2]):
                    stats = retry[3]
                    continue
                prob, variables, status, stats, binaries, devices, relaxed = retry
                ev_goals, dropped = goals, list(ids)
                _log.warning(
                    "MilpHigsOptimizer: planned without the charging goal of %s",
                    ", ".join(ids))
                break
        stats.solve_s = round(stats.solve_s + earlier_s, 3)
        stats.dropped_car_goals = dropped
        stats.dropped_car_goal_reasons = {
            car: "time_limit" if no_plan_by_time_limit else "infeasible" for car in dropped
        }
        stats.no_plan_by_time_limit = no_plan_by_time_limit
        stats.retried, stats.retry_found_plan = retried, retry_found_plan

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
            await asyncio.to_thread(_refine_starts, prob, variables, inputs.money_scale)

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
        return _Solved(
            duals=duals, ev_goals=ev_goals, stats=stats, variables=variables,
        )

    def _to_plan(self, context: OptimizationContext, inputs: _PlanInputs, solved: _Solved) -> EnergyPlan:
        """The solution as an ``EnergyPlan``: intents, flows per slot, economics and the explanation."""
        batteries, consumption_kw, duals, dur_h = inputs.batteries, inputs.consumption_kw, solved.duals, inputs.dur_h
        ev_goals, export_prices, fine_end, horizon_h = solved.ev_goals, inputs.export_prices, inputs.fine_end, inputs.horizon_h
        n_fine, n_steps, price_caution, prices = inputs.n_fine, inputs.n_steps, inputs.price_caution, inputs.prices
        pv_kw, samples, secondary_kw, secondary_prices = inputs.pv_kw, inputs.samples, inputs.secondary_kw, inputs.secondary_prices
        slot_starts, stats, step_h, step_td = inputs.slot_starts, solved.stats, inputs.step_h, inputs.step_td
        terminal_value_basis, thermal_models, threshold_devices, timestamps = inputs.terminal_value_basis, inputs.thermal_models, inputs.threshold_devices, inputs.timestamps
        variables = solved.variables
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
        shown_values = self._shown_threshold_values(inputs, variables)
        threshold_intents = _extract_threshold_intents(
            threshold_devices, variables, timestamps, shown_values)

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

        # Slot economics for the savings accounting (core/savings/): the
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
                threshold_values=shown_values,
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


    @staticmethod
    def _shown_threshold_values(inputs: _PlanInputs, variables: dict) -> dict[str, ShownPath]:
        """Per threshold device planned with a model other than its learned
        one: the value the learned model predicts for the planned on/off
        steps as the control loop executes them, switching the device at a
        threshold.  The plan shows this value (timeline, reasons), the same
        model the savings use; the solver's own value stays internal.  A
        device planned with its learned model shows the solver's value."""
        out: dict[str, ShownPath] = {}
        run = variables.get("run", {})
        for tc in inputs.threshold_devices:
            d = tc.device_id
            learned = inputs.learned_models[d]
            if inputs.thermal_models[d] is learned:
                continue
            runs = [(pulp.value(run.get((d, t))) or 0.0) > 0.5 for t in range(len(inputs.timestamps))]
            out[d] = _simulate_values(
                tc, learned, inputs.initial_threshold_values[d],
                bool(inputs.initial_threshold_running.get(d)), runs, inputs.dur_h,
                inputs.ambient_series.get(d), inputs.initial_threshold_hold.get(d, 0.0),
            )
        return out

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

    def _build_model(self, *args: Any, **kwargs: Any) -> tuple[pulp.LpProblem, dict]:
        """Construct the PuLP problem and return (problem, variables dict).

        The model itself is ``model.ModelBuilder``, which documents the parameters."""
        return ModelBuilder(self._step_min, *args, **kwargs).build()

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
        default: float = _DEFAULT_PRICE_EUR_KWH,
    ) -> list[float]:
        """Return a price (€/kWh) for every timestamp.

        Priority:
        1. ``ForecastQuantity.PRICE`` forecast points in the context.
        2. First purchase tariff in ``context.tariffs`` via ``price_schedule``.
        3. *default* (``_DEFAULT_PRICE_EUR_KWH`` times the money scale).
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
            "MilpHigsOptimizer: no price data available — using default %.2f per kWh",
            default,
        )
        return [default] * len(timestamps)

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

    @property
    def step_minutes(self) -> int:
        """Length of a plan step."""
        return self._step_min

    @property
    def outlook_step_minutes(self) -> int:
        """Length of a step of the outlook after the horizon."""
        return self._outlook_step_min

    @property
    def precision(self) -> float:
        """The configured precision, 0 (fast) to 1 (exact)."""
        return self._precision

    def _get_solver(
        self, gap_scale: float = 1.0, start: dict[str, float] | None = None, money_scale: float = 1.0,
        time_limit: float | None = None,
    ) -> pulp.LpSolver:
        """Return the HiGHS solver; fall back to CBC if unavailable.

        Both the MIP gap and the time limit follow ``precision`` (see class
        docstring). The time limit is the safety net: pulp maps a HiGHS
        time-limit stop to LpStatusOptimal with the best incumbent, so the
        plan degrades to "best found in N seconds" instead of going empty.
        The limit is only omitted at precision 1.0 (legacy exact mode).
        Below 1.0 the absolute gap is at least ``gap_abs_eur`` (default
        ``_GAP_ABS_EUR``) times *money_scale* (``core/money_scale``).
        *start*: values of integer variables by name (warm start,
        ``_WarmHiGHS``).  *time_limit*: instead of the configured one (s).
        """
        p = self._precision
        gap = 10.0 ** -(2.0 + 7.0 * p) * gap_scale
        if time_limit is None:
            time_limit = None if p >= 1.0 else 5.0 + 55.0 * p
        gap_abs = gap
        if p < 1.0:
            gap_abs = max(gap, money_scale * self._gap_abs_eur)
        if "HiGHS" in pulp.listSolvers(onlyAvailable=True):
            return _WarmHiGHS(msg=False, gapAbs=gap_abs, gapRel=gap, timeLimit=time_limit, start=start)
        _log.warning("MilpHigsOptimizer: HiGHS not available — falling back to CBC")
        # No timeLimit for CBC: pulp maps its time-limit stop to "Not Solved",
        # which the caller would turn into an empty plan.
        return pulp.PULP_CBC_CMD(msg=False, gapRel=gap)


