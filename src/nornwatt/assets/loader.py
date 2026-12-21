"""Parse the ``assets:`` config section and compute active ``EvChargingGoal`` objects.

Called by the planning loop on every optimization cycle so that the goals
always reflect the current SoC, the DB-backed weekly plan, and any dated
overrides/skips set in the UI.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..core.device_model import DeviceCategory, DeviceSpec
from ..core.ev.day_types import AWAY, DayType, DayTypeTarget, day_type_targets
from ..core.ev.driving_habits import DrivingHabits, weekday_plug_share
from ..core.ev.journeys import AwayPeriod, Journey
from ..core.models import DeviceState
from .ev import (
    FEASIBILITY_MARGIN,
    ChargeCurvePoint,
    EvChargingAsset,
    EvChargingGoal,
    EvDayOverride,
    EvJourney,
    EvLaterTarget,
    EvTrip,
    EvWeeklyTarget,
    build_goal_from_parts,
)

_log = logging.getLogger(__name__)

_DEFAULT_MAX_CHARGE_KW = 11.0
_DEFAULT_MIN_CHARGE_KW = 1.38  # 6 A × 230 V single phase
_GUEST_CAPACITY_KWH = 50.0

# Sentinel: plug tracking unavailable — don't gate the overdue catch-up on it.
_ALWAYS = object()

#: A car plugged in on fewer of a weekday's evenings than this share (the
#: smoothed ``weekday_plug_share``) is not expected to charge after a trip.
RARELY_PLUGGED_BELOW = 0.3


@dataclass
class CarDays:
    """What a car's day types add to its targets: the day type of each date
    (``core/ev/day_types.DayTypeResolver.for_car``) and the charge-target
    template of each day type.  Without it (None) a car's targets are its
    weekly plan and day overrides, as before day types existed."""

    day_type_of: Callable[[date], DayType | None]
    templates: dict[str, DayTypeTarget] = field(default_factory=lambda: day_type_targets(None))
    journeys: dict[date, Journey] = field(default_factory=dict)
    """The car's journeys by departure date (``core/ev/journeys``)."""
    away: list[AwayPeriod] = field(default_factory=list)
    """The periods the car is gone (away days, and journeys until back)."""
    away_days: frozenset[date] = frozenset()
    """The dates without a weekly target or a learned trip: the days of
    ``away`` except a journey's departure day."""

    def day_type(self, day: date) -> DayType | None:
        return self.day_type_of(day)

    def journey(self, day: date) -> Journey | None:
        """The complete journey departing on *day* (with a distance), or None."""
        found = self.journeys.get(day)
        return found if found is not None and found.complete else None


def vehicle_assets(devices: Mapping[str, DeviceSpec]) -> dict[str, EvChargingAsset]:
    """One ``EvChargingAsset`` per ``vehicle`` device, not at any charger yet.

    ``asset_id`` is the vehicle id; ``device_id`` is empty until a charging
    session puts the vehicle at a charger (``at_charger``).  The charging
    power limits come from the charger then.
    """
    out: dict[str, EvChargingAsset] = {}
    for spec in devices.values():
        if spec.category is not DeviceCategory.VEHICLE:
            continue
        p = spec.params
        curve = [
            ChargeCurvePoint(soc_pct=float(pt["soc_pct"]), efficiency=float(pt["efficiency"]))
            for pt in p.get("charge_curve") or []
        ] or [ChargeCurvePoint(80.0, 1.0), ChargeCurvePoint(100.0, 0.55)]
        out[spec.id] = EvChargingAsset(
            asset_id=spec.id,
            device_id="",
            label=spec.display_name,
            capacity_kwh=float(p["capacity_kwh"]),
            max_charge_kw=float(p.get("max_charge_kw", _DEFAULT_MAX_CHARGE_KW)),
            min_charge_kw=_DEFAULT_MIN_CHARGE_KW,
            charge_limit_soc_pct=float(p.get("charge_limit_soc_pct", 100.0)),
            charge_curve=curve,
            timezone=str(p.get("timezone", "Europe/Berlin")),
        )
    return out


