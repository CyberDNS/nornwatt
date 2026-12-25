"""Energy held for later and neutral holding (core/savings/).

A saving is booked only when it is realized: what one house paid ahead of
the other is open money of its group until the counterpart kWh are used or
bought, or the held energy loses its use."""

from __future__ import annotations

import os
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nornwatt.core.models import StorageConstraints, ThresholdConstraints
from nornwatt.core.savings import (
    DeviceLive,
    EvLive,
    Ledger,
    LiveSample,
    SavingsSlot,
    SavingsState,
    SavingsTracker,
    open_by_kind,
    open_total,
    saved_days,
    saved_figures,
    saved_series,
    window_start,
)
from nornwatt.core.savings.rebuild import state_from_slot
from nornwatt.storage.sqlite import SqliteStorageBackend

T0 = datetime(2026, 11, 15, 12, 0).astimezone().astimezone(UTC)   # local noon
BAT = StorageConstraints(
    device_id="bat", capacity_kwh=10.0, max_charge_kw=4.0, max_discharge_kw=4.0,
    charge_efficiency=1.0, discharge_efficiency=1.0, min_soc_pct=10.0,
)
MIN = 1.0
COOLER = ThresholdConstraints(
    device_id="cooler", bottom_threshold=18.0, top_threshold=20.0, unit="°C",
    direction="reduces", rated_power_kw=1.0, active_rate_per_h=2.0, drift_rate_per_h=1.0,
)


def _sample(minutes: float, site_kw: float = 0.0, *, storage_kw: float = 0.0, stored: float = MIN,
            price: float = 0.30, ev: EvLive | None = None, pv_kw: float | None = None,
            devices: dict[str, DeviceLive] | None = None, start: datetime = T0) -> LiveSample:
    return LiveSample(
        timestamp=start + timedelta(minutes=minutes), site_net_kw=site_kw,
        storage_kw={"bat": storage_kw}, stored_kwh={"bat": stored},
        ev={"cp": ev} if ev else {}, secondary=[], import_price=price, export_price=0.08,
        cost_basis={"bat": 0.20}, devices=devices or {}, pv_kw=pv_kw,
    )


def _run(tracker: SavingsTracker, samples: list[LiveSample]) -> list[SavingsSlot]:
    slots: list[SavingsSlot] = []
    for s in samples:
        slots += tracker.tick(s)
    return slots


def _twins() -> tuple[SavingsTracker, SavingsTracker]:
    """The same accounting with and without neutral holding (``raw``)."""
    neutral, raw = SavingsTracker([BAT], step_minutes=60), SavingsTracker([BAT], step_minutes=60)
    raw.neutral = False
    return neutral, raw


# ── Batteries ────────────────────────────────────────────────────────────────


def _hold_then(hour_b: list[LiveSample]) -> tuple[list[SavingsSlot], list[SavingsSlot]]:
    """Both batteries hold 2 kWh (1 usable) at 0.20.  Hour A: 1 kW load at
    0.30; the uncontrolled battery covers it, the real one holds.  Hour B:
    *hour_b*.  Returns the slots with and without neutral holding."""
    hour_a = [_sample(m, 1.0, stored=2.0) for m in range(61)]
    out = []
    for tracker in _twins():
        out.append(_run(tracker, hour_a + hour_b + [_sample(122, 0.0, stored=1.0, price=0.30)]))
    return out[0], out[1]


def _use(price: float) -> list[LiveSample]:
    """Hour B: the real battery covers the 1 kW load at *price*."""
    return [_sample(m, 0.0, storage_kw=-1.0, stored=2.0 - (m - 60) / 60, price=price)
            for m in range(61, 121)]


