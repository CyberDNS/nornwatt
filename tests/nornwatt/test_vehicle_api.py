"""The vehicle API: /api/vehicles, per-vehicle routes, the guest mode."""

from __future__ import annotations

import httpx
from helpers.fleet_app import fleet_app


def _client(app) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
    return httpx.AsyncClient(transport=transport, base_url="http://ea")


def _app():
    from nornwatt.core.config import AppConfig

    app = fleet_app()
    app._cfg = AppConfig()
    app._ev_weekly_plans = {}
    app._ev_day_overrides = {}
    app._last_ev_goals = []
    app._ev_feasibility_margin = 1.2
    return app


async def test_vehicles_list_uses_vehicle_and_charger_ids() -> None:
    app = _app()
    async with _client(app) as c:
        r = await c.get("/api/vehicles")
        assert r.status_code == 200, r.text
        (v,) = r.json()
        assert v["vehicle_id"] == "ev1"
        assert v["charger_id"] is None  # away: no session
        assert "asset_id" not in v and "device_id" not in v
        assert v["charger_status"]["state"] == "default"
        assert (await c.get("/api/ev")).status_code == 404


async def test_per_vehicle_routes() -> None:
    app = _app()
    async with _client(app) as c:
        r = await c.get("/api/vehicles/ev1/plan")
        assert r.status_code == 200, r.text
        assert r.json()["vehicle_id"] == "ev1"
        assert len(r.json()["weekly"]) == 7
        assert (await c.get("/api/vehicles/nope/plan")).status_code == 404

        r = await c.put("/api/vehicles/ev1/charger", params={"charger_id": "none"})
        assert r.status_code == 200, r.text
        r = await c.put("/api/vehicles/guest/charger", params={"charger_id": "wallbox"})
        assert r.status_code == 200, r.text
        assert app._fleet.sessions.next_vehicle == {"wallbox": "guest"}

        r = await c.put("/api/guest/mode", params={"mode": "instant"})
        assert r.status_code == 200, r.text
        assert app._fleet.guest_mode("wallbox") == "instant"


async def test_orphaned_stored_data_is_reported(tmp_path, caplog) -> None:
    from nornwatt.core.models import StorageConstraints
    from nornwatt.storage.sqlite import SqliteStorageBackend

    db = SqliteStorageBackend(tmp_path / "h.db")
    await db.start()
    try:
        for device_id in ("bat", "wallbox", "aquarium_cooler"):
            await db._db.execute(
                "INSERT INTO ledger_state VALUES (?, 0.2, 1.0, '2026-01-01T00:00:00+00:00')",
                (device_id,))
        for asset_id in ("ev1", "ev_old"):
            await db._db.execute(
                "INSERT INTO ev_weekly_plan VALUES (?, 1, 1, 80, '07:00')", (asset_id,))
        await db._db.execute(
            "INSERT INTO history_5m (device_id, timestamp, pos_w, neg_w, soc_pct, samples) "
            "VALUES ('old_heater', '2026-01-01T00:00:00+00:00', 1.0, 0.0, NULL, 1)")
        await db._db.commit()

        app = _app()
        app._storage = db
        app._storage_constraints = [StorageConstraints(
            device_id="bat", capacity_kwh=5.0, max_charge_kw=2.0, max_discharge_kw=2.0)]
        await app._report_orphaned_data()
    finally:
        await db.stop()
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    # Every device-keyed table is looked at; an id of any device known counts.
    assert warnings == [
        "Stored data without a matching device: ev_weekly_plan: ev_old",
        "Stored data without a matching device: history_5m: old_heater",
        "Stored data without a matching device: ledger_state: aquarium_cooler",
    ]


async def test_vehicles_carry_the_chargers_power_while_in_session() -> None:
    from datetime import UTC, datetime

    from nornwatt.core.models import DeviceState

    app = _app()
    now = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
    states = {
        "wallbox": DeviceState(device_id="wallbox", power_w=10300.0, available=True,
                               extra={"plugged": True, "chargemode": "instant"}),
        "ev1": DeviceState(device_id="ev1", soc_pct=64.0),
    }
    app._fleet.compose(states, now)
    app._apply_sessions()
    for state in states.values():
        app._registry.update_state(state)
    async with _client(app) as c:
        (v,) = (await c.get("/api/vehicles")).json()
        assert v["charger_id"] == "wallbox"
        assert v["power_w"] == 10300.0

    # Away: no session, no power.
    states = {
        "wallbox": DeviceState(device_id="wallbox", power_w=0.0, available=False,
                               extra={"plugged": False}),
        "ev1": DeviceState(device_id="ev1", soc_pct=64.0),
    }
    app._fleet.compose(states, now)
    app._apply_sessions()
    for state in states.values():
        app._registry.update_state(state)
    async with _client(app) as c:
        (v,) = (await c.get("/api/vehicles")).json()
        assert v["charger_id"] is None
        assert v["power_w"] is None


