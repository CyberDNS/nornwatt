"""The timeline of one device (``/api/devices/{id}/timeline``, server/timeline.py):
segments of past, plan and outlook in three views, every value of a row on
its segment's steps, the price marked by where it comes from."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from nornwatt.assets.ev import EvDayOverride, EvWeeklyTarget
from nornwatt.core import regional
from nornwatt.core.config import AppConfig
from nornwatt.core.device_model import DeviceCategory, DeviceSpec
from nornwatt.core.execution_log import DeviceTick, ExecutionLog
from nornwatt.core.models import (
    ControlIntent,
    EnergyPlan,
    ForecastPoint,
    ForecastQuantity,
    Measurement,
    PlanFlow,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.reason_time import render_reason, time_marker
from nornwatt.core.regional import site_zone
from nornwatt.core.registry import DeviceRegistry
from nornwatt.server import Application
from nornwatt.server.timeline import (
    NoDevices,
    UnknownDevice,
    _align,
    _expected_cars,
    build_group_timeline,
    build_house_timeline,
    build_timeline,
    next_change,
    planned_soc_at,
)
from nornwatt.storage.sqlite import HistoryRow, SqliteStorageBackend

NOW = datetime(2026, 12, 8, 12, 7, tzinfo=UTC)
PLAN_START = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
Q = timedelta(minutes=15)
FIVE = timedelta(minutes=5)


def _plan(start: datetime = PLAN_START) -> EnergyPlan:
    """From *start*, 6 hours of a battery charging 2 kW then discharging 1 kW, a charger
    charging in one step (its car from 40 % up), then 6 outlook hours."""
    intents = []
    flows = []
    for k in range(24):
        ts = start + Q * k
        kw = 2.0 if k < 4 else -1.0
        intents.append(ControlIntent(device_id="bat", timestep=ts, power_kw=kw,
                                     stored_energy_kwh=5.0 + k * 0.1, reason=f"step {k}"))
        intents.append(ControlIntent(device_id="aq", timestep=ts, power_kw=0.15 if k % 2 else 0.0,
                                     stored_energy_kwh=19.0 + k * 0.01))
        flows.append(PlanFlow(timestep=ts, pv_kw=1.0 + k, grid_import_kw=0.0, grid_export_kw=0.0,
                              hours=0.25, import_price=0.20 + 0.01 * k,
                              ev_soc_pct={"cp": 40.0 if k < 8 else 45.0}))
    intents.append(ControlIntent(device_id="cp", timestep=start + Q * 8, power_kw=11.0))
    outlook = [
        PlanFlow(timestep=start + timedelta(hours=6 + h), pv_kw=0.5, grid_import_kw=0.0,
                 grid_export_kw=0.0, hours=1.0, import_price=0.30,
                 stored_kwh={"bat": 8.0}, device_kw={"bat": 1.5, "cp": 7.0},
                 ev_soc_pct={"cp": 45.0 + 5 * (h + 1)})
        for h in range(6)
    ]
    return EnergyPlan(created_at=start, step_minutes=15, intents=intents, flows=flows, outlook=outlook)


class _Forecast:
    """A consumer's learned forecast: hourly, 0.5 kW from 12:00 rising 0.1 kW per hour."""
    quantity = ForecastQuantity.CONSUMPTION

    async def get_forecast(self, horizon: timedelta) -> list[ForecastPoint]:
        return [ForecastPoint(timestamp=PLAN_START + timedelta(hours=h), value=0.5 + 0.1 * h)
                for h in range(int(horizon / timedelta(hours=1)) + 1)]


@pytest.fixture
async def app(tmp_path: Path):
    app = Application.__new__(Application)
    app._cfg = AppConfig(tariffs={"spot": {"type": "tibber"}}, default_tariff_id="spot")
    registry = DeviceRegistry()
    for device_id, category in [("bat", DeviceCategory.BATTERY), ("aq", DeviceCategory.THERMAL_LOAD),
                                ("cp", DeviceCategory.CHARGER), ("car", DeviceCategory.VEHICLE),
                                ("pv", DeviceCategory.PV), ("tv", DeviceCategory.CONSUMER)]:
        registry.register(SimpleNamespace(device_id=device_id, category=category))
    app._registry = registry
    app._storage = SqliteStorageBackend(tmp_path / "h.db")
    await app._storage.start()
    app._display_plan = _plan()
    app._storage_constraints = [StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0)]
    app._threshold_constraints = [ThresholdConstraints(
        device_id="aq", unit="°C", direction="reduces", rated_power_kw=0.15,
        bottom_threshold=18.0, top_threshold=20.5, active_rate_per_h=4.0, drift_rate_per_h=2.0)]
    # The house is in UTC: the weekly targets and the local days below are UTC.
    regional.use(regional.resolve({"time_zone": "UTC"}))
    app._ev_assets = [SimpleNamespace(device_id="cp", asset_id="car", charge_limit_soc_pct=90.0)]
    # Every day: 80 % by 07:00.
    app._ev_weekly_plans = {"car": {wd: EvWeeklyTarget(wd, True, 80.0, "07:00") for wd in range(1, 8)}}
    app._ev_day_overrides = {}
    app._device_forecast_providers = {"tv": _Forecast()}
    # The plan's prices from 14:00 on are estimated.
    app._last_price_estimated_by_ts = {PLAN_START + timedelta(hours=h): h >= 2 for h in range(6)}
    yield app
    await app._storage.stop()


def _slots(rows: list[dict]):
    async def query(start: datetime, end: datetime, projected: bool = False, profile: int = 1) -> list[dict]:
        return [r for r in rows if start <= r["slot_start"] < end]
    return query


async def _measure(app, device_id: str, start: datetime, minutes: int, power_w: float, soc: float | None = None):
    for m in range(0, minutes, 5):
        await app._storage.write(Measurement(device_id=device_id, timestamp=start + timedelta(minutes=m, seconds=10),
                                             power_w=power_w, soc_pct=soc))


def seg(t: dict, kind: str) -> dict:
    return next(s for s in t["segments"] if s["kind"] == kind)


def row(t: dict, kind: str, at: datetime) -> dict:
    return next(r for r in seg(t, kind)["rows"] if r["t"] == at.isoformat())


def kinds(t: dict) -> list[str]:
    return [s["kind"] for s in t["segments"]]


# ── aligning ───────────────────────────────────────────────────────────────

def test_align_reduces_finer_points_and_holds_coarser_ones() -> None:
    hour = datetime(2026, 12, 8, 10, tzinfo=UTC)
    grid = [hour, hour + timedelta(hours=1)]
    fine = [(hour + FIVE * k, hour + FIVE * (k + 1), float(k)) for k in range(12)]
    assert _align(grid, hour + timedelta(hours=2), fine, "mean") == [5.5, None]
    assert _align(grid, hour + timedelta(hours=2), fine, "last") == [11.0, None]
    fives = [hour + FIVE * k for k in range(6)]
    coarse = [(hour, hour + Q, 0.1), (hour + Q, hour + 2 * Q, 0.2)]
    assert _align(fives, hour + 2 * Q, coarse, "mean") == [0.1, 0.1, 0.1, 0.2, 0.2, 0.2]


# ── windows, steps and segments ────────────────────────────────────────────

