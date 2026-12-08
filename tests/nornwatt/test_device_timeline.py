"""The timeline of one device (``/api/devices/{id}/timeline``, server/timeline.py):
measured, plan and outlook on one axis in three views, with the price of each."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from nornwatt.core.config import AppConfig
from nornwatt.core.device_model import DeviceCategory
from nornwatt.core.execution_log import DeviceTick, ExecutionLog
from nornwatt.core.models import (
    ControlIntent,
    EnergyPlan,
    Measurement,
    PlanFlow,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.registry import DeviceRegistry
from nornwatt.server import Application
from nornwatt.server.timeline import build_timeline
from nornwatt.storage.sqlite import HistoryRow, SqliteStorageBackend

NOW = datetime(2026, 12, 8, 12, 7, tzinfo=UTC)
PLAN_START = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
Q = timedelta(minutes=15)


def _plan() -> EnergyPlan:
    """6 hours of a battery charging 2 kW then discharging 1 kW, a charger
    charging in one step, then 6 outlook hours."""
    intents = []
    flows = []
    for k in range(24):
        ts = PLAN_START + Q * k
        kw = 2.0 if k < 4 else -1.0
        intents.append(ControlIntent(device_id="bat", timestep=ts, power_kw=kw,
                                     stored_energy_kwh=5.0 + k * 0.1, reason=f"step {k}"))
        intents.append(ControlIntent(device_id="aq", timestep=ts, power_kw=0.15 if k % 2 else 0.0,
                                     stored_energy_kwh=19.0 + k * 0.01))
        flows.append(PlanFlow(timestep=ts, pv_kw=1.0 + k, grid_import_kw=0.0, grid_export_kw=0.0,
                              hours=0.25, import_price=0.20 + 0.01 * k))
    intents.append(ControlIntent(device_id="cp", timestep=PLAN_START + Q * 8, power_kw=11.0))
    outlook = [
        PlanFlow(timestep=PLAN_START + timedelta(hours=6 + h), pv_kw=0.5, grid_import_kw=0.0,
                 grid_export_kw=0.0, hours=1.0, import_price=0.30,
                 stored_kwh={"bat": 8.0}, device_kw={"bat": 1.5, "cp": 7.0})
        for h in range(6)
    ]
    return EnergyPlan(created_at=PLAN_START, step_minutes=15, intents=intents, flows=flows, outlook=outlook)


@pytest.fixture
async def app(tmp_path: Path):
    app = Application.__new__(Application)
    app._cfg = AppConfig(tariffs={"spot": {"type": "tibber"}}, default_tariff_id="spot")
    registry = DeviceRegistry()
    for device_id, category in [("bat", DeviceCategory.BATTERY), ("aq", DeviceCategory.THERMAL_LOAD),
                                ("cp", DeviceCategory.CHARGER), ("pv", DeviceCategory.PV),
                                ("tv", DeviceCategory.CONSUMER)]:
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
    app._ev_assets = [SimpleNamespace(device_id="cp", asset_id="car")]
    # The plan's prices from 14:00 on are estimated.
    app._last_price_estimated_by_ts = {PLAN_START + timedelta(hours=h): h >= 2 for h in range(6)}
    yield app
    await app._storage.stop()


def _slots(rows: list[dict]):
    async def query(start: datetime, end: datetime, projected: bool = False) -> list[dict]:
        return [r for r in rows if start <= r["slot_start"] < end]
    return query


async def _measure(app, device_id: str, start: datetime, minutes: int, power_w: float, soc: float | None = None):
    for m in range(0, minutes, 5):
        await app._storage.write(Measurement(device_id=device_id, timestamp=start + timedelta(minutes=m, seconds=10),
                                             power_w=power_w, soc_pct=soc))


# ── windows and steps ──────────────────────────────────────────────────────

async def test_short_view_is_twelve_hours_back_to_the_end_of_the_plan(app) -> None:
    await _measure(app, "bat", NOW - timedelta(hours=1), 60, 1000.0, 40.0)
    t = await build_timeline(app, "bat", "short", NOW)

    assert t["start"] == datetime(2026, 12, 8, 0, 5, tzinfo=UTC).isoformat()
    assert t["end"] == (PLAN_START + timedelta(hours=6)).isoformat()
    assert t["step_minutes"] == 5 and t["plan_step_minutes"] == 15
    assert len(t["measured"]) == 12
    assert t["measured"][0] == {"t": (NOW - timedelta(hours=1)).replace(minute=5).isoformat(),
                                "kw": 1.0, "soc_pct": 40.0}
    # The plan from the active step on, with its state of charge and reason.
    assert len(t["plan"]) == 24
    first = t["plan"][0]
    assert first["t"] == PLAN_START.isoformat() and first["kw"] == 2.0
    assert first["soc_pct"] == 50.0 and first["reason"] == "step 0"
    assert t["outlook"] == [] and t["price"]["outlook"] == []


async def test_mid_view_is_hourly_with_the_outlook_per_device(app) -> None:
    t = await build_timeline(app, "bat", "mid", NOW)

    assert t["start"] == datetime(2026, 12, 1, 12, 0, tzinfo=UTC).isoformat()
    assert t["end"] == (PLAN_START + timedelta(hours=12)).isoformat()
    assert t["step_minutes"] == 60
    # The plan's hourly mean: 4 x 2 kW, then 4 x −1 kW.
    assert [p["kw"] for p in t["plan"]] == [2.0, -1.0, -1.0, -1.0, -1.0, -1.0]
    assert t["plan"][0]["soc_pct"] == 53.0        # at the end of the hour's last step
    assert t["plan"][0]["reason"] == "step 0"
    # The outlook from the plan's per-device power.
    assert len(t["outlook"]) == 6
    assert t["outlook"][0] == {"t": (PLAN_START + timedelta(hours=6)).isoformat(), "hours": 1.0,
                               "kw": 1.5, "soc_pct": 80.0}


async def test_long_view_is_energy_per_local_day_without_a_plan(app) -> None:
    today = NOW.astimezone().date()
    old_day = today - timedelta(days=40)
    old = datetime(old_day.year, old_day.month, old_day.day, 10).astimezone(UTC)
    await app._storage.import_history("bat", [
        HistoryRow(old, 1000.0, 0.0, None), HistoryRow(old + timedelta(hours=1), 0.0, 500.0, None)])
    await _measure(app, "bat", NOW - timedelta(hours=1), 60, 600.0)

    t = await build_timeline(app, "bat", "long", NOW)

    assert t["step_minutes"] == 24 * 60
    assert t["plan"] == [] and t["outlook"] == [] and t["intended"] == []
    # Which tariff, also without prices: the chips start the same in every view.
    assert (t["price"]["tariff_id"], t["price"]["variable"]) == ("spot", True)
    assert datetime.fromisoformat(t["start"]).astimezone().date() == today - timedelta(days=364)
    by_day = {datetime.fromisoformat(r["t"]).astimezone().date(): r for r in t["measured"]}
    assert (by_day[old_day]["in_kwh"], by_day[old_day]["out_kwh"]) == (1.0, 0.5)
    assert by_day[(NOW - timedelta(hours=1)).astimezone().date()]["in_kwh"] == pytest.approx(0.6)


# ── charger, threshold device, plan vs. measured ──────────────────────────

async def test_a_charger_gets_zero_steps_and_its_outlook(app) -> None:
    t = await build_timeline(app, "cp", "short", NOW)
    assert len(t["plan"]) == 24
    assert [p["kw"] for p in t["plan"]].count(11.0) == 1
    assert sum(p["kw"] for p in t["plan"]) == 11.0
    mid = await build_timeline(app, "cp", "mid", NOW)
    assert [o["kw"] for o in mid["outlook"]] == [7.0] * 6


async def test_a_threshold_device_shows_its_value_and_band(app) -> None:
    app._storage.query_savings_slots = _slots([
        {"slot_start": NOW - timedelta(minutes=30), "import_price": 0.25,
         "detail": {"devices": {"aq": {"real_value": 19.2}}}},
    ])
    t = await build_timeline(app, "aq", "short", NOW)
    value = t["value"]
    assert (value["unit"], value["bottom"], value["top"]) == ("°C", 18.0, 20.5)
    assert value["measured"] == [{"t": (NOW - timedelta(minutes=30)).isoformat(), "v": 19.2}]
    assert value["planned"][0]["v"] == 19.0
    assert (await build_timeline(app, "bat", "short", NOW))["value"] is None


async def test_what_the_plan_intended_comes_from_the_execution_log(app) -> None:
    log = ExecutionLog(step_minutes=15)
    rows = []
    start = NOW - timedelta(hours=2, minutes=7)
    for m in range(31):
        rows += log.record(start + timedelta(minutes=m), {"bat": DeviceTick("charge", 1500.0, 1500.0, 900.0)}, start)
    await app._storage.save_execution_slots(rows)

    short = await build_timeline(app, "bat", "short", NOW)
    assert [i["kw"] for i in short["intended"]] == [1.5, 1.5]
    mid = await build_timeline(app, "bat", "mid", NOW)
    assert mid["intended"] == [{"t": start.isoformat(), "kw": 1.5}]
    assert (await build_timeline(app, "bat", "long", NOW))["intended"] == []


# ── price ──────────────────────────────────────────────────────────────────

async def test_price_segments_paid_day_ahead_and_estimated(app) -> None:
    app._storage.query_savings_slots = _slots([
        {"slot_start": NOW - timedelta(hours=1, minutes=7) + Q * k, "import_price": 0.10 + 0.04 * k}
        for k in range(4)
    ])
    short = await build_timeline(app, "bat", "short", NOW)
    price = short["price"]
    assert price["variable"] is True
    assert [p["price"] for p in price["measured"]] == [0.10, 0.14, 0.18, 0.22]
    assert price["day_ahead"][0] == {"t": PLAN_START.isoformat(), "price": 0.20, "estimated": False}
    assert price["day_ahead"][8]["estimated"] is True        # 14:00

    mid = (await build_timeline(app, "bat", "mid", NOW))["price"]
    assert mid["measured"] == [{"t": (NOW - timedelta(hours=1, minutes=7)).isoformat(), "price": 0.16}]
    assert [p["estimated"] for p in mid["day_ahead"]] == [False, False, True, True, True, True]
    assert mid["day_ahead"][0]["price"] == pytest.approx(0.215)
    assert mid["outlook"][0] == {"t": (PLAN_START + timedelta(hours=6)).isoformat(), "hours": 1.0, "price": 0.30}


async def test_a_flat_tariff_is_not_variable(app) -> None:
    app._cfg = AppConfig(tariffs={"flat": {"type": "flat_rate"}}, default_tariff_id="flat")
    assert (await build_timeline(app, "bat", "short", NOW))["price"]["variable"] is False


# ── PV forecast ────────────────────────────────────────────────────────────

async def test_the_solar_forecast_only_with_one_pv_system(app) -> None:
    yesterday = NOW.astimezone().date() - timedelta(days=1)
    midnight = datetime(yesterday.year, yesterday.month, yesterday.day).astimezone(UTC)
    day_ahead = EnergyPlan(created_at=midnight - timedelta(minutes=20), step_minutes=60, flows=[
        PlanFlow(timestep=midnight + timedelta(hours=h), pv_kw=float(h), grid_import_kw=0.0,
                 grid_export_kw=0.0, hours=1.0) for h in range(24)])
    await app._storage.save_plan_snapshot(day_ahead, day_ahead=True)

    mid = await build_timeline(app, "pv", "mid", NOW)
    forecast = mid["pv_forecast"]
    assert [p["kw"] for p in forecast["past"]][:3] == [0.0, 1.0, 2.0]
    assert forecast["plan"][0]["kw"] == pytest.approx((1 + 2 + 3 + 4) / 4)
    assert [o["kw"] for o in forecast["outlook"]] == [0.5] * 6
    assert (await build_timeline(app, "bat", "mid", NOW))["pv_forecast"] is None

    app._registry.register(SimpleNamespace(device_id="pv2", category=DeviceCategory.PV))
    assert (await build_timeline(app, "pv", "mid", NOW))["pv_forecast"] is None


# ── no plan, unknown device ────────────────────────────────────────────────

async def test_a_device_without_a_plan_has_an_empty_plan(app) -> None:
    t = await build_timeline(app, "tv", "mid", NOW)
    assert t["plan"] == [] and t["outlook"] == []
    app._display_plan = None
    app._control_loop = SimpleNamespace(_active_plan=None)
    t = await build_timeline(app, "bat", "short", NOW)
    assert t["plan"] == [] and t["plan_step_minutes"] is None
    assert t["end"] == NOW.isoformat()


async def test_the_endpoint_answers_404_and_400(app) -> None:
    transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
        assert (await c.get("/api/devices/nope/timeline")).status_code == 404
        assert (await c.get("/api/devices/bat/timeline", params={"view": "year"})).status_code == 400
        r = await c.get("/api/devices/bat/timeline", params={"view": "mid"})
        assert r.status_code == 200, r.text
        assert r.json()["view"] == "mid"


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

    price = (await build_timeline(app, "tv", "short", NOW))["price"]
    assert (price["tariff_id"], price["tariff_label"], price["variable"]) == ("hp", "Heat pump", True)
    # Its own tariff's prices, not what the house paid on the default one.
    assert [p["price"] for p in price["measured"]] == [0.11]
    assert price["day_ahead"][0] == {"t": PLAN_START.isoformat(), "price": 0.16, "estimated": False}
    assert datetime.fromisoformat(price["day_ahead"][-1]["t"]) < PLAN_START + timedelta(hours=6)
    assert price["outlook"] == []
    # A battery on the default tariff keeps the default price.
    bat = (await build_timeline(app, "bat", "short", NOW))["price"]
    assert (bat["tariff_id"], [p["price"] for p in bat["measured"]]) == ("spot", [0.40])


async def test_a_flat_rate_of_its_own_had_that_price_before(app) -> None:
    from nornwatt.plugins.flat_rate.tariff import FlatRateTariff

    app._cfg = AppConfig(tariffs={"spot": {"type": "tibber"}, "hp": {"type": "flat_rate"}}, default_tariff_id="spot")
    app._tariffs = {"hp": FlatRateTariff("hp", import_price_eur_per_kwh=0.178, export_price_eur_per_kwh=0.0)}
    app._secondary_consumers = lambda: {"hp": ["tv"]}
    price = (await build_timeline(app, "tv", "short", datetime.now(UTC)))["price"]
    assert price["variable"] is False
    assert {p["price"] for p in price["measured"]} == {0.178}
    assert {p["price"] for p in price["day_ahead"]} == {0.178}
