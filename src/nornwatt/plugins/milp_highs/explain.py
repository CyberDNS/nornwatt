"""Why the plan does what it does: shadow prices and reasons per slot.

After the MILP is solved, its binaries (charge/discharge direction, EV and
threshold on/off, …) are fixed to their solved values and the remaining LP
is solved once more.  An LP has dual values (shadow prices), a MILP has
not; with the binaries fixed they describe the solved plan:

``grid_balance__t``   dual μ_t: what one more kWh of demand in slot *t*
                      costs (€/kWh) — the import price while the site
                      imports, the feed-in price while it exports, more
                      than the import price when a grid limit or power
                      charge binds.
``soc__b__t``         dual −V_t: what one more kWh stored in battery *b* at
                      the end of slot *t* is worth (€/kWh).

Battery economics follow directly: charging one AC kWh costs μ_t (plus wear)
and stores η_c kWh worth V_t; discharging one AC kWh saves μ_t and uses
1/η_d kWh worth V_t.  So the plan charges when η_c·(V_t − wear) ≥ μ_t,
discharges when μ_t ≥ V_t/η_d and otherwise holds.  The reasons below are
templates over these numbers, the solved flows and the constraints that
bind ("limited by").  The primal solution of the MILP is left untouched:
the re-solve only reads duals, then every variable gets its MILP value back.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pulp

from ...assets.ev import EvChargingGoal, EvJourney, EvTopOff
from ...core.models import StorageConstraints, ThresholdConstraints
from ...core.reason_time import time_marker

_log = logging.getLogger(__name__)

_WH = 1000.0
# Energy below this (Wh per slot) counts as "nothing".
_EPS_WH = 1.0
# A dual below this (€/Wh) is zero: the constraint does not bind.
_EPS_DUAL = 1e-9
# Time limit of the LP re-solve (s).  It is an LP of the size of the MILP's
# relaxation, solved in well under a second on a full 48 h horizon.
_LP_TIME_LIMIT_S = 10.0

#: Readable names of the binding-constraint codes.
CONSTRAINT_LABELS: dict[str, str] = {
    "min_soc": "minimum state of charge",
    "max_soc": "maximum state of charge",
    "max_charge_power": "maximum charge power",
    "max_discharge_power": "maximum discharge power",
    "no_grid_charge": "charging from PV only",
    "house_load": "house load (feed-in pays too little)",
    "conversion_loss": "inverter loss at low power",
    "trade_margin": "minimum gain for a battery trade",
    "price_caution": "caution with estimated prices",
    "grid_limit": "grid connection limit",
    "power_charge": "power charge",
    "ev_deadline": "charge deadline",
    "ev_mandatory": "instant charging before the deadline",
    "pv_surplus": "PV surplus",
    "threshold_top": "upper threshold",
    "threshold_bottom": "lower threshold",
    "min_runtime": "minimum run time",
    "min_offtime": "minimum off time",
    "start_loss": "start-up loss",
}


@dataclass
class SlotReason:
    """Explanation of one device's plan in one slot."""

    reason: str
    binding: list[str] = field(default_factory=list)
    energy_value: float | None = None
    """Battery only: €/kWh of one more kWh stored at the end of the slot."""


@dataclass
class PlanExplanation:
    """Everything ``explain`` found; empty when the duals are unavailable."""

    marginal: list[float | None] = field(default_factory=list)
    """Per slot: μ_t, cost of one more kWh of demand (€/kWh)."""
    reasons: dict[tuple[str, int], SlotReason] = field(default_factory=dict)
    """Per (device_id, slot)."""


# ──────────────────────────────────────────────────────────────────────────
# Dual values
# ──────────────────────────────────────────────────────────────────────────