async def test_short_view_is_twelve_hours_in_five_minutes_and_the_plan_in_its_steps(app) -> None:
    await _measure(app, "bat", NOW - timedelta(hours=1), 60, 1000.0, 40.0)
    t = await build_timeline(app, "bat", "short", NOW)

    assert t["now"] == NOW.isoformat()
    assert t["start"] == datetime(2026, 12, 8, 0, 5, tzinfo=UTC).isoformat()
    assert t["end"] == t["plan_end"] == (PLAN_START + timedelta(hours=6)).isoformat()
    assert t["outlook_end"] is None
    assert kinds(t) == ["past", "plan"]

    past = seg(t, "past")
    assert (past["start"], past["end"], past["step_minutes"]) == (t["start"], t["now"], 5)
    # Every 5 minutes up to now, also where nothing was measured.
    assert len(past["rows"]) == 145
    stamps = [datetime.fromisoformat(r["t"]) for r in past["rows"]]
    assert {b - a for a, b in pairwise(stamps)} == {FIVE}
    assert past["rows"][0]["kw"] is None
    assert row(t, "past", datetime(2026, 12, 8, 11, 5, tzinfo=UTC)) | {"price": None} == {
        "t": datetime(2026, 12, 8, 11, 5, tzinfo=UTC).isoformat(), "kw": 1.0, "soc_pct": 40.0,
        "price": None, "price_source": None}

    # The plan from the active step on, in its own 15-minute steps.
    plan = seg(t, "plan")
    assert (plan["start"], plan["end"], plan["step_minutes"]) == (PLAN_START.isoformat(), t["plan_end"], 15)
    assert len(plan["rows"]) == 24
    first = plan["rows"][0]
    assert first["t"] == PLAN_START.isoformat() and first["kw"] == 2.0
    assert first["soc_pct"] == 50.0 and first["reason"] == "step 0" and first["mode"]
    assert t["columns"] == ["kw", "soc_pct", "price"]


async def test_a_reason_pointing_beyond_the_plan_brings_the_outlooks_price_into_the_short_view(app) -> None:
    """A reason of the plan points to 20:00, two hours into the outlook: the
    short view shows the outlook's price (only the price) up to there at
    least, the reason names the moment for the reader, and the group says
    how far its reasons point."""
    use = PLAN_START + timedelta(hours=8)
    first = next(i for i in app._display_plan.intents if i.device_id == "bat")
    first.reason = f"Charging from grid at €0.20/kWh for use from {time_marker(use)} (estimated €0.30/kWh)."
    t = await build_timeline(app, "bat", "short", NOW)

    assert t["reasons_until"] == use.isoformat()
    assert kinds(t) == ["past", "plan", "outlook"]
    rows = seg(t, "outlook")["rows"]
    assert {k for r in rows for k in r} == {"t", "hours", "price", "price_source"}
    assert any(r["t"] == use.isoformat() and r["price"] == 0.30 and r["price_source"] == "estimated" for r in rows)
    assert datetime.fromisoformat(t["end"]) > use
    assert seg(t, "plan")["rows"][0]["reason"] == render_reason(first.reason, NOW)
    assert "{{" not in seg(t, "plan")["rows"][0]["reason"]

    group = (await build_group_timeline(app, ["bat", "aq"], "short", NOW))["group"]
    assert group["reasons_until"] == use.isoformat()
    assert any(r["t"] == use.isoformat() and r["price"] == 0.30 for r in seg(group, "outlook")["rows"])


@pytest.mark.parametrize("first_points_h", [None, 7], ids=["only the second", "the second further"])
async def test_a_groups_price_reaches_the_latest_reason_of_any_device(app, first_points_h) -> None:
    """Two batteries; the price comes from the first.  The second one's reason
    points further beyond the plan (or only it does): the group's price
    reaches that moment too."""
    app._registry.register(SimpleNamespace(device_id="bat2", category=DeviceCategory.BATTERY))
    app._storage_constraints.append(StorageConstraints(
        device_id="bat2", capacity_kwh=30.0, max_charge_kw=3.0, max_discharge_kw=3.0))
    use = PLAN_START + timedelta(hours=11)
    app._display_plan.intents.append(ControlIntent(
        device_id="bat2", timestep=PLAN_START, power_kw=2.0, stored_energy_kwh=10.0,
        reason=f"Charging for use from {time_marker(use)} (estimated €0.30/kWh)."))
    if first_points_h is not None:
        first = next(i for i in app._display_plan.intents if i.device_id == "bat")
        first.reason = f"Charging for use from {time_marker(PLAN_START + timedelta(hours=first_points_h))}."
    group = (await build_group_timeline(app, ["bat", "bat2"], "short", NOW))["group"]

    assert group["reasons_until"] == use.isoformat()
    at = row(group, "outlook", use)
    assert at["price"] == 0.30 and at["price_source"] == "estimated"


async def test_a_reason_within_the_plan_keeps_the_short_view_to_the_plan(app) -> None:
    first = next(i for i in app._display_plan.intents if i.device_id == "bat")
    first.reason = f"Charging for use from {time_marker(PLAN_START + timedelta(hours=5))}."
    t = await build_timeline(app, "bat", "short", NOW)
    assert kinds(t) == ["past", "plan"] and t["end"] == t["plan_end"]


async def test_mid_view_is_hourly_with_the_outlook_in_its_own_steps(app) -> None:
    t = await build_timeline(app, "bat", "mid", NOW)

    assert t["start"] == datetime(2026, 12, 1, 12, 0, tzinfo=UTC).isoformat()
    assert t["plan_end"] == (PLAN_START + timedelta(hours=6)).isoformat()
    assert t["end"] == t["outlook_end"] == (PLAN_START + timedelta(hours=12)).isoformat()
    assert kinds(t) == ["past", "plan", "outlook"]
    assert seg(t, "past")["step_minutes"] == 60 and len(seg(t, "past")["rows"]) == 7 * 24 + 1
    # The plan's hourly mean: 4 x 2 kW, then 4 x −1 kW.
    plan = seg(t, "plan")
    assert plan["step_minutes"] == 60
    assert [r["kw"] for r in plan["rows"]] == [2.0, -1.0, -1.0, -1.0, -1.0, -1.0]
    assert plan["rows"][0]["soc_pct"] == 53.0        # at the end of the hour's last step
    assert plan["rows"][0]["reason"] == "step 0"
    # The outlook from the plan's per-device power, each row with its length.
    outlook = seg(t, "outlook")
    assert (outlook["start"], outlook["end"], outlook["step_minutes"]) == (t["plan_end"], t["outlook_end"], None)
    assert len(outlook["rows"]) == 6
    assert outlook["rows"][0] == {"t": (PLAN_START + timedelta(hours=6)).isoformat(), "hours": 1.0,
                                  "kw": 1.5, "soc_pct": 80.0, "price": 0.30, "price_source": "estimated"}


async def test_older_past_comes_from_the_hourly_rows(app) -> None:
    """5-minute rows are kept ~2 weeks, hourly ones for good: the mid view
    takes the hourly ones before the first 5-minute row."""
    old = datetime(2026, 12, 4, 10, tzinfo=UTC)
    await app._storage.import_history("bat", [HistoryRow(old, 1000.0, 0.0, 30.0)])
    await _measure(app, "bat", NOW - timedelta(hours=1), 60, 600.0)

    t = await build_timeline(app, "bat", "mid", NOW)
    assert row(t, "past", old)["kw"] == 1.0
    assert row(t, "past", old)["soc_pct"] == 30.0
    assert row(t, "past", datetime(2026, 12, 8, 11, tzinfo=UTC))["kw"] == pytest.approx(0.6)


async def test_long_view_is_energy_per_local_day_without_a_plan(app) -> None:
    today = NOW.astimezone(site_zone()).date()
    old_day = today - timedelta(days=40)
    old = datetime(old_day.year, old_day.month, old_day.day, 10, tzinfo=site_zone()).astimezone(UTC)
    await app._storage.import_history("bat", [
        HistoryRow(old, 1000.0, 0.0, None), HistoryRow(old + timedelta(hours=1), 0.0, 500.0, None)])
    await _measure(app, "bat", NOW - timedelta(hours=1), 60, 600.0)

    t = await build_timeline(app, "bat", "long", NOW)

    assert kinds(t) == ["past"]
    assert t["plan_end"] is None and t["outlook_end"] is None
    past = seg(t, "past")
    assert past["step_minutes"] == 24 * 60 and len(past["rows"]) == 365
    assert t["columns"] == ["in_kwh", "out_kwh"]
    # Which tariff, also without prices: the chips start the same in every view.
    assert (t["tariff"]["id"], t["tariff"]["variable"]) == ("spot", True)
    assert datetime.fromisoformat(t["start"]).astimezone(site_zone()).date() == today - timedelta(days=364)
    by_day = {datetime.fromisoformat(r["t"]).astimezone(site_zone()).date(): r for r in past["rows"]}
    assert (by_day[old_day]["in_kwh"], by_day[old_day]["out_kwh"]) == (1.0, 0.5)
    assert by_day[(NOW - timedelta(hours=1)).astimezone(site_zone()).date()]["in_kwh"] == pytest.approx(0.6)
    assert by_day[old_day - timedelta(days=1)]["in_kwh"] is None


