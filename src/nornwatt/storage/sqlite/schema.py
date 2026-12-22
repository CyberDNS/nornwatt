"""The tables of the database: every CREATE statement, added columns and the schema version."""

from __future__ import annotations

_HISTORY_COLUMNS = """
    device_id  TEXT NOT NULL,
    timestamp  TEXT NOT NULL,
    pos_w      REAL,
    neg_w      REAL,
    soc_pct    REAL,
    samples    INTEGER NOT NULL,
    PRIMARY KEY (device_id, timestamp)
"""
_CREATE_HISTORY_TABLES = tuple(
    f"CREATE TABLE IF NOT EXISTS {table} ({_HISTORY_COLUMNS}) WITHOUT ROWID"
    for table in ("history_5m", "history_1h")
)

_CREATE_LEDGER_TABLE = """
CREATE TABLE IF NOT EXISTS ledger_state (
    device_id       TEXT PRIMARY KEY,
    cost_basis      REAL NOT NULL,
    stored_energy_kwh REAL NOT NULL,
    updated_at      TEXT NOT NULL
)
"""

_CREATE_LEDGER_HISTORY_TABLE = """
CREATE TABLE IF NOT EXISTS ledger_history (
    device_id           TEXT NOT NULL,
    timestamp           TEXT NOT NULL,
    cost_basis          REAL NOT NULL,
    stored_energy_kwh   REAL NOT NULL,
    PRIMARY KEY (device_id, timestamp)
)
"""

_CREATE_LEDGER_HISTORY_INDEX = """
CREATE INDEX IF NOT EXISTS idx_ledger_history_device_ts
    ON ledger_history (device_id, timestamp)
"""

# PRAGMA user_version once the history tables hold only UTC timestamps
# (see _migrate_utc_timestamps).  Older versions stored the offset the source
# delivered, e.g. Tibber's local "+01:00".
_SCHEMA_VERSION_UTC_TIMESTAMPS = 1

# The database schema version this build writes (``PRAGMA user_version``).
#
# Rule: schema changes are additive (``CREATE TABLE IF NOT EXISTS``,
# ``ADD COLUMN``), so an older Nornwatt still reads a database a newer one has
# used.  Bump SCHEMA_VERSION (and add the migration to MIGRATIONS) whenever that stops
# being true: a table or column dropped or renamed, or a stored value that
# changes its meaning or unit.  An import (nornwatt.backup) refuses a database
# whose version is above this build's, and older versions then say which
# release the data needs.
SCHEMA_VERSION = _SCHEMA_VERSION_UTC_TIMESTAMPS
_UTC_TIMESTAMP_TABLES = ("measurements", "ledger_history")

# PRAGMA auto_vacuum value for INCREMENTAL mode.
_AUTO_VACUUM_INCREMENTAL = 2

_CREATE_EV_WEEKLY_PLAN_TABLE = """
CREATE TABLE IF NOT EXISTS ev_weekly_plan (
    asset_id       TEXT NOT NULL,
    weekday        INTEGER NOT NULL,
    enabled        INTEGER NOT NULL,
    target_soc_pct REAL NOT NULL,
    target_by      TEXT NOT NULL,
    PRIMARY KEY (asset_id, weekday)
)
"""

_CREATE_EV_DAY_OVERRIDES_TABLE = """
CREATE TABLE IF NOT EXISTS ev_day_overrides (
    asset_id       TEXT NOT NULL,
    date           TEXT NOT NULL,
    skip           INTEGER NOT NULL DEFAULT 0,
    target_soc_pct REAL,
    target_by      TEXT,
    PRIMARY KEY (asset_id, date)
)
"""

# Day types entered by hand (``core/ev/day_types``): owner is ``person:<id>``,
# ``household`` or ``car:<id>``.  Never purged: past entries label history.
_CREATE_DAY_TYPE_ENTRIES_TABLE = """
CREATE TABLE IF NOT EXISTS day_type_entries (
    owner     TEXT NOT NULL,
    date      TEXT NOT NULL,
    day_type  TEXT NOT NULL,
    PRIMARY KEY (owner, date)
)
"""

# Day types from Home Assistant calendars (``core/ev/calendar_source``): one row
# per matched event, rule and date, only what the day type needs (never the
# description, location or attendees).  Each successful read of a calendar
# replaces its rows of the window it read; past rows label history.
_CREATE_DAY_TYPE_CALENDAR_TABLE = """
CREATE TABLE IF NOT EXISTS day_type_calendar (
    calendar  TEXT NOT NULL,
    owner     TEXT NOT NULL,
    date      TEXT NOT NULL,
    rule      INTEGER NOT NULL,
    day_type  TEXT NOT NULL,
    title     TEXT NOT NULL,
    car       TEXT,
    start     TEXT,
    "end"     TEXT
)
"""
_CREATE_DAY_TYPE_CALENDAR_INDEX = (
    "CREATE INDEX IF NOT EXISTS day_type_calendar_cal_date ON day_type_calendar (calendar, date)"
)

