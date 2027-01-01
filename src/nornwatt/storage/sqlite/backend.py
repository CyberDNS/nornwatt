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
import logging
import sqlite3
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path

import aiosqlite

from ...core.savings.profiles import FIRST_PROFILE
from ._common import _profile_table, _utc_ts
from .alerts import AlertStore
from .day_types import DayTypeStore
from .device_ids import DeviceIdStore
from .ev_plans import EvPlanStore
from .history import HistoryStore, _Bucket
from .ledger import LedgerStore
from .plans import PlanStore
from .savings import SavingsStore
from .schema import (
    _CREATE_PLANNED_SAVINGS_TABLE,
    _CREATE_SAVINGS_CHECKPOINTS_TABLE,
    _CREATE_SAVINGS_SLOTS_TABLE,
    _CREATE_SAVINGS_STATE_TABLE,
    _SAVINGS_SLOTS_ADDED_COLUMNS,
    _UTC_TIMESTAMP_TABLES,
    MIGRATIONS,
    TABLES_AFTER_PROFILES,
    TABLES_BEFORE_PROFILES,
)
from .self_tests import SelfTestStore
from .site import SiteStore
from .vehicles import VehicleStore

_log = logging.getLogger(__name__)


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


class SqliteStorageBackend(
    AlertStore,
    DayTypeStore,
    DeviceIdStore,
    EvPlanStore,
    HistoryStore,
    LedgerStore,
    PlanStore,
    SavingsStore,
    SelfTestStore,
    SiteStore,
    VehicleStore,
):
    """The SQLite database (``aiosqlite``), composed of one store per kind of data."""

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

        await self._ensure(TABLES_BEFORE_PROFILES)
        self._has_raw = await self._table_exists("measurements")
        await self._create_profile_tables(FIRST_PROFILE)
        async with self._db.execute("SELECT id FROM savings_profiles") as cursor:
            for (profile_id,) in await cursor.fetchall():
                await self._create_profile_tables(int(profile_id))
        await self._ensure(TABLES_AFTER_PROFILES)
        await self._db.commit()
        await self._migrate()

    async def _ensure(self, steps: tuple[tuple, ...]) -> None:
        """Bring the tables up to what this build expects (``schema.py``): every
        step is safe to repeat, so it runs on every start."""
        assert self._db is not None
        for kind, *args in steps:
            if kind == "create":
                await self._db.execute(args[0])
            elif kind == "columns":
                await self._add_missing_columns(args[0], args[1])
            else:
                await self._db.execute(f"DROP TABLE IF EXISTS {args[0]}")

    async def _migrate(self) -> None:
        """Run the migrations this database has not seen yet, in order
        (``PRAGMA user_version`` is the last one applied)."""
        assert self._db is not None
        async with self._db.execute("PRAGMA user_version") as cursor:
            row = await cursor.fetchone()
        version = int(row[0]) if row is not None else 0
        for target, name in MIGRATIONS:
            if version >= target:
                continue
            await getattr(self, name)()
            await self._db.execute(f"PRAGMA user_version = {target}")
            await self._db.commit()
            version = target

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

        Migration 1 (``schema.MIGRATIONS``).  A row whose UTC instant already
        exists for the same device replaces that row (same instant, same
        device — they are duplicates).
        """
        assert self._db is not None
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
