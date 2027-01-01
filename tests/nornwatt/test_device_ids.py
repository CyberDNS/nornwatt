"""A device id that changes: its data moves along (all or nothing), and an id
changed outside the UI is noticed and asked about."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from nornwatt.config.document import ConfigDocument
from nornwatt.config.references import renamed_device
from nornwatt.core.device_ids import (
    IdState,
    after_decline,
    after_move,
    kept_identities,
    observe,
    questions,
)
from nornwatt.core.device_model import DeviceCategory
from nornwatt.mqtt.device_entities import DiscoveryDevice, _device_sensor_config, _Field
from nornwatt.mqtt.ev_entities import _discovery_configs
from nornwatt.storage import device_files
from nornwatt.storage.sqlite import SqliteStorageBackend
from nornwatt.storage.sqlite.device_ids import DONE_KEY, rename_json

T1 = "2026-12-01T10:00:00+00:00"
T2 = "2026-12-01T11:00:00+00:00"


@pytest.fixture
async def storage(tmp_path: Path):
    backend = SqliteStorageBackend(tmp_path / "data" / "history.db")
    await backend.start()
    try:
        yield backend
    finally:
        await backend.stop()


def _sql(storage: SqliteStorageBackend, sql: str, params: tuple = ()) -> list[tuple]:
    conn = sqlite3.connect(storage.db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def _history(storage, table: str, device: str, ts: str, w: float, source: str | None = None) -> None:
    cols = "device_id, timestamp, pos_w, neg_w, soc_pct, samples" + (", source" if table == "history_1h" else "")
    values = (device, ts, w, 0.0, None, 1) + ((source,) if table == "history_1h" else ())
    _sql(storage, f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' * len(values))})", values)


# ── JSON ─────────────────────────────────────────────────────────────────────

def test_rename_json_renames_keys_values_and_car_owners() -> None:
    value = {"real": {"bat": 1.0}, "evs": {"wb": {"vehicle_id": "bat"}}, "owner": "car:bat",
             "booked": [{"component": "bat"}], "other": "battery"}
    assert rename_json(value, "bat", "house_bat") == {
        "real": {"house_bat": 1.0}, "evs": {"wb": {"vehicle_id": "house_bat"}},
        "owner": "car:house_bat", "booked": [{"component": "house_bat"}], "other": "battery"}


def test_rename_json_keeps_the_new_ids_value_where_both_have_one() -> None:
    assert rename_json({"old": 1, "new": 2}, "old", "new") == {"new": 2}


def test_rename_json_never_renames_a_structural_name() -> None:
    value = {"pv": 1.0, "batteries": 2.0}
    assert rename_json(value, "pv", "solar") == value


# ── The database ─────────────────────────────────────────────────────────────

async def test_every_kind_of_stored_data_moves(storage) -> None:
    for table in ("history_5m", "history_1h"):
        _history(storage, table, "old", T1, 100.0)
    rows = [
        ("INSERT INTO ledger_state VALUES ('old', 0.2, 3.0, ?)", (T1,)),
        ("INSERT INTO ledger_history VALUES ('old', ?, 0.2, 3.0)", (T1,)),
        ("INSERT INTO control_execution (slot_start, device_id, seconds, mode) VALUES (?, 'old', 900, 'hold')", (T1,)),
        ("INSERT INTO ev_weekly_plan VALUES ('old', 1, 1, 80, '07:00')", ()),
        ("INSERT INTO ev_day_overrides (asset_id, date) VALUES ('old', '2026-12-02')", ()),
        ("INSERT INTO ev_day_type_targets (asset_id, day_type, mode) VALUES ('old', 'office', 'target')", ()),
        ("INSERT INTO ev_journeys (asset_id, date) VALUES ('old', '2026-12-02')", ()),
        ("INSERT INTO ev_force_charge VALUES ('old', 80, ?)", (T1,)),
        ("INSERT INTO ev_disabled VALUES ('old', ?)", (T1,)),
        ("INSERT INTO vehicle_sessions (charger_id, vehicle_id, plugged_at, started_at, source)"
         " VALUES ('wb', 'old', ?, ?, 'default')", (T1, T1)),
        ("INSERT INTO charger_next_vehicle VALUES ('wb', 'old')", ()),
        ("INSERT INTO day_type_entries VALUES ('car:old', '2026-12-02', 'away')", ()),
        ("INSERT INTO day_type_cars VALUES ('person:anna', '2026-12-02', 'old')", ()),
        ("INSERT INTO self_tests (device_id, started_at, state) VALUES ('old', ?, ?)",
         (T1, json.dumps({"device_id": "old"}))),
        ("INSERT INTO alerts (key, since, kind, device_id, severity, title, message, raised_at, last_seen)"
         " VALUES ('soc_jump.old', ?, 'soc_jump', 'old', 'info', 't', 'm', ?, ?)", (T1, T1, T1)),
        ("INSERT INTO savings_slots (slot_start, hours, real_cost, uncontrolled_cost, real_bill,"
         " uncontrolled_bill, ev_saving, components, detail) VALUES (?, 0.25, 0, 0, 0, 0, 0, ?, ?)",
         (T1, json.dumps({"batteries": 0.1, "old": 0.2}), json.dumps({"forced": {"old": 1.0}}))),
        ("INSERT INTO savings_state VALUES (1, ?, ?)", (T1, json.dumps({"real": {"old": {"stored_kwh": 1}}}))),
        ("INSERT INTO projected_savings_state VALUES (1, ?, ?)",
         (T1, json.dumps({"tracker": {"unc": {"old": {}}}, "projection": {"stored": {"old": 1.0}}}))),
        ("INSERT INTO savings_checkpoints VALUES (?, ?)", (T1, json.dumps({"last_resync": {"old": T1}}))),
        ("INSERT INTO planned_savings VALUES ('2026-12-01', ?, 1.0, ?)", (T1, json.dumps({"old": 0.5}))),
        ("INSERT INTO savings_profiles (name, kind, entity_id, settings, created_at)"
         " VALUES ('p', 'user', 'e', ?, ?)", (json.dumps({"batteries": {"old": {"mode": "own"}}}), T1)),
    ]
    for sql, params in rows:
        _sql(storage, sql, params)
    assert await storage.stored_kinds("old") == [
        "history", "battery_costs", "execution", "car_plans", "sessions", "self_tests", "alerts", "savings"]

    await storage.rename_device_data("old", "new")

    assert not await storage.has_device_data("old")
    assert await storage.has_device_data("new")
    for table, col in (("history_5m", "device_id"), ("history_1h", "device_id"), ("ledger_state", "device_id"),
                       ("ledger_history", "device_id"), ("control_execution", "device_id"),
                       ("ev_weekly_plan", "asset_id"), ("ev_day_overrides", "asset_id"),
                       ("ev_day_type_targets", "asset_id"), ("ev_journeys", "asset_id"),
                       ("ev_force_charge", "asset_id"), ("ev_disabled", "asset_id"),
                       ("vehicle_sessions", "vehicle_id"), ("self_tests", "device_id"), ("alerts", "device_id")):
        assert _sql(storage, f"SELECT COUNT(*) FROM {table} WHERE {col} = 'new'") == [(1,)], table
    assert _sql(storage, "SELECT choice FROM charger_next_vehicle") == [("new",)]
    assert _sql(storage, "SELECT owner FROM day_type_entries") == [("car:new",)]
    assert _sql(storage, "SELECT car FROM day_type_cars") == [("new",)]
    assert _sql(storage, "SELECT key FROM alerts") == [("soc_jump.new",)]
    assert json.loads(_sql(storage, "SELECT state FROM self_tests")[0][0]) == {"device_id": "new"}
    components, detail = _sql(storage, "SELECT components, detail FROM savings_slots")[0]
    assert json.loads(components) == {"batteries": 0.1, "new": 0.2}
    assert json.loads(detail) == {"forced": {"new": 1.0}}
    assert "new" in _sql(storage, "SELECT state FROM savings_state")[0][0]
    assert json.loads(_sql(storage, "SELECT state FROM projected_savings_state")[0][0]) == {
        "tracker": {"unc": {"new": {}}}, "projection": {"stored": {"new": 1.0}}}
    assert '"new"' in _sql(storage, "SELECT state FROM savings_checkpoints")[0][0]
    assert json.loads(_sql(storage, "SELECT components FROM planned_savings")[0][0]) == {"new": 0.5}
    assert json.loads(_sql(storage, "SELECT settings FROM savings_profiles")[0][0]) == {
        "batteries": {"new": {"mode": "own"}}}


async def test_the_new_ids_hour_wins_and_hours_of_only_one_are_kept(storage) -> None:
    _history(storage, "history_5m", "old", T1, 100.0)
    _history(storage, "history_5m", "new", T1, 200.0)   # both: the new id's stays
    _history(storage, "history_5m", "old", T2, 300.0)   # only the old one's
    _history(storage, "history_5m", "new", "2026-12-01T12:00:00+00:00", 400.0)   # only the new one's

    await storage.rename_device_data("old", "new")

    assert _sql(storage, "SELECT timestamp, pos_w FROM history_5m ORDER BY timestamp") == [
        (T1, 200.0), (T2, 300.0), ("2026-12-01T12:00:00+00:00", 400.0)]


async def test_a_measured_hour_of_the_old_id_wins_over_an_imported_one(storage) -> None:
    _history(storage, "history_1h", "old", T1, 100.0)
    _history(storage, "history_1h", "new", T1, 999.0, source="imported")
    _history(storage, "history_1h", "new", T2, 200.0)

    await storage.rename_device_data("old", "new")

    assert _sql(storage, "SELECT timestamp, pos_w FROM history_1h ORDER BY timestamp") == [(T1, 100.0), (T2, 200.0)]


async def test_a_weekly_plan_set_under_the_new_id_stays_whole(storage) -> None:
    _sql(storage, "INSERT INTO ev_weekly_plan VALUES ('old', 1, 1, 80, '07:00')")
    _sql(storage, "INSERT INTO ev_weekly_plan VALUES ('old', 2, 1, 80, '07:00')")
    _sql(storage, "INSERT INTO ev_weekly_plan VALUES ('new', 1, 1, 60, '08:00')")

    await storage.rename_device_data("old", "new")

    assert _sql(storage, "SELECT asset_id, weekday, target_soc_pct FROM ev_weekly_plan") == [("new", 1, 60.0)]


async def test_an_interrupted_move_leaves_everything_as_it_was(storage) -> None:
    _history(storage, "history_5m", "old", T1, 100.0)
    _sql(storage, "INSERT INTO ledger_state VALUES ('old', 0.2, 3.0, ?)", (T1,))
    _sql(storage, "INSERT INTO ev_force_charge VALUES ('old', 80, ?)", (T1,))

    with pytest.raises(RuntimeError):
        await storage.rename_device_data("old", "new", {DONE_KEY: "t"}, fail_after="ledger_state")

    assert _sql(storage, "SELECT device_id FROM history_5m") == [("old",)]
    assert _sql(storage, "SELECT device_id FROM ledger_state") == [("old",)]
    assert await storage.load_site_value(DONE_KEY) is None
    # The connection works on.
    await storage.save_site_value("x", 1)
    assert await storage.load_site_value("x") == 1


# ── Files ────────────────────────────────────────────────────────────────────

def _files(data: Path) -> None:
    (data / "learned_models").mkdir(parents=True)
    (data / "learned_models" / "efficiency_old.json").write_text("old model")
    (data / "learned_models" / "efficiency_new.json").write_text("new model")
    (data / "learned_models" / "old_forecast.json").write_text("forecast")
    (data / "history_import").mkdir()
    (data / "history_import" / "old.json").write_text("old import")
    (data / "history_import" / "new.json").write_text("new import")
    (data / "energy_dashboard_ids.json").write_text(json.dumps({"ids": {"sensor.e": "old"}}))


def test_files_move_learned_models_of_the_old_id_win_and_state_of_the_new(tmp_path: Path) -> None:
    _files(tmp_path)
    token = device_files.stage(tmp_path, "old", "new")
    assert device_files.recover(tmp_path, done_token=token) == "finished"

    models = tmp_path / "learned_models"
    assert (models / "efficiency_new.json").read_text() == "old model"
    assert (models / "new_forecast.json").read_text() == "forecast"
    assert not (models / "efficiency_old.json").exists() and not (models / "old_forecast.json").exists()
    assert (tmp_path / "history_import" / "new.json").read_text() == "new import"
    assert not (tmp_path / "history_import" / "old.json").exists()
    assert json.loads((tmp_path / "energy_dashboard_ids.json").read_text()) == {"ids": {"sensor.e": "new"}}
    assert not (tmp_path / device_files.STAGE_DIR).exists()


def test_files_of_a_move_interrupted_before_the_database_stay_as_they_were(tmp_path: Path) -> None:
    _files(tmp_path)
    device_files.stage(tmp_path, "old", "new")
    assert device_files.recover(tmp_path, done_token=None) == "undone"

    assert (tmp_path / "learned_models" / "efficiency_old.json").read_text() == "old model"
    assert (tmp_path / "learned_models" / "efficiency_new.json").read_text() == "new model"
    assert not (tmp_path / "learned_models" / "new_forecast.json").exists()
    assert not (tmp_path / device_files.STAGE_DIR).exists()
    assert device_files.recover(tmp_path, done_token=None) is None


# ── Detection ────────────────────────────────────────────────────────────────

def _rec(category: str = "battery", type_: str = "sma", links=("host=10.0.0.5",), energy=None) -> dict:
    return {"category": category, "type": type_, "label": "X", "links": list(links), "energy": energy}


def test_the_first_look_only_remembers_the_devices() -> None:
    state = observe(None, {"bat": _rec()}, lambda _i: True)
    assert state.known == {"bat": _rec()} and questions(state) == []


def test_a_renamed_device_with_the_same_connection_is_a_clear_match() -> None:
    state = observe(None, {"bat": _rec(), "pv": _rec("pv")}, lambda _i: True)
    state = observe(state, {"house_bat": _rec(), "pv": _rec("pv")}, lambda _i: True)

    (q,) = questions(state)
    assert q["device_id"] == "house_bat" and q["suggested"] == "bat"
    assert [c["id"] for c in q["candidates"]] == ["bat"]


def test_without_a_clear_match_the_vanished_devices_of_the_category_are_offered() -> None:
    state = observe(None, {"a": _rec(links=("host=1",)), "b": _rec(links=("host=2",))}, lambda _i: True)
    state = observe(state, {"c": _rec(links=("host=3",))}, lambda _i: True)

    (q,) = questions(state)
    assert q["suggested"] is None and [c["id"] for c in q["candidates"]] == ["a", "b"]


def test_a_dashboard_consumer_is_matched_by_its_energy_sensor() -> None:
    state = observe(None, {"fridge": _rec("consumer", "generic_consumer", (), "sensor.e")}, lambda _i: True)
    state = observe(state, {"cooler": _rec("consumer", "generic_consumer", (), "sensor.e")}, lambda _i: True)
    assert questions(state)[0]["suggested"] == "fridge"


def test_nothing_is_asked_without_data_or_of_another_category() -> None:
    state = observe(None, {"bat": _rec(), "car": _rec("vehicle")}, lambda _i: True)
    assert questions(observe(state, {"bat2": _rec()}, lambda i: i != "bat")) == []
    assert questions(observe(state, {"bat": _rec(), "car2": _rec("battery")}, lambda _i: True)) == []


def test_a_new_device_is_not_asked_about_again_and_nothing_moves() -> None:
    state = observe(None, {"bat": _rec()}, lambda _i: True)
    state = after_decline(observe(state, {"bat2": _rec()}, lambda _i: True), "bat2")
    assert questions(state) == [] and "bat" in state.vanished
    assert questions(observe(state, {"bat2": _rec()}, lambda _i: True)) == []


def test_after_a_move_the_new_id_keeps_the_old_identity() -> None:
    state = observe(None, {"bat": _rec()}, lambda _i: True)
    state = observe(state, {"house_bat": _rec()}, lambda _i: True)
    assert kept_identities(state) == {"bat"}

    moved = after_move(state, "bat", "house_bat")
    assert moved.identity("house_bat") == "bat" and moved.retired == ["house_bat"]
    assert questions(moved) == [] and moved.vanished == {}
    back = after_move(IdState(known={"house_bat": _rec()}, identities=moved.identities), "house_bat", "bat")
    assert back.identities == {}


# ── config.yaml ──────────────────────────────────────────────────────────────

CONFIG = """\
devices:
  - id: grid
    category: meter
    type: tasmota
    host: 127.0.0.1:9
    params:
      curtail_order: [pv, car]   # cars first
  - id: car
    category: vehicle
    type: generic_vehicle
    label: Car
  - id: wallbox
    category: charger
    type: generic_charger
    metered_by: grid
    params:
      default_vehicle: car
