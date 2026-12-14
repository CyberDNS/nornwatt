"""Energy held for later and the saved figure (core/savings.py)."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nornwatt.core.models import StorageConstraints, ThresholdConstraints
from nornwatt.core.savings import (
    CAR_DEFAULT,
    DeviceLive,
    EvLive,
    Ledger,
    LiveSample,
    SavingsSlot,
    SavingsTracker,
    car_default_value,
    held_expected,
    saved_series,
    window_start,
)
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
HEATER = ThresholdConstraints(
    device_id="heater", bottom_threshold=50.0, top_threshold=55.0, unit="°C",
    direction="increases", rated_power_kw=2.0, active_rate_per_h=10.0, drift_rate_per_h=2.0,
)


def _sample(minutes: float, site_kw: float = 0.0, *, storage_kw: float = 0.0, stored: float = MIN,
            price: float = 0.30, ev: EvLive | None = None,
            devices: dict[str, DeviceLive] | None = None) -> LiveSample:
    return LiveSample(
        timestamp=T0 + timedelta(minutes=minutes), site_net_kw=site_kw,
        storage_kw={"bat": storage_kw}, stored_kwh={"bat": stored},
        ev={"cp": ev} if ev else {}, secondary=[], import_price=price, export_price=0.08,
        cost_basis={"bat": 0.20}, devices=devices or {},
    )


# ── held() per kind ──────────────────────────────────────────────────────────


def test_a_battery_ahead_holds_its_usable_energy_at_its_ledger_cost() -> None:
    tracker = SavingsTracker([BAT], step_minutes=60)
    tracker.tick(_sample(0, stored=5.0))
    tracker.state.unc["bat"] = Ledger(MIN, MIN * 0.10)      # empty: nothing usable
    assert tracker.held()["batteries"]["value_eur_per_kwh"] is None     # no plan yet
    assert tracker.held()["batteries"]["expected_eur"] == 0.0
    tracker.set_held_values(batteries={"bat": 0.45})
    entry = tracker.held()["batteries"]
    usable = 5.0 - MIN
    cost = usable * tracker.state.real["bat"].cost_per_kwh
    assert entry["kind"] == "batteries"
    assert entry["kwh"] == pytest.approx(usable)
    assert entry["cost_eur"] == pytest.approx(cost)
    assert entry["expected_eur"] == pytest.approx(usable * 0.45 - cost)


def test_a_battery_behind_holds_less_than_nothing() -> None:
    tracker = SavingsTracker([BAT], step_minutes=60)
    tracker.tick(_sample(0, stored=MIN))
    tracker.state.unc["bat"] = Ledger(6.0, 6.0 * 0.10)       # 5 kWh usable at 0.10
    tracker.set_held_values(batteries={"bat": 0.40})
    entry = tracker.held()["batteries"]
    assert entry["kwh"] == pytest.approx(-5.0)
    assert entry["cost_eur"] == pytest.approx(-0.50)
    # The real house will have to buy what the uncontrolled one has: 5 × 0.40 − 0.50.
    assert entry["expected_eur"] == pytest.approx(-1.50)


def _ev(kw: float, plugged: bool = True) -> EvLive:
    return EvLive(plugged=plugged, power_kw=kw, max_kw=11.0)


def test_a_car_charged_ahead_carries_across_sessions() -> None:
    # Target 5 kWh by 03:00; the real car charges 11 kWh at 0.20 in the
    # first hour, 6 kWh beyond it.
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
    tracker.set_held_values(cars={"ev1": 0.35})

    # Unplugged: the car carries its 6 kWh, at what they cost.
    entry = tracker.held()["ev1"]
    assert entry["kind"] == "car" and entry["charger_id"] is None
    assert entry["kwh"] == pytest.approx(6.0)
    assert entry["cost_eur"] == pytest.approx(1.20)
    assert entry["expected_eur"] == pytest.approx(6.0 * 0.35 - 1.20)

    # The next session takes them over: still held, now at the charger.
    tracker.tick(_sample(300, ev=_ev(0.0)))
    tracker.set_ev_goal("cp", 4.0, T0 + timedelta(minutes=480), vehicle_id="ev1")
    entry = tracker.held()["ev1"]
    assert entry["charger_id"] == "cp" and entry["vehicle_id"] == "ev1"
    assert entry["kwh"] == pytest.approx(6.0)
    assert entry["expected_eur"] == pytest.approx(6.0 * 0.35 - 1.20)


@pytest.mark.parametrize(("device", "real_value", "ahead"), [
    (COOLER, 18.5, True),     # colder than the thermostat would keep it: pre-cooled
    (COOLER, 20.0, False),
    (HEATER, 54.0, True),     # warmer: pre-heated
    (HEATER, 50.5, False),
])
def test_a_device_gap_is_energy_by_its_gain_and_rated_power(
    device: ThresholdConstraints, real_value: float, ahead: bool,
) -> None:
    tracker = SavingsTracker([BAT], step_minutes=60, devices=[device])
    middle = (device.bottom_threshold + device.top_threshold) / 2
    for m in (0, 1):    # the thermostat starts from the measured value
        tracker.tick(_sample(m, devices={device.device_id: DeviceLive(0.0, middle)}))
    tracker.tick(_sample(2, devices={device.device_id: DeviceLive(0.0, real_value)}))
    tracker.set_held_values(devices={device.device_id: 0.30})
    sim = tracker.state.devices[device.device_id]
    # The house that is ahead has paid for 2 kWh the other has not used yet.
    (sim.real_queue if ahead else sim.unc_queue).append([2.0, 0.50])
    entry = tracker.held()[device.device_id]
    model = tracker._thermal[device.device_id][0]
    gain = model.gains["cool" if device.direction == "reduces" else "heat"]
    kwh = (real_value - sim.value) / gain * device.rated_power_kw
    assert entry["kind"] == "device"
    assert entry["delta"] == pytest.approx(real_value - sim.value, abs=1e-4)   # in the device's unit
    assert entry["kwh"] == pytest.approx(kwh, abs=1e-4)
    assert (entry["kwh"] > 0) is ahead
    assert entry["cost_eur"] == pytest.approx(kwh * 0.25, abs=1e-4)     # its share of the 2 kWh
    assert entry["expected_eur"] == pytest.approx(kwh * 0.30 - kwh * 0.25 if ahead else kwh * 0.05, abs=1e-4)


def _cooler_behind(queue: list[list[float]], value: float = 0.30) -> dict:
    """The cooler 1 °C warmer than its thermostat (0.33 kWh to catch up),
    the thermostat's unmatched energy being *queue*."""
    tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER])
    for m in (0, 1):
        tracker.tick(_sample(m, devices={"cooler": DeviceLive(0.0, 19.0)}))
    tracker.tick(_sample(2, devices={"cooler": DeviceLive(0.0, 20.0)}))
    tracker.set_held_values(devices={"cooler": value})
    tracker.state.devices["cooler"].unc_queue[:] = queue
    return tracker.held()["cooler"]


