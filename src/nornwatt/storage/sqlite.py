"""SqliteStorageBackend — persists time-series device measurements.

Uses ``aiosqlite`` for non-blocking I/O within the asyncio event loop.

Schema
------
Device history is kept in two compact tiers, both keyed on
``(device_id, timestamp)`` with the timestamp of the bucket's start:

``history_5m``
    One row per device and 5 minutes: mean power (split into its positive and
    negative part, so import and export do not cancel out), the last state of
    charge and the number of readings.  Kept ``HISTORY_5M_RETENTION``.
``history_1h``
    The same per hour, rolled up from the 5-minute rows.  Kept for good:
    24 rows per device and day.  Rows with ``source = 'imported'`` come from
    Home Assistant's long-term statistics (``core/history_import``): they
    never replace a measured hour, a measured hour replaces them, and they
    can be removed again (``delete_imported_history``).

Readings arrive every few seconds; ``write()`` only adds them to the open
bucket in memory and stores the bucket about once a minute.  Databases from
before the tiers hold a ``measurements`` table with every reading; it is
rolled up and removed in the background (``migrate_raw_measurements``).

Timestamps
----------
Timestamps are stored as ISO-8601 text and compared as text (range queries,
ordering, purging).  That only orders by time if every value has the same
offset, so all timestamps are converted to UTC before they are written or
used as a query bound — whatever offset the source delivered.  Naive
datetimes are taken to be UTC.

Retention
---------
History tables are not self-limiting: the owner calls ``purge_before()``
and ``maintain_history()`` periodically.  ``enable_incremental_vacuum()`` converts the DB once so that
purged pages are actually returned to the filesystem.

Lifecycle
---------
Call ``start()`` before the first write/query and ``stop()`` on shutdown::

    storage = SqliteStorageBackend("data/history.db")
    await storage.start()
    # ... run the application ...
    await storage.stop()
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
import zlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from ..assets.ev import EvDayOverride, EvWeeklyTarget
from ..core.alerts import Alert, Severity
from ..core.day_types import CalendarMatch, DayTypeTarget
from ..core.execution_log import ExecutionSlot
from ..core.forecast_archive import ForecastHour
from ..core.journeys import JourneyEntry
from ..core.models import EnergyPlan, Measurement
from ..core.savings import SavingsSlot, SlotCorrection
from ..core.savings_profiles import FIRST_PROFILE

_log = logging.getLogger(__name__)

HISTORY_5M_RETENTION = timedelta(days=15)
"""How long 5-minute rows are kept (the battery efficiency learning looks
back 14 days); the hourly rows stay."""

_BUCKET = timedelta(minutes=5)
HISTORY_BUCKET = _BUCKET
"""Length of one row of the 5-minute history (``query_history``)."""
_FLUSH_INTERVAL_S = 60.0
"""How often the open bucket of a device is stored, so charts and a restart
lose at most this much."""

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

_UPSERT_HISTORY_5M = """
INSERT OR REPLACE INTO history_5m (device_id, timestamp, pos_w, neg_w, soc_pct, samples)
VALUES (?, ?, ?, ?, ?, ?)
"""

# Raw readings of one time window as 5-minute rows.  The single ``max()``
# makes SQLite take the bare ``soc_pct`` from the last reading of each bucket.
_ROLL_UP_RAW = """
INSERT OR IGNORE INTO history_5m (device_id, timestamp, pos_w, neg_w, soc_pct, samples)
SELECT device_id, bucket, pos_w, neg_w, soc_pct, samples FROM (
    SELECT device_id,
           substr(timestamp, 1, 14) || printf('%02d', CAST(substr(timestamp, 15, 2) AS INTEGER) / 5 * 5)
               || ':00+00:00' AS bucket,
           avg(max(power_w, 0)) AS pos_w,
           avg(max(-power_w, 0)) AS neg_w,
           soc_pct,
           count(power_w) AS samples,
           max(timestamp) AS last
    FROM measurements
    WHERE timestamp >= ? AND timestamp < ?
    GROUP BY device_id, bucket
)
"""

# 5-minute rows of whole hours as hourly rows, weighted by their readings.
_ROLL_UP_HOURS = """
INSERT OR REPLACE INTO history_1h (device_id, timestamp, pos_w, neg_w, soc_pct, samples)
SELECT device_id, hour, pos_w, neg_w, soc_pct, samples FROM (
    SELECT device_id,
           substr(timestamp, 1, 13) || ':00:00+00:00' AS hour,
           sum(pos_w * samples) / sum(CASE WHEN pos_w IS NOT NULL THEN samples END) AS pos_w,
           sum(neg_w * samples) / sum(CASE WHEN neg_w IS NOT NULL THEN samples END) AS neg_w,
           soc_pct,
           sum(samples) AS samples,
           max(timestamp) AS last
    FROM history_5m
    WHERE timestamp >= ? AND timestamp < ?
    GROUP BY device_id, hour
)
"""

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

_INSERT_LEDGER_HISTORY = """
INSERT OR IGNORE INTO ledger_history (device_id, timestamp, cost_basis, stored_energy_kwh)
VALUES (?, ?, ?, ?)
"""

_QUERY_LEDGER_HISTORY = """
SELECT timestamp, cost_basis, stored_energy_kwh
FROM ledger_history
WHERE device_id = ? AND timestamp BETWEEN ? AND ?
ORDER BY timestamp
"""

# Redundant with the measurements primary key (same columns) — it only
# doubled the index size on disk.  Dropped by drop_redundant_index(), after
# the purge has shrunk it (dropping a multi-GB index is slow).
_DROP_REDUNDANT_INDEX = "DROP INDEX IF EXISTS idx_device_timestamp"

# Batched deletes: each batch is its own short transaction so other writes
# interleave and an interrupted purge keeps the progress it made.  Rows are
# inserted chronologically, so the oldest ones come first in rowid order and
# the LIMIT scan stops early.
_PURGE_BATCH_SQL = {
    table: f"""
DELETE FROM {table} WHERE rowid IN (
    SELECT rowid FROM {table} WHERE timestamp < ? LIMIT ?
)
"""
    for table in ("measurements", "ledger_history")
}
# "measurements" only exists in databases from before the history tiers.

_PURGE_BATCH_SIZE = 10_000

# PRAGMA user_version once the history tables hold only UTC timestamps
# (see _migrate_utc_timestamps).  Older versions stored the offset the source
# delivered, e.g. Tibber's local "+01:00".
_SCHEMA_VERSION_UTC_TIMESTAMPS = 1

# The database schema version this build writes (``PRAGMA user_version``).
#
# Rule: schema changes are additive (``CREATE TABLE IF NOT EXISTS``,
# ``ADD COLUMN``), so an older Nornwatt still reads a database a newer one has
# used.  Bump SCHEMA_VERSION (and migrate in ``start()``) whenever that stops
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

_UPSERT_EV_WEEKLY_ROW = """
INSERT INTO ev_weekly_plan (asset_id, weekday, enabled, target_soc_pct, target_by)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(asset_id, weekday) DO UPDATE SET
    enabled        = excluded.enabled,
    target_soc_pct = excluded.target_soc_pct,
    target_by      = excluded.target_by
"""

_LOAD_ALL_EV_WEEKLY = "SELECT asset_id, weekday, enabled, target_soc_pct, target_by FROM ev_weekly_plan"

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

_UPSERT_EV_DAY_OVERRIDE = """
INSERT INTO ev_day_overrides (asset_id, date, skip, target_soc_pct, target_by)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(asset_id, date) DO UPDATE SET
    skip           = excluded.skip,
    target_soc_pct = excluded.target_soc_pct,
    target_by      = excluded.target_by
"""

_DELETE_EV_DAY_OVERRIDE = "DELETE FROM ev_day_overrides WHERE asset_id = ? AND date = ?"

_PURGE_EV_DAY_OVERRIDES = "DELETE FROM ev_day_overrides WHERE asset_id = ? AND date < ?"

_LOAD_ALL_EV_DAY_OVERRIDES = "SELECT asset_id, date, skip, target_soc_pct, target_by FROM ev_day_overrides"

# Day types entered by hand (``core/day_types``): owner is ``person:<id>``,
# ``household`` or ``car:<id>``.  Never purged: past entries label history.
_CREATE_DAY_TYPE_ENTRIES_TABLE = """
CREATE TABLE IF NOT EXISTS day_type_entries (
    owner     TEXT NOT NULL,
    date      TEXT NOT NULL,
    day_type  TEXT NOT NULL,
    PRIMARY KEY (owner, date)
)
"""

_UPSERT_DAY_TYPE_ENTRY = """
INSERT INTO day_type_entries (owner, date, day_type) VALUES (?, ?, ?)
ON CONFLICT(owner, date) DO UPDATE SET day_type = excluded.day_type
"""

# Day types from Home Assistant calendars (``core/calendar_source``): one row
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

# A car's charge-target template per day type (``core/day_types.DayTypeTarget``).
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
# (``core/journeys.JourneyEntry``).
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

_UPSERT_EV_FORCE_CHARGE = """
INSERT INTO ev_force_charge (asset_id, target_soc_pct, created_at)
VALUES (?, ?, ?)
ON CONFLICT(asset_id) DO UPDATE SET
    target_soc_pct = excluded.target_soc_pct,
    created_at     = excluded.created_at