def test_a_hold_that_pays_off_is_booked_when_the_energy_is_used() -> None:
    (a, b), (raw_a, raw_b) = _hold_then(_use(0.50))[0][:2], _hold_then(_use(0.50))[1][:2]
    # Hour A: nothing booked; the real house paid 0.10 in advance (open).
    assert raw_a.components["batteries"] == pytest.approx(0.20 - 0.30)
    assert a.components["batteries"] == pytest.approx(0.0, abs=1e-9)
    assert a.saving == pytest.approx(0.0, abs=1e-9)
    entry = a.held["batteries"]
    assert entry["kwh"] == pytest.approx(1.0)
    assert entry["open_eur"] == pytest.approx(0.10)
    assert entry["since"] is not None
    # Hour B: the real battery uses it while the uncontrolled house buys at
    # 0.50: the pair (0.20 + 0.50 against 0.30 + 0.20) is booked whole.
    assert b.saving == pytest.approx((0.20 + 0.50) - (0.30 + 0.20))
    assert b.held["batteries"]["open_eur"] == pytest.approx(0.0, abs=1e-9)
    assert b.held["batteries"]["since"] is None
    # Over the life of the held energy the same as plain accounting books.
    assert a.saving + b.saving == pytest.approx(raw_a.saving + raw_b.saving)


def test_a_hold_that_does_not_pay_off_is_booked_as_a_loss_when_used() -> None:
    neutral, raw = _hold_then(_use(0.15))
    assert neutral[0].saving == pytest.approx(0.0, abs=1e-9)          # not before
    assert neutral[1].saving == pytest.approx((0.20 + 0.15) - (0.30 + 0.20))
    assert sum(s.saving for s in neutral) == pytest.approx(sum(s.saving for s in raw))


def test_held_energy_that_loses_its_use_books_its_open_money_then() -> None:
    # Hour B: 1 kW PV surplus.  The real battery stays as it is (exports);
    # the uncontrolled one stores it: both hold the same again, the real
    # house's kWh were worth no more than free PV.
    surplus = [_sample(m, -1.0, stored=2.0, pv_kw=1.0) for m in range(61, 121)]
    neutral, raw = _hold_then(surplus)
    a, b = neutral[:2]
    assert a.saving == pytest.approx(0.0, abs=1e-9)
    assert b.saving == pytest.approx(-0.10)                           # booked, a loss
    assert b.held["batteries"]["open_eur"] == pytest.approx(0.0, abs=1e-9)
    assert sum(s.saving for s in neutral) == pytest.approx(sum(s.saving for s in raw))


def test_the_uncontrolled_house_paying_first_is_open_below_zero() -> None:
    """The other direction: an uncontrolled battery at the grid connection
    covers a heat pump on its own tariff (0.18) at its ledger cost (0.20)
    while the real one keeps its energy: the uncontrolled house paid first."""
    sma = BAT.model_copy(update={"own_meter": "grid_connection"})
    tracker = SavingsTracker([sma], step_minutes=60)
    samples = [replace(_sample(m, 1.0, stored=5.0), secondary=[(1.0, 0.18)]) for m in range(62)]
    (slot,) = _run(tracker, samples)[:1]
    assert slot.saving == pytest.approx(0.0, abs=1e-9)
    assert slot.held["batteries"]["kwh"] == pytest.approx(1.0, abs=0.02)
    assert slot.held["batteries"]["open_eur"] == pytest.approx(-0.02, abs=1e-4)


def test_charging_for_later_sets_nothing_aside() -> None:
    """A night charge books nothing and leaves no open money: its result is
    booked when the energy is used."""
    tracker = SavingsTracker([BAT], step_minutes=60)
    samples = [_sample(m, 2.0, storage_kw=2.0, stored=MIN + 2.0 * m / 60, price=0.10)
               for m in range(62)]
    (slot,) = _run(tracker, samples)[:1]
    entry = slot.held["batteries"]
    assert entry["kwh"] == pytest.approx(2.0, abs=0.05)
    assert entry["open_eur"] == pytest.approx(0.0, abs=1e-6)
    assert slot.saving == pytest.approx(0.0, abs=1e-6)


# ── Held for later: what one house has already paid, one rule ──────────────

WORN = BAT.model_copy(update={"purchase_price_eur": 1000.0, "cycle_life": 1000})
"""Wear 1000 × 0.3 / (1000 × 10) = 0.03 € per stored kWh."""