# The car the user picked for one owner's day, over the calendar's.
_CREATE_DAY_TYPE_CARS_TABLE = """
CREATE TABLE IF NOT EXISTS day_type_cars (
    owner  TEXT NOT NULL,
    date   TEXT NOT NULL,
    car    TEXT NOT NULL,
    PRIMARY KEY (owner, date)
)
"""

# Per selected calendar: what its rows were made with (a change asks for a
# full read) and how its last read went.
_CREATE_CALENDAR_READS_TABLE = """
CREATE TABLE IF NOT EXISTS calendar_reads (
    calendar     TEXT PRIMARY KEY,
    fingerprint  TEXT,
    last_ok      TEXT,
    last_error   TEXT,
    error_at     TEXT
)
"""

# A car's charge-target template per day type (``core/ev/day_types.DayTypeTarget``).
_CREATE_EV_DAY_TYPE_TARGETS_TABLE = """
CREATE TABLE IF NOT EXISTS ev_day_type_targets (
    asset_id       TEXT NOT NULL,
    day_type       TEXT NOT NULL,
    mode           TEXT NOT NULL,
    target_soc_pct REAL,
    target_by      TEXT,
    PRIMARY KEY (asset_id, day_type)
)
"""

# What the user entered for a car's journey, by its departure date
# (``core/ev/journeys.JourneyEntry``).
_CREATE_EV_JOURNEYS_TABLE = """
CREATE TABLE IF NOT EXISTS ev_journeys (
    asset_id     TEXT NOT NULL,
    date         TEXT NOT NULL,
    distance_km  REAL,
    round_trip   INTEGER,
    departure    TEXT,
    PRIMARY KEY (asset_id, date)
)
"""

_CREATE_EV_FORCE_CHARGE_TABLE = """
CREATE TABLE IF NOT EXISTS ev_force_charge (
    asset_id       TEXT PRIMARY KEY,
    target_soc_pct REAL NOT NULL,
    created_at     TEXT NOT NULL
)
"""

# Savings accounting (core/savings/): real house vs. simulated uncontrolled
# house, one row per accounting slot (96 a day), kept for SAVINGS_KEEP_DAYS.
_CREATE_SAVINGS_SLOTS_TABLE = """
CREATE TABLE IF NOT EXISTS {table} (
    slot_start        TEXT PRIMARY KEY,
    hours             REAL NOT NULL,
    real_cost         REAL NOT NULL,
    uncontrolled_cost REAL NOT NULL,
    real_bill         REAL NOT NULL,
    uncontrolled_bill REAL NOT NULL,
    ev_saving         REAL NOT NULL
)
"""

# Per-slot detail added later (created on older DBs by start()): what the
# batteries and cars did in both houses, for the short-range charts.
_SAVINGS_SLOTS_ADDED_COLUMNS = {
    "real_battery_kwh": "REAL",
    "uncontrolled_battery_kwh": "REAL",
    "real_ev_kwh": "REAL",
    "uncontrolled_ev_kwh": "REAL",
    "real_stored_kwh": "REAL",
    "uncontrolled_stored_kwh": "REAL",
    "import_price": "REAL",
    "stored_detail": "TEXT",
    # Saving per component ({"batteries": €, "<car>": €, "<device>": €}) and
    # per-car / per-device detail ({"evs": {...}, "devices": {...}}, and
    # "forced": kWh a battery charged on its own, when it did; "mirrored": kWh
    # a battery moved under a device self-test).
    "components": "TEXT",
    "detail": "TEXT",
    # What the real house holds beyond the uncontrolled one at the slot's end,
    # per group, and what the plan of that time expected of it
    # (``SavingsTracker.held``); ``{}`` when nothing is held.  NULL for slots
    # recorded before.
    "held": "TEXT",
}

# The savings accounting's full state at regular points in time (each local
# midnight, core/savings/bridge.CHECKPOINT_KEEP): a recompute of recorded
# slots goes on from the state the accounting had at its window start.
_CREATE_SAVINGS_CHECKPOINTS_TABLE = """
CREATE TABLE IF NOT EXISTS {table} (
    at    TEXT PRIMARY KEY,
    state TEXT NOT NULL
)
"""

_CREATE_SAVINGS_STATE_TABLE = """
CREATE TABLE IF NOT EXISTS {table} (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    updated_at TEXT NOT NULL,
    state      TEXT NOT NULL
)
"""

# Power charges (core/power_charge.py): the meter of the running 15-minute
# interval and the month's peak (single row, JSON).
_CREATE_POWER_CHARGE_STATE_TABLE = """
CREATE TABLE IF NOT EXISTS power_charge_state (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    updated_at TEXT NOT NULL,
    state      TEXT NOT NULL
)
"""

