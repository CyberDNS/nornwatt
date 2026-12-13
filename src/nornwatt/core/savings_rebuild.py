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
* Threshold devices are not simulated again: what each house's device did
  is taken from the recorded slots (energy spread evenly over the slot's
  buckets, ``HistoryBucket.devices``) and booked on the recomputed flows, so
  its kWh are priced with what each house's batteries really held then.  A
  slot without such a record keeps the component booked for it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .savings import (
    _MAX_GAP_S,
    DeviceLive,
    EvLive,
    LiveSample,
    SavingsSlot,
    SavingsTracker,
)

__all__ = [
    "HistoryBucket", "RebuildSession", "charged_on_its_own", "rebuild_slots", "session_goals",
]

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


def rebuild_slots(
    tracker: SavingsTracker,
    buckets: Sequence[HistoryBucket],
    sessions: Sequence[RebuildSession],
    bucket: timedelta,
    max_kw: Mapping[str, float],
    goals: Mapping[str, Sequence[tuple[datetime, Mapping[str, Any]]]] | None = None,
    held_values: Sequence[tuple[datetime, Mapping[str, Any]]] | None = None,
) -> list[SavingsSlot]:
    """Run *tracker* (fresh, with the baseline to apply) over *buckets*,
    oldest first; returns the closed slots.  The tracker is left as the
    accounting stands at the end of the last bucket, ready to go on live.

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
    """
    tracker._max_gap_s = bucket.total_seconds() * 1.5
    live_regulation, tracker.regulation_error = tracker.regulation_error, "net"
    active: dict[str, RebuildSession | None] = {}
    slots: list[SavingsSlot] = []
    previous_end: datetime | None = None
    goals = goals or {}
    pending = {cid: sorted(g, key=lambda x: x[0]) for cid, g in goals.items()}
    values = sorted(held_values or (), key=lambda x: x[0])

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
        if previous_end is None or b.start - previous_end > bucket / 2:
            slots += tracker.tick(sample(b, b.start))      # after a gap: start level, book nothing
        slots += tracker.tick(sample(b, b.start + bucket))
        previous_end = b.start + bucket
    tracker._max_gap_s = _MAX_GAP_S   # back to live samples
    tracker.regulation_error = live_regulation
    return slots
