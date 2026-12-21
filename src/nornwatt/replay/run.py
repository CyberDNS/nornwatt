"""Replay past plans with this code or another configuration (#68).

Two modes:

``replay_plans`` — plan replay (offline, deterministic)
    Every plan made in the window is made again from its recorded inputs and
    compared with the plan that was made then: the planned grid cost of its
    horizon, the energy left in the batteries at its end, what each device
    was to do in its first slot and how far the power per device differs
    over the first hours, and the solve time.

``simulate`` — simulated execution (counterfactual)
    The window is run again with the measured load and PV, but the batteries
    follow the plans made by this code / configuration.  Each plan is made
    again at the moment it was made then, from the batteries' *simulated*
    state of charge, so a different decision carries forward.  The batteries
    are driven by the control loop's rules (``StorageControlContributor``)
    and kept within their limits and efficiencies; the grid takes what the
    house needs besides.  Both runs, the real one and the simulated one, are
    then scored by the savings accounting (``core/savings/rebuild``) against
    the same uncontrolled house.

What is not simulated: cars and threshold devices (aquarium cooler, …) do
what they did; their power is part of the measured load.  The live control
loop's finer rules (the realtime slice optimizer, regulation errors of the
battery at its meter) are left out, so the simulated house is somewhat
idealised; compare a run of the unchanged code with the real house to see
how much (``baseline`` in the result).
"""

from __future__ import annotations

import bisect
import dataclasses
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..core.config_schema import setting
from ..core.control import LiveSituation, StorageControlContributor
from ..core.models import (
    ControlIntent,
    DeviceState,
    EnergyPlan,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
)
from ..core.optimizer import OptimizationContext
from ..core.savings import SavingsTracker
from ..core.savings.rebuild import HistoryBucket, rebuild_slots
from ..core.tariff import feed_in_schedule
from ..plugins.milp_highs import MilpHigsOptimizer
from .inputs import load_inputs
from .source import STEP, ReplaySource

__all__ = [
    "Overrides",
    "PlanComparison",
    "SimulationResult",
    "load_overrides",
    "replay_plans",
    "simulate",
]

# How far plans are compared device by device.
COMPARE_HOURS = 4.0
SAVINGS_STEP_MINUTES = 15


# ── alternative configuration ───────────────────────────────────────────────

@dataclass
class Overrides:
    """What an alternative configuration changes in the recorded inputs."""

    step_minutes: int | None = None
    precision: float | None = None
    horizon: timedelta | None = None
    #: The outlook after the horizon (#110): at most this long (zero = none)
    #: and its step.
    outlook: timedelta | None = None
    outlook_step_minutes: int | None = None
    #: Share (0 … 1) of an estimated price's range a battery's grid trade is
    #: counted with; None = as recorded (0 for plans recorded before it).
    estimated_price_caution: float | None = None
    #: The solver's absolute gap floor (€); None = the optimizer's default.
    gap_abs_eur: float | None = None
    storage: dict[str, StorageConstraints] = field(default_factory=dict)
    threshold: dict[str, Any] = field(default_factory=dict)
    source: str | None = None
    #: Any other change to the recorded inputs of a plan (e.g. other estimated prices).
    transform: Callable[[OptimizationContext], OptimizationContext] | None = None

    def optimizer(self, site: Mapping[str, Any]) -> MilpHigsOptimizer:
        return MilpHigsOptimizer(
            step_minutes=self.step_minutes or int(setting("optimizer", site, "step_minutes")),
            precision=self.precision if self.precision is not None else float(
                setting("optimizer", site, "precision")),
            outlook_step_minutes=self.outlook_step_minutes or int(
                setting("optimizer", site, "outlook_step_minutes")),
            estimated_price_caution=self.estimated_price_caution
            if self.estimated_price_caution is not None
            else float(site.get("estimated_price_caution") or 0.0),
            **({"gap_abs_eur": self.gap_abs_eur} if self.gap_abs_eur is not None else {}),
        )

    def apply(self, context: OptimizationContext) -> OptimizationContext:
        changes: dict[str, Any] = {}
        if self.storage:
            changes["storage_constraints"] = [
                self.storage.get(sc.device_id, sc) for sc in context.storage_constraints]
        if self.threshold:
            changes["threshold_constraints"] = [
                self.threshold.get(tc.device_id, tc) for tc in context.threshold_constraints]
        if self.horizon is not None:
            changes["horizon"] = min(context.horizon, self.horizon)
            if self.horizon < context.horizon:
                changes["outlook"] = timedelta(0)   # the outlook follows the recorded horizon
        if self.outlook is not None and "outlook" not in changes:
            changes["outlook"] = min(context.outlook, self.outlook)
        if context.price_high and not context.price_low:
            changes["price_low"] = _mirrored_low(context)
        if changes:
            context = dataclasses.replace(context, **changes)
        return self.transform(context) if self.transform is not None else context