# Plan fidelity diagnostics, purged with the history (see purge_before).
# Every published plan, zlib-compressed JSON (~6-15 kB); day_ahead = 1 marks the
# plan that froze a day's savings prediction.  ``inputs`` (added for #68): the
# optimizer inputs it was made from, compressed (~7 kB), see replay/inputs.py.
_CREATE_PLAN_SNAPSHOTS_TABLE = """
CREATE TABLE IF NOT EXISTS plan_snapshots (
    created_at TEXT PRIMARY KEY,
    day_ahead  INTEGER NOT NULL DEFAULT 0,
    plan       BLOB NOT NULL
)
"""

# What the day-ahead plan expected a day to save (the planned saving of that
# day, frozen when the day began), to hold against what the day realised.
_CREATE_PLANNED_SAVINGS_TABLE = """
CREATE TABLE IF NOT EXISTS {table} (
    day        TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    planned    REAL NOT NULL,
    components TEXT
)
"""

# What the planner expected (core/forecast_archive.py): per local day of
# origin and hour (UTC) the import price, solar and uncontrolled consumption
# the plan in force at the start of the day used.  Kept
# FORECAST_ARCHIVE_KEEP_DAYS, far longer than the plan snapshots.
_CREATE_FORECAST_ARCHIVE_TABLE = """
CREATE TABLE IF NOT EXISTS forecast_archive (
    origin    TEXT NOT NULL,
    hour      TEXT NOT NULL,
    price     REAL,
    solar_kwh REAL,
    load_kwh  REAL,
    price_low  REAL,
    price_high REAL,
    PRIMARY KEY (origin, hour)
) WITHOUT ROWID
"""
_CREATE_FORECAST_ARCHIVE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_forecast_archive_hour ON forecast_archive (hour)"
)

# What the control loop did with the plan: one row per slot and device
# (see core/execution_log.py).
_CREATE_CONTROL_EXECUTION_TABLE = """
CREATE TABLE IF NOT EXISTS control_execution (
    slot_start      TEXT NOT NULL,
    device_id       TEXT NOT NULL,
    seconds         REAL NOT NULL,
    mode            TEXT NOT NULL,
    planned_w       REAL,
    setpoint_w      REAL,
    measured_w      REAL,
    plan_created_at TEXT,
    PRIMARY KEY (slot_start, device_id)
)
"""

# Added later (created on older DBs by start()): 1 = observe mode, the
# setpoint was only computed ("would send"), not sent.
_CONTROL_EXECUTION_ADDED_COLUMNS = {"observed": "INTEGER NOT NULL DEFAULT 0"}

# Projected savings (core/savings/projection.py): the same slots for the house in
# which the devices in observe mode follow the control loop.
_PROJECTED = "projected_savings_slots"