def charger_limits(charger: DeviceSpec) -> tuple[float, float]:
    """``(min_power_kw, max_power_kw)`` of a charger."""
    p = charger.params
    return (
        float(p.get("min_power_kw", _DEFAULT_MIN_CHARGE_KW)),
        float(p.get("max_power_kw", _DEFAULT_MAX_CHARGE_KW)),
    )


def at_charger(
    vehicle: EvChargingAsset, charger: DeviceSpec, vehicle_max_kw: float | None = None
) -> EvChargingAsset:
    """*vehicle* charging at *charger*: its commands go to the charger, and
    the power limits are the charger's (capped by the vehicle's own
    ``max_charge_kw``, if set)."""
    min_kw, max_kw = charger_limits(charger)
    if vehicle_max_kw is not None:
        max_kw = min(max_kw, vehicle_max_kw)
    return replace(vehicle, device_id=charger.id, min_charge_kw=min_kw, max_charge_kw=max_kw)


def guest_asset(charger: DeviceSpec) -> EvChargingAsset:
    """Placeholder for an unknown car at *charger* (never planned)."""
    min_kw, max_kw = charger_limits(charger)
    return EvChargingAsset(
        asset_id=f"guest@{charger.id}", device_id=charger.id, label="Guest",
        capacity_kwh=_GUEST_CAPACITY_KWH, max_charge_kw=max_kw, min_charge_kw=min_kw,
    )