def _mirrored_low(context: OptimizationContext) -> list[ForecastPoint]:
    """The lower edge of the estimated prices' range for a plan recorded
    before it was recorded (only the upper edge, and only with an outlook):
    the upper edge mirrored at the estimate, at least 0 below it."""
    base = sorted(context.forecasts.get(ForecastQuantity.PRICE, []), key=lambda p: p.timestamp)
    starts = [p.timestamp for p in base]
    out: list[ForecastPoint] = []
    for p in context.price_high:
        i = bisect.bisect_right(starts, p.timestamp) - 1
        if i < 0:
            continue
        est = float(base[i].value)
        out.append(ForecastPoint(timestamp=p.timestamp, value=est - max(0.0, p.value - est)))
    return out


class _AnySecret:
    """Secrets of an alternative config are not needed: nothing is connected."""

    def get(self, name: str) -> str:
        return f"replay-{name}"

    def names(self) -> list[str]:
        return []

    def reload(self) -> None:
        pass


def load_overrides(path: Path | str) -> Overrides:
    """The optimizer settings and the battery and threshold-device limits of
    the configuration at *path* (devices matched by id).  Plugins are not
    built and secrets are not needed."""
    from ..config.yaml import YamlConfigLoader
    from ..core.composition import compose
    from ..plugins import registry as plugin_registry

    cfg = YamlConfigLoader(path, secrets=_AnySecret()).load()  # type: ignore[arg-type]
    composition = compose(cfg.devices, plugin_registry.param_defaults)
    opt = cfg.optimizer or {}
    return Overrides(
        step_minutes=int(opt["step_minutes"]) if "step_minutes" in opt else None,
        precision=float(opt["precision"]) if "precision" in opt else None,
        horizon=timedelta(hours=float(opt["horizon_hours"])) if "horizon_hours" in opt else None,
        outlook=timedelta(hours=float(opt["outlook_hours"])) if "outlook_hours" in opt else None,
        outlook_step_minutes=(
            int(opt["outlook_step_minutes"]) if "outlook_step_minutes" in opt else None),
        estimated_price_caution=(
            float(opt["estimated_price_caution"]) if "estimated_price_caution" in opt else None),
        storage={sc.device_id: sc for sc in composition.storage_constraints},
        threshold={tc.device_id: tc for tc in composition.threshold_constraints},
        source=str(path),
    )


# ── plan replay ─────────────────────────────────────────────────────────────

def solver_gap(optimizer: MilpHigsOptimizer) -> tuple[float, float]:
    """The relative MIP gap and the absolute one (€) the optimizer accepts
    (``_get_solver``)."""
    solver = optimizer._get_solver()
    rel = 10.0 ** -(2.0 + 7.0 * optimizer.precision)
    return rel, float(getattr(solver, "gapAbs", None) or 0.0)


def _flow_hours(plan: EnergyPlan, i: int) -> float:
    f = plan.flows[i]
    return f.hours if f.hours is not None else plan.step_minutes / 60.0


