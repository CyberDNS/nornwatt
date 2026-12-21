"""Plan snapshots with their inputs, the forecast archive and the execution log.

Part of ``SqliteStorageBackend`` (``backend.py``); ``self`` is that object.
"""

from __future__ import annotations

import zlib
from datetime import date, datetime

from ...core.execution_log import ExecutionSlot
from ...core.forecast_archive import ForecastHour
from ...core.models import EnergyPlan
from ._common import _utc_iso


def encode_plan(plan: EnergyPlan) -> bytes:
    """A plan as it is stored in ``plan_snapshots.plan``."""
    return zlib.compress(plan.model_dump_json().encode(), 6)


def decode_plan(blob: bytes) -> EnergyPlan:
    """The plan of a stored ``plan_snapshots.plan``."""
    return EnergyPlan.model_validate_json(zlib.decompress(blob))


class PlanStore:
    """Plan snapshots with their inputs, the forecast archive and the execution log."""

    async def save_plan_snapshot(
        self, plan: EnergyPlan, day_ahead: bool = False, inputs: bytes | None = None
    ) -> None:
        """Persist *plan*; ``day_ahead=True`` marks it as a day-ahead plan.
        *inputs*: the optimizer's inputs it was made from, compressed
        (``replay.inputs.compress``)."""
        assert self._db is not None, "Call start() before save_plan_snapshot()"
        blob = encode_plan(plan)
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
        return decode_plan(row[0])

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