def _night(minutes: float, site_kw: float, **kw) -> LiveSample:
    """A sample whose batteries' energy below the minimum cost what the
    night charge costs (0.10), so the ledgers' average cost is the charge's."""
    return replace(_sample(minutes, site_kw, **kw), cost_basis={"bat": 0.10})


def _night_charge_then_use() -> tuple[SavingsTracker, list[SavingsSlot]]:
    """Hour 0: the real battery charges 2 kWh from the grid at 0.10 while
    the uncontrolled one (at its minimum) does nothing.  Hours 1–2: the real
    battery covers the 1 kW load; the uncontrolled house buys it at 0.30."""
    tracker = SavingsTracker([WORN], step_minutes=60)
    samples = [_night(m, 2.0, storage_kw=2.0, stored=MIN + 2.0 * m / 60, price=0.10)
               for m in range(61)]
    samples += [_night(m, 0.0, storage_kw=-1.0, stored=MIN + 2.0 - (m - 60) / 60, price=0.30)
                for m in range(61, 181)]
    return tracker, _run(tracker, samples + [_night(182, 0.0, stored=MIN, price=0.30)])


def test_a_night_charge_is_held_at_what_it_cost_and_falls_as_it_is_used() -> None:
    charge, use, rest = _night_charge_then_use()[1][:3]
    entry = charge.held["batteries"]
    assert entry["kwh"] == pytest.approx(2.0, abs=0.05)
    assert entry["open_eur"] == pytest.approx(0.0, abs=1e-6)      # nothing set aside
    # The ledger's average cost carries the wear (0.06 over 3 stored kWh).
    assert entry["cost_eur"] == pytest.approx(2.0 * (0.30 + 0.06) / 3, abs=0.005)
    assert entry["held_eur"] == pytest.approx(2.0 * 0.10, abs=0.005)  # paid, wear aside
    assert open_by_kind(charge.held)["batteries"] == pytest.approx(entry["held_eur"])
    assert charge.saving == pytest.approx(0.0, abs=1e-6)            # Saved does not move
    # Half used: half still held; all used: nothing held, the saving booked
    # as it always was (0.30 bought by the other house against 0.10 and the
    # wear, 0.02 a kWh on the ledger's average).
    assert use.held["batteries"]["held_eur"] == pytest.approx(0.10, abs=0.005)
    assert rest.held["batteries"]["held_eur"] == pytest.approx(0.0, abs=0.005)
    assert charge.saving + use.saving + rest.saving == pytest.approx(
        2.0 * (0.30 - 0.10 - 0.06 / 3), abs=0.005)


def test_the_uncontrolled_battery_used_first_is_held_at_the_price_paid_instead() -> None:
    """Hour A of ``_hold_then``: the uncontrolled battery covers 1 kWh, the
    real house buys it at 0.30 and keeps its own 1 kWh (0.20 in the ledger):
    it paid 0.30 for the kWh it still holds."""
    (a, *_), _raw = _hold_then(_use(0.50))
    entry = a.held["batteries"]
    assert entry["open_eur"] == pytest.approx(0.10)
    assert entry["held_eur"] == pytest.approx(0.30)
    assert a.saving == pytest.approx(0.0, abs=1e-9)


def test_the_uncontrolled_house_ahead_is_held_below_zero() -> None:
    """The real battery sells 1 kWh to the grid; the uncontrolled one keeps
    its energy (0.20 a kWh): the uncontrolled house paid first."""
    tracker = SavingsTracker([BAT], step_minutes=60)
    samples = [_sample(m, -1.0, storage_kw=-1.0, stored=2.0 - m / 60) for m in range(61)]
    (slot,) = _run(tracker, samples + [_sample(62, 0.0, stored=1.0)])[:1]
    entry = slot.held["batteries"]
    assert entry["kwh"] == pytest.approx(-1.0, abs=0.02)
    assert entry["held_eur"] < 0.0
    assert entry["held_eur"] == pytest.approx(-0.20 + entry["open_eur"], abs=0.005)