def plan_figures(plan: EnergyPlan, basis: Mapping[str, float] | None = None) -> dict[str, float | None]:
    """The planned grid cost of the plan's horizon (€), the energy stored at
    its end (kWh) and ``net_cost``: the grid cost minus what that stored
    energy is worth at the batteries' cost basis (*basis*, €/kWh) — two plans
    that leave different amounts in the batteries compare by it."""
    if not plan.flows:
        return {"grid_cost": None, "import_kwh": None, "export_kwh": None,
                "end_stored_kwh": None, "net_cost": None}
    cost = imp = exp = 0.0
    priced = True
    for i, f in enumerate(plan.flows):
        h = _flow_hours(plan, i)
        imp += f.grid_import_kw * h
        exp += f.grid_export_kw * h
        if f.import_price is None:
            priced = False
            continue
        cost += f.grid_import_kw * h * f.import_price - f.grid_export_kw * h * (f.export_price or 0.0)
        cost += sum(kw * h * p for kw, p in zip(f.secondary_kw, f.secondary_prices, strict=False))
    end = plan.flows[-1].stored_kwh
    value = sum(kwh * (basis or {}).get(b, 0.0) for b, kwh in end.items())
    return {
        "grid_cost": round(cost, 4) if priced else None,
        "import_kwh": round(imp, 3),
        "export_kwh": round(exp, 3),
        "end_stored_kwh": round(sum(end.values()), 3),
        "net_cost": round(cost - value, 4) if priced else None,
    }


def _power_at(intents: Iterable[ControlIntent], device_id: str, t: datetime) -> float:
    best: ControlIntent | None = None
    for i in intents:
        if i.device_id == device_id and i.timestep <= t and (best is None or i.timestep > best.timestep):
            best = i
    return best.power_kw if best is not None else 0.0


def _compare_devices(old: EnergyPlan, new: EnergyPlan, start: datetime) -> dict[str, Any]:
    devices = sorted({i.device_id for i in old.intents} | {i.device_id for i in new.intents})
    end = start + timedelta(hours=COMPARE_HOURS)
    out: dict[str, Any] = {}
    for d in devices:
        times = sorted({i.timestep for i in (*old.intents, *new.intents) if i.device_id == d
                        and start <= i.timestep < end} | {start})
        diffs = [abs(_power_at(old.intents, d, t) - _power_at(new.intents, d, t)) for t in times]
        out[d] = {
            "first_kw": [round(_power_at(old.intents, d, start), 3),
                         round(_power_at(new.intents, d, start), 3)],
            "max_diff_kw": round(max(diffs), 3) if diffs else 0.0,
        }
    return out


@dataclass
class PlanComparison:
    created_at: datetime
    day_ahead: bool
    recorded: dict[str, Any]
    replayed: dict[str, Any] | None
    devices: dict[str, Any]
    solve_s: float | None
    error: str | None = None
    tolerance: float = 0.0
    """The solver's relative MIP gap at the precision used: plans whose cost
    differs by less are equally good as far as the solver can tell."""
    tolerance_eur: float = 0.0
    """The solver's absolute gap (€), the same for an absolute difference."""
    solve: dict[str, Any] | None = None
    """How the replayed plan was solved (``EnergyPlan.solve``)."""

    @property
    def cost_delta(self) -> float | None:
        if self.replayed is None:
            return None
        a, b = self.recorded.get("net_cost"), self.replayed.get("net_cost")
        return None if a is None or b is None else round(b - a, 4)

    @property
    def same(self) -> bool | None:
        """The replayed plan is as good as the recorded one within the
        solver's tolerance (None: not comparable)."""
        delta, cost = self.cost_delta, self.recorded.get("net_cost")
        if delta is None or cost is None:
            return None
        # Absolute floor: a cent is noise for any horizon.
        return abs(delta) <= max(0.01, 2 * self.tolerance_eur, 2 * self.tolerance * abs(cost))

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at.isoformat(), "day_ahead": self.day_ahead,
            "recorded": self.recorded, "replayed": self.replayed, "cost_delta": self.cost_delta,
            "same_within_tolerance": self.same, "tolerance": self.tolerance,
            "devices": self.devices, "solve_s": self.solve_s, "error": self.error,
            "tolerance_eur": self.tolerance_eur, "solve": self.solve,
        }