# ── charger and car, threshold device, consumer, plan vs. measured ─────────

async def test_a_charger_gets_zero_steps_its_outlook_and_the_cars_soc_and_target(app) -> None:
    await _measure(app, "cp", NOW - timedelta(minutes=30), 30, 0.0, 38.0)
    t = await build_timeline(app, "cp", "short", NOW)
    plan = seg(t, "plan")["rows"]
    assert len(plan) == 24
    assert [p["kw"] for p in plan].count(11.0) == 1 and sum(p["kw"] for p in plan) == 11.0
    # The car's SoC: measured (laid over the charger), then as planned.
    assert "car_soc_pct" in t["columns"] and "soc_pct" not in t["columns"]
    assert row(t, "past", PLAN_START)["car_soc_pct"] == 38.0
    assert [p["car_soc_pct"] for p in plan[7:9]] == [40.0, 45.0]
    # The targets of its charge plan: today's 07:00 has passed.
    assert t["car_targets"][0] == {"soc_pct": 80.0, "by": datetime(2026, 12, 9, 7, tzinfo=UTC).isoformat(),
                                   "source": "weekly"}
    assert t["car_charge_limit_pct"] == 90.0
    # Every later one too, each with where it comes from.
    assert len(t["car_targets"]) == 7 and {x["source"] for x in t["car_targets"]} == {"weekly"}
    day = date(2026, 12, 10)
    app._ev_day_overrides = {"car": {day: EvDayOverride(day, target_soc_pct=100.0, target_by="06:00")}}
    later = (await build_timeline(app, "cp", "short", NOW))["car_targets"][1]
    assert later == {"soc_pct": 100.0, "by": datetime(2026, 12, 10, 6, tzinfo=UTC).isoformat(),
                     "source": "override"}

    mid = await build_timeline(app, "cp", "mid", NOW)
    assert [o["kw"] for o in seg(mid, "outlook")["rows"]] == [7.0] * 6
    assert seg(mid, "outlook")["rows"][-1]["car_soc_pct"] == 75.0
    assert (await build_timeline(app, "bat", "short", NOW))["car_targets"] == []


async def test_the_car_shows_its_soc_and_the_plan_of_its_charger(app) -> None:
    await _measure(app, "car", NOW - timedelta(minutes=30), 30, 0.0, 39.0)
    t = await build_timeline(app, "car", "short", NOW)
    assert row(t, "past", PLAN_START)["car_soc_pct"] == 39.0
    assert seg(t, "plan")["rows"][8]["car_soc_pct"] == 45.0
    assert t["car_targets"][0]["soc_pct"] == 80.0


async def test_the_cars_power_comes_from_its_charger_and_its_soc_stays_its_own(app) -> None:
    # The charger reads a guest car's SoC; the car's own is 39 %.
    await _measure(app, "cp", NOW - timedelta(minutes=30), 30, 7000.0, 55.0)
    await _measure(app, "car", NOW - timedelta(minutes=30), 30, 0.0, 39.0)
    t = await build_timeline(app, "car", "short", NOW)
    at = row(t, "past", PLAN_START)
    assert (at["kw"], at["car_soc_pct"]) == (7.0, 39.0)
    plan = seg(t, "plan")["rows"]
    assert [p["kw"] for p in plan].count(11.0) == 1 and sum(p["kw"] for p in plan) == 11.0
    assert plan[8]["mode"] and seg(await build_timeline(app, "car", "mid", NOW), "outlook")["rows"][0]["kw"] == 7.0
    long = await build_timeline(app, "car", "long", NOW)
    assert sum(r["in_kwh"] or 0 for r in seg(long, "past")["rows"]) == pytest.approx(3.5)


async def test_a_car_at_no_charger_takes_the_power_of_the_charger_it_is_the_default_car_of(app) -> None:
    app._ev_assets = [SimpleNamespace(device_id="", asset_id="car")]
    app._cfg = AppConfig(tariffs={"spot": {"type": "tibber"}}, default_tariff_id="spot", devices={
        "cp": DeviceSpec(id="cp", category=DeviceCategory.CHARGER, type="x", params={"default_vehicle": "car"}),
        "car": DeviceSpec(id="car", category=DeviceCategory.VEHICLE, type="x"),
    })
    await _measure(app, "cp", NOW - timedelta(minutes=30), 30, 3000.0, 55.0)
    await _measure(app, "car", NOW - timedelta(minutes=30), 30, 0.0, 61.0)
    t = await build_timeline(app, "car", "short", NOW)
    at = row(t, "past", PLAN_START)
    assert (at["kw"], at["car_soc_pct"]) == (3.0, 61.0)
    # Away from the charger the plan has no charge level for it.
    assert all(r.get("car_soc_pct") is None for r in seg(t, "plan")["rows"])
    # Another car at its default charger: that charging is not this car's.
    app._ev_assets.append(SimpleNamespace(device_id="cp", asset_id="other"))
    at = row(await build_timeline(app, "car", "short", NOW), "past", PLAN_START)
    assert (at["kw"], at["car_soc_pct"]) == (0.0, 61.0)
    app._ev_assets.pop()
    # Without a charger of its own: its own readings.
    app._cfg = AppConfig(tariffs={"spot": {"type": "tibber"}}, default_tariff_id="spot")
    at = row(await build_timeline(app, "car", "short", NOW), "past", PLAN_START)
    assert (at["kw"], at["car_soc_pct"]) == (0.0, 61.0)


async def test_a_car_that_is_away_shows_its_expected_session_or_why_not(app) -> None:
    from nornwatt.assets.ev import build_goal_from_parts
    app._ev_assets = [SimpleNamespace(device_id="", asset_id="car", label="Car")]
    arrival = PLAN_START + 4 * Q
    goal = build_goal_from_parts(
        asset_id="car", device_id="cp", capacity_kwh=80.0, max_charge_kw=11.0, min_charge_kw=4.0,
        charge_limit_soc_pct=90.0, target_soc_pct=80.0, target_by=PLAN_START + timedelta(hours=10),
        charge_curve=[], current_soc_pct=40.0, connected=True, now=arrival)
    app._last_ev_goals = [replace(goal, predicted=True, available_from=arrival, plug_in_probability=0.8,
                                  expected_basis="habits", expected_target_source="weekly")]
    t = await build_timeline(app, "car", "short", NOW)
    assert t["expected"]["from"] == arrival.isoformat() and t["expected"]["probability"] == 0.8
    assert t["not_expected"] is None
    # Its charger's plan up to the arrival: no charge level; the step that ends at it has one.
    plan = seg(t, "plan")["rows"]
    assert all(r["car_soc_pct"] is None for r in plan[:3]) and plan[3]["car_soc_pct"] == 40.0
    assert plan[8]["car_soc_pct"] == 45.0
    assert [c["vehicle_id"] for c in _expected_cars(app)] == ["car"]  # the house timeline
    # Without one: why.
    app._last_ev_goals = []
    app._expected_why = {"car": {"reason": "no_target", "charger_id": "cp"}}
    t = await build_timeline(app, "car", "short", NOW)
    assert t["expected"] is None and t["not_expected"]["reason"] == "no_target"
    assert _expected_cars(app)[0]["not_expected"]["reason"] == "no_target"


