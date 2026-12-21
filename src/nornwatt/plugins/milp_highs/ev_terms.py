"""What a car's charging goal means in plan steps: journeys, mandatory energy, top-offs."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from ...assets.ev import EvChargingGoal, EvTopOff, compute_wall_kwh, later_topoffs
from .constants import _WH

_log = logging.getLogger(__name__)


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
