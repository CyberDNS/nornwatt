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

from .backend import SqliteStorageBackend, online_backup
from .history import HISTORY_5M_RETENTION, HISTORY_BUCKET, HistoryRow
from .savings import SAVINGS_KEEP_DAYS
from .schema import SCHEMA_VERSION
from .self_tests import SELF_TESTS_KEEP

__all__ = [
    "HISTORY_5M_RETENTION",
    "HISTORY_BUCKET",
    "SAVINGS_KEEP_DAYS",
    "SCHEMA_VERSION",
    "SELF_TESTS_KEEP",
    "HistoryRow",
    "SqliteStorageBackend",
    "online_backup",
]