async def test_a_consumer_shows_its_learned_forecast_ahead(app) -> None:
    t = await build_timeline(app, "tv", "short", NOW)
    plan = seg(t, "plan")["rows"]
    assert "forecast_kw" in t["columns"] and "kw" not in t["columns"]
    # Hourly points held over the plan's 15-minute steps.
    assert [r["forecast_kw"] for r in plan[:5]] == [0.5, 0.5, 0.5, 0.5, 0.6]
    mid = await build_timeline(app, "tv", "mid", NOW)
    assert seg(mid, "outlook")["rows"][0]["forecast_kw"] == pytest.approx(1.1)
    # Without a provider there is none.
    assert "forecast_kw" not in (await build_timeline(app, "bat", "short", NOW))["columns"]


async def test_a_threshold_device_shows_its_value_and_band(app) -> None:
    app._storage.query_savings_slots = _slots([
        {"slot_start": NOW - timedelta(minutes=37), "import_price": 0.25,
         "detail": {"devices": {"aq": {"real_value": 19.2}}}},
    ])
    t = await build_timeline(app, "aq", "short", NOW)
    assert t["band"] == {"unit": "°C", "bottom": 18.0, "top": 20.5}
    # The 15-minute slot from 11:30 over its three 5-minute rows.
    assert [r["value"] for r in seg(t, "past")["rows"][-9:-5]] == [None, 19.2, 19.2, 19.2]
    assert seg(t, "plan")["rows"][0]["value"] == 19.0
    assert (await build_timeline(app, "bat", "short", NOW))["band"] is None


async def test_what_the_plan_intended_is_held_over_its_slot(app) -> None:
    log = ExecutionLog(step_minutes=15)
    rows = []
    start = NOW - timedelta(hours=2, minutes=7)
    for m in range(31):
        rows += log.record(start + timedelta(minutes=m), {"bat": DeviceTick("charge", 1500.0, 1500.0, 900.0)}, start)
    await app._storage.save_execution_slots(rows)

    short = await build_timeline(app, "bat", "short", NOW)
    assert "intended_kw" in short["columns"]
    held = [r["intended_kw"] for r in seg(short, "past")["rows"] if r["intended_kw"] is not None]
    assert held == [1.5] * 6        # two 15-minute slots on 5-minute rows
    assert row(short, "past", start)["intended_kw"] == 1.5
    mid = await build_timeline(app, "bat", "mid", NOW)
    assert row(mid, "past", start)["intended_kw"] == 1.5
    assert "intended_kw" not in (await build_timeline(app, "bat", "long", NOW))["columns"]


# ── price ──────────────────────────────────────────────────────────────────

async def test_the_price_of_each_step_marked_by_its_source(app) -> None:
    app._storage.query_savings_slots = _slots([
        {"slot_start": NOW - timedelta(hours=1, minutes=7) + Q * k, "import_price": 0.10 + 0.04 * k}
        for k in range(4)
    ])
    short = await build_timeline(app, "bat", "short", NOW)
    assert short["tariff"]["variable"] is True
    # Paid per 15 minutes, held over the 5-minute rows.
    paid = [(r["price"], r["price_source"]) for r in seg(short, "past")["rows"] if r["price"] is not None]
    assert paid == [(0.10, "actual")] * 3 + [(0.14, "actual")] * 3 + [(0.18, "actual")] * 3 + [(0.22, "actual")] * 3
    plan = seg(short, "plan")["rows"]
    assert (plan[0]["price"], plan[0]["price_source"]) == (0.20, "day_ahead")
    assert plan[8]["price_source"] == "estimated"        # 14:00

    mid = await build_timeline(app, "bat", "mid", NOW)
    hour = row(mid, "past", NOW - timedelta(hours=1, minutes=7))
    assert (hour["price"], hour["price_source"]) == (0.16, "actual")
    plan = seg(mid, "plan")["rows"]
    assert [r["price_source"] for r in plan] == ["day_ahead", "day_ahead"] + ["estimated"] * 4
    assert plan[0]["price"] == pytest.approx(0.215)
    assert {r["price_source"] for r in seg(mid, "outlook")["rows"]} == {"estimated"}


async def test_a_flat_tariff_is_not_variable(app) -> None:
    app._cfg = AppConfig(tariffs={"flat": {"type": "flat_rate"}}, default_tariff_id="flat")
    assert (await build_timeline(app, "bat", "short", NOW))["tariff"]["variable"] is False


# ── PV forecast ────────────────────────────────────────────────────────────

async def test_the_solar_forecast_only_with_one_pv_system(app) -> None:
    yesterday = NOW.astimezone(site_zone()).date() - timedelta(days=1)
    midnight = datetime(yesterday.year, yesterday.month, yesterday.day, tzinfo=site_zone()).astimezone(UTC)
    day_ahead = EnergyPlan(created_at=midnight - timedelta(minutes=20), step_minutes=60, flows=[
        PlanFlow(timestep=midnight + timedelta(hours=h), pv_kw=float(h), grid_import_kw=0.0,
                 grid_export_kw=0.0, hours=1.0) for h in range(24)])
    await app._storage.save_plan_snapshot(day_ahead, day_ahead=True)

    mid = await build_timeline(app, "pv", "mid", NOW)
    assert "pv_forecast_kw" in mid["columns"]
    assert [row(mid, "past", midnight + timedelta(hours=h))["pv_forecast_kw"] for h in range(3)] == [0.0, 1.0, 2.0]
    assert seg(mid, "plan")["rows"][0]["pv_forecast_kw"] == pytest.approx((1 + 2 + 3 + 4) / 4)
    assert [o["pv_forecast_kw"] for o in seg(mid, "outlook")["rows"]] == [0.5] * 6
    assert "pv_forecast_kw" not in (await build_timeline(app, "bat", "mid", NOW))["columns"]

    app._registry.register(SimpleNamespace(device_id="pv2", category=DeviceCategory.PV))
    assert "pv_forecast_kw" not in (await build_timeline(app, "pv", "mid", NOW))["columns"]


# ── no plan, unknown device ────────────────────────────────────────────────

async def test_without_a_plan_only_the_past(app) -> None:
    t = await build_timeline(app, "tv", "mid", NOW)
    assert all(r.get("kw") is None for r in seg(t, "plan")["rows"])
    app._display_plan = None
    app._control_loop = SimpleNamespace(active_plan=None)
    t = await build_timeline(app, "bat", "short", NOW)
    assert kinds(t) == ["past"]
    assert t["plan_end"] is None and t["end"] == NOW.isoformat()


async def test_the_endpoint_answers_404_and_400(app) -> None:
    transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
        assert (await c.get("/api/devices/nope/timeline")).status_code == 404
        assert (await c.get("/api/devices/bat/timeline", params={"view": "year"})).status_code == 400
        r = await c.get("/api/devices/bat/timeline", params={"view": "mid"})
        assert r.status_code == 200, r.text
        assert r.json()["view"] == "mid"
        assert r.json()["segments"][0]["kind"] == "past"


# ── a consumer on its own tariff ───────────────────────────────────────────

