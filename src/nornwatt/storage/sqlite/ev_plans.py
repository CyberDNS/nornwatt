"""What the user set for the cars: weekly plans, day overrides, day-type targets, journeys, force charge, disabled chargepoints.

Part of ``SqliteStorageBackend`` (``backend.py``); ``self`` is that object.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from ...core.ev.day_types import DayTypeTarget
from ...core.ev.journeys import JourneyEntry
from ...core.ev.models import EvDayOverride, EvWeeklyTarget

_UPSERT_EV_WEEKLY_ROW = """
INSERT INTO ev_weekly_plan (asset_id, weekday, enabled, target_soc_pct, target_by)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(asset_id, weekday) DO UPDATE SET
    enabled        = excluded.enabled,
    target_soc_pct = excluded.target_soc_pct,
    target_by      = excluded.target_by
"""

_LOAD_ALL_EV_WEEKLY = "SELECT asset_id, weekday, enabled, target_soc_pct, target_by FROM ev_weekly_plan"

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

_UPSERT_EV_FORCE_CHARGE = """
INSERT INTO ev_force_charge (asset_id, target_soc_pct, created_at)
VALUES (?, ?, ?)
ON CONFLICT(asset_id) DO UPDATE SET
    target_soc_pct = excluded.target_soc_pct,
    created_at     = excluded.created_at
"""

_DELETE_EV_FORCE_CHARGE = "DELETE FROM ev_force_charge WHERE asset_id = ?"

_LOAD_ALL_EV_FORCE_CHARGE = "SELECT asset_id, target_soc_pct FROM ev_force_charge"

_UPSERT_EV_DISABLED = """
INSERT INTO ev_disabled (asset_id, created_at) VALUES (?, ?)
ON CONFLICT(asset_id) DO NOTHING
"""

_DELETE_EV_DISABLED = "DELETE FROM ev_disabled WHERE asset_id = ?"

_LOAD_ALL_EV_DISABLED = "SELECT asset_id FROM ev_disabled"


class EvPlanStore:
    """What the user set for the cars: weekly plans, day overrides, day-type targets, journeys, force charge, disabled chargepoints."""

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