household:
  people:
    - id: anna
      cars: [car]
alerts:
  ignore_devices: [car, wallbox]
"""


def test_the_id_and_every_reference_change_and_comments_stay() -> None:
    text = renamed_device(ConfigDocument(CONFIG), "car", "family_car")
    doc = ConfigDocument(text)
    assert doc.device_ids() == ["grid", "family_car", "wallbox"]
    assert doc.entry("devices", "family_car")["label"] == "Car"
    assert doc.entry("devices", "wallbox")["params"]["default_vehicle"] == "family_car"
    assert doc.entry("devices", "grid")["params"]["curtail_order"] == ["pv", "family_car"]
    assert doc.section("household")["people"][0]["cars"] == ["family_car"]
    assert doc.section("alerts")["ignore_devices"] == ["family_car", "wallbox"]
    assert "# cars first" in text
    assert "car" not in [v for v in doc.section("alerts")["ignore_devices"]]


def test_a_connection_to_the_renamed_device_changes() -> None:
    doc = ConfigDocument(renamed_device(ConfigDocument(CONFIG), "grid", "main_meter"))
    assert doc.entry("devices", "wallbox")["metered_by"] == "main_meter"


# ── Home Assistant ───────────────────────────────────────────────────────────

def test_a_device_keeps_its_published_unique_ids() -> None:
    field = _Field("power_w", "Power", ".0f", "W", "power")
    device = DiscoveryDevice("house_bat", "Battery", DeviceCategory.BATTERY, "sma", published_id="bat")
    topic, config = _device_sensor_config(device, field)
    assert topic.endswith("/nw_dev_bat_power_w/config")
    assert config["unique_id"] == "nw_dev_bat_power_w"
    assert config["device"]["identifiers"] == ["nornwatt_device_bat"]


def test_a_vehicle_keeps_its_published_unique_ids() -> None:
    class _Asset:
        asset_id, label, charge_limit_soc_pct, capacity_kwh = "family_car", "Car", 80.0, 60.0

        def __getattr__(self, _name):
            return None

    configs = _discovery_configs(_Asset(), {"identifiers": ["nornwatt_ev_car"]}, uid="car")
    assert all("nw_ev_car_" in topic for topic, _ in configs)
    assert all(c["unique_id"].startswith("nw_ev_car_") for _, c in configs)


# ── Through the API, with a running app ──────────────────────────────────────

APP_CONFIG = """\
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

