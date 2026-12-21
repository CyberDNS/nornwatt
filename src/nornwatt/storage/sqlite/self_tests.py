"""Results of the device self-tests.

Part of ``SqliteStorageBackend`` (``backend.py``); ``self`` is that object.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from ._common import _utc_iso

SELF_TESTS_KEEP = 5
"""Finished self-tests kept per device."""


class SelfTestStore:
    """Results of the device self-tests."""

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
