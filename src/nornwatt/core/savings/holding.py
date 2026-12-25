"""Energy held for later: what is open, and booking it when it is used, matched or lost.

Part of ``SavingsTracker`` (``tracker.py``); ``self`` is that object.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Sequence

from ..learning.thermal_model import device_mode
from .constants import BATTERIES
from .ledger import _floor
from .reporting import HELD_EMPTY_EUR, HELD_EMPTY_KWH, held_money
from .samples import SavingsSlot
from .state import _release


class HoldingMixin:
    """Energy held for later: what is open, and booking it when it is used, matched or lost."""

    def held(self) -> dict[str, dict[str, Any]]:
        """What the real house holds beyond the uncontrolled one right now,
        per group: ``batteries`` (together), each car (by vehicle id, a guest
        by charger id) and each threshold device (by device id)::

            {"kind": "batteries" | "car" | "device",
             "kwh":   energy held beyond the uncontrolled house (− = behind),
             "cost_eur": what that energy cost, real minus uncontrolled,
             "open_eur": the cost difference set aside for it and not booked
                         yet, real minus uncontrolled (> 0: the real house
                         paid in advance),
             "held_eur": what is shown as held for later: what one house
                         has already paid for the energy it holds beyond the
                         other, real minus uncontrolled (``held_money``),
             "since": ISO time it holds energy in this direction (None: nothing),
             # cars: "vehicle_id", "charger_id" (None between sessions)
             # devices: "delta", measured − simulated value (device unit)}

        See the module docstring, *Neutral holding*."""
        out: dict[str, dict[str, Any]] = {}
        since = self.state.held_since

        def entry(key: str, kind: str, kwh: float, cost: float, open_eur: float,
                  held_eur: float | None = None, **extra: Any) -> dict[str, Any]:
            mark = since.get(key)
            return {"kind": kind, "kwh": round(kwh, 5), "cost_eur": round(cost, 5),
                    "open_eur": round(open_eur, 5),
                    "held_eur": round(open_eur if held_eur is None else held_eur, 5),
                    "since": mark[0] if mark else None, **extra}

        # Batteries: usable energy above the minimum SoC, at its ledger cost.
        # What is held for later is that cost without the wear (no money
        # paid) plus the money set aside (``held_money``).  A battery the
        # uncontrolled house does not have holds nothing there: the real
        # one's energy is held at its cost, with nothing set aside (what it
        # saves is booked when the real house uses the energy), and the open
        # money belongs to the kWh of the batteries both houses have
        # (``open_kwh``).
        if self._batteries and self.state.real:
            kwh = cost = cost_paid = paired = 0.0
            for device_id, sc in self._batteries.items():
                real = self.state.real.get(device_id)
                unc = self.state.unc.get(device_id)
                if real is None or (unc is None and device_id not in self.house.absent):
                    continue
                floor = _floor(sc)
                for led, sign in ((real, 1.0), (unc, -1.0)):
                    if led is None:
                        continue
                    usable = max(0.0, led.stored_kwh - floor)
                    kwh += sign * usable
                    cost += sign * usable * led.cost_per_kwh
                    cost_paid += sign * usable * led.paid_per_kwh
                    if unc is not None:
                        paired += sign * usable
            open_eur = sum(q[1] for q in self.state.battery_open.get(BATTERIES, []))
            out[BATTERIES] = entry(BATTERIES, "batteries", kwh, cost, open_eur,
                                   held_money(cost_paid, open_eur), open_kwh=round(paired, 5))

        # Cars: the open sessions' unmatched energy and what each car carries.
        cars: dict[str, list[Any]] = {}
        for charger_id, ev in self.state.evs.items():
            key = ev.vehicle_id or charger_id
            acc = cars.setdefault(key, [0.0, 0.0, ev.vehicle_id, charger_id])
            acc[0] += sum(q[0] for q in ev.real_queue) - sum(q[0] for q in ev.unc_queue)
            acc[1] += sum(q[1] for q in ev.real_queue) - sum(q[1] for q in ev.unc_queue)
        for carries, sign in ((self.state.ev_carry, 1.0), (self.state.ev_unc_carry, -1.0)):
            for vehicle_id, queue in carries.items():
                acc = cars.setdefault(vehicle_id, [0.0, 0.0, vehicle_id, None])
                acc[0] += sign * sum(q[0] for q in queue)
                acc[1] += sign * sum(q[1] for q in queue)
        for key, (kwh, cost, vehicle_id, charger_id) in cars.items():
            if abs(kwh) < 1e-6 and abs(cost) < 1e-6:
                continue
            out[key] = entry(key, "car", kwh, cost, cost,
                             vehicle_id=vehicle_id, charger_id=charger_id)

        # Threshold devices: the value difference as the energy to catch up,
        # at what the house that is ahead paid for those kWh: the unmatched
        # energy in its queue, which ``_trim_devices`` keeps to the head start.
        for device_id in self._devices:
            kwh, delta = self._device_head_start(device_id)
            if kwh is None:
                continue
            sim = self.state.devices[device_id]
            paid = sum(q[1] for q in sim.real_queue) - sum(q[1] for q in sim.unc_queue)
            out[device_id] = entry(device_id, "device", kwh, paid, paid, delta=round(delta, 4))
        out.update(self._held_fixed)
        return out

    def _device_head_start(self, device_id: str) -> tuple[float | None, float]:
        """Of a threshold device: the energy its thermostat needs to catch
        up (kWh, > 0 where the real house is ahead) and the value difference
        (measured − simulated); ``(None, 0)`` without both values."""
        tc = self._devices[device_id]
        sim = self.state.devices.get(device_id)
        real_value = self._dev_values.get(device_id)
        if sim is None or sim.value is None or real_value is None:
            return None, 0.0
        model, _ambient = self._thermal[device_id]
        gain = model.gains.get(device_mode(tc), 0.0)
        delta = real_value - sim.value
        return (delta / gain * tc.rated_power_kw if abs(gain) > 1e-9 else 0.0), delta

    def open_eur(self) -> float:
        """All money set aside (€, real minus uncontrolled) over every group
        of ``held``: what is not booked yet (not what is shown as held,
        ``held_eur``)."""
        return sum(float(e.get("open_eur") or 0.0) for e in self.held().values())

    # -- helpers ------------------------------------------------------------

    def _book_slot(
        self, slot: SavingsSlot, key: str, real_eur: float, unc_eur: float, car: bool = False,
    ) -> None:
        """Book *real_eur* / *unc_eur* of component *key* into *slot*."""
        slot.real_cost += real_eur
        slot.uncontrolled_cost += unc_eur
        slot.add_component(key, unc_eur - real_eur)
        if car:
            slot.ev_saving += unc_eur - real_eur

    def _book(self, key: str, real_eur: float, unc_eur: float, car: bool = False) -> None:
        """Book € of component *key* outside the course of a tick: into the
        open slot, else with the next one (``SavingsState.pending``)."""
        if abs(real_eur) < 1e-12 and abs(unc_eur) < 1e-12:
            return
        if self._slot is not None:
            self._book_slot(self._slot, key, real_eur, unc_eur, car)
            return
        acc = self.state.pending.setdefault(key, [0.0, 0.0, 0.0])
        acc[0] += real_eur
        acc[1] += unc_eur
        acc[2] = 1.0 if car else acc[2]

    def _usable(self) -> list[float]:
        """``[real, uncontrolled]`` usable kWh (above the minimum SoC) of all
        batteries."""
        out = [0.0, 0.0]
        for device_id, sc in self._batteries.items():
            real, unc = self.state.real.get(device_id), self.state.unc.get(device_id)
            if real is None or unc is None:
                continue
            out[0] += max(0.0, real.stored_kwh - _floor(sc))
            out[1] += max(0.0, unc.stored_kwh - _floor(sc))
        return out

    def _usable_before(self) -> list[float]:
        """The usable kWh of the batteries now, with the open queue brought
        up to date with what changed since the last tick outside any interval
        (a battery seen for the first time, a minimum SoC changed, a state
        set from outside): a change without a slot difference."""
        now = self._usable()
        seen = self.state.battery_usable.get(BATTERIES)
        if seen is None or max(abs(a - b) for a, b in zip(seen, now)) > 1e-9:
            self._book_battery_hold(None, seen if seen is not None else now, 0.0)
        return now

    def _book_battery_hold(
        self, slot: SavingsSlot | None, before: Sequence[float], diff: float,
    ) -> None:
        """Bring the batteries' open money up to date with their held energy
        after an interval whose battery difference (uncontrolled minus real
        cost, booked into *slot*) was *diff*; *before*: ``[real,
        uncontrolled]`` usable kWh before it (``_usable``).

        While the held energy (real minus uncontrolled) moves away from zero,
        the share of *diff* that belongs to the kWh that moved it is set
        aside: the growth against all the energy the houses moved, where
        what both used or stored alike is a pair completed at once.  While it
        moves back, the oldest open entries are released (FIFO) and booked.
        Changes outside an interval (*slot* None: a restart after a gap)
        only release."""
        after = self._usable()
        self.state.battery_usable[BATTERIES] = list(after)
        if not self.neutral or not self._batteries:
            return
        queue = self.state.battery_open.setdefault(BATTERIES, [])
        h0, h1 = before[0] - before[1], after[0] - after[1]
        d_real, d_unc = after[0] - before[0], after[1] - before[1]
        common = min(abs(d_real), abs(d_unc)) if d_real * d_unc > 0 else 0.0
        if h0 * h1 < 0:
            shrink, grow = abs(h0), abs(h1)
        elif abs(h1) <= abs(h0):
            shrink, grow = abs(h0) - abs(h1), 0.0
        else:
            shrink, grow = 0.0, abs(h1) - abs(h0)
        released = _release(queue, shrink) if shrink > 1e-12 else 0.0
        if h0 * h1 < 0 or abs(h1) < HELD_EMPTY_KWH:
            released += sum(q[1] for q in queue)    # gone: nothing stays open
            queue.clear()
        set_aside = 0.0
        if grow > 1e-12 and abs(h1) >= HELD_EMPTY_KWH:
            set_aside = -diff * grow / (grow + shrink + common) if slot is not None else 0.0
            if queue and slot is not None and self._open_slot == slot.start:
                queue[-1][0] += grow
                queue[-1][1] += set_aside
            else:
                queue.append([grow, set_aside])
            self._open_slot = slot.start if slot is not None else None
        # What the queue holds follows the held energy (a state that had no
        # queue yet, a minimum SoC changed in between).
        missing = abs(h1) - sum(q[0] for q in queue)
        if missing > 1e-6 and abs(h1) >= HELD_EMPTY_KWH:
            queue.append([missing, 0.0])
        elif missing < -1e-6:
            released += _release(queue, -missing)
        if abs(set_aside) < 1e-12 and abs(released) < 1e-12:
            return
        # The house that paid in advance carries what is set aside (its cost
        # waits) and what is released (its cost is booked now).
        real_eur = -max(set_aside, 0.0) + max(released, 0.0)
        unc_eur = min(set_aside, 0.0) - min(released, 0.0)
        if slot is not None:
            self._book_slot(slot, BATTERIES, real_eur, unc_eur)
        else:
            self._book(BATTERIES, real_eur, unc_eur)

    def _trim_devices(self, slot: SavingsSlot) -> None:
        """Keep each threshold device's unmatched energy to its head start
        (``_device_head_start``): the energy beyond it has no counterpart (the
        house that ran earlier lost more heat) and is booked now, oldest
        first."""
        for device_id in self._devices:
            kwh, _delta = self._device_head_start(device_id)
            sim = self.state.devices.get(device_id)
            if kwh is None or sim is None:
                continue
            for queue, real_side, keep in ((sim.real_queue, True, max(0.0, kwh)),
                                           (sim.unc_queue, False, max(0.0, -kwh))):
                extra = sum(q[0] for q in queue) - keep
                if extra <= 1e-9:
                    continue
                eur = _release(queue, extra)
                if real_side:
                    sim.real_kwh -= extra
                    self._book_slot(slot, device_id, eur, 0.0)
                else:
                    sim.unc_kwh -= extra
                    self._book_slot(slot, device_id, 0.0, eur)

    def _mark_since(self, held: dict[str, dict[str, Any]], now: datetime) -> dict[str, dict[str, Any]]:
        """Note since when each entry of *held* holds energy (or money) in its
        direction (``SavingsState.held_since``) and return *held* with it."""
        since = self.state.held_since
        for key in [k for k in since if k not in held]:
            del since[key]
        for key, e in held.items():
            kwh, money = float(e["kwh"]), float(e["held_eur"])
            sign = (1 if kwh > 0 else -1) if abs(kwh) >= HELD_EMPTY_KWH else (
                (1 if money > 0 else -1) if abs(money) >= HELD_EMPTY_EUR else 0)
            mark = since.get(key)
            if sign == 0:
                since.pop(key, None)
            elif mark is None or mark[1] != sign:
                since[key] = [now.isoformat(), sign]
            e["since"] = since[key][0] if key in since else None
        return held
