"""Charging sessions, the next vehicle of a charger and guest modes.

Part of ``SqliteStorageBackend`` (``backend.py``); ``self`` is that object.
"""

from __future__ import annotations

from datetime import datetime


class VehicleStore:
    """Charging sessions, the next vehicle of a charger and guest modes."""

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