async def replay_plans(
    source: ReplaySource,
    start: datetime,
    end: datetime,
    overrides: Overrides | None = None,
    progress: Callable[[PlanComparison], None] | None = None,
) -> list[PlanComparison]:
    """Every plan made in ``[start, end)`` made again (see module doc)."""
    overrides = overrides or Overrides()
    out: list[PlanComparison] = []
    # One optimizer while the settings stay the same, as live: it starts
    # each solve from the previous plan's decisions (warm start).
    optimizer: MilpHigsOptimizer | None = None
    optimizer_site: Mapping[str, Any] | None = None
    for created in source.snapshot_times(start, end):
        snap = source.snapshot(created)
        assert snap.inputs is not None
        context, site = load_inputs(snap.inputs)
        basis = dict(context.battery_cost_basis)
        context = overrides.apply(context)
        recorded = plan_figures(snap.plan, basis)
        if optimizer is None or site != optimizer_site:
            optimizer, optimizer_site = overrides.optimizer(site), site
        tolerance, tolerance_eur = solver_gap(optimizer)
        t0 = time.monotonic()
        try:
            plan = await optimizer.optimize(context)
        except Exception as exc:  # noqa: BLE001 — an infeasible plan is a result too
            result = PlanComparison(created, snap.day_ahead, recorded, None, {}, None, str(exc),
                                    tolerance, tolerance_eur)
        else:
            first = plan.flows[0].timestep if plan.flows else created
            result = PlanComparison(
                created, snap.day_ahead, recorded, plan_figures(plan, basis),
                _compare_devices(snap.plan, plan, first), round(time.monotonic() - t0, 3),
                tolerance=tolerance, tolerance_eur=tolerance_eur,
                solve=plan.solve.model_dump() if plan.solve is not None else None,
            )
        out.append(result)
        if progress is not None:
            progress(result)
    return out


# ── simulated execution ─────────────────────────────────────────────────────

@dataclass
class HouseRun:
    """One run of the window (the real one, or a simulated one)."""

    import_kwh: float = 0.0
    export_kwh: float = 0.0
    grid_cost: float = 0.0
    stored_start_kwh: dict[str, float] = field(default_factory=dict)
    stored_end_kwh: dict[str, float] = field(default_factory=dict)
    savings: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "import_kwh": round(self.import_kwh, 3), "export_kwh": round(self.export_kwh, 3),
            "grid_cost": round(self.grid_cost, 4),
            "stored_start_kwh": {k: round(v, 3) for k, v in self.stored_start_kwh.items()},
            "stored_end_kwh": {k: round(v, 3) for k, v in self.stored_end_kwh.items()},
            "savings": {k: round(v, 4) for k, v in self.savings.items()},
        }


@dataclass
class SimulationResult:
    start: datetime
    end: datetime
    buckets: int
    plans: int
    real: HouseRun
    simulated: HouseRun
    batteries: list[str]
    grid_meter_id: str
    skipped: list[str] = field(default_factory=list)

    @property
    def saving_delta(self) -> float:
        return round(self.simulated.savings.get("saving", 0.0) - self.real.savings.get("saving", 0.0), 4)

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start.isoformat(), "end": self.end.isoformat(),
            "buckets": self.buckets, "plans": self.plans, "batteries": self.batteries,
            "grid_meter_id": self.grid_meter_id, "real": self.real.to_dict(),
            "simulated": self.simulated.to_dict(), "saving_delta": self.saving_delta,
            "skipped": self.skipped,
        }


def _price_at(context: OptimizationContext, quantity: ForecastQuantity, t: datetime) -> float | None:
    points = context.forecasts.get(quantity) or []
    before = [p for p in points if p.timestamp <= t]
    return before[-1].value if before else None


