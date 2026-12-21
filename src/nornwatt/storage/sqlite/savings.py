"""Savings slots, checkpoints and state per comparison profile, the profiles, planned savings, power-charge state.

Part of ``SqliteStorageBackend`` (``backend.py``); ``self`` is that object.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from ...core.savings import SavingsSlot, SlotCorrection
from ...core.savings.profiles import FIRST_PROFILE
from ._common import _profile_table, _utc_iso
from .schema import _PROFILE_TABLES, _PROJECTED

SAVINGS_KEEP_DAYS = 400
"""Savings slots are kept this long (the dashboard's longest range is 1 y)."""


def _slots_table(projected: bool, profile: int = FIRST_PROFILE) -> str:
    return _PROJECTED if projected else _profile_table("savings_slots", profile)


class SavingsStore:
    """Savings slots, checkpoints and state per comparison profile, the profiles, planned savings, power-charge state."""

    # ------------------------------------------------------------------
    # Savings accounting
    # ------------------------------------------------------------------

    async def save_savings_slot(
        self, slot: SavingsSlot, projected: bool = False, profile: int = FIRST_PROFILE,
    ) -> None:
        """Persist the result of one accounting slot of comparison profile
        *profile* (*projected*: of the projected house, see
        core/savings/projection.py)."""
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
    # Comparison profiles (core/savings/profiles.py)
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