def test_a_device_that_is_behind_is_valued_like_one_that_is_ahead() -> None:
    """The thermostat cooled at 0.60 €/kWh, catching up is expected to cost
    0.30: running later is expected to bring the difference, as a battery
    that holds less would."""
    entry = _cooler_behind([[1.0, 0.60]])
    assert entry["kwh"] < 0
    assert entry["expected_eur"] == pytest.approx(entry["kwh"] * (0.30 - 0.60), abs=1e-4)
    assert entry["expected_eur"] > 0
    # Catching up at a dearer price than the thermostat paid is a loss.
    dear = _cooler_behind([[1.0, 0.10]])
    assert dear["expected_eur"] == pytest.approx(dear["kwh"] * (0.30 - 0.10), abs=1e-4)
    assert dear["expected_eur"] < 0


def test_a_device_is_charged_for_the_energy_it_holds_only() -> None:
    """The thermostat has used 0.8 kWh more, the tank is 0.33 kWh behind:
    the kWh are those of the value difference and the cost is theirs (the
    oldest of the queue, matched first), not that of the whole queue."""
    entry = _cooler_behind([[0.2, 0.02], [0.6, 0.30]])
    kwh = -entry["kwh"]
    assert kwh == pytest.approx(1 / 3, abs=0.02)
    assert entry["cost_eur"] == pytest.approx(-(0.02 + (kwh - 0.2) * 0.5), abs=1e-4)
    # The value difference counts as held whatever the queue holds: a
    # shorter queue prices all of it as its own kWh, an empty one at nothing.
    short = _cooler_behind([[0.1, 0.04]])
    assert short["kwh"] == entry["kwh"]
    assert short["cost_eur"] == pytest.approx(-kwh * 0.40, abs=1e-4)
    none = _cooler_behind([])
    assert none["kwh"] == entry["kwh"] and none["delta"] == entry["delta"]
    assert none["cost_eur"] == 0.0
    assert none["expected_eur"] == pytest.approx(none["kwh"] * 0.30, abs=1e-4)