async def test_a_separately_billed_consumer_shows_its_own_tariffs_price(app) -> None:
    from nornwatt.core.models import TariffPoint
    from nornwatt.core.price_history import TariffPriceHistory

    class HeatpumpTariff:
        async def price_schedule(self, horizon: timedelta) -> list[TariffPoint]:
            start = PLAN_START - timedelta(hours=1)
            return [TariffPoint(timestamp=start + timedelta(hours=h), price_eur_per_kwh=0.15 + 0.01 * h)
                    for h in range(8)]

    app._cfg = AppConfig(tariffs={"spot": {"type": "tibber"}, "hp": {"type": "tibber"}}, default_tariff_id="spot")
    app._tariffs = {"hp": HeatpumpTariff()}
    app._secondary_consumers = lambda: {"hp": ["tv"]}
    app._tariff_label = lambda tid: {"hp": "Heat pump"}.get(tid, tid)
    app._tariff_price_history = TariffPriceHistory()
    app._tariff_price_history._prices = {"hp": {NOW - timedelta(hours=2, minutes=7): 0.11,
                                                NOW - timedelta(days=30): 0.99}}
    app._storage.query_savings_slots = _slots([
        {"slot_start": NOW - timedelta(minutes=30), "import_price": 0.40},
    ])

    t = await build_timeline(app, "tv", "short", NOW)
    assert t["tariff"] == {"id": "hp", "label": "Heat pump", "variable": True, "estimate": None}
    # Its own tariff's prices, not what the house paid on the default one.
    assert {r["price"] for r in seg(t, "past")["rows"] if r["price"] is not None} == {0.11}
    plan = seg(t, "plan")["rows"]
    assert (plan[0]["price"], plan[0]["price_source"]) == (0.16, "day_ahead")
    assert plan[-1]["price"] == 0.21
    # A battery on the default tariff keeps the default price.
    bat = await build_timeline(app, "bat", "short", NOW)
    assert bat["tariff"]["id"] == "spot"
    assert {r["price"] for r in seg(bat, "past")["rows"] if r["price"] is not None} == {0.40}


async def test_a_flat_rate_of_its_own_had_that_price_before(app) -> None:
    from nornwatt.plugins.flat_rate.tariff import FlatRateTariff

    app._cfg = AppConfig(tariffs={"spot": {"type": "tibber"}, "hp": {"type": "flat_rate"}}, default_tariff_id="spot")
    app._tariffs = {"hp": FlatRateTariff("hp", price_eur_per_kwh=0.178)}
    app._secondary_consumers = lambda: {"hp": ["tv"]}
    now = datetime.now(UTC)
    app._display_plan = _plan(now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % 15))
    t = await build_timeline(app, "tv", "short", now)
    assert t["tariff"]["variable"] is False
    assert {r["price"] for r in seg(t, "past")["rows"]} == {0.178}
    assert {r["price"] for r in seg(t, "plan")["rows"]} == {0.178}


class _CyclingForecast(_Forecast):
    """The same forecast, whose first hour follows an on/off cycle: running,
    likely stops at 12:40 (12:25–12:55)."""

    def cycle_now(self) -> dict:
        return {"on": True, "since": (PLAN_START - timedelta(minutes=55)).isoformat(), "minutes": 55,
                "until": (PLAN_START + timedelta(hours=1)).isoformat(),
                "end": {"p25": (PLAN_START + timedelta(minutes=25)).isoformat(),
                        "p50": (PLAN_START + timedelta(minutes=40)).isoformat(),
                        "p75": (PLAN_START + timedelta(minutes=55)).isoformat()},
                "next_start": None, "run_min": None,
                "slots": [{"t": (PLAN_START + timedelta(minutes=15 * k)).isoformat(),
                           "hold": 0.9 - 0.2 * k, "on": 0.95 - 0.2 * k} for k in range(4)]}


async def test_a_cycling_consumer_marks_the_slots_its_cycle_corrects(app) -> None:
    app._device_forecast_providers = {"tv": _CyclingForecast()}
    t = await build_timeline(app, "tv", "short", NOW)
    assert t["cycle"]["end"]["p50"] == (PLAN_START + timedelta(minutes=40)).isoformat()
    assert "slots" not in t["cycle"]
    assert {"cycle_hold", "cycle_on"} <= set(t["columns"])
    plan = seg(t, "plan")["rows"]
    assert [r.get("cycle_hold") for r in plan[:5]] == [0.9, 0.7, 0.5, 0.3, None]
    assert plan[0]["cycle_on"] == 0.95
    # The forecast it shows is unchanged.
    assert [r["forecast_kw"] for r in plan[:5]] == [0.5, 0.5, 0.5, 0.5, 0.6]
    # The mid view: the hour's mean.
    mid = await build_timeline(app, "tv", "mid", NOW)
    assert seg(mid, "plan")["rows"][0]["cycle_hold"] == pytest.approx(0.6)
    # A group passes it on per device; the group's own rows and the house have none.
    out = await build_group_timeline(app, ["bat", "tv"], "short", NOW)
    assert out["devices"][1]["cycle"] == t["cycle"] and out["devices"][0]["cycle"] is None
    assert "cycle_hold" in out["devices"][1]["columns"]
    assert "cycle_hold" not in out["group"]["columns"] and "cycle" not in out["group"]
    house = await _house(app, "short")
    assert "cycle" not in house and not {"cycle_hold", "cycle_on"} & set(house["columns"])


async def test_without_the_cycle_correction_no_cycle_is_shown(app) -> None:
    t = await build_timeline(app, "tv", "short", NOW)
    assert t["cycle"] is None and "cycle_hold" not in t["columns"]


# ── a group of devices ─────────────────────────────────────────────────────

async def test_a_group_sums_the_devices_and_keeps_each_part(app) -> None:
    await _measure(app, "bat", NOW - timedelta(minutes=30), 30, 1000.0, 40.0)
    await _measure(app, "tv", NOW - timedelta(minutes=30), 30, 200.0)
    out = await build_group_timeline(app, ["bat", "tv", "aq"], "short", NOW)
    group = out["group"]
    assert [d["device_id"] for d in out["devices"]] == ["bat", "tv", "aq"]
    assert group["device_id"] is None and kinds(group) == ["past", "plan"]
    assert (group["start"], group["plan_end"]) == (out["devices"][0]["start"], out["devices"][0]["plan_end"])
    for s in group["segments"]:
        for r in s["rows"]:
            if r.get("kw") is not None:
                assert r["kw"] == pytest.approx(sum(r["parts"].values()))
    past = row(group, "past", PLAN_START)
    assert past["parts"] == {"bat": 1.0, "tv": 0.2} and past["kw"] == pytest.approx(1.2)
    # Ahead the consumer that is only measured counts with its forecast.
    first = seg(group, "plan")["rows"][0]
    assert first["parts"] == {"bat": 2.0, "tv": 0.5, "aq": 0.0} and first["kw"] == pytest.approx(2.5)
    # The price once, in the group; none in the parts.
    assert "price" in group["columns"] and first["price_source"] == "day_ahead"
    for d in out["devices"]:
        assert "price" not in d["columns"]
        assert all("price" not in r and "price_source" not in r for s in d["segments"] for r in s["rows"])


async def test_a_groups_long_view_sums_the_energy(app) -> None:
    await _measure(app, "bat", NOW - timedelta(hours=1), 60, 600.0)
    await _measure(app, "tv", NOW - timedelta(hours=1), 60, 300.0)
    group = (await build_group_timeline(app, ["bat", "tv"], "long", NOW))["group"]
    day = next(r for r in seg(group, "past")["rows"] if r["in_kwh"])
    assert day["in_kwh"] == pytest.approx(0.9)
    assert day["parts"] == {"bat": pytest.approx(0.6), "tv": pytest.approx(0.3)}
    assert "price" not in group["columns"]


async def test_the_batteries_soc_is_weighted_by_capacity(app) -> None:
    app._registry.register(SimpleNamespace(device_id="bat2", category=DeviceCategory.BATTERY))
    app._storage_constraints.append(StorageConstraints(
        device_id="bat2", capacity_kwh=30.0, max_charge_kw=3.0, max_discharge_kw=3.0))
    await _measure(app, "bat", NOW - timedelta(minutes=30), 30, 0.0, 40.0)
    await _measure(app, "bat2", NOW - timedelta(minutes=30), 30, 0.0, 80.0)
    group = (await build_group_timeline(app, ["bat", "bat2"], "short", NOW))["group"]
    # (10 kWh x 40 % + 30 kWh x 80 %) / 40 kWh
    assert row(group, "past", PLAN_START)["soc_pct"] == 70.0
    # Where one of them has no value, the combined one is unknown.
    assert seg(group, "past")["rows"][0]["soc_pct"] is None


