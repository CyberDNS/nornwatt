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

import pulp

from .explain_battery import _explain_battery
from .explain_common import _EPS_DUAL, _EPS_WH, _WH, ExplainInputs, PlanExplanation
from .explain_ev import _explain_ev
from .explain_threshold import _explain_threshold

_log = logging.getLogger(__name__)
# Time limit of the LP re-solve (s).  It is an LP of the size of the MILP's
# relaxation, solved in well under a second on a full 48 h horizon.
_LP_TIME_LIMIT_S = 10.0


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