def test_held_money_is_the_one_rule_for_old_rows_too() -> None:
    """A row recorded before ``held_eur``: the batteries' cost (wear in it)
    plus what was set aside; a car's or device's open money."""
    held = {"batteries": {"kind": "batteries", "kwh": 2.0, "cost_eur": 0.26, "open_eur": 0.04},
            "ev1": {"kind": "car", "kwh": 6.0, "cost_eur": 1.2, "open_eur": 1.2},
            "cooler": {"kind": "device", "kwh": -0.1, "cost_eur": -0.03}}
    assert open_by_kind(held) == {"batteries": pytest.approx(0.30), "car": pytest.approx(1.2),
                                  "device": pytest.approx(-0.03)}
    held["batteries"]["held_eur"] = 0.24
    assert open_total(held) == pytest.approx(0.24 + 1.2 - 0.03)


def test_a_rebuild_seeds_only_the_money_set_aside_with_its_kwh() -> None:
    """The money set aside belongs to the batteries both houses have
    (``open_kwh``); a battery the other house lacks seeds nothing, a row
    recorded before ``open_kwh`` seeds its ``kwh``."""
    def row(batteries: dict) -> dict:
        return {"slot_start": T0, "hours": 1.0, "held": {"batteries": batteries},
                "stored_detail": {"real": {"bat": 5.0}, "real_value": {"bat": 1.0}}}

    absent = {"kind": "batteries", "kwh": 4.0, "cost_eur": 0.8, "open_eur": 0.0,
              "held_eur": 0.8, "open_kwh": 0.0}
    assert not state_from_slot(row(absent), {})[0].battery_open.get("batteries")
    old = {"kind": "batteries", "kwh": 2.0, "cost_eur": 0.4, "open_eur": 0.1}
    assert state_from_slot(row(old), {})[0].battery_open["batteries"] == [[2.0, 0.1]]


def test_saved_plus_the_change_of_held_is_what_the_houses_paid_differently() -> None:
    """From equal batteries, with a battery charged at night and used, a car
    charged ahead and a cooler that ran first: over the window, saved =
    bill difference + change of what is held + wear difference, and what is
    held is the accounting's position at the end of every slot."""
    tracker = SavingsTracker([WORN], step_minutes=60, devices=[COOLER])
    model = tracker._thermal["cooler"][0]
    deadline = T0 + timedelta(hours=5)
    value, slots = 19.5, []
    for m in range(242):
        if m == 1:
            tracker.set_ev_goal("cp", 5.0, deadline, vehicle_id="ev1")
        on = m < 40
        cooler = 1.0 if on else 0.0
        if m <= 60:          # night charge, the car charges 11 kW
            battery, ev, base, stored, price = 2.0, 11.0, 0.0, MIN + 2.0 * m / 60, 0.10
        elif m <= 180:       # the battery covers the 1 kW load
            battery, ev, base, stored, price = -1.0, 0.0, 1.0, MIN + 2.0 - (m - 60) / 60, 0.30
        else:
            battery, ev, base, stored, price = 0.0, 0.0, 1.0, MIN, 0.30
        slots += tracker.tick(_night(
            m, base + battery + ev + cooler, storage_kw=battery, stored=stored, price=price,
            ev=_ev(ev), devices={"cooler": DeviceLive(cooler, value)}))
        value += model.rate(value, None, {"cool": 1.0 if on else 0.0}) / 60
    assert len(slots) == 4
    for slot in slots:
        assert open_total(slot.held) == pytest.approx(slot.position, abs=1e-3)
    kinds = open_by_kind(slots[0].held)
    assert kinds["batteries"] > 0.15 and kinds["car"] > 0.5
    saved = sum(s.saving for s in slots)
    bills = sum(s.uncontrolled_bill - s.real_bill for s in slots)
    wear = sum(s.uncontrolled_wear - s.real_wear for s in slots)
    assert saved == pytest.approx(bills + open_total(slots[-1].held) + wear, abs=1e-3)


