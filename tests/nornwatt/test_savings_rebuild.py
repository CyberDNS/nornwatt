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