def solve_duals(
    prob: pulp.LpProblem,
    keep_values: bool = False,
    fix: dict[pulp.LpVariable, float] | None = None,
) -> dict[str, float] | None:
    """Duals of *prob* (already solved as a MILP) with its integers fixed.

    Returns ``{constraint name: dual}`` (objective units per unit of
    right-hand side), or None when HiGHS is missing or the LP fails.
    Categories and bounds are restored.  *fix*: further variables to fix
    (at the given values), e.g. on/off decisions modelled as continuous.

    *keep_values*: keep the LP's values (the optimizer's polish: the plan
    with its on/off decisions as solved, everything else optimal).  Without
    it, or when the LP fails, every variable keeps its MILP value.
    """
    if "HiGHS" not in pulp.listSolvers(onlyAvailable=True):
        return None
    variables = prob.variables()
    values = {v.name: v.varValue for v in variables}
    fixed = [(v, v.cat, v.lowBound, v.upBound) for v in variables if v.cat == pulp.LpInteger]
    extra = [(v, v.cat, v.lowBound, v.upBound) for v in (fix or {}) if v.cat != pulp.LpInteger]
    keep = False
    try:
        for v, _, _, _ in fixed:
            val = float(round(v.varValue or 0.0))
            v.cat = pulp.LpContinuous
            v.lowBound = val
            v.upBound = val
        for v, _, _, _ in extra:
            v.lowBound = v.upBound = float((fix or {})[v])
        status = prob.solve(pulp.HiGHS(msg=False, timeLimit=_LP_TIME_LIMIT_S))
        if pulp.LpStatus[status] != "Optimal":
            _log.debug("explain: LP re-solve returned %s", pulp.LpStatus[status])
            return None
        keep = keep_values
        return {name: (c.pi or 0.0) for name, c in prob.constraints.items()}
    except Exception:  # noqa: BLE001 — explanations are optional, never fail a plan
        _log.warning("explain: LP re-solve for the plan reasons failed", exc_info=True)
        return None
    finally:
        for v, cat, lo, hi in (*fixed, *extra):
            v.cat, v.lowBound, v.upBound = cat, lo, hi
        if not keep:
            for v in variables:
                v.varValue = values[v.name]


# ──────────────────────────────────────────────────────────────────────────
# Formatting
# ──────────────────────────────────────────────────────────────────────────


def _eur(v: float) -> str:
    return f"-€{-v:.2f}" if v < -0.005 else f"€{abs(v):.2f}"


def _kw(v: float) -> str:
    return f"{v:.1f} kW" if v >= 1 else f"{v * 1000:.0f} W"


def _when(ts: datetime) -> str:
    """The moment *ts*, named when the reason is read (``core.reason_time``):
    "17:00", "tomorrow 17:00" or "Thu 17:00" as the reader sees it."""
    return time_marker(ts)


def _price(v: float, estimated: bool) -> str:
    """"€0.35/kWh", or "estimated €0.35/kWh" when the price is not published."""
    return f"estimated {_eur(v)}/kWh" if estimated else f"{_eur(v)}/kWh"


def _limited(binding: list[str], details: dict[str, str]) -> str:
    """" Limited by: …." for the binding constraints worth naming."""
    parts = [details.get(b, CONSTRAINT_LABELS.get(b, b)) for b in binding]
    return f" Limited by: {', '.join(parts)}." if parts else ""


# ──────────────────────────────────────────────────────────────────────────
# Reasons
# ──────────────────────────────────────────────────────────────────────────


@dataclass
class ExplainInputs:
    """The solved model and the inputs it was built from (see optimizer)."""

    variables: dict
    batteries: list[StorageConstraints]
    ev_goals: list[EvChargingGoal]
    threshold_devices: list[ThresholdConstraints]
    timestamps: list[datetime]
    slot_starts: list[datetime]
    dur_h: list[float]
    prices: list[float]
    export_prices: list[float]
    terminal_value: dict[str, float]
    mandatory_overlap_h: dict[tuple[str, int], float]
    """Per (ev device_id, slot): hours of the forced phase-2 window."""
    later_topoffs: dict[str, list[EvTopOff]] = field(default_factory=dict)
    """Per ev device_id: the top-offs of its later targets (``assets/ev.later_topoffs``)."""
    price_up: list[float] | None = None
    """Per slot: what a battery's grid charging was counted above the import
    price (the caution with an estimated price, €/kWh); None = no caution."""
    price_down: list[float] | None = None
    """Per slot: what grid-bought energy used there was counted below it."""
    start_loss_h: dict[str, float] = field(default_factory=dict)
    """Per threshold device: running time (h) a start loses (0 = none)."""
    price_estimated: list[bool] | None = None
    """Per slot: whether its import price is an estimate (not published yet);
    a price a reason quotes from such a slot says "estimated".  None = all
    published."""

    def estimated(self, t: int) -> bool:
        return bool(self.price_estimated) and self.price_estimated[t]  # type: ignore[index]


