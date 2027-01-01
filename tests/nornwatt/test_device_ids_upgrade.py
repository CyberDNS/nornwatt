"""A database of Nornwatt 0.10.0, the release before device ids could change:
this version opens it, finds its devices' data and moves it to a new id.

The database is ``fixtures/device_ids/v0_10_0.sql``, written by 0.10.0's own
storage code (``fixtures/device_ids/make_v0_10_0.py`` says how to make it
again).  Run these tests alone with::

    uv run pytest tests/nornwatt/test_device_ids_upgrade.py
"""

from __future__ import annotations

import json
import socket
import sqlite3
from pathlib import Path

import httpx
import pytest

from nornwatt.storage import device_files
from nornwatt.storage.sqlite import SCHEMA_VERSION, SqliteStorageBackend

DUMP = Path(__file__).parent / "fixtures" / "device_ids" / "v0_10_0.sql"

#: Every table 0.10.0 wrote a device's row into, with that row's id column.
_ROWS = {
    "history_5m": "device_id", "ledger_state": "device_id", "ledger_history": "device_id",
    "ev_weekly_plan": "asset_id", "ev_day_overrides": "asset_id",
    "vehicle_sessions": "charger_id", "charger_next_vehicle": "charger_id",
}


def _old_database(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(DUMP.read_text())
    conn.close()
    return path


def _query(db: Path, sql: str, params: tuple = ()) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _counts(db: Path) -> dict[str, int]:
    return {t: _query(db, f"SELECT COUNT(*) FROM {t}")[0][0] for t in (*_ROWS, "savings_slots", "savings_state")}


def test_the_dump_is_a_database_of_0_10_0(tmp_path: Path) -> None:
    db = _old_database(tmp_path / "history.db")
    assert _query(db, "PRAGMA user_version") == [(1,)]
    assert _query(db, "SELECT COUNT(*) FROM site_values") == [(0,)]  # 0.10.0 remembered no devices


async def test_this_version_opens_it_and_moves_a_battery_and_a_car(tmp_path: Path) -> None:
    db = _old_database(tmp_path / "history.db")
    before = _counts(db)
    storage = SqliteStorageBackend(db)
    await storage.start()
    try:
        # Opening it keeps every row and the schema version.
        assert _counts(db) == before
        assert _query(db, "PRAGMA user_version") == [(SCHEMA_VERSION,)]
        ids = await storage.stored_ids()
        assert {"heater", "home_battery"} <= ids["history_5m"]
        assert ids["ev_weekly_plan"] == {"family_car"} and "garage_charger" in ids["vehicle_sessions.charger_id"]
        assert await storage.stored_kinds("home_battery") == ["history", "battery_costs", "savings"]

        await storage.rename_device_data("home_battery", "cellar_battery")
        await storage.rename_device_data("family_car", "family_ev")
        await storage.rename_device_data("garage_charger", "carport")

        for old in ("home_battery", "family_car", "garage_charger"):
            assert not await storage.has_device_data(old), old
    finally:
        await storage.stop()

    assert _counts(db) == before  # moved, nothing lost or doubled
    assert _query(db, "SELECT COUNT(*) FROM history_5m WHERE device_id = 'cellar_battery'") == [(3,)]
    assert _query(db, "SELECT cost_basis, stored_energy_kwh FROM ledger_state") == [(0.21, 4.5)]
    assert _query(db, "SELECT device_id FROM ledger_history") == [("cellar_battery",)]
    assert _query(db, "SELECT asset_id, target_soc_pct FROM ev_weekly_plan") == [("family_ev", 80.0)]
    assert _query(db, "SELECT asset_id, skip FROM ev_day_overrides") == [("family_ev", 1)]
    assert _query(db, "SELECT owner FROM day_type_entries") == [("car:family_ev",)]
    assert _query(db, "SELECT charger_id, vehicle_id, ended_at FROM vehicle_sessions") == [("carport", "family_ev", None)]
    assert _query(db, "SELECT charger_id, choice FROM charger_next_vehicle") == [("carport", "family_ev")]
    stored, components, detail, held = _query(
        db, "SELECT stored_detail, components, detail, held FROM savings_slots")[0]
    assert json.loads(stored) == {"real": {"cellar_battery": 4.5}, "uncontrolled": {"cellar_battery": 4.0}}
    assert json.loads(components) == {"batteries": {"cellar_battery": 0.1}}
    assert json.loads(detail) == {"cellar_battery": {"mode": "discharge"}}
    assert json.loads(held) == {"batteries": {"kwh": 0.5}}  # structural names stay
    (state,) = _query(db, "SELECT state FROM savings_state")[0]
    assert json.loads(state) == {"batteries": {"cellar_battery": {"stored": 4.5}}, "evs": {"family_ev": {}}}


CONFIG = """\
tariffs:
  grid:
    type: flat_rate
    price_per_kwh: 0.30

devices:
  - id: grid_meter
    category: meter
    type: tasmota
    host: 127.0.0.1:9          # nothing listens here
    profile: iskra_mt175
  - id: heater
    category: consumer
    label: Heater
    type: generic_consumer
    metered_by: grid_meter

optimizer:
  horizon_hours: 4
"""


@pytest.fixture
async def upgraded(tmp_path: Path, monkeypatch):
    """The app of this version started on 0.10.0's database."""
    from nornwatt.server import Application

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)
    db = _old_database(tmp_path / "data" / "history.db")
    monkeypatch.setenv("NORNWATT_PORT", str(port))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    app = Application(config_path=config, db_path=db)
    await app.start()
    # The start's history upkeep rolls 0.10.0's old 5-minute rows up into
    # hours in the background; one whole pass here, so the rows stay put.
    await app._purge_history()
    transport = httpx.ASGITransport(app=app._api, client=("127.0.0.1", 1))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client, config, db
    finally:
        await app.stop()