def test_settled_less_the_change_of_open_is_plain_accounting() -> None:
    """Over any window: settled saving − change of open money = what plain
    accounting books (here a hold, a partial use, a hold again)."""
    samples = [_sample(m, 1.0, stored=3.0) for m in range(61)]
    samples += [_sample(m, 0.0, storage_kw=-1.0, stored=3.0 - (m - 60) / 60, price=0.45)
                for m in range(61, 91)]
    samples += [_sample(m, 1.0, stored=2.5) for m in range(91, 182)]
    neutral, raw = _twins()
    slots, plain = _run(neutral, samples), _run(raw, samples)
    opened = slots[-1].held["batteries"]["open_eur"]
    assert opened != pytest.approx(0.0)
    assert sum(s.saving for s in slots) - opened == pytest.approx(sum(s.saving for s in plain))
    assert sum(s.position for s in slots[-1:]) == pytest.approx(neutral.position())


# ── The reference afternoon (2026-12-16, built from its numbers) ──────────────


def test_the_reference_afternoon_neither_jumps_nor_falls_while_the_real_house_holds() -> None:
    """11:00–17:00 UTC, quarter hours.  Until 13:15 both houses store the
    PV surplus; from 13:15 the uncontrolled battery covers the house (0.75
    kWh a quarter hour) while the real batteries hold and the house buys at
    0.41.  Plain accounting books a loss every quarter hour there; with
    neutral holding the saved line stays flat and the open money grows by
    what it lost.  No plan value enters anything, so nothing jumps."""
    day = datetime(2026, 12, 16, 11, 0, tzinfo=UTC)
    big = BAT.model_copy(update={"capacity_kwh": 20.0, "max_charge_kw": 5.0, "max_discharge_kw": 5.0})
    samples = []
    real = 10.0
    for m in range(361):
        if m < 135:                       # storing 2 kW of PV surplus, both houses
            real = 10.0 + 2.0 * m / 60
            samples.append(_sample(m, 0.0, storage_kw=2.0, stored=real, price=0.41, pv_kw=3.0, start=day))
        else:                             # the house needs 3 kW, the real batteries hold
            samples.append(_sample(m, 3.0, stored=real, price=0.41, start=day))
    out = []
    for neutral in (True, False):
        tracker = SavingsTracker([big], step_minutes=15)
        tracker.neutral = neutral
        tracker.tick(samples[0])
        for house in (tracker.state.real, tracker.state.unc):
            house["bat"] = Ledger(10.0, 3.70)              # 0.37 €/kWh
        tracker.state.battery_usable.clear()
        out.append(_run(tracker, samples[1:]))
    slots, plain = out
    holding = [s for s in slots if s.start >= day + timedelta(hours=2, minutes=15)]
    storing = [s for s in slots if day + timedelta(minutes=30) <= s.start < day + timedelta(hours=2)]
    # No jump around 11:30–12:15 and nothing booked while both store.
    assert all(abs(s.saving) < 1e-6 for s in storing)
    # Plain accounting falls every quarter hour while the real house holds;
    # settled stays flat; the open money grows by what plain accounting lost.
    lost = [p.saving for p in plain if p.start >= day + timedelta(hours=2, minutes=15)]
    assert all(x < -0.02 for x in lost)
    assert all(abs(s.saving) < 1e-6 for s in holding)
    grown = holding[-1].held["batteries"]["open_eur"] - storing[-1].held["batteries"]["open_eur"]
    since = sum(p.saving for p in plain if p.start >= day + timedelta(hours=2))
    assert grown == pytest.approx(-since, abs=1e-4)          # held is stored rounded
    assert holding[-1].held["batteries"]["kwh"] > 8.0


# ── Cars ─────────────────────────────────────────────────────────────────────


def _ev(kw: float, plugged: bool = True) -> EvLive:
    return EvLive(plugged=plugged, power_kw=kw, max_kw=11.0)


def _charged_ahead() -> SavingsTracker:
    """Target 5 kWh by 03:00; the real car charges 11 kWh at 0.20 in the
    first hour, 6 kWh beyond it, and leaves after the deadline."""
    tracker = SavingsTracker([BAT], step_minutes=60)
    tracker.tick(_sample(0, ev=_ev(0.0)))
    deadline = T0 + timedelta(hours=3)
    tracker.set_ev_goal("cp", 5.0, deadline, vehicle_id="ev1")
    for m in range(1, 182):
        if m == 61:
            tracker.set_ev_goal("cp", -6.0, deadline, vehicle_id="ev1")
        kw = 11.0 if m <= 60 else 0.0
        tracker.tick(_sample(m, kw, price=0.20 if m <= 60 else 0.40, ev=_ev(kw)))
    for m in range(182, 242):
        tracker.tick(_sample(m, ev=_ev(0.0, plugged=False)))
    return tracker