async def test_the_groups_price_is_the_default_tariffs_unless_all_share_one_of_their_own(app) -> None:
    from nornwatt.core.models import TariffPoint

    class HeatpumpTariff:
        async def price_schedule(self, horizon: timedelta) -> list[TariffPoint]:
            return [TariffPoint(timestamp=PLAN_START + timedelta(hours=h), price_eur_per_kwh=0.15)
                    for h in range(8)]

    app._cfg = AppConfig(tariffs={"spot": {"type": "tibber"}, "hp": {"type": "tibber"}}, default_tariff_id="spot")
    app._tariffs = {"hp": HeatpumpTariff()}
    app._secondary_consumers = lambda: {"hp": ["tv", "aq"]}
    app._tariff_label = lambda tid: tid

    mixed = (await build_group_timeline(app, ["tv", "bat"], "short", NOW))["group"]
    assert mixed["tariff"]["id"] == "spot" and seg(mixed, "plan")["rows"][0]["price"] == 0.20
    # Every device on its own tariff, but not the same one: the default one.
    app._secondary_consumers = lambda: {"hp": ["tv"], "hp2": ["aq"]}
    apart = (await build_group_timeline(app, ["tv", "aq"], "short", NOW))["group"]
    assert apart["tariff"]["id"] == "spot" and seg(apart, "plan")["rows"][0]["price"] == 0.20
    app._secondary_consumers = lambda: {"hp": ["tv", "aq"]}
    shared = (await build_group_timeline(app, ["tv", "aq"], "short", NOW))["group"]
    assert shared["tariff"]["id"] == "hp" and seg(shared, "plan")["rows"][0]["price"] == 0.15


async def test_a_group_of_unknown_or_no_devices(app) -> None:
    with pytest.raises(UnknownDevice):
        await build_group_timeline(app, ["bat", "nope"], "short", NOW)
    with pytest.raises(NoDevices):
        await build_group_timeline(app, [], "short", NOW)
    transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
        assert (await c.get("/api/timeline/group", params={"devices": "bat,nope"})).status_code == 404
        assert (await c.get("/api/timeline/group", params={"devices": ""})).status_code == 400
        assert (await c.get("/api/timeline/group", params={"devices": "bat", "view": "year"})).status_code == 400
        r = await c.get("/api/timeline/group", params={"devices": "bat,tv", "view": "mid"})
        assert r.status_code == 200, r.text
        assert [d["device_id"] for d in r.json()["devices"]] == ["bat", "tv"]
        assert r.json()["group"]["segments"][0]["kind"] == "past"


# ── the whole house ────────────────────────────────────────────────────────

def _house_flows(solar: float = 3.0, grid: float = 0.5, battery: float = 1.0):
    """What /api/energy splits from the meters: per bucket solar, the grid
    (+ import), the batteries (+ charging) and the consumption by purpose
    (household 1 kW, the car the rest), 5-minute buckets up to 3 days, else
    hourly."""
    async def flows(start: datetime, end: datetime) -> dict:
        step = FIVE if end - start <= timedelta(days=3) else timedelta(hours=1)
        series = []
        t = start
        while t < end:
            used = solar + grid - battery
            series.append({
                "t": t.isoformat(), "solar_kw": solar, "soc_pct": 50.0,
                "purposes_kw": {"household": 1.0, "mobility": used - 1.0},
                "battery_kw": battery, "import_kw": max(grid, 0.0), "export_kw": max(-grid, 0.0),
                "imports_kw": {"spot": max(grid, 0.0)},
            })
            t += step
        return {"bucket_minutes": int(step / timedelta(minutes=1)), "series": series}
    return flows


async def _house(app, view: str) -> dict:
    app._energy_flows = _house_flows()
    return await build_house_timeline(app, view, NOW)


@pytest.mark.parametrize("view", ["short", "mid"])
async def test_the_house_timeline_has_contiguous_segments(app, view) -> None:
    t = await _house(app, view)
    assert t["device_id"] is None and t["view"] == view
    assert kinds(t) == (["past", "plan"] if view == "short" else ["past", "plan", "outlook"])
    past, plan = seg(t, "past"), seg(t, "plan")
    assert past["end"] == t["now"]
    # The plan starts in the step now is in, so it reaches back to (or before) now.
    assert datetime.fromisoformat(plan["start"]) <= NOW
    assert plan["end"] == t["plan_end"]
    if view == "mid":
        assert seg(t, "outlook")["start"] == t["plan_end"]
        assert seg(t, "outlook")["end"] == t["outlook_end"] == t["end"]
    for s in t["segments"]:
        stamps = [datetime.fromisoformat(r["t"]) for r in s["rows"]]
        if s["step_minutes"]:
            assert {b - a for a, b in pairwise(stamps)} <= {timedelta(minutes=s["step_minutes"])}
    assert t["columns"] == ["solar_kw", "household_kw", "heating_cooling_kw", "mobility_kw", "battery_kw",
                            "soc_pct", "import_kw", "export_kw", "price",
                            "cover_solar_kw", "cover_battery_kw", "cover_grid_kw", "solar_left_kw"]


async def test_the_houses_consumption_ahead_is_split_by_what_covers_it(app) -> None:
    app._last_forecast_pts = {ForecastQuantity.CONSUMPTION: [
        ForecastPoint(timestamp=PLAN_START + timedelta(hours=h), value=0.8) for h in range(13)]}
    t = await _house(app, "short")
    plan = seg(t, "plan")["rows"]
    for r in plan:
        house = r["household_kw"] + r["heating_cooling_kw"]
        assert r["cover_solar_kw"] + r["cover_battery_kw"] + r["cover_grid_kw"] == pytest.approx(house, abs=1e-3)
        assert r["cover_solar_kw"] + r["solar_left_kw"] == pytest.approx(r["solar_kw"], abs=1e-3)
    # The battery covers nothing while it charges, nor while solar already covers the house:
    # what it gives then goes elsewhere.
    assert plan[0]["cover_battery_kw"] == 0.0
    assert plan[4]["battery_kw"] == -1.0 and plan[4]["solar_kw"] >= plan[4]["household_kw"]
    assert plan[4]["cover_battery_kw"] == 0.0
    cover = t["cover"]
    assert datetime.fromisoformat(cover["end"]) - datetime.fromisoformat(cover["start"]) == timedelta(hours=24)
    assert cover["solar"] + cover["battery"] + cover["grid"] == pytest.approx(1.0)
    # The outlook's rows are split the same way.
    for r in seg(await _house(app, "mid"), "outlook")["rows"]:
        house = r["household_kw"] + r["heating_cooling_kw"]
        assert r["cover_solar_kw"] + r["cover_battery_kw"] + r["cover_grid_kw"] == pytest.approx(house, abs=1e-3)
    assert cover["house_kwh"] > 0


async def test_with_a_power_charge_everything_through_the_meter_is_split_by_what_covers_it(app) -> None:
    from nornwatt.core.power_charge import PowerCharges, PowerThreshold
    assert "meter" not in (await _house(app, "short"))           # no power charge: nothing more
    app._power_charges = PowerCharges(thresholds=(PowerThreshold(3.0, 0.1),))
    app._last_forecast_pts = {ForecastQuantity.CONSUMPTION: [
        ForecastPoint(timestamp=PLAN_START + timedelta(hours=h), value=0.8) for h in range(60)]}
    t = await _house(app, "mid")
    assert t["columns"][-4:] == ["meter_solar_kw", "meter_battery_kw", "meter_grid_kw", "meter_left_kw"]
    for kind in ("plan", "outlook"):
        for r in seg(t, kind)["rows"]:
            # The cars and the charging batteries count, too.
            total = (r["household_kw"] + r["heating_cooling_kw"] + (r["mobility_kw"] or 0.0)
                     + max(r["battery_kw"] or 0.0, 0.0))
            assert r["meter_solar_kw"] + r["meter_battery_kw"] + r["meter_grid_kw"] == pytest.approx(total, abs=1e-3)
            assert r["meter_solar_kw"] + r["meter_left_kw"] == pytest.approx(r["solar_kw"], abs=1e-3)
    meter = t["meter"]
    assert meter["solar"] + meter["battery"] + meter["grid"] == pytest.approx(1.0)
    assert meter["house_kwh"] >= t["cover"]["house_kwh"]
    assert all(r.get("meter_grid_kw") is None for r in seg(t, "past")["rows"])


