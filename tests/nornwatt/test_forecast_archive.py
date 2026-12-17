"""The forecast archive and the comparison of forecast and reality
(core/forecast_archive.py, server/forecast_accuracy.py)."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from nornwatt.core.config import AppConfig
from nornwatt.core.device_model import DeviceCategory
from nornwatt.core.forecast_archive import (
    FORECAST_ARCHIVE_KEEP_DAYS,
    ForecastHour,
    compare,
    day_hours,
    forecast_hours,
    lead_of,
    local_midnight,
    origin_day,
    uncontrolled_load_kw,
)
from nornwatt.core.models import EnergyPlan, Measurement, PlanFlow, ThresholdConstraints
from nornwatt.core.registry import DeviceRegistry
from nornwatt.server import Application
from nornwatt.server.forecast_accuracy import build_forecast_accuracy
from nornwatt.storage.sqlite import SqliteStorageBackend

H = timedelta(hours=1)
Q = timedelta(minutes=15)


@pytest.fixture(autouse=True)
def berlin(monkeypatch):
    """Local time is Europe/Berlin (UTC+1 in December)."""
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _day_ahead_plan(day: date, outlook_days: int = 2) -> EnergyPlan:
    """The plan made at 23:45 the evening before *day*: the day in 15-minute
    steps (price 0.20 + 0.01 per hour, solar 1 kW, load 2 kW of which the
    aquarium cooler 0.5 kW, a heat pump billed apart 0.3 kW), then
    *outlook_days* in 2-hour steps (price 0.30, solar 0.5 kW, load 1 kW)."""
    start = local_midnight(day) - Q
    flows = []
    t = start
    while t < local_midnight(day + timedelta(days=1)):
        hour = int((t - local_midnight(day)) / H) if t >= local_midnight(day) else 0
        flows.append(PlanFlow(timestep=t, pv_kw=1.0, grid_import_kw=0.0, grid_export_kw=0.0, hours=0.25,
                              load_kw=2.0, device_kw={"aq": 0.5, "bat": 1.0, "cp": 7.0}, secondary_kw=[0.3],
                              import_price=0.20 + 0.01 * hour))
        t += Q
    outlook = []
    while t < local_midnight(day + timedelta(days=1 + outlook_days)):
        outlook.append(PlanFlow(timestep=t, pv_kw=0.5, grid_import_kw=0.0, grid_export_kw=0.0, hours=2.0,
                                load_kw=1.0, import_price=0.30))
        t += 2 * H
    return EnergyPlan(created_at=start, step_minutes=15, flows=flows, outlook=outlook)


# ── recording ────────────────────────────────────────────────────────────────

def test_the_day_ahead_plan_is_for_the_coming_day() -> None:
    made = datetime(2026, 12, 7, 22, 45, tzinfo=UTC)  # 23:45 in Berlin
    assert origin_day(made) == date(2026, 12, 8)
    assert lead_of(date(2026, 12, 8), datetime(2026, 12, 9, 23, 0, tzinfo=UTC)) == 2  # 00:00 on the 10th


def test_the_load_leaves_out_the_devices_nornwatt_schedules_and_adds_the_loads_billed_apart() -> None:
    flow = PlanFlow(timestep=datetime(2026, 12, 8, tzinfo=UTC), pv_kw=0.0, grid_import_kw=0.0, grid_export_kw=0.0,
                    load_kw=2.0, device_kw={"aq": 0.5, "bat": 1.0, "cp": 7.0}, secondary_kw=[0.3, 0.2])
    assert uncontrolled_load_kw(flow, {"aq"}) == pytest.approx(2.0 - 0.5 + 0.5)
    assert uncontrolled_load_kw(flow.model_copy(update={"load_kw": None}), {"aq"}) is None


def test_a_plan_becomes_hours_from_the_start_of_its_day() -> None:
    day = date(2026, 12, 8)
    hours = forecast_hours(_day_ahead_plan(day), day, {"aq"})
    # 24 hours of the day, then 2 outlook days; the quarter hour before midnight is left out.
    assert hours[0].hour == local_midnight(day)
    assert len(hours) == 24 * 3
    first, tenth = hours[0], hours[10]
    assert first.price == pytest.approx(0.20) and tenth.price == pytest.approx(0.30)
    assert first.solar_kwh == pytest.approx(1.0)
    assert first.load_kwh == pytest.approx(2.0 - 0.5 + 0.3)
    # An outlook step of two hours counts in each of them.
    out = hours[30]
    assert out.price == pytest.approx(0.30) and out.solar_kwh == pytest.approx(0.5) and out.load_kwh == 1.0


def test_an_hour_keeps_the_range_of_an_estimated_price_when_it_covers_the_hour() -> None:
    day = date(2026, 12, 8)
    h0 = local_midnight(day + timedelta(days=1))  # the first outlook day: estimated prices
    band = {
        # Hour 0: four quarter hours, the mean of them.
        **{h0 + k * Q: (0.20 + 0.01 * k, 0.40) for k in range(4)},
        # Hour 1: one hourly slot.
        h0 + H: (0.25, 0.35),
        # Hour 2: only its second half has a range: none.
        h0 + 2 * H + 2 * Q: (0.1, 0.5), h0 + 2 * H + 3 * Q: (0.1, 0.5),
    }
    hours = {h.hour: h for h in forecast_hours(_day_ahead_plan(day), day, set(), band)}
    assert (hours[h0].price_low, hours[h0].price_high) == (pytest.approx(0.215), pytest.approx(0.40))
    assert (hours[h0 + H].price_low, hours[h0 + H].price_high) == (0.25, 0.35)
    assert hours[h0 + 2 * H].price_low is None and hours[h0 + 2 * H].price_high is None
    assert hours[local_midnight(day)].price_low is None  # published: no range


async def test_the_archive_stores_replaces_and_purges(tmp_path: Path) -> None:
    storage = SqliteStorageBackend(tmp_path / "a.db")
    await storage.start()
    try:
        day = date(2026, 12, 8)
        await storage.save_forecast_archive(day, forecast_hours(_day_ahead_plan(day), day, set()))
        await storage.save_forecast_archive(day - timedelta(days=1),
                                            forecast_hours(_day_ahead_plan(day - timedelta(days=1)),
                                                           day - timedelta(days=1), set()))
        rows = await storage.query_forecast_archive(local_midnight(day), local_midnight(day) + H)
        # The hour from both days of origin: today's and yesterday's (1 day ahead).
        assert sorted(o for o, _ in rows) == [day - timedelta(days=1), day]
        # The backfill keeps what is stored; recording replaces it.
        other = [ForecastHour(local_midnight(day), 9.0, 9.0, 9.0)]
        await storage.save_forecast_archive(day, other, replace=False)
        rows = await storage.query_forecast_archive(local_midnight(day), local_midnight(day) + H)
        assert dict(rows)[day].price == pytest.approx(0.20)
        await storage.save_forecast_archive(day, other)
        rows = await storage.query_forecast_archive(local_midnight(day), local_midnight(day) + 3 * H)
        assert [(o, h.price) for o, h in rows if o == day] == [(day, 9.0)]
        assert await storage.forecast_archive_origins(day - timedelta(days=5), day) == {day, day - timedelta(days=1)}
        assert await storage.purge_forecast_archive(day) > 0
        assert await storage.forecast_archive_origins(day - timedelta(days=5), day) == {day}
    finally:
        await storage.stop()


# ── comparing ────────────────────────────────────────────────────────────────

def test_compare_picks_the_lead_and_measures_the_deviation() -> None:
    d1, d2 = date(2026, 12, 7), date(2026, 12, 8)
    hours = day_hours(d1, d2)
    archived = [
        # Made as d2 began: 1 kWh solar per hour; made a day before: 2 kWh.
        *((d2, ForecastHour(h, 0.25, 1.0, 0.5)) for h in day_hours(d2, d2)),
        *((d1, ForecastHour(h, 0.30, 2.0, None)) for h in day_hours(d2, d2)),
        # d1 itself only from the evening before it, half the day.
        *((d1, ForecastHour(h, 0.10, 1.0, 1.0)) for h in day_hours(d1, d1)[:12]),
    ]
    actual = {"price": {h: 0.20 for h in hours}, "solar": {h: 1.5 for h in hours}, "load": {h: 0.5 for h in hours}}
    out = compare(hours, archived, actual)
    assert out["leads"] == [0, 1]
    solar = out["solar"]
    # The chart: lead 0 for d1's first half and all of d2; lead 1 only for d2; gaps stay gaps.
    assert solar["forecast"]["0"][:12] == [1.0] * 12 and solar["forecast"]["0"][12:24] == [None] * 12
    assert solar["forecast"]["1"][:24] == [None] * 24 and solar["forecast"]["1"][24:] == [2.0] * 24
    # Price: the mean difference per hour, over the hours with both.
    assert out["price"]["deviation"]["0"]["value"] == pytest.approx((12 * 0.10 + 24 * 0.05) / 36, abs=1e-5)
    assert out["price"]["deviation"]["0"]["days"] == 2
    assert out["price"]["deviation"]["1"]["value"] == pytest.approx(0.10)
    # Solar: the day's total, whole days only (d1 is only half forecast at lead 0).
    assert solar["deviation"]["0"] == {"value": pytest.approx(12.0), "days": 1}
    assert solar["deviation"]["1"] == {"value": pytest.approx(12.0), "days": 1}
    # No load forecast a day ahead: nothing to measure.
    assert out["load"]["deviation"]["1"] == {"value": None, "days": 0}
    assert out["load"]["deviation"]["0"] == {"value": 0.0, "days": 1}


def test_compare_says_how_often_the_price_landed_in_its_range() -> None:
    d = date(2026, 12, 8)
    hours = day_hours(d, d)[:4]
    archived = [
        *((d - timedelta(days=1), ForecastHour(h, 0.25, None, None, 0.20, 0.30)) for h in hours[:3]),
        (d - timedelta(days=1), ForecastHour(hours[3], 0.25, None, None)),  # no range
        *((d, ForecastHour(h, 0.22, None, None)) for h in hours),  # published: never a range
    ]
    actual = {"price": dict(zip(hours, [0.21, 0.30, 0.35, 0.50], strict=True))}
    out = compare(hours, archived, actual)
    assert out["price"]["range"]["0"] is None
    rng = out["price"]["range"]["1"]
    assert rng["low"] == [0.2, 0.2, 0.2, None] and rng["high"] == [0.3, 0.3, 0.3, None]
    assert (rng["inside"], rng["hours"]) == (2, 3)  # 0.35 above it; the 4th hour has no range


def test_a_day_that_is_not_over_has_no_total() -> None:
    d = date(2026, 12, 8)
    hours = day_hours(d, d)[:10]
    out = compare(hours, [(d, ForecastHour(h, 0.2, 1.0, 1.0)) for h in hours],
                  {"solar": {h: 0.0 for h in hours}})
    assert out["solar"]["deviation"]["0"] == {"value": None, "days": 0}


# ── the server: record, backfill, retention, the endpoint ───────────────────

NOW = datetime(2026, 12, 9, 10, 30, tzinfo=UTC)  # 11:30 in Berlin


@pytest.fixture
async def app(tmp_path: Path):
    app = Application.__new__(Application)
    app._cfg = AppConfig(tariffs={"spot": {"type": "tibber"}}, default_tariff_id="spot")
    registry = DeviceRegistry()
    for device_id, category in [("aq", DeviceCategory.THERMAL_LOAD), ("pv", DeviceCategory.PV)]:
        registry.register(SimpleNamespace(device_id=device_id, category=category))
    app._registry = registry
    app._storage = SqliteStorageBackend(tmp_path / "h.db")
    await app._storage.start()
    app._threshold_constraints = [ThresholdConstraints(
        device_id="aq", unit="°C", direction="reduces", rated_power_kw=0.5,
        bottom_threshold=18.0, top_threshold=20.5, active_rate_per_h=4.0, drift_rate_per_h=2.0)]
    app._savings = SimpleNamespace(_step_minutes=15)
    yield app
    await app._storage.stop()


async def _flows(start: datetime, end: datetime) -> dict:
    """What /api/energy splits from the meters: solar 1.2 kW, the household
    1 kW, heating and cooling 0.6 kW (the aquarium cooler among it), a car 7 kW."""
    step = timedelta(minutes=5) if end - start <= timedelta(days=3) else H
    series, t = [], start
    while t < end:
        series.append({"t": t.isoformat(), "solar_kw": 1.2,
                       "purposes_kw": {"household": 1.0, "heating_cooling": 0.6, "mobility": 7.0}})
        t += step
    return {"bucket_minutes": int(step / timedelta(minutes=1)), "series": series}


async def test_the_day_ahead_plan_is_archived_and_the_snapshots_fill_the_days_before(app) -> None:
    d8, d9 = date(2026, 12, 8), date(2026, 12, 9)
    for day in (d8, d9):
        await app._storage.save_plan_snapshot(_day_ahead_plan(day), day_ahead=True)
    # A plan made later in the day is no day-ahead plan.
    later = _day_ahead_plan(d8).model_copy(update={"created_at": local_midnight(d8) + 10 * H})
    await app._storage.save_plan_snapshot(later)
    # d9 was recorded when it was made (with other values and the range of
    # its estimated prices); the backfill leaves it.
    app._plan_price_estimates = ({"spot": "spot_forecast"}, {"spot": {local_midnight(d9) + H: (0.1, 0.4)}})
    await app._archive_forecast(_day_ahead_plan(d9).model_copy(update={"outlook": []}),
                                price_band=app._plan_price_band())
    assert await app._backfill_forecast_archive() == 1
    assert await app._backfill_forecast_archive() == 0
    assert await app._storage.forecast_archive_origins(d8, d9) == {d8, d9}
    rows = await app._storage.query_forecast_archive(local_midnight(d9), local_midnight(d9 + timedelta(days=3)))
    assert max(h.hour for o, h in rows if o == d9) < local_midnight(d9 + timedelta(days=1))
    assert max(h.hour for o, h in rows if o == d8) == local_midnight(d8 + timedelta(days=3)) - H
    ranges = {h.hour: (h.price_low, h.price_high) for o, h in rows if o == d9 and h.price_low is not None}
    assert ranges == {local_midnight(d9) + H: (0.1, 0.4)}
    # A weekly mean or a repeated day has no range.
    app._plan_price_estimates = ({"spot": "weekly_mean"}, {"spot": {local_midnight(d9) + H: (0.1, 0.4)}})
    assert app._plan_price_band() is None


async def test_the_archive_is_kept_far_longer_than_the_plan_snapshots(app, monkeypatch) -> None:
    app._history_retention = timedelta(days=8)
    today = datetime.now().astimezone().date()
    old, kept = today - timedelta(days=FORECAST_ARCHIVE_KEEP_DAYS + 1), today - timedelta(days=30)
    for day in (old, kept):
        await app._storage.save_forecast_archive(day, [ForecastHour(local_midnight(day), 0.2, 1.0, 1.0)])
    await app._purge_history()
    assert await app._storage.forecast_archive_origins(old, today) == {kept}


async def test_the_comparison_against_what_was_measured(app) -> None:
    d8, d9 = date(2026, 12, 8), date(2026, 12, 9)
    for day in (d8, d9):
        await app._archive_forecast(_day_ahead_plan(day))
    app._energy_flows = _flows
    # The aquarium cooler measured 0.4 kW all along; the price was 0.25 €/kWh.
    t = local_midnight(d8)
    while t < NOW:
        await app._storage.write(Measurement(device_id="aq", timestamp=t + timedelta(seconds=10), power_w=400.0))
        t += timedelta(minutes=5)

    async def slots(start: datetime, end: datetime, projected: bool = False, profile: int = 1) -> list[dict]:
        out, s = [], local_midnight(d8)
        while s < NOW:
            if start <= s < end:
                out.append({"slot_start": s, "import_price": 0.25, "hours": 0.25})
            s += Q
        return out
    app._storage.query_savings_slots = slots

    out = await build_forecast_accuracy(app, 2, NOW)
    assert out["leads"] == [0, 1]  # d8 + 2 lies beyond the range
    assert out["t"][0] == local_midnight(d8).isoformat()
    # Up to the last hour that is over: 24 + 11 hours.
    assert len(out["t"]) == 35
    k = out["t"].index((local_midnight(d9) + 3 * H).isoformat())
    assert out["price"]["actual"][k] == pytest.approx(0.25)
    assert out["solar"]["actual"][k] == pytest.approx(1.2)
    # Household and heating/cooling, the aquarium cooler taken out, the car left out.
    assert out["load"]["actual"][k] == pytest.approx(1.0 + 0.6 - 0.4)
    assert out["price"]["forecast"]["0"][k] == pytest.approx(0.23)
    assert out["price"]["forecast"]["1"][k] == pytest.approx(0.30)
    assert out["solar"]["forecast"]["1"][k] == pytest.approx(0.5)
    # d8 is a whole day: forecast 24 kWh of sun, 28.8 measured.
    assert out["solar"]["deviation"]["0"] == {"value": pytest.approx(4.8), "days": 1}
    assert out["load"]["deviation"]["0"]["value"] == pytest.approx(abs(24 * 1.8 - 24 * 1.2))

    transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
        assert (await c.get("/api/forecast/accuracy", params={"days": 0})).status_code == 400
        r = await c.get("/api/forecast/accuracy", params={"days": 7})
        assert r.status_code == 200, r.text
        assert r.json()["days"] == 7 and set(r.json()) >= {"t", "leads", "price", "solar", "load"}
