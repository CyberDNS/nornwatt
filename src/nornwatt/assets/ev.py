"""EV charging asset models, charge-curve math, and the EvChargerContributor.

Charge curve
------------
A piecewise model of how charging efficiency (kWh delivered to battery /
kWh drawn from wall) decreases at high SoC due to CC/CV taper.  Each
``ChargeCurvePoint`` defines the efficiency for the *segment ending* at that
SoC.  The implicit first segment starts at 0 %.

Example config::

    charge_curve:
      - soc_pct: 80   # 0 → 80 %: full rate
        efficiency: 1.0
      - soc_pct: 100  # 80 → 100 %: ~1.8 × longer per kWh
        efficiency: 0.55

Charger behaviour
-----------------
``EvChargerContributor.desired_setpoint_w`` returns the charging power and
remembers what it is for (``behaviour_for``, sent with the command as
``DeviceCommand.behaviour``):

  ``CHARGE``          charge at the returned power (instant charging)
  ``ABSORB_SURPLUS``  charge from PV surplus only; the returned power is Nornwatt's
                      estimate of the surplus (the charger's power plus the
                      export at the grid meter) for chargers Nornwatt drives by
                      power; a charger with a PV mode follows the surplus itself
  ``STOP``            don't charge (0 W)
  ``None``            no command (car not connected, or chargepoint disabled)

A disabled chargepoint always returns None: the assistant is fully hands-off
so the wallbox (or the user via the openWB UI) controls charging itself.
Disabling does not stop an in-progress charge — the last commanded mode
simply remains under wallbox control.

PV priority between multiple EVs: when the optimizer allocated the PV
surplus of the current slot to one EV (``LiveSituation.ev_pv_planned_ids``),
EVs *without* a planned charging slot yield by commanding Stop instead of
opportunistic PV mode — otherwise both wallboxes sit in PV mode and openWB
splits the surplus by its own priority rules, overriding the plan.

"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

from ..core.models import Behaviour
from ..core.power_curve import PowerCurve

if TYPE_CHECKING:
    from ..core.control import ControlIntent, LiveSituation

_log = logging.getLogger(__name__)

_STOP = Behaviour.STOP
_PV = Behaviour.ABSORB_SURPLUS

_FULL_STEP_TOLERANCE_KW = 0.05
"""A plan step within this of the car's most power at its SoC wants its
maximum: the charger is sent its full request."""

# Default safety buffer applied to the feasibility check in
# build_goal_from_parts: require 20% more time than the bare mathematical
# minimum before declaring a deadline reachable. Without this, the MILP can
# economically defer charging right up to the exact last possible moment
# (e.g. waiting for the cheapest overnight price slot) — a plan that is
# feasible on paper but leaves zero room for the charger's mode-switch/
# ramp-up delay, SoC reporting lag, or simply catching the shortfall on the
# next 15-minute replanning cycle instead of instantly. That razor-thin
# margin is exactly what let a real deadline slip by a few minutes in
# practice. Overridable via controller.ev_feasibility_margin in config.yaml.
_FEASIBILITY_MARGIN = 1.2


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class ChargeCurvePoint:
    """Efficiency at the end of a charging segment (see module docstring)."""

    soc_pct: float
    efficiency: float


@dataclass
class EvWeeklyTarget:
    """One weekday's default charging target — DB-backed, edited in the UI.

    Exactly one (optional) target per ISO weekday per asset.  A disabled
    weekday means "no charging deadline that day" (the EV still absorbs PV
    opportunistically).
    """

    weekday: int         # ISO weekday: 1=Mon … 7=Sun
    enabled: bool
    target_soc_pct: float
    target_by: str       # "HH:MM" in the asset's local timezone


@dataclass
class EvDayOverride:
    """Ephemeral per-date deviation from the weekly plan.

    Keyed by the deadline's local calendar date.  Either a skip (no target
    that day) or a replacement target.  Rows stay valid for their entire
    calendar day — the UI keeps showing "skipped" after the deadline passed —
    and are purged after local midnight.
    """

    date: date
    skip: bool = False
    target_soc_pct: float | None = None
    target_by: str | None = None   # "HH:MM" local; None → keep weekly time


@dataclass
class EvChargingAsset:
    """Static configuration for one EV chargepoint (from config.yaml)."""

    asset_id: str
    device_id: str
    label: str
    capacity_kwh: float
    max_charge_kw: float
    min_charge_kw: float = 1.38   # 6 A × 230 V single-phase; override per charger
    charge_limit_soc_pct: float = 100.0
    charge_curve: list[ChargeCurvePoint] = field(default_factory=list)
    timezone: str = "Europe/Berlin"
    # The car's learned charge power by SoC (#203), when the plan uses it:
    # the top-off takes as long as it says, and ``charge_curve`` then only
    # carries the efficiency (see learned_charge_curve).
    power_curve: PowerCurve | None = None

    def charge_limit_kw(self, soc_pct: float) -> float:
        """The most the car takes at *soc_pct* here: ``max_charge_kw`` (the
        lower of the charger's and the car's limit), capped by the learned
        curve when the plan uses it."""
        if self.power_curve is None:
            return self.max_charge_kw
        return min(self.max_charge_kw, self.power_curve.limit_kw(soc_pct))


def default_weekly_target(
    asset: EvChargingAsset, weekly: dict[int, EvWeeklyTarget], weekday: int
) -> EvWeeklyTarget:
    """The stored target for *weekday*, or the disabled default shown for an
    unset day (charge limit by 06:00) — shared by the REST API and MQTT."""
    return weekly.get(weekday) or EvWeeklyTarget(
        weekday=weekday, enabled=False,
        target_soc_pct=asset.charge_limit_soc_pct, target_by="06:00",
    )


@dataclass(frozen=True)
class EvTrip:
    """One expected trip of a car (its learned driving habits): away from
    *depart* to *arrive*, using *use_kwh* of its battery."""

    depart: datetime   # UTC
    arrive: datetime   # UTC
    use_kwh: float     # battery energy
    # False: not expected to be plugged in when it is back, so it cannot
    # charge until the trip after it.
    plugged: bool = True
    # The day type of the trip's day and where it came from
    # (``core/day_types.DayType.describe``); None without day types.
    day_type: str | None = None
    # Not a learned trip: what it is (a journey, the days away).
    what: str | None = None


@dataclass(frozen=True)
class EvLaterTarget:
    """A charging target after the goal's own (a later day of the weekly
    plan or an override)."""

    by: datetime       # UTC
    soc_pct: float


@dataclass(frozen=True)
class EvJourney:
    """What a car is expected to do after its next target, as far as the
    plan looks: its trips (learned driving habits) and its later targets.

    With a journey the optimizer follows the car's SoC over the whole plan:
    it is away and uses energy on every trip, can charge whenever it is at
    home, has to reach every later target, and should come home from every
    trip with *reserve_soc_pct* left.
    """

    trips: tuple[EvTrip, ...] = ()
    targets: tuple[EvLaterTarget, ...] = ()
    reserve_soc_pct: float = 0.0
    # The car's own charge limit (a goal carries the lower of it and its target).
    charge_limit_soc_pct: float = 100.0

    def away(self) -> list[tuple[datetime, datetime | None]]:
        """The intervals the car cannot charge in: each trip, and from a trip
        after which it is not plugged in until the next arrival it is (None:
        for the rest of the plan)."""
        out: list[tuple[datetime, datetime | None]] = []
        open_from: datetime | None = None
        for trip in self.trips:
            start = open_from if open_from is not None else trip.depart
            if trip.plugged:
                out.append((start, trip.arrive))
                open_from = None
            else:
                open_from = start
        if open_from is not None:
            out.append((open_from, None))
        return out

    def home_hours(self, start: datetime, hours: float) -> float:
        """Hours of the slot ``[start, start + hours)`` the car can charge in."""
        end = start + timedelta(hours=hours)
        away_h = 0.0
        for lo, hi in self.away():
            a, b = max(lo, start), end if hi is None else min(hi, end)
            away_h += max(0.0, (b - a).total_seconds() / 3600.0)
        return max(0.0, hours - away_h)

    def use_kwh(self, start: datetime, hours: float) -> float:
        """Battery energy the trips use in the slot ``[start, start + hours)``
        (a trip uses its energy evenly from departure to arrival)."""
        end = start + timedelta(hours=hours)
        total = 0.0
        for trip in self.trips:
            length = (trip.arrive - trip.depart).total_seconds()
            if length <= 0:
                continue
            overlap = (min(trip.arrive, end) - max(trip.depart, start)).total_seconds()
            if overlap > 0:
                total += trip.use_kwh * overlap / length
        return total


@dataclass
class EvChargingGoal:
    """Active charging target for one EV — computed by the asset loader.

    Either derived from the weekly schedule or set by a UI override.
    Passed into ``OptimizationContext`` so the MILP can plan around it.
    """

    asset_id: str
    device_id: str
    capacity_kwh: float
    max_charge_kw: float
    min_charge_kw: float
    charge_limit_soc_pct: float
    target_soc_pct: float
    target_by: datetime          # UTC
    charge_curve: list[ChargeCurvePoint]
    current_soc_pct: float
    connected: bool
    # Pre-computed by loader
    phase1_required_kwh: float   # current_soc → charge_limit, wall energy
    phase2_required_kwh: float   # charge_limit → target_soc, wall energy
    phase2_duration_h: float     # time at max_charge_kw to complete phase2
    phase2_start_time: datetime  # = target_by − phase2_duration_h, UTC
    # True when no schedule is active: MILP plans PV-only absorption; execution uses PV sentinel
    pv_only: bool = False
    # True when the remaining energy can no longer be delivered by target_by
    # even at max_charge_kw — phase1/phase2 are merged into one mandatory
    # full-power block starting now (see build_goal_from_parts).
    infeasible: bool = False
    # True when target_by is already in the past and the target still isn't
    # met — the deadline was missed and we keep forcing full power to catch
    # up rather than silently rolling over to the next scheduled day.
    overdue: bool = False
    # Learned driving habits (``core/driving_habits``), only for a car that
    # plans with them: wall energy beyond the target the plan may charge
    # before target_by, and what each kWh of it is worth (what charging it
    # later is expected to cost).  ``learned_soc_pct`` is the SoC it reaches;
    # ``learned_need_kwh`` the expected use it covers (battery kWh).  With a
    # ``journey`` the plan decides how much of it to charge from the trips,
    # targets and prices it sees; the value is then only what the planned
    # saving counts that energy at.
    learned_extra_kwh: float = 0.0
    learned_value_eur_per_kwh: float = 0.0
    learned_soc_pct: float | None = None
    learned_need_kwh: float = 0.0
    # An expected session (``core/driving_habits``: the car is away and is
    # likely plugged in at its usual arrival): planned from ``available_from``
    # on, with the SoC it is expected to come home with.  Only the optimizer
    # sees such a goal; the control loop and the savings wait for the real
    # plug-in.
    available_from: datetime | None = None
    predicted: bool = False
    plug_in_probability: float | None = None
    # Why it is expected: ``habits`` (its first likely evening), ``override``
    # (an evening below the threshold before a day override's or a journey's
    # deadline), ``return`` (back from days away, with its reserve) or
    # ``assumed`` (no learned habits: plugged in from now on, current SoC).
    expected_basis: str | None = None
    # What it charges towards: ``weekly``, ``override``, ``journey``,
    # ``day_type`` or ``learned`` (need).
    expected_target_source: str | None = None
    # The evenings skipped before it (below the threshold):
    # ``(arrival, SoC on arrival, probability)`` each.
    expected_skipped: tuple[tuple[datetime, float, float], ...] = ()
    # The car's learned charge power by SoC (#203), or None.
    power_curve: PowerCurve | None = None
    # The trips and targets after this one (a car that plans with its
    # learned driving habits), or None: the plan ends with this target.
    journey: EvJourney | None = None
    # The day type of the target's day and where it came from
    # (``core/day_types.DayType.describe``); None without day types.
    target_day_type: str | None = None
    # The journey the target is for (``core/journeys.Journey.note``), or None.
    target_journey: str | None = None

    @property
    def phase2_power_kw(self) -> float:
        """The mean power of the mandatory top-off: the maximum, or with a
        learned power curve what it averages over the block."""
        if self.power_curve is not None and self.phase2_duration_h > 1e-6:
            return min(self.max_charge_kw, self.phase2_required_kwh / self.phase2_duration_h)
        return self.max_charge_kw

    def charge_limit_kw(self, soc_pct: float) -> float:
        """The most the car takes at *soc_pct* (kW)."""
        if self.power_curve is None:
            return self.max_charge_kw
        return min(self.max_charge_kw, self.power_curve.limit_kw(soc_pct))

    @property
    def stop_soc_pct(self) -> float:
        """The SoC charging stops at: the target, or beyond it the SoC the
        learned habits make worth charging ahead."""
        if self.learned_soc_pct is not None and self.learned_extra_kwh > 0.01:
            return max(self.target_soc_pct, self.learned_soc_pct)
        return self.target_soc_pct

    @property
    def hold_soc_pct(self) -> float:
        """The SoC the car holds at until a top-off above the charge limit."""
        if self.learned_soc_pct is not None and self.learned_extra_kwh > 0.01:
            return max(self.charge_limit_soc_pct, self.learned_soc_pct)
        return self.charge_limit_soc_pct


# ---------------------------------------------------------------------------
# Charge-curve helpers
# ---------------------------------------------------------------------------


def compute_wall_kwh(
    from_soc_pct: float,
    to_soc_pct: float,
    capacity_kwh: float,
    charge_curve: list[ChargeCurvePoint],
) -> float:
    """Wall energy (kWh) needed to charge from *from_soc_pct* to *to_soc_pct*.

    Uses piecewise efficiency from *charge_curve*.  Returns 0.0 when
    ``from_soc_pct >= to_soc_pct``.
    """
    if from_soc_pct >= to_soc_pct or capacity_kwh <= 0:
        return 0.0

    sorted_curve = sorted(charge_curve, key=lambda p: p.soc_pct)

    # Build segments: (seg_start%, seg_end%, efficiency)
    segments: list[tuple[float, float, float]] = []
    prev = 0.0
    for pt in sorted_curve:
        segments.append((prev, pt.soc_pct, pt.efficiency))
        prev = pt.soc_pct
    if prev < 100.0:
        last_eff = sorted_curve[-1].efficiency if sorted_curve else 1.0
        segments.append((prev, 100.0, last_eff))

    total = 0.0
    for seg_start, seg_end, eff in segments:
        start = max(seg_start, from_soc_pct)
        end = min(seg_end, to_soc_pct)
        if end <= start:
            continue
        nominal = (end - start) / 100.0 * capacity_kwh
        total += nominal / max(eff, 0.01)

    return total


def learned_charge_curve(charge_curve: list[ChargeCurvePoint]) -> list[ChargeCurvePoint]:
    """*charge_curve* without its taper, for a car with a learned power
    curve: the efficiency below its first point at every SoC (the learned
    curve has the slowing down, the efficiency curve would count it twice)."""
    if not charge_curve:
        return []
    first = min(charge_curve, key=lambda p: p.soc_pct)
    return [ChargeCurvePoint(100.0, first.efficiency)]


def _hours_to_charge(
    from_soc_pct: float, to_soc_pct: float, capacity_kwh: float, max_charge_kw: float,
    charge_curve: list[ChargeCurvePoint], power_curve: PowerCurve | None,
) -> float:
    """Hours from *from_soc_pct* to *to_soc_pct* at the most the car takes."""
    if power_curve is None:
        wall = compute_wall_kwh(from_soc_pct, to_soc_pct, capacity_kwh, charge_curve)
        return wall / max_charge_kw if max_charge_kw > 0 else 0.0
    eff = min(charge_curve, key=lambda p: p.soc_pct).efficiency if charge_curve else 1.0
    return power_curve.hours_to_charge(
        from_soc_pct, to_soc_pct, capacity_kwh, efficiency=eff, cap_kw=max_charge_kw,
    )


def build_goal_from_parts(
    asset_id: str,
    device_id: str,
    capacity_kwh: float,
    max_charge_kw: float,
    min_charge_kw: float,
    charge_limit_soc_pct: float,
    target_soc_pct: float,
    target_by: datetime,
    charge_curve: list[ChargeCurvePoint],
    current_soc_pct: float,
    connected: bool,
    pv_only: bool = False,
    now: datetime | None = None,
    overdue: bool = False,
    feasibility_margin: float = _FEASIBILITY_MARGIN,
    power_curve: PowerCurve | None = None,
) -> EvChargingGoal:
    """Construct an ``EvChargingGoal`` with pre-computed phase fields.

    When *now* is given, the goal is checked for feasibility: if the
    remaining energy (phase1 + phase2) can no longer be delivered by
    ``target_by`` even at ``max_charge_kw`` — with a *feasibility_margin*
    safety buffer (default ``_FEASIBILITY_MARGIN``), not the bare
    mathematical minimum — phase1 and phase2 are merged into a single
    mandatory full-power block starting *now* instead of the
    economically-optimized phase1 the MILP would otherwise plan: there is
    no time budget left to be clever about it.  *overdue* forces the same
    merge unconditionally (used when ``target_by`` itself is already in the
    past and the target still hasn't been reached).

    With a learned *power_curve* (#203), the top-off and the feasibility
    check take as long as the curve says instead of assuming
    ``max_charge_kw`` throughout.
    """
    effective_limit = min(charge_limit_soc_pct, target_soc_pct)

    phase1_kwh = compute_wall_kwh(
        current_soc_pct, effective_limit, capacity_kwh, charge_curve
    )
    # Once current_soc has progressed past effective_limit (the car is
    # already inside its own phase2 top-off window), phase2 must be costed
    # from current_soc onward, not from the fixed effective_limit — otherwise
    # the "remaining energy" stays pinned at the full effective_limit→target
    # span forever, never shrinking as the car actually charges. That stale,
    # inflated figure kept re-triggering the infeasible/forced-full-power
    # path long after the real remaining need had dropped enough to no
    # longer need it, causing the car to blast at max power well past the
    # point where a slower/economic pace would still have made the deadline.
    phase2_kwh = compute_wall_kwh(
        max(effective_limit, current_soc_pct), target_soc_pct, capacity_kwh, charge_curve
    )
    phase2_h = _hours_to_charge(
        max(effective_limit, current_soc_pct), target_soc_pct, capacity_kwh, max_charge_kw,
        charge_curve, power_curve,
    ) if phase2_kwh > 0 else 0.0
    phase2_start = target_by - timedelta(hours=phase2_h)

    infeasible = False
    if now is not None and not overdue and (phase1_kwh + phase2_kwh) > 0.01:
        available_h = (target_by - now).total_seconds() / 3600.0
        if power_curve is None:
            deliverable_kwh = max_charge_kw * max(0.0, available_h)
            required_with_margin = (phase1_kwh + phase2_kwh) * feasibility_margin
            if available_h <= 0 or required_with_margin > deliverable_kwh + 0.01:
                infeasible = True
        else:
            needed_h = _hours_to_charge(
                current_soc_pct, target_soc_pct, capacity_kwh, max_charge_kw,
                charge_curve, power_curve,
            )
            if available_h <= 0 or needed_h * feasibility_margin > available_h + 1e-6:
                infeasible = True

    if (infeasible or overdue) and (phase1_kwh + phase2_kwh) > 0.01:
        # No time left to distinguish phase1/phase2 — force full power for
        # everything still needed, starting immediately.
        phase1_kwh, phase2_kwh = 0.0, phase1_kwh + phase2_kwh
        phase2_h = _hours_to_charge(
            current_soc_pct, target_soc_pct, capacity_kwh, max_charge_kw,
            charge_curve, power_curve,
        )
        phase2_start = now if now is not None else phase2_start

    return EvChargingGoal(
        asset_id=asset_id,
        device_id=device_id,
        capacity_kwh=capacity_kwh,
        max_charge_kw=max_charge_kw,
        min_charge_kw=min_charge_kw,
        charge_limit_soc_pct=effective_limit,
        target_soc_pct=target_soc_pct,
        target_by=target_by,
        charge_curve=charge_curve,
        current_soc_pct=current_soc_pct,
        connected=connected,
        phase1_required_kwh=phase1_kwh,
        phase2_required_kwh=phase2_kwh,
        phase2_duration_h=phase2_h,
        phase2_start_time=phase2_start,
        pv_only=pv_only,
        infeasible=infeasible,
        overdue=overdue,
        power_curve=power_curve,
    )


@dataclass(frozen=True)
class EvTopOff:
    """The top-off above the charge limit of a later target of a journey:
    charged at a fixed power in the last hours before the target is due, the
    same way as the next target's own top-off (``phase2_*`` of the goal).
    Not a decision of the plan: when it charges follows from the target."""

    start: datetime       # UTC
    end: datetime         # UTC, the target's time
    power_kw: float       # wall power
    battery_kwh: float    # what it adds to the battery
    target_soc_pct: float
    from_soc_pct: float   # the SoC it starts at (normally the charge limit)

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600.0

    @property
    def wall_kwh(self) -> float:
        return self.power_kw * self.hours

    def overlap_h(self, slot_start: datetime, slot_h: float) -> float:
        """Hours of the slot ``[slot_start, slot_start + slot_h)`` inside the block."""
        lo = max(self.start, slot_start)
        hi = min(self.end, slot_start + timedelta(hours=slot_h))
        return max(0.0, (hi - lo).total_seconds() / 3600.0)


def later_topoffs(goal: EvChargingGoal) -> list[EvTopOff]:
    """The top-off of every later target of *goal*'s journey that is above the
    car's charge limit.

    Each is sized like the next target's own top-off (from the charge limit,
    or from the SoC the car still has from an earlier target above it, at the
    most the car takes there) and ends at the target's time.  A block that
    would start while the car is away, or before the target before it is due,
    starts once the car is back: the target's floor in the plan takes what it
    then misses."""
    journey = goal.journey
    if journey is None or goal.capacity_kwh <= 0:
        return []
    cap = goal.capacity_kwh
    limit = journey.charge_limit_soc_pct
    away = journey.away()
    level = max(goal.target_soc_pct, goal.current_soc_pct)   # SoC after the next deadline
    prev_by = goal.target_by
    out: list[EvTopOff] = []
    for target in sorted(journey.targets, key=lambda t: t.by):
        if target.by <= prev_by:
            continue
        hours_between = (target.by - prev_by).total_seconds() / 3600.0
        level -= journey.use_kwh(prev_by, hours_between) / cap * 100.0
        from_soc = max(limit, level)
        if target.soc_pct > from_soc + 0.05:
            wall = compute_wall_kwh(from_soc, target.soc_pct, cap, goal.charge_curve)
            h = _hours_to_charge(from_soc, target.soc_pct, cap, goal.max_charge_kw,
                                 goal.charge_curve, goal.power_curve)
            if wall > 0.01 and h > 1e-6:
                power = min(goal.max_charge_kw, wall / h)
                start = max(target.by - timedelta(hours=h), prev_by)
                for lo, hi in away:
                    if lo < target.by and (hi is None or hi > start):
                        start = target.by if hi is None else max(start, min(hi, target.by))
                if start < target.by:
                    share = (target.by - start).total_seconds() / 3600.0 / h
                    out.append(EvTopOff(
                        start=start, end=target.by, power_kw=power,
                        battery_kwh=(target.soc_pct - from_soc) / 100.0 * cap * share,
                        target_soc_pct=target.soc_pct, from_soc_pct=from_soc,
                    ))
        level = max(level, target.soc_pct)
        prev_by = target.by
    return out


# ---------------------------------------------------------------------------
# Control contributor
# ---------------------------------------------------------------------------


class EvChargerContributor:
    """``ControlContributor`` for an openWB EV chargepoint.

    Translates optimizer intents into the three openWB modes:
    Instant Charging / PV Charging / Stop.

    The active goal is injected externally via ``update_goal()`` — the
    planning loop calls this after each optimizer run and whenever a UI
    override is applied.

    One contributor per charger.  The car it charges changes with the
    charging session (``set_asset``); for a car that is not a configured
    vehicle (a guest) ``set_guest_mode`` decides: ``pv_only`` charges from PV
    surplus only, ``instant`` charges at full power, ``off`` doesn't charge.
    """

    # Marks EV contributors for the control loop's PV-priority resolution
    # (see LiveSituation.ev_pv_planned_ids) without a core → assets import.
    is_ev = True

    def __init__(self, asset: EvChargingAsset) -> None:
        self._asset = asset
        self._active_goal: EvChargingGoal | None = None
        self._disabled: bool = False
        self._force_target_soc: float | None = None
        self._guest_mode: str | None = None
        # (behaviour, reason) last logged — only log on change so the normal
        # 30 s control tick doesn't spam the log while nothing changed.
        self._last_logged: tuple[Behaviour | float | None, str] | None = None
        # What the last setpoint is for (see behaviour_for).
        self._behaviour: Behaviour | None = None
        # Nornwatt's estimate of the PV surplus this charger could take (W), set
        # at the start of each desired_setpoint_w.
        self._surplus_w = 0.0

    @property
    def device_id(self) -> str:
        return self._asset.device_id

    @property
    def asset(self) -> EvChargingAsset:
        return self._asset

    def set_asset(self, asset: EvChargingAsset) -> None:
        """The car now at this charger (its ``device_id`` must be this charger)."""
        if asset.device_id != self._asset.device_id:
            raise ValueError(f"asset {asset.asset_id!r} is not at charger {self.device_id!r}")
        if asset.asset_id != self._asset.asset_id:
            self._active_goal = None
        self._asset = asset

    def set_guest_mode(self, mode: str | None) -> None:
        """``pv_only`` / ``instant`` / ``off`` for a guest car; ``None`` for a known vehicle."""
        self._guest_mode = mode

    @property
    def car_present(self) -> bool:
        """A car is at this charger: one of the vehicles (with a goal; an
        expected session never reaches the contributor) or a guest."""
        return self._active_goal is not None or self._guest_mode is not None

    def update_goal(self, goal: EvChargingGoal | None) -> None:
        """Replace the current charging goal (called by the planning loop)."""
        self._active_goal = goal

    def set_disabled(self, disabled: bool) -> None:
        """When disabled the contributor sends no commands and is excluded from planning."""
        self._disabled = disabled

    def set_force_charge(self, target_soc_pct: float | None) -> None:
        """Activate (or clear with ``None``) forced full-speed charging.

        While active the contributor bypasses plan and goals entirely and
        commands Instant Charging until the target SoC is reached.  The
        Application clears the flag on vehicle unplug or target reached.
        """
        self._force_target_soc = target_soc_pct

    @property
    def force_charge_target_soc(self) -> float | None:
        return self._force_target_soc

    def _decide(
        self,
        value: float | Behaviour | None,
        reason: str,
        *,
        current_soc: float | None = None,
        goal: "EvChargingGoal | None" = None,
    ) -> float | None:
        """Turn a decision into the setpoint and remember its behaviour.

        *value*: a power (W) to charge at, ``STOP``, ``ABSORB_SURPLUS`` (the
        setpoint is then the surplus estimate) or ``None`` (no command).
        Logs a line whenever (decision, reason) changes, so the log carries
        a full audit trail of mode changes without spamming on every tick.
        """
        if value is None:
            self._behaviour, setpoint = None, None
        elif value is Behaviour.STOP:
            self._behaviour, setpoint = Behaviour.STOP, 0.0
        elif value is Behaviour.ABSORB_SURPLUS:
            self._behaviour, setpoint = Behaviour.ABSORB_SURPLUS, round(self._surplus_w, 1)
        else:
            self._behaviour, setpoint = Behaviour.CHARGE, float(value)
        key = (value, reason)
        if key != self._last_logged:
            self._last_logged = key
            detail = ""
            if goal is not None:
                detail = (
                    f" [target={goal.target_soc_pct:.0f}% by {goal.target_by.isoformat()}"
                    f" phase1={goal.phase1_required_kwh:.1f}kWh"
                    f" phase2={goal.phase2_required_kwh:.1f}kWh"
                    f" infeasible={goal.infeasible} overdue={goal.overdue}]"
                )
            soc_str = f"{current_soc:.0f}%" if current_soc is not None else "?"
            what = (self._behaviour.value if self._behaviour is not Behaviour.CHARGE
                    else f"charge {setpoint:.0f} W") if self._behaviour else "none"
            _log.info(
                "EV %r (%s): soc=%s → %s — %s%s",
                self._asset.asset_id, self.device_id, soc_str, what, reason, detail,
            )
        return setpoint

    def _estimate_surplus_w(self, live: LiveSituation) -> float:
        """PV surplus this charger could take: its own power plus the export
        at the grid meter (minus any import), within its power range (the
        car's learned power at its SoC, when the plan uses it)."""
        state = live.device_states.get(self.device_id)
        own_w = max(0.0, (state.power_w or 0.0) if state is not None else 0.0)
        grid_w = (live.default_zone_grid_power_w
                  if live.default_zone_grid_power_w is not None else live.grid_power_w)
        soc = state.soc_pct if state is not None else None
        cap_kw = (self._asset.charge_limit_kw(soc) if soc is not None
                  else self._asset.max_charge_kw)
        return max(0.0, min(cap_kw * 1000.0, own_w - grid_w))

    def desired_setpoint_w(
        self,
        intent: "ControlIntent | None",
        live: "LiveSituation",
    ) -> float | None:
        """Return the charging power; ``behaviour_for`` tells what it is for
        (see module docstring)."""
        self._surplus_w = self._estimate_surplus_w(live)
        if self._disabled:
            # Chargepoint disabled — hands off entirely, not even Stop.
            # The user hands control to the wallbox itself (manual mode
            # selection in openWB); the assistant must not intervene.
            return self._decide(None, "chargepoint disabled — hands off")
        state = live.device_states.get(self.device_id)
        if state is None or not state.available:
            # car not connected — don't send any command
            return self._decide(None, "not connected")

        if self._guest_mode == "off":
            return self._decide(_STOP, "guest car — guest_mode off")
        if self._guest_mode == "instant":
            return self._decide(
                self._asset.max_charge_kw * 1000.0, "guest car — guest_mode instant",
            )

        goal = self._active_goal
        current_soc = state.soc_pct if state.soc_pct is not None else 0.0

        # Force charge overrides everything: full speed until the chosen
        # target.  Stop (not PV) once reached — the Application clears the
        # flag shortly after, returning control to the normal plan.
        if self._force_target_soc is not None:
            if current_soc >= self._force_target_soc:
                return self._decide(
                    _STOP, f"force-charge target {self._force_target_soc:.0f}% reached",
                    current_soc=current_soc,
                )
            return self._decide(
                self._asset.max_charge_kw * 1000.0,
                f"force-charge instant → {self._force_target_soc:.0f}%",
                current_soc=current_soc,
            )

        # Target fully met → Stop (beyond it, only what the learned habits
        # make worth charging ahead, as planned)
        if goal is not None and current_soc >= goal.stop_soc_pct:
            return self._decide(
                _STOP, f"target {goal.stop_soc_pct:.0f}% reached",
                current_soc=current_soc, goal=goal,
            )

        # In forced top-off window (phase2) → Instant Charging, always
        if goal is not None and goal.phase2_required_kwh > 0.01:
            if live.timestamp >= goal.phase2_start_time:
                if goal.overdue:
                    reason = "forced full power — deadline already missed, catching up"
                elif goal.infeasible:
                    reason = "forced full power — target unreachable at max power, starting now"
                else:
                    reason = "phase2 top-off window — forced instant charging"
                return self._decide(
                    self._asset.max_charge_kw * 1000.0, reason,
                    current_soc=current_soc, goal=goal,
                )

        # At charge limit but phase2 window not yet open → hold (Stop)
        if goal is not None and current_soc >= goal.hold_soc_pct:
            return self._decide(
                _STOP,
                f"at charge_limit {goal.hold_soc_pct:.0f}% — holding until "
                f"phase2 opens at {goal.phase2_start_time.isoformat()}",
                current_soc=current_soc, goal=goal,
            )

        # When another EV holds the PV allocation for this slot, yield:
        # command Stop instead of opportunistic PV so openWB gives the whole
        # surplus to the chargepoint the optimizer planned it for.
        others_hold_pv = bool(live.ev_pv_planned_ids - {self.device_id})

        # No active goal → opportunistic PV charging (unless yielding)
        if goal is None:
            if others_hold_pv:
                return self._decide(
                    _STOP, "no goal — yielding PV to another EV", current_soc=current_soc,
                )
            return self._decide(
                _PV, "no goal — opportunistic PV", current_soc=current_soc,
            )

        # Optimizer planned a charging step
        if intent is not None and intent.power_kw > 0:
            if goal.pv_only or not intent.grid_allowed:
                # PV-sourced slot (or no-schedule goal): the plan shows an
                # estimated kW, but execution must not draw from the grid —
                # PV mode lets openWB track the real live surplus.  Instant
                # charging would pull the shortfall from the grid.
                return self._decide(
                    _PV, "plan: PV-sourced slot",
                    current_soc=current_soc, goal=goal,
                )
            planned = intent.power_kw
            # The plan knows the car's power (its learned curve): a step at
            # the car's most power at this SoC asks the charger for its full
            # request (the car limits itself, and the learner keeps seeing
            # it); a smaller step is capped by the curve.
            limit = self._asset.charge_limit_kw(current_soc)
            if planned >= limit - _FULL_STEP_TOLERANCE_KW:
                planned_kw = self._asset.max_charge_kw
            else:
                planned_kw = min(limit, planned)
            setpoint = max(self._asset.min_charge_kw, planned_kw) * 1000.0
            return self._decide(
                setpoint, f"plan: grid-sourced {planned:.1f} kW",
                current_soc=current_soc, goal=goal,
            )

        # Idle or no intent → opportunistic PV charging (unless yielding)
        if others_hold_pv:
            return self._decide(
                _STOP, "idle — yielding PV to another EV",
                current_soc=current_soc, goal=goal,
            )
        return self._decide(
            _PV, "idle — opportunistic PV",
            current_soc=current_soc, goal=goal,
        )

    def behaviour_for(
        self,
        setpoint_w: float | None,
        intent: ControlIntent | None,
        live: LiveSituation,
        *,
        curtailed: bool = False,
    ) -> Behaviour | None:
        """What the last setpoint is for (``STOP`` once curtailed to 0)."""
        if setpoint_w is None or self._behaviour is None:
            return None
        if self._behaviour is Behaviour.ABSORB_SURPLUS:
            return Behaviour.ABSORB_SURPLUS
        return Behaviour.CHARGE if setpoint_w > 0.0 else Behaviour.STOP

    # Grid limit participation (see core/grid_limit.py).

    def expected_draw_w(self, setpoint_w: float, live: "LiveSituation") -> float | None:
        """Charging draws the commanded power, Stop draws nothing; a charger
        following the PV surplus decides itself (unknown)."""
        if self._behaviour is Behaviour.ABSORB_SURPLUS:
            return None
        return max(0.0, setpoint_w)

    def curtail_setpoint_w(
        self, setpoint_w: float, reduce_by_w: float, live: "LiveSituation"
    ) -> float:
        """Lower the charging power; below the minimum charge power, Stop."""
        if self._behaviour is not Behaviour.CHARGE or setpoint_w <= 0.0:
            return setpoint_w
        new_w = setpoint_w - reduce_by_w
        min_w = max(self._asset.min_charge_kw * 1000.0, 1.0)
        return new_w if new_w >= min_w else 0.0

    def charge_price_eur_per_kwh(
        self,
        intent: "ControlIntent | None",
        live: "LiveSituation",
    ) -> float:
        return live.market_price_eur_per_kwh