# Comparison profiles (core/savings/profiles.py): one row per profile.  Each
# profile has its own slots, state, checkpoints and planned savings, in tables
# of the same shape named after it (``_profile_table``); user profile 1 keeps
# the tables of before profiles, so its history and an older Nornwatt reading
# it are untouched.
_CREATE_SAVINGS_PROFILES_TABLE = """
CREATE TABLE IF NOT EXISTS savings_profiles (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    key        TEXT,
    entity_id  TEXT NOT NULL,
    settings   TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""
_PROFILE_TABLES = ("savings_slots", "savings_state", "savings_checkpoints", "planned_savings")

# Alerts (core/alerts.py): one row per occurrence, keyed by the alert and
# when its problem was first seen.  cleared_at NULL = still active.
_CREATE_ALERTS_TABLE = """
CREATE TABLE IF NOT EXISTS alerts (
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
)
"""

_CREATE_EV_DISABLED_TABLE = """
CREATE TABLE IF NOT EXISTS ev_disabled (
    asset_id   TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
)
"""

_CREATE_VEHICLE_SESSIONS_TABLE = """
CREATE TABLE IF NOT EXISTS vehicle_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    charger_id  TEXT NOT NULL,
    vehicle_id  TEXT,              -- NULL = guest
    plugged_at  TEXT NOT NULL,     -- UTC ISO-8601, start of the plug-in
    started_at  TEXT NOT NULL,     -- UTC ISO-8601, start of this assignment
    ended_at    TEXT,              -- NULL while open
    source      TEXT NOT NULL      -- default | manual
)
"""

_CREATE_CHARGER_NEXT_VEHICLE_TABLE = """
CREATE TABLE IF NOT EXISTS charger_next_vehicle (
    charger_id TEXT PRIMARY KEY,
    choice     TEXT NOT NULL       -- vehicle id or "guest"
)
"""

_CREATE_CHARGER_GUEST_MODE_TABLE = """
CREATE TABLE IF NOT EXISTS charger_guest_mode (
    charger_id TEXT PRIMARY KEY,
    mode       TEXT NOT NULL       -- pv_only | instant
)
"""

# Device self-tests (core/self_test.py): one row per test, the state as
# JSON.  finished_at NULL = running (or interrupted by a restart).
_CREATE_SELF_TESTS_TABLE = """
CREATE TABLE IF NOT EXISTS self_tests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    state       TEXT NOT NULL
)
"""

# Values about the installation kept between starts (storage/sqlite/site.py),
# e.g. what Home Assistant reported last for the home.
_CREATE_SITE_VALUES_TABLE = """
CREATE TABLE IF NOT EXISTS site_values (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL            -- JSON
)
"""


# ── What start() ensures, in this order ──────────────────────────────────────
# Every step is safe to repeat: ("create", sql) is CREATE … IF NOT EXISTS,
# ("columns", table, {column: declaration}) adds the columns a table still
# lacks, ("drop", table) removes a table nothing reads any more.  The tables
# of the comparison profiles are created between the two lists (one set per
# profile, ``backend._create_profile_tables``).
TABLES_BEFORE_PROFILES: tuple[tuple, ...] = (
    *(("create", ddl) for ddl in _CREATE_HISTORY_TABLES),
    ("columns", "history_1h", {"source": "TEXT"}),
    ("create", _CREATE_LEDGER_TABLE),
    ("create", _CREATE_LEDGER_HISTORY_TABLE),
    ("create", _CREATE_EV_WEEKLY_PLAN_TABLE),
    ("create", _CREATE_EV_DAY_OVERRIDES_TABLE),
    ("create", _CREATE_EV_FORCE_CHARGE_TABLE),
    ("create", _CREATE_DAY_TYPE_ENTRIES_TABLE),
    ("create", _CREATE_EV_DAY_TYPE_TARGETS_TABLE),
    ("create", _CREATE_DAY_TYPE_CALENDAR_TABLE),
    ("columns", "day_type_calendar", {'"end"': "TEXT"}),
    ("create", _CREATE_EV_JOURNEYS_TABLE),
    ("create", _CREATE_DAY_TYPE_CALENDAR_INDEX),
    ("create", _CREATE_DAY_TYPE_CARS_TABLE),
    ("create", _CREATE_CALENDAR_READS_TABLE),
    ("create", _CREATE_EV_DISABLED_TABLE),
    ("create", _CREATE_VEHICLE_SESSIONS_TABLE),
    ("create", _CREATE_CHARGER_NEXT_VEHICLE_TABLE),
    ("create", _CREATE_CHARGER_GUEST_MODE_TABLE),
    ("create", _CREATE_SELF_TESTS_TABLE),
    ("create", _CREATE_SITE_VALUES_TABLE),
    # The accounting before #82; its rows were only kept for debugging.
    ("drop", "savings_actual"),
    ("drop", "savings_predicted"),
    ("create", _CREATE_SAVINGS_STATE_TABLE.format(table="projected_savings_state")),
    ("create", _CREATE_POWER_CHARGE_STATE_TABLE),
    ("create", _CREATE_SAVINGS_SLOTS_TABLE.format(table=_PROJECTED)),
    ("columns", _PROJECTED, _SAVINGS_SLOTS_ADDED_COLUMNS),
    ("create", _CREATE_SAVINGS_PROFILES_TABLE),
)

TABLES_AFTER_PROFILES: tuple[tuple, ...] = (
    ("create", _CREATE_PLAN_SNAPSHOTS_TABLE),
    # The optimizer's inputs of the plan (replay/inputs.py, #68).
    ("columns", "plan_snapshots", {"inputs": "BLOB"}),
    ("create", _CREATE_FORECAST_ARCHIVE_TABLE),
    ("create", _CREATE_FORECAST_ARCHIVE_INDEX),
    ("create", _CREATE_CONTROL_EXECUTION_TABLE),
    ("columns", "control_execution", _CONTROL_EXECUTION_ADDED_COLUMNS),
    ("create", _CREATE_ALERTS_TABLE),
    # Superseded by ev_weekly_plan + ev_day_overrides
    ("drop", "ev_targets"),
    ("create", _CREATE_LEDGER_HISTORY_INDEX),
)

# ── Migrations: changes that are not additive ────────────────────────────────
# ``(version, method of the backend)``, applied in order to a database whose
# ``PRAGMA user_version`` is below the version; the last one is SCHEMA_VERSION.
MIGRATIONS: tuple[tuple[int, str], ...] = (
    (_SCHEMA_VERSION_UTC_TIMESTAMPS, "_migrate_utc_timestamps"),
)
assert MIGRATIONS[-1][0] == SCHEMA_VERSION