def explain(duals: dict[str, float], inp: ExplainInputs) -> PlanExplanation:
    """Reasons for every battery slot, EV charging slot and threshold slot."""
    out = PlanExplanation()
    n = len(inp.timestamps)
    v = inp.variables

    def val(var) -> float:
        return (pulp.value(var) or 0.0) if var is not None else 0.0

    def dual(name: str) -> float | None:
        d = duals.get(name)
        return None if d is None else d * _WH   # €/Wh → €/kWh

    marginal = [dual(f"grid_balance__{t}") for t in range(n)]
    out.marginal = [None if m is None else round(m, 4) for m in marginal]

    imports = [val(v["g_imp"][t]) + sum(val(s) for (_, tt), s in v["s_imp"].items() if tt == t)
               for t in range(n)]
    # Bought on the default tariff, the one a battery charging from the grid
    # pays.  A separately billed load (heat pump) importing on its own tariff
    # while the household runs on PV is not the battery charging from the grid.
    zone_imports = [val(v["g_imp"][t]) for t in range(n)]
    exports = [val(v["g_exp"][t]) for t in range(n)]

    def site_binding(t: int) -> list[str]:
        """Grid-side constraints binding in slot *t*."""
        out: list[str] = []
        if abs(duals.get(f"grid_limit__{t}", 0.0)) > _EPS_DUAL:
            out.append("grid_limit")
        elif (
            marginal[t] is not None and imports[t] > _EPS_WH
            and marginal[t] > inp.prices[t] + 0.005
        ):
            out.append("power_charge")
        return out

    for sc in inp.batteries:
        _explain_battery(sc, inp, duals, marginal, imports, zone_imports, exports, site_binding, out)
    for goal in inp.ev_goals:
        if goal.connected:
            _explain_ev(goal, inp, duals, marginal, site_binding, out)
    for tc in inp.threshold_devices:
        _explain_threshold(tc, inp, marginal, out)
    return out