"""

_DELETE_EV_FORCE_CHARGE = "DELETE FROM ev_force_charge WHERE asset_id = ?"

_LOAD_ALL_EV_FORCE_CHARGE = "SELECT asset_id, target_soc_pct FROM ev_force_charge"

# Savings accounting (core/savings.py): real house vs. simulated uncontrolled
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

SAVINGS_KEEP_DAYS = 400
"""Savings slots are kept this long (the dashboard's longest range is 1 y)."""

# The savings accounting's full state at regular points in time (each local
# midnight, core/savings_bridge.CHECKPOINT_KEEP): a recompute of recorded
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

# Projected savings (core/projection.py): the same slots for the house in
# which the devices in observe mode follow the control loop.
_PROJECTED = "projected_savings_slots"

# Comparison profiles (core/savings_profiles.py): one row per profile.  Each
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

_ALERT_COLUMNS = ("key, since, kind, device_id, severity, title, message, link, raised_at,"
                  " last_seen, cleared_at, pushed")

_PURGE_DIAGNOSTICS_SQL = (
    "DELETE FROM plan_snapshots WHERE created_at < ?",
    "DELETE FROM control_execution WHERE slot_start < ?",
    "DELETE FROM alerts WHERE cleared_at IS NOT NULL AND cleared_at < ?",
)

_CREATE_EV_DISABLED_TABLE = """
CREATE TABLE IF NOT EXISTS ev_disabled (
    asset_id   TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
)
"""

_UPSERT_EV_DISABLED = """
INSERT INTO ev_disabled (asset_id, created_at) VALUES (?, ?)
ON CONFLICT(asset_id) DO NOTHING
"""

_DELETE_EV_DISABLED = "DELETE FROM ev_disabled WHERE asset_id = ?"

_LOAD_ALL_EV_DISABLED = "SELECT asset_id FROM ev_disabled"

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

SELF_TESTS_KEEP = 5
"""Finished self-tests kept per device."""

# Tables whose rows belong to a vehicle (keyed by its former asset id).
_EV_ID_TABLES = ("ev_weekly_plan", "ev_day_overrides", "ev_force_charge", "ev_disabled",
                 "ev_day_type_targets", "ev_journeys")

_UPSERT_LEDGER = """
INSERT INTO ledger_state (device_id, cost_basis, stored_energy_kwh, updated_at)
VALUES (?, ?, ?, ?)
ON CONFLICT(device_id) DO UPDATE SET
    cost_basis        = excluded.cost_basis,
    stored_energy_kwh = excluded.stored_energy_kwh,
    updated_at        = excluded.updated_at
"""

_LOAD_LEDGER = """
SELECT cost_basis, stored_energy_kwh FROM ledger_state WHERE device_id = ?
"""


@dataclass(frozen=True)
class HistoryRow:
    """One bucket of a device's history (5 minutes or an hour)."""

    timestamp: datetime  # start of the bucket, UTC
    pos_w: float | None  # mean of the positive part of the power
    neg_w: float | None  # mean of the negative part, as a positive number
    soc_pct: float | None  # last reading in the bucket
    imported: bool = False  # from Home Assistant's statistics, not measured

    @property
    def power_w(self) -> float | None:
        """Mean power over the bucket."""
        if self.pos_w is None and self.neg_w is None:
            return None
        return (self.pos_w or 0.0) - (self.neg_w or 0.0)


@dataclass
class _Bucket:
    """The readings of one device in the 5 minutes from ``start``."""

    start: datetime
    stored_at: float  # time.monotonic() of the last store
    pos_sum: float = 0.0
    neg_sum: float = 0.0
    samples: int = 0  # readings with a power value
    soc: float | None = None
    dirty: bool = False

    def add(self, power_w: float | None, soc_pct: float | None) -> None:
        if power_w is not None:
            self.pos_sum += max(power_w, 0.0)
            self.neg_sum += max(-power_w, 0.0)
            self.samples += 1
            self.dirty = True
        if soc_pct is not None:
            self.soc = soc_pct
            self.dirty = True


def _bucket_start(ts: datetime) -> datetime:
    return ts.replace(minute=ts.minute - ts.minute % 5, second=0, microsecond=0)


class SqliteStorageBackend:
    """SQLite-backed ``StorageBackend`` using ``aiosqlite``."""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)
        self._db: aiosqlite.Connection | None = None
        # Open 5-minute bucket per device (see write()).
        self._buckets: dict[str, _Bucket] = {}
        # Last reading's timestamp per device: a device that reports slowly
        # is polled many times with the same reading.
        self._last_seen: dict[str, datetime] = {}
        self._has_raw = False
        self._batching = False

    @staticmethod
    async def _open_db(path: Path) -> aiosqlite.Connection:
        """Create parent directory and open the SQLite database."""
        path.parent.mkdir(parents=True, exist_ok=True)
        return await aiosqlite.connect(path)

    async def start(self) -> None:
        """Open the database and ensure the schema is in place."""
        try:
            self._db = await self._open_db(self._db_path)
        except (sqlite3.OperationalError, OSError) as exc:
            # In HA: /data is always mounted and writable by the Supervisor.
            # If we can't open the DB there, it's a configuration issue, not a fallback scenario.
            _log.error(
                "Could not open SQLite DB at %s (%s: %s). "
                "In Home Assistant, ensure /data is mounted and writable. "
                "In local mode, check that the parent directory exists and is writable. "
                "To use a custom DB path, set NORNWATT_DB environment variable.",
                self._db_path,
                exc.__class__.__name__,
                exc,
            )
            raise

        for ddl in _CREATE_HISTORY_TABLES:
            await self._db.execute(ddl)
        await self._add_missing_columns("history_1h", {"source": "TEXT"})
        self._has_raw = await self._table_exists("measurements")
        await self._db.execute(_CREATE_LEDGER_TABLE)
        await self._db.execute(_CREATE_LEDGER_HISTORY_TABLE)
        await self._db.execute(_CREATE_EV_WEEKLY_PLAN_TABLE)
        await self._db.execute(_CREATE_EV_DAY_OVERRIDES_TABLE)
        await self._db.execute(_CREATE_EV_FORCE_CHARGE_TABLE)
        await self._db.execute(_CREATE_DAY_TYPE_ENTRIES_TABLE)
        await self._db.execute(_CREATE_EV_DAY_TYPE_TARGETS_TABLE)
        await self._db.execute(_CREATE_DAY_TYPE_CALENDAR_TABLE)
        await self._add_missing_columns("day_type_calendar", {'"end"': "TEXT"})
        await self._db.execute(_CREATE_EV_JOURNEYS_TABLE)
        await self._db.execute(_CREATE_DAY_TYPE_CALENDAR_INDEX)
        await self._db.execute(_CREATE_DAY_TYPE_CARS_TABLE)
        await self._db.execute(_CREATE_CALENDAR_READS_TABLE)
        await self._db.execute(_CREATE_EV_DISABLED_TABLE)
        await self._db.execute(_CREATE_VEHICLE_SESSIONS_TABLE)
        await self._db.execute(_CREATE_CHARGER_NEXT_VEHICLE_TABLE)
        await self._db.execute(_CREATE_CHARGER_GUEST_MODE_TABLE)
        await self._db.execute(_CREATE_SELF_TESTS_TABLE)
        # The accounting before #82; its rows were only kept for debugging.
        await self._db.execute("DROP TABLE IF EXISTS savings_actual")
        await self._db.execute("DROP TABLE IF EXISTS savings_predicted")
        await self._db.execute(_CREATE_SAVINGS_STATE_TABLE.format(table="projected_savings_state"))
        await self._db.execute(_CREATE_POWER_CHARGE_STATE_TABLE)
        await self._db.execute(_CREATE_SAVINGS_SLOTS_TABLE.format(table=_PROJECTED))
        await self._add_missing_columns(_PROJECTED, _SAVINGS_SLOTS_ADDED_COLUMNS)
        await self._db.execute(_CREATE_SAVINGS_PROFILES_TABLE)
        await self._create_profile_tables(FIRST_PROFILE)
        async with self._db.execute("SELECT id FROM savings_profiles") as cursor:
            for (profile_id,) in await cursor.fetchall():
                await self._create_profile_tables(int(profile_id))
        await self._db.execute(_CREATE_PLAN_SNAPSHOTS_TABLE)
        # The optimizer's inputs of the plan (replay/inputs.py, #68).
        await self._add_missing_columns("plan_snapshots", {"inputs": "BLOB"})
        await self._db.execute(_CREATE_FORECAST_ARCHIVE_TABLE)
        await self._db.execute(_CREATE_FORECAST_ARCHIVE_INDEX)
        await self._db.execute(_CREATE_CONTROL_EXECUTION_TABLE)
        await self._add_missing_columns("control_execution", _CONTROL_EXECUTION_ADDED_COLUMNS)
        await self._db.execute(_CREATE_ALERTS_TABLE)
        # Superseded by ev_weekly_plan + ev_day_overrides
        await self._db.execute("DROP TABLE IF EXISTS ev_targets")
        await self._db.execute(_CREATE_LEDGER_HISTORY_INDEX)
        await self._db.commit()
        await self._migrate_utc_timestamps()
        async with self._db.execute("PRAGMA user_version") as cursor:
            row = await cursor.fetchone()
        if row is None or int(row[0]) < SCHEMA_VERSION:
            await self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            await self._db.commit()

    async def _create_profile_tables(self, profile: int) -> None:
        """The savings tables of comparison profile *profile*."""
        assert self._db is not None
        slots = _profile_table("savings_slots", profile)
        await self._db.execute(_CREATE_SAVINGS_SLOTS_TABLE.format(table=slots))
        await self._add_missing_columns(slots, _SAVINGS_SLOTS_ADDED_COLUMNS)
        await self._db.execute(
            _CREATE_SAVINGS_STATE_TABLE.format(table=_profile_table("savings_state", profile)))
        await self._db.execute(_CREATE_SAVINGS_CHECKPOINTS_TABLE.format(
            table=_profile_table("savings_checkpoints", profile)))
        planned = _profile_table("planned_savings", profile)
        await self._db.execute(_CREATE_PLANNED_SAVINGS_TABLE.format(table=planned))
        # Per component (batteries, each car and device), JSON.
        await self._add_missing_columns(planned, {"components": "TEXT"})

    async def _commit(self) -> None:
        """Commit, unless within ``batch`` (which commits once at its end)."""
        assert self._db is not None
        if not self._batching:
            await self._db.commit()

    @contextlib.asynccontextmanager
    async def batch(self) -> AsyncIterator[None]:
        """Writes within are committed together at the end (one control
        tick's savings of every profile)."""
        assert self._db is not None
        outer, self._batching = self._batching, True
        try:
            yield
        finally:
            self._batching = outer
            if not outer:
                await self._db.commit()

    @property
    def db_path(self) -> Path:
        return self._db_path

    async def online_backup(self, dest: Path) -> None:
        """A consistent copy of the database in *dest* (SQLite online backup,
        from a connection of its own, in a thread), with the open 5-minute
        buckets stored first.  Writes go on meanwhile."""
        if self._db is not None:
            await self.flush()
        await asyncio.to_thread(online_backup, self._db_path, dest)

    async def _migrate_utc_timestamps(self) -> None:
        """Rewrite history timestamps stored with a non-UTC offset, once.

        Runs only while ``PRAGMA user_version`` is below
        ``_SCHEMA_VERSION_UTC_TIMESTAMPS``.  A row whose UTC instant already
        exists for the same device replaces that row (same instant, same
        device — they are duplicates).
        """
        assert self._db is not None
        async with self._db.execute("PRAGMA user_version") as cursor:
            row = await cursor.fetchone()
        if row is not None and int(row[0]) >= _SCHEMA_VERSION_UTC_TIMESTAMPS:
            return
        rewritten = 0
        for table in _UTC_TIMESTAMP_TABLES:
            if not await self._table_exists(table):
                continue
            async with self._db.execute(
                f"SELECT rowid, timestamp FROM {table} WHERE timestamp NOT LIKE '%+00:00'"
            ) as cursor:
                rows = await cursor.fetchall()
            updates = []
            for rowid, raw in rows:
                try:
                    ts = _utc_ts(datetime.fromisoformat(raw))
                except (TypeError, ValueError):
                    _log.warning("Unparseable timestamp %r in %s left as is", raw, table)
                    continue
                if ts != raw:
                    updates.append((ts, rowid))
            await self._db.executemany(
                f"UPDATE OR REPLACE {table} SET timestamp = ? WHERE rowid = ?", updates
            )
            rewritten += len(updates)
        await self._db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION_UTC_TIMESTAMPS}")
        await self._db.commit()
        if rewritten:
            _log.info("Converted %d history timestamps to UTC", rewritten)

    async def _add_missing_columns(self, table: str, columns: dict[str, str]) -> None:
        """``ALTER TABLE … ADD COLUMN`` for every column *table* still lacks."""
        assert self._db is not None
        async with self._db.execute(f"PRAGMA table_info({table})") as cursor:
            existing = {row[1] for row in await cursor.fetchall()}
        for name, decl in columns.items():
            if name.strip('"') not in existing:
                await self._db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    async def stop(self) -> None:
        """Store the open history buckets and close the database connection."""
        if self._db is not None:
            await self.flush()
            await self._db.close()
            self._db = None

    async def _table_exists(self, table: str) -> bool:
        assert self._db is not None
        async with self._db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ) as cursor:
            return await cursor.fetchone() is not None

    # ------------------------------------------------------------------
    # Device history: 5-minute and hourly tiers
    # ------------------------------------------------------------------

    async def write(self, measurement: Measurement) -> None:
        """Add a reading to its device's 5-minute bucket.

        The bucket is stored when the next one begins and about once a minute
        in between; ``flush()`` stores all open buckets now.  A reading with
        the timestamp of the previous one (a device polled faster than it
        reports) is counted once.
        """
        assert self._db is not None, "Call start() before write()"
        device_id = measurement.device_id
        ts = _as_utc(measurement.timestamp)
        if self._last_seen.get(device_id) == ts:
            return
        self._last_seen[device_id] = ts
        start = _bucket_start(ts)
        bucket = self._buckets.get(device_id)
        if bucket is None or bucket.start != start:
            if bucket is not None:
                await self._store_bucket(device_id, bucket)
            bucket = await self._load_bucket(device_id, start)
            self._buckets[device_id] = bucket
        bucket.add(measurement.power_w, measurement.soc_pct)
        if time.monotonic() - bucket.stored_at >= _FLUSH_INTERVAL_S:
            await self._store_bucket(device_id, bucket)

    async def _load_bucket(self, device_id: str, start: datetime) -> _Bucket:
        """The bucket as stored so far (after a restart, or for a late
        reading), else an empty one."""
        assert self._db is not None
        async with self._db.execute(
            "SELECT pos_w, neg_w, soc_pct, samples FROM history_5m WHERE device_id = ? AND timestamp = ?",
            (device_id, _utc_ts(start)),
        ) as cursor:
            row = await cursor.fetchone()
        bucket = _Bucket(start=start, stored_at=time.monotonic())
        if row is not None:
            pos, neg, soc, n = row
            bucket.samples = int(n or 0)
            bucket.pos_sum = (pos or 0.0) * bucket.samples
            bucket.neg_sum = (neg or 0.0) * bucket.samples
            bucket.soc = soc
        return bucket

    async def _store_bucket(self, device_id: str, bucket: _Bucket) -> None:
        assert self._db is not None
        bucket.stored_at = time.monotonic()
        if not bucket.dirty:
            return
        bucket.dirty = False
        n = bucket.samples
        await self._db.execute(
            _UPSERT_HISTORY_5M,
            (
                device_id, _utc_ts(bucket.start),
                bucket.pos_sum / n if n else None,
                bucket.neg_sum / n if n else None,
                bucket.soc, n,
            ),
        )
        await self._db.commit()

    async def flush(self, device_id: str | None = None) -> None:
        """Store the open bucket of *device_id* (default: of every device)."""
        for did, bucket in list(self._buckets.items()):
            if device_id is None or did == device_id:
                await self._store_bucket(did, bucket)

    async def query_history(
        self,
        device_id: str,
        start: datetime,
        end: datetime,
        *,
        hourly: bool = False,
    ) -> list[HistoryRow]:
        """The 5-minute (or hourly) rows of *device_id* that begin in ``[start, end]``.

        The open bucket is included.  The hourly tier ends with the last
        complete hour that ``maintain_history()`` has rolled up.
        """
        assert self._db is not None, "Call start() before query_history()"
        await self.flush(device_id)
        table = "history_1h" if hourly else "history_5m"
        source = "source = 'imported'" if hourly else "0"
        async with self._db.execute(
            f"SELECT timestamp, pos_w, neg_w, soc_pct, {source} FROM {table} "
            "WHERE device_id = ? AND timestamp BETWEEN ? AND ? ORDER BY timestamp",
            (device_id, _utc_ts(start), _utc_ts(end)),
        ) as cursor:
            rows = await cursor.fetchall()
        return [HistoryRow(datetime.fromisoformat(r[0]), r[1], r[2], r[3], bool(r[4])) for r in rows]

    async def query_learning_history(
        self,
        device_id: str,
        start: datetime,
        end: datetime,
    ) -> list[tuple[datetime, float | None, float | None, float, float | None, float | None]]:
        """Samples for learning in ``[start, end]``: the hourly rows (measured
        or imported) up to where the 5-minute rows begin, then the 5-minute
        rows.  Each sample is ``(bucket start, mean power_w, soc_pct,
        bucket seconds, pos_w, neg_w)``."""
        fine = await self.query_history(device_id, start, end)
        first_fine = fine[0].timestamp if fine else end
        hourly = [r for r in await self.query_history(device_id, start, end, hourly=True)
                  if r.timestamp + timedelta(hours=1) <= first_fine]
        return (
            [(r.timestamp, r.power_w, r.soc_pct, 3600.0, r.pos_w, r.neg_w) for r in hourly]
            + [(r.timestamp, r.power_w, r.soc_pct, 300.0, r.pos_w, r.neg_w) for r in fine]
        )

    async def import_history(self, device_id: str, rows: list[HistoryRow]) -> int:
        """Store hourly rows from another source (``source = 'imported'``).
        A measured hour is never replaced.  Returns the rows written."""
        assert self._db is not None
        before = self._db.total_changes
        await self._db.executemany(
            "INSERT OR IGNORE INTO history_1h "
            "(device_id, timestamp, pos_w, neg_w, soc_pct, samples, source) "
            "VALUES (?, ?, ?, ?, ?, 0, 'imported')",
            [(device_id, _utc_ts(r.timestamp), r.pos_w, r.neg_w, r.soc_pct) for r in rows],
        )
        await self._db.commit()
        return self._db.total_changes - before

    async def delete_imported_history(self, device_id: str) -> int:
        """Remove the imported hourly rows of *device_id*; returns how many."""
        assert self._db is not None
        cursor = await self._db.execute(
            "DELETE FROM history_1h WHERE device_id = ? AND source = 'imported'", (device_id,),
        )
        await self._db.commit()
        return cursor.rowcount

    async def imported_history_bounds(self, device_id: str) -> tuple[datetime | None, datetime | None, int]:
        """First and last imported hour of *device_id* and the number of rows."""
        assert self._db is not None
        async with self._db.execute(
            "SELECT min(timestamp), max(timestamp), count(*) FROM history_1h "
            "WHERE device_id = ? AND source = 'imported'", (device_id,),
        ) as cursor:
            first, last, n = await cursor.fetchone()
        return (
            datetime.fromisoformat(first) if first else None,
            datetime.fromisoformat(last) if last else None,
            int(n or 0),
        )

    async def query_power_soc(
        self,
        device_id: str,
        start: datetime,
        end: datetime,
    ) -> list[tuple[datetime, float | None, float | None]]:
        """``(bucket start, mean power_w, last soc_pct)`` per 5 minutes for
        *device_id* in ``[start, end]``."""
        rows = await self.query_history(device_id, start, end)
        return [(r.timestamp, r.power_w, r.soc_pct) for r in rows]

    async def history_bounds(self) -> dict[str, str | None]:
        """Start of the oldest row of each tier (ISO, UTC), for the API."""
        assert self._db is not None
        out: dict[str, str | None] = {}
        for key, table in (("five_minutes_from", "history_5m"), ("hourly_from", "history_1h")):
            async with self._db.execute(f"SELECT min(timestamp) FROM {table}") as cursor:
                row = await cursor.fetchone()
            out[key] = row[0] if row else None
        return out

    async def maintain_history(self, now: datetime | None = None) -> int:
        """Roll finished hours up into the hourly tier and drop expired
        5-minute rows.  Returns the number of 5-minute rows deleted."""
        assert self._db is not None, "Call start() before maintain_history()"
        now = _as_utc(now or datetime.now(UTC))
        await self.flush()
        this_hour = now.replace(minute=0, second=0, microsecond=0)
        # From the last hour already rolled up (again: late readings may have
        # completed it), or from the oldest 5-minute row.
        async with self._db.execute("SELECT max(timestamp) FROM history_1h") as cursor:
            last = (await cursor.fetchone())[0]
        if last is None:
            async with self._db.execute("SELECT min(timestamp) FROM history_5m") as cursor:
                last = (await cursor.fetchone())[0]
        if last is not None:
            first_hour = datetime.fromisoformat(last).replace(minute=0, second=0, microsecond=0)
            await self._db.execute(_ROLL_UP_HOURS, (_utc_ts(first_hour), _utc_ts(this_hour)))
            await self._db.commit()
        async with self._db.execute(
            "DELETE FROM history_5m WHERE timestamp < ?", (_utc_ts(this_hour - HISTORY_5M_RETENTION),)
        ) as cursor:
            deleted = max(cursor.rowcount, 0)
        await self._db.commit()
        return deleted

    async def migrate_raw_measurements(self, chunk: timedelta = timedelta(hours=6)) -> int:
        """Roll the ``measurements`` table of an older database up into the
        tiers and remove it.  Returns the number of raw rows processed.

        Works through the table oldest first in *chunk*-sized windows, each
        its own transaction: other writes interleave, and an interrupted run
        continues where it stopped.  Rows that are already in the tiers (the
        hours since the upgrade) are kept as they are.
        """
        assert self._db is not None, "Call start() before migrate_raw_measurements()"
        if not self._has_raw:
            return 0
        done = 0
        while True:
            async with self._db.execute("SELECT min(timestamp) FROM measurements") as cursor:
                first = (await cursor.fetchone())[0]
            if first is None:
                break
            try:
                start = datetime.fromisoformat(first).replace(minute=0, second=0, microsecond=0)
            except ValueError:
                _log.warning("Unparseable timestamp %r in measurements: row dropped", first)
                await self._db.execute("DELETE FROM measurements WHERE timestamp = ?", (first,))
                await self._db.commit()
                continue
            lo, hi = _utc_ts(start), _utc_ts(start + chunk)
            await self._db.execute(_ROLL_UP_RAW, (lo, hi))
            # ``first`` may sort below ``lo`` only by its sub-second part.
            async with self._db.execute("DELETE FROM measurements WHERE timestamp < ?", (hi,)) as cursor:
                done += max(cursor.rowcount, 0)
            await self._db.commit()
        await self._db.execute("DROP TABLE measurements")
        await self._db.commit()
        self._has_raw = False
        await self.maintain_history()
        async with self._db.execute("PRAGMA incremental_vacuum") as cursor:
            await cursor.fetchall()
        await self._db.commit()
        return done

    async def purge_before(
        self,
        cutoff: datetime,
        batch_size: int = _PURGE_BATCH_SIZE,
    ) -> int:
        """Delete ledger history, plan snapshots and the control execution
        log older than *cutoff* (and raw measurements, while an older
        database still has them).  The device history tiers have their own
        retention: see ``maintain_history()``.

        Deletes in committed batches of *batch_size* rows (see
        ``_PURGE_BATCH_SQL``).  Freed pages are returned to the filesystem via
        ``incremental_vacuum`` (a no-op until ``enable_incremental_vacuum()``
        has converted the DB).  Returns the number of rows deleted.
        """
        assert self._db is not None, "Call start() before purge_before()"
        ts = _utc_ts(cutoff)
        deleted = 0
        next_log = 1_000_000
        for table, sql in _PURGE_BATCH_SQL.items():
            if table == "measurements" and not self._has_raw:
                continue
            while True:
                async with self._db.execute(sql, (ts, batch_size)) as cursor:
                    n = max(cursor.rowcount, 0)
                await self._db.commit()
                deleted += n
                if deleted >= next_log:
                    _log.info("History purge: %d rows deleted so far", deleted)
                    next_log += 1_000_000
                if n < batch_size:
                    break
        # Small tables (≈100 rows a day each): one statement is enough.
        for sql in _PURGE_DIAGNOSTICS_SQL:
            async with self._db.execute(sql, (_utc_iso(cutoff),)) as cursor:
                deleted += max(cursor.rowcount, 0)
            await self._db.commit()
        # incremental_vacuum frees one page per step — the result rows must
        # be consumed or only the first page is released.
        async with self._db.execute("PRAGMA incremental_vacuum") as cursor:
            await cursor.fetchall()
        await self._db.commit()
        return deleted

    async def drop_redundant_index(self) -> None:
        """Drop the obsolete ``idx_device_timestamp`` index if present."""
        assert self._db is not None, "Call start() before drop_redundant_index()"
        await self._db.execute(_DROP_REDUNDANT_INDEX)
        await self._db.commit()

    async def enable_incremental_vacuum(self) -> bool:
        """Switch the DB to ``auto_vacuum=INCREMENTAL``, rebuilding it once.

        Changing ``auto_vacuum`` on an existing DB only takes effect after a
        full ``VACUUM``, which also shrinks the file to its live data.  Runs
        only when the mode is not already set, so the rebuild happens once.
        Returns True if the VACUUM was performed.
        """
        assert self._db is not None, "Call start() before enable_incremental_vacuum()"
        async with self._db.execute("PRAGMA auto_vacuum") as cursor:
            row = await cursor.fetchone()
        if row is not None and int(row[0]) == _AUTO_VACUUM_INCREMENTAL:
            return False
        await self._db.execute(f"PRAGMA auto_vacuum = {_AUTO_VACUUM_INCREMENTAL}")
        # The connection is shared with the polling writes: one may open an
        # implicit transaction between our commit and the VACUUM, which
        # SQLite rejects — commit and retry.
        for attempt in range(5):
            await self._db.commit()
            try:
                await self._db.execute("VACUUM")
                return True
            except sqlite3.OperationalError as exc:
                if "transaction" not in str(exc) or attempt == 4:
                    raise
        return True

    async def save_ledger_state(
        self,
        device_id: str,
        cost_basis: float,
        stored_energy_kwh: float,
    ) -> None:
        """Persist the current ledger state for *device_id* (upsert)."""
        assert self._db is not None, "Call start() before save_ledger_state()"
        now = datetime.now(timezone.utc).isoformat()
        await self._db.execute(
            _UPSERT_LEDGER,
            (device_id, cost_basis, stored_energy_kwh, now),
        )
        await self._db.commit()

    async def append_ledger_history(
        self,
        device_id: str,
        cost_basis: float,
        stored_energy_kwh: float,
        timestamp: datetime | None = None,
    ) -> None:
        """Append a ledger snapshot to the history table.

        Uses INSERT OR IGNORE so duplicate (device_id, timestamp) pairs are
        silently dropped — prevents flooding when the control tick fires more
        frequently than desired.
        """
        assert self._db is not None, "Call start() before append_ledger_history()"
        ts = _utc_ts(timestamp or datetime.now(timezone.utc))
        await self._db.execute(
            _INSERT_LEDGER_HISTORY,
            (device_id, ts, cost_basis, stored_energy_kwh),
        )
        await self._db.commit()

    async def query_ledger_history(
        self,
        device_id: str,
        start: datetime,
        end: datetime,
    ) -> list[dict]:
        """Return ledger history rows for *device_id* in ``[start, end]``."""
        assert self._db is not None, "Call start() before query_ledger_history()"
        async with self._db.execute(
            _QUERY_LEDGER_HISTORY,
            (device_id, _utc_ts(start), _utc_ts(end)),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            {
                "t": row[0],
                "cost_basis_eur_per_kwh": row[1],
                "stored_energy_kwh": row[2],
            }
            for row in rows
        ]

    async def load_ledger_state(
        self,
        device_id: str,
    ) -> tuple[float, float] | None:
        """Return ``(cost_basis, stored_energy_kwh)`` for *device_id*, or ``None``."""
        assert self._db is not None, "Call start() before load_ledger_state()"
        async with self._db.execute(_LOAD_LEDGER, (device_id,)) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return float(row[0]), float(row[1])

    # ------------------------------------------------------------------
    # EV charge plans (weekly plan + dated overrides + force charge)
    # ------------------------------------------------------------------

    async def set_ev_weekly_plan(
        self,
        asset_id: str,
        entries: "list[EvWeeklyTarget]",
    ) -> None:
        """Replace the full weekly plan for *asset_id* (7 rows max)."""
        assert self._db is not None, "Call start() before set_ev_weekly_plan()"
        await self._db.execute("DELETE FROM ev_weekly_plan WHERE asset_id = ?", (asset_id,))
        for e in entries:
            await self._db.execute(
                _UPSERT_EV_WEEKLY_ROW,
                (asset_id, e.weekday, int(e.enabled), e.target_soc_pct, e.target_by),
            )
        await self._db.commit()

    async def load_all_ev_weekly_plans(self) -> "dict[str, dict[int, EvWeeklyTarget]]":
        assert self._db is not None, "Call start() before load_all_ev_weekly_plans()"
        async with self._db.execute(_LOAD_ALL_EV_WEEKLY) as cursor:
            rows = await cursor.fetchall()
        result: dict[str, dict[int, EvWeeklyTarget]] = {}
        for asset_id, weekday, enabled, soc, hhmm in rows:
            result.setdefault(asset_id, {})[int(weekday)] = EvWeeklyTarget(
                weekday=int(weekday),
                enabled=bool(enabled),
                target_soc_pct=float(soc),
                target_by=str(hhmm),
            )
        return result

    async def set_ev_day_override(self, asset_id: str, override: "EvDayOverride") -> None:
        assert self._db is not None, "Call start() before set_ev_day_override()"
        await self._db.execute(
            _UPSERT_EV_DAY_OVERRIDE,
            (
                asset_id,
                override.date.isoformat(),
                int(override.skip),
                override.target_soc_pct,
                override.target_by,
            ),
        )
        await self._db.commit()

    async def clear_ev_day_override(self, asset_id: str, day: date) -> None:
        assert self._db is not None, "Call start() before clear_ev_day_override()"
        await self._db.execute(_DELETE_EV_DAY_OVERRIDE, (asset_id, day.isoformat()))
        await self._db.commit()

    async def purge_ev_day_overrides_before(self, asset_id: str, day: date) -> None:
        """Delete expired overrides (dates strictly before *day*, asset-local today)."""
        assert self._db is not None, "Call start() before purge_ev_day_overrides_before()"
        await self._db.execute(_PURGE_EV_DAY_OVERRIDES, (asset_id, day.isoformat()))
        await self._db.commit()

    async def load_all_ev_day_overrides(self) -> "dict[str, dict[date, EvDayOverride]]":
        assert self._db is not None, "Call start() before load_all_ev_day_overrides()"
        async with self._db.execute(_LOAD_ALL_EV_DAY_OVERRIDES) as cursor:
            rows = await cursor.fetchall()
        result: dict[str, dict[date, EvDayOverride]] = {}
        for asset_id, date_str, skip, soc, hhmm in rows:
            d = date.fromisoformat(date_str)
            result.setdefault(asset_id, {})[d] = EvDayOverride(
                date=d,
                skip=bool(skip),
                target_soc_pct=float(soc) if soc is not None else None,
                target_by=str(hhmm) if hhmm is not None else None,
            )
        return result

    # ------------------------------------------------------------------
    # Day types (``core/day_types``)
    # ------------------------------------------------------------------

    async def set_day_types(self, owner: str, days: dict[date, str | None]) -> None:
        """Set (a type) or remove (None) the day type of *owner* on each date."""
        assert self._db is not None, "Call start() before set_day_types()"
        for day, day_type in days.items():
            if day_type:
                await self._db.execute(_UPSERT_DAY_TYPE_ENTRY, (owner, day.isoformat(), day_type))
            else:
                await self._db.execute("DELETE FROM day_type_entries WHERE owner = ? AND date = ?",
                                       (owner, day.isoformat()))
        await self._db.commit()

    async def load_day_types(self) -> dict[str, dict[date, str]]:
        """Every entry: owner → date → day type."""
        assert self._db is not None, "Call start() before load_day_types()"
        async with self._db.execute("SELECT owner, date, day_type FROM day_type_entries") as cursor:
            rows = await cursor.fetchall()
        out: dict[str, dict[date, str]] = {}
        for owner, date_str, day_type in rows:
            out.setdefault(str(owner), {})[date.fromisoformat(date_str)] = str(day_type)
        return out

    async def replace_calendar_matches(
        self, calendar: str, matches: list[CalendarMatch],
        start: date | None = None, end: date | None = None,
    ) -> None:
        """Replace *calendar*'s matches from *start* to *end* (both included;
        None: unbounded) by *matches*."""
        assert self._db is not None, "Call start() before replace_calendar_matches()"
        sql, args = "DELETE FROM day_type_calendar WHERE calendar = ?", [calendar]
        if start is not None:
            sql += " AND date >= ?"
            args.append(start.isoformat())
        if end is not None:
            sql += " AND date <= ?"
            args.append(end.isoformat())
        await self._db.execute(sql, args)
        await self._db.executemany(
            "INSERT INTO day_type_calendar (calendar, owner, date, rule, day_type, title, car, start,"
            ' "end") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            [(calendar, m.owner, m.date.isoformat(), m.rule, m.day_type, m.title, m.car, m.start,
              m.end)
             for m in matches if (start is None or m.date >= start) and (end is None or m.date <= end)],
        )
        await self._db.commit()

    async def remove_calendars(self, keep: set[str]) -> None:
        """Forget the matches and read state of every calendar not in *keep*
        (no longer selected)."""
        assert self._db is not None, "Call start() before remove_calendars()"
        marks = ",".join("?" * len(keep)) or "''"
        await self._db.execute(f"DELETE FROM day_type_calendar WHERE calendar NOT IN ({marks})", list(keep))
        await self._db.execute(f"DELETE FROM calendar_reads WHERE calendar NOT IN ({marks})", list(keep))
        await self._db.commit()

    async def load_calendar_matches(self) -> list[CalendarMatch]:
        assert self._db is not None, "Call start() before load_calendar_matches()"
        async with self._db.execute(
            'SELECT calendar, owner, date, rule, day_type, title, car, start, "end"'
            " FROM day_type_calendar"
        ) as cursor:
            rows = await cursor.fetchall()
        return [CalendarMatch(owner=str(owner), date=date.fromisoformat(d), day_type=str(dt),
                              rule=int(rule), calendar=str(cal), title=str(title),
                              car=str(car) if car else None, start=str(st) if st else None,
                              end=str(en) if en else None)
                for cal, owner, d, rule, dt, title, car, st, en in rows]

    async def set_calendar_read(
        self, calendar: str, *, fingerprint: str | None = None, ok_at: datetime | None = None,
        error: str | None = None, error_at: datetime | None = None,
    ) -> None:
        """Record a read of *calendar*: a success (*ok_at*, clears the error;
        *fingerprint* when it was a full read) or a failure (*error*)."""
        assert self._db is not None, "Call start() before set_calendar_read()"
        await self._db.execute(
            "INSERT INTO calendar_reads (calendar) VALUES (?) ON CONFLICT(calendar) DO NOTHING",
            (calendar,))
        if ok_at is not None:
            await self._db.execute(
                "UPDATE calendar_reads SET last_ok = ?, last_error = NULL, error_at = NULL"
                " WHERE calendar = ?", (ok_at.isoformat(), calendar))
        if fingerprint is not None:
            await self._db.execute("UPDATE calendar_reads SET fingerprint = ? WHERE calendar = ?",
                                   (fingerprint, calendar))
        if error is not None:
            await self._db.execute(
                "UPDATE calendar_reads SET last_error = ?, error_at = ? WHERE calendar = ?",
                (error, (error_at or datetime.now(timezone.utc)).isoformat(), calendar))
        await self._db.commit()

    async def load_calendar_reads(self) -> dict[str, dict[str, Any]]:
        """calendar → ``{fingerprint, last_ok, last_error, error_at}``."""
        assert self._db is not None, "Call start() before load_calendar_reads()"
        async with self._db.execute(
            "SELECT calendar, fingerprint, last_ok, last_error, error_at FROM calendar_reads"
        ) as cursor:
            rows = await cursor.fetchall()
        return {str(c): {"fingerprint": f, "last_ok": ok, "last_error": err, "error_at": at}
                for c, f, ok, err, at in rows}

    async def set_day_type_car(self, owner: str, day: date, car: str | None) -> None:
        """Pick the car of *owner*'s day (None: back to the calendar's)."""
        assert self._db is not None, "Call start() before set_day_type_car()"
        if car:
            await self._db.execute(
                "INSERT INTO day_type_cars (owner, date, car) VALUES (?, ?, ?)"
                " ON CONFLICT(owner, date) DO UPDATE SET car = excluded.car",
                (owner, day.isoformat(), car))
        else:
            await self._db.execute("DELETE FROM day_type_cars WHERE owner = ? AND date = ?",
                                   (owner, day.isoformat()))
        await self._db.commit()

    async def load_day_type_cars(self) -> dict[str, dict[date, str]]:
        assert self._db is not None, "Call start() before load_day_type_cars()"
        async with self._db.execute("SELECT owner, date, car FROM day_type_cars") as cursor:
            rows = await cursor.fetchall()
        out: dict[str, dict[date, str]] = {}
        for owner, d, car in rows:
            out.setdefault(str(owner), {})[date.fromisoformat(d)] = str(car)
        return out

    async def set_ev_day_type_targets(self, asset_id: str, targets: list[DayTypeTarget]) -> None:
        """Replace a car's charge-target templates per day type."""
        assert self._db is not None, "Call start() before set_ev_day_type_targets()"
        await self._db.execute("DELETE FROM ev_day_type_targets WHERE asset_id = ?", (asset_id,))
        for t in targets:
            await self._db.execute(
                "INSERT INTO ev_day_type_targets (asset_id, day_type, mode, target_soc_pct, target_by)"
                " VALUES (?, ?, ?, ?, ?)",
                (asset_id, t.day_type, t.mode, t.target_soc_pct, t.target_by),
            )
        await self._db.commit()

    async def load_all_ev_day_type_targets(self) -> dict[str, dict[str, DayTypeTarget]]:
        assert self._db is not None, "Call start() before load_all_ev_day_type_targets()"
        async with self._db.execute(
            "SELECT asset_id, day_type, mode, target_soc_pct, target_by FROM ev_day_type_targets"
        ) as cursor:
            rows = await cursor.fetchall()
        out: dict[str, dict[str, DayTypeTarget]] = {}
        for asset_id, day_type, mode, soc, hhmm in rows:
            out.setdefault(str(asset_id), {})[str(day_type)] = DayTypeTarget(
                day_type=str(day_type), mode=str(mode),
                target_soc_pct=float(soc) if soc is not None else None,
                target_by=str(hhmm) if hhmm is not None else None,
            )
        return out

    async def set_ev_journey(self, asset_id: str, day: date, entry: JourneyEntry | None) -> None:
        """Store what the user entered for the car's journey departing on
        *day* (None or an empty entry: forget it)."""
        assert self._db is not None, "Call start() before set_ev_journey()"
        if entry is None or entry == JourneyEntry():
            await self._db.execute("DELETE FROM ev_journeys WHERE asset_id = ? AND date = ?",
                                   (asset_id, day.isoformat()))
        else:
            await self._db.execute(
                "INSERT INTO ev_journeys (asset_id, date, distance_km, round_trip, departure)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT(asset_id, date) DO UPDATE SET"
                " distance_km = excluded.distance_km, round_trip = excluded.round_trip,"
                " departure = excluded.departure",
                (asset_id, day.isoformat(), entry.distance_km,
                 None if entry.round_trip is None else int(entry.round_trip), entry.departure))
        await self._db.commit()

    async def purge_ev_journeys_before(self, day: date) -> None:
        """Forget the entries of journeys that departed before *day*."""
        assert self._db is not None, "Call start() before purge_ev_journeys_before()"
        await self._db.execute("DELETE FROM ev_journeys WHERE date < ?", (day.isoformat(),))
        await self._db.commit()

    async def load_ev_journeys(self) -> dict[str, dict[date, JourneyEntry]]:
        assert self._db is not None, "Call start() before load_ev_journeys()"
        async with self._db.execute(
            "SELECT asset_id, date, distance_km, round_trip, departure FROM ev_journeys"
        ) as cursor:
            rows = await cursor.fetchall()
        out: dict[str, dict[date, JourneyEntry]] = {}
        for asset_id, d, km, rt, dep in rows:
            out.setdefault(str(asset_id), {})[date.fromisoformat(d)] = JourneyEntry(
                distance_km=float(km) if km is not None else None,
                round_trip=None if rt is None else bool(rt),
                departure=str(dep) if dep else None)
        return out

    async def set_ev_force_charge(self, asset_id: str, target_soc_pct: float) -> None:
        assert self._db is not None, "Call start() before set_ev_force_charge()"
        now = datetime.now(timezone.utc).isoformat()
        await self._db.execute(_UPSERT_EV_FORCE_CHARGE, (asset_id, target_soc_pct, now))
        await self._db.commit()

    async def clear_ev_force_charge(self, asset_id: str) -> None:
        assert self._db is not None, "Call start() before clear_ev_force_charge()"
        await self._db.execute(_DELETE_EV_FORCE_CHARGE, (asset_id,))
        await self._db.commit()

    async def load_all_ev_force_charge(self) -> dict[str, float]:
        assert self._db is not None, "Call start() before load_all_ev_force_charge()"
        async with self._db.execute(_LOAD_ALL_EV_FORCE_CHARGE) as cursor:
            rows = await cursor.fetchall()
        return {row[0]: float(row[1]) for row in rows}

    async def set_ev_disabled(self, asset_id: str) -> None:
        assert self._db is not None
        now = datetime.now(timezone.utc).isoformat()
        await self._db.execute(_UPSERT_EV_DISABLED, (asset_id, now))
        await self._db.commit()

    async def clear_ev_disabled(self, asset_id: str) -> None:
        assert self._db is not None
        await self._db.execute(_DELETE_EV_DISABLED, (asset_id,))
        await self._db.commit()

    async def load_all_ev_disabled(self) -> set[str]:
        assert self._db is not None
        async with self._db.execute(_LOAD_ALL_EV_DISABLED) as cursor:
            rows = await cursor.fetchall()
        return {row[0] for row in rows}

    # ------------------------------------------------------------------
    # Vehicle sessions
    # ------------------------------------------------------------------

    async def open_vehicle_session(
        self, charger_id: str, vehicle_id: str | None, plugged_at: datetime,
        started_at: datetime, source: str,
    ) -> int:
        """Record a vehicle (or guest, ``None``) at a charger; returns the row id."""
        assert self._db is not None
        cur = await self._db.execute(
            "INSERT INTO vehicle_sessions (charger_id, vehicle_id, plugged_at, started_at, source)"
            " VALUES (?, ?, ?, ?, ?)",
            (charger_id, vehicle_id, plugged_at.isoformat(), started_at.isoformat(), source),
        )
        await self._db.commit()
        return int(cur.lastrowid or 0)

    async def close_vehicle_sessions(self, charger_id: str, ended_at: datetime) -> None:
        """End every open session at *charger_id*."""
        assert self._db is not None
        await self._db.execute(
            "UPDATE vehicle_sessions SET ended_at = ? WHERE charger_id = ? AND ended_at IS NULL",
            (ended_at.isoformat(), charger_id),
        )
        await self._db.commit()

    async def load_open_vehicle_sessions(self) -> list[dict]:
        """Open sessions: ``charger_id, vehicle_id, plugged_at, source, id`` (newest per charger)."""
        assert self._db is not None
        async with self._db.execute(
            "SELECT id, charger_id, vehicle_id, plugged_at, source FROM vehicle_sessions"
            " WHERE ended_at IS NULL ORDER BY id"
        ) as cur:
            rows = await cur.fetchall()
        latest: dict[str, dict] = {}
        for row_id, charger_id, vehicle_id, plugged_at, source in rows:
            latest[charger_id] = {
                "id": row_id, "charger_id": charger_id, "vehicle_id": vehicle_id,
                "plugged_at": datetime.fromisoformat(plugged_at), "source": source,
            }
        return list(latest.values())

    async def save_next_vehicles(self, choices: dict[str, str]) -> None:
        """Replace the pre-selected cars for the chargers' next plug-ins."""
        assert self._db is not None
        await self._db.execute("DELETE FROM charger_next_vehicle")
        await self._db.executemany(
            "INSERT INTO charger_next_vehicle (charger_id, choice) VALUES (?, ?)",
            list(choices.items()),
        )
        await self._db.commit()

    async def load_next_vehicles(self) -> dict[str, str]:
        assert self._db is not None
        async with self._db.execute("SELECT charger_id, choice FROM charger_next_vehicle") as cur:
            return {c: v for c, v in await cur.fetchall()}

    async def save_guest_modes(self, modes: dict[str, str]) -> None:
        """Replace the charging mode chosen per charger for its guest car."""
        assert self._db is not None
        await self._db.execute("DELETE FROM charger_guest_mode")
        await self._db.executemany(
            "INSERT INTO charger_guest_mode (charger_id, mode) VALUES (?, ?)", list(modes.items()),
        )
        await self._db.commit()

    async def load_guest_modes(self) -> dict[str, str]:
        assert self._db is not None
        async with self._db.execute("SELECT charger_id, mode FROM charger_guest_mode") as cur:
            return {c: m for c, m in await cur.fetchall()}

    # ------------------------------------------------------------------
    # Device self-tests
    # ------------------------------------------------------------------

    async def save_self_test(
        self, test_id: int | None, device_id: str, started_at: datetime,
        finished_at: datetime | None, state: dict[str, Any],
    ) -> int:
        """Insert (*test_id* None) or update one self-test; returns its id.
        Finishing one keeps only the newest ``SELF_TESTS_KEEP`` of the device."""
        assert self._db is not None
        finished = _utc_iso(finished_at) if finished_at is not None else None
        if test_id is None:
            cur = await self._db.execute(
                "INSERT INTO self_tests (device_id, started_at, finished_at, state)"
                " VALUES (?, ?, ?, ?)",
                (device_id, _utc_iso(started_at), finished, json.dumps(state)),
            )
            test_id = int(cur.lastrowid)
        else:
            await self._db.execute(
                "UPDATE self_tests SET finished_at = ?, state = ? WHERE id = ?",
                (finished, json.dumps(state), test_id),
            )
        if finished is not None:
            await self._db.execute(
                "DELETE FROM self_tests WHERE device_id = ? AND finished_at IS NOT NULL"
                " AND id NOT IN (SELECT id FROM self_tests WHERE device_id = ?"
                " AND finished_at IS NOT NULL ORDER BY id DESC LIMIT ?)",
                (device_id, device_id, SELF_TESTS_KEEP),
            )
        await self._db.commit()
        return test_id

    async def load_self_tests(
        self, device_id: str | None = None, *, running: bool | None = None,
    ) -> list[dict[str, Any]]:
        """Self-tests, newest first: ``{id, device_id, started_at, finished_at,
        state}``.  *running* True: only those without a finish time."""
        assert self._db is not None
        where, params = [], []
        if device_id is not None:
            where.append("device_id = ?")
            params.append(device_id)
        if running is not None:
            where.append("finished_at IS NULL" if running else "finished_at IS NOT NULL")
        sql = "SELECT id, device_id, started_at, finished_at, state FROM self_tests"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC"
        async with self._db.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [
            {"id": i, "device_id": d, "started_at": datetime.fromisoformat(s_),
             "finished_at": datetime.fromisoformat(f) if f else None, "state": json.loads(st)}
            for i, d, s_, f, st in rows
        ]

    async def query_vehicle_sessions(self, start: datetime, end: datetime) -> list[dict]:
        """Sessions overlapping ``[start, end)``, oldest first."""
        assert self._db is not None
        async with self._db.execute(
            "SELECT charger_id, vehicle_id, plugged_at, started_at, ended_at, source"
            " FROM vehicle_sessions WHERE started_at < ? AND (ended_at IS NULL OR ended_at >= ?)"
            " ORDER BY started_at",
            (end.isoformat(), start.isoformat()),
        ) as cur:
            rows = await cur.fetchall()
        return [
            {"charger_id": c, "vehicle_id": v, "plugged_at": p, "started_at": s_, "ended_at": e,
             "source": src}
            for c, v, p, s_, e, src in rows
        ]

    # ------------------------------------------------------------------
    # Savings accounting
    # ------------------------------------------------------------------

    async def save_savings_slot(
        self, slot: SavingsSlot, projected: bool = False, profile: int = FIRST_PROFILE,
    ) -> None:
        """Persist the result of one accounting slot of comparison profile
        *profile* (*projected*: of the projected house, see
        core/projection.py)."""
        assert self._db is not None, "Call start() before save_savings_slot()"
        await self._db.execute(
            f"INSERT OR REPLACE INTO {_slots_table(projected, profile)} (slot_start, hours, real_cost,"
            " uncontrolled_cost, real_bill, uncontrolled_bill, ev_saving,"
            " real_battery_kwh, uncontrolled_battery_kwh, real_ev_kwh, uncontrolled_ev_kwh,"
            " real_stored_kwh, uncontrolled_stored_kwh, import_price, stored_detail,"
            " components, detail, held)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _utc_iso(slot.start), slot.hours, slot.real_cost, slot.uncontrolled_cost,
                slot.real_bill, slot.uncontrolled_bill, slot.ev_saving,
                slot.real_battery_kwh, slot.uncontrolled_battery_kwh,
                slot.real_ev_kwh, slot.uncontrolled_ev_kwh,
                sum(slot.real_stored.values()), sum(slot.uncontrolled_stored.values()),
                slot.import_price,
                json.dumps({
                    "real": slot.real_stored, "uncontrolled": slot.uncontrolled_stored,
                    "real_value": slot.real_stored_value,
                    "uncontrolled_value": slot.uncontrolled_stored_value,
                    "real_wear": slot.real_stored_wear,
                    "uncontrolled_wear": slot.uncontrolled_stored_wear,
                }),
                json.dumps(slot.components),
                json.dumps({"evs": slot.evs, "devices": slot.devices,
                            "wear": {"real": slot.real_wear, "uncontrolled": slot.uncontrolled_wear},
                            **({"position": slot.position} if slot.position is not None else {}),
                            **({"forced": slot.forced_kwh} if slot.forced_kwh else {}),
                            **({"mirrored": slot.mirrored_kwh} if slot.mirrored_kwh else {})}),
                json.dumps(slot.held),
            ),
        )
        await self._commit()

    async def apply_savings_correction(
        self, correction: SlotCorrection, projected: bool = False, profile: int = FIRST_PROFILE,
    ) -> bool:
        """Add a correction to a stored slot; False if the slot is not stored."""
        assert self._db is not None, "Call start() before apply_savings_correction()"
        key = _utc_iso(correction.start)
        table = _slots_table(projected, profile)
        async with self._db.execute(
            f"SELECT components, detail FROM {table} WHERE slot_start = ?", (key,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return False
        components = json.loads(row[0]) if row[0] else {}
        components[correction.component] = (
            components.get(correction.component, 0.0) + correction.ev_saving
        )
        detail = json.loads(row[1]) if row[1] else {}
        ev = detail.setdefault("evs", {}).setdefault(
            correction.component, {"real_kwh": 0.0, "unc_kwh": 0.0}
        )
        ev["unc_kwh"] = ev.get("unc_kwh", 0.0) + correction.uncontrolled_ev_kwh
        if correction.note is not None:
            detail.setdefault("booked", []).append({
                "note": correction.note, "component": correction.component,
                "uncontrolled_ev_kwh": correction.uncontrolled_ev_kwh,
                "uncontrolled_cost": correction.uncontrolled_cost, "real_cost": correction.real_cost,
            })
        await self._db.execute(
            f"UPDATE {table} SET"
            " uncontrolled_ev_kwh = COALESCE(uncontrolled_ev_kwh, 0) + ?,"
            " uncontrolled_cost = uncontrolled_cost + ?,"
            " uncontrolled_bill = uncontrolled_bill + ?,"
            " real_cost = real_cost + ?,"
            " ev_saving = ev_saving + ?,"
            " components = ?, detail = ?"
            " WHERE slot_start = ?",
            (
                correction.uncontrolled_ev_kwh, correction.uncontrolled_cost,
                correction.uncontrolled_cost, correction.real_cost, correction.ev_saving,
                json.dumps(components), json.dumps(detail), key,
            ),
        )
        await self._commit()
        return True

    async def query_savings_slots(
        self, start: datetime, end: datetime, projected: bool = False,
        profile: int = FIRST_PROFILE, limit: int | None = None,
    ) -> list[dict]:
        """Savings slots of comparison profile *profile* in ``[start, end)``,
        oldest first (*projected*: of the projected house; *limit*: the
        first that many)."""
        assert self._db is not None, "Call start() before query_savings_slots()"
        async with self._db.execute(
            "SELECT slot_start, hours, real_cost, uncontrolled_cost, real_bill,"
            " uncontrolled_bill, ev_saving, real_battery_kwh, uncontrolled_battery_kwh,"
            " real_ev_kwh, uncontrolled_ev_kwh, real_stored_kwh, uncontrolled_stored_kwh,"
            " import_price, stored_detail, components, detail, held"
            f" FROM {_slots_table(projected, profile)}"
            " WHERE slot_start >= ? AND slot_start < ? ORDER BY slot_start"
            + (f" LIMIT {int(limit)}" if limit is not None else ""),
            (_utc_iso(start), _utc_iso(end)),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            {
                "slot_start": datetime.fromisoformat(r[0]),
                "hours": r[1],
                "real_cost": r[2],
                "uncontrolled_cost": r[3],
                "saving": r[3] - r[2],
                "real_bill": r[4],
                "uncontrolled_bill": r[5],
                "ev_saving": r[6],
                "real_battery_kwh": r[7],
                "uncontrolled_battery_kwh": r[8],
                "real_ev_kwh": r[9],
                "uncontrolled_ev_kwh": r[10],
                "real_stored_kwh": r[11],
                "uncontrolled_stored_kwh": r[12],
                "import_price": r[13],
                "stored_detail": json.loads(r[14]) if r[14] else None,
                "components": json.loads(r[15]) if r[15] else {},
                "detail": json.loads(r[16]) if r[16] else {},
                "held": json.loads(r[17]) if r[17] is not None else None,
            }
            for r in rows
        ]

    async def stored_ids(self) -> dict[str, set[str]]:
        """Ids that per-device tables hold rows for, by table (time series
        that are purged anyway are left out).  For the startup orphan check."""
        assert self._db is not None, "Call start() before stored_ids()"
        queries = {
            "ledger_state": "SELECT device_id FROM ledger_state",
            "ev_weekly_plan": "SELECT DISTINCT asset_id FROM ev_weekly_plan",
            "ev_day_overrides": "SELECT DISTINCT asset_id FROM ev_day_overrides",
            "ev_day_type_targets": "SELECT DISTINCT asset_id FROM ev_day_type_targets",
            "ev_force_charge": "SELECT asset_id FROM ev_force_charge",
            "ev_disabled": "SELECT asset_id FROM ev_disabled",
            "vehicle_sessions": "SELECT DISTINCT charger_id FROM vehicle_sessions"
                                " WHERE ended_at IS NULL",
            "charger_next_vehicle": "SELECT charger_id FROM charger_next_vehicle",
            "charger_guest_mode": "SELECT charger_id FROM charger_guest_mode",
        }
        out: dict[str, set[str]] = {}
        for table, sql in queries.items():
            async with self._db.execute(sql) as cursor:
                out[table] = {str(r[0]) for r in await cursor.fetchall() if r[0] is not None}
        return out

    async def savings_total(self, profile: int) -> float:
        """All-time settled saving of a profile whose slots all carry their
        wear (every profile but user profile 1, whose oldest slots may not):
        the sum of ``uncontrolled_cost - real_cost``."""
        assert self._db is not None, "Call start() before savings_total()"
        async with self._db.execute(
            f"SELECT COALESCE(SUM(uncontrolled_cost - real_cost), 0)"
            f" FROM {_profile_table('savings_slots', profile)}"
        ) as cursor:
            row = await cursor.fetchone()
        return float(row[0]) if row else 0.0

    async def _profile_ids(self) -> list[int]:
        """Comparison profiles with tables: every stored one and user profile 1."""
        assert self._db is not None
        async with self._db.execute("SELECT id FROM savings_profiles") as cursor:
            ids = {int(r[0]) for r in await cursor.fetchall()}
        return sorted(ids | {FIRST_PROFILE})

    async def purge_savings(self, now: datetime) -> int:
        """Delete savings slots past their retention (of every profile).
        Returns the number of rows deleted."""
        assert self._db is not None, "Call start() before purge_savings()"
        deleted = 0
        cutoff = _utc_iso(now - timedelta(days=SAVINGS_KEEP_DAYS))
        tables = [_profile_table("savings_slots", p) for p in await self._profile_ids()]
        for table in [*tables, _PROJECTED]:
            async with self._db.execute(
                f"DELETE FROM {table} WHERE slot_start < ?", (cutoff,)
            ) as cursor:
                deleted += max(cursor.rowcount, 0)
        await self._db.commit()
        return deleted

    async def save_savings_checkpoint(
        self, at: datetime, state: dict, profile: int = FIRST_PROFILE,
    ) -> None:
        """Keep the savings accounting's state as it was at *at* (the end of
        a slot), replacing one stored for the same time."""
        assert self._db is not None, "Call start() before save_savings_checkpoint()"
        await self._db.execute(
            f"INSERT OR REPLACE INTO {_profile_table('savings_checkpoints', profile)} VALUES (?, ?)",
            (_utc_iso(at), json.dumps(state)),
        )
        await self._commit()

    async def query_savings_checkpoints(
        self, start: datetime, end: datetime, profile: int = FIRST_PROFILE,
    ) -> list[tuple[datetime, dict]]:
        """Stored states with *at* in ``[start, end)``, oldest first."""
        assert self._db is not None, "Call start() before query_savings_checkpoints()"
        async with self._db.execute(
            f"SELECT at, state FROM {_profile_table('savings_checkpoints', profile)}"
            " WHERE at >= ? AND at < ? ORDER BY at",
            (_utc_iso(start), _utc_iso(end)),
        ) as cursor:
            rows = await cursor.fetchall()
        return [(datetime.fromisoformat(r[0]), json.loads(r[1])) for r in rows]

    async def delete_savings_checkpoints(
        self, start: datetime, profile: int = FIRST_PROFILE,
    ) -> None:
        """Delete the stored states from *start* on (a recompute replaces them)."""
        assert self._db is not None, "Call start() before delete_savings_checkpoints()"
        await self._db.execute(
            f"DELETE FROM {_profile_table('savings_checkpoints', profile)} WHERE at >= ?",
            (_utc_iso(start),))
        await self._commit()

    async def purge_savings_checkpoints(self, before: datetime) -> int:
        """Delete stored states older than *before* (of every profile); the
        number deleted."""
        assert self._db is not None, "Call start() before purge_savings_checkpoints()"
        deleted = 0
        for profile in await self._profile_ids():
            async with self._db.execute(
                f"DELETE FROM {_profile_table('savings_checkpoints', profile)} WHERE at < ?",
                (_utc_iso(before),),
            ) as cursor:
                deleted += max(cursor.rowcount, 0)
        await self._db.commit()
        return deleted

    async def save_savings_state(
        self, state: dict, projected: bool = False, profile: int = FIRST_PROFILE,
    ) -> None:
        """Persist the savings tracker state (single row)."""
        assert self._db is not None, "Call start() before save_savings_state()"
        table = "projected_savings_state" if projected else _profile_table("savings_state", profile)
        await self._db.execute(
            f"INSERT OR REPLACE INTO {table} VALUES (1, ?, ?)",
            (_utc_iso(datetime.now(timezone.utc)), json.dumps(state)),
        )
        await self._commit()

    async def load_savings_state(
        self, projected: bool = False, profile: int = FIRST_PROFILE,
    ) -> tuple[datetime, dict] | None:
        """Return ``(saved_at, state)``, or ``None`` if nothing was saved."""
        assert self._db is not None, "Call start() before load_savings_state()"
        table = "projected_savings_state" if projected else _profile_table("savings_state", profile)
        async with self._db.execute(
            f"SELECT updated_at, state FROM {table} WHERE id = 1"
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return datetime.fromisoformat(row[0]), json.loads(row[1])

    async def save_power_charge_state(self, state: dict) -> None:
        """Persist the power-charge meter (single row)."""
        assert self._db is not None, "Call start() before save_power_charge_state()"
        await self._db.execute(
            "INSERT OR REPLACE INTO power_charge_state VALUES (1, ?, ?)",
            (_utc_iso(datetime.now(UTC)), json.dumps(state)),
        )
        await self._db.commit()

    async def load_power_charge_state(self) -> dict | None:
        """The saved power-charge meter, or ``None``."""
        assert self._db is not None, "Call start() before load_power_charge_state()"
        async with self._db.execute(
            "SELECT state FROM power_charge_state WHERE id = 1"
        ) as cursor:
            row = await cursor.fetchone()
        return json.loads(row[0]) if row is not None else None

    # ------------------------------------------------------------------
    # Comparison profiles (core/savings_profiles.py)
    # ------------------------------------------------------------------

    async def load_savings_profiles(self) -> list[dict[str, Any]]:
        """Every stored comparison profile, oldest first."""
        assert self._db is not None, "Call start() before load_savings_profiles()"
        async with self._db.execute(
            "SELECT id, name, kind, key, entity_id, settings, created_at"
            " FROM savings_profiles ORDER BY id"
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            {"id": int(r[0]), "name": r[1], "kind": r[2], "key": r[3], "entity_id": r[4],
             "settings": json.loads(r[5]) if r[5] else {},
             "created_at": datetime.fromisoformat(r[6])}
            for r in rows
        ]

    async def add_savings_profile(
        self, name: str, kind: str, entity_id: str, settings: dict[str, Any],
        created_at: datetime, key: str | None = None, profile_id: int | None = None,
    ) -> int:
        """Store a new comparison profile (*profile_id*: that id, for user
        profile 1) with empty tables; its id."""
        assert self._db is not None, "Call start() before add_savings_profile()"
        async with self._db.execute(
            "INSERT INTO savings_profiles (id, name, kind, key, entity_id, settings, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (profile_id, name, kind, key, entity_id, json.dumps(settings), _utc_iso(created_at)),
        ) as cursor:
            new_id = int(cursor.lastrowid or 0)
        await self._create_profile_tables(new_id)
        await self._db.commit()
        return new_id

    async def delete_savings_profile(self, profile_id: int) -> None:
        """Delete a comparison profile with its slots, state, checkpoints and
        planned savings."""
        assert self._db is not None, "Call start() before delete_savings_profile()"
        for base in _PROFILE_TABLES:
            table = _profile_table(base, profile_id)
            if profile_id == FIRST_PROFILE:
                await self._db.execute(f"DELETE FROM {table}")   # created by start()
            else:
                await self._db.execute(f"DROP TABLE IF EXISTS {table}")
        await self._db.execute("DELETE FROM savings_profiles WHERE id = ?", (profile_id,))
        await self._db.commit()

    # ------------------------------------------------------------------
    # Plan snapshots and control execution log
    # ------------------------------------------------------------------

    async def save_planned_saving(
        self, day: date, created_at: datetime, planned: float,
        components: dict[str, float] | None = None, profile: int = FIRST_PROFILE,
    ) -> None:
        """Keep what the day-ahead plan expected local day *day* to save,
        in total and per component (batteries, each car and device)."""
        assert self._db is not None, "Call start() before save_planned_saving()"
        await self._db.execute(
            f"INSERT OR REPLACE INTO {_profile_table('planned_savings', profile)}"
            " (day, created_at, planned, components) VALUES (?, ?, ?, ?)",
            (day.isoformat(), _utc_iso(created_at), planned,
             json.dumps(components) if components is not None else None),
        )
        await self._commit()

    async def query_planned_savings(
        self, first: date, last: date, profile: int = FIRST_PROFILE,
    ) -> dict[str, dict[str, Any]]:
        """``{local day (ISO): {"planned": €, "components": {id: €} | None}}``
        of the days *first*..*last* (``components`` is None for a day kept
        before they were recorded)."""
        assert self._db is not None, "Call start() before query_planned_savings()"
        async with self._db.execute(
            f"SELECT day, planned, components FROM {_profile_table('planned_savings', profile)}"
            " WHERE day BETWEEN ? AND ? ORDER BY day",
            (first.isoformat(), last.isoformat()),
        ) as cursor:
            return {
                row[0]: {"planned": row[1], "components": json.loads(row[2]) if row[2] else None}
                for row in await cursor.fetchall()
            }

    async def save_plan_snapshot(
        self, plan: EnergyPlan, day_ahead: bool = False, inputs: bytes | None = None
    ) -> None:
        """Persist *plan*; ``day_ahead=True`` marks it as a day-ahead plan.
        *inputs*: the optimizer's inputs it was made from, compressed
        (``replay.inputs.compress``)."""
        assert self._db is not None, "Call start() before save_plan_snapshot()"
        blob = zlib.compress(plan.model_dump_json().encode(), 6)
        await self._db.execute(
            "INSERT INTO plan_snapshots (created_at, day_ahead, plan, inputs) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(created_at) DO UPDATE SET"
            " day_ahead = MAX(day_ahead, excluded.day_ahead), plan = excluded.plan,"
            " inputs = excluded.inputs",
            (_utc_iso(plan.created_at), int(day_ahead), blob, inputs),
        )
        await self._db.commit()

    async def list_plan_snapshots(self, start: datetime, end: datetime) -> list[dict]:
        """``{created_at, day_ahead, inputs}`` of the plans made in ``[start, end)``
        (``inputs``: whether its optimizer inputs were recorded)."""
        assert self._db is not None, "Call start() before list_plan_snapshots()"
        async with self._db.execute(
            "SELECT created_at, day_ahead, inputs IS NOT NULL FROM plan_snapshots"
            " WHERE created_at >= ? AND created_at < ? ORDER BY created_at",
            (_utc_iso(start), _utc_iso(end)),
        ) as cursor:
            rows = await cursor.fetchall()
        return [{"created_at": r[0], "day_ahead": bool(r[1]), "inputs": bool(r[2])} for r in rows]

    async def load_plan_inputs(self, created_at: datetime) -> bytes | None:
        """The recorded optimizer inputs (compressed) of the plan made at
        exactly *created_at*, or None."""
        assert self._db is not None, "Call start() before load_plan_inputs()"
        async with self._db.execute(
            "SELECT inputs FROM plan_snapshots WHERE created_at = ?", (_utc_iso(created_at),)
        ) as cursor:
            row = await cursor.fetchone()
        return row[0] if row is not None else None

    async def load_plan_snapshot(
        self, at: datetime, day_ahead_only: bool = False
    ) -> EnergyPlan | None:
        """The last plan made at or before *at* (optionally: day-ahead only)."""
        assert self._db is not None, "Call start() before load_plan_snapshot()"
        sql = "SELECT plan FROM plan_snapshots WHERE created_at <= ?"
        if day_ahead_only:
            sql += " AND day_ahead = 1"
        async with self._db.execute(
            sql + " ORDER BY created_at DESC LIMIT 1", (_utc_iso(at),)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return EnergyPlan.model_validate_json(zlib.decompress(row[0]))

    async def save_forecast_archive(
        self, origin: date, hours: list[ForecastHour], replace: bool = True
    ) -> None:
        """Store the forecast of the day *origin* (``replace=False``: keep a
        day already stored, for the backfill from plan snapshots)."""
        assert self._db is not None, "Call start() before save_forecast_archive()"
        if replace:
            await self._db.execute("DELETE FROM forecast_archive WHERE origin = ?", (origin.isoformat(),))
        await self._db.executemany(
            "INSERT OR IGNORE INTO forecast_archive"
            " (origin, hour, price, solar_kwh, load_kwh, price_low, price_high)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(origin.isoformat(), _utc_iso(h.hour), h.price, h.solar_kwh, h.load_kwh, h.price_low, h.price_high)
             for h in hours],
        )
        await self._db.commit()

    async def forecast_archive_origins(self, first: date, last: date) -> set[date]:
        """The days of origin *first*..*last* the archive holds."""
        assert self._db is not None, "Call start() before forecast_archive_origins()"
        async with self._db.execute(
            "SELECT DISTINCT origin FROM forecast_archive WHERE origin BETWEEN ? AND ?",
            (first.isoformat(), last.isoformat()),
        ) as cursor:
            return {date.fromisoformat(r[0]) for r in await cursor.fetchall()}

    async def query_forecast_archive(
        self, start: datetime, end: datetime
    ) -> list[tuple[date, ForecastHour]]:
        """``(origin, hour)`` of every archived forecast hour in ``[start, end)``."""
        assert self._db is not None, "Call start() before query_forecast_archive()"
        async with self._db.execute(
            "SELECT origin, hour, price, solar_kwh, load_kwh, price_low, price_high FROM forecast_archive"
            " WHERE hour >= ? AND hour < ? ORDER BY hour, origin",
            (_utc_iso(start), _utc_iso(end)),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            (date.fromisoformat(r[0]), ForecastHour(datetime.fromisoformat(r[1]), *r[2:7]))
            for r in rows
        ]

    async def purge_forecast_archive(self, before: date) -> int:
        """Delete the forecasts of days of origin before *before*."""
        assert self._db is not None, "Call start() before purge_forecast_archive()"
        async with self._db.execute(
            "DELETE FROM forecast_archive WHERE origin < ?", (before.isoformat(),)
        ) as cursor:
            deleted = max(cursor.rowcount, 0)
        await self._db.commit()
        return deleted

    async def save_execution_slots(self, slots: "list[ExecutionSlot]") -> None:
        assert self._db is not None, "Call start() before save_execution_slots()"
        await self._db.executemany(
            "INSERT OR REPLACE INTO control_execution (slot_start, device_id, seconds, mode,"
            " planned_w, setpoint_w, measured_w, plan_created_at, observed)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    _utc_iso(s.start), s.device_id, s.seconds, s.mode,
                    s.planned_w, s.setpoint_w, s.measured_w,
                    _utc_iso(s.plan_created_at) if s.plan_created_at else None,
                    int(s.observed),
                )
                for s in slots
            ],
        )
        await self._db.commit()

    # ------------------------------------------------------------------
    # Alerts
    # ------------------------------------------------------------------

    async def save_alerts(self, alerts: list[Alert]) -> None:
        """Insert or update *alerts* (an occurrence is ``key`` + ``since``)."""
        assert self._db is not None, "Call start() before save_alerts()"
        if not alerts:
            return
        await self._db.executemany(
            f"INSERT OR REPLACE INTO alerts ({_ALERT_COLUMNS})"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    a.key, _utc_iso(a.since), a.kind, a.device_id, a.severity.value, a.title,
                    a.message, a.link, _utc_iso(a.raised_at), _utc_iso(a.last_seen),
                    _utc_iso(a.cleared_at) if a.cleared_at else None, a.pushed,
                )
                for a in alerts
            ],
        )
        await self._db.commit()

    async def load_active_alerts(self) -> list[Alert]:
        """The alerts that were not cleared when they were last saved."""
        return await self._query_alerts("WHERE cleared_at IS NULL ORDER BY since", ())

    async def query_alert_history(self, start: datetime, limit: int = 500) -> list[Alert]:
        """Cleared alerts that ended at or after *start*, the newest first."""
        return await self._query_alerts(
            "WHERE cleared_at IS NOT NULL AND cleared_at >= ? ORDER BY cleared_at DESC LIMIT ?",
            (_utc_iso(start), limit),
        )

    async def _query_alerts(self, where: str, params: tuple) -> list[Alert]:
        assert self._db is not None, "Call start() before reading alerts"
        async with self._db.execute(f"SELECT {_ALERT_COLUMNS} FROM alerts {where}", params) as cursor:
            rows = await cursor.fetchall()
        return [
            Alert(
                key=r[0], since=datetime.fromisoformat(r[1]), kind=r[2], device_id=r[3],
                severity=Severity(r[4]), title=r[5], message=r[6], link=r[7],
                raised_at=datetime.fromisoformat(r[8]), last_seen=datetime.fromisoformat(r[9]),
                cleared_at=datetime.fromisoformat(r[10]) if r[10] else None, pushed=r[11],
            )
            for r in rows
        ]

    async def query_execution(
        self, start: datetime, end: datetime, device_ids: "list[str] | None" = None
    ) -> list[dict]:
        """Execution rows with ``slot_start`` in ``[start, end)``, oldest first."""
        assert self._db is not None, "Call start() before query_execution()"
        sql = (
            "SELECT slot_start, device_id, seconds, mode, planned_w, setpoint_w,"
            " measured_w, plan_created_at, observed FROM control_execution"
            " WHERE slot_start >= ? AND slot_start < ?"
        )
        params: list = [_utc_iso(start), _utc_iso(end)]
        if device_ids:
            sql += f" AND device_id IN ({', '.join('?' * len(device_ids))})"
            params += device_ids
        async with self._db.execute(sql + " ORDER BY slot_start, device_id", params) as cursor:
            rows = await cursor.fetchall()
        keys = (
            "slot_start", "device_id", "seconds", "mode", "planned_w",
            "setpoint_w", "measured_w", "plan_created_at",
        )
        # observed: setpoint_w is what would have been sent (observe mode).
        return [{**dict(zip(keys, row)), "observed": bool(row[8])} for row in rows]


