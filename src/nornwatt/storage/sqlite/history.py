"""Measured history: 5-minute and hourly rows, imports, roll-up, purge and vacuum.

Part of ``SqliteStorageBackend`` (``backend.py``); ``self`` is that object.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ...core.models import Measurement
from ._common import _as_utc, _utc_iso, _utc_ts
from .schema import _AUTO_VACUUM_INCREMENTAL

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

_PURGE_DIAGNOSTICS_SQL = (
    "DELETE FROM plan_snapshots WHERE created_at < ?",
    "DELETE FROM control_execution WHERE slot_start < ?",
    "DELETE FROM alerts WHERE cleared_at IS NOT NULL AND cleared_at < ?",
)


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


class HistoryStore:
    """Measured history: 5-minute and hourly rows, imports, roll-up, purge and vacuum."""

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

    async def _store_bucket(self, device_id: str, bucket: _Bucket, *, commit: bool = True) -> None:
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
        if commit:
            await self._db.commit()

    async def flush(self, device_id: str | None = None) -> None:
        """Store the open bucket of *device_id* (default: of every device)."""
        # One commit for all buckets: every commit waits for the disk, which
        # is what made the last step of a stop slow with many devices.
        for did, bucket in list(self._buckets.items()):
            if device_id is None or did == device_id:
                await self._store_bucket(did, bucket, commit=False)
        assert self._db is not None
        await self._db.commit()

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

    async def upgrade_history(self) -> int:
        """Bring a database from before the 5-minute / hourly history up to
        date, in the background after the start (it can take a while on a
        large database): raw readings are rolled up and dropped, and so is
        the index they needed.  Returns the number of raw readings rolled up;
        a no-op on an up-to-date database."""
        migrated = await self.migrate_raw_measurements()
        await self.drop_redundant_index()
        return migrated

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