def _heater_rows(db: Path, device_id: str) -> int:
    """Its history rows (the start rolls 0.10.0's old 5-minute rows up into hours)."""
    return sum(_query(db, f"SELECT COUNT(*) FROM {t} WHERE device_id = ?", (device_id,))[0][0]
               for t in ("history_5m", "history_1h"))


async def test_the_first_start_asks_nothing_and_change_id_moves_the_old_data(upgraded) -> None:
    app, client, config, db = upgraded
    # 0.10.0 remembered no devices: the first start only notes them.  The
    # battery and the car of the old database have no device here: nothing
    # is asked about them and nothing of them is touched.
    assert (await client.get("/api/config/id_changes")).json() == {"questions": []}
    assert (await client.get("/api/config/devices/heater/data")).json()["kinds"] == ["history"]
    rows = _heater_rows(db, "heater")
    assert rows > 0

    r = await client.post("/api/config/devices/heater/rename", json={"new_id": "space_heater"})

    assert r.status_code == 200, r.text
    assert r.json()["device_id"] == "space_heater"
    assert (_heater_rows(db, "heater"), _heater_rows(db, "space_heater")) == (0, rows)
    assert _heater_rows(db, "home_battery") > 0
    assert _query(db, "SELECT asset_id FROM ev_weekly_plan") == [("family_car",)]
    # The copy made before the move is still 0.10.0's data.
    backup = db.parent / device_files.BACKUP_FILE
    assert _heater_rows(backup, "heater") == rows


async def test_after_the_first_start_an_id_changed_by_hand_is_asked_about(upgraded) -> None:
    app, client, config, db = upgraded
    config.write_text(config.read_text().replace("id: heater", "id: radiator"))
    assert (await client.post("/api/config/reload")).status_code == 200

    (q,) = (await client.get("/api/config/id_changes")).json()["questions"]
    assert q["device_id"] == "radiator" and [c["id"] for c in q["candidates"]] == ["heater"]
    rows = _heater_rows(db, "heater")
    assert rows > 0  # nothing moves without an answer

    r = await client.post("/api/config/id_changes/radiator", json={"answer": "move", "old_id": "heater"})

    assert r.status_code == 200, r.text
    assert (_heater_rows(db, "heater"), _heater_rows(db, "radiator")) == (0, rows)