def resolve_active_goals(
    assets: list[EvChargingAsset],
    device_states: dict[str, DeviceState],
    weekly_plans: dict[str, dict[int, EvWeeklyTarget]],
    day_overrides: dict[str, dict[date, EvDayOverride]],
    now: datetime | None = None,
    overdue_dismissed: dict[str, date] | None = None,
    feasibility_margin: float = FEASIBILITY_MARGIN,
    plugged_since: dict[str, datetime | None] | None = None,
    keep_met: set[str] | frozenset[str] = frozenset(),
    car_days: Mapping[str, CarDays | None] | None = None,
) -> list[EvChargingGoal]:
    """Compute an ``EvChargingGoal`` for every asset that has an active target.

    Parameters
    ----------
    assets:
        Parsed asset configs.
    device_states:
        Latest state per device (from the registry).
    weekly_plans:
        DB-backed weekly plan per asset: asset_id → {iso_weekday → target}.
    day_overrides:
        Dated overrides/skips per asset: asset_id → {local_date → override}.
    now:
        Override "now" for testing.  Defaults to ``datetime.now(UTC)``.
    overdue_dismissed:
        asset_id → local date whose target was already met. Written here
        (mutated in place) the moment today's target is reached, so SoC
        dropping afterwards — the car being driven — doesn't resurrect that
        deadline as overdue.
    feasibility_margin:
        Safety buffer passed to ``build_goal_from_parts`` — see there.
        Overridable via ``controller.ev_feasibility_margin`` in config.yaml.
    plugged_since:
        asset_id → when the car was plugged in (None = unplugged / not yet
        seen), tracked by the charging sessions (``Application._on_session_changes``). A missed
        deadline is only caught up at full power if the car was plugged in
        when it passed and has stayed plugged in since: a deadline that
        passed while the car was away — unplugged the evening before, driven
        off before the deadline, or during a container restart — is left
        behind, and the car follows the next scheduled target on replug.
        ``None`` (the argument itself) disables the gate, e.g. in tests.
    keep_met:
        asset_ids that keep a goal (nothing left to charge) when the SoC is
        at or above the target already, while plugged in: cars that plan
        with their learned driving habits may still charge ahead for the
        next days before the deadline.
    car_days:
        asset_id → the car's day types and their target templates
        (``CarDays``); a car without one follows its weekly plan.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    # NOTE: `or {}` would silently swap out an empty-but-real dict for a new
    # throwaway one, breaking the in-place mutation below (dismissing
    # today's target) exactly when it matters most — a fresh dict early on.
    if overdue_dismissed is None:
        overdue_dismissed = {}

    goals: list[EvChargingGoal] = []
    for asset in assets:
        # The charger's state (with the vehicle's SoC laid over it) while the
        # vehicle is at a charger; away, only the vehicle's own SoC is known.
        state = device_states.get(asset.device_id) if asset.device_id else None
        connected = state is not None and state.available
        soc_state = state if state is not None else device_states.get(asset.asset_id)
        current_soc = (soc_state.soc_pct or 0.0) if soc_state is not None else 0.0

        # If today's own target is already met, dismiss today for the
        # overdue catch-up right now — regardless of whether the deadline
        # has passed yet, and regardless of what _resolve_target ends up
        # returning (once satisfied, it may already have rolled over to a
        # later day's target, which must not be dismissed instead). This
        # matters because a car can meet its target early (e.g. finishes
        # charging before the deadline), then get driven — dropping SoC
        # back below that same target — without ever going "overdue" in
        # the first place, so the unplug-triggered dismissal in
        # Application._check_force_charge_reset never has an overdue goal
        # to act on. Without this, coming home later the same day resumes
        # a forced full-power charge toward a deadline that was already met.
        tz = asset_zoneinfo(asset)
        today_local = now.astimezone(tz).date()
        days = (car_days or {}).get(asset.asset_id)
        today_target = effective_day_target(
            weekly_plans.get(asset.asset_id, {}), day_overrides.get(asset.asset_id, {}), today_local,
            days,
        )
        if today_target is not None:
            today_soc, _today_hhmm, _today_source = today_target
            if current_soc >= today_soc:
                overdue_dismissed[asset.asset_id] = today_local

        target_info = _resolve_target(
            asset,
            weekly_plans.get(asset.asset_id, {}),
            day_overrides.get(asset.asset_id, {}),
            now,
            current_soc,
            overdue_dismissed.get(asset.asset_id),
            catch_up_if_plugged_since=(
                _ALWAYS if plugged_since is None else plugged_since.get(asset.asset_id)
            ),
            days=days,
        )
        if target_info is None:
            # No schedule: include connected EV as PV-only absorber so the plan
            # shows estimated surplus charging with real kW values.
            if connected:
                goals.append(build_goal_from_parts(
                    asset_id=asset.asset_id,
                    device_id=asset.device_id,
                    capacity_kwh=asset.capacity_kwh,
                    max_charge_kw=asset.max_charge_kw,
                    min_charge_kw=asset.min_charge_kw,
                    charge_limit_soc_pct=asset.charge_limit_soc_pct,
                    target_soc_pct=asset.charge_limit_soc_pct,
                    target_by=now + timedelta(hours=168),  # far future — no deadline
                    charge_curve=asset.charge_curve,
                    current_soc_pct=current_soc,
                    connected=connected,
                    pv_only=True,
                    power_curve=asset.power_curve,
                ))
            continue

        target_soc, target_by, overdue = target_info

        # Skip if already at target
        if current_soc >= target_soc and not (connected and asset.asset_id in keep_met):
            _log.debug("Asset %r: SoC %.0f%% ≥ target %.0f%% — no goal needed",
                       asset.asset_id, current_soc, target_soc)
            continue

        goal = build_goal_from_parts(
            asset_id=asset.asset_id,
            device_id=asset.device_id,
            capacity_kwh=asset.capacity_kwh,
            max_charge_kw=asset.max_charge_kw,
            min_charge_kw=asset.min_charge_kw,
            charge_limit_soc_pct=asset.charge_limit_soc_pct,
            target_soc_pct=target_soc,
            target_by=target_by,
            charge_curve=asset.charge_curve,
            current_soc_pct=current_soc,
            connected=connected,
            now=now,
            overdue=overdue,
            feasibility_margin=feasibility_margin,
            power_curve=asset.power_curve,
        )
        if goal.overdue:
            _log.warning(
                "Asset %r: missed target_by %s (still %.0f%% of %.0f%%) — "
                "forcing full power until reached or unplugged",
                asset.asset_id, target_by.isoformat(), current_soc, target_soc,
            )
        elif goal.infeasible:
            _log.warning(
                "Asset %r: target of %.0f%% by %s is no longer reachable at "
                "max power from %.0f%% — forcing full power now",
                asset.asset_id, target_soc, target_by.isoformat(), current_soc,
            )
        goals.append(with_day_type(goal, days, tz))

    return goals


def with_day_type(goal: EvChargingGoal, days: CarDays | None, tz: ZoneInfo) -> EvChargingGoal:
    """*goal* with the day type of its target's day, and the journey whose
    target it is (for the explanation)."""
    if days is None:
        return goal
    day = goal.target_by.astimezone(tz).date()
    found = days.day_type(day)
    if found is not None:
        goal = replace(goal, target_day_type=found.describe())
    journey = days.journey(day)
    if journey is not None and journey.departure == goal.target_by.astimezone(tz) \
            and abs((journey.target_soc_pct or 0.0) - goal.target_soc_pct) < 0.05:
        goal = replace(goal, target_journey=journey.note())
    return goal


def asset_zoneinfo(asset: EvChargingAsset) -> ZoneInfo:
    """The asset's local timezone (falls back to UTC on bad config)."""
    try:
        return ZoneInfo(asset.timezone)
    except ZoneInfoNotFoundError:
        _log.warning("Asset %r: unknown timezone %r — using UTC", asset.asset_id, asset.timezone)
        return ZoneInfo("UTC")