async def test_the_houses_purposes_add_up_to_the_consumption(app) -> None:
    t = await _house(app, "short")
    for r in seg(t, "past")["rows"][-12:]:
        used = r["solar_kw"] + r["import_kw"] - r["export_kw"] - r["battery_kw"]
        assert r["household_kw"] + r["heating_cooling_kw"] + r["mobility_kw"] == pytest.approx(used)


async def test_the_houses_battery_is_positive_when_charging(app) -> None:
    t = await _house(app, "short")
    assert seg(t, "past")["rows"][-1]["battery_kw"] == 1.0
    plan = seg(t, "plan")["rows"]
    # The plan's battery charges 2 kW for an hour, then discharges 1 kW.
    assert [r["battery_kw"] for r in plan[:5]] == [2.0, 2.0, 2.0, 2.0, -1.0]
    assert plan[0]["soc_pct"] == 50.0
    # The car charges in the one step the plan gives it.
    assert plan[8]["mobility_kw"] == 11.0 and plan[7]["mobility_kw"] == 0.0
    assert plan[0]["solar_kw"] == 1.0


async def test_the_houses_consumption_ahead_comes_from_the_forecast(app) -> None:
    app._last_forecast_pts = {ForecastQuantity.CONSUMPTION: [
        ForecastPoint(timestamp=PLAN_START + timedelta(hours=h), value=0.8) for h in range(13)]}
    t = await _house(app, "mid")
    plan = seg(t, "plan")["rows"]
    assert plan[0]["household_kw"] == pytest.approx(0.8)
    # The threshold device the plan runs every other step counts as heating.
    assert plan[0]["heating_cooling_kw"] == pytest.approx(0.075)


async def test_the_houses_prices_are_labelled(app) -> None:
    app._storage.query_savings_slots = _slots([
        {"slot_start": NOW - timedelta(minutes=30), "import_price": 0.40}])
    t = await _house(app, "mid")
    assert t["tariffs"][0] == {"id": "spot", "label": "Spot", "default": True, "variable": True, "devices": []}
    assert {r["price_source"] for r in seg(t, "past")["rows"] if r.get("price") is not None} == {"actual"}
    assert [r["price_source"] for r in seg(t, "plan")["rows"]] == ["day_ahead"] * 2 + ["estimated"] * 4
    assert {r["price_source"] for r in seg(t, "outlook")["rows"]} == {"estimated"}


async def test_the_houses_own_tariffs_add_their_prices(app) -> None:
    from nornwatt.plugins.flat_rate.tariff import FlatRateTariff

    app._cfg = AppConfig(tariffs={"spot": {"type": "tibber"}, "hp": {"type": "flat_rate"}}, default_tariff_id="spot")
    app._tariffs = {"hp": FlatRateTariff("hp", price_eur_per_kwh=0.178)}
    app._secondary_consumers = lambda: {"hp": ["tv"]}
    app._energy_flows = _house_flows()
    now = datetime.now(UTC)
    app._display_plan = _plan(now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % 15))
    t = await build_house_timeline(app, "short", now)
    assert t["tariffs"][1] == {"id": "hp", "label": "Hp", "default": False, "variable": False, "devices": ["Tv"]}
    assert {r["prices"]["hp"] for r in seg(t, "plan")["rows"]} == {0.178}
    assert {r["prices"]["hp"] for r in seg(t, "past")["rows"]} == {0.178}


async def test_the_houses_long_view_is_energy_per_day(app) -> None:
    t = await _house(app, "long")
    assert kinds(t) == ["past"]
    s = seg(t, "past")
    assert s["step_minutes"] == 24 * 60 and len(s["rows"]) == 365
    today = s["rows"][-2]  # a whole day
    assert today["solar_kwh"] == pytest.approx(72.0)
    assert today["charge_kwh"] == pytest.approx(24.0) and today["discharge_kwh"] == 0.0
    assert today["household_kwh"] == pytest.approx(24.0)
    assert today["import_kwh"] == pytest.approx(12.0)
    assert "price" not in t["columns"]


async def test_the_house_endpoint_answers_each_view(app) -> None:
    app._energy_flows = _house_flows()
    transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
        for view in ("short", "mid", "long"):
            r = await c.get("/api/timeline/house", params={"view": view})
            assert r.status_code == 200, r.text
            assert r.json()["view"] == view
        assert (await c.get("/api/timeline/house", params={"view": "year"})).status_code == 400


def _steps(*modes: str) -> tuple[list[dict], datetime]:
    """Quarter-hour steps with these modes; the first one is active now."""
    now = PLAN_START + timedelta(minutes=5)
    steps = [
        {"ts": (PLAN_START + timedelta(minutes=15 * i)).isoformat(), "mode": m}
        for i, m in enumerate(modes)
    ]
    return steps, now


def test_next_change_ignores_a_switch_between_charging_modes() -> None:
    steps, now = _steps("charge_from_grid", "charge_phase2", "charge_phase2", "idle", "idle")
    assert next_change(steps, now) == {"mode": "idle", "in_minutes": 40}
    steps, now = _steps("charge_from_pv", "charge_from_grid", "idle")
    assert next_change(steps, now) == {"mode": "idle", "in_minutes": 25}


def test_next_change_names_the_start_of_charging() -> None:
    steps, now = _steps("idle", "charge_from_grid", "charge_phase2")
    assert next_change(steps, now) == {"mode": "charge_from_grid", "in_minutes": 10}


def test_next_change_is_none_when_charging_runs_to_the_end() -> None:
    steps, now = _steps("charge_from_grid", "charge_phase2", "charge_phase2")
    assert next_change(steps, now) is None
    assert next_change([], now) is None


def test_next_change_ignores_a_switch_between_discharge_and_feed_in() -> None:
    steps, now = _steps("discharge", "grid_feed_in", "idle")
    assert next_change(steps, now) == {"mode": "idle", "in_minutes": 25}


def test_planned_soc_at_the_deadline() -> None:
    flows = [
        PlanFlow(timestep=PLAN_START + timedelta(minutes=15 * i), pv_kw=0, grid_import_kw=0,
                 grid_export_kw=0, ev_soc_pct={"wb": 50.0 + i})
        for i in range(8)
    ]
    plan = EnergyPlan(step_minutes=15, flows=flows)
    at = PLAN_START + timedelta(minutes=60)
    assert planned_soc_at(plan, "wb", at) == 53.0  # end of the 4th slot
    # a deadline inside a slot: the level at the end of that slot
    assert planned_soc_at(plan, "wb", at + timedelta(minutes=5)) == 54.0
    assert planned_soc_at(plan, "other", at) is None
    assert planned_soc_at(plan, "wb", PLAN_START + timedelta(hours=9)) is None  # plan ends before
    assert planned_soc_at(None, "wb", at) is None


def _learned_band(app, source: str = "spot_forecast") -> None:
    """The plan's prices from 14:00 on estimated by *source*, with a band
    0.05 below and above per hour (as the learned price forecast leaves it)."""
    band = {PLAN_START + timedelta(hours=h): (0.10 + 0.01 * h, 0.20 + 0.01 * h) for h in range(2, 12)}
    app._plan_price_estimates = ({"spot": source}, {"spot": band} if source == "spot_forecast" else {})


