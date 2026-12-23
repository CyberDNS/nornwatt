"""Solving: the warm-started HiGHS, reading a solution, repairing battery directions, refining starts."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import pulp

from ...assets.ev import EvChargingGoal
from ...core.models import SolveStats, StorageConstraints, ThresholdConstraints
from .constants import _DIRECTION_EPS_WH, _STARTS_GAP_ABS_EUR, _STARTS_TIME_LIMIT_S

_log = logging.getLogger(__name__)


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


def _refine_starts(prob: pulp.LpProblem, variables: dict, money_scale: float = 1.0) -> bool:
    """Solve *prob* again with every integer fixed as solved except the
    on/off steps of the threshold devices that have start variables, to a
    tight gap, starting from the plan as solved.  Keeps the new values when
    they cost less; otherwise (or on any failure) the plan stays as it was.
    Returns whether it changed the plan.  *money_scale*: factor on the
    euro-calibrated gap (``core/money_scale``)."""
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
    gap_abs = money_scale * _STARTS_GAP_ABS_EUR
    keep = False
    try:
        for v, _lo, _hi in fixed:
            v.lowBound = v.upBound = float(round(v.varValue or 0.0))
        solver = _WarmHiGHS(msg=False, gapAbs=gap_abs, gapRel=1e-9,
                            timeLimit=_STARTS_TIME_LIMIT_S, start=start)
        status = prob.solve(solver)
        after = pulp.value(prob.objective)
        keep = (
            pulp.LpStatus[status] == "Optimal" and before is not None and after is not None
            and after < before - gap_abs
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


def _relaxed_car_start(prob: pulp.LpProblem, variables: dict, solver: pulp.LpSolver) -> dict[str, float] | None:
    """A start for *prob* that keeps every car's goal, for a solve that ran
    out of time before it found any plan: *prob* solved with the cars'
    on/off decisions relaxed (far easier: the rest of the model finds a
    plan in a fraction of the time), its other decisions as solved and each
    car's steps rounded to on/off.

    A car is on (grid-sourced) where it charges in a step that can take any
    amount (``ev_stop``), off where it does not charge; the few steps that
    can only take a full minimum or nothing are left to the solver to
    complete.  None when there is no car decision to relax or the relaxed
    model finds no plan either."""
    cars = [
        v for kind in ("ev_on", "ev_grid") for v in variables[kind].values()
        if v.cat == pulp.LpInteger
    ]
    if not cars:
        return None
    for v in cars:
        v.cat = pulp.LpContinuous
    try:
        status = prob.solve(solver)
    except Exception:  # noqa: BLE001 — the retry is a fallback, never fail a plan here
        _log.warning("MilpHigsOptimizer: solving with the cars relaxed failed", exc_info=True)
        return None
    finally:
        for v in cars:
            v.cat = pulp.LpInteger
    if pulp.LpStatus[status] not in ("Optimal", "Feasible"):
        return None
    start = _solution_start(variables, variables["u_relaxed"])
    for key, on in variables["ev_on"].items():
        grid = variables["ev_grid"][key]
        if on.cat != pulp.LpInteger:
            continue
        start.pop(on.name, None)
        start.pop(grid.name, None)
        charging = (variables["ev"][key].varValue or 0.0) > _DIRECTION_EPS_WH
        if not charging:
            start[on.name] = start[grid.name] = 0.0
        elif key in variables["ev_stop"]:
            start[on.name] = start[grid.name] = 1.0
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