def test_slots_record_what_is_held() -> None:
    tracker = SavingsTracker([BAT], step_minutes=60)
    tracker.tick(_sample(0, stored=5.0))
    tracker.state.unc["bat"] = Ledger(MIN, MIN * 0.10)
    slots = [s for m in range(1, 62) for s in tracker.tick(_sample(m, stored=5.0))]
    assert slots[0].held["batteries"]["kwh"] == pytest.approx(4.0)


# ── The saved figure ─────────────────────────────────────────────────────────


def _row(slot: SavingsSlot) -> dict:
    return {"slot_start": slot.start, "saving": slot.saving, "components": slot.components,
            "uncontrolled_cost": slot.uncontrolled_cost, "real_cost": slot.real_cost,
            "held": slot.held}


def test_what_is_expected_becomes_booked_once_the_energy_is_used() -> None:
    """The real battery holds 1 kWh the uncontrolled one does not (at 0.20,
    worth 0.50): expected 0.30.  Used in the dear hour, it is booked."""
    tracker = SavingsTracker([BAT], step_minutes=60)
    tracker.tick(_sample(0, stored=2.0))
    tracker.state.unc["bat"] = Ledger(MIN, MIN * 0.20)
    tracker.set_held_values(batteries={"bat": 0.50})
    slots = [s for m in range(1, 61) for s in tracker.tick(_sample(m, stored=2.0, price=0.30))]
    slots += [s for m in range(61, 122) for s in tracker.tick(
        _sample(m, 0.0 if m <= 120 else 1.0, storage_kw=-1.0 if m <= 120 else 0.0,
                stored=max(MIN, 2.0 - (m - 60) / 60), price=0.50))]
    first, second = slots[:2]
    assert first.held["batteries"]["expected_eur"] == pytest.approx(0.30)
    assert second.held["batteries"]["kwh"] == pytest.approx(0.0, abs=1e-3)

    series = saved_series([_row(first), _row(second)], first.start, 60)
    assert series["expected_start"] == 0.0             # nothing before the window
    one, two = series["points"]
    assert one["booked"] == pytest.approx(0.0, abs=1e-3)
    assert one["saved"] == pytest.approx(0.30, abs=1e-3)      # all of it still expected
    assert two["booked"] == pytest.approx(0.30, abs=1e-2)     # 1 kWh at 0.50 against 0.20
    assert two["expected"] == pytest.approx(0.0, abs=1e-3)
    assert two["saved"] == pytest.approx(0.30, abs=1e-2)      # the same, now booked


def _rows() -> list[dict]:
    """Hourly rows over two local days; the first without ``held`` (recorded
    before it was)."""
    day = datetime(2026, 11, 14, 22).astimezone().astimezone(UTC)
    held = [None, {"batteries": {"kind": "batteries", "expected_eur": 0.5}},
            {"batteries": {"kind": "batteries", "expected_eur": 0.2},
             "ev1": {"kind": "car", "group": "cp", "expected_eur": -0.1}},
            None, {"heater": {"kind": "device", "expected_eur": 0.3}}]
    return [{"slot_start": day + timedelta(hours=h), "saving": 0.1 * (h + 1),
             "uncontrolled_cost": 0.0, "real_cost": 0.0,
             "components": {"batteries": 0.1 * (h + 1)}, "held": held[h]} for h in range(5)]