async def test_charge_now_and_disable_routes() -> None:
    from datetime import UTC, datetime

    from nornwatt.core.models import DeviceState

    async def _noop_plan() -> None:
        return None

    app = _app()
    app._run_plan = _noop_plan
    now = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)

    def _plug(plugged: bool) -> None:
        states = {
            "wallbox": DeviceState(device_id="wallbox", power_w=10300.0 if plugged else 0.0,
                                   available=plugged,
                                   extra={"plugged": plugged, "chargemode": "instant"}),
            "ev1": DeviceState(device_id="ev1", soc_pct=64.0),
        }
        app._fleet.compose(states, now)
        app._apply_sessions()
        for state in states.values():
            app._registry.update_state(state)

    _plug(False)
    async with _client(app) as c:
        r = await c.post("/api/vehicles/ev1/force_charge", params={"target_soc_pct": 90})
        assert r.status_code == 409, r.text

        _plug(True)
        r = await c.post("/api/vehicles/ev1/force_charge", params={"target_soc_pct": 90})
        assert r.status_code == 200, r.text
        assert app._ev_force_charge == {"ev1": 90.0}
        assert any(getattr(x, "force_charge_target_soc", None) == 90.0
                   for x in app._fleet.contributors.values())
        (v,) = (await c.get("/api/vehicles")).json()
        assert v["force_charge"] == {"target_soc_pct": 90.0}

        assert (await c.delete("/api/vehicles/ev1/force_charge")).status_code == 200

        assert (await c.post("/api/vehicles/nope/disable")).status_code == 404
        assert (await c.delete("/api/vehicles/nope/disable")).status_code == 404
        assert (await c.post("/api/vehicles/ev1/disable")).status_code == 200
        r = await c.post("/api/vehicles/ev1/force_charge", params={"target_soc_pct": 90})
        assert r.status_code == 409, r.text
        assert (await c.delete("/api/vehicles/ev1/disable")).status_code == 200


def test_the_alert_service_sees_the_car_its_goal_and_its_charger() -> None:
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from nornwatt.assets.ev import build_goal_from_parts
    from nornwatt.core.models import Behaviour, DeviceState
    from nornwatt.server.alerting import AlertService

    app = _app()
    now = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
    states = {
        "wallbox": DeviceState(device_id="wallbox", power_w=0.0, available=True,
                               extra={"plugged": True}),
        "ev1": DeviceState(device_id="ev1", soc_pct=64.0),
    }
    app._fleet.compose(states, now)
    app._apply_sessions()
    for state in states.values():
        app._registry.update_state(state)
    app._observed = frozenset()
    app._label = lambda did: {"wallbox": "Garage"}.get(did, did)  # type: ignore[method-assign]
    app._control_loop = SimpleNamespace(  # type: ignore[assignment]
        last_setpoints={"wallbox": 11000.0}, last_behaviours={"wallbox": Behaviour.CHARGE})
    app._last_ev_goals = [build_goal_from_parts(
        asset_id="ev1", device_id="wallbox", capacity_kwh=60.0, max_charge_kw=11.0, min_charge_kw=4.14,
        charge_limit_soc_pct=90.0, target_soc_pct=100.0, target_by=now + timedelta(hours=5, minutes=35),
        charge_curve=[], current_soc_pct=64.0, connected=True, now=now)]

    service = AlertService(app)
    (car,) = service._cars(static=False)
    assert (car.vehicle_id, car.charger_id, car.charger_label, car.plugged) == ("ev1", "wallbox", "Garage", True)
    assert (car.soc_pct, car.target_soc_pct, car.setpoint_w, car.behaviour, car.measured_w) == (
        64.0, 100.0, 11000.0, "charge", 0.0)
    assert car.target_by is not None and f"{car.target_by:%H:%M}" == "09:35"   # Europe/Berlin
    (static,) = service._cars(static=True)
    assert (static.vehicle_id, static.target_soc_pct) == ("ev1", None)
