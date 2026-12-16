"""The bridge between the saving and the two grid bills.

Every slot records the saving (uncontrolled cost − real cost), both grid
bills and what the real house holds beyond the uncontrolled one at what it
cost (``SavingsSlot.position``).  Over any span of slots::

    saving = (uncontrolled bill − real bill)
             + change of the position
             + (uncontrolled wear − real wear)

The saving costs energy when it is used, the bills when it is bought: what
the real house bought ahead is on its bill but not yet in its cost, and the
battery wear is a cost on no bill.  Whatever the accounting changes without
booking it (a reset after a data gap, the battery readings' drift beyond the
model, housekeeping at a battery limit) shows as the *residual*.  A large
residual at one slot boundary is energy that disappeared from one house.

Rows are those of ``SqliteStorageBackend.query_savings_slots`` (with the
wear of older slots added, ``real_wear_eur`` / ``uncontrolled_wear_eur``).
A row recorded before the position was (``detail["position"]``) gets it
from what it does record: the batteries' ledger values and the cost of what
each car and device held.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .savings import SlotCorrection

__all__ = [
    "BRIDGE_TOLERANCE_EUR", "DROPPED_AT_RECOMPUTE", "Bridge", "PastSession", "bill_bridge",
    "dropped_positions", "row_position",
]

BRIDGE_TOLERANCE_EUR = 0.05
"""Residual of a span without unbooked changes (rounding of the recorded
figures)."""

DROPPED_MIN_KWH = 0.5
"""Smallest car position ``dropped_positions`` books."""

DROPPED_AT_RECOMPUTE = "car position dropped at the start of a recompute"
"""Note of a correction ``dropped_positions`` books (``SlotCorrection.note``)."""

_PRICE_LOOKAHEAD = timedelta(days=2)


@dataclass(frozen=True)
class Bridge:
    """The bridge over a span of slots (€)."""

    saving: float
    bill_difference: float
    """Uncontrolled bill − real bill."""
    held_change: float
    """Change of what the real house holds beyond the uncontrolled one, at cost."""
    wear_difference: float
    """Uncontrolled wear − real wear."""

    @property
    def residual(self) -> float:
        """What the saving has that the bills, the held energy and the wear
        do not explain (0 when nothing went unbooked)."""
        return self.saving - self.bill_difference - self.held_change - self.wear_difference

    def to_dict(self) -> dict[str, float]:
        return {
            "saving": round(self.saving, 4), "bill_difference": round(self.bill_difference, 4),
            "held_change": round(self.held_change, 4),
            "wear_difference": round(self.wear_difference, 4),
            "residual": round(self.residual, 4),
        }


def row_position(row: Mapping[str, Any]) -> float:
    """What the real house held beyond the uncontrolled one at the end of
    the slot of *row*, at cost (€)."""
    detail = row.get("detail") or {}
    if detail.get("position") is not None:
        return float(detail["position"])
    stored = row.get("stored_detail") or {}
    total = 0.0
    for house, sign in (("real", 1.0), ("uncontrolled", -1.0)):
        total += sign * (sum((stored.get(f"{house}_value") or {}).values())
                         - sum((stored.get(f"{house}_wear") or {}).values()))
    for entry in (row.get("held") or {}).values():
        if entry.get("kind") in ("car", "device"):
            total += float(entry.get("open_eur", entry.get("cost_eur")) or 0.0)
        elif entry.get("kind") == "batteries":
            total += float(entry.get("open_eur") or 0.0)   # set aside, not booked
    return total


def _wear(row: Mapping[str, Any], house: str) -> float:
    key = "real_wear_eur" if house == "real" else "uncontrolled_wear_eur"
    if key in row:
        return float(row[key] or 0.0)
    return float(((row.get("detail") or {}).get("wear") or {}).get(house) or 0.0)


def bill_bridge(rows: Sequence[Mapping[str, Any]], before: Mapping[str, Any] | None = None) -> Bridge:
    """The bridge over *rows* (consecutive slots, oldest first).  *before*:
    the row of the slot before the first (None: the first slot ever, when
    both houses started level)."""
    if not rows:
        return Bridge(0.0, 0.0, 0.0, 0.0)
    start = row_position(before) if before is not None else 0.0
    return Bridge(
        saving=sum(r["uncontrolled_cost"] - r["real_cost"] for r in rows),
        bill_difference=sum(r["uncontrolled_bill"] - r["real_bill"] for r in rows),
        held_change=row_position(rows[-1]) - start,
        wear_difference=sum(_wear(r, "uncontrolled") - _wear(r, "real") for r in rows),
    )


@dataclass(frozen=True)
class PastSession:
    """A recorded charging session (``vehicle_sessions``)."""

    charger_id: str
    vehicle_id: str | None
    plugged_at: datetime
    ended_at: datetime | None

    def covers(self, moment: datetime) -> bool:
        return self.plugged_at <= moment and (self.ended_at is None or moment < self.ended_at)


def dropped_positions(
    rows: Sequence[Mapping[str, Any]],
    step: timedelta,
    sessions: Sequence[PastSession],
) -> list[SlotCorrection]:
    """Corrections that book what a car held ahead where an earlier
    recompute started its window and dropped it.

    Such a recompute started the uncontrolled car level with the real one:
    from one slot to the next (no time between them, so no reset after a
    gap), what the car held ahead is gone, with nothing the cars charged to
    explain it, and the car's count starts again from what it charged in
    the new slot.  The car's entry is followed by its charger in a session
    (a car identified during it moves from the charger's key to its
    vehicle's) and by its vehicle between sessions.  A carry is not taken
    for dropped in a slot in which the car plugs in again: plugging in can
    cut it back to what the car holds (``set_ev_goal``'s *held_kwh*).

    The uncontrolled car buys the dropped kWh, the real car's held energy is
    matched at what it cost; booked in the first slot after the boundary.
    The price is that of the slots in which the uncontrolled car of the
    session (for what a car carried: of its next session) did charge, up to
    two days on; without one, the slot's own.  A boundary already booked
    (``detail["booked"]``) is left as it is.
    """
    out: list[SlotCorrection] = []
    full_h = step.total_seconds() / 3600.0
    for i in range(1, len(rows)):
        prev, cur = rows[i - 1], rows[i]
        start = cur["slot_start"]
        if (start - prev["slot_start"] != step or (prev.get("hours") or 0.0) < 0.95 * full_h
                or not prev.get("held") or cur.get("held") is None):
            continue
        booked = (cur.get("detail") or {}).get("booked") or []
        if any(b.get("note") == DROPPED_AT_RECOMPUTE for b in booked):
            continue
        evs = (cur.get("detail") or {}).get("evs") or {}
        for entry in prev["held"].values():
            if entry.get("kind") != "car" or (entry.get("kwh") or 0.0) < DROPPED_MIN_KWH:
                continue
            charger = entry.get("charger_id")
            vehicle = entry.get("vehicle_id")
            now = _following(cur["held"], charger, vehicle)
            now_kwh = float(now.get("kwh") or 0.0)
            if charger is not None:
                # In a session: it goes on across the boundary.
                if not any(s.charger_id == charger and s.covers(prev["slot_start"])
                           and s.covers(start + step) for s in sessions):
                    continue
                charged = evs.get(charger) or {}
                own = float(charged.get("real_kwh") or 0.0) - float(charged.get("unc_kwh") or 0.0)
                expected = entry["kwh"] + own
                if abs(now_kwh - own) > 0.05 or expected - now_kwh < DROPPED_MIN_KWH:
                    continue
                dropped = min(expected - now_kwh, entry["kwh"])
                session = next(s for s in sessions if s.charger_id == charger and s.covers(start))
            else:
                # Carried between sessions: constant until its next session.
                if now.get("charger_id") is not None or entry["kwh"] - now_kwh < DROPPED_MIN_KWH:
                    continue
                if vehicle is None or any(
                        s.vehicle_id == vehicle
                        and (s.covers(start) or start <= s.plugged_at < start + step)
                        for s in sessions):
                    continue
                dropped = entry["kwh"] - now_kwh
                session = min(
                    (s for s in sessions if s.vehicle_id == vehicle and s.plugged_at >= start),
                    key=lambda s: s.plugged_at, default=None,
                )
                if session is None:
                    continue
                charger = session.charger_id
            cost = float(entry.get("cost_eur") or 0.0) * dropped / entry["kwh"]
            price = _charging_price(rows[i:], session, start + _PRICE_LOOKAHEAD)
            if price is None:
                price = cur.get("import_price")
            if price is None:
                continue
            out.append(SlotCorrection(
                start=start, uncontrolled_ev_kwh=dropped, uncontrolled_cost=dropped * price,
                real_cost=cost, component=charger, note=DROPPED_AT_RECOMPUTE,
            ))
    return out


def _following(
    held: Mapping[str, Any], charger: str | None, vehicle: str | None
) -> Mapping[str, Any]:
    """The car entry of *held* that goes on from one on *charger* (in a
    session) or, between sessions, of *vehicle*; {} without one."""
    for e in held.values():
        if e.get("kind") != "car":
            continue
        if charger is not None and e.get("charger_id") == charger:
            return e
        if charger is None and vehicle is not None and e.get("vehicle_id") == vehicle:
            return e
    return {}


def _charging_price(
    rows: Sequence[Mapping[str, Any]], session: PastSession, until: datetime
) -> float | None:
    """kWh-weighted import price of the slots of *session* (up to *until*)
    in which its uncontrolled car charged."""
    kwh = eur = 0.0
    for row in rows:
        if row["slot_start"] >= until:
            break
        if not session.covers(row["slot_start"]) or row.get("import_price") is None:
            continue
        unc = float((((row.get("detail") or {}).get("evs") or {}).get(session.charger_id) or {})
                    .get("unc_kwh") or 0.0)
        if unc > 0:
            kwh += unc
            eur += unc * row["import_price"]
    return eur / kwh if kwh > 1e-9 else None
