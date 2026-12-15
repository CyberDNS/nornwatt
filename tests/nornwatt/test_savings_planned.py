"""Planned saving: both houses run over a plan's steps (#171)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from nornwatt.core.models import ControlIntent, EnergyPlan, PlanFlow, StorageConstraints
from nornwatt.core.savings import LiveSample, SavingsTracker, planned_saving
from nornwatt.storage.sqlite import SqliteStorageBackend

# Local noon, so the steps below stay within one local day wherever the tests run.
T0 = datetime(2026, 11, 15, 12, 0).astimezone().astimezone(UTC)
BAT = StorageConstraints(
    device_id="bat", capacity_kwh=10.0, max_charge_kw=4.0, max_discharge_kw=4.0,
    charge_efficiency=1.0, discharge_efficiency=1.0, min_soc_pct=10.0,
)
MIN = 1.0


def _live(minutes: float, site_kw: float, stored: float, price: float = 0.30) -> LiveSample:
    return LiveSample(
        timestamp=T0 + timedelta(minutes=minutes), site_net_kw=site_kw,
        storage_kw={"bat": 0.0}, stored_kwh={"bat": stored}, ev={}, secondary=[],
        import_price=price, export_price=0.08, cost_basis={"bat": 0.20},
    )


def _step(hour: int, *, load: float, battery_kw: float, stored: float, price: float) -> LiveSample:
    """One plan step of an hour ending at T0 + *hour* h."""
    return LiveSample(
        timestamp=T0 + timedelta(hours=hour), site_net_kw=load + battery_kw,
        storage_kw={"bat": battery_kw}, stored_kwh={"bat": stored}, ev={}, secondary=[],
        import_price=price, export_price=0.08,
    )


def _tracker(stored: float = 5.0) -> SavingsTracker:
    """Both houses hold *stored* kWh at 0.20 €/kWh."""
    tracker = SavingsTracker([BAT], step_minutes=60)
    tracker.tick(_live(-1, 0.0, stored))
    tracker.tick(_live(0, 0.0, stored))
    return tracker


def test_holding_for_the_dear_hour_is_a_planned_saving() -> None:
    """1 kW load for two hours, 0.30 then 0.50 €/kWh; 1 kWh usable... the plan
    holds its 4 kWh for the second hour, the uncontrolled battery uses them
    as the load comes."""
    tracker = _tracker(stored=2.0)     # 1 kWh usable in both houses
    before = tracker.state.to_dict()
    steps = [
        _step(1, load=1.0, battery_kw=0.0, stored=2.0, price=0.30),    # hold
        _step(2, load=1.0, battery_kw=-1.0, stored=1.0, price=0.50),   # use it now
    ]
    first, second = tracker.forecast(T0, steps)
    # Hour 1: the uncontrolled house uses its kWh (ledger cost 0.20), the real one buys at 0.30.
    assert first.saving == pytest.approx(0.20 - 0.30)
    # Hour 2: the real house uses its kWh (0.20), the uncontrolled one buys at 0.50.
    assert second.saving == pytest.approx(0.50 - 0.20)
    assert tracker.state.to_dict() == before          # the accounting itself is untouched

    result = planned_saving([first, second], [BAT], {"bat": 0.40})
    (day,) = result["days"]
    assert day["date"] == T0.astimezone().date().isoformat()
    assert day["planned"] == pytest.approx(0.20)
    assert day["hours"] == pytest.approx(2.0)
    assert result["stored_at_end"] == pytest.approx(0.0)   # both empty at the end
    assert result["total"] == pytest.approx(0.20)


def test_uncontrolled_battery_rests_at_its_minimum_in_the_forecast() -> None:
    """Both batteries at their minimum, 50 W self-consumption, 1 kW load at
    0.40 €/kWh: the uncontrolled battery buys its loss in each planned hour,
    as it does in the accounting, and does not run below its minimum."""
    resting = BAT.model_copy(update={"self_consumption_w": 50.0})
    tracker = SavingsTracker([resting], step_minutes=60)
    tracker.tick(_live(-1, 1.0, MIN))
    tracker.tick(_live(0, 1.0, MIN))
    steps = [_step(h, load=1.0, battery_kw=0.0, stored=MIN, price=0.40) for h in (1, 2, 3)]
    slots = tracker.forecast(T0, steps)
    assert len(slots) == 3
    for slot in slots:
        assert slot.uncontrolled_stored["bat"] == pytest.approx(MIN)
        assert slot.uncontrolled_cost == pytest.approx((1.0 + 0.05) * 0.40)
        assert slot.uncontrolled_battery_kwh == pytest.approx(0.05)


def test_energy_still_held_at_the_end_counts_at_the_plans_value() -> None:
    """The plan ends before the held energy is used: it is worth the plan's
    value of a stored kWh, less what it cost to store."""
    tracker = _tracker(stored=2.0)
    slots = tracker.forecast(T0, [_step(1, load=1.0, battery_kw=0.0, stored=2.0, price=0.30)])
    result = planned_saving(slots, [BAT], {"bat": 0.45})
    assert result["days"][0]["planned"] == pytest.approx(-0.10)
    # 1 kWh usable in the real house only: 0.45 − 0.20 ledger cost.
    assert result["stored_at_end"] == pytest.approx(0.25)
    assert result["total"] == pytest.approx(0.15)


def test_a_plan_that_does_what_the_baseline_does_plans_no_saving() -> None:
    tracker = _tracker(stored=2.0)
    slots = tracker.forecast(T0, [
        _step(1, load=1.0, battery_kw=-1.0, stored=1.0, price=0.30),
        _step(2, load=1.0, battery_kw=0.0, stored=1.0, price=0.50),
    ])
    result = planned_saving(slots, [BAT], {"bat": 0.40})
    assert result["total"] == pytest.approx(0.0, abs=1e-9)


def test_days_are_local_days_and_wear_counts_when_the_energy_is_used() -> None:
    # 0.10 €/kWh stored, empty at 0 %.
    worn = BAT.model_copy(update={"purchase_price_eur": 1000.0, "cycle_life": 1000, "min_soc_pct": 0.0,
    "capacity_left_pct": 0.0})
    tracker = SavingsTracker([worn], step_minutes=60)
    tracker.tick(_live(-1, 0.0, 0.0))
    tracker.tick(_live(0, 0.0, 0.0))
    # The plan charges 2 kWh from the grid at once (no PV: the baseline does nothing) …
    steps = [_step(1, load=0.0, battery_kw=2.0, stored=2.0, price=0.20)]
    # … and uses them 14 hours later, on the next local day.
    steps += [_step(h, load=0.0, battery_kw=0.0, stored=2.0, price=0.20) for h in range(2, 14)]
    steps += [_step(14, load=2.0, battery_kw=-2.0, stored=0.0, price=0.50)]
    result = planned_saving(tracker.forecast(T0, steps), [worn], {"bat": 0.0})
    today, tomorrow = result["days"]
    assert date.fromisoformat(tomorrow["date"]) == date.fromisoformat(today["date"]) + timedelta(days=1)
    # Charging books nothing; the wear of the 2 kWh (real house only) comes
    # with them when they are used, part of the batteries' saving.
    assert today["planned"] == pytest.approx(0.0, abs=1e-9) and today["wear"] == 0.0
    assert tomorrow["wear"] == pytest.approx(-0.20)
    assert tomorrow["components"] == {"batteries": pytest.approx(2.0 * (0.50 - 0.20) - 0.20)}
    assert tomorrow["planned"] == pytest.approx(2.0 * (0.50 - 0.20) - 0.20)
    # The same total as with the wear booked when charging.
    assert result["total"] == pytest.approx(0.40)


def test_energy_held_at_the_end_is_valued_net_of_its_wear() -> None:
    worn = BAT.model_copy(update={"purchase_price_eur": 1000.0, "cycle_life": 1000, "min_soc_pct": 0.0,
    "capacity_left_pct": 0.0})
    tracker = SavingsTracker([worn], step_minutes=60)
    tracker.tick(_live(-1, 0.0, 0.0))
    tracker.tick(_live(0, 0.0, 0.0))
    result = planned_saving(
        tracker.forecast(T0, [_step(1, load=0.0, battery_kw=2.0, stored=2.0, price=0.20)]),
        [worn], {"bat": 0.50})
    assert result["days"][0]["planned"] == pytest.approx(0.0, abs=1e-9)
    # 2 kWh worth 0.50, less 0.20 paid and 0.10 wear each.
    assert result["stored_at_end"] == pytest.approx(2.0 * (0.50 - 0.20 - 0.10))


def test_planning_twice_gives_the_same_and_adds_nothing() -> None:
    tracker = _tracker(stored=2.0)
    steps = [_step(1, load=1.0, battery_kw=0.0, stored=2.0, price=0.30),
             _step(2, load=1.0, battery_kw=-1.0, stored=1.0, price=0.50)]
    once = planned_saving(tracker.forecast(T0, steps), [BAT], {"bat": 0.4})
    again = planned_saving(tracker.forecast(T0, steps), [BAT], {"bat": 0.4})
    assert once == again


# ── Server ───────────────────────────────────────────────────────────────────


def _plan() -> EnergyPlan:
    def flow(hour: int, battery_kw: float, stored: float, price: float) -> PlanFlow:
        return PlanFlow(
            timestep=T0 + timedelta(hours=hour), pv_kw=0.0,
            grid_import_kw=max(0.0, 1.0 + battery_kw), grid_export_kw=0.0, hours=1.0, load_kw=1.0,
            storage_kw=battery_kw, stored_kwh={"bat": stored}, import_price=price, export_price=0.08,
        )

    def intent(hour: int, kw: float, value: float) -> ControlIntent:
        return ControlIntent(device_id="bat", timestep=T0 + timedelta(hours=hour), power_kw=kw,
                             mode="discharge" if kw < 0 else "idle",
                             energy_value_eur_per_kwh=value)

    return EnergyPlan(
        created_at=T0, step_minutes=60,
        flows=[flow(0, 0.0, 2.0, 0.30), flow(1, -1.0, 1.0, 0.50)],
        intents=[intent(0, 0.0, 0.45), intent(1, -1.0, 0.40)],
    )


async def _app(tmp_path: Path):
    from nornwatt.assets.fleet import VehicleFleet
    from nornwatt.server import Application

    app = Application.__new__(Application)
    app._storage_constraints = [BAT]
    app._fleet = VehicleFleet({})
    app._savings = _tracker(stored=2.0)
    app._planned_saving = None
    app._mqtt_publisher = None
    app._storage = SqliteStorageBackend(tmp_path / "h.db")
    await app._storage.start()
    return app


async def test_planned_saving_of_a_plan_and_the_day_ahead_record(tmp_path: Path) -> None:
    app = await _app(tmp_path)
    try:
        await app._update_planned_saving(_plan(), {}, day_ahead=False)
        planned = app._planned_saving
        assert planned["created_at"] == T0.isoformat()
        assert planned["total"] == pytest.approx(0.20)
        assert planned["days"][0]["components"]["batteries"] == pytest.approx(0.20)
        today = T0.astimezone().date()
        assert await app._storage.query_planned_savings(today, today + timedelta(days=2)) == {}

        # The plan made as a day begins: what it expects of that day is kept.
        plan = _plan().model_copy(update={"created_at": T0 - timedelta(hours=12, minutes=5)})
        await app._update_planned_saving(plan, {}, day_ahead=True)
        kept = await app._storage.query_planned_savings(today, today)
        assert kept == {today.isoformat(): {"planned": pytest.approx(0.20),
                                            "components": {"batteries": pytest.approx(0.20)}}}

        days = await app._savings_days([], T0)
        row = next(d for d in days if d["date"] == today.isoformat())
        # The rest of today as the plan's bars show it: the forecast saving
        # and the change of what is held over the plan's steps.
        first, last = (p["held"]["batteries"]["expected_eur"] for p in app._plan_points)
        rest = 0.20 + last - first + first
        assert row == {"date": today.isoformat(), "realized": 0.0,
                       "planned": pytest.approx(0.20), "day_ahead": pytest.approx(0.20),
                       "saved": 0.0, "saved_rest": pytest.approx(rest), "held_kwh": None, "expected": None,
                       "components": {"batteries": {"realized": 0.0, "planned": pytest.approx(0.20),
                                                    "day_ahead": pytest.approx(0.20), "saved": 0.0,
                                                    "saved_rest": pytest.approx(rest),
                                                    "held_kwh": None, "expected": None}}}
        # Days before without any record are left out.
        assert [d["date"] for d in days] == [today.isoformat()]
    finally:
        await app._storage.stop()


async def test_savings_days_per_component(tmp_path: Path) -> None:
    """Each day lists realized, planned and day-ahead per component; a
    day-ahead record kept before components were recorded has none."""
    app = await _app(tmp_path)
    try:
        today = T0.astimezone().date()
        yesterday = today - timedelta(days=1)
        await app._storage.save_planned_saving(yesterday, T0 - timedelta(days=1, hours=12), 0.5)
        await app._update_planned_saving(_plan(), {}, day_ahead=False)
        noon = datetime(yesterday.year, yesterday.month, yesterday.day, 12).astimezone()
        rows = [
            {"slot_start": noon, "uncontrolled_cost": 1.0, "real_cost": 0.6,
             "components": {"batteries": 0.3, "car": 0.1}},
            {"slot_start": T0, "uncontrolled_cost": 0.5, "real_cost": 0.45,
             "components": {"car": 0.05}},
        ]
        days = {d["date"]: d for d in await app._savings_days(rows, T0)}
        past = days[yesterday.isoformat()]
        assert past["realized"] == pytest.approx(0.4)
        assert past["day_ahead"] == pytest.approx(0.5)
        none = {"held_kwh": None, "expected": None}
        assert past["components"] == {
            "batteries": {"realized": pytest.approx(0.3), "planned": None, "day_ahead": None,
                          "saved": pytest.approx(0.3), **none},
            "car": {"realized": pytest.approx(0.1), "planned": None, "day_ahead": None,
                    "saved": pytest.approx(0.1), **none},
        }
        now = days[today.isoformat()]
        assert now["components"] == {
            "batteries": {"realized": 0.0, "planned": pytest.approx(0.20), "day_ahead": None,
                          "saved": 0.0, "saved_rest": pytest.approx(now["saved_rest"]), **none},
            "car": {"realized": pytest.approx(0.05), "planned": 0.0, "day_ahead": None,
                    "saved": pytest.approx(0.05), "saved_rest": None, **none},
        }
    finally:
        await app._storage.stop()


async def test_a_plan_without_economics_has_no_planned_saving(tmp_path: Path) -> None:
    app = await _app(tmp_path)
    try:
        await app._update_planned_saving(EnergyPlan(created_at=T0), {}, day_ahead=False)
        assert app._planned_saving is None
    finally:
        await app._storage.stop()


async def test_a_plan_values_the_cars_energy_ahead_from_its_forecast_in_both_accountings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the plan's forecast expects of each car's energy ahead is given
    to the accounting and to the projected one (observe mode) alike."""
    app = await _app(tmp_path)
    try:
        app._projected_savings = _tracker(stored=2.0)
        forecast = app._savings.forecast

        def with_car(start: datetime, steps: list[LiveSample]):
            slots = forecast(start, steps)
            app._savings.forecast_car_values = {"ev1": 0.31}
            return slots

        monkeypatch.setattr(app._savings, "forecast", with_car)
        await app._update_planned_saving(_plan(), {}, day_ahead=False)
        for tracker in (app._savings, app._projected_savings):
            assert tracker.state.held_values["car_forecast"] == {"ev1": 0.31}
    finally:
        await app._storage.stop()
