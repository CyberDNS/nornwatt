"""Alerts: the active ones and their history.

Part of ``SqliteStorageBackend`` (``backend.py``); ``self`` is that object.
"""

from __future__ import annotations

from datetime import datetime

from ...core.alerts import Alert, Severity
from ._common import _utc_iso

_ALERT_COLUMNS = ("key, since, kind, device_id, severity, title, message, link, raised_at,"
                  " last_seen, cleared_at, pushed")


class AlertStore:
    """Alerts: the active ones and their history."""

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