async def _export_price_at(context: OptimizationContext, t: datetime, fallback: float) -> float:
    """The feed-in price at *t* of the site's feed-in tariff (*fallback* without one)."""
    sched = await feed_in_schedule(context.tariffs, context.feed_in_tariff_id, context.horizon)
    before = [p for p in sched if p.timestamp <= t]
    return before[-1].price_eur_per_kwh if before else fallback


def _step_battery(sc: StorageConstraints, stored: float, setpoint_w: float, hours: float) -> tuple[float, float]:
    """Run one battery for *hours* at *setpoint_w* (+ = charge): the power it
    really takes (W, AC) within its limits and the energy stored after."""
    lo = sc.capacity_kwh * sc.min_soc_pct / 100.0
    hi = sc.capacity_kwh * sc.max_soc_pct / 100.0
    if setpoint_w > 0:
        kw = min(setpoint_w / 1000.0, sc.max_charge_kw)
        kw = min(kw, max(0.0, hi - stored) / (sc.charge_efficiency * hours))
        return kw * 1000.0, stored + kw * hours * sc.charge_efficiency
    if setpoint_w < 0:
        kw = min(-setpoint_w / 1000.0, sc.max_discharge_kw)
        kw = min(kw, max(0.0, stored - lo) * sc.discharge_efficiency / hours)
        return -kw * 1000.0, stored - kw * hours / sc.discharge_efficiency
    return 0.0, stored