def test_a_car_charged_ahead_is_open_until_the_uncontrolled_car_buys_it() -> None:
    tracker = _charged_ahead()
    entry = tracker.held()["ev1"]
    assert entry["kind"] == "car" and entry["charger_id"] is None
    assert entry["kwh"] == pytest.approx(6.0)
    assert entry["open_eur"] == pytest.approx(1.20)       # paid in advance, not booked
    assert "expected_eur" not in entry and "value_eur_per_kwh" not in entry

    # Next session: the uncontrolled car must buy 4 kWh more; it does so
    # at once (no plan of PV) at 0.40 and is matched with 4 of the 6 kWh.
    tracker.tick(_sample(300, ev=_ev(0.0)))
    tracker.set_ev_goal("cp", 4.0 - 6.0, T0 + timedelta(minutes=480), vehicle_id="ev1")
    assert tracker.held()["ev1"]["open_eur"] == pytest.approx(1.20)


def test_a_cut_back_charge_ahead_is_booked_as_a_loss() -> None:
    tracker = _charged_ahead()
    tracker.tick(_sample(300, ev=_ev(0.0)))
    # The car holds only 4 kWh of what it was ahead: 2 kWh have lost their use.
    tracker.set_ev_goal("cp", 1.0, T0 + timedelta(minutes=480), vehicle_id="ev1", held_kwh=4.0)
    assert tracker.held()["ev1"]["open_eur"] == pytest.approx(0.80)
    slots = _run(tracker, [_sample(m, ev=_ev(0.0)) for m in range(301, 362)])
    assert slots[0].components["cp"] == pytest.approx(-0.40)
    assert slots[0].ev_saving == pytest.approx(-0.40)


def test_a_guest_leaving_with_energy_ahead_books_it() -> None:
    tracker = SavingsTracker([BAT], step_minutes=60)
    tracker.tick(_sample(0, ev=_ev(0.0)))
    tracker.set_ev_goal("cp", 2.0, T0 + timedelta(hours=1))
    # The uncontrolled car charges the 2 kWh at once; the real one 4 kWh.
    samples = [_sample(m, 4.0, price=0.25, ev=_ev(4.0)) for m in range(1, 61)]
    samples += [_sample(m, ev=_ev(0.0, plugged=False)) for m in range(61, 122)]
    slots = _run(tracker, samples)
    # 2 kWh ahead of the target, no car to keep them: booked when it leaves.
    assert sum(s.components.get("cp", 0.0) for s in slots) == pytest.approx(-2.0 * 0.25, abs=0.01)
    assert "cp" not in tracker.held()


# ── Threshold devices ────────────────────────────────────────────────────────


def _cooler_run(real_on: list[bool], real_kw: float = 1.0, price=lambda m: 0.30,
                value: float = 19.5) -> tuple[SavingsTracker, list[SavingsSlot]]:
    """The real cooler per minute as *real_on* says, its measured value
    following the tracker's own thermal model (so the head start is exact)."""
    tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER])
    model = tracker._thermal["cooler"][0]
    slots: list[SavingsSlot] = []
    for m, on in enumerate(real_on):
        slots += tracker.tick(_sample(m, real_kw if on else 0.0, price=price(m),
                                      devices={"cooler": DeviceLive(real_kw if on else 0.0, value)}))
        value += model.rate(value, None, {"cool": 1.0 if on else 0.0}) / 60
    return tracker, slots


