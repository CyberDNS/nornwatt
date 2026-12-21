"""The uncontrolled house over one interval: its batteries, chargers and what it costs.

Part of ``SavingsTracker`` (``tracker.py``); ``self`` is that object.
"""

from __future__ import annotations

from datetime import datetime
from typing import Mapping

from .baselines import MIN_PV, PLUG_IN, PV_CAR_FIRST, PV_SURPLUS, START_AT, WINDOW
from .constants import DRIFT_BAND_PCT
from .ledger import EvSession, Ledger, _floor, _self_loss
from .samples import LiveSample


class UncontrolledMixin:
    """The uncontrolled house over one interval: its batteries, chargers and what it costs."""

    def _init_batteries(self, sample: LiveSample) -> None:
        """A battery seen for the first time starts with the same ledger in
        both houses."""
        for device_id in self._batteries:
            stored = sample.stored_kwh.get(device_id)
            if stored is None:
                continue
            if device_id not in self.state.real:
                basis = sample.cost_basis.get(device_id, 0.0)
                self.state.real[device_id] = Ledger(stored, stored * basis)
            if device_id not in self.state.unc and device_id not in self.house.absent:
                led = self.state.real[device_id]
                self.state.unc[device_id] = Ledger(led.stored_kwh, led.value_eur, wear_eur=led.wear_eur)
                self.state.last_resync[device_id] = sample.timestamp.isoformat()

    def _sync_real(self, sample: LiveSample) -> None:
        """The real ledgers' kWh follow the SoC readings.  The value is kept
        for what the modelled flows explain; beyond ``DRIFT_BAND_PCT`` the
        rest leaves or enters at the average cost (``Ledger.follow``)."""
        for device_id, led in self.state.real.items():
            stored = sample.stored_kwh.get(device_id)
            if stored is None:
                continue
            sc = self._batteries.get(device_id)
            band = sc.capacity_kwh * DRIFT_BAND_PCT / 100.0 if sc is not None else float("inf")
            led.follow(stored, band)

    def _self_consume(
        self, ledgers: Mapping[str, Ledger], hours: float, paid: Mapping[str, float]
    ) -> tuple[float, float]:
        """Take the batteries' constant self-consumption out of *ledgers*;
        return what those kWh cost (average cost), a cost of this interval,
        and the part of it that is wear.
        In the real house the SoC readings show the same loss, so the ledger
        is ahead of the reading by it and ``_sync_real`` finds no drift.

        *paid*: stored kWh per battery already paid for by this interval's
        charge (an uncontrolled battery resting at its minimum), not taken."""
        cost = wear = 0.0
        for device_id, led in ledgers.items():
            sc = self._batteries.get(device_id)
            if sc is not None and sc.self_consumption_w > 0:
                loss = max(0.0, _self_loss(sc, hours) - paid.get(device_id, 0.0))
                c, w = led.take_split(min(led.stored_kwh, loss))
                cost += c
                wear += w
        return cost, wear

    def _simulate(
        self,
        sample: LiveSample,
        household: float,
        forced: Mapping[str, float],
        hours: float,
        extra_load: float = 0.0,
        mirrored: Mapping[str, float] | None = None,
    ) -> tuple[
        dict[str, float], dict[str, float], dict[str, float], float,
        dict[str, float], dict[str, float],
    ]:
        """Flows of the uncontrolled house for one interval (AC kWh), the
        energy bought and fed in at the same time by regulating batteries,
        and per battery resting at its minimum its top-up (AC kWh from the
        grid) and the stored kWh of its self-consumption this interval's
        charge pays for (``_house_costs``' *topup_kwh* / *spent_kwh*).

        *extra_load*: energy of the uncontrolled threshold devices — ordinary
        load, covered by PV before the batteries charge.

        *mirrored*: AC energy per battery under a self-test (+ charge,
        − discharge): the uncontrolled battery does the same and nothing else.
        """
        mirrored = mirrored or {}
        churn = 0.0

        def left_at_meter(import_w: float, export_w: float) -> tuple[float, float]:
            """(net import, simultaneous import and export) in kWh that a
            regulating battery leaves this interval."""
            if self.regulation_error == "off":
                return 0.0, 0.0
            both = min(import_w, export_w) if self.regulation_error == "full" else 0.0
            return (import_w - export_w) / 1000.0 * hours, both / 1000.0 * hours

        charge: dict[str, float] = {}
        discharge: dict[str, float] = {}
        ev_kwh: dict[str, float] = {}
        led = self.state.unc

        def room(device_id: str) -> float:
            sc = self._batteries[device_id]
            full = sc.capacity_kwh * sc.max_soc_pct / 100.0
            to_full = sc.ac_for_stored_kwh(full - led[device_id].stored_kwh, hours)
            return max(0.0, to_full - charge.get(device_id, 0.0))

        def charge_headroom(device_id: str) -> float:
            sc = self._batteries[device_id]
            # At most what it takes at its SoC (learned power curve, #203).
            soc = led[device_id].stored_kwh / sc.capacity_kwh * 100.0 if sc.capacity_kwh > 0 else None
            return max(0.0, sc.charge_limit_kw(soc) * hours - charge.get(device_id, 0.0))

        def short(device_id: str) -> float:
            """Stored kWh the battery lacks to end this interval at its minimum
            after its self-consumption (> 0: it rests at its minimum)."""
            sc = self._batteries[device_id]
            return _floor(sc) + _self_loss(sc, hours) - led[device_id].stored_kwh

        def usable(device_id: str) -> float:
            """Stored kWh it can give and still cover its self-consumption
            above its minimum."""
            return max(0.0, -short(device_id))

        # A recharge below min SoC and a charge the device does on its own
        # (calibration) happen in both houses.
        for device_id, kwh in forced.items():
            if device_id in led:
                # The device's own charge draws the same from the grid with a
                # full battery (``tick`` drops what does not fit).
                take = kwh if device_id in sample.forced_charge else min(kwh, room(device_id))
                lacks = short(device_id)
                if device_id not in sample.forced_charge and lacks > 1e-12:
                    # Resting at its minimum it tops itself up anyway: the
                    # real battery's recharge is not bought a second time.
                    take = min(take, self._batteries[device_id].ac_for_stored_kwh(lacks, hours))
                charge[device_id] = charge.get(device_id, 0.0) + take
        # A battery under a self-test does what the real one does: a charge
        # is drawn the same (what does not fit is dropped after the
        # interval), a discharge as far as the uncontrolled battery holds it.
        mirrored_out = 0.0
        for device_id, kwh in mirrored.items():
            if device_id not in led:
                continue
            if kwh > 0:
                charge[device_id] = charge.get(device_id, 0.0) + kwh
            elif kwh < 0:
                sc = self._batteries[device_id]
                give = min(-kwh, sc.ac_from_stored_kwh(usable(device_id), hours))
                if give > 0:
                    discharge[device_id] = give
                    mirrored_out += give

        surplus = max(0.0, -(household + extra_load))
        if not self.house.pv:
            surplus = 0.0
        elif sample.pv_kw is not None:
            surplus = min(surplus, max(0.0, sample.pv_kw) * hours)
        # A mirrored charge takes the surplus first, as it does in the real house.
        surplus = max(0.0, surplus - sum(kwh for kwh in mirrored.values() if kwh > 0))
        secondary_kwh = sum(max(0.0, kw) * hours for kw, _ in sample.secondary)
        end = sample.timestamp

        def car(device_id: str, ev: EvSession, pv_before_batteries: bool) -> None:
            """Energy of one uncontrolled car this interval (see the module
            docstring); takes its PV share from *surplus*."""
            nonlocal surplus
            live = sample.ev.get(device_id)
            if live is None or not live.plugged:
                return
            base = self.charger_baseline(device_id)
            if (base.profile == PV_CAR_FIRST) != pv_before_batteries:
                return
            # Without a plan it charges like the real car this session; what
            # the real car got beyond it before stays with the car.
            need = ev.need_kwh if ev.mode == "deadline" else (
                ev.real_kwh - ev.carry_kwh + ev.unc_carry_kwh + max(0.0, live.power_kw * hours)
            )
            missing = max(0.0, need - ev.unc_kwh)
            cap = live.max_kw * hours
            pv = grid = 0.0
            if ev.mode == "deadline":
                profile = base.profile
                if profile in (PV_SURPLUS, PV_CAR_FIRST):
                    pv = min(surplus, cap, missing)
                elif profile == MIN_PV:
                    pv = min(surplus, cap, missing)
                    grid = min(cap, missing, max(pv, base.min_kw * hours)) - pv
                elif profile == PLUG_IN or (
                    profile == START_AT and base.started(
                        end, datetime.fromisoformat(ev.plugged_at) if ev.plugged_at else None)
                ) or (profile == WINDOW and base.window.during(end, hours)):
                    pv = min(surplus, cap, missing)
                    grid = min(cap, missing) - pv
                # Every profile: what is still missing, as late as possible.
                rest = missing - pv - grid
                if rest > 0:
                    deadline = ev.deadline_dt()
                    left_h = max(0.0, (deadline - end).total_seconds() / 3600.0) if deadline else 0.0
                    grid += min(cap - pv - grid, max(0.0, rest - live.max_kw * left_h))
            else:
                pv = min(surplus, cap, missing)
                if ev.mode == "follow":
                    grid = min(cap - pv, missing - pv)
            surplus -= pv
            if pv + grid > 0:
                ev_kwh[device_id] = pv + grid

        # Cars that take the PV surplus before the batteries …
        for device_id, ev in self.state.evs.items():
            car(device_id, ev, pv_before_batteries=True)

        # … the batteries (configuration order).  A battery regulating on the
        # grid connection point on its own: the surplus a separately billed
        # load (heat pump) takes is gone for it.
        site_surplus = max(0.0, surplus - secondary_kwh)
        for device_id, sc in self._batteries.items():
            if device_id not in led or device_id in mirrored or surplus <= 1e-12:
                continue
            avail = min(surplus, site_surplus) if sc.own_meter == "grid_connection" else surplus
            # Regulating, it leaves part of the surplus at the meter.  (Taking
            # more than the surplus, i.e. charging from the grid, is left out:
            # another battery would discharge for it.)
            net, both = left_at_meter(sc.regulation.charge_import_w, sc.regulation.charge_export_w)
            wanted = max(0.0, avail - max(0.0, -net))
            take = min(wanted, charge_headroom(device_id), room(device_id))
            if take > 0 and take >= wanted - 1e-12:
                churn += min(both, take)
            if take > 0:
                charge[device_id] = charge.get(device_id, 0.0) + take
                surplus -= take
                site_surplus = max(0.0, site_surplus - take)

        # A battery on a night timer charges in its window as fast as it
        # takes, from the grid what the surplus did not give, up to its level.
        # The other batteries do not discharge for it (``from_grid`` is left
        # out of the deficit below).
        from_grid = 0.0
        timed = set()
        for device_id, (window, level_pct) in self.house.grid_charge.items():
            if device_id not in led or device_id in mirrored or not window.during(end, hours):
                continue
            timed.add(device_id)
            sc = self._batteries[device_id]
            level = sc.capacity_kwh * min(level_pct, sc.max_soc_pct) / 100.0
            to_level = sc.ac_for_stored_kwh(level - led[device_id].stored_kwh, hours)
            take = min(max(0.0, to_level - charge.get(device_id, 0.0)),
                       charge_headroom(device_id), room(device_id))
            if take > 1e-12:
                charge[device_id] = charge.get(device_id, 0.0) + take
                from_grid += take

        # … then the other cars.
        for device_id, ev in self.state.evs.items():
            car(device_id, ev, pv_before_batteries=False)

        # Deficit of the zone (household + cars): batteries discharge.  One
        # regulating on the grid connection point also covers what the
        # separately billed loads still draw there.
        zone = (household + extra_load + sum(charge.values()) + sum(ev_kwh.values())
                - mirrored_out)
        deficit = max(0.0, zone - from_grid)
        behind = max(0.0, secondary_kwh - max(0.0, -zone))
        for device_id, sc in self._batteries.items():
            if device_id not in led or device_id in mirrored or charge.get(device_id, 0.0) > 0:
                continue
            if device_id in timed:
                continue   # in its charging window: it does not discharge
            peak = self.house.discharge_window.get(device_id)
            if peak is not None and not peak.during(end, hours):
                continue   # it covers the load only in its peak hours
            want = deficit + (behind if sc.own_meter == "grid_connection" else 0.0)
            if want <= 1e-12:
                continue
            # Regulating, it leaves part of the load at the meter (or gives a
            # little more than the load, which is then fed in).
            net, both = left_at_meter(
                sc.regulation.discharge_import_w, sc.regulation.discharge_export_w)
            wanted = max(0.0, want - net)
            soc = led[device_id].stored_kwh / sc.capacity_kwh * 100.0 if sc.capacity_kwh > 0 else None
            give = min(
                wanted, sc.discharge_limit_kw(soc) * hours,
                sc.ac_from_stored_kwh(usable(device_id), hours),
            )
            if give > 0 and give >= wanted - 1e-12:
                churn += min(both, give)
            if give > 0:
                discharge[device_id] = give
                for_zone = min(give, deficit)
                deficit -= for_zone
                behind = max(0.0, behind - (give - for_zone))

        # A battery resting at its minimum covers its self-consumption as the
        # device does: with what it charged this interval (PV surplus, its own
        # recharge), the rest as a steady draw from the grid.  Last, so no
        # other battery discharges for it.  Never above its minimum.
        topup: dict[str, float] = {}
        spent: dict[str, float] = {}
        for device_id, sc in self._batteries.items():
            if device_id not in led:
                continue
            lacks = short(device_id)
            if lacks <= 1e-12:
                continue
            # Discharged nothing (nothing usable); what it charged counts.
            gained = sc.stored_from_ac_kwh(charge.get(device_id, 0.0), hours)
            if lacks - gained > 1e-12 and sc.charge_efficiency > 0:
                topup[device_id] = (lacks - gained) / sc.charge_efficiency
            # The part of the self-consumption below the minimum is paid by
            # this interval's charge, not from the ledger at its old cost.
            spent[device_id] = min(_self_loss(sc, hours), lacks)
        return charge, discharge, ev_kwh, churn, topup, spent