def test_a_row_without_held_enters_without_a_jump_and_releases_what_was_counted() -> None:
    rows = _rows()
    assert held_expected(None) == 0.0
    # What the first row with held holds was there before (the row before has
    # none): no change.
    series = saved_series(rows, rows[1]["slot_start"], 60)
    assert series["points"][0]["saved"] == pytest.approx(0.2)
    # 0.5 → 0.2 and a car from nothing at −0.1, between two rows with held.
    assert series["points"][1]["saved"] == pytest.approx(0.2 + 0.3 - 0.4)
    # A row without held: what was counted (−0.4) is released; the row after
    # it enters without a jump.
    assert series["points"][2]["expected"] == 0.0
    assert series["points"][2]["saved"] - series["points"][1]["saved"] == pytest.approx(0.4 + 0.4)
    assert series["points"][3]["saved"] - series["points"][2]["saved"] == pytest.approx(0.5)
    assert series["expected_change"] == pytest.approx(0.0)
    assert series["saved"] == pytest.approx(series["booked"] + series["expected_change"])


def test_energy_without_a_value_does_not_jump_when_it_gets_one() -> None:
    """Slots recomputed before the expected value was recorded carry the
    kWh without a value: the first slot with one is no gain of its hour."""
    t0 = datetime(2026, 11, 14, 8).astimezone().astimezone(UTC)

    def row(h: int, value: float | None, kwh: float = 5.0, car: float | None = 0.3) -> dict:
        held = {"batteries": {"kind": "batteries", "kwh": kwh, "value_eur_per_kwh": value,
                              "expected_eur": kwh * value - 0.5 if value is not None else 0.0},
                "ev1": {"kind": "car", "kwh": 2.0, "value_eur_per_kwh": car,
                        "expected_eur": 2.0 * car if car is not None else 0.0}}
        return {"slot_start": t0 + timedelta(hours=h), "saving": 0.0, "components": {}, "held": held,
                "uncontrolled_cost": 0.0, "real_cost": 0.0}

    rows = [row(0, None), row(1, None), row(2, 0.30), row(3, 0.30, kwh=6.0), row(4, 0.30, kwh=6.0, car=None)]
    series = saved_series(rows, rows[1]["slot_start"], 60)
    # Only the kWh added between two valued slots count: 1 kWh at 0.30.  The
    # car was counted from the first slot (0.60, before the window); losing
    # its value in the last slot releases that.
    assert [p["saved"] for p in series["points"]] == pytest.approx([0.0, 0.0, 0.30, 0.30 - 0.60])
    # A window that starts where the value is there counts from there.
    assert saved_series(rows, rows[3]["slot_start"], 60)["points"][0]["saved"] == pytest.approx(0.30)


def test_the_days_add_up_to_the_window() -> None:
    rows = _rows()
    start = rows[2]["slot_start"]          # holds 0.1 € net, before the window
    series = saved_series(rows, rows[3]["slot_start"], 60)
    assert series["expected_start"] == pytest.approx(0.1)
    series = saved_series(rows, start - timedelta(hours=2), 60)
    assert len(series["days"]) == 2
    assert sum(d["change"] for d in series["days"]) == pytest.approx(series["saved"])
    booked = sum(r["saving"] for r in rows)
    # 0.5 → 0.1 between the rows with held, released by the row without it.
    assert series["saved"] == pytest.approx(booked)
    assert sum(d["booked"] for d in series["days"]) == pytest.approx(booked)
    assert series["days"][-1]["expected_end"] == pytest.approx(0.3)


def test_groups_count_only_their_own_share() -> None:
    rows = _rows()
    cars = saved_series(rows, rows[0]["slot_start"], 60, {"cp"})
    assert cars["booked"] == 0.0                          # no car component booked
    assert [p["expected"] for p in cars["points"]] == [0.0, 0.0, pytest.approx(-0.1), 0.0, 0.0]
    batteries = saved_series(rows, rows[0]["slot_start"], 60, {"batteries"})
    assert batteries["points"][2]["expected"] == pytest.approx(0.2)


