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
from nornwatt.core.savings_rebuild import (
    HistoryBucket,
    RebuildSession,
    rebuild_slots,
    session_goals,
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
    values are booked, the uncontrolled kWh 0.10 € cheaper."""
    tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER])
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


def test_recomputed_slots_carry_what_held_energy_was_expected_to_bring() -> None:
    """The value of a held kWh is given when the replay reaches the time of
    the plan that said so, as live: each slot records the value of its time."""
    tracker = SavingsTracker([BAT], step_minutes=60)
    buckets = [_bucket(n, site_kw=0.5, stored=5.0) for n in range(36)]
    slots = rebuild_slots(
        tracker, buckets, [], FIVE, {},
        held_values=[(T0 + timedelta(hours=1, minutes=10), {"batteries": {"bat": 0.50}}),   # given unsorted
                     (T0 - timedelta(hours=1), {"batteries": {"bat": 0.30}}),
                     (T0 + timedelta(hours=2, minutes=5), {"cars": {"ev1": 0.25}})],
    )
    assert [s.held["batteries"]["value_eur_per_kwh"] for s in slots] == [0.30, 0.50, 0.50]
    assert tracker.state.held_values["cars"] == {"ev1": 0.25}
    # Without any: recorded as before, with the kWh but no value.
    plain = rebuild_slots(SavingsTracker([BAT], step_minutes=60), buckets, [], FIVE, {})
    assert plain[0].held["batteries"]["value_eur_per_kwh"] is None


def test_held_values_of_a_plan() -> None:
    from nornwatt.core.models import ControlIntent, EnergyPlan, PlanFlow
    from nornwatt.core.savings import fallback_held_values, held_values_of

    def flow(hour: int, price: float) -> PlanFlow:
        return PlanFlow(timestep=T0 + timedelta(hours=hour), hours=1.0, load_kw=1.0, pv_kw=0.0, grid_import_kw=1.0, grid_export_kw=0.0, import_price=price)

    lossy = BAT.model_copy(update={"device_id": "sma", "discharge_efficiency": 0.9})
    plan = EnergyPlan(
        created_at=T0, step_minutes=60,
        flows=[flow(h, 0.20 if h < 24 else 0.40) for h in range(48)],
        intents=[ControlIntent(device_id="bat", timestep=T0 + timedelta(hours=1), power_kw=0.0,
                               mode="idle", energy_value_eur_per_kwh=0.33),
                 ControlIntent(device_id="bat", timestep=T0, power_kw=0.0, mode="idle",
                               energy_value_eur_per_kwh=0.45)],
    )
    values = held_values_of(plan, [BAT, lossy], ["cooler"], {"ev1": 0.28, "ev2": 0.0})
    assert values == {
        "batteries": {"bat": 0.45,                              # the plan's value at its first step
                      "sma": pytest.approx(0.30 * 0.9)},        # none: the mean price after the loss
        "cars": {"ev1": 0.28},                                  # a car without a learned value has none
        "devices": {"cooler": pytest.approx(0.20)},             # the next 24 hours
    }
    assert held_values_of(EnergyPlan(created_at=T0), [BAT], ["cooler"], {}) is None
    assert fallback_held_values([], [], [BAT], ["cooler"]) == {}


# ── Server ───────────────────────────────────────────────────────────────────


async def _app(tmp_path: Path):
    from nornwatt.core.change_gate import ChangeGate
    from nornwatt.core.config import AppConfig
    from nornwatt.core.ledger import BatteryCostLedger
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
    app._planned_saving = None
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
        for row in rows:
            # The uncontrolled battery covered the heat pump: 2 kWh at its ledger cost
            # (0.20) where the grid would have cost 0.18.
            assert row["uncontrolled_battery_kwh"] == pytest.approx(-2.0, abs=0.01)
            assert row["components"]["batteries"] == pytest.approx(2.0 * (0.20 - 0.18), abs=0.002)
            assert row["components"]["cooler"] == pytest.approx(0.05)     # kept as recorded
            assert row["saving"] == pytest.approx(0.04 + 0.05, abs=0.002)
            assert row["import_price"] == pytest.approx(0.40)
            # No plan recorded for that time: what the battery holds is valued
            # as live without a value from the plan, at the import price ahead.
            assert row["held"]["batteries"]["value_eur_per_kwh"] == pytest.approx(0.40)
        state = app._savings.state
        assert state.baseline == BASELINE_VERSION
        assert state.rebuilt["slots"] == 2 and state.rebuilt["before"] == pytest.approx(0.10)
        assert state.rebuilt["after"] == pytest.approx(0.18, abs=0.004)
        assert state.unc["bat"].stored_kwh == pytest.approx(1.0, abs=0.05)   # emptied into the heat pump
        # Saved with the marker: the next start does not do it again.
        _, saved = await db.load_savings_state()
        assert SavingsState.from_dict(saved).baseline == BASELINE_VERSION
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
    from nornwatt.core.savings_rebuild import charged_on_its_own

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
        assert second == {"remaining_kwh": None, "deadline": None}
    finally:
        await app._storage.stop()


async def test_the_recompute_values_held_energy_from_the_recorded_plans(tmp_path: Path) -> None:
    """Each recorded plan gives what a held kWh was expected to bring from
    then on (a car's from the plan's recorded inputs); before the first of
    them it is the import price of the following 24 hours, hour by hour."""
    from nornwatt.assets.ev import EvChargingGoal
    from nornwatt.core.models import ControlIntent, EnergyPlan, PlanFlow
    from nornwatt.core.optimizer import OptimizationContext
    from nornwatt.replay.inputs import compress, dump_inputs

    app = await _app(tmp_path)
    app._threshold_constraints = [COOLER]
    try:
        begin, end = T0, T0 + timedelta(hours=6)
        goal = EvChargingGoal(
            asset_id="ev1", device_id="cp", capacity_kwh=60.0, max_charge_kw=11.0,
            min_charge_kw=1.4, charge_limit_soc_pct=80.0, target_soc_pct=80.0,
            target_by=end, charge_curve=[], current_soc_pct=50.0, connected=False,
            phase1_required_kwh=0.0, phase2_required_kwh=0.0, phase2_duration_h=0.0,
            phase2_start_time=end, learned_value_eur_per_kwh=0.27)

        async def plan(at: datetime, value: float, inputs: bool) -> None:
            ctx = OptimizationContext(device_states={}, storage_constraints=[], forecasts={},
                                      horizon=timedelta(hours=24), ev_charging_goals=[goal])
            await app._storage.save_plan_snapshot(
                EnergyPlan(created_at=at, step_minutes=60,
                           flows=[PlanFlow(timestep=at, hours=1.0, load_kw=1.0, pv_kw=0.0, grid_import_kw=1.0, grid_export_kw=0.0, import_price=0.50)],
                           intents=[ControlIntent(device_id="bat", timestep=at, power_kw=0.0, mode="idle",
                                                  energy_value_eur_per_kwh=value)]),
                inputs=compress(dump_inputs(ctx)) if inputs else None)

        await plan(T0 + timedelta(hours=2, minutes=30), 0.44, True)
        await plan(T0 + timedelta(hours=3), 0.46, False)             # no inputs: the car keeps its value
        await plan(T0 + timedelta(hours=4), 0.0, True)
        await app._storage.save_plan_snapshot(EnergyPlan(created_at=T0 + timedelta(hours=5)))   # no economics
        old_rows = [{"slot_start": T0 + timedelta(hours=h), "import_price": 0.20 + 0.10 * h} for h in range(3)]
        old_rows.append({"slot_start": T0 + timedelta(hours=3), "import_price": None})

        ev_values: dict = {}
        await app._recorded_ev_goals([], begin, end, ev_values)
        assert ev_values == {T0 + timedelta(hours=2, minutes=30): {"ev1": 0.27},
                             T0 + timedelta(hours=4): {"ev1": 0.27}}
        values = await app._recorded_held_values(old_rows, begin, end, ev_values)
        assert [at for at, _ in values] == [
            T0, T0 + timedelta(hours=1), T0 + timedelta(hours=2),                  # hourly, before the first plan
            T0 + timedelta(hours=2, minutes=30), T0 + timedelta(hours=3), T0 + timedelta(hours=4)]
        assert values[0][1] == {"batteries": {"bat": pytest.approx(0.30)}, "devices": {"cooler": pytest.approx(0.30)}}
        assert values[2][1]["batteries"] == {"bat": pytest.approx(0.40)}           # the prices from then on
        assert values[3][1] == {"batteries": {"bat": 0.44}, "cars": {"ev1": 0.27}, "devices": {"cooler": 0.50}}
        assert "cars" not in values[4][1] and values[4][1]["batteries"] == {"bat": 0.46}
        assert values[5][1]["cars"] == {"ev1": 0.27}
    finally:
        await app._storage.stop()
