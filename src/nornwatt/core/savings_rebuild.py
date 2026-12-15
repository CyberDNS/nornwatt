"""Recompute past savings from the 5-minute history (#170).

When the baseline of the savings accounting changes (what the uncontrolled
house does), the slots already recorded were made against the old one, and
totals across the change would mix both.  The measurements of the last days
are still there, per 5 minutes, so both houses can be run again over them:
``rebuild_slots`` feeds them to a fresh ``SavingsTracker`` as it would have
seen them live.

What differs from the live accounting (which books every control tick):

* 5-minute means: import and export within a bucket are netted, and a
  battery or car that ran for part of a bucket counts with its mean power.
* A car's goals come from the recorded plans where they reach (``goals``:
  each plan's goal, given at the time the plan was made, as live).  For an
  older session the goal is taken from what happened: the energy the car
  charged in the session, due at the plan's time of the day it left
  (``RebuildSession``); without a vehicle such a session has no energy
  charged ahead.  A session that ends is closed as live
  (``SavingsTracker.close_ev_session``): an early unplug is recalculated
  (corrections to the rebuilt slots, ``SavingsTracker.pop_corrections``),
  what the car charged ahead stays with it.
* What a regulating battery leaves at its meter (``core/regulation``) counts
  with its net only: import and export at the same time are netted in the
  real house's means, so the uncontrolled house is not charged for them.
* Whether a battery charged on its own (it calibrated its state of charge)
  is known per recorded slot, not per bucket: what the battery charged in
  any bucket of such a slot is mirrored onto the uncontrolled battery.  A
  slot recorded before such charges were recognised has no such record;
  ``charged_on_its_own`` finds them in the control execution log: the
  battery charged at a good part of its power against what it was sent.
* Both houses go on from the state the accounting had at the window's
  start (``start``): a stored checkpoint of it (``is_checkpoint``), or else
  what the last recorded slot before the window holds (``state_from_slot``).
  Nothing is started level there: what the real house held ahead (a car in
  the middle of a session, energy charged ahead, batteries holding more)
  stays to be compared, so the slots before the window and those in it add
  up (``core/savings_bridge``).
* Threshold devices are not simulated again: what each house's device did
  is taken from the recorded slots (energy spread evenly over the slot's
  buckets, ``HistoryBucket.devices``) and booked on the recomputed flows, so
  its kWh are priced with what each house's batteries really held then.  A
  slot without such a record keeps the component booked for it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from .savings import (
    _MAX_GAP_S,
    DeviceLive,
    DeviceSim,
    EvLive,
    EvSession,
    Ledger,
    LiveSample,
    SavingsSlot,
    SavingsState,
    SavingsTracker,
)

__all__ = [
    "CHECKPOINT_KEEP", "HistoryBucket", "RebuildSession", "charged_on_its_own", "is_checkpoint",
    "rebuild_slots", "session_goals", "state_from_slot",
]

CHECKPOINT_KEEP = timedelta(days=17)
"""Checkpoints of the accounting's state are kept this long: as far as the
5-minute history a recompute runs over reaches, and a margin."""


def is_checkpoint(at: datetime) -> bool:
    """Whether the accounting's state at *at* (a slot end) is kept as a
    checkpoint: each local midnight."""
    local = at.astimezone()
    return local.hour == 0 and local.minute == 0 and local.second == 0

OWN_CHARGE_POWER_SHARE = 0.5
"""A battery told not to charge that charges with at least this share of its
charging power for most of a slot does so on its own."""
OWN_CHARGE_TIME_SHARE = 0.6


@dataclass(frozen=True)
class HistoryBucket:
    """The site over one history bucket (means; energy = mean × bucket)."""

    start: datetime
    site_net_kw: float
    """Grid connection point: positive = import."""
    storage_kw: Mapping[str, float]
    stored_kwh: Mapping[str, float]
    """Stored energy per battery at the end of the bucket."""
    ev_kw: Mapping[str, float]
    """Charging power per charger."""
    secondary: Sequence[tuple[float, float]]
    """``(power_kw, price)`` per separately billed load."""
    import_price: float
    export_price: float
    pv_kw: float | None = None
    cost_basis: Mapping[str, float] = field(default_factory=dict)
    devices: Mapping[str, tuple[DeviceLive, DeviceLive]] = field(default_factory=dict)
    """Per threshold device ``(real, uncontrolled)``: mean power and the value
    at the end of the bucket, as recorded."""
    forced_charge: frozenset[str] = frozenset()
    """Batteries that charged on their own in the bucket's slot, as recorded
    (``SavingsSlot.forced_kwh``)."""
    mirrored: frozenset[str] = frozenset()
    """Batteries under a device self-test in the bucket's slot, as recorded
    (``SavingsSlot.mirrored_kwh``)."""


@dataclass(frozen=True)
class RebuildSession:
    """One past charging session and the goal the uncontrolled car gets."""

    charger_id: str
    plugged_at: datetime
    ended_at: datetime | None
    """None: still plugged in."""
    need_kwh: float | None = None
    """Energy the car had to get by *deadline*; None: no plan (the
    uncontrolled car charges like the real one)."""
    deadline: datetime | None = None

    def covers(self, moment: datetime) -> bool:
        return self.plugged_at <= moment and (self.ended_at is None or moment < self.ended_at)


def session_goals(
    sessions: Sequence[RebuildSession],
    energy: Mapping[str, Sequence[tuple[datetime, float]]],
    deadlines: Mapping[int, datetime | None],
) -> list[RebuildSession]:
    """Give each session its goal from what happened.

    *energy*: per charger ``(bucket start, kWh)``.  *deadlines*: per index
    into *sessions*, the planned time the car was charged for (None: no plan
    in that session).  The need is the energy the car charged from the
    plug-in to that time — what the plan demonstrably asked for at least.
    """
    out: list[RebuildSession] = []
    for index, session in enumerate(sessions):
        deadline = deadlines.get(index)
        if deadline is None:
            out.append(session)
            continue
        need = sum(
            kwh for start, kwh in energy.get(session.charger_id, ())
            if session.plugged_at <= start < deadline
        )
        out.append(RebuildSession(
            session.charger_id, session.plugged_at, session.ended_at,
            need_kwh=need if need > 0.05 else None, deadline=deadline if need > 0.05 else None,
        ))
    return out


def charged_on_its_own(
    execution: Sequence[Mapping[str, Any]],
    max_charge_kw: Mapping[str, float],
    step: timedelta,
) -> dict[datetime, frozenset[str]]:
    """Per slot start: the batteries that charged whatever they were sent.

    *execution*: rows of the control execution log (``slot_start`` as a
    datetime, ``device_id``, ``seconds``, ``setpoint_w``, ``measured_w``,
    ``observed``).  A battery counts when it was controlled, was sent no
    charge (a setpoint ≤ 0) and still charged with at least
    ``OWN_CHARGE_POWER_SHARE`` of its charging power, in a slot logged for
    at least ``OWN_CHARGE_TIME_SHARE`` of its length: a firmware calibration
    charge, as the Zendure's on 2026-12-05, before it was recognised live.
    """
    out: dict[datetime, set[str]] = {}
    for row in execution:
        limit_kw = max_charge_kw.get(row["device_id"])
        setpoint, measured = row.get("setpoint_w"), row.get("measured_w")
        if (not limit_kw or row.get("observed") or setpoint is None or measured is None
                or setpoint > 0
                or measured < OWN_CHARGE_POWER_SHARE * limit_kw * 1000.0
                or (row.get("seconds") or 0.0) < OWN_CHARGE_TIME_SHARE * step.total_seconds()):
            continue
        out.setdefault(row["slot_start"], set()).add(row["device_id"])
    return {start: frozenset(devices) for start, devices in out.items()}


def state_from_slot(
    row: Mapping[str, Any],
    sessions: Mapping[str, RebuildSession],
    goals: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[SavingsState, dict[str, float]]:
    """The accounting's state at the end of a recorded slot, for a recompute
    to go on from where no checkpoint of it is kept.

    *row*: the slot (``query_savings_slots``).  *sessions*: per charger the
    session that goes on across the slot's end (its goal as
    ``session_goals`` gives it).  *goals*: per charger the keyword arguments
    of the last ``set_ev_goal`` before (from the recorded plans).

    What the slot records is all there is: each battery's stored energy,
    ledger value and the wear in it in both houses (a slot recorded before
    the wear was: none, it then counts as energy cost); per car what the real one held beyond the uncontrolled one
    and what that cost, in its open session or carried; per threshold
    device the uncontrolled thermostat's value and the energy one house
    still has to catch up.  A session's energy counts from here, so the
    uncontrolled car owes what the real one held ahead plus what its goal
    asks for after.  Returns the state and the last measured value per
    threshold device (``SavingsTracker.resume``).
    """
    state = SavingsState()
    stored = row.get("stored_detail") or {}
    for house, ledgers in (("real", state.real), ("uncontrolled", state.unc)):
        values = stored.get(f"{house}_value") or {}
        wear = stored.get(f"{house}_wear") or {}
        for device_id, kwh in (stored.get(house) or {}).items():
            ledgers[device_id] = Ledger(float(kwh), float(values.get(device_id) or 0.0),
                                        wear_eur=float(wear.get(device_id) or 0.0))
    end = row["slot_start"] + timedelta(hours=float(row.get("hours") or 0.0))
    for device_id in state.unc:
        state.last_resync[device_id] = row["slot_start"].isoformat()

    held = row.get("held") or {}
    cars = {e.get("charger_id"): e for e in held.values()
            if e.get("kind") == "car" and e.get("charger_id") is not None}
    for charger_id, session in sessions.items():
        entry = cars.pop(charger_id, None) or {}
        goal = (goals or {}).get(charger_id) or {}
        ev = EvSession(plugged_at=session.plugged_at.isoformat(),
                       vehicle_id=entry.get("vehicle_id") or goal.get("vehicle_id"))
        _seed_queues(ev, float(entry.get("kwh") or 0.0), float(entry.get("cost_eur") or 0.0))
        deadline, after = None, None
        if goal:
            if goal.get("pv_only"):
                ev.mode = "pv_only"
            elif goal.get("remaining_kwh") is not None and goal.get("deadline") is not None:
                deadline, after = goal["deadline"], 0.0   # the next plan's goal tells the rest
        elif session.need_kwh is not None and session.deadline is not None:
            deadline, after = session.deadline, session.need_kwh
        if deadline is not None and after is not None:
            ev.mode = "deadline"
            ev.deadline = deadline.astimezone(UTC).isoformat()
            ev.need_kwh = max(ev.unc_kwh, ev.real_kwh + after)
            ev.deadline_passed = deadline <= end
        state.evs[charger_id] = ev
    # What a car carries between sessions (and the session's of a car that
    # left at the slot's end: it stays with the car, as at an unplug).
    for entry in [*cars.values(), *(e for e in held.values()
                                    if e.get("kind") == "car" and e.get("charger_id") is None)]:
        vehicle_id, kwh = entry.get("vehicle_id"), float(entry.get("kwh") or 0.0)
        if vehicle_id is not None and kwh > 0.01:
            state.ev_carry.setdefault(vehicle_id, []).append([kwh, float(entry.get("cost_eur") or 0.0)])

    values: dict[str, float] = {}
    for device_id, rec in ((row.get("detail") or {}).get("devices") or {}).items():
        sim = DeviceSim(value=rec.get("unc_value"), since=end.isoformat())
        entry = held.get(device_id) or {}
        if entry.get("kind") == "device":
            _seed_queues(sim, float(entry.get("kwh") or 0.0), float(entry.get("cost_eur") or 0.0))
        state.devices[device_id] = sim
        if rec.get("real_value") is not None:
            values[device_id] = float(rec["real_value"])
    return state, values


def _seed_queues(sim: EvSession | DeviceSim, kwh: float, cost: float) -> None:
    """Start a session's or device's count with the real side *kwh* ahead
    (− = behind) at a difference of *cost*."""
    if kwh > 1e-6:
        sim.real_kwh, sim.real_queue = kwh, [[kwh, cost]]
    elif kwh < -1e-6:
        sim.unc_kwh, sim.unc_queue = -kwh, [[-kwh, -cost]]


def rebuild_slots(
    tracker: SavingsTracker,
    buckets: Sequence[HistoryBucket],
    sessions: Sequence[RebuildSession],
    bucket: timedelta,
    max_kw: Mapping[str, float],
    goals: Mapping[str, Sequence[tuple[datetime, Mapping[str, Any]]]] | None = None,
    held_values: Sequence[tuple[datetime, Mapping[str, Any]]] | None = None,
    start: datetime | None = None,
    checkpoints: dict[datetime, dict[str, Any]] | None = None,
    keep: Callable[[datetime], bool] = is_checkpoint,
    forecasts: Sequence[tuple[datetime, datetime, Sequence[LiveSample]]] | None = None,
) -> list[SavingsSlot]:
    """Run *tracker* (with the baseline to apply) over *buckets*, oldest
    first; returns the closed slots.  The tracker is left as the accounting
    stands at the end of the last bucket, ready to go on live.

    *start*: the window's start, where *tracker* carries the state the
    accounting had (a checkpoint, ``state_from_slot``); None: a fresh
    tracker, both houses start level.  A car session the state has open
    and that goes on across *start* goes on as it is: its goal is in the
    state, recorded goals before *start* are not given again.

    *checkpoints*: filled with the state (``SavingsState.to_dict``) at each
    slot end *keep* keeps (``is_checkpoint``), as the replay had it.

    *max_kw*: charging power limit per charger.  A missing bucket is a gap:
    nothing is booked for it, as for a pause in the live accounting.

    *goals*: per charger ``(time, keyword arguments of set_ev_goal)``, oldest
    first, from the recorded plans.  Each is given once the replay reaches
    its time, if a session of that charger covers it; a session with such
    goals does without its own (``RebuildSession.need_kwh``).

    *held_values*: ``(time, keyword arguments of set_held_values)``: what a
    held kWh was expected to bring from that time on (the plan made then, or
    the fallback without one), given once the replay reaches its time, so
    the slots record the expected value of what they hold as live ones do.

    *forecasts*: ``(time, start, steps)`` of ``SavingsTracker.forecast`` of the plans
    made then: once the replay reaches a plan's time, after its held values,
    a car holding energy ahead is valued from the plan's forecast run from
    the replayed state, as live (``forecast_car_values``).
    """
    tracker._max_gap_s = bucket.total_seconds() * 1.5
    live_regulation, tracker.regulation_error = tracker.regulation_error, "net"
    active: dict[str, RebuildSession | None] = {}
    slots: list[SavingsSlot] = []
    previous_end: datetime | None = None
    goals = goals or {}
    pending = {cid: sorted(g, key=lambda x: x[0]) for cid, g in goals.items()}
    values = sorted(held_values or (), key=lambda x: x[0])
    plans = sorted(forecasts or (), key=lambda x: x[0])
    if start is not None:
        tracker.resume(at=start)
        previous_end = start
        for charger_id in max_kw:
            session = next((s for s in sessions if s.charger_id == charger_id and s.covers(start)), None)
            if session is not None and charger_id in tracker.state.evs:
                active[charger_id] = session
                pending[charger_id] = [g for g in pending.get(charger_id, []) if g[0] > start]
    step = timedelta(minutes=tracker._step_minutes)

    def tick(at: datetime, b: HistoryBucket) -> list[SavingsSlot]:
        done = tracker.tick(sample(b, at))
        if checkpoints is not None:
            for slot in done:
                if slot.start + step == at and keep(at):
                    checkpoints[at] = tracker.state.to_dict()
        return done

    def planned(session: RebuildSession) -> bool:
        return any(session.covers(at) for at, _ in goals.get(session.charger_id, ()))

    def sample(b: HistoryBucket, at: datetime) -> LiveSample:
        middle = b.start + bucket / 2
        ev: dict[str, EvLive] = {}
        for charger_id, limit in max_kw.items():
            session = next((s for s in sessions if s.charger_id == charger_id and s.covers(middle)), None)
            if session is not active.get(charger_id):
                # Another session than in the bucket before (or none any more).
                tracker.close_ev_session(charger_id, tracker._last_ts or at, limit, b.import_price)
                active[charger_id] = session
                if (session is not None and session.need_kwh is not None
                        and session.deadline is not None and not planned(session)):
                    tracker.set_ev_goal(charger_id, session.need_kwh, session.deadline)
            queue = pending.get(charger_id)
            while queue and queue[0][0] <= at:
                goal_at, args = queue.pop(0)
                if session is not None and session.covers(goal_at):
                    tracker.set_ev_goal(charger_id, **args)
            ev[charger_id] = EvLive(
                plugged=session is not None,
                power_kw=max(0.0, b.ev_kw.get(charger_id, 0.0)) if session is not None else 0.0,
                max_kw=limit,
            )
        return LiveSample(
            timestamp=at, site_net_kw=b.site_net_kw, storage_kw=dict(b.storage_kw),
            stored_kwh=dict(b.stored_kwh), ev=ev, secondary=list(b.secondary),
            import_price=b.import_price, export_price=b.export_price,
            cost_basis=dict(b.cost_basis), pv_kw=b.pv_kw,
            devices={d: real for d, (real, _unc) in b.devices.items()},
            uncontrolled_devices={d: unc for d, (_real, unc) in b.devices.items()},
            forced_charge=b.forced_charge,
            mirrored=b.mirrored,
        )

    for b in buckets:
        # A plan values what is held from the moment it is made, as live.
        while values and values[0][0] <= b.start:
            tracker.set_held_values(**values.pop(0)[1])
        plan = None
        while plans and plans[0][0] <= b.start:
            plan = plans.pop(0)
        if plan is not None:
            _at, plan_start, steps = plan
            if steps and tracker.holds_car_energy():
                tracker.forecast(plan_start, steps)
                tracker.set_held_values(car_forecast=tracker.forecast_car_values)
            else:
                tracker.set_held_values(car_forecast={})
        if previous_end is None or b.start - previous_end > bucket / 2:
            slots += tick(b.start, b)      # after a gap: start level, book nothing
        slots += tick(b.start + bucket, b)
        previous_end = b.start + bucket
    tracker._max_gap_s = _MAX_GAP_S   # back to live samples
    tracker.regulation_error = live_regulation
    return slots