# ── The life of energy held for later ────────────────────────────────────────

NIGHT = datetime(2026, 11, 14, 22).astimezone().astimezone(UTC)   # local 22:00


def _car_life(values: dict[str, float] | None, *, vehicle_id: str | None = "ev1") -> list[dict]:
    """A car charges 11 kWh at 0.20 from 22:00 for a target of 5 kWh by
    midnight, which the uncontrolled car buys at 0.40 by then: 6 kWh ahead.
    It stays plugged in over a plan that no longer wants to charge ahead,
    leaves, and the next session after midnight needs all 6 kWh: the
    uncontrolled car buys them at 0.40 by 04:00.  *values*: what the plan of the charge-ahead gives
    (``set_held_values(cars=...)``), None: no plan gives one.  The slots as
    rows (hourly, booked over two local days)."""
    def sample(m: int, kw: float, price: float, plugged: bool = True) -> LiveSample:
        return LiveSample(
            timestamp=NIGHT + timedelta(minutes=m), site_net_kw=kw, storage_kw={}, stored_kwh={},
            ev={"cp": EvLive(plugged=plugged, power_kw=kw, max_kw=11.0)}, secondary=[],
            import_price=price, export_price=0.08,
        )

    tracker = SavingsTracker([], step_minutes=60)
    tracker.set_held_values(cars={CAR_DEFAULT: 0.30})       # what charging later costs
    tracker.tick(sample(0, 0.0, 0.20))
    deadline = NIGHT + timedelta(hours=2)
    tracker.set_ev_goal("cp", 5.0, deadline, vehicle_id=vehicle_id)
    if values is not None:
        tracker.set_held_values(cars=values)
    slots: list[SavingsSlot] = []
    for m in range(1, 121):
        if m == 61:
            tracker.set_ev_goal("cp", -6.0, deadline, vehicle_id=vehicle_id)
            tracker.set_held_values(cars={})                 # a plan without a charge-ahead
        kw = 11.0 if m <= 60 else 0.0
        slots += tracker.tick(sample(m, kw, 0.20 if m <= 60 else 0.40))
    for m in range(121, 181):                                # gone
        slots += tracker.tick(sample(m, 0.0, 0.40, plugged=False))
    tracker.tick(sample(181, 0.0, 0.40))      # back: the 6 kWh it holds are what it needs by 04:00
    tracker.set_ev_goal("cp", 0.0, NIGHT + timedelta(hours=6), vehicle_id=vehicle_id)
    for m in range(182, 421):
        slots += tracker.tick(sample(m, 0.0, 0.40))
    return [_row(slot) for slot in slots]


@pytest.mark.parametrize(("values", "value"), [
    ({"ev1": 0.35}, 0.35),          # the plan's learned value, kept after it is gone
    (None, 0.30),                   # no habits: what charging later costs
])
def test_one_charge_ahead_counts_once_its_expectation_then_its_booking(values, value) -> None:
    rows = _car_life(values)
    held = [r["held"].get("ev1") for r in rows]
    assert held[1]["kwh"] == pytest.approx(6.0)
    # Every slot that holds the energy has a value: the plan without a
    # charge-ahead does not take it away, nor does leaving.
    assert all(h["value_eur_per_kwh"] == pytest.approx(value) for h in held if h is not None)
    assert held[-1] is None                                  # bought

    series = saved_series(rows, rows[0]["slot_start"], 60)
    booked = sum(r["saving"] for r in rows)
    assert booked == pytest.approx(11.0 * (0.40 - 0.20), abs=1e-3)
    assert series["saved"] == pytest.approx(booked)          # once, as booked
    first, second = series["days"]
    expected = 6.0 * value - 1.20
    # The first day: the 5 kWh of its target booked, the 6 kWh ahead expected.
    assert first["change"] == pytest.approx(5.0 * 0.20 + expected, abs=1e-3)
    assert second["change"] == pytest.approx(6.0 * 0.20 - expected, abs=1e-3)   # booked in its place
    # A window of the second day alone shows what that day did, as the days do.
    assert saved_series(rows, second_day(rows), 60)["saved"] == pytest.approx(second["change"])