def _explain_battery(sc, inp: ExplainInputs, duals, marginal, imports, zone_imports, exports,
                     site_binding, out: PlanExplanation) -> None:
    b = sc.device_id
    v = inp.variables
    n = len(inp.timestamps)
    eta_c, eta_d = sc.charge_efficiency, sc.discharge_efficiency
    wear = sc.degradation_cost_per_kwh
    e_min = sc.capacity_kwh * sc.min_soc_pct / 100.0 * _WH
    e_max = sc.capacity_kwh * sc.max_soc_pct / 100.0 * _WH

    c = [pulp.value(v["c"][(b, t)]) or 0.0 for t in range(n)]
    d = [pulp.value(v["d"][(b, t)]) or 0.0 for t in range(n)]
    e = [pulp.value(v["e"][(b, t)]) or 0.0 for t in range(n)]
    value = [duals.get(f"soc__{b}__{t}") for t in range(n)]
    value = [None if x is None else -x * _WH for x in value]
    if any(x is None for x in value):
        return

    # Share kept / extra taken for the fixed loss while converting, per step
    # (see the optimizer's SoC dynamics).
    conv = v.get("conversion", {})

    def use_value(s: int) -> float:
        """€/kWh one discharged AC kWh is worth in slot *s*."""
        return inp.export_prices[s] if exports[s] > _EPS_WH else inp.prices[s]

    up = inp.price_up or [0.0] * n
    down = inp.price_down or [0.0] * n

    def next_use(t: int, bought: bool = False) -> tuple[str, float]:
        """Where energy stored in slot *t* goes: ("from 18:00 (€0.41/kWh)",
        €/kWh per AC kWh discharged) — the next discharge block, its prices
        weighted by the energy discharged — or, when nothing is discharged
        any more, the battery's own standby consumption (when it drains the
        battery to its minimum before the plan ends: below it the grid would
        have to supply it) or the end of the plan."""
        s = next((s for s in range(t + 1, n) if d[s] > _EPS_WH), None)
        if s is None:
            if sc.self_consumption_w > 0:
                low = next((k for k in range(t + 1, n) if e[k] <= e_min + _EPS_WH), None)
                if low is not None:
                    empty_at = inp.slot_starts[low] + timedelta(hours=inp.dur_h[low])
                    where = (
                        "by its own standby consumption, which drains it to its minimum "
                        f"by {_when(empty_at)}"
                    )
                    return where, inp.prices[low] / eta_d
            tv = inp.terminal_value.get(b, 0.0)
            # No "(valued …)" here: what one more kWh is worth is the
            # stored-energy value the reasons quote (the end value is not
            # it, e.g. above the next day's PV refill).
            return "beyond the end of the plan", tv * eta_d
        block = [s]
        while block[-1] + 1 < n and d[block[-1] + 1] > _EPS_WH:
            block.append(block[-1] + 1)
        price = sum(use_value(k) * d[k] for k in block) / sum(d[k] for k in block)
        # Estimated when any step of the block is: its price is a mean over them.
        est = any(inp.estimated(k) for k in block if exports[k] <= _EPS_WH)
        when = _when(inp.slot_starts[s])
        # Energy bought from the grid is counted at the lower edge where the
        # price it replaces is an estimate.
        counted = price - sum(down[k] * d[k] for k in block) / sum(d[k] for k in block)
        if bought and price - counted > 0.005:
            where = (f"from {when} (estimated {_eur(price)}/kWh, counted at {_eur(counted)}/kWh, "
                     "the lower edge of its range)")
            return where, counted
        return f"from {when} ({_price(price, est)})", price

    def next_charge(t: int) -> str:
        s = next((s for s in range(t + 1, n) if c[s] > _EPS_WH), None)
        return "" if s is None else f", next charging at {_when(inp.slot_starts[s])}"

    # The highest price the site pays for grid energy after each slot: what
    # a kWh stored there could save at best (for the planning margin's reason).
    # Also as counted by the caution with estimated prices (the lower edge
    # where the price is an estimate).
    best_later: list[float | None] = [None] * n
    best_later_counted: list[float | None] = [None] * n
    for t in range(n - 2, -1, -1):
        bought = imports[t + 1] > _EPS_WH
        for best, here in ((best_later, inp.prices[t + 1]),
                           (best_later_counted, inp.prices[t + 1] - down[t + 1])):
            later = best[t + 1]
            here = here if bought else None
            best[t] = here if later is None else (later if here is None else max(here, later))

    for t in range(n):
        dur = inp.dur_h[t]
        mu = marginal[t]
        val_t = value[t]
        f_c, f_d = conv.get((b, t), (1.0, 1.0))
        if mu is None:
            continue
        c_max = sc.max_charge_kw * _WH * dur
        d_max = sc.max_discharge_kw * _WH * dur
        e_prev = e[t - 1] if t > 0 else None
        at_min = e[t] <= e_min + _EPS_WH and (e_prev is None or e_prev <= e_min + _EPS_WH)
        at_max = e[t] >= e_max - _EPS_WH and (e_prev is None or e_prev >= e_max - _EPS_WH)

        binding: list[str] = []
        details: dict[str, str] = {}
        if c[t] > _EPS_WH:
            if c[t] >= c_max - _EPS_WH:
                binding.append("max_charge_power")
                details["max_charge_power"] = f"max charge {_kw(sc.max_charge_kw)}"
            if e[t] >= e_max - _EPS_WH:
                binding.append("max_soc")
                details["max_soc"] = f"max SoC {sc.max_soc_pct:.0f}%"
            if abs(duals.get(f"no_grid_charge__{b}__{t}", 0.0)) > _EPS_DUAL:
                binding.append("no_grid_charge")
                details["no_grid_charge"] = "PV surplus only (no grid charging)"
            binding += site_binding(t)
            grid = not sc.no_grid_charge and zone_imports[t] > _EPS_WH
            where, later = next_use(t, bought=grid)
            if grid:
                # One AC kWh now: costs μ plus wear on η_c kWh stored, and
                # returns η_c·η_d kWh when used.  At an estimated price the
                # plan counted the upper edge of its range.
                buy = mu + up[t]
                gain = eta_c * f_c * (eta_d * later - wear) - buy
                text = f"Charging from grid at {_price(mu, inp.estimated(t) and up[t] <= 0.005)}"
                if up[t] > 0.005:
                    text += (f" (estimated, counted at {_eur(buy)}/kWh, the upper edge of "
                             "its range)")
                text += f" for use {where}"
                text += f": gain {_eur(gain)}/kWh after losses and wear." if gain > 0.005 else "."
            elif exports[t] > _EPS_WH or mu <= inp.export_prices[t] + 0.005:
                text = (
                    f"Storing PV surplus instead of feeding it in at "
                    f"{_eur(inp.export_prices[t])}/kWh, for use {where}."
                )
            elif imports[t] > _EPS_WH:
                # Nothing is bought for it: the surplus would otherwise have
                # covered part of a load on its own tariff.
                text = (
                    "Storing PV surplus that would otherwise replace cheaper energy of a "
                    f"separately billed load, for use {where}."
                )
            else:
                text = f"Storing PV surplus for use {where}."
        elif d[t] > _EPS_WH:
            if d[t] >= d_max - _EPS_WH:
                binding.append("max_discharge_power")
                details["max_discharge_power"] = f"max discharge {_kw(sc.max_discharge_kw)}"
            if e[t] <= e_min + _EPS_WH:
                binding.append("min_soc")
                details["min_soc"] = f"min SoC {sc.min_soc_pct:.0f}%"
            worth = (
                f"the stored energy is worth {_eur(val_t * f_d / eta_d)}/kWh here "
                f"({_eur(val_t)}/kWh / {eta_d:.2f} efficiency"
                + (f", plus {(f_d - 1) * 100:.0f}% for the inverter's {sc.discharge_loss_w:.0f} W)"
                   if f_d > 1.0 else ")")
            )
            if exports[t] > _EPS_WH:
                text = f"Feeding in at {_eur(inp.export_prices[t])}/kWh; {worth}."
            else:
                if (
                    "max_discharge_power" not in binding and "min_soc" not in binding
                    and imports[t] <= _EPS_WH
                ):
                    binding.append("house_load")
                    x = inp.export_prices[t]
                    details["house_load"] = (
                        f"house load (feed-in pays only {_eur(x)}/kWh)" if x > 0.005
                        else "house load (feed-in pays nothing)"
                    )
                text = (
                    f"Discharging instead of buying grid energy at "
                    f"{_price(inp.prices[t], inp.estimated(t))}; "
                    f"{worth}."
                )
            binding += site_binding(t)
        elif caution_reason := _caution_reason(
            sc, mu if zone_imports[t] > _EPS_WH else inp.prices[t], up[t], best_later[t],
            best_later_counted[t], f_c, exports[t], at_max):
            binding.append("price_caution")
            text = caution_reason
        elif margin_reason := _margin_reason(
            sc, mu if zone_imports[t] > _EPS_WH else inp.prices[t], best_later[t], f_c,
            exports[t], at_max, inp.estimated(t)):
            binding.append("trade_margin")
            text = margin_reason
        elif at_min:
            binding.append("min_soc")
            text = f"Idle: battery at minimum state of charge ({sc.min_soc_pct:.0f}%){next_charge(t)}."
        elif at_max:
            where, _ = next_use(t)
            binding.append("max_soc")
            text = f"Idle: battery full ({sc.max_soc_pct:.0f}%), stored energy used {where}."
        else:
            where, _ = next_use(t)
            # One more kWh discharged now is worth μ: the import price while
            # the site imports, less once other sources cover the load.
            covered = imports[t] <= _EPS_WH and mu < inp.prices[t] - 0.005
            # Fixed loss while converting: it is the reason when the stored
            # energy would be worth using here without it.
            low_power = (
                f_d > 1.0 and imports[t] > _EPS_WH
                and val_t / eta_d <= mu + 0.005 and val_t * f_d / eta_d >= mu - 0.005
            )
            load_w = sc.discharge_loss_w / (f_d - 1.0) if f_d > 1.0 else 0.0
            if low_power:
                binding.append("conversion_loss")
                text = (
                    f"Holding the charge for use {where}: covering the {load_w:.0f} W bought "
                    f"here would lose {sc.discharge_loss_w:.0f} W in the inverter "
                    f"({sc.discharge_loss_w / load_w * 100:.0f}% on top of the efficiency), more "
                    "than it saves."
                )
            else:
                # Both on the same basis, per kWh stored: the value of keeping
                # it against what it saves discharged now (η_d of it reaches
                # the house).
                text = (
                    f"Holding the charge for use {where}: it is worth {_eur(val_t)}/kWh stored, "
                    f"discharging now would save only {_eur(mu * eta_d)}/kWh stored "
                    f"({_price(mu, inp.estimated(t) and imports[t] > _EPS_WH)} × {eta_d:.2f} efficiency"
                    + ("; the house load is already covered)." if covered else ").")
                )
        out.reasons[(b, t)] = SlotReason(
            reason=text + _limited(binding, details)
            if binding and not text.startswith("Idle")
            and binding not in (["conversion_loss"], ["trade_margin"], ["price_caution"])
            else text,
            binding=binding,
            energy_value=round(val_t, 4),
        )


