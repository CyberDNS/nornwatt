"""A copy of the database read from outside the running application.

``DatabaseReader`` opens the file read-only and synchronously, for tools
that work on a copy (``nornwatt replay``).  It reads with the same encoding
the stores write with, so the tables are known in this package only.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from ...core.models import EnergyPlan
from ...core.timeutil import as_utc
from ._common import _utc_ts
from .plans import decode_plan


class DatabaseReader:
    """Plan snapshots and the 5-minute history of a database file; it is never changed."""

    def __init__(self, path: Path | str) -> None:
        self._db = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)

    def snapshot_times(self, start: datetime, end: datetime) -> list[datetime]:
        """When the plans in ``[start, end)`` that have recorded inputs were made."""
        rows = self._db.execute(
            "SELECT created_at FROM plan_snapshots WHERE created_at >= ? AND created_at < ?"
            " AND inputs IS NOT NULL ORDER BY created_at",
            (_utc_ts(start), _utc_ts(end)),
        ).fetchall()
        return [as_utc(datetime.fromisoformat(r[0])) for r in rows]

    def snapshot(self, created_at: datetime) -> tuple[bool, EnergyPlan, bytes | None] | None:
        """``(day-ahead, plan, recorded inputs as stored)`` of the plan made at
        exactly *created_at*, or None."""
        row = self._db.execute(
            "SELECT day_ahead, plan, inputs FROM plan_snapshots WHERE created_at = ?",
            (_utc_ts(created_at),),
        ).fetchone()
        if row is None:
            return None
        return bool(row[0]), decode_plan(row[1]), row[2]

    def history_5m(
        self, device_id: str, start: datetime, end: datetime
    ) -> list[tuple[datetime, float | None, float | None]]:
        """``(time, power in W, SoC in %)`` per 5 minutes in ``[start, end)``."""
        rows = self._db.execute(
            "SELECT timestamp, pos_w, neg_w, soc_pct FROM history_5m"
            " WHERE device_id = ? AND timestamp >= ? AND timestamp < ? ORDER BY timestamp",
            (device_id, _utc_ts(start), _utc_ts(end)),
        ).fetchall()
        return [
            (as_utc(datetime.fromisoformat(ts)),
             None if pos is None and neg is None else (pos or 0.0) - (neg or 0.0), soc)
            for ts, pos, neg, soc in rows
        ]