def second_day(rows: list[dict]) -> datetime:
    return next(r["slot_start"] for r in rows if r["slot_start"].astimezone().date()
                > rows[0]["slot_start"].astimezone().date())


def test_a_guest_car_is_valued_by_its_charger() -> None:
    held = [r["held"].get("cp") for r in _car_life(None, vehicle_id=None)]
    assert held[1]["vehicle_id"] is None and held[1]["kwh"] == pytest.approx(6.0)
    assert held[1]["value_eur_per_kwh"] == pytest.approx(0.30)


def test_a_newer_plan_value_replaces_a_cars_value() -> None:
    tracker = SavingsTracker([], step_minutes=60)
    tracker.set_held_values(cars={"ev1": 0.35, CAR_DEFAULT: 0.30})
    tracker.set_held_values(cars={"ev2": 0.25})
    tracker.set_held_values(cars={"ev1": 0.32})
    assert tracker.state.held_values["cars"] == {"ev1": 0.32, "ev2": 0.25, CAR_DEFAULT: 0.30}


def _held_row(h: int, saving: float, **held: tuple[float, float | None]) -> dict:
    """A row of hour *h* after ``NIGHT``: per car ``(kWh, value)`` at 0.20 a kWh."""
    return {"slot_start": NIGHT + timedelta(hours=h), "saving": saving, "components": {},
            "uncontrolled_cost": 0.0, "real_cost": 0.0,
            "held": {k: {"kind": "car", "kwh": kwh, "value_eur_per_kwh": v,
                         "expected_eur": kwh * v - kwh * 0.20 if v is not None else 0.0}
                     for k, (kwh, v) in held.items()}}


def test_a_value_lost_while_the_energy_is_held_releases_what_was_counted() -> None:
    rows = [_held_row(0, 0.0),
            _held_row(1, 0.0, ev1=(40.0, 0.30)),             # charged ahead: +4.00 expected
            _held_row(2, 0.0, ev1=(40.0, None)),             # the value is gone
            _held_row(3, 3.00)]                              # bought later
    series = saved_series(rows, rows[0]["slot_start"], 60)
    assert [p["saved"] for p in series["points"]] == pytest.approx([0.0, 4.00, 0.0, 3.00])
    assert series["saved"] == pytest.approx(3.00)


def test_energy_valued_late_releases_its_level_when_used() -> None:
    """Energy that got its value while held entered without a jump; once it
    is used what was counted since cancels, and only the booking stays."""
    rows = [_held_row(0, 0.0, ev1=(10.0, None)),
            _held_row(1, 0.0, ev1=(10.0, 0.30)),             # enters at 1.00: no jump
            _held_row(2, 0.0, ev1=(12.0, 0.30)),             # +2 kWh: +0.20
            _held_row(3, 1.30, ev1=(12.0, 0.30)) | {"held": {}}]   # used
    series = saved_series(rows, rows[0]["slot_start"], 60)
    assert [p["saved"] for p in series["points"]] == pytest.approx([0.0, 0.0, 0.20, 1.30])
    # A window that starts after part of it was counted releases that part.
    assert saved_series(rows, rows[3]["slot_start"], 60)["saved"] == pytest.approx(1.10)


def test_what_charging_a_car_later_costs_without_a_plan_value() -> None:
    day = datetime(2026, 11, 10).astimezone().astimezone(UTC)
    # Two whole past days: 4 cheap hours at 0.10 and 0.20, the rest at 0.40.
    past = [(day + timedelta(days=d, hours=h), 1.0, (0.10, 0.20)[d] if h < 4 else 0.40)
            for d in range(2) for h in range(24)]
    assert car_default_value(past, [0.5]) == pytest.approx(0.15)
    assert car_default_value(past[:24], [0.1, 0.2, 0.3, 0.4, 0.5]) == pytest.approx(0.2)   # one day: the plan's lower quarter
    assert car_default_value([], []) is None


@pytest.fixture
def brussels():
    before = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Brussels"
    time.tzset()
    yield
    if before is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = before
    time.tzset()