async def test_the_band_only_where_the_learned_forecast_estimated_the_price(app) -> None:
    _learned_band(app)
    mid = await build_timeline(app, "bat", "mid", NOW)
    assert mid["tariff"]["estimate"] == "spot_forecast"
    plan = seg(mid, "plan")["rows"]
    # Published prices have no band; estimated ones the band of their hour.
    assert [("price_low" in r, "price_high" in r) for r in plan[:2]] == [(False, False)] * 2
    assert (plan[2]["price_low"], plan[2]["price_high"]) == (0.12, 0.22)
    assert all("price_low" in r for r in plan[2:])
    first = seg(mid, "outlook")["rows"][0]
    assert (first["price_low"], first["price_high"]) == (0.16, 0.26)    # 18:00
    # No band in the past.
    assert not any("price_low" in r for r in seg(mid, "past")["rows"])
    # Short view: each 15-minute step in its hour's band.
    short = seg(await build_timeline(app, "bat", "short", NOW), "plan")["rows"]
    assert short[8]["price_low"] == 0.12 and "price_low" not in short[7]


@pytest.mark.parametrize("source", ["weekly_mean", "daily_repeat", "spot_weekly_mean"])
async def test_no_band_without_a_learned_forecast(app, source) -> None:
    _learned_band(app, source)
    mid = await build_timeline(app, "bat", "mid", NOW)
    assert mid["tariff"]["estimate"] == source
    assert not any("price_low" in r for s in mid["segments"] for r in s["rows"])


async def test_no_estimate_named_without_estimated_prices(app) -> None:
    _learned_band(app)
    app._last_price_estimated_by_ts = {}
    app._display_plan = EnergyPlan(created_at=PLAN_START, step_minutes=15, intents=_plan().intents,
                                   flows=_plan().flows, outlook=[])
    t = await build_timeline(app, "bat", "mid", NOW)
    assert t["tariff"]["estimate"] is None
    assert not any("price_low" in r for s in t["segments"] for r in s["rows"])


async def test_the_group_and_the_house_carry_the_band(app) -> None:
    _learned_band(app)
    out = await build_group_timeline(app, ["bat", "aq"], "mid", NOW)
    group = out["group"]
    assert group["tariff"]["estimate"] == "spot_forecast"
    assert seg(group, "plan")["rows"][2]["price_low"] == 0.12
    # The devices of a group come without the price.
    assert all(t["tariff"]["estimate"] is None for t in out["devices"])
    assert not any("price_low" in r for t in out["devices"] for s in t["segments"] for r in s["rows"])
    house = await _house(app, "mid")
    assert house["tariff"]["estimate"] == "spot_forecast"
    assert seg(house, "plan")["rows"][2]["price_high"] == 0.22
    assert seg(house, "outlook")["rows"][0]["price_low"] == 0.16


# ── the car's charge level over a trip, while away ────────────────────────

def _trip_goal(*, predicted: bool = False, available_from: datetime | None = None, trips: bool = True):
    from nornwatt.assets.ev import build_goal_from_parts
    from nornwatt.core.ev.models import EvJourney, EvTrip
    goal = build_goal_from_parts(
        asset_id="car", device_id="cp", capacity_kwh=80.0, max_charge_kw=11.0, min_charge_kw=4.0,
        charge_limit_soc_pct=90.0, target_soc_pct=80.0, target_by=PLAN_START + timedelta(hours=10),
        charge_curve=[], current_soc_pct=90.0, connected=True, now=PLAN_START)
    journey = EvJourney(trips=(EvTrip(depart=PLAN_START + timedelta(hours=1), arrive=PLAN_START + timedelta(hours=2),
                                      use_kwh=16.0),)) if trips else None
    return replace(goal, journey=journey, predicted=predicted, available_from=available_from)


def _trip_plan() -> EnergyPlan:
    """The car's own levels: 90 %, falling on the trip 13:00–14:00, charging from 14:00."""
    levels = [90.0] * 4 + [85.0, 80.0, 75.0, 70.0] + [75.0] + [80.0] * 15
    plan = _plan()
    plan.flows = [f.model_copy(update={"ev_soc_pct": {"cp": levels[k]}}) for k, f in enumerate(plan.flows)]
    return plan


async def _controllable_car(app) -> list[dict]:
    app._optimizer = SimpleNamespace(step_minutes=15)
    for a in app._ev_assets:
        a.capacity_kwh, a.label = 80.0, "Car"
    app._ev_force_charge = set()
    app._disabled_chargepoints = set()
    app._expected_why = {}
    transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
        r = await c.get("/api/controllable")
    assert r.status_code == 200, r.text
    car = next(d for d in r.json()["devices"] if d["device_id"] == "car")
    return car["plan"]["steps"]


async def test_a_plugged_in_car_shows_its_level_fall_away_on_its_trip_and_rise_when_it_charges(app) -> None:
    app._display_plan = _trip_plan()
    app._last_ev_goals = [_trip_goal()]
    await _measure(app, "cp", NOW - timedelta(minutes=30), 30, 0.0, 90.0)
    steps = await _controllable_car(app)
    levels = [s["soc_pct"] for s in steps]
    # As planned until the car leaves (the step ending at the departure is its own),
    # none while it is away, the level it comes home with (the step ending at the
    # arrival), then rising while it charges.
    assert levels[:4] == [90.0] * 4
    assert levels[4:7] == [None] * 3
    assert levels[7:10] == [70.0, 75.0, 80.0]
    # The car's timeline shows the same levels.
    for view_app_id in ("cp", "car"):
        plan = seg(await build_timeline(app, view_app_id, "short", NOW), "plan")["rows"]
        assert [p["car_soc_pct"] for p in plan[:10]] == levels[:10]


async def test_an_outlook_step_inside_a_trip_has_no_level(app) -> None:
    from nornwatt.core.ev.models import EvJourney, EvTrip
    app._display_plan = _plan()
    start = app._display_plan.outlook[0].timestep
    trip = EvTrip(depart=start + timedelta(hours=1) + timedelta(minutes=30), arrive=start + timedelta(hours=3),
                  use_kwh=10.0)
    app._last_ev_goals = [replace(_trip_goal(), journey=EvJourney(trips=(trip,)))]
    rows = seg(await build_timeline(app, "cp", "mid", NOW), "outlook")["rows"]
    # Steps ending inside the trip have no level; the one ending at the arrival has.
    assert [r["car_soc_pct"] for r in rows[:4]] == [50.0, None, 60.0, 65.0]


async def test_an_away_car_has_no_level_before_it_is_expected_and_then_rises(app) -> None:
    app._ev_assets = [SimpleNamespace(device_id="", asset_id="car", label="Car", capacity_kwh=80.0,
                                      charge_limit_soc_pct=90.0)]
    app._display_plan = _trip_plan()
    arrival = PLAN_START + timedelta(hours=2)
    app._last_ev_goals = [_trip_goal(predicted=True, available_from=arrival, trips=False)]
    levels = [s["soc_pct"] for s in await _controllable_car(app)]
    assert levels[:7] == [None] * 7
    assert levels[7:10] == [70.0, 75.0, 80.0]


async def test_an_away_car_without_an_expected_session_has_no_level_at_all(app) -> None:
    app._ev_assets = [SimpleNamespace(device_id="", asset_id="car", label="Car", capacity_kwh=80.0,
                                      charge_limit_soc_pct=90.0)]
    app._display_plan = _trip_plan()
    app._last_ev_goals = []
    assert {s["soc_pct"] for s in await _controllable_car(app)} == {None}


async def test_a_plugged_in_car_without_a_trip_keeps_its_level_as_planned(app) -> None:
    app._display_plan = _trip_plan()
    app._last_ev_goals = [_trip_goal(trips=False)]
    levels = [s["soc_pct"] for s in await _controllable_car(app)]
    assert None not in levels and levels[:4] == [90.0] * 4 and levels[7:10] == [70.0, 75.0, 80.0]