def effective_day_target(
    weekly: dict[int, EvWeeklyTarget],
    overrides: dict[date, EvDayOverride],
    day: date,
    days: CarDays | None = None,
) -> tuple[float, str, str] | None:
    """Effective target for one local calendar date.

    Returns ``(target_soc_pct, target_by "HH:MM", source)`` where source is
    ``"override"``, ``"journey"``, ``"day_type"`` or ``"weekly"``, or
    ``None`` when the day has no target (skipped, weekday disabled, nothing
    planned, its day type's template says no deadline, or the car is away).

    Precedence: the day override, then a journey departing that day (its
    computed target by its departure, ``core/ev/journeys``), then the template
    of the day's type (*days*; ``weekly`` defers to the weekly plan), then
    the weekly plan.  On a day the car is away (*days*' ``away_days``) there
    is no weekly target: only an override or a template's own target.
    """
    ov = overrides.get(day)
    if ov is not None and ov.skip:
        return None

    wt = weekly.get(day.isoweekday())
    base: tuple[float, str, str] | None = (
        (wt.target_soc_pct, wt.target_by, "weekly") if wt is not None and wt.enabled else None
    )
    day_type = days.day_type(day) if days is not None else None
    away = days is not None and day in days.away_days
    if away:
        base = None
    template = days.templates.get(day_type.type) if days is not None and day_type is not None else None
    if away and day_type is not None and day_type.type != AWAY:
        template = days.templates.get(AWAY) if days is not None else None
    if template is not None and template.mode == "none":
        base = None
    elif (template is not None and template.mode == "target"
          and template.target_soc_pct is not None and template.target_by):
        base = (template.target_soc_pct, template.target_by, "day_type")
    journey = days.journey(day) if days is not None else None
    if journey is not None and journey.target_soc_pct is not None:
        base = (journey.target_soc_pct, journey.hhmm, "journey")

    if ov is not None:
        soc = ov.target_soc_pct
        hhmm = ov.target_by
        # Fall back to the day type's or the weekly row for whichever half is unset
        fallback = base or ((wt.target_soc_pct, wt.target_by, "weekly")
                            if wt is not None and wt.enabled else None)
        if soc is None and fallback is not None:
            soc = fallback[0]
        if hhmm is None and fallback is not None:
            hhmm = fallback[1]
        if soc is not None and hhmm is not None:
            return soc, hhmm, "override"
        return None

    return base