def test_a_device_the_uncontrolled_thermostat_ran_for_first_is_open_below_zero() -> None:
    # From 19.5 °C both drift up; at 20 °C the thermostat runs (30 min in),
    # the real cooler stays off: it is behind by what the thermostat used.
    tracker, slots = _cooler_run([False] * 50)
    entry = tracker.held()["cooler"]
    sim = tracker.state.devices["cooler"]
    assert sim.unc_kwh > 0.2
    assert entry["kwh"] == pytest.approx(-sim.unc_kwh, abs=0.02)
    assert entry["open_eur"] == pytest.approx(-sim.unc_kwh * 0.30, abs=0.01)
    assert entry["delta"] > 0                                      # warmer: behind
    assert sum(s.components.get("cooler", 0.0) for s in slots) == pytest.approx(0.0, abs=0.01)


def test_catching_up_completes_the_pair_and_books_it() -> None:
    # The thermostat runs from 30 min at 0.30; the real cooler catches up
    # from 60 min, at 0.18: the pair books the price difference.
    on = [False] * 60 + [True] * 25 + [False] * 40
    tracker, slots = _cooler_run(on, price=lambda m: 0.30 if m < 60 else 0.18)
    sim = tracker.state.devices["cooler"]
    matched = sim.matched_kwh
    assert matched > 0.3
    booked = sum(s.components.get("cooler", 0.0) for s in slots)
    assert booked == pytest.approx(matched * (0.30 - 0.18), abs=0.02)


def test_the_real_cooler_ahead_is_open_above_zero() -> None:
    tracker, _slots = _cooler_run([True] * 15 + [False] * 5)
    entry = tracker.held()["cooler"]
    assert entry["kwh"] > 0.2 and entry["open_eur"] > 0.05
    assert entry["open_eur"] == pytest.approx(entry["kwh"] * 0.30, abs=0.01)


def test_energy_beyond_the_head_start_is_booked_as_it_occurs() -> None:
    """The real cooler draws 1.2 kW where its value moves as at 1 kW: the
    house that ran ahead used more than the head start it holds.  That
    remainder has no counterpart: booked at once, not piled up."""
    tracker, slots = _cooler_run([True] * 20 + [False] * 45, real_kw=1.2)
    sim = tracker.state.devices["cooler"]
    entry = tracker.held()["cooler"]
    assert sum(q[0] for q in sim.real_queue) == pytest.approx(max(0.0, entry["kwh"]), abs=1e-6)
    assert sum(s.components.get("cooler", 0.0) for s in slots) < -0.01   # the remainder, a cost


# ── A recompute agrees with the running accounting ───────────────────────────


def test_a_recompute_from_a_checkpoint_gives_the_same_open_money() -> None:
    samples = [_sample(m, 1.0, stored=3.0) for m in range(61)]
    samples += [_sample(m, 0.0, storage_kw=-1.0, stored=3.0 - (m - 60) / 60, price=0.45)
                for m in range(61, 91)]
    samples += [_sample(m, 1.0, stored=2.5) for m in range(91, 182)]
    running = SavingsTracker([BAT], step_minutes=60)
    first = _run(running, samples[:61])
    checkpoint = running.state.to_dict()
    rest = _run(running, samples[61:])
    again = SavingsTracker([BAT], step_minutes=60, state=SavingsState.from_dict(checkpoint))
    again.resume(at=samples[60].timestamp)
    replayed = _run(again, samples[61:])
    assert [s.held["batteries"]["open_eur"] for s in replayed] == pytest.approx(
        [s.held["batteries"]["open_eur"] for s in rest])
    assert [s.saving for s in replayed] == pytest.approx([s.saving for s in rest])
    # From the recorded slot alone (no checkpoint): the same open money.
    row = {"slot_start": first[0].start, "hours": 1.0, "held": first[0].held,
           "stored_detail": {"real": first[0].real_stored, "uncontrolled": first[0].uncontrolled_stored,
                             "real_value": first[0].real_stored_value,
                             "uncontrolled_value": first[0].uncontrolled_stored_value}}
    state, _values = state_from_slot(row, {})
    assert sum(q[1] for q in state.battery_open["batteries"]) == pytest.approx(
        first[0].held["batteries"]["open_eur"])