def test_windows_start_at_local_midnight_across_a_dst_change(brussels) -> None:
    # 2026-10-25: clocks go back at 03:00 CEST; that day has 25 hours.
    now = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)          # 10:00 CET
    assert window_start(1, now) == datetime(2026, 10, 25, 23, 0, tzinfo=UTC)
    assert window_start(2, now) == datetime(2026, 10, 24, 22, 0, tzinfo=UTC)   # midnight CEST
    assert window_start(2, now + timedelta(hours=14)) == datetime(2026, 10, 25, 23, 0, tzinfo=UTC)
    assert window_start(0, now) == window_start(1, now)


async def test_held_survives_storage(tmp_path: Path) -> None:
    db = SqliteStorageBackend(tmp_path / "h.db")
    await db.start()
    try:
        held = {"batteries": {"kind": "batteries", "kwh": 2.5, "expected_eur": 0.4},
                "cooler": {"kind": "device", "kwh": 0.3, "delta": -1.2, "expected_eur": 0.05}}
        await db.save_savings_slot(SavingsSlot(T0, 0.25, held=held))
        await db.save_savings_slot(SavingsSlot(T0 + timedelta(minutes=15), 0.25))
        with_held, nothing = await db.query_savings_slots(T0, T0 + timedelta(hours=1))
        assert with_held["held"] == held
        assert nothing["held"] == {}      # nothing held, not a slot recorded before held
    finally:
        await db.stop()


async def test_a_charge_ahead_after_a_slot_holding_nothing_shows_its_expectation(
        tmp_path: Path) -> None:
    """A house without batteries holds nothing between car sessions; the
    slot after that, read back from storage, counts a charge-ahead whole."""
    db = SqliteStorageBackend(tmp_path / "h.db")
    await db.start()
    try:
        car = {"ev1": {"kind": "car", "kwh": 10.0, "cost_eur": 2.0,
                       "value_eur_per_kwh": 0.35, "expected_eur": 1.5}}
        await db.save_savings_slot(SavingsSlot(T0, 1.0))
        await db.save_savings_slot(SavingsSlot(T0 + timedelta(hours=1), 1.0, held=car))
        rows = await db.query_savings_slots(T0, T0 + timedelta(hours=2))
    finally:
        await db.stop()
    series = saved_series(rows, T0, 60)
    assert [p["saved"] for p in series["points"]] == pytest.approx([0.0, 1.5])
    # A slot recorded before held existed enters without a jump.
    rows[0]["held"] = None
    assert saved_series(rows, T0, 60)["saved"] == pytest.approx(0.0)


def test_the_server_figures_and_the_plan_go_on_from_the_same_counted_expectation(monkeypatch) -> None:
    """Home's figures, their parts per group and the plan's continuation of
    the timeline all take the same rule: the charge-ahead counts once."""
    from nornwatt.server import Application

    app = Application.__new__(Application)
    app._savings = SavingsTracker([], step_minutes=60)
    monkeypatch.setattr(app, "_savings_groups", list, raising=False)
    rows = _car_life({"ev1": 0.35})
    held, booked = rows[1]["held"], sum(r["saving"] for r in rows)
    end = rows[-1]["slot_start"] + timedelta(hours=1)
    today, both = app._saved_figures(rows, end, windows=(1, 2))
    assert both["saved"] == pytest.approx(booked)
    assert sum(both["by_group"].values()) == pytest.approx(both["saved"])
    assert today["saved"] == pytest.approx(saved_series(rows, second_day(rows), 60)["saved"])

    # The plan goes on from the slot that still holds the 6 kWh: it uses
    # them, and what was expected of them gives way to what it books.
    recorded = rows[:2]
    app._plan_points = [{"slot_start": rows[2]["slot_start"], "end": end, "saving": 1.20,
                         "components": {}, "held": {}, "import_price": 0.40}]
    assert held["ev1"]["expected_eur"] == pytest.approx(0.90)
    plan = app._plan_saved(recorded, rows[2]["slot_start"], 5.0)
    assert plan[-1]["saved"] == pytest.approx(5.0 + 1.20 - 0.90)