def _profile_table(base: str, profile: int) -> str:
    """Table *base* (``_PROFILE_TABLES``) of comparison profile *profile*:
    user profile 1 has the tables of before profiles."""
    return base if int(profile) == FIRST_PROFILE else f"{base}_p{int(profile)}"


def _slots_table(projected: bool, profile: int = FIRST_PROFILE) -> str:
    return _PROJECTED if projected else _profile_table("savings_slots", profile)


def _prediction(cols: tuple) -> dict | None:
    """Raw components of one stored prediction (``None`` if there is none).

    Unlike ``predicted``/``predicted_latest`` these are not scaled to the
    measured hours of the slot.
    """
    created_at, hours, baseline_cost, plan_cost, inventory_delta = cols
    if created_at is None:
        return None
    return {
        "created_at": created_at,
        "hours": hours,
        "baseline_cost": baseline_cost,
        "plan_cost": plan_cost,
        "inventory_delta": inventory_delta,
        "saving": baseline_cost - plan_cost + inventory_delta,
    }


def _as_utc(ts: datetime) -> datetime:
    """*ts* in UTC; a naive datetime is taken to be UTC already."""
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def _utc_ts(ts: datetime) -> str:
    """History timestamp text: ISO in UTC, sub-second precision kept.

    ``isoformat()`` omits a zero microsecond part, but "+" sorts before ".",
    so ``…:13+00:00`` still orders before ``…:13.5+00:00``.
    """
    return _as_utc(ts).isoformat()


def _utc_iso(ts: datetime) -> str:
    """ISO string in UTC — one fixed format, so text comparison orders by time."""
    return _as_utc(ts).isoformat(timespec="seconds")


def online_backup(source: Path, dest: Path) -> None:
    """Copy the SQLite database *source* into *dest* with SQLite's online
    backup: a consistent copy even while another connection writes.

    In one step: copying in steps starts over whenever the app writes, which
    it does every few seconds.  Writers wait meanwhile (busy timeout, 5 s by
    default; a copy of a few hundred MB takes about a second)."""
    dest.unlink(missing_ok=True)
    src = sqlite3.connect(source, timeout=30)
    try:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
