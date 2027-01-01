-- Nornwatt 0.10.0, written by make_v0_10_0.py
PRAGMA user_version = 1;
CREATE TABLE alerts (
    key        TEXT NOT NULL,
    since      TEXT NOT NULL,
    kind       TEXT NOT NULL,
    device_id  TEXT,
    severity   TEXT NOT NULL,
    title      TEXT NOT NULL,
    message    TEXT NOT NULL,
    link       TEXT,
    raised_at  TEXT NOT NULL,
    last_seen  TEXT NOT NULL,
    cleared_at TEXT,
    pushed     TEXT,
    PRIMARY KEY (key, since)
);
CREATE TABLE calendar_reads (
    calendar     TEXT PRIMARY KEY,
    fingerprint  TEXT,
    last_ok      TEXT,
    last_error   TEXT,
    error_at     TEXT
);
CREATE TABLE charger_guest_mode (
    charger_id TEXT PRIMARY KEY,
    mode       TEXT NOT NULL       -- pv_only | instant
);
CREATE TABLE charger_next_vehicle (
    charger_id TEXT PRIMARY KEY,
    choice     TEXT NOT NULL       -- vehicle id or "guest"
);
INSERT INTO "charger_next_vehicle" VALUES('garage_charger','family_car');
CREATE TABLE control_execution (
    slot_start      TEXT NOT NULL,
    device_id       TEXT NOT NULL,
    seconds         REAL NOT NULL,
    mode            TEXT NOT NULL,
    planned_w       REAL,
    setpoint_w      REAL,
    measured_w      REAL,
    plan_created_at TEXT, observed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (slot_start, device_id)
);
CREATE TABLE day_type_calendar (
    calendar  TEXT NOT NULL,
    owner     TEXT NOT NULL,
    date      TEXT NOT NULL,
    rule      INTEGER NOT NULL,
    day_type  TEXT NOT NULL,
    title     TEXT NOT NULL,
    car       TEXT,
    start     TEXT,
    "end"     TEXT
);
CREATE TABLE day_type_cars (
    owner  TEXT NOT NULL,
    date   TEXT NOT NULL,
    car    TEXT NOT NULL,
    PRIMARY KEY (owner, date)
);
CREATE TABLE day_type_entries (
    owner     TEXT NOT NULL,
    date      TEXT NOT NULL,
    day_type  TEXT NOT NULL,
    PRIMARY KEY (owner, date)
);
INSERT INTO "day_type_entries" VALUES('car:family_car','2026-12-03','holiday');
CREATE TABLE ev_day_overrides (
    asset_id       TEXT NOT NULL,
    date           TEXT NOT NULL,
    skip           INTEGER NOT NULL DEFAULT 0,
    target_soc_pct REAL,
    target_by      TEXT,
    PRIMARY KEY (asset_id, date)
);
INSERT INTO "ev_day_overrides" VALUES('family_car','2026-12-02',1,NULL,NULL);
CREATE TABLE ev_day_type_targets (
    asset_id       TEXT NOT NULL,
    day_type       TEXT NOT NULL,
    mode           TEXT NOT NULL,
    target_soc_pct REAL,
    target_by      TEXT,
    PRIMARY KEY (asset_id, day_type)
);
CREATE TABLE ev_disabled (
    asset_id   TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
CREATE TABLE ev_force_charge (
    asset_id       TEXT PRIMARY KEY,
    target_soc_pct REAL NOT NULL,
    created_at     TEXT NOT NULL
);
CREATE TABLE ev_journeys (
    asset_id     TEXT NOT NULL,
    date         TEXT NOT NULL,
    distance_km  REAL,
    round_trip   INTEGER,
    departure    TEXT,
    PRIMARY KEY (asset_id, date)
);
CREATE TABLE ev_weekly_plan (
    asset_id       TEXT NOT NULL,
    weekday        INTEGER NOT NULL,
    enabled        INTEGER NOT NULL,
    target_soc_pct REAL NOT NULL,
    target_by      TEXT NOT NULL,
    PRIMARY KEY (asset_id, weekday)
);
INSERT INTO "ev_weekly_plan" VALUES('family_car',1,1,80.0,'07:00');
CREATE TABLE forecast_archive (
    origin    TEXT NOT NULL,
    hour      TEXT NOT NULL,
    price     REAL,
    solar_kwh REAL,
    load_kwh  REAL,
    price_low  REAL,
    price_high REAL,
    PRIMARY KEY (origin, hour)
) WITHOUT ROWID
;
CREATE TABLE history_1h (
    device_id  TEXT NOT NULL,
    timestamp  TEXT NOT NULL,
    pos_w      REAL,
    neg_w      REAL,
    soc_pct    REAL,
    samples    INTEGER NOT NULL, source TEXT,
    PRIMARY KEY (device_id, timestamp)
) WITHOUT ROWID;
CREATE TABLE history_5m (
    device_id  TEXT NOT NULL,
    timestamp  TEXT NOT NULL,
    pos_w      REAL,
    neg_w      REAL,
    soc_pct    REAL,
    samples    INTEGER NOT NULL,
    PRIMARY KEY (device_id, timestamp)
) WITHOUT ROWID;
INSERT INTO "history_5m" VALUES('heater','2026-12-01T10:00:00+00:00',500.0,0.0,NULL,1);
INSERT INTO "history_5m" VALUES('heater','2026-12-01T10:05:00+00:00',500.0,0.0,NULL,1);
INSERT INTO "history_5m" VALUES('heater','2026-12-01T10:10:00+00:00',500.0,0.0,NULL,1);
INSERT INTO "history_5m" VALUES('home_battery','2026-12-01T10:00:00+00:00',0.0,1200.0,60.0,1);
INSERT INTO "history_5m" VALUES('home_battery','2026-12-01T10:05:00+00:00',0.0,1200.0,59.0,1);
INSERT INTO "history_5m" VALUES('home_battery','2026-12-01T10:10:00+00:00',0.0,1200.0,58.0,1);
CREATE TABLE ledger_history (
    device_id           TEXT NOT NULL,
    timestamp           TEXT NOT NULL,
    cost_basis          REAL NOT NULL,
    stored_energy_kwh   REAL NOT NULL,
    PRIMARY KEY (device_id, timestamp)
);
INSERT INTO "ledger_history" VALUES('home_battery','2026-12-01T10:00:00+00:00',0.21,4.5);
CREATE TABLE ledger_state (
    device_id       TEXT PRIMARY KEY,
    cost_basis      REAL NOT NULL,
    stored_energy_kwh REAL NOT NULL,
    updated_at      TEXT NOT NULL
);
INSERT INTO "ledger_state" VALUES('home_battery',0.21,4.5,'2027-01-01T09:16:34.027378+00:00');
CREATE TABLE plan_snapshots (
    created_at TEXT PRIMARY KEY,
    day_ahead  INTEGER NOT NULL DEFAULT 0,
    plan       BLOB NOT NULL
, inputs BLOB);
CREATE TABLE planned_savings (
    day        TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    planned    REAL NOT NULL,
    components TEXT
);
CREATE TABLE power_charge_state (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    updated_at TEXT NOT NULL,
    state      TEXT NOT NULL
);
CREATE TABLE projected_savings_slots (
    slot_start        TEXT PRIMARY KEY,
    hours             REAL NOT NULL,
    real_cost         REAL NOT NULL,
    uncontrolled_cost REAL NOT NULL,
    real_bill         REAL NOT NULL,
    uncontrolled_bill REAL NOT NULL,
    ev_saving         REAL NOT NULL
, real_battery_kwh REAL, uncontrolled_battery_kwh REAL, real_ev_kwh REAL, uncontrolled_ev_kwh REAL, real_stored_kwh REAL, uncontrolled_stored_kwh REAL, import_price REAL, stored_detail TEXT, components TEXT, detail TEXT, held TEXT);
CREATE TABLE projected_savings_state (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    updated_at TEXT NOT NULL,
    state      TEXT NOT NULL
);
CREATE TABLE savings_checkpoints (
    at    TEXT PRIMARY KEY,
    state TEXT NOT NULL
);
CREATE TABLE savings_profiles (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    key        TEXT,
    entity_id  TEXT NOT NULL,
    settings   TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE savings_slots (
    slot_start        TEXT PRIMARY KEY,
    hours             REAL NOT NULL,
    real_cost         REAL NOT NULL,
    uncontrolled_cost REAL NOT NULL,
    real_bill         REAL NOT NULL,
    uncontrolled_bill REAL NOT NULL,
    ev_saving         REAL NOT NULL
, real_battery_kwh REAL, uncontrolled_battery_kwh REAL, real_ev_kwh REAL, uncontrolled_ev_kwh REAL, real_stored_kwh REAL, uncontrolled_stored_kwh REAL, import_price REAL, stored_detail TEXT, components TEXT, detail TEXT, held TEXT);
INSERT INTO "savings_slots" VALUES('2026-12-01T10:00:00+00:00',0.25,0.1,0.2,0.1,0.2,0.0,0.0,0.0,0.0,0.0,4.5,4.0,0.3,'{"real": {"home_battery": 4.5}, "uncontrolled": {"home_battery": 4.0}}','{"batteries": {"home_battery": 0.1}}','{"home_battery": {"mode": "discharge"}}','{"batteries": {"kwh": 0.5}}');
CREATE TABLE savings_state (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    updated_at TEXT NOT NULL,
    state      TEXT NOT NULL
);
INSERT INTO "savings_state" VALUES(1,'2027-01-01T09:16:34+00:00','{"batteries": {"home_battery": {"stored": 4.5}}, "evs": {"family_car": {}}}');
CREATE TABLE self_tests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    state       TEXT NOT NULL
);
CREATE TABLE site_values (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL            -- JSON
);
CREATE TABLE vehicle_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    charger_id  TEXT NOT NULL,
    vehicle_id  TEXT,              -- NULL = guest
    plugged_at  TEXT NOT NULL,     -- UTC ISO-8601, start of the plug-in
    started_at  TEXT NOT NULL,     -- UTC ISO-8601, start of this assignment
    ended_at    TEXT,              -- NULL while open
    source      TEXT NOT NULL      -- default | manual
);
INSERT INTO "vehicle_sessions" VALUES(1,'garage_charger','family_car','2026-12-01T10:00:00+00:00','2026-12-01T10:00:00+00:00',NULL,'default');
CREATE INDEX day_type_calendar_cal_date ON day_type_calendar (calendar, date);
CREATE INDEX idx_forecast_archive_hour ON forecast_archive (hour);
CREATE INDEX idx_ledger_history_device_ts
    ON ledger_history (device_id, timestamp)
;
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('vehicle_sessions',1);