alerts:
  ignore_devices: [heater]

optimizer:
  horizon_hours: 4
"""


@pytest.fixture
async def running(tmp_path: Path, monkeypatch):
    import socket

    import httpx

    from nornwatt.server import Application

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = tmp_path / "config.yaml"
    config.write_text(APP_CONFIG)
    monkeypatch.setenv("NORNWATT_PORT", str(port))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    app = Application(config_path=config, db_path=tmp_path / "data" / "history.db")
    await app.start()
    conn = sqlite3.connect(app.db_path)
    conn.execute("INSERT INTO history_1h (device_id, timestamp, pos_w, neg_w, soc_pct, samples)"
                 " VALUES ('heater', ?, 500, 0, NULL, 12)", (T1,))
    conn.commit()
    conn.close()
    transport = httpx.ASGITransport(app=app._api, client=("127.0.0.1", 1))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client, config
    finally:
        await app.stop()


def _rows(app, device_id: str) -> int:
    conn = sqlite3.connect(app.db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM history_1h WHERE device_id = ?", (device_id,)).fetchone()[0]
    finally:
        conn.close()


async def test_change_id_renames_the_device_its_references_and_its_data(running) -> None:
    app, client, config = running
    assert (await client.get("/api/config/devices/heater/data")).json()["kinds"] == ["history"]

    r = await client.post("/api/config/devices/heater/rename", json={"new_id": "space_heater"})

    assert r.status_code == 200, r.text
    doc = ConfigDocument(config.read_text())
    assert "space_heater" in doc.device_ids() and "heater" not in doc.device_ids()
    assert doc.section("alerts")["ignore_devices"] == ["space_heater"]
    assert "# nothing listens here" in config.read_text()
    assert "space_heater" in app.running_devices()
    assert (_rows(app, "heater"), _rows(app, "space_heater")) == (0, 1)
    assert app.identity_of("space_heater") == "heater"
    assert (await client.get("/api/config/id_changes")).json() == {"questions": []}


async def test_change_id_to_an_id_in_use_changes_nothing(running) -> None:
    app, client, config = running
    before = config.read_text()
    for new_id in ("grid_meter", "Bad Id", "heater", "pv"):
        r = await client.post("/api/config/devices/heater/rename", json={"new_id": new_id})
        assert r.status_code == 422, new_id
    assert config.read_text() == before and _rows(app, "heater") == 1


async def test_a_failed_move_leaves_the_file_the_data_and_the_running_devices(running) -> None:
    app, client, config = running
    before = config.read_text()
    app._id_move_fail_after = "history_1h"

    r = await client.post("/api/config/devices/heater/rename", json={"new_id": "space_heater"})

    assert r.status_code == 500
    assert config.read_text() == before
    assert (_rows(app, "heater"), _rows(app, "space_heater")) == (1, 0)
    assert "heater" in app.running_devices()


def _raise_question_alert(app) -> None:
    from datetime import UTC, datetime

    app._alerts.registry.evaluate(app._alerts._checks.run(app._alerts._snapshot()), datetime.now(UTC))
    alert = app._alerts.registry.get("device_id_changed.radiator")
    assert alert is not None and alert.link == "/settings/devices?device=radiator"
    # A reload holds the active alerts; this one must not be among them.
    app._alerts.configure()
    assert app._alerts.registry.get("device_id_changed.radiator").clear_after_s == 0


async def test_an_id_changed_by_hand_is_asked_about_and_moves_on_request(running) -> None:
    app, client, config = running
    config.write_text(config.read_text().replace("id: heater", "id: radiator")
                      .replace("[heater]", "[radiator]"))
    assert (await client.post("/api/config/reload")).status_code == 200

    (q,) = (await client.get("/api/config/id_changes")).json()["questions"]
    assert q["device_id"] == "radiator" and [c["id"] for c in q["candidates"]] == ["heater"]
    assert _rows(app, "heater") == 1   # nothing moved by itself
    findings = app._alerts._checks.run(app._alerts._snapshot())
    assert any(f.kind == "device_id_changed" and f.device_id == "radiator" for f in findings)
    _raise_question_alert(app)

    r = await client.post("/api/config/id_changes/radiator", json={"answer": "move", "old_id": "heater"})

    assert r.status_code == 200, r.text
    assert (_rows(app, "heater"), _rows(app, "radiator")) == (0, 1)
    assert (await client.get("/api/config/id_changes")).json() == {"questions": []}
    # The alert ends with the answer, not after the hold of the reload.
    assert app._alerts.registry.get("device_id_changed.radiator") is None


async def test_a_replaced_device_keeps_nothing_of_the_old_one_and_is_not_asked_again(running) -> None:
    app, client, config = running
    config.write_text(config.read_text().replace("id: heater", "id: radiator")
                      .replace("[heater]", "[radiator]"))
    await client.post("/api/config/reload")

    _raise_question_alert(app)

    r = await client.post("/api/config/id_changes/radiator", json={"answer": "new"})

    assert r.status_code == 200
    assert app._alerts.registry.get("device_id_changed.radiator") is None
    assert (_rows(app, "heater"), _rows(app, "radiator")) == (1, 0)
    await client.post("/api/config/reload")
    assert (await client.get("/api/config/id_changes")).json() == {"questions": []}


def test_active_alerts_follow_the_device_to_its_new_id() -> None:
    from datetime import UTC, datetime

    from nornwatt.core.alerts import Alert, AlertRegistry, Severity

    now = datetime(2026, 1, 1, tzinfo=UTC)

    def alert(kind: str, device_id: str) -> Alert:
        return Alert(key=f"{kind}.{device_id}", kind=kind, severity=Severity.INFO, title=kind, message="",
                     since=now, raised_at=now, last_seen=now, device_id=device_id,
                     link=f"/settings/devices?device={device_id}")

    registry = AlertRegistry()
    registry.restore([alert("vehicle_max_power", "old_car"), alert("device_unavailable", "old_car"),
                      alert("device_unavailable", "new_car"), alert("device_unavailable", "other")])
    registry.rename_device("old_car", "new_car")

    keys = {a.key for a in registry.active}
    assert keys == {"vehicle_max_power.new_car", "device_unavailable.new_car", "device_unavailable.other"}
    moved = registry.get("vehicle_max_power.new_car")
    assert moved.device_id == "new_car" and moved.link == "/settings/devices?device=new_car"