def _resolve_target(
    asset: EvChargingAsset,
    weekly: dict[int, EvWeeklyTarget],
    overrides: dict[date, EvDayOverride],
    now: datetime,
    current_soc: float,
    dismissed_day: date | None = None,
    catch_up_if_plugged_since: datetime | None | object = None,
    days: CarDays | None = None,
) -> tuple[float, datetime, bool] | None:
    """Return the next (target_soc_pct, target_by UTC, overdue) deadline, or None.

    Walks forward from today (asset-local): the first day whose effective
    target has a deadline still in the future wins.  Skipped days and
    already-passed deadlines are stepped over — except *today's* deadline:
    if it has already passed but ``current_soc`` hasn't reached the target
    yet, it is returned anyway (``overdue=True``) so the caller keeps
    forcing the car toward today's target instead of silently rolling over
    to the next scheduled day.  This naturally stops at local midnight, once
    "today" advances past the missed deadline's date — or sooner, if
    *dismissed_day* (today's target was already met once) matches: the
    catch-up is then skipped and the walk moves on to the next scheduled
    day.

    *catch_up_if_plugged_since* is the car's plug-in time: the overdue
    catch-up only applies if it is at or before the missed deadline (the car
    was plugged in when it passed). ``None`` = not plugged in / unknown → no
    catch-up; ``_ALWAYS`` disables the check.
    """
    tz = asset_zoneinfo(asset)
    now_local = now.astimezone(tz)

    for days_ahead in range(8):
        day = (now_local + timedelta(days=days_ahead)).date()
        target = effective_day_target(weekly, overrides, day, days)
        if target is None:
            continue

        soc, hhmm, _source = target
        h, m = _parse_hhmm(hhmm)
        deadline_local = datetime(day.year, day.month, day.day, h, m, tzinfo=tz)
        if deadline_local <= now_local:
            deadline_utc = deadline_local.astimezone(timezone.utc)
            plugged_at_deadline = catch_up_if_plugged_since is _ALWAYS or (
                isinstance(catch_up_if_plugged_since, datetime)
                and catch_up_if_plugged_since <= deadline_utc
            )
            if (days_ahead == 0 and current_soc < soc and day != dismissed_day
                    and plugged_at_deadline):
                return soc, deadline_utc, True
            continue

        return soc, deadline_local.astimezone(timezone.utc), False

    return None