def _margin_reason(sc, buy: float, best_later: float | None, f_c: float, export_wh: float,
                   at_max: bool, estimated: bool = False) -> str | None:
    """The reason for an idle slot when the planning margin is what keeps the
    battery from charging from the grid: even at the highest later price
    the site buys at (*best_later*), a kWh bought here gains something after
    losses and wear, but less than the margin.  Not while the site feeds in:
    charging then stores PV, which pays no margin."""
    margin = sc.planning_margin_per_kwh
    if (margin <= 0 or sc.no_grid_charge or at_max or export_wh > _EPS_WH
            or best_later is None):
        return None
    eta = sc.charge_efficiency * f_c
    if eta <= 0:
        return None
    # Per stored kWh: saves best_later × η_d later, costs buy/η_c here plus
    # wear (buy: what one more kWh from the grid costs in the slot).
    gain = best_later * sc.discharge_efficiency - buy / eta - sc.degradation_cost_per_kwh
    if gain <= 0.0005 or gain >= margin - 0.0005:
        return None
    return (
        f"Not charging from grid at {_price(buy, estimated)}: it would gain only €{gain:.3f}/kWh "
        f"stored after losses and wear, less than the €{margin:.3f}/kWh a battery trade "
        "must earn before it is planned."
    )


def _caution_reason(sc, buy: float, up: float, best_later: float | None,
                    best_later_counted: float | None, f_c: float, export_wh: float,
                    at_max: bool) -> str | None:
    """The reason for an idle slot when the caution with estimated prices is
    what keeps the battery from charging from the grid: at the estimates a
    kWh bought here would clear the planning margin, but not with the
    purchase counted at the upper edge of its range (*up* above *buy*) and
    the later use at the lower edge (*best_later_counted*)."""
    if (sc.no_grid_charge or at_max or export_wh > _EPS_WH
            or best_later is None or best_later_counted is None):
        return None
    eta = sc.charge_efficiency * f_c
    if eta <= 0 or (up <= 0.0005 and best_later - best_later_counted <= 0.0005):
        return None
    margin = sc.planning_margin_per_kwh
    eta_d = sc.discharge_efficiency
    wear = sc.degradation_cost_per_kwh
    gain = best_later * eta_d - buy / eta - wear
    counted = best_later_counted * eta_d - (buy + up) / eta - wear
    if gain <= margin + 0.0005 or counted >= margin - 0.0005:
        return None
    parts = []
    if up > 0.0005:
        parts.append(f"buying here counted at its upper edge {_eur(buy + up)}/kWh")
    if best_later - best_later_counted > 0.0005:
        parts.append(f"the later price of up to {_eur(best_later)}/kWh counted at its lower "
                     f"edge {_eur(best_later_counted)}/kWh")
    result = (f"would gain only €{counted:.3f}/kWh" if counted > 0.0005
              else f"would lose €{max(-counted, 0.0):.3f}/kWh")
    return (
        f"Not charging from grid at {_eur(buy)}/kWh: the trade pays only if the estimated "
        f"prices are right ({' and '.join(parts)}). A kWh stored {result} after losses and wear "
        f"at the edges of the range, against €{gain:.3f}/kWh at the estimates"
        + (f"; a battery trade must earn €{margin:.3f}/kWh." if margin > 0 else ".")
    )


