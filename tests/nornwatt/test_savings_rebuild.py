"""Recorded savings are recomputed from the 5-minute history when the
baseline changes (#170)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from nornwatt.assets.fleet import VehicleFleet
from nornwatt.core.device_model import DeviceCategory, DeviceSpec
from nornwatt.core.models import Measurement, StorageConstraints, ThresholdConstraints
from nornwatt.core.savings import (
    BASELINE_VERSION,
    PLUG_IN,
    ChargerBaseline,
    DeviceLive,
    EvLive,
    LiveSample,
    SavingsSlot,
    SavingsState,
    SavingsTracker,
)
from nornwatt.core.savings.bridge import (
    BRIDGE_TOLERANCE_EUR,
    DROPPED_AT_RECOMPUTE,
    PastSession,
    bill_bridge,
    dropped_positions,
)
from nornwatt.core.savings.rebuild import (
    HistoryBucket,
    RebuildSession,
    rebuild_slots,
    session_goals,
    state_from_slot,
)
from nornwatt.storage.sqlite import SqliteStorageBackend

T0 = datetime(2026, 11, 20, 18, 0, tzinfo=UTC)
FIVE = timedelta(minutes=5)
BAT = StorageConstraints(
    device_id="bat", capacity_kwh=10.0, max_charge_kw=4.0, max_discharge_kw=4.0,
    charge_efficiency=1.0, discharge_efficiency=1.0, min_soc_pct=10.0,
)


def _bucket(n: int, *, site_kw: float, car_kw: float = 0.0, price: float = 0.30,
            battery_kw: float = 0.0, stored: float = 1.0,
            secondary: list[tuple[float, float]] | None = None) -> HistoryBucket:
    return HistoryBucket(
        start=T0 + n * FIVE, site_net_kw=site_kw, storage_kw={"bat": battery_kw},
        stored_kwh={"bat": stored}, ev_kw={"cp": car_kw}, secondary=secondary or [],
        import_price=price, export_price=0.08, cost_basis={"bat": 0.20},
    )


COOLER = ThresholdConstraints(
    device_id="cooler", bottom_threshold=18.0, top_threshold=20.0, unit="°C",
    direction="reduces", rated_power_kw=1.0, active_rate_per_h=2.0, drift_rate_per_h=1.0,
)


def test_recorded_threshold_device_energy_is_booked_again_on_the_recomputed_flows() -> None:
    """The real cooler ran from 18:00 to 19:00 (0.40 €/kWh), the recorded
    uncontrolled one from 19:00 to 20:00 (0.30), 1 kW each; the batteries sat
    empty.  The thermostat is not simulated again: the recorded energy and
    values are booked, the uncontrolled kWh 0.10 € cheaper.  The made-up
    values do not follow the energy, so the pairs are checked without the
    head start of neutral holding."""
    tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER])
    tracker.neutral = False
    buckets = []
    for n in range(24):
        first = n < 12
        real, unc = (1.0, 0.0) if first else (0.0, 1.0)
        buckets.append(HistoryBucket(
            start=T0 + n * FIVE, site_net_kw=0.5 + real, storage_kw={"bat": 0.0},
            stored_kwh={"bat": 1.0}, ev_kw={}, secondary=[],
            import_price=0.40 if first else 0.30, export_price=0.08, cost_basis={"bat": 0.20},
            devices={"cooler": (DeviceLive(real, 19.0 + n / 100), DeviceLive(unc, 20.0 - n / 100))},
        ))
    buckets.append(_bucket(24, site_kw=0.5, price=0.30))   # closes the last hour
    slots = rebuild_slots(tracker, buckets, [], FIVE, {})
    first, second = slots[:2]
    assert first.devices["cooler"]["real_kwh"] == pytest.approx(1.0)
    assert first.devices["cooler"]["unc_kwh"] == pytest.approx(0.0)
    assert "cooler" not in first.components
    assert second.devices["cooler"]["unc_kwh"] == pytest.approx(1.0)
    assert second.devices["cooler"]["unc_value"] == pytest.approx(20.0 - 0.23)
    assert second.components["cooler"] == pytest.approx(0.30 - 0.40)
    # Both houses pay the same bill for the rest of the load.
    assert first.real_bill == pytest.approx(1.5 * 0.40)
    assert first.uncontrolled_bill == pytest.approx(0.5 * 0.40)


def test_a_session_goal_is_the_energy_charged_by_the_planned_time() -> None:
    session = RebuildSession("cp", T0, T0 + timedelta(hours=12))
    energy = {"cp": [(T0 + timedelta(hours=h), 2.0) for h in range(12)]}
    due = T0 + timedelta(hours=5)
    (with_goal,) = session_goals([session], energy, {0: due})
    assert (with_goal.need_kwh, with_goal.deadline) == (10.0, due)
    (no_plan,) = session_goals([session], energy, {0: None})
    assert no_plan.need_kwh is None and no_plan.deadline is None
    # Nothing charged before the planned time: no goal to hold the baseline to.
    (idle,) = session_goals([session], {"cp": []}, {0: due})
    assert idle.need_kwh is None


def test_recorded_car_charging_is_compared_with_charging_at_plug_in() -> None:
    """Plugged in at 18:00 (0.50 €/kWh), the real car charged its 11 kWh from
    20:00 to 21:00 (0.20).  Against a charger that starts at plug-in, that
    saved 11 × 0.30."""
    tracker = SavingsTracker([BAT], step_minutes=60, chargers={"cp": ChargerBaseline(PLUG_IN)})
    buckets = []
    for n in range(36):                                   # 18:00 – 21:00
        charging = n >= 24
        buckets.append(_bucket(n, site_kw=11.0 if charging else 0.0, car_kw=11.0 if charging else 0.0,
                               price=0.50 if n < 12 else 0.30 if n < 24 else 0.20))
    buckets.append(_bucket(36, site_kw=0.0, price=0.20))  # closes the last hour
    session = RebuildSession("cp", T0, None, need_kwh=11.0, deadline=T0 + timedelta(hours=12))
    slots = rebuild_slots(tracker, buckets, [session], FIVE, {"cp": 11.0})
    first, _, third = slots[:3]
    assert first.uncontrolled_ev_kwh == pytest.approx(11.0)       # at plug-in, at 0.50
    assert first.uncontrolled_bill == pytest.approx(5.50)
    assert third.real_bill == pytest.approx(2.20)
    assert sum(s.saving for s in slots) == pytest.approx(11.0 * 0.30)
    assert third.components["cp"] == pytest.approx(11.0 * 0.30)


def test_a_missing_bucket_is_a_gap_and_a_new_session_starts_fresh() -> None:
    tracker = SavingsTracker([BAT], step_minutes=60, chargers={"cp": ChargerBaseline(PLUG_IN)})
    buckets = [_bucket(n, site_kw=1.0) for n in range(12)]
    buckets += [_bucket(n, site_kw=1.0) for n in range(24, 37)]      # one hour missing
    slots = rebuild_slots(tracker, buckets, [], FIVE, {"cp": 11.0})
    assert [s.hours for s in slots] == pytest.approx([1.0, 1.0])
    assert [s.start for s in slots] == [T0, T0 + timedelta(hours=2)]
    assert tracker._max_gap_s == 120.0      # ready for live samples again


def _car_night(n0: int, hours: int, charge: int, kw: float) -> list[HistoryBucket]:
    """*hours* of 5-minute buckets from bucket *n0*: the car charges *kw* in
    the first *charge* buckets."""
    return [_bucket(n0 + n, site_kw=kw if n < charge else 0.0, car_kw=kw if n < charge else 0.0)
            for n in range(hours * 12)]


def _two_nights() -> tuple[list[HistoryBucket], list[RebuildSession], dict]:
    """Night 1: the target needs 5 kWh by +3 h, the car charges 11 (6 ahead),
    stays plugged past the deadline, the next target (8 kWh more, a day
    later) takes over and it leaves at +4 h.  Night 2 (+6 h … +10 h): the
    target needs 4 kWh by +9 h, the car charges 4."""
    buckets = _car_night(0, 6, 12, 11.0) + _car_night(72, 5, 12, 4.0)
    buckets.append(_bucket(132, site_kw=0.0))
    sessions = [RebuildSession("cp", T0, T0 + timedelta(hours=4), need_kwh=11.0,
                               deadline=T0 + timedelta(hours=3)),
                RebuildSession("cp", T0 + timedelta(hours=6), T0 + timedelta(hours=10))]
    due1, due2 = T0 + timedelta(hours=3), T0 + timedelta(hours=9)
    goals = {"cp": [
        (T0 + timedelta(minutes=1), {"remaining_kwh": 5.0, "deadline": due1, "vehicle_id": "ev1"}),
        (T0 + timedelta(minutes=61), {"remaining_kwh": -6.0, "deadline": due1, "vehicle_id": "ev1"}),
        (T0 + timedelta(minutes=190), {"remaining_kwh": 8.0, "deadline": due1 + timedelta(days=1),
                                       "vehicle_id": "ev1"}),
        (T0 + timedelta(minutes=361), {"remaining_kwh": 4.0, "deadline": due2, "vehicle_id": "ev1"}),
    ]}
    return buckets, sessions, goals


def test_goals_from_the_plans_give_what_live_gives() -> None:
    """The car's goals replayed from the recorded plans: it leaves after the
    deadline and keeps the 6 kWh it charged ahead, which the uncontrolled
    car buys the next night — the same as live (and not the session's own
    goal, 11 kWh from what the car charged)."""
    buckets, sessions, goals = _two_nights()
    tracker = SavingsTracker([BAT], step_minutes=60)
    slots = rebuild_slots(tracker, buckets, sessions, FIVE, {"cp": 11.0}, goals=goals)
    assert tracker.pop_corrections() == []
    unc = sum(s.uncontrolled_ev_kwh for s in slots)
    assert unc == pytest.approx(5.0 + 4.0 + 6.0)
    assert "ev1" not in tracker.state.ev_carry

    live = SavingsTracker([BAT], step_minutes=60)
    live._max_gap_s = FIVE.total_seconds() * 1.5      # samples every 5 minutes
    live_slots: list[SavingsSlot] = []
    pending = list(goals["cp"])
    for b in [buckets[0]] + buckets:
        at = b.start + FIVE if live._last_ts is not None else b.start
        while pending and pending[0][0] <= at:
            live.set_ev_goal("cp", **pending.pop(0)[1])
        plugged = any(s.covers(b.start + FIVE / 2) for s in sessions)
        live_slots += live.tick(LiveSample(
            timestamp=at, site_net_kw=b.site_net_kw, storage_kw=dict(b.storage_kw),
            stored_kwh=dict(b.stored_kwh), ev={"cp": EvLive(plugged, b.ev_kw["cp"] if plugged else 0.0, 11.0)},
            secondary=[], import_price=b.import_price, export_price=b.export_price,
            cost_basis=dict(b.cost_basis)))
    assert sum(s.uncontrolled_ev_kwh for s in live_slots) == pytest.approx(unc)
    assert live.state.ev_carry == tracker.state.ev_carry


def test_a_session_change_closes_the_session_and_keeps_what_was_charged_ahead() -> None:
    """The next session starts in the bucket the first one ends: the first is
    closed as at an unplug, so the energy charged ahead stays with the car."""
    buckets, sessions, goals = _two_nights()
    sessions[1] = RebuildSession("cp", T0 + timedelta(hours=4), T0 + timedelta(hours=10))
    goals["cp"] = goals["cp"][:3]
    tracker = SavingsTracker([BAT], step_minutes=60)
    rebuild_slots(tracker, buckets[:60], sessions, FIVE, {"cp": 11.0}, goals=goals)
    (carry,) = tracker.state.ev_carry["ev1"]
    assert carry[0] == pytest.approx(6.0)


def test_an_early_unplug_is_recalculated_into_the_rebuilt_slots() -> None:
    """The car leaves at +1.5 h, before its deadline: the uncontrolled car
    charges its 5 kWh backwards from there, partly in the hour already closed
    (a correction)."""
    buckets = _car_night(0, 3, 6, 11.0)
    sessions = [RebuildSession("cp", T0, T0 + timedelta(minutes=90))]
    goals = {"cp": [(T0 + timedelta(minutes=1),
                     {"remaining_kwh": 5.0, "deadline": T0 + timedelta(hours=3), "vehicle_id": "ev1"})]}
    tracker = SavingsTracker([BAT], step_minutes=60)
    slots = rebuild_slots(tracker, buckets, sessions, FIVE, {"cp": 4.0}, goals=goals)
    corrections = tracker.pop_corrections()
    assert corrections and corrections[0].start == T0
    total = sum(s.uncontrolled_ev_kwh for s in slots) + sum(c.uncontrolled_ev_kwh for c in corrections)
    assert total == pytest.approx(5.0)
    (carry,) = tracker.state.ev_carry["ev1"]
    assert carry[0] == pytest.approx(0.5)


# ── Server ───────────────────────────────────────────────────────────────────


async def _app(tmp_path: Path):
    from nornwatt.core.config import AppConfig
    from nornwatt.core.control.change_gate import ChangeGate
    from nornwatt.core.control.ledger import BatteryCostLedger
    from nornwatt.server import Application

    app = Application.__new__(Application)
    sma = BAT.model_copy(update={"own_meter": "grid_connection"})
    app._cfg = AppConfig(
        devices={
            "hp": DeviceSpec(id="hp", category=DeviceCategory.CONSUMER, type="differential",
                             import_tariff="heatpump"),
            "grid": DeviceSpec(id="grid", category=DeviceCategory.METER, type="tasmota"),
            "bat": DeviceSpec(id="bat", category=DeviceCategory.BATTERY, type="zendure"),
        },
        default_tariff_id="household",
    )
    app._tariffs = {"household": object(), "heatpump": object()}
    app._registry = SimpleNamespace(get=lambda did: SimpleNamespace(
        category=DeviceCategory.CONSUMER if did == "hp" else DeviceCategory.METER))
    app._grid_meter_id = "grid"
    app._pv_device_id = None
    app._threshold_constraints = []
    app._power_charges = None
    app._storage_constraints = [sma]
    app._fleet = VehicleFleet({})
    app._ev_weekly_plans = {}
    app._ledger = BatteryCostLedger()
    app._ledger.initialise("bat", 5.0, 0.20)
    app._pv_opportunity_price = 0.08
    app._mqtt_publisher = None
    app._planned_savings = {}
    app._dry_run_log_gate = ChangeGate()
    app._tariff_price_cache = (float("inf"), {"household": 0.40, "heatpump": 0.18})
    app._savings = SavingsTracker([sma], step_minutes=60)
    app._storage = SqliteStorageBackend(tmp_path / "h.db")
    await app._storage.start()
    return app


async def test_recorded_slots_are_recomputed_once_from_the_history(tmp_path: Path) -> None:
    """Two recorded hours in which only the heat pump ran (2 kW on its own
    tariff) and the real battery held its 5 kWh.  The old baseline saw no
    difference; an SMA-like battery on its own would have fed the heat pump."""
    app = await _app(tmp_path)
    db = app._storage
    try:
        now = T0 + timedelta(hours=2, minutes=7)
        t = T0
        while t < now:
            for device_id, power, soc in (("grid", 2000.0, None), ("hp", 2000.0, None), ("bat", 0.0, 50.0)):
                await db.write(Measurement(device_id=device_id, timestamp=t, power_w=power, soc_pct=soc))
            t += timedelta(seconds=30)
        for hour in range(2):
            slot = SavingsSlot(start=T0 + timedelta(hours=hour), hours=1.0, real_cost=0.36,
                               uncontrolled_cost=0.36 + 0.05, price_hours=0.40,
                               components={"batteries": 0.0, "cooler": 0.05})
            await db.save_savings_slot(slot)
        assert app._savings.state.baseline == 0

        await app._rebuild_savings(now)

        rows = await db.query_savings_slots(T0 - timedelta(days=1), now)
        assert [r["slot_start"] for r in rows] == [T0, T0 + timedelta(hours=1)]
        for n, row in enumerate(rows, start=1):
            # The uncontrolled battery covered the heat pump: 2 kWh at its ledger cost
            # (0.20) where the grid would have cost 0.18.  The real battery still
            # holds them: that difference is open, not booked (neutral holding).
            assert row["uncontrolled_battery_kwh"] == pytest.approx(-2.0, abs=0.01)
            assert row["components"]["batteries"] == pytest.approx(0.0, abs=1e-6)
            assert row["held"]["batteries"]["open_eur"] == pytest.approx(
                -n * 2.0 * (0.20 - 0.18), abs=0.002)
            assert row["components"]["cooler"] == pytest.approx(0.05)     # kept as recorded
            assert row["saving"] == pytest.approx(0.05, abs=0.002)
            assert row["import_price"] == pytest.approx(0.40)
            assert "value_eur_per_kwh" not in row["held"]["batteries"]
        state = app._savings.state
        assert state.baseline == BASELINE_VERSION
        assert state.rebuilt["slots"] == 2 and state.rebuilt["before"] == pytest.approx(0.10)
        assert state.rebuilt["after"] == pytest.approx(0.10, abs=0.004)
        assert state.unc["bat"].stored_kwh == pytest.approx(1.0, abs=0.05)   # emptied into the heat pump
        # Saved with the marker: the next start does not do it again.
        _, saved = await db.load_savings_state()
        assert SavingsState.from_dict(saved).baseline == BASELINE_VERSION
    finally:
        await db.stop()


async def test_a_recompute_goes_on_from_the_slot_recorded_before_the_history(
        tmp_path: Path) -> None:
    """The hour before the 5-minute history begins is recorded: the real
    battery held 5 kWh, the uncontrolled one 1 kWh (empty down to its
    minimum).  The recompute goes on from there: the uncontrolled battery
    has nothing to feed the heat pump with (started level, it would have
    been given the real battery's 5 kWh).  A checkpoint the recorded slots
    match is where a later recompute starts; one they do not is no use."""
    app = await _app(tmp_path)
    db = app._storage
    try:
        now = T0 + timedelta(hours=2, minutes=7)
        t = T0
        while t < now:
            for device_id, power, soc in (("grid", 2000.0, None), ("hp", 2000.0, None), ("bat", 0.0, 50.0)):
                await db.write(Measurement(device_id=device_id, timestamp=t, power_w=power, soc_pct=soc))
            t += timedelta(seconds=30)
        before = SavingsSlot(start=T0 - timedelta(hours=1), hours=1.0, real_cost=0.4,
                             uncontrolled_cost=0.4, price_hours=0.40, real_bill=0.4,
                             uncontrolled_bill=0.4, components={"batteries": 0.0},
                             real_stored={"bat": 5.0}, uncontrolled_stored={"bat": 1.0},
                             real_stored_value={"bat": 1.0}, uncontrolled_stored_value={"bat": 0.2},
                             position=0.8)
        await db.save_savings_slot(before)
        for hour in range(2):
            await db.save_savings_slot(SavingsSlot(
                start=T0 + timedelta(hours=hour), hours=1.0, real_cost=0.36,
                uncontrolled_cost=0.36, price_hours=0.40, components={"batteries": 0.0}))

        await app._rebuild_savings(now)

        rows = await db.query_savings_slots(T0 - timedelta(days=1), now)
        assert [r["slot_start"] for r in rows] == [T0 + timedelta(hours=h) for h in (-1, 0, 1)]
        for row in rows[1:]:
            assert row["uncontrolled_battery_kwh"] == pytest.approx(0.0, abs=0.01)
            assert row["components"]["batteries"] == pytest.approx(0.0, abs=0.002)
            assert row["detail"]["position"] == pytest.approx(0.8, abs=0.01)
        assert app._savings.state.unc["bat"].stored_kwh == pytest.approx(1.0, abs=0.01)

        good = app._savings.state.to_dict()
        bad = SavingsState.from_dict(good)
        bad.unc["bat"].value_eur += 1.0
        await db.save_savings_checkpoint(T0 + timedelta(hours=1), bad.to_dict())
        await db.save_savings_checkpoint(T0 + timedelta(hours=2), good)
        start, state, seed = await app._rebuild_start(rows, T0, now, 60)
        assert start == T0 + timedelta(hours=2) and seed is None
        assert state.unc["bat"].stored_kwh == pytest.approx(1.0, abs=0.01)
        await db.delete_savings_checkpoints(T0 + timedelta(hours=2))
        assert await app._rebuild_start(rows, T0, now, 60) == (T0, None, rows[0])

        # The bridge as support reads it.
        import httpx

        transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
            r = await c.get("/api/savings/bridge", params={"start": T0.isoformat()})
        assert r.status_code == 200, r.text
        bridge = r.json()
        assert bridge["window"]["start"] == T0.isoformat()
        assert bridge["window"]["held_change"] == pytest.approx(0.0, abs=0.01)
        assert bridge["window"]["residual"] == pytest.approx(0.0, abs=BRIDGE_TOLERANCE_EUR)
        assert bridge["all_time"]["held_change"] == pytest.approx(0.8, abs=0.01)
        assert bridge["recomputed"]["slots"] == 2
    finally:
        await db.stop()


async def test_nothing_recorded_means_nothing_to_recompute(tmp_path: Path) -> None:
    app = await _app(tmp_path)
    try:
        before = app._savings
        await app._rebuild_savings(T0)
        assert app._savings is before and before.state.baseline == BASELINE_VERSION
        assert before.state.rebuilt is None
    finally:
        await app._storage.stop()


async def test_a_threshold_device_is_booked_again_from_its_recorded_energy(tmp_path: Path) -> None:
    """One recorded hour in which both coolers used 1 kWh at 0.40 €.  The old
    accounting booked -0.05 € for it (an uncontrolled battery that was never
    really there); recomputed, the same energy at the same price saves
    nothing.  A device without a recorded energy keeps its component."""
    app = await _app(tmp_path)
    app._threshold_constraints = [COOLER]
    app._savings = SavingsTracker(app._storage_constraints, step_minutes=60, devices=[COOLER])
    db = app._storage
    try:
        now = T0 + timedelta(hours=1, minutes=7)
        t = T0
        while t < now:
            for device_id, power, soc in (("grid", 1000.0, None), ("hp", 0.0, None), ("bat", 0.0, 10.0)):
                await db.write(Measurement(device_id=device_id, timestamp=t, power_w=power, soc_pct=soc))
            t += timedelta(seconds=30)
        slot = SavingsSlot(start=T0, hours=1.0, real_cost=0.40, uncontrolled_cost=0.40 - 0.05 + 0.02,
                           price_hours=0.40, components={"batteries": 0.0, "cooler": -0.05, "fridge": 0.02})
        slot.devices = {"cooler": {"real_kwh": 1.0, "unc_kwh": 1.0, "real_value": 19.0, "unc_value": 19.5}}
        await db.save_savings_slot(slot)

        await app._rebuild_savings(now)

        (row,) = await db.query_savings_slots(T0 - timedelta(days=1), now)
        assert row["components"]["cooler"] == pytest.approx(0.0, abs=1e-6)
        assert row["components"]["fridge"] == pytest.approx(0.02)
        assert row["detail"]["devices"]["cooler"]["unc_kwh"] == pytest.approx(1.0)
        assert row["real_bill"] == pytest.approx(0.40, abs=0.005)
        sim = app._savings.state.devices["cooler"]
        assert sim.real_kwh == pytest.approx(1.0) and sim.unc_kwh == pytest.approx(1.0)
    finally:
        await db.stop()


def test_a_charge_against_the_setpoint_is_found_in_the_execution_log() -> None:
    """The Zendure on 2026-12-05 (1.2 kW charger): sent -800 W and 0 W, it
    charged 1199 W for hours.  Regulation noise, a charge it was sent, an
    observed device and a slot logged for a minute do not count."""
    from nornwatt.core.savings.rebuild import charged_on_its_own

    def row(minute: int, device: str, setpoint: float | None, measured: float, **kw) -> dict:
        return {"slot_start": T0 + timedelta(minutes=minute), "device_id": device, "seconds": 900.0,
                "setpoint_w": setpoint, "measured_w": measured, "observed": False, **kw}

    found = charged_on_its_own(
        [
            row(0, "zen", -800.0, 1199.0),
            row(15, "zen", 0.0, 1199.0),
            row(15, "sma", 253.0, -139.0),
            row(30, "zen", 1200.0, 1199.0),              # as sent
            row(45, "zen", -800.0, 300.0),               # not at its power
            row(60, "zen", -800.0, 1199.0, observed=True),
            row(75, "zen", -800.0, 1199.0, seconds=60.0),
            row(90, "zen", None, 1199.0),
            row(105, "car", 0.0, 9000.0),                # not a battery
        ],
        {"zen": 1.2, "sma": 3.0}, timedelta(minutes=15),
    )
    assert found == {T0: frozenset({"zen"}), T0 + timedelta(minutes=15): frozenset({"zen"})}


async def test_the_recompute_takes_the_cars_goals_from_the_recorded_plans(tmp_path: Path) -> None:
    """Each plan with recorded inputs made while the car was plugged in gives
    its goal, as live (with what the car holds as the bound); plans outside
    the session, predicted goals and plans without inputs give none."""
    from nornwatt.assets.ev import EvChargingGoal
    from nornwatt.core.models import EnergyPlan
    from nornwatt.core.optimizer import OptimizationContext
    from nornwatt.replay.inputs import compress, dump_inputs

    app = await _app(tmp_path)
    try:
        due = T0 + timedelta(hours=10)

        def goal(**kw) -> EvChargingGoal:
            return EvChargingGoal(
                asset_id="ev1", device_id="cp", capacity_kwh=60.0, max_charge_kw=11.0,
                min_charge_kw=1.4, charge_limit_soc_pct=80.0, target_soc_pct=80.0,
                target_by=due, charge_curve=[], current_soc_pct=50.0, connected=True,
                phase1_required_kwh=18.0, phase2_required_kwh=0.0, phase2_duration_h=0.0,
                phase2_start_time=due, **kw)

        async def plan(at: datetime, goals: list[EvChargingGoal] | None) -> None:
            ctx = OptimizationContext(device_states={}, storage_constraints=[], forecasts={},
                                      horizon=timedelta(hours=24), ev_charging_goals=goals or [])
            await app._storage.save_plan_snapshot(
                EnergyPlan(created_at=at, step_minutes=15, intents=[], flows=[]),
                inputs=compress(dump_inputs(ctx)) if goals is not None else None)

        await plan(T0 - timedelta(hours=1), [goal()])                       # before the plug-in
        await plan(T0 + timedelta(minutes=15), [goal()])
        await plan(T0 + timedelta(minutes=30), None)                         # no inputs recorded
        await plan(T0 + timedelta(minutes=45), [goal(predicted=True)])      # a goal of a car away
        sessions = [RebuildSession("cp", T0, T0 + timedelta(hours=2))]
        goals = await app._recorded_ev_goals(sessions, T0 - timedelta(hours=2), T0 + timedelta(hours=3))
        assert [at for at, _ in goals["cp"]] == [T0 + timedelta(minutes=15), T0 + timedelta(minutes=45)]
        (_, first), (_, second) = goals["cp"]
        assert first["remaining_kwh"] == pytest.approx(18.0) and first["deadline"] == due
        assert first["vehicle_id"] == "ev1" and first["held_kwh"] == pytest.approx(30.0)
        assert first["room_kwh"] == pytest.approx(30.0)    # 50 % up to full
        assert second == {"remaining_kwh": None, "deadline": None}
    finally:
        await app._storage.stop()


# ── A recompute goes on from the state the accounting had at its start ───

# 0.003 €/kWh: 500 € × 30 % lost / (5000 cycles × 10 kWh)
WORN = BAT.model_copy(update={"purchase_price_eur": 500.0, "cycle_life": 5000})
DUE = T0 + timedelta(hours=3)


def _ahead() -> tuple[list[HistoryBucket], list[RebuildSession], dict]:
    """Four hours.  Hour 0 (0.20 €/kWh): the real battery charges 4 kWh and
    the car 6 kWh, all its target asks for by +3 h.  Hour 1 (0.30): idle.
    Hours 2 and 3 (0.40): the real battery covers 2 kWh of load.  The
    uncontrolled car buys its 6 kWh at the last moment (hour 2), the
    uncontrolled battery has nothing to give: at +2 h the real house holds
    4 kWh in the battery and 6 in the car beyond the uncontrolled one."""
    buckets: list[HistoryBucket] = []
    stored = 1.0
    for n in range(48):
        hour = n // 12
        battery = 4.0 if hour == 0 else -2.0 if hour == 2 else 0.0
        car = 12.0 if n < 6 else 0.0
        load = 2.0 if hour == 2 else 0.5
        buckets.append(_bucket(n, site_kw=load + battery + car, car_kw=car, battery_kw=battery,
                               stored=stored, price=(0.20, 0.30, 0.40, 0.40)[hour]))
        stored += battery / 12.0
    buckets.append(_bucket(48, site_kw=0.5, stored=stored, price=0.40))
    sessions = [RebuildSession("cp", T0, T0 + timedelta(hours=5))]
    goals = {"cp": [(T0 + timedelta(minutes=1),
                     {"remaining_kwh": 6.0, "deadline": DUE, "vehicle_id": "ev1"})]}
    return buckets, sessions, goals


def _replay(start: datetime | None = None, state: SavingsState | None = None,
            checkpoints: dict | None = None) -> tuple[SavingsTracker, list[SavingsSlot]]:
    buckets, sessions, goals = _ahead()
    tracker = SavingsTracker([WORN], step_minutes=60, state=state)
    slots = rebuild_slots(
        tracker, [b for b in buckets if start is None or b.start >= start], sessions, FIVE,
        {"cp": 12.0}, goals=goals, start=start if state is not None else None,
        checkpoints=checkpoints, keep=lambda at: True,
    )
    return tracker, slots


def _row(slot: SavingsSlot) -> dict:
    """*slot* as ``query_savings_slots`` returns it."""
    return {
        "slot_start": slot.start, "hours": slot.hours, "real_cost": slot.real_cost,
        "uncontrolled_cost": slot.uncontrolled_cost, "real_bill": slot.real_bill,
        "uncontrolled_bill": slot.uncontrolled_bill, "import_price": slot.import_price,
        "stored_detail": {"real": slot.real_stored, "uncontrolled": slot.uncontrolled_stored,
                          "real_value": slot.real_stored_value,
                          "uncontrolled_value": slot.uncontrolled_stored_value,
                          "real_wear": slot.real_stored_wear,
                          "uncontrolled_wear": slot.uncontrolled_stored_wear},
        "held": slot.held,
        "detail": {"evs": slot.evs, "devices": slot.devices, "position": slot.position,
                   "wear": {"real": slot.real_wear, "uncontrolled": slot.uncontrolled_wear}},
    }


def _same(a: list[SavingsSlot], b: list[SavingsSlot]) -> None:
    assert [s.start for s in a] == [s.start for s in b]
    for x, y in zip(a, b):
        for name in ("real_cost", "uncontrolled_cost", "real_bill", "uncontrolled_bill",
                     "uncontrolled_ev_kwh", "uncontrolled_battery_kwh", "real_wear",
                     "uncontrolled_wear", "position"):
            assert getattr(x, name) == pytest.approx(getattr(y, name), abs=1e-6), (x.start, name)
        assert x.held == y.held


def test_a_recompute_starting_while_the_uncontrolled_car_owes_lets_it_buy_all() -> None:
    """At +2 h the uncontrolled car still owes the 6 kWh the real car charged
    ahead.  A recompute from there goes on from that state: the uncontrolled
    car buys them before its deadline, the slots are those of a replay over
    the whole time, and the saving, the bills and the held energy add up
    across the boundary.  Started level (as before), what the real house
    held beyond the other disappears, and the bridge shows it."""
    checkpoints: dict = {}
    _, whole = _replay(checkpoints=checkpoints)
    state = SavingsState.from_dict(checkpoints[T0 + timedelta(hours=2)])
    assert state.evs["cp"].real_kwh - state.evs["cp"].unc_kwh == pytest.approx(6.0)
    _, window = _replay(T0 + timedelta(hours=2), state)
    _same(window, whole[2:])
    rows = [_row(s) for s in whole[:2] + window]
    assert sum(r["detail"]["evs"].get("cp", {}).get("unc_kwh", 0.0) for r in rows) == pytest.approx(6.0)
    assert bill_bridge(rows).residual == pytest.approx(0.0, abs=BRIDGE_TOLERANCE_EUR)
    assert bill_bridge(rows[2:], rows[1]).residual == pytest.approx(0.0, abs=BRIDGE_TOLERANCE_EUR)

    _, level = _replay(T0 + timedelta(hours=2))
    rows = [_row(s) for s in whole[:2] + level]
    assert bill_bridge(rows[2:], rows[1]).residual == pytest.approx(whole[1].position)


def test_batteries_holding_different_amounts_go_on_as_they_were() -> None:
    """At +2 h the real battery holds 4 kWh (bought at 0.20 €/kWh, with their
    wear) the uncontrolled one does not.  A recompute from there does not
    give them to the uncontrolled battery: it has nothing to cover the load
    with, the real battery's 2 kWh save what they cost and their wear less."""
    checkpoints: dict = {}
    _, whole = _replay(checkpoints=checkpoints)
    state = SavingsState.from_dict(checkpoints[T0 + timedelta(hours=2)])
    assert state.real["bat"].stored_kwh - state.unc["bat"].stored_kwh == pytest.approx(4.0)
    wear = state.real["bat"].wear_eur
    assert wear > 0
    tracker, window = _replay(T0 + timedelta(hours=2), state)
    assert window[0].uncontrolled_battery_kwh == pytest.approx(0.0)
    assert window[0].components == pytest.approx(whole[2].components)
    assert window[0].components["batteries"] > 0
    assert tracker.state.unc["bat"].stored_kwh == pytest.approx(1.0)
    rows = [_row(s) for s in whole[:2] + window]
    # No held energy appears or disappears between the last old slot and
    # the first recomputed one.
    bridge = bill_bridge(rows[2:3], rows[1])
    assert bridge.residual == pytest.approx(0.0, abs=BRIDGE_TOLERANCE_EUR)
    assert bridge.wear_difference == pytest.approx(-window[0].real_wear)
    assert window[0].real_wear == pytest.approx(wear - tracker.state.real["bat"].wear_eur)


def test_two_recomputes_with_other_starts_give_the_same_slots_where_they_overlap() -> None:
    checkpoints: dict = {}
    _replay(checkpoints=checkpoints)
    _, from_one = _replay(T0 + timedelta(hours=1),
                          SavingsState.from_dict(checkpoints[T0 + timedelta(hours=1)]))
    _, from_two = _replay(T0 + timedelta(hours=2),
                          SavingsState.from_dict(checkpoints[T0 + timedelta(hours=2)]))
    _same(from_two, from_one[1:])


def test_a_recorded_slot_gives_the_state_a_checkpoint_gives() -> None:
    """Without a checkpoint the state comes from the last recorded slot
    before the window: what each battery held and cost, what the car held
    ahead in its session, its goal.  The recompute then gives the slots a
    checkpoint gives."""
    checkpoints: dict = {}
    _, whole = _replay(checkpoints=checkpoints)
    _, sessions, goals = _ahead()
    state, values = state_from_slot(_row(whole[1]), {"cp": sessions[0]}, {"cp": goals["cp"][0][1]})
    assert values == {}
    ev = state.evs["cp"]
    assert (ev.mode, ev.vehicle_id, ev.deadline_dt()) == ("deadline", "ev1", DUE)
    assert ev.real_kwh - ev.unc_kwh == pytest.approx(6.0) and ev.need_kwh == pytest.approx(6.0)
    _, window = _replay(T0 + timedelta(hours=2), state)
    _same(window, whole[2:])


def test_a_recorded_slot_gives_what_a_car_carries_and_the_devices() -> None:
    """Between sessions a car's held energy is what it carries; a threshold
    device's held energy is what one thermostat still has to catch up."""
    row = {
        "slot_start": T0, "hours": 1.0, "stored_detail": None,
        "held": {
            "ev1": {"kind": "car", "kwh": 3.0, "cost_eur": 0.6, "vehicle_id": "ev1", "charger_id": None},
            "guest": {"kind": "car", "kwh": 1.0, "cost_eur": 0.2, "vehicle_id": None, "charger_id": None},
            "cooler": {"kind": "device", "kwh": -0.5, "cost_eur": -0.15},
        },
        "detail": {"devices": {"cooler": {"real_value": 19.5, "unc_value": 18.9}}},
    }
    state, values = state_from_slot(row, {})
    assert state.ev_carry == {"ev1": [[3.0, 0.6]]}
    assert state.evs == {}
    sim = state.devices["cooler"]
    assert (sim.value, sim.unc_kwh, sim.unc_queue) == (18.9, 0.5, [[0.5, 0.15]])
    assert values == {"cooler": 19.5}
    assert SavingsTracker([], 60, state=state).position() == pytest.approx(0.6 - 0.15)


def test_a_recorded_slot_gives_what_the_uncontrolled_car_carries() -> None:
    """A car's entry below zero between sessions: the uncontrolled car holds
    energy beyond the real one, at what it paid."""
    row = {
        "slot_start": T0, "hours": 1.0, "stored_detail": None,
        "held": {"ev1": {"kind": "car", "kwh": -3.0, "cost_eur": -0.9, "open_eur": -0.9,
                         "vehicle_id": "ev1", "charger_id": None}},
        "detail": {},
    }
    state, _ = state_from_slot(row, {})
    assert state.ev_carry == {} and state.ev_unc_carry == {"ev1": [[3.0, 0.9]]}
    tracker = SavingsTracker([], 60, state=state)
    assert tracker.position() == pytest.approx(-0.9)
    assert tracker.held()["ev1"]["open_eur"] == pytest.approx(-0.9)


def _drop_rows() -> list[dict]:
    """Recorded hours around the start of an earlier recompute at T0 + 2 h:
    the car held 20 kWh ahead (4.0 €), the recompute started its count
    again; later the uncontrolled car charged 2.0 kWh at 0.25 €/kWh."""
    held = {"ev1": {"kind": "car", "kwh": 20.0, "cost_eur": 4.0, "vehicle_id": "ev1",
                    "charger_id": "cp"}}
    rows = []
    for hour in range(5):
        start = T0 + timedelta(hours=hour)
        unc = 2.0 if hour == 3 else 0.0
        rows.append({
            "slot_start": start, "hours": 1.0, "real_cost": 0.1, "uncontrolled_cost": 0.1 + unc * 0.25,
            "real_bill": 0.1, "uncontrolled_bill": 0.1 + unc * 0.25,
            "import_price": 0.25 if hour == 3 else 0.30,
            "stored_detail": {}, "held": held if hour < 2 else {},
            "detail": {"evs": {"cp": {"real_kwh": 0.0, "unc_kwh": unc}}},
        })
    return rows


SESSION = PastSession("cp", "ev1", T0 - timedelta(hours=8), T0 + timedelta(hours=6))


def test_a_car_position_an_earlier_recompute_dropped_is_booked_at_its_boundary() -> None:
    rows = _drop_rows()
    (corr,) = dropped_positions(rows, timedelta(hours=1), [SESSION])
    assert corr.start == T0 + timedelta(hours=2)
    assert corr.component == "cp" and corr.note == DROPPED_AT_RECOMPUTE
    assert corr.uncontrolled_ev_kwh == pytest.approx(20.0)
    assert corr.uncontrolled_cost == pytest.approx(20.0 * 0.25)   # where its car charged
    assert corr.real_cost == pytest.approx(4.0)
    before = bill_bridge(rows[2:3], rows[1])
    booked = rows[2]
    booked.update(uncontrolled_cost=booked["uncontrolled_cost"] + corr.uncontrolled_cost,
                  uncontrolled_bill=booked["uncontrolled_bill"] + corr.uncontrolled_cost,
                  real_cost=booked["real_cost"] + corr.real_cost)
    assert before.residual == pytest.approx(4.0)
    assert bill_bridge(rows[2:3], rows[1]).residual == pytest.approx(0.0, abs=1e-9)
    # Booked once.
    booked["detail"]["booked"] = [{"note": DROPPED_AT_RECOMPUTE}]
    assert dropped_positions(rows, timedelta(hours=1), [SESSION]) == []


def test_only_a_boundary_without_a_gap_and_with_the_car_plugged_in_is_a_drop() -> None:
    rows = _drop_rows()
    # The car left: what it held goes with it, no drop of a recompute.
    left = PastSession("cp", "ev1", SESSION.plugged_at, T0 + timedelta(hours=2, minutes=30))
    assert dropped_positions(rows, timedelta(hours=1), [left]) == []
    # A slot missing before: a reset after a gap, not a recompute.
    assert dropped_positions(rows[:1] + rows[2:], timedelta(hours=1), [SESSION]) == []
    # The car's count went on from what it held.
    rows[2]["held"] = {"ev1": {**rows[1]["held"]["ev1"], "kwh": 30.0}}
    rows[2]["detail"]["evs"]["cp"]["unc_kwh"] = 1.0
    assert dropped_positions(rows, timedelta(hours=1), [SESSION]) == []


def test_a_car_identified_during_its_session_is_no_drop() -> None:
    """A car charging as a guest (held under its charger) is identified
    during the session: its held energy goes on under its vehicle."""
    rows = _drop_rows()
    guest = {"wb": {**rows[0]["held"]["ev1"], "vehicle_id": None}}
    for row in rows[:2]:
        row["held"] = guest
    rows[2]["held"] = {"ev1": rows[1]["held"]["wb"] | {"vehicle_id": "ev1"}}
    assert dropped_positions(rows, timedelta(hours=1), [SESSION]) == []


def test_a_carry_cut_back_when_the_car_plugs_in_is_no_drop() -> None:
    """Plugging in cuts a carry back to what the car holds: in the slot the
    car plugs in, what it carried may go without a drop."""
    rows = _drop_rows()
    for row in rows[:2]:
        row["held"] = {"ev1": {**row["held"]["ev1"], "kwh": 10.0, "cost_eur": 2.0, "charger_id": None}}
    plugged = PastSession("cp", "ev1", T0 + timedelta(hours=2, minutes=20), T0 + timedelta(hours=5))
    assert dropped_positions(rows, timedelta(hours=1), [plugged]) == []


def test_what_a_car_carried_and_lost_at_a_recompute_is_booked_at_its_next_session() -> None:
    rows = _drop_rows()
    for row in rows[:2]:
        row["held"] = {"ev1": {**row["held"]["ev1"], "kwh": 10.0, "cost_eur": 2.0, "charger_id": None}}
    following = PastSession("cp", "ev1", T0 + timedelta(hours=3), T0 + timedelta(hours=5))
    (corr,) = dropped_positions(rows, timedelta(hours=1), [following])
    assert (corr.start, corr.component) == (T0 + timedelta(hours=2), "cp")
    assert corr.uncontrolled_ev_kwh == pytest.approx(10.0)
    assert corr.uncontrolled_cost == pytest.approx(10.0 * 0.25)
    assert corr.real_cost == pytest.approx(2.0)


async def test_a_new_profile_simulates_a_thermostat_in_allowed_hours(tmp_path: Path) -> None:
    """Profile 1 recorded its cooler running 1 kWh in the first hour.  A new
    profile whose cooler may only run hours later does not take that record:
    its thermostat is simulated over the history and stays off."""
    app = await _app(tmp_path)
    app._threshold_constraints = [COOLER]
    app._savings = SavingsTracker(app._storage_constraints, step_minutes=60, devices=[COOLER])
    db = app._storage
    try:
        app._optimizer = SimpleNamespace(step_minutes=60)
        now = T0 + timedelta(hours=1, minutes=7)
        t = T0
        while t < now:
            for device_id, power, soc in (("grid", 1000.0, None), ("hp", 0.0, None), ("bat", 0.0, 10.0)):
                await db.write(Measurement(device_id=device_id, timestamp=t, power_w=power, soc_pct=soc))
            t += timedelta(seconds=30)
        slot = SavingsSlot(start=T0, hours=1.0, real_cost=0.40, uncontrolled_cost=0.40,
                           price_hours=0.40, components={"batteries": 0.0, "cooler": 0.0})
        slot.devices = {"cooler": {"real_kwh": 1.0, "unc_kwh": 1.0, "real_value": 19.0, "unc_value": 19.5}}
        await db.save_savings_slot(slot)
        await app._setup_profiles()
        app._savings.state.baseline = BASELINE_VERSION
        later = (T0 + timedelta(hours=3)).astimezone().strftime("%H:%M")
        end = (T0 + timedelta(hours=4)).astimezone().strftime("%H:%M")
        made = await app.create_profile("Cooler on a timer", "timer", {
            "devices": {"cooler": {"mode": "allowed_hours", "start": later, "end": end}}})

        await app._rebuild_savings(now, made["id"])

        (row,) = await db.query_savings_slots(T0 - timedelta(days=1), now, profile=made["id"])
        assert row["detail"]["devices"]["cooler"]["unc_kwh"] == pytest.approx(0.0, abs=1e-9)
        assert row["detail"]["devices"]["cooler"]["real_kwh"] == pytest.approx(1.0)
        (first,) = await db.query_savings_slots(T0 - timedelta(days=1), now)
        assert first["detail"]["devices"]["cooler"]["unc_kwh"] == pytest.approx(1.0)
    finally:
        await db.stop()


async def test_a_new_profile_is_filled_from_the_history(tmp_path: Path) -> None:
    """The scenario above for a new profile without the battery: its slots
    are filled from the history, the inputs the history lacks (prices as
    booked, the cooler's part) come from profile 1, whose rows stay."""
    app = await _app(tmp_path)
    db = app._storage
    try:
        app._optimizer = SimpleNamespace(step_minutes=60)
        now = T0 + timedelta(hours=2, minutes=7)
        t = T0
        while t < now:
            for device_id, power, soc in (("grid", 2000.0, None), ("hp", 2000.0, None), ("bat", 0.0, 50.0)):
                await db.write(Measurement(device_id=device_id, timestamp=t, power_w=power, soc_pct=soc))
            t += timedelta(seconds=30)
        for hour in range(2):
            await db.save_savings_slot(SavingsSlot(
                start=T0 + timedelta(hours=hour), hours=1.0, real_cost=0.36,
                uncontrolled_cost=0.41, price_hours=0.40, components={"batteries": 0.0, "cooler": 0.05}))
        await app._setup_profiles()
        app._savings.state.baseline = BASELINE_VERSION
        made = await app.create_profile("No battery", "no_battery", {"batteries": {"bat": False}})
        pid = made["id"]
        assert app._profile_trackers[pid].state.baseline == 0
        before = await db.query_savings_slots(T0 - timedelta(days=1), now)

        await app._rebuild_savings(now, pid)

        rows = await db.query_savings_slots(T0 - timedelta(days=1), now, profile=pid)
        assert [r["slot_start"] for r in rows] == [T0, T0 + timedelta(hours=1)]
        for row in rows:
            assert row["uncontrolled_battery_kwh"] == pytest.approx(0.0)
            assert row["components"]["batteries"] == pytest.approx(0.0, abs=1e-6)
            assert row["components"]["cooler"] == pytest.approx(0.05)
            assert row["import_price"] == pytest.approx(0.40)
            held = row["held"]["batteries"]
            assert held["open_eur"] == 0.0 and held["open_kwh"] == 0.0
            assert held["held_eur"] > 0.0      # the real battery's energy at its cost
        assert app._profile_trackers[pid].state.baseline == BASELINE_VERSION
        assert await db.query_savings_slots(T0 - timedelta(days=1), now) == before
    finally:
        await db.stop()


async def test_a_builtin_like_a_user_profile_is_recorded_but_not_listed(tmp_path: Path) -> None:
    """Profile 1 as it is on most installations is the level "PV + battery":
    that level is left out of the list but keeps its tracker; it is listed
    again once no user profile is like it."""
    app = await _app(tmp_path)
    try:
        app._optimizer = SimpleNamespace(step_minutes=60)
        await app._setup_profiles()
        by_key = {p.key: pid for pid, p in app._profiles.items()}
        listed = {p["id"] for p in (await app._profiles_json())["profiles"]}
        twin = by_key["pv_battery"]
        assert twin not in listed and twin in app._profile_trackers
        assert set(app._profiles) - listed == {twin}
        # Profile 1 without the battery: now the other level is its twin.
        app._profiles[1].settings = {"batteries": {"bat": False}}
        listed = {p["id"] for p in (await app._profiles_json())["profiles"]}
        assert twin in listed and set(app._profiles) - listed == {by_key["without_pv_and_battery"]}
    finally:
        await app._storage.stop()


async def test_past_prices_stay_when_profile_one_is_deleted(tmp_path: Path) -> None:
    """The booked import prices the timelines and the forecast check read are
    the same in every profile: deleting user profile 1 does not take them
    along, also while the next profile of one's own is still being filled."""
    from nornwatt.server.forecast_accuracy import _actuals
    from nornwatt.server.timeline import booked_slots

    app = await _app(tmp_path)
    db = app._storage
    try:
        app._optimizer = SimpleNamespace(step_minutes=60)
        app._mqtt_publisher = None
        app._registry.by_category = lambda _category: []
        app._registry.all = list
        await app._setup_profiles()
        for tracker in app._profile_trackers.values():
            tracker.state.baseline = BASELINE_VERSION
        for pid in app._profiles:
            await db.save_savings_slot(SavingsSlot(
                start=T0, hours=1.0, real_cost=0.31, uncontrolled_cost=0.31, price_hours=0.31,
                components={}), profile=pid)
        made = await app.create_profile("Mine", "mine", {})
        await app.delete_profile(1)
        assert app._primary_profile() == made["id"]   # pending: nothing of its own yet
        end = T0 + timedelta(hours=1)
        assert [r["import_price"] for r in await booked_slots(app, T0, end)] == [pytest.approx(0.31)]
        assert (await _actuals(app, T0, end))["price"] == {T0: pytest.approx(0.31)}
    finally:
        await db.stop()
