"""Why a car charges in a slot, or waits."""

from __future__ import annotations

from datetime import datetime

import pulp

from ...assets.ev import EvChargingGoal, EvJourney
from .explain_common import (
    _EPS_DUAL,
    _EPS_WH,
    _WH,
    ExplainInputs,
    PlanExplanation,
    SlotReason,
    _eur,
    _price,
    _when,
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