def _journey_next(journey: EvJourney, start: datetime) -> str:
    """What a car charges for at *start*, after its next deadline: the first
    target or trip of its journey that comes then."""
    target = next((t for t in journey.targets if t.by > start), None)
    trip = next((t for t in journey.trips if t.depart >= start), None)
    if target is not None and (trip is None or target.by <= trip.depart):
        if target.soc_pct > journey.charge_limit_soc_pct + 0.05:
            return (
                f"to have {target.soc_pct:.0f}% by {_when(target.by)} (up to the "
                f"{journey.charge_limit_soc_pct:.0f}% charge limit; the rest is charged "
                "just before departure)"
            )
        return f"to have {target.soc_pct:.0f}% by {_when(target.by)}"
    if trip is not None:
        reserve = (
            f" and come home with {journey.reserve_soc_pct:.0f}%"
            if journey.reserve_soc_pct > 0 else ""
        )
        if trip.what is not None:
            if trip.use_kwh <= 0:
                return f"before {trip.what}, from {_when(trip.depart)}"
            return f"for {trip.what} from {_when(trip.depart)}{reserve}"
        habits = (f"the learned driving habits of a day typed {trip.day_type}" if trip.day_type
                  else "the learned driving habits")
        return (
            f"for the trip expected {_when(trip.depart)} "
            f"({trip.use_kwh:.1f} kWh, {habits}){reserve}"
        )
    return "for the days after the plan"


