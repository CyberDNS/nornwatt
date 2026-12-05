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
* A car's charge plan of that day is not stored.  Its goal is taken from
  what happened: the energy the car charged in the session, due at the
  plan's time of the day it left (``RebuildSession``).
* What a regulating battery leaves at its meter (``core/regulation``) counts
  with its net only: import and export at the same time are netted in the
  real house's means, so the uncontrolled house is not charged for them.
* Whether a battery charged on its own (it calibrated its state of charge)
  is known per recorded slot, not per bucket: what the battery charged in
  any bucket of such a slot is mirrored onto the uncontrolled battery.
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

from .savings import (
    _MAX_GAP_S,
    DeviceLive,
    EvLive,
    LiveSample,
    SavingsSlot,
    SavingsTracker,
)

__all__ = ["HistoryBucket", "RebuildSession", "rebuild_slots", "session_goals"]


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


def rebuild_slots(
    tracker: SavingsTracker,
    buckets: Sequence[HistoryBucket],
    sessions: Sequence[RebuildSession],
    bucket: timedelta,
    max_kw: Mapping[str, float],
) -> list[SavingsSlot]:
    """Run *tracker* (fresh, with the baseline to apply) over *buckets*,
    oldest first; returns the closed slots.  The tracker is left as the
    accounting stands at the end of the last bucket, ready to go on live.

    *max_kw*: charging power limit per charger.  A missing bucket is a gap:
    nothing is booked for it, as for a pause in the live accounting.
    """
    tracker._max_gap_s = bucket.total_seconds() * 1.5
    live_regulation, tracker.regulation_error = tracker.regulation_error, "net"
    active: dict[str, RebuildSession | None] = {}
    slots: list[SavingsSlot] = []
    previous_end: datetime | None = None

    def sample(b: HistoryBucket, at: datetime) -> LiveSample:
        middle = b.start + bucket / 2
        ev: dict[str, EvLive] = {}
        for charger_id, limit in max_kw.items():
            session = next((s for s in sessions if s.charger_id == charger_id and s.covers(middle)), None)
            if session is not active.get(charger_id):
                # Another session than in the bucket before (or none any more).
                tracker.state.evs.pop(charger_id, None)
                active[charger_id] = session
                if session is not None and session.need_kwh is not None and session.deadline is not None:
                    tracker.set_ev_goal(charger_id, session.need_kwh, session.deadline)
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
        )

    for b in buckets:
        if previous_end is None or b.start - previous_end > bucket / 2:
            slots += tracker.tick(sample(b, b.start))      # after a gap: start level, book nothing
        slots += tracker.tick(sample(b, b.start + bucket))
        previous_end = b.start + bucket
    tracker._max_gap_s = _MAX_GAP_S   # back to live samples
    tracker.regulation_error = live_regulation
    return slots
