"""Terms of the model that are functions of their own: power charges, when a battery needs a direction binary."""

from __future__ import annotations

from datetime import datetime

import pulp

from ...core.models import StorageConstraints
from ...core.power_charge import (
    INTERVAL_H,
    PowerChargeContext,
    interval_start,
    month_key,
)
from .constants import _WH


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


def _direction_needs_binary(sc: StorageConstraints, import_price: float, export_price: float) -> bool:
    """A battery's direction stays binary in a step where charging and
    discharging at once could pay (see ``_build_model``, relax_direction)."""
    return sc.no_grid_charge or import_price <= 0.0 or export_price < 0.0