def _explain_ev(goal: EvChargingGoal, inp: ExplainInputs, duals, marginal, site_binding,
                out: PlanExplanation) -> None:
    v = inp.variables
    a = goal.asset_id
    n = len(inp.timestamps)
    deadline = goal.phase2_start_time
    hard = f"ev_phase1_deadline__{a}" in duals
    deadline_binds = abs(duals.get(f"ev_phase1_deadline__{a}", 0.0)) > _EPS_DUAL
    ahead_var = (v.get("ev_ahead") or {}).get(a)
    ahead_kwh = ((pulp.value(ahead_var) or 0.0) / _WH) if ahead_var is not None else 0.0
    # A car followed over its journey (assets/ev.EvJourney): what it charges
    # before the deadline beyond the target is for the days after it.
    journey = goal.journey if (a, 0) in (v.get("ev_soc") or {}) else None
    if journey is not None:
        before = sum(
            pulp.value(v["ev"][(a, t)]) or 0.0
            for t in range(n) if inp.timestamps[t] < deadline and (a, t) in v["ev"]
        ) / _WH
        ahead_kwh = max(0.0, before - goal.phase1_required_kwh)
        if ahead_kwh < 0.05:
            ahead_kwh = 0.0
    for t in range(n):
        overlap = inp.mandatory_overlap_h.get((goal.device_id, t), 0.0)
        ev_var = v["ev"].get((a, t))
        ev_wh = (pulp.value(ev_var) or 0.0) if ev_var is not None else 0.0
        mu = marginal[t]
        later = next(
            (b for b in inp.later_topoffs.get(goal.device_id, ())
             if b.overlap_h(inp.slot_starts[t], inp.dur_h[t]) > 0),
            None,
        )
        if later is not None:
            out.reasons[(goal.device_id, t)] = SlotReason(
                reason=(
                    f"Instant charging from {_when(later.start)} to reach "
                    f"{later.target_soc_pct:.0f}% by {_when(later.end)} "
                    f"(the last {later.wall_kwh:.1f} kWh above the "
                    f"{later.from_soc_pct:.0f}% charge limit, charged just before departure)."
                ),
                binding=["ev_mandatory"],
            )
            continue
        if overlap > 0:
            out.reasons[(goal.device_id, t)] = SlotReason(
                reason=(
                    f"Instant charging from {_when(goal.phase2_start_time)} to reach "
                    f"{goal.target_soc_pct:.0f}% by {_when(goal.target_by)} "
                    f"(the last {goal.phase2_required_kwh:.1f} kWh above the "
                    f"{goal.charge_limit_soc_pct:.0f}% charge limit"
                    + (f", for {goal.target_journey}" if goal.target_journey else "") + ")."
                ),
                binding=["ev_mandatory"],
            )
            continue
        if ev_wh / _WH <= 0.01 or mu is None:
            continue
        binding: list[str] = []
        if ev_wh >= goal.max_charge_kw * _WH * inp.dur_h[t] - _EPS_WH:
            binding.append("max_charge_power")
        grid = (pulp.value(v["ev_grid"].get((a, t))) or 0.0) > 0.5
        target = (
            f" towards {goal.charge_limit_soc_pct:.0f}% by {_when(deadline)}"
            + (f" (the target of {goal.target_journey})" if goal.target_journey
               else f" (the target of a day typed {goal.target_day_type})" if goal.target_day_type
               else "")
            if goal.phase1_required_kwh > 0.01 else ""
        )
        if journey is not None and inp.timestamps[t] >= goal.target_by:
            # After the next deadline: for what comes then.
            what = _journey_next(journey, inp.slot_starts[t])
            source = (
                f"from grid at {_price(mu, inp.estimated(t))}: among the cheapest slots" if grid
                else f"from PV surplus (feed-in would pay only {_eur(inp.export_prices[t])}/kWh)"
            )
            out.reasons[(goal.device_id, t)] = SlotReason(
                reason=f"Charging {source} {what}.", binding=binding + site_binding(t),
            )
            continue
        if journey is not None and ahead_kwh > 0.01:
            target += (
                f", and {ahead_kwh:.1f} kWh ahead for the next days: its later targets and "
                "the trips expected before it can charge as cheaply again (the learned "
                "driving habits)"
            )
        elif ahead_kwh > 0.01:
            target += (
                f", and {ahead_kwh:.1f} kWh ahead for the next days (the learned driving "
                f"habits; charging later is expected to cost "
                f"{_eur(goal.learned_value_eur_per_kwh)}/kWh)"
            )
        if not grid:
            if abs(duals.get(f"ev_pv_surplus__{a}__{t}", 0.0)) > _EPS_DUAL:
                binding.append("pv_surplus")
            text = (
                f"Charging from PV surplus{target}: feed-in would pay only "
                f"{_eur(inp.export_prices[t])}/kWh."
            )
        elif hard:
            if deadline_binds:
                binding.append("ev_deadline")
            if goal.phase1_required_kwh > 0.01:
                text = (
                    f"Charging from grid at {_price(mu, inp.estimated(t))}: among the cheapest slots to charge "
                    f"{goal.phase1_required_kwh:.1f} kWh{target}."
                )
            elif journey is not None:
                text = (
                    f"Charging from grid at {_price(mu, inp.estimated(t))}: {ahead_kwh:.1f} kWh ahead for the "
                    "next days, for its later targets and the trips expected before it can "
                    "charge as cheaply again (the learned driving habits)."
                )
            else:
                text = (
                    f"Charging from grid at {_price(mu, inp.estimated(t))}: {ahead_kwh:.1f} kWh ahead for the "
                    f"next days, cheaper now than the {_eur(goal.learned_value_eur_per_kwh)}/kWh "
                    "charging later is expected to cost (the learned driving habits)."
                )
        else:
            text = (
                f"Charging from grid at {_price(mu, inp.estimated(t))}{target}: cheaper now than "
                "expected later in the plan."
            )
        binding += site_binding(t)
        out.reasons[(goal.device_id, t)] = SlotReason(reason=text, binding=binding)
    if goal.predicted and goal.available_from is not None:
        # An expected session: the car is away now.
        prefix = _expected_prefix(goal)
        for t in range(n):
            r = out.reasons.get((goal.device_id, t))
            if r is not None:
                r.reason = prefix + r.reason