def test_a_state_of_the_previous_version_is_taken_over() -> None:
    data = SavingsState(real={"bat": Ledger(3.0, 0.6)}, unc={"bat": Ledger(2.0, 0.4)}).to_dict()
    data["version"] = 2
    data.pop("battery_open")
    data["held_values"] = {"batteries": {"bat": 0.4}}
    state = SavingsState.from_dict(data)
    assert state is not None and state.battery_open == {}
    tracker = SavingsTracker([BAT], step_minutes=60, state=state)
    _run(tracker, [_sample(0, 0.0, stored=3.0), _sample(1, 0.0, stored=3.0)])
    # What was held when it was taken over waits at no money.
    assert tracker.held()["batteries"]["kwh"] == pytest.approx(1.0)
    assert tracker.held()["batteries"]["open_eur"] == pytest.approx(0.0)


# ── The figures: one place, parts add up ─────────────────────────────────────


def _row(start: datetime, components: dict[str, float], held: dict | None) -> dict:
    saving = sum(components.values())
    return {"slot_start": start, "saving": saving, "uncontrolled_cost": saving, "real_cost": 0.0,
            "components": components, "held": held}


def test_groups_and_kinds_add_up_to_the_total() -> None:
    held = {"batteries": {"kind": "batteries", "kwh": 3.0, "open_eur": 0.15},
            "ev1": {"kind": "car", "kwh": 6.0, "open_eur": 1.2, "group": "cp"},
            "cooler": {"kind": "device", "kwh": -0.065, "open_eur": -0.025, "delta": 0.24}}
    rows = [_row(T0 - timedelta(hours=1), {"batteries": 0.3}, None),
            _row(T0, {"batteries": 0.1, "cp": 0.4, "cooler": -0.02}, held)]
    (fig,) = saved_figures(rows, T0 + timedelta(minutes=30), ["batteries", "cp", "cooler"], 60,
                           windows=(1,))
    assert fig["saved"] == pytest.approx(0.3 + 0.48)            # today, both rows
    assert sum(fig["by_group"].values()) == pytest.approx(fig["saved"])
    assert fig["open"] == pytest.approx(0.15 + 1.2 - 0.025)
    assert fig["open_by_kind"] == {"batteries": 0.15, "car": 1.2, "device": -0.025}
    assert sum(fig["open_by_kind"].values()) == pytest.approx(fig["open"])
    assert fig["held_by_group"]["cooler"]["delta"] == pytest.approx(0.24)
    assert open_total(held, {"cp"}) == pytest.approx(1.2)
    assert open_by_kind(None) == {"batteries": 0.0, "car": 0.0, "device": 0.0}
    days = saved_days(rows, T0 - timedelta(hours=2), ["batteries", "cp"], 60)
    assert sum(d["saved"] for d in days.values()) == pytest.approx(0.78)
    series = saved_series(rows, T0, 60)
    assert series["open_start"] == 0.0 and series["open_end"] == pytest.approx(fig["open"])


def test_windows_start_at_local_midnight_across_a_dst_change() -> None:
    if not hasattr(time, "tzset"):
        pytest.skip("needs time.tzset")
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Luxembourg"
    time.tzset()
    try:
        now = datetime(2026, 3, 29, 12, 0, tzinfo=UTC)          # the day clocks go forward
        assert window_start(1, now) == datetime(2026, 3, 28, 23, 0, tzinfo=UTC)
        assert window_start(2, now) == datetime(2026, 3, 27, 23, 0, tzinfo=UTC)
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


async def test_held_survives_storage(tmp_path: Path) -> None:
    db = SqliteStorageBackend(tmp_path / "h.db")
    await db.start()
    try:
        held = {"batteries": {"kind": "batteries", "kwh": 2.5, "cost_eur": 0.9, "open_eur": 0.12,
                              "since": T0.isoformat()},
                "cooler": {"kind": "device", "kwh": 0.3, "delta": -1.2, "open_eur": 0.05}}
        await db.save_savings_slot(SavingsSlot(T0, 0.25, held=held))
        await db.save_savings_slot(SavingsSlot(T0 + timedelta(minutes=15), 0.25))
        with_held, nothing = await db.query_savings_slots(T0, T0 + timedelta(hours=1))
        assert with_held["held"] == held
        assert nothing["held"] == {}
    finally:
        await db.stop()