async def simulate(
    source: ReplaySource,
    start: datetime,
    end: datetime,
    overrides: Overrides | None = None,
    progress: Callable[[datetime, EnergyPlan], None] | None = None,
) -> SimulationResult:
    """The window run again with the batteries following plans made by this
    code / *overrides* (see module doc)."""
    overrides = overrides or Overrides()
    # On the history's 5-minute grid.
    start = start.astimezone(UTC)
    start -= timedelta(minutes=start.minute % 5, seconds=start.second, microseconds=start.microsecond)
    end = end.astimezone(UTC)
    times = source.snapshot_times(start - timedelta(hours=6), end)
    before = [t for t in times if t <= start]
    times = ([before[-1]] if before else []) + [t for t in times if t > start]
    if not times:
        raise ValueError("no plan with recorded inputs in or just before the window")

    first_context, site = load_inputs(source.snapshot(times[0]).inputs or {})
    grid_id = site.get("grid_meter_id")
    if not grid_id:
        raise ValueError("the recorded inputs do not name the grid connection's meter")
    batteries = {sc.device_id: sc for sc in overrides.apply(first_context).storage_constraints}

    grid = source.history(grid_id, start, end)
    measured = {b: source.history(b, start, end) for b in batteries}
    hours = STEP.total_seconds() / 3600.0
    skipped: list[str] = []

    # Start: the measured state of charge (the first reading in the window).
    stored_real: dict[str, float] = {}
    for b, sc in batteries.items():
        soc = next((m.soc_pct for _, m in sorted(measured[b].items()) if m.soc_pct is not None), None)
        if soc is None:
            soc = first_context.device_states.get(b, DeviceState(device_id=b)).soc_pct
        if soc is None:
            raise ValueError(f"no state of charge of {b} at the start of the window")
        stored_real[b] = soc * sc.capacity_kwh / 100.0
    stored_sim = dict(stored_real)

    real = HouseRun(stored_start_kwh=dict(stored_real))
    sim = HouseRun(stored_start_kwh=dict(stored_sim))
    real_buckets: list[HistoryBucket] = []
    sim_buckets: list[HistoryBucket] = []
    contributors = {b: StorageControlContributor(sc) for b, sc in batteries.items()}
    pending = list(times)
    plan: EnergyPlan | None = None
    context = first_context
    plans_made = 0
    optimizer: MilpHigsOptimizer | None = None
    optimizer_site: Mapping[str, Any] | None = None

    t = start
    while t < end:
        while pending and pending[0] <= t:
            created = pending.pop(0)
            context, site = load_inputs(source.snapshot(created).inputs or {})
            context = overrides.apply(context)
            states = dict(context.device_states)
            for b, sc in batteries.items():
                state = states.get(b, DeviceState(device_id=b))
                states[b] = state.model_copy(update={"soc_pct": 100.0 * stored_sim[b] / sc.capacity_kwh})
            context = dataclasses.replace(context, device_states=states)
            if optimizer is None or site != optimizer_site:
                optimizer, optimizer_site = overrides.optimizer(site), site
            try:
                plan = await optimizer.optimize(context)
                plans_made += 1
                if progress is not None:
                    progress(created, plan)
            except Exception as exc:  # noqa: BLE001 — keep the previous plan, as live
                skipped.append(f"{created.isoformat()}: {exc}")

        g = grid.get(t)
        rows = {b: measured[b].get(t) for b in batteries}
        if g is None or g.power_w is None or any(r is None or r.power_w is None for r in rows.values()):
            t += STEP
            continue
        for b, r in rows.items():
            if r.soc_pct is not None:
                stored_real[b] = r.soc_pct * batteries[b].capacity_kwh / 100.0
        base_w = g.power_w - sum(r.power_w for r in rows.values())   # the house without batteries
        sim_w: dict[str, float] = {}
        for b, sc in batteries.items():
            live_grid = base_w + sum(sim_w.values())
            intent = None
            if plan is not None:
                covering = [i for i in plan.intents if i.device_id == b and i.timestep <= t]
                intent = max(covering, key=lambda i: i.timestep) if covering else None
            live = LiveSituation(
                timestamp=t, grid_power_w=live_grid, dt_hours=hours,
                device_states={b: DeviceState(device_id=b, soc_pct=100.0 * stored_sim[b] / sc.capacity_kwh)},
            )
            setpoint = contributors[b].desired_setpoint_w(intent, live) or 0.0
            sim_w[b], stored_sim[b] = _step_battery(sc, stored_sim[b], setpoint, hours)
        sim_grid_w = base_w + sum(sim_w.values())

        import_price = _price_at(context, ForecastQuantity.PRICE, t)
        if import_price is None:
            t += STEP
            continue
        export_price = await _export_price_at(context, t, float(site.get("pv_opportunity_price") or 0.0))
        basis = dict(context.battery_cost_basis)
        for run, net_w, powers, stored, buckets in (
            (real, g.power_w, {b: r.power_w for b, r in rows.items()}, stored_real, real_buckets),
            (sim, sim_grid_w, sim_w, stored_sim, sim_buckets),
        ):
            kw = net_w / 1000.0
            run.import_kwh += max(kw, 0.0) * hours
            run.export_kwh += max(-kw, 0.0) * hours
            run.grid_cost += max(kw, 0.0) * hours * import_price - max(-kw, 0.0) * hours * export_price
            buckets.append(HistoryBucket(
                start=t, site_net_kw=kw,
                storage_kw={b: p / 1000.0 for b, p in powers.items()},
                stored_kwh=dict(stored), ev_kw={}, secondary=[],
                import_price=import_price, export_price=export_price, cost_basis=basis,
            ))
        t += STEP

    real.stored_end_kwh = dict(stored_real)
    sim.stored_end_kwh = dict(stored_sim)
    for run, buckets in ((real, real_buckets), (sim, sim_buckets)):
        tracker = SavingsTracker(list(batteries.values()), step_minutes=SAVINGS_STEP_MINUTES)
        slots = rebuild_slots(tracker, buckets, [], STEP, {})
        run.savings = {
            "real_cost": sum(s.real_cost for s in slots),
            "uncontrolled_cost": sum(s.uncontrolled_cost for s in slots),
            "saving": sum(s.saving for s in slots),
        }
    return SimulationResult(
        start, end, len(real_buckets), plans_made, real, sim, sorted(batteries), grid_id, skipped,
    )