def _expected_prefix(goal: EvChargingGoal) -> str:
    """What an expected session's slot reason starts with: that the car is
    away, from when it is expected (and how likely) and what it charges
    towards (server ``_expected_sessions``)."""
    p = (f" ({goal.plug_in_probability:.0%} likely)" if goal.plug_in_probability is not None else "")
    towards = {"weekly": "the weekly plan", "override": "the day override",
               "day_type": "the day type's target",
               "journey": f"the target of {goal.target_journey}" if goal.target_journey
               else "the journey's target",
               "learned": "the learned need of the next day"}.get(goal.expected_target_source or "")
    if goal.target_day_type and towards:
        towards = f"{towards}, on a day typed {goal.target_day_type}"
    target = f"{goal.target_soc_pct:.0f}% by {_when(goal.target_by)}" + (f" ({towards})" if towards else "")
    if goal.expected_basis == "assumed":
        start = (f"Expected: no learned driving habits, so the car is assumed plugged in from "
                 f"{_when(goal.available_from)} with its {goal.current_soc_pct:.0f}% now")
    elif goal.expected_basis == "return":
        start = (f"Expected: the car is away and expected back {_when(goal.available_from)}, "
                 f"with about {goal.current_soc_pct:.0f}% (its reserve)")
    elif goal.expected_basis == "override":
        start = (f"Expected: the car is needed for the day override, so it is counted on from "
                 f"{_when(goal.available_from)}{p}, with about {goal.current_soc_pct:.0f}%")
    else:
        skipped = len(goal.expected_skipped)
        later = (f" (unlikely on the {skipped} evening{'s' if skipped > 1 else ''} before)"
                 if skipped else "")
        start = (f"Expected: the car is usually plugged in from {_when(goal.available_from)}{p}{later}, "
                 f"with about {goal.current_soc_pct:.0f}%")
    return f"{start}, charging towards {target}. "


def _explain_threshold(tc: ThresholdConstraints, inp: ExplainInputs, marginal,
                       out: PlanExplanation) -> None:
    v = inp.variables
    n = len(inp.timestamps)
    unit = tc.unit or ""
    span = f"{tc.bottom_threshold:g}–{tc.top_threshold:g}{unit}"
    held = (v.get("hold_steps") or {}).get(tc.device_id, 0)
    loss_min = inp.start_loss_h.get(tc.device_id, 0.0) * 60.0
    runs = [(pulp.value(v["run"].get((tc.device_id, t))) or 0.0) > 0.5 for t in range(n)]
    price = inp.prices

    def _cheaper_off_later(t: int) -> int | None:
        """Of a run going on at *t*: the first off slot after it, up to the
        next start, that is clearly cheaper — where the plan could have run
        instead if a start were free."""
        k = t + 1
        while k < n and runs[k]:
            k += 1
        while k < n and not runs[k]:
            if price[k] < price[t] - 0.005:
                return k
            k += 1
        return None

    def _dearer_run_later(t: int) -> int | None:
        """Of an off slot *t* between two runs: the first slot of the next
        run, when it is clearly dearer than *t*."""
        if not any(runs[:t]):
            return None
        k = t + 1
        while k < n and not runs[k]:
            k += 1
        if k < n and price[k] > price[t] + 0.005:
            return k
        return None

    for t in range(n):
        running = runs[t]
        value = pulp.value(v["val"].get((tc.device_id, t)))
        if value is None or marginal[t] is None:
            continue
        binding: list[str] = []
        if value >= tc.top_threshold - 1e-6:
            binding.append("threshold_top")
        elif value <= tc.bottom_threshold + 1e-6:
            binding.append("threshold_bottom")
        if t < held:
            binding.append("min_runtime" if running else "min_offtime")
            text = (
                f"Kept running: its minimum run time of {tc.min_runtime_h * 60:g} min "
                f"is not over yet (predicted {value:.1f}{unit})."
                if running else
                f"Kept off: its minimum off time of {tc.min_offtime_h * 60:g} min "
                f"is not over yet (predicted {value:.1f}{unit})."
            )
        elif running:
            text = (
                f"Running at {_price(marginal[t], inp.estimated(t) and marginal[t] >= inp.prices[t] - 0.005)} "
                f"to keep it within {span} "
                f"(predicted {value:.1f}{unit})."
            )
            if loss_min and t > 0 and runs[t - 1] and (cheaper := _cheaper_off_later(t)) is not None:
                binding.append("start_loss")
                text += (f" Kept running rather than stopping and starting again at "
                         f"{_when(inp.timestamps[cheaper])}: a start loses about {loss_min:.0f} min "
                         f"of running, more than the lower price saves.")
        else:
            text = f"Off: predicted {value:.1f}{unit} stays within {span}."
            if loss_min and (dearer := _dearer_run_later(t)) is not None:
                binding.append("start_loss")
                text += (f" Not run here although cheaper than at {_when(inp.timestamps[dearer])}: "
                         f"a separate start loses about {loss_min:.0f} min of running, "
                         f"more than the lower price saves.")
        out.reasons[(tc.device_id, t)] = SlotReason(reason=text, binding=binding)