def build_journey(
    weekly: dict[int, EvWeeklyTarget],
    overrides: dict[date, EvDayOverride],
    habits: DrivingHabits,
    tz: ZoneInfo,
    *,
    start: datetime,
    after: datetime,
    end: datetime,
    charge_limit_soc_pct: float,
    reserve_soc_pct: float = 20.0,
    quantile: int = 80,
    rarely_plugged_below: float = RARELY_PLUGGED_BELOW,
    days: CarDays | None = None,
) -> EvJourney:
    """What a car is expected to do between *start* and *end*: its trips,
    from its learned driving habits, and its targets after *after* (the
    deadline of its next target).

    A weekday with a learned departure and arrival is a trip that uses the
    weekday's energy (the *quantile*-th percentile); a day without them, or
    whose departure has passed while the car is at home, has none.  A trip
    never starts before the target of its day is due: the target's time is
    when the car is needed.  After a trip the car is taken to be plugged in,
    unless it rarely is on that weekday (a share of evenings below
    *rarely_plugged_below*) and no target is due before it leaves again:
    counting on a cheaper night that then cannot be used costs less than
    charging for it up front at a higher price every time.  Each target keeps
    its own SoC, also above the charge limit: the plan charges the part
    above the limit as a top-off just before it is due
    (``assets/ev.later_topoffs``), and nothing above the limit earlier
    (``journey_soc_pct``).

    With day types (*days*) each date's trip is that of its day type
    (``DrivingHabits.habit_on``): no trip on a public holiday or a day off
    without learned driving, and targets follow the day type's template.
    A journey (``core/ev/journeys``) is one trip from its departure until it is
    back, down to the reserve; the days it is away have no learned trip.  A
    period away whose use is unknown (away days, a journey without a
    distance) ends the journey there: the car is gone, and nothing after it
    is planned for until it is back.
    """
    first_day = start.astimezone(tz).date()
    last_day = end.astimezone(tz).date()
    deadlines: dict[date, tuple[datetime, float]] = {}
    day = first_day
    while day <= last_day:
        found = effective_day_target(weekly, overrides, day, days)
        if found is not None:
            soc, hhmm, _source = found
            h, m = _parse_hhmm(hhmm)
            by = datetime(day.year, day.month, day.day, h, m, tzinfo=tz).astimezone(UTC)
            deadlines[day] = (by, soc)
        day += timedelta(days=1)

    raw: list[tuple[datetime, datetime, float, float, str | None]] = []
    planned: list[EvTrip] = []
    # Away: a journey with a target is a trip down to the reserve; a period
    # whose use is unknown (away days, a journey without a distance) ends
    # what the plan can count on: the car is gone from then on.
    for period in (days.away if days is not None else []):
        leave = period.leave.astimezone(UTC)
        if not start < leave < end:
            continue
        journey = days.journey(period.first) if days is not None else None
        if journey is not None and period.leave == journey.departure:
            back = min(period.back.astimezone(UTC), end)
            if back > leave:
                planned.append(EvTrip(depart=leave, arrive=back, use_kwh=round(journey.use_kwh, 3),
                                      plugged=True, what=journey.note()))
            continue
        planned.append(EvTrip(depart=leave, arrive=end, use_kwh=0.0, plugged=False,
                              what="the days it is away"))
        end = leave
        last_day = leave.astimezone(tz).date()
        deadlines = {d: v for d, v in deadlines.items() if v[0] <= leave}
        break
    gone = [(t.depart, t.arrive) for t in planned]
    day = first_day
    while day <= last_day:
        day_type = days.day_type(day) if days is not None else None
        habit = habits.habit_on(day, day_type.type if day_type is not None else None)
        if days is not None and (day in days.away_days or day in days.journeys):
            habit = None
        day += timedelta(days=1)
        if habit is None or not habit.departure or not habit.arrival:
            continue
        this = day - timedelta(days=1)
        dh, dm = _parse_hhmm(habit.departure)
        ah, am = _parse_hhmm(habit.arrival)
        depart = datetime(this.year, this.month, this.day, dh, dm, tzinfo=tz).astimezone(UTC)
        arrive = datetime(this.year, this.month, this.day, ah, am, tzinfo=tz).astimezone(UTC)
        if this in deadlines:
            depart = max(depart, deadlines[this][0])
        if depart <= start or arrive <= depart or depart >= end:
            continue
        if any(lo < arrive and depart < hi for lo, hi in gone):
            continue
        raw.append((depart, arrive, max(0.0, habit.need_kwh(quantile)), weekday_plug_share(habit),
                    day_type.describe() if day_type is not None else None))

    targets = tuple(
        EvLaterTarget(by=by, soc_pct=soc)
        for by, soc in sorted(deadlines.values()) if after < by <= end
    )
    trips: list[EvTrip] = []
    departs = sorted([r[0] for r in raw] + [t.depart for t in planned])
    for depart, arrive, use, share, described in raw:
        leaves_again = next((d for d in departs if d > depart), end)
        wanted = any(arrive < t.by <= leaves_again for t in targets) or arrive < after <= leaves_again
        trips.append(EvTrip(
            depart=depart, arrive=arrive, use_kwh=round(use, 3),
            plugged=wanted or share >= rarely_plugged_below, day_type=described,
        ))
    trips = sorted(trips + planned, key=lambda t: t.depart)
    return EvJourney(trips=tuple(trips), targets=targets, reserve_soc_pct=reserve_soc_pct,
                     charge_limit_soc_pct=charge_limit_soc_pct)


