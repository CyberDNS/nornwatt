"""Energy held for later and the saved figure (core/savings.py)."""

from __future__ import annotations

import os
import time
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
    SavingsTracker,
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
    entry = tracker.held()[device.device_id]
    sim = tracker.state.devices[device.device_id].value
    model = tracker._thermal[device.device_id][0]
    gain = model.gains["cool" if device.direction == "reduces" else "heat"]
    assert entry["kind"] == "device"
    assert entry["delta"] == pytest.approx(real_value - sim, abs=1e-4)   # in the device's unit
    assert entry["kwh"] == pytest.approx((real_value - sim) / gain * device.rated_power_kw, abs=1e-4)
    assert (entry["kwh"] > 0) is ahead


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


def test_rows_without_held_count_as_nothing_held() -> None:
    rows = _rows()
    assert held_expected(None) == 0.0
    # The window starts after the row without held: it starts from 0.
    series = saved_series(rows, rows[1]["slot_start"], 60)
    assert series["expected_start"] == 0.0
    assert series["points"][0]["saved"] == pytest.approx(0.2 + 0.5)
    # A row in the window without held: nothing held then.
    assert series["points"][2]["expected"] == 0.0


def test_the_days_add_up_to_the_window() -> None:
    rows = _rows()
    start = rows[2]["slot_start"]          # holds 0.1 € net, before the window
    series = saved_series(rows, rows[3]["slot_start"], 60)
    assert series["expected_start"] == pytest.approx(0.1)
    series = saved_series(rows, start - timedelta(hours=2), 60)
    assert len(series["days"]) == 2
    assert sum(d["change"] for d in series["days"]) == pytest.approx(series["saved"])
    booked = sum(r["saving"] for r in rows)
    assert series["saved"] == pytest.approx(booked + 0.3)
    assert sum(d["booked"] for d in series["days"]) == pytest.approx(booked)
    assert series["days"][-1]["expected_end"] == pytest.approx(0.3)


def test_groups_count_only_their_own_share() -> None:
    rows = _rows()
    cars = saved_series(rows, rows[0]["slot_start"], 60, {"cp"})
    assert cars["booked"] == 0.0                          # no car component booked
    assert [p["expected"] for p in cars["points"]] == [0.0, 0.0, pytest.approx(-0.1), 0.0, 0.0]
    batteries = saved_series(rows, rows[0]["slot_start"], 60, {"batteries"})
    assert batteries["points"][2]["expected"] == pytest.approx(0.2)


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
        with_held, without = await db.query_savings_slots(T0, T0 + timedelta(hours=1))
        assert with_held["held"] == held
        assert without["held"] is None
    finally:
        await db.stop()
