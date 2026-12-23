"""Recorded inputs of a real installation (anonymised): a car journey with a
day target above the charge limit (a top-off) made the solve start cold and
stop at its time limit before it found any plan. That is no reason to leave
the car's goal out: the retry plans it."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from nornwatt.plugins.milp_highs import MilpHigsOptimizer
from nornwatt.replay.inputs import load_inputs
from nornwatt.replay.run import Overrides

FIXTURES = Path(__file__).parent / "fixtures" / "plan_inputs"
# The car whose day target was raised to 100 % (above its 90 % charge limit)
# between the two plans, and its charger.
CAR, CHARGER = "vehicle_1", "openwb_chargepoint_5"


def _inputs(name: str):
    with gzip.open(FIXTURES / name, "rt", encoding="utf-8") as f:
        return load_inputs(json.load(f))


def _charged_kwh(plan, device_id: str) -> float:
    return sum(i.power_kw * plan.step_minutes / 60 for i in plan.intents
               if i.device_id == device_id and i.power_kw > 0)


@pytest.mark.slow
async def test_the_recorded_plan_without_a_first_plan_in_time_still_charges_the_car(monkeypatch) -> None:
    context, site = _inputs("2026-12-23T13-07-06Z.json.gz")
    optimizer = Overrides().optimizer(site)
    configured = optimizer._get_solver().timeLimit
    # The first solve stops at its limit without a plan, as on the slower
    # host; the retry gets the configured limit.
    get_solver = MilpHigsOptimizer._get_solver
    calls: list[float | None] = []

    def first_times_out(self, *args, **kwargs):
        solver = get_solver(self, *args, **kwargs)
        calls.append(solver.timeLimit)
        if len(calls) == 1:
            solver.timeLimit = 0.0
        return solver

    monkeypatch.setattr(MilpHigsOptimizer, "_get_solver", first_times_out)
    plan = await optimizer.optimize(context)
    s = plan.solve
    assert s is not None and s.dropped_car_goals == [] and s.dropped_car_goal_reasons == {}
    assert s.no_plan_by_time_limit and s.retried and s.retry_found_plan
    assert _charged_kwh(plan, CHARGER) > 90.0
    # The retry stays within the configured limit (plus its minimum for the
    # full model): the plan takes at most about twice the limit.
    assert s.solve_s <= 2 * configured + 2.0


@pytest.mark.slow
async def test_the_plan_before_the_new_target_plans_the_car_as_usual() -> None:
    context, site = _inputs("2026-12-23T13-06-11Z.json.gz")
    plan = await Overrides().optimizer(site).optimize(context)
    s = plan.solve
    assert s is not None and s.dropped_car_goals == [] and not s.retried
    assert any(g.asset_id == CAR for g in context.ev_charging_goals)