def journey_soc_pct(
    journey: EvJourney, after: datetime, capacity_kwh: float, charge_limit_soc_pct: float,
) -> float:
    """The most SoC worth having at *after* (the deadline of the next
    target) for what the journey holds: enough to reach every later target
    and to come home from every trip with the reserve, without charging in
    between.  At most the charge limit; 0 when the journey asks for nothing."""
    if capacity_kwh <= 0:
        return 0.0
    used = 0.0
    events: list[tuple[datetime, float, float]] = []   # (when, SoC wanted then, use until then)
    for trip in journey.trips:
        if trip.arrive <= after:
            continue
        used += trip.use_kwh
        events.append((trip.arrive, journey.reserve_soc_pct, used))
    need = 0.0
    for target in journey.targets:
        before = max((u for when, _soc, u in events if when <= target.by), default=0.0)
        need = max(need, target.soc_pct + before / capacity_kwh * 100.0)
    for _when, soc, u in events:
        if u > 0:
            need = max(need, soc + u / capacity_kwh * 100.0)
    return min(charge_limit_soc_pct, need)


def upcoming_days(
    asset: EvChargingAsset,
    weekly: dict[int, EvWeeklyTarget],
    overrides: dict[date, EvDayOverride],
    now: datetime | None = None,
    days: int = 7,
    car_days: CarDays | None = None,
) -> list[dict[str, Any]]:
    """Effective plan for the next *days* local calendar days (UI strip).

    Each entry: ``{date, weekday, source, target_soc_pct, target_by,
    deadline_utc, passed, day_type, away, journey}`` — source is "weekly" |
    "day_type" | "journey" | "override" | "skip" | "none"; passed marks
    deadlines already behind us (today, after the deadline); day_type is the
    day's type and where it came from (``DayType.to_dict``), None without
    one; away: the car is gone that day; journey: the journey departing that
    day (``core/ev/journeys.Journey.to_dict``), complete or not.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    tz = asset_zoneinfo(asset)
    now_local = now.astimezone(tz)

    result: list[dict[str, Any]] = []
    for days_ahead in range(days):
        day = (now_local + timedelta(days=days_ahead)).date()
        ov = overrides.get(day)
        target = effective_day_target(weekly, overrides, day, car_days)
        day_type = car_days.day_type(day) if car_days is not None else None

        entry: dict[str, Any] = {
            "date": day.isoformat(),
            "weekday": day.isoweekday(),
            "source": "none",
            "target_soc_pct": None,
            "target_by": None,
            "deadline_utc": None,
            "passed": False,
            "day_type": day_type.to_dict() if day_type is not None else None,
            "away": car_days is not None and day in car_days.away_days,
            "journey": (car_days.journeys[day].to_dict()
                        if car_days is not None and day in car_days.journeys else None),
        }
        if ov is not None and ov.skip:
            entry["source"] = "skip"
        elif target is not None:
            soc, hhmm, source = target
            h, m = _parse_hhmm(hhmm)
            deadline_local = datetime(day.year, day.month, day.day, h, m, tzinfo=tz)
            entry.update({
                "source": source,
                "target_soc_pct": soc,
                "target_by": hhmm,
                "deadline_utc": deadline_local.astimezone(timezone.utc).isoformat(),
                "passed": deadline_local <= now_local,
            })
        result.append(entry)
    return result


def _parse_hhmm(s: str) -> tuple[int, int]:
    """Parse "HH:MM" → (hour, minute)."""
    parts = s.split(":")
    return int(parts[0]), int(parts[1])
