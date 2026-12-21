"""A car in both houses: its goal, the sessions and what is carried between them.

Part of ``SavingsTracker`` (``tracker.py``); ``self`` is that object.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .ledger import EvSession, slot_start
from .samples import LiveSample, SlotCorrection
from .state import _release


class EvSessionsMixin:
    """A car in both houses: its goal, the sessions and what is carried between them."""

    # -- charge plans -------------------------------------------------------

    def set_ev_goal(
        self,
        device_id: str,
        remaining_kwh: float | None,
        deadline: datetime | None,
        pv_only: bool = False,
        vehicle_id: str | None = None,
        held_kwh: float | None = None,
        room_kwh: float | None = None,
    ) -> None:
        """Tell the uncontrolled car what the real car's charge plan asks for.

        Called whenever the charging goal is re-evaluated, for plugged-in cars
        only.  ``remaining_kwh=None`` (no plan) lets the uncontrolled car
        charge like the real one.  *remaining_kwh* is what the real car still
        needs for the target, negative when it is above the target already:
        the uncontrolled car, which holds what the real car got beyond it
        less, charges up to the target, never what the real car charges
        beyond it.  *vehicle_id* (None: a guest) brings the energy that car
        got beyond the uncontrolled one in earlier sessions into this one.
        *held_kwh* (wall energy of the car's charge level) bounds what the
        real car can be ahead of the uncontrolled one: more than that has
        lost its use and is booked as a loss, oldest first.  *room_kwh* (wall
        energy from the car's charge level up to full) bounds the same for
        the uncontrolled car: what it holds beyond the real car beyond that
        has lost its use and is booked (what it paid for nothing).  A deadline
        that has passed when a new goal comes marks the session
        (``deadline_passed``).
        """
        ev = self.state.evs.setdefault(device_id, EvSession())
        if vehicle_id is not None and ev.vehicle_id is None:
            ev.vehicle_id = vehicle_id
        old_deadline = ev.deadline_dt() if ev.mode == "deadline" else None
        if old_deadline is not None and self._last_ts is not None and old_deadline <= self._last_ts:
            ev.deadline_passed = True
        if pv_only:
            ev.mode, ev.deadline = "pv_only", None
        elif remaining_kwh is None or deadline is None:
            ev.mode, ev.deadline = "follow", None
        else:
            ev.mode = "deadline"
            ev.deadline = deadline.astimezone(timezone.utc).isoformat()
            before = ev.matched_kwh
            carry = self.state.ev_carry.pop(ev.vehicle_id, None) if ev.vehicle_id else None
            if carry:
                kwh = sum(q[0] for q in carry)
                ev.real_queue[:0] = carry
                ev.real_kwh += kwh
                ev.carry_kwh += kwh
            carry = self.state.ev_unc_carry.pop(ev.vehicle_id, None) if ev.vehicle_id else None
            if carry:
                kwh = sum(q[0] for q in carry)
                ev.unc_queue[:0] = carry
                ev.unc_kwh += kwh
                ev.unc_carry_kwh += kwh
            matched = ev.matched_kwh - before
            if matched > 1e-12:
                # What one car carried in meets what the other got this session.
                r = _release(ev.real_queue, matched)
                self._book(device_id, r, _release(ev.unc_queue, matched), car=True)
            behind = ev.unc_kwh - ev.real_kwh
            if room_kwh is not None and behind > max(0.0, room_kwh) + 1e-9:
                excess = min(behind - max(0.0, room_kwh), sum(q[0] for q in ev.unc_queue))
                # More than the car could take: the uncontrolled car paid for nothing.
                self._book(device_id, 0.0, _release(ev.unc_queue, excess), car=True)
                ev.unc_kwh -= excess
                ev.unc_carry_kwh = max(0.0, ev.unc_carry_kwh - excess)
            ahead = ev.real_kwh - ev.unc_kwh
            if held_kwh is not None and ahead > max(0.0, held_kwh) + 1e-9:
                excess = min(ahead - max(0.0, held_kwh), sum(q[0] for q in ev.real_queue))
                # The energy is gone: what it cost is booked, a loss.
                self._book(device_id, _release(ev.real_queue, excess), 0.0, car=True)
                ev.real_kwh -= excess
                ev.carry_kwh = max(0.0, ev.carry_kwh - excess)
            # From the real car's count, not the uncontrolled one's: what that
            # car holds beyond it (also after a restart level) counts toward it.
            ev.need_kwh = max(0.0, ev.real_kwh + remaining_kwh)

    def _update_sessions(self, sample: LiveSample, previous: datetime) -> None:
        """Open a session at plug-in; close it at unplug."""
        for device_id, ev in sample.ev.items():
            if ev.plugged is True:
                session = self.state.evs.setdefault(device_id, EvSession())
                if session.plugged_at is None:
                    session.plugged_at = previous.isoformat()
                deadline = session.deadline_dt() if session.mode == "deadline" else None
                if deadline is not None and sample.timestamp >= deadline:
                    session.deadline_passed = True
            elif ev.plugged is False:
                self.close_ev_session(device_id, previous, ev.max_kw, sample.import_price)

    def close_ev_session(
        self, device_id: str, at: datetime, max_kw: float, price: float
    ) -> None:
        """End the session of charger *device_id*, the car left at *at*: an
        early unplug is recalculated (*max_kw*: the charger's power, *price*:
        the import price where no slot price is known), what the real car
        holds beyond the uncontrolled one stays with the car."""
        session = self.state.evs.pop(device_id, None)
        if session is not None:
            settled = self._settle_early_unplug(device_id, session, at, max_kw, price)
            self._keep_carry(device_id, session, settled)

    def _keep_carry(self, device_id: str, ev: EvSession, settled_kwh: float) -> None:
        """At unplug: what one car got beyond the other stays with the car
        (after *settled_kwh* the early-unplug recalculation matched), the
        real car's in ``ev_carry``, the uncontrolled car's in
        ``ev_unc_carry``; whatever else is left is booked
        (``_drop_session_queues``)."""
        if settled_kwh > 0:
            _release(ev.real_queue, settled_kwh)
        if ev.vehicle_id is not None:
            for queue, carries in ((ev.real_queue, self.state.ev_carry),
                                   (ev.unc_queue, self.state.ev_unc_carry)):
                kwh = sum(q[0] for q in queue)
                if kwh > 0.01:
                    # One entry per session: the kWh at their average cost.
                    carries.setdefault(ev.vehicle_id, []).append([kwh, sum(q[1] for q in queue)])
                    queue.clear()
            self._match_carries(device_id, ev.vehicle_id)
        self._drop_session_queues(device_id, ev)

    def _match_carries(self, device_id: str, vehicle_id: str) -> None:
        """A car carries in one direction only: what the real car and the
        uncontrolled one both carry is a matched pair, booked now."""
        real = self.state.ev_carry.get(vehicle_id)
        unc = self.state.ev_unc_carry.get(vehicle_id)
        if not real or not unc:
            return
        kwh = min(sum(q[0] for q in real), sum(q[0] for q in unc))
        self._book(device_id, _release(real, kwh), _release(unc, kwh), car=True)
        for carries in (self.state.ev_carry, self.state.ev_unc_carry):
            if not carries.get(vehicle_id) or sum(q[0] for q in carries[vehicle_id]) <= 1e-9:
                carries.pop(vehicle_id, None)

    def _drop_session_queues(self, device_id: str, ev: EvSession) -> None:
        """What a session's queues still hold has lost its counterpart (a
        guest's energy ahead in either car, a restart level with reality):
        its open money is booked now (with neutral holding)."""
        real_eur, unc_eur = sum(q[1] for q in ev.real_queue), sum(q[1] for q in ev.unc_queue)
        ev.real_queue.clear()
        ev.unc_queue.clear()
        if self.neutral:
            self._book(device_id, real_eur, unc_eur, car=True)

    def _settle_early_unplug(
        self,
        device_id: str,
        ev: EvSession,
        unplugged: datetime,
        max_kw: float,
        fallback_price: float,
    ) -> float:
        """Recalculate the uncontrolled car of a session that ended before its
        deadline: it charges the energy the real car got (up to the plan's
        target) as late as possible before *unplugged*.  Booked into the open
        slot or emitted as corrections for closed slots.  Returns the kWh
        matched that way.  Nothing once a deadline of the session has passed
        (the next target only took over): leaving is a normal departure."""
        deadline = ev.deadline_dt()
        if (ev.mode != "deadline" or deadline is None or unplugged >= deadline or max_kw <= 0
                or ev.deadline_passed):
            return 0.0
        unmatched_real = sum(q[0] for q in ev.real_queue)
        missing = min(ev.real_kwh, ev.need_kwh) - ev.unc_kwh
        if missing <= 1e-6 or unmatched_real <= 1e-9:
            return 0.0
        missing = min(missing, unmatched_real)
        real_cost_per_kwh = sum(q[1] for q in ev.real_queue) / unmatched_real
        plugged_at = (
            datetime.fromisoformat(ev.plugged_at) if ev.plugged_at else unplugged - timedelta(days=1)
        )

        known = [*self._prices.values()]
        if self._slot is not None and self._slot.import_price is not None:
            known.append(self._slot.import_price)
        default_price = sum(known) / len(known) if known else fallback_price

        # Walk back from the unplug moment through the slots, filling the
        # capacity the uncontrolled car did not use.
        t, rest = unplugged, missing
        while rest > 1e-9 and t > plugged_at:
            start = slot_start(t - timedelta(microseconds=1), self._step_minutes)
            lo = max(start, plugged_at)
            hours = (t - lo).total_seconds() / 3600.0
            free = max(0.0, max_kw * hours - ev.unc_by_slot.get(start.isoformat(), 0.0))
            kwh = min(rest, free)
            t = lo
            if kwh <= 0:
                continue
            rest -= kwh
            if self._slot is not None and start == self._slot.start:
                price = self._slot.import_price or default_price
                unc_cost, real_cost = kwh * price, kwh * real_cost_per_kwh
                self._slot.uncontrolled_ev_kwh += kwh
                self._slot.uncontrolled_cost += unc_cost
                self._slot.uncontrolled_bill += unc_cost
                self._slot.real_cost += real_cost
                self._slot.ev_saving += unc_cost - real_cost
                self._slot.add_component(device_id, unc_cost - real_cost)
                d = self._slot.evs.setdefault(device_id, {"real_kwh": 0.0, "unc_kwh": 0.0})
                d["unc_kwh"] += kwh
            else:
                price = self._prices.get(start, default_price)
                self._corrections.append(SlotCorrection(
                    start=start, uncontrolled_ev_kwh=kwh,
                    uncontrolled_cost=kwh * price, real_cost=kwh * real_cost_per_kwh,
                    component=device_id,
                ))
        return missing - rest
