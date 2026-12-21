"""The savings tracker: both houses on the same samples, one accounting slot after the other.

The concept is described in the package docstring (``core/savings/__init__.py``).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Mapping, Sequence

from ..learning.thermal_model import ThermalModel
from ..models import StorageConstraints, ThresholdConstraints
from ..power_charge import POWER_COMPONENT, PowerChargeMeter, PowerCharges
from .baselines import ChargerBaseline
from .constants import BATTERIES, LIMIT_BAND_PCT, MAX_GAP_S, PV, RESET_AFTER_GAP
from .costs import _house_costs
from .devices import DevicesMixin
from .ev_sessions import EvSessionsMixin
from .holding import HoldingMixin
from .ledger import settle, slot_start
from .samples import LiveSample, SavingsSlot, SlotCorrection
from .state import SavingsState, UncontrolledHouse, _dev, _release
from .uncontrolled import UncontrolledMixin

# ---------------------------------------------------------------------------
# Tracker
# ---------------------------------------------------------------------------


class SavingsTracker(
    DevicesMixin,
    EvSessionsMixin,
    HoldingMixin,
    UncontrolledMixin,
):
    """Runs both houses over fixed accounting slots.

    Feed it one ``LiveSample`` per control tick; whenever a slot is complete
    ``tick`` returns it.  Ticks without a usable sample are simply not fed —
    that time is then missing from both houses alike.
    """

    def __init__(
        self,
        batteries: Sequence[StorageConstraints],
        step_minutes: int,
        state: SavingsState | None = None,
        devices: Sequence[ThresholdConstraints] = (),
        power_charges: PowerCharges | None = None,
        chargers: Mapping[str, ChargerBaseline] | None = None,
        house: UncontrolledHouse | None = None,
    ) -> None:
        self._batteries = {sc.device_id: sc for sc in batteries}
        self.house = house or UncontrolledHouse()
        # Baseline behaviour per charger; one not named: PV surplus, then the
        # last moment.
        self._chargers = dict(chargers or {})
        # Longest time between two samples that is still booked.  Live
        # samples: MAX_GAP_S; a forecast over plan steps: no limit.
        self._max_gap_s = MAX_GAP_S
        # What a regulating battery leaves at its meter (core/learning/regulation):
        # "full" = live samples; "net" = means over minutes, in which import
        # and export at the same time are netted in the real house too;
        # "off" = a plan, which regulates perfectly in both houses.
        self.regulation_error = "full"
        self._power = power_charges or PowerCharges()
        self._devices = {tc.device_id: tc for tc in devices}
        # Thermal model and current ambient per threshold device (the server
        # updates them from the learned models; configured rates until then).
        self._thermal: dict[str, tuple[ThermalModel, float | None]] = {
            tc.device_id: (ThermalModel.from_constraints(tc), None) for tc in devices
        }
        self._step_minutes = step_minutes
        self.state = state or SavingsState()
        for device_id in self.house.absent:
            # A battery this house does not have holds nothing in it.
            self.state.unc.pop(device_id, None)
        self._slot: SavingsSlot | None = None
        self._last_ts: datetime | None = None
        # Import price of recent closed slots (for early-unplug recalculation)
        # and corrections to closed slots waiting to be persisted.
        self._prices: dict[datetime, float] = {}
        self._corrections: list[SlotCorrection] = []
        self.forecast_ev_ahead: dict[str, tuple[float, float]] = {}
        """After ``forecast``: per car ``(kWh, €)`` the real car got beyond
        the uncontrolled one by the end of the steps."""
        self.neutral = True
        """Neutral holding (see the module docstring); off in a forecast,
        whose planned saving is plain accounting."""
        # Last measured value per threshold device (for ``held``).
        self._dev_values: dict[str, float] = {}
        # A forecast: held entries kept as they are (threshold devices, which
        # a forecast does not simulate).
        self._held_fixed: dict[str, dict[str, Any]] = {}
        # Slot the batteries' open queue last grew in (one entry per slot).
        self._open_slot: datetime | None = None

    @property
    def step_minutes(self) -> int:
        """Length of an accounting slot."""
        return self._step_minutes

    @property
    def chargers(self) -> dict:
        """What each charger does in the uncontrolled house (its baseline)."""
        return self._chargers

    @property
    def thermal_models(self) -> dict:
        """Thermal model and ambient per simulated heating / cooling device."""
        return self._thermal

    @property
    def last_ts(self) -> datetime | None:
        """Time of the last sample taken in."""
        return self._last_ts

    @property
    def max_gap_s(self) -> float:
        """Longest gap between two samples that is still accounted as one interval."""
        return self._max_gap_s

    @max_gap_s.setter
    def max_gap_s(self, value: float) -> None:
        self._max_gap_s = value

    @property
    def batteries(self) -> list[StorageConstraints]:
        """The battery constraints both houses run on."""
        return list(self._batteries.values())

    def set_batteries(self, batteries: Sequence[StorageConstraints]) -> None:
        """Run both houses on new battery constraints — the learned
        efficiency once it is in use.  The ledgers are kept."""
        self._batteries = {sc.device_id: sc for sc in batteries}

    def set_devices(self, devices: Sequence[ThresholdConstraints]) -> None:
        """Run the threshold devices already tracked on new constraints (the
        learned power while running once in use); their state is kept, and
        slots already booked keep the power they were booked with."""
        for tc in devices:
            if tc.device_id in self._devices:
                self._devices[tc.device_id] = tc

    def charger_baseline(self, charger_id: str) -> ChargerBaseline:
        """The baseline behaviour of *charger_id*."""
        return self._chargers.get(charger_id) or ChargerBaseline()

    # -- planned saving ------------------------------------------------------

    def forecast(self, start: datetime, steps: Sequence[LiveSample]) -> list[SavingsSlot]:
        """The slots both houses would book if the real house ran as *steps*
        say — the **planned saving** of a plan (#171).

        *steps*: one sample per plan step, stamped with the step's END and
        carrying the plan's flows for it (batteries, cars, stored energy,
        load, PV, prices), the first step beginning at *start*.  The
        uncontrolled house starts from its present state (its batteries'
        stored energy and ledgers, the cars' sessions and what each has
        charged) and runs its baseline on the same load, PV and prices, so
        realized and planned savings join without a gap or an overlap.

        Nothing of this tracker changes.  Threshold devices are not simulated:
        a plan carries their energy in its load, the same in both houses.
        Energy a car charges within the steps that the uncontrolled car
        charges after them stays unmatched (neutral), as in the accounting;
        ``forecast_ev_ahead`` holds it per car afterwards (with what the car
        got beyond the uncontrolled one before), for ``planned_saving``.
        """
        twin = SavingsTracker(
            self.batteries, self._step_minutes,
            state=SavingsState.from_dict(self.state.to_dict()),
            power_charges=self._power, chargers=self._chargers, house=self.house,
        )
        twin.state.devices = {}
        twin._held_fixed = {k: v for k, v in self.held().items() if v["kind"] == "device"}
        twin.regulation_error = "off"
        twin.neutral = False
        twin._max_gap_s = float("inf")
        twin._last_ts = start
        slots: list[SavingsSlot] = []
        for step in steps:
            slots += twin.tick(step)
        if twin._slot is not None and twin._slot.hours > 0:
            slots.append(twin._slot)
        ahead: dict[str, list[float]] = {}
        queues = [(ev.vehicle_id, ev.real_queue, 1.0) for ev in twin.state.evs.values()]
        queues += [(ev.vehicle_id, ev.unc_queue, -1.0) for ev in twin.state.evs.values()]
        queues += [(v, q, 1.0) for v, q in twin.state.ev_carry.items()]
        queues += [(v, q, -1.0) for v, q in twin.state.ev_unc_carry.items()]
        for vehicle_id, queue, sign in queues:
            if vehicle_id is None:
                continue
            acc = ahead.setdefault(vehicle_id, [0.0, 0.0])
            acc[0] += sign * sum(q[0] for q in queue)
            acc[1] += sign * sum(q[1] for q in queue)
        self.forecast_ev_ahead = {k: (v[0], v[1]) for k, v in ahead.items() if v[0] > 1e-6}
        return slots

    def pop_corrections(self) -> list[SlotCorrection]:
        """Corrections to already closed slots since the last call."""
        out, self._corrections = self._corrections, []
        return out

    # -- live data ----------------------------------------------------------

    def stored(self) -> dict[str, dict[str, dict[str, float]]]:
        """Energy still stored per house and battery (kWh and ledger value)."""
        return {
            house: {
                device_id: {"kwh": led.stored_kwh, "value_eur": led.value_eur}
                for device_id, led in ledgers.items()
            }
            for house, ledgers in (("real", self.state.real), ("uncontrolled", self.state.unc))
        }

    def position(self) -> float:
        """What the real house holds beyond the uncontrolled one, at what it
        cost (€), as the accounting carries it: the batteries' ledgers
        without their wear (which is no purchase) and their open money, the
        cars' unmatched energy and what they carry, the threshold devices'
        unmatched energy, and what was matched or released but is booked
        with the next slot.

        Unlike ``held`` (what is still usable or still to catch up) this is
        all the accounting holds, so over any span of slots
        saving = bill difference + change of the position + wear difference
        (``core/savings/bridge``)."""
        total = 0.0
        for ledgers, sign in ((self.state.real, 1.0), (self.state.unc, -1.0)):
            total += sign * sum(led.value_eur - led.wear_eur for led in ledgers.values())
        for ev in self.state.evs.values():
            total += sum(q[1] for q in ev.real_queue) - sum(q[1] for q in ev.unc_queue)
        for queue in self.state.ev_carry.values():
            total += sum(q[1] for q in queue)
        for queue in self.state.ev_unc_carry.values():
            total -= sum(q[1] for q in queue)
        for sim in self.state.devices.values():
            total += sum(q[1] for q in sim.real_queue) - sum(q[1] for q in sim.unc_queue)
            total += sim.pending_eur[0] - sim.pending_eur[1]
        for queue in self.state.battery_open.values():
            total += sum(q[1] for q in queue)
        for real_eur, unc_eur in self.state.pending.values():
            total += real_eur - unc_eur
        return total

    def resume(
        self,
        prices: Mapping[datetime, float] | None = None,
        device_values: Mapping[str, float] | None = None,
        at: datetime | None = None,
    ) -> None:
        """Go on from a stored state (``state`` given to the constructor) as
        the accounting that stored it would: *prices*, the import price of
        the slots before (an early unplug recalculates into them),
        *device_values*, the last measured value per threshold device, and
        *at*, the moment the state is of (the next sample books the time
        since, without syncing the real ledgers to its readings first)."""
        self._prices.update(prices or {})
        self._dev_values.update(device_values or {})
        if at is not None:
            self._last_ts = at

    def tick(self, sample: LiveSample) -> list[SavingsSlot]:
        """Book the time since the previous sample; return finished slots.

        An interval belongs to the slot it starts in and is priced with the
        readings of the sample that ends it.
        """
        self._init_batteries(sample)
        usable0 = self._usable_before()
        previous, self._last_ts = self._last_ts, sample.timestamp
        gap_s = (sample.timestamp - previous).total_seconds() if previous else None
        # A house without PV needs the PV reading to know the load.
        no_pv_reading = not self.house.pv and sample.pv_kw is None
        if previous is None or gap_s <= 0 or gap_s > self._max_gap_s or no_pv_reading:
            if previous is not None and gap_s > RESET_AFTER_GAP.total_seconds():
                self._reset(sample)
            self._sync_real(sample)
            # Nothing is booked for a gap, but what the batteries' held energy
            # lost there (a restart level with reality) loses its open money.
            self._book_battery_hold(None, usable0, 0.0)
            return self._roll(sample.timestamp)

        if self._slot is None:
            self._slot = SavingsSlot(start=slot_start(previous, self._step_minutes))
        hours = gap_s / 3600.0
        slot = self._slot
        for key, (real_eur, unc_eur, car) in self.state.pending.items():
            self._book_slot(slot, key, real_eur, unc_eur, car=bool(car))
        self.state.pending.clear()
        slot.hours += hours
        slot.price_hours += sample.import_price * hours

        secondary = [(max(0.0, kw) * hours, price) for kw, price in sample.secondary]
        secondary_total = sum(load for load, _ in secondary)
        prices = (sample.import_price, sample.export_price)
        charge, discharge, forced, household, mirrored, real, real_dev, real_ev = self._tick_real_house(
            hours, prices, sample, secondary, secondary_total,
            slot,
        )
        battery_diff, u_charge, u_dev, u_discharge, u_ev, u_topup, unc = self._tick_uncontrolled_house(
            forced, hours, household, mirrored, previous,
            prices, real, sample, secondary, slot,
        )
        self._tick_power_charges(hours, previous, real, sample, secondary_total, slot, unc)
        ev_real_booked, ev_unc_booked = self._tick_cars(real, real_ev, slot, u_ev, unc)
        dev_real_booked, dev_unc_booked = self._tick_devices(real, real_dev, sample, slot, u_dev, unc)
        slot.real_bill += real.bill
        slot.uncontrolled_bill += unc.bill
        slot.real_cost += real.cost + ev_real_booked + dev_real_booked
        slot.uncontrolled_cost += unc.cost + ev_unc_booked + dev_unc_booked
        slot.ev_saving += ev_unc_booked - ev_real_booked
        slot.real_battery_kwh += sum(charge.values()) - sum(discharge.values())
        slot.uncontrolled_battery_kwh += (
            sum(u_charge.values()) + sum(u_topup.values()) - sum(u_discharge.values())
        )
        slot.real_ev_kwh += sum(real_ev.values())
        slot.uncontrolled_ev_kwh += sum(u_ev.values())

        self._sync_real(sample)
        self._housekeeping(
            sample.timestamp, active={*charge, *discharge, *u_charge, *u_discharge}
        )
        self._book_battery_hold(slot, usable0, battery_diff)
        slot.real_stored = {d: led.stored_kwh for d, led in self.state.real.items()}
        slot.uncontrolled_stored = {d: led.stored_kwh for d, led in self.state.unc.items()}
        slot.real_stored_value = {d: led.value_eur for d, led in self.state.real.items()}
        slot.uncontrolled_stored_value = {d: led.value_eur for d, led in self.state.unc.items()}
        slot.real_stored_wear = {d: led.wear_eur for d, led in self.state.real.items()}
        slot.uncontrolled_stored_wear = {d: led.wear_eur for d, led in self.state.unc.items()}
        for device_id, live in sample.devices.items():
            if live.value is not None:
                self._dev_values[device_id] = live.value
        if self.neutral:
            self._trim_devices(slot)
        slot.held = self._mark_since(self.held(), sample.timestamp)
        slot.position = self.position()
        return self._roll(sample.timestamp)

    def _tick_real_house(self, hours, prices, sample, secondary, secondary_total, slot):
        """Real house: measured flows."""
        charge: dict[str, float] = {}
        discharge: dict[str, float] = {}
        forced: dict[str, float] = {}
        mirrored: dict[str, float] = {}
        flex_kwh = 0.0
        for device_id, sc in self._batteries.items():
            kw = sample.storage_kw.get(device_id, 0.0)
            if device_id in sample.mirrored:
                mirrored[device_id] = 0.0   # idle in both houses unless it moves
            if abs(kw) * 1000.0 <= sc.standby_w:
                continue  # standby draw: household load in both houses
            kwh = kw * hours
            flex_kwh += kwh
            if kwh > 0:
                charge[device_id] = kwh
                stored = sample.stored_kwh.get(device_id)
                if device_id in sample.mirrored:
                    pass
                elif device_id in sample.forced_charge:
                    forced[device_id] = kwh
                    slot.forced_kwh[device_id] = slot.forced_kwh.get(device_id, 0.0) + kwh
                elif stored is not None and stored < sc.capacity_kwh * sc.min_soc_pct / 100.0 - 1e-6:
                    forced[device_id] = kwh
            else:
                discharge[device_id] = -kwh
            if device_id in sample.mirrored:
                mirrored[device_id] = kwh
                slot.mirrored_kwh[device_id] = slot.mirrored_kwh.get(device_id, 0.0) + abs(kwh)
        real_ev: dict[str, float] = {}
        for device_id, ev in sample.ev.items():
            if ev.plugged:
                real_ev[device_id] = max(0.0, ev.power_kw) * hours
                flex_kwh += real_ev[device_id]
        real_dev: dict[str, float] = {}
        for device_id in self._devices:
            live = sample.devices.get(device_id)
            if live is not None and live.power_kw is not None:
                real_dev[device_id] = max(0.0, live.power_kw) * hours
                flex_kwh += real_dev[device_id]
        household = sample.site_net_kw * hours - flex_kwh - secondary_total

        real = _house_costs(
            household, secondary, *prices, self._batteries, self.state.real,
            charge, discharge, {**real_ev, **{_dev(d): e for d, e in real_dev.items()}},
            hours,
        )
        return charge, discharge, forced, household, mirrored, real, real_dev, real_ev

    def _tick_uncontrolled_house(
        self, forced, hours, household, mirrored,
        previous, prices, real, sample, secondary,
        slot,
    ):
        """Uncontrolled house: simulated flows."""
        # Without PV its household energy is the load alone: the measured
        # (net) household plus what the PV produced.
        pv_kwh = 0.0 if self.house.pv else max(0.0, sample.pv_kw or 0.0) * hours
        u_household = household if self.house.pv else max(0.0, household + pv_kwh)
        self._update_sessions(sample, previous)
        u_dev = self._step_devices(sample, previous, hours)
        u_charge, u_discharge, u_ev, u_churn, u_topup, u_spent = self._simulate(
            sample, u_household, forced, hours, extra_load=sum(u_dev.values()),
            mirrored=mirrored,
        )
        unc = _house_costs(
            u_household, secondary, *prices, self._batteries, self.state.unc,
            u_charge, u_discharge, {**u_ev, **{_dev(d): e for d, e in u_dev.items()}},
            hours, churn_kwh=u_churn, topup_kwh=u_topup, spent_kwh=u_spent,
        )
        for res, ledgers, paid in (
            (real, self.state.real, {}), (unc, self.state.unc, u_spent),
        ):
            cost, wear = self._self_consume(ledgers, hours, paid)
            res.cost += cost
            res.wear += wear
        slot.real_wear += real.wear
        slot.uncontrolled_wear += unc.wear
        for device_id in sample.forced_charge | sample.mirrored:
            # What a charge of the device's own did not fit into the
            # uncontrolled battery is paid for and stored nowhere.
            sc, u_led = self._batteries.get(device_id), self.state.unc.get(device_id)
            if sc is not None and u_led is not None:
                u_led.resize(min(u_led.stored_kwh, sc.capacity_kwh * sc.max_soc_pct / 100.0))
        battery_diff = unc.cost - real.cost
        if pv_kwh > 0:
            # What the PV is worth to the uncontrolled house as it ran: its
            # bill with the PV production against its bill without.  The rest
            # of the difference is what the batteries and control add.
            pv_value = (settle(unc.net_kwh, secondary, *prices)
                        - settle(unc.net_kwh - pv_kwh, secondary, *prices))
            slot.add_component(PV, pv_value)
            battery_diff -= pv_value
        slot.add_component(BATTERIES, battery_diff)
        return battery_diff, u_charge, u_dev, u_discharge, u_ev, u_topup, unc

    def _tick_power_charges(self, hours, previous, real, sample, secondary_total, slot, unc):
        """Power charges: each house's 15-minute import and month peak."""
        if self._power:
            charged: dict[str, float] = {}
            for house, res in (("real", real), ("unc", unc)):
                meter = self.state.power.setdefault(house, PowerChargeMeter())
                import_kw = max(0.0, res.net_kwh + secondary_total) / hours
                charged[house] = sum(
                    self._power.interval_cost(iv.import_kwh)
                    + self._power.peak_cost(iv.old_peak_kw, iv.new_peak_kw)
                    for iv in meter.add(previous, sample.timestamp, import_kw)
                )
            slot.real_bill += charged["real"]
            slot.uncontrolled_bill += charged["unc"]
            slot.real_cost += charged["real"]
            slot.uncontrolled_cost += charged["unc"]
            if charged["real"] or charged["unc"]:
                slot.add_component(POWER_COMPONENT, charged["unc"] - charged["real"])

    def _tick_cars(self, real, real_ev, slot, u_ev, unc):
        """Cars: book matched energy."""
        ev_real_booked = ev_unc_booked = 0.0
        for device_id, ev in self.state.evs.items():
            before = ev.matched_kwh
            if real_ev.get(device_id, 0.0) > 0:
                ev.real_kwh += real_ev[device_id]
                ev.real_queue.append([real_ev[device_id], real.ev_cost.get(device_id, 0.0)])
            if u_ev.get(device_id, 0.0) > 0:
                ev.unc_kwh += u_ev[device_id]
                ev.unc_queue.append([u_ev[device_id], unc.ev_cost.get(device_id, 0.0)])
                key = slot.start.isoformat()
                ev.unc_by_slot[key] = ev.unc_by_slot.get(key, 0.0) + u_ev[device_id]
            matched = ev.matched_kwh - before
            if matched > 0:
                r = _release(ev.real_queue, matched)
                u = _release(ev.unc_queue, matched)
                ev_real_booked += r
                ev_unc_booked += u
                slot.add_component(device_id, u - r)
        for device_id in {*real_ev, *u_ev}:
            d = slot.evs.setdefault(device_id, {"real_kwh": 0.0, "unc_kwh": 0.0})
            d["real_kwh"] += real_ev.get(device_id, 0.0)
            d["unc_kwh"] += u_ev.get(device_id, 0.0)
        return ev_real_booked, ev_unc_booked

    def _tick_devices(self, real, real_dev, sample, slot, u_dev, unc):
        """Threshold devices: book matched energy."""
        dev_real_booked = dev_unc_booked = 0.0
        for device_id, sim in self.state.devices.items():
            if device_id not in self._devices:
                continue
            pending_real, pending_unc = sim.pending_eur
            if pending_real or pending_unc:
                dev_real_booked += pending_real
                dev_unc_booked += pending_unc
                slot.add_component(device_id, pending_unc - pending_real)
                sim.pending_eur = [0.0, 0.0]
            before = sim.matched_kwh
            if real_dev.get(device_id, 0.0) > 0:
                sim.real_kwh += real_dev[device_id]
                sim.real_queue.append([real_dev[device_id], real.ev_cost.get(_dev(device_id), 0.0)])
            if u_dev.get(device_id, 0.0) > 0:
                sim.unc_kwh += u_dev[device_id]
                sim.unc_queue.append([u_dev[device_id], unc.ev_cost.get(_dev(device_id), 0.0)])
            matched = sim.matched_kwh - before
            if matched > 0:
                r = _release(sim.real_queue, matched)
                u = _release(sim.unc_queue, matched)
                dev_real_booked += r
                dev_unc_booked += u
                slot.add_component(device_id, u - r)
            live = sample.devices.get(device_id)
            d = slot.devices.setdefault(device_id, {"real_kwh": 0.0, "unc_kwh": 0.0})
            d["real_kwh"] += real_dev.get(device_id, 0.0)
            d["unc_kwh"] += u_dev.get(device_id, 0.0)
            d["real_value"] = live.value if live is not None else None
            d["unc_value"] = sim.value
            if sim.resynced:
                d["resync"] = True
                sim.resynced = False
        return dev_real_booked, dev_unc_booked

    def _housekeeping(self, now: datetime, active: set[str] | frozenset[str] = frozenset()) -> None:
        """Set uncontrolled batteries to the real ledger at natural resync points
        (both idle at the same SoC limit).  Nowhere else: apart from a limit the
        real battery's extra energy is what the optimisation bought, and the
        uncontrolled house must not be given it.

        *active*: batteries that charged or discharged this tick in either
        house — one just leaving a limit must not be pulled back to it, and the
        other house must not be handed energy the real battery is just storing.

        The uncontrolled battery keeps what it could still use: near empty it
        goes to the lower of the two, but not below its minimum, where it
        rests; near full it is not lowered below its maximum (see the module
        docstring, *Housekeeping*).
        """
        for device_id, sc in self._batteries.items():
            real, unc = self.state.real.get(device_id), self.state.unc.get(device_id)
            if real is None or unc is None:
                continue
            band = sc.capacity_kwh * LIMIT_BAND_PCT / 100.0
            floor = sc.capacity_kwh * sc.min_soc_pct / 100.0
            ceiling = sc.capacity_kwh * sc.max_soc_pct / 100.0
            low, high = floor + band, ceiling - band
            if device_id in active:
                continue
            if real.stored_kwh <= low and unc.stored_kwh <= low:
                unc.match(real, max(floor, min(real.stored_kwh, unc.stored_kwh)))
            elif real.stored_kwh >= high and unc.stored_kwh >= high:
                unc.match(real, max(real.stored_kwh, min(unc.stored_kwh, ceiling)))
            else:
                continue
            self.state.last_resync[device_id] = now.isoformat()

    def _reset(self, sample: LiveSample) -> None:
        """Restart the uncontrolled house level with reality (after a gap)."""
        self._sync_real(sample)
        for device_id, real in self.state.real.items():
            unc = self.state.unc.get(device_id)
            if unc is not None:
                unc.match(real)
                self.state.last_resync[device_id] = sample.timestamp.isoformat()
        for device_id, ev in self.state.evs.items():
            ev.unc_kwh = ev.real_kwh
            ev.carry_kwh = ev.unc_carry_kwh = 0.0
            self._drop_session_queues(device_id, ev)
        self._resync_devices(sample)

    def _roll(self, now: datetime) -> list[SavingsSlot]:
        """Close the open slot once *now* has left it."""
        slot = self._slot
        if slot is None or slot.start == slot_start(now, self._step_minutes):
            return []
        self._slot = None
        if slot.import_price is not None:
            self._prices[slot.start] = slot.import_price
            cutoff = now - timedelta(days=3)
            self._prices = {k: v for k, v in self._prices.items() if k >= cutoff}
        return [slot] if slot.hours > 0 else []
