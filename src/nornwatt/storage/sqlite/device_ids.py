"""Everything the database holds about a device, by its id: the inventory
(which ids have data, and what kind of data) and the move of one id's data
to another (``rename_device_data``), all in one transaction.

Part of ``SqliteStorageBackend`` (``backend.py``); ``self`` is that object.

Where both ids have a value for the same key (an hour of history, a day's
override), the one recorded under the new id wins: it was recorded since the
device had its new id.  A measured hour still wins over an imported one.
Plan snapshots keep the old id: they are deleted after a few days, and
reading them does not depend on the devices.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Any

from ._common import _profile_table

#: Tables with one column holding a device id: ``(table, column, what)``;
#: *what* names the kind of data for the user (``stored_kinds``).
_ID_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("history_5m", "device_id", "history"),
    ("history_1h", "device_id", "history"),
    ("ledger_state", "device_id", "battery_costs"),
    ("ledger_history", "device_id", "battery_costs"),
    ("control_execution", "device_id", "execution"),
    ("ev_weekly_plan", "asset_id", "car_plans"),
    ("ev_day_overrides", "asset_id", "car_plans"),
    ("ev_day_type_targets", "asset_id", "car_plans"),
    ("ev_journeys", "asset_id", "car_plans"),
    ("ev_force_charge", "asset_id", "car_plans"),
    ("ev_disabled", "asset_id", "car_plans"),
    ("vehicle_sessions", "charger_id", "sessions"),
    ("vehicle_sessions", "vehicle_id", "sessions"),
    ("charger_next_vehicle", "charger_id", "sessions"),
    ("charger_guest_mode", "charger_id", "sessions"),
    ("self_tests", "device_id", "self_tests"),
    ("alerts", "device_id", "alerts"),
)

#: The prefix of a car as the owner of a day type (``core/ev/day_types``).
_CAR_OWNER = "car:"

#: ``site_values`` key of the last id move, written in its transaction: a
#: move of files interrupted after it is finished on the next start.
DONE_KEY = "device_id_move"


#: Names the stored JSON uses for its own structure (the savings' groups and
#: parts): never taken for a device id there, and no device may be given one.
RESERVED_NAMES = frozenset({
    "batteries", "pv", "battery_wear", "real", "unc", "uncontrolled", "evs", "devices", "wear",
    "position", "forced", "mirrored", "booked", "version", "power", "baseline", "repaired",
    "rebuilt", "pending", "held_since", "tracker", "projection", "stored", "chargers", "guest",
    "household", "car", "device",
})


def rename_json(value: Any, old: str, new: str) -> Any:
    """*value* with the device id *old* renamed to *new*: dict keys and
    string values equal to it (and ``car:<old>``).  Where a dict has both
    keys, the value of *new* wins.  A structural name (``RESERVED_NAMES``)
    is never renamed."""
    if old in RESERVED_NAMES:
        return value
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            name = _renamed_str(key, old, new) if isinstance(key, str) else key
            if name != key and name in value:
                continue  # the new id's own value wins
            out[name] = rename_json(item, old, new)
        return out
    if isinstance(value, list):
        return [rename_json(v, old, new) for v in value]
    if isinstance(value, str):
        return _renamed_str(value, old, new)
    return value


def _renamed_str(value: str, old: str, new: str) -> str:
    if value == old:
        return new
    if value == _CAR_OWNER + old:
        return _CAR_OWNER + new
    return value


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _json_columns(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    """``(table, key column, JSON column)`` of every table holding device ids
    inside JSON: the savings of each comparison profile, the projected
    savings, the profiles' settings and the self-tests' states."""
    tables = _tables(conn)
    profiles = {1}
    if "savings_profiles" in tables:
        profiles |= {int(r[0]) for r in conn.execute("SELECT id FROM savings_profiles")}
    out: list[tuple[str, str, str]] = []
    slot_tables = [_profile_table("savings_slots", p) for p in sorted(profiles)] + ["projected_savings_slots"]
    for table in slot_tables:
        out += [(table, "slot_start", col) for col in ("stored_detail", "components", "detail", "held")]
    for p in sorted(profiles):
        out.append((_profile_table("savings_state", p), "id", "state"))
        out.append((_profile_table("savings_checkpoints", p), "at", "state"))
        out.append((_profile_table("planned_savings", p), "day", "components"))
    out += [
        ("projected_savings_state", "id", "state"),
        ("savings_profiles", "id", "settings"),
        ("self_tests", "id", "state"),
    ]
    present = {t: {r[1] for r in conn.execute(f"PRAGMA table_info({t})")} for t in {o[0] for o in out} & tables}
    return [(t, k, c) for t, k, c in out if t in present and c in present[t]]


def _quoted(old: str) -> str:
    """A LIKE pattern that finds *old* as a JSON string (a key or a value)."""
    escaped = old.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f'%"{escaped}"%'


def _car_quoted(old: str) -> str:
    return _quoted(_CAR_OWNER + old)


def has_device_data_sync(conn: sqlite3.Connection, device_id: str) -> bool:
    """Whether any table holds a row of *device_id*."""
    tables = _tables(conn)
    for table, column, _what in _ID_COLUMNS:
        if table in tables and conn.execute(
                f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (device_id,)).fetchone():
            return True
    return "day_type_entries" in tables and conn.execute(
        "SELECT 1 FROM day_type_entries WHERE owner = ? LIMIT 1", (_CAR_OWNER + device_id,)).fetchone() is not None


def stored_kinds_sync(conn: sqlite3.Connection, device_id: str) -> list[str]:
    """What kinds of data are stored for *device_id* (``_ID_COLUMNS``' names,
    and ``savings`` when a savings slot names it)."""
    tables = _tables(conn)
    kinds: list[str] = []
    for table, column, what in _ID_COLUMNS:
        if what in kinds or table not in tables:
            continue
        if conn.execute(f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (device_id,)).fetchone():
            kinds.append(what)
    if "savings_slots" in tables and conn.execute(
            "SELECT 1 FROM savings_slots WHERE components LIKE ? ESCAPE '\\' OR detail LIKE ? ESCAPE '\\'"
            " LIMIT 1", (_quoted(device_id), _quoted(device_id))).fetchone():
        kinds.append("savings")
    return kinds


def stored_ids_sync(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """Ids every per-device table holds rows for, by table."""
    tables = _tables(conn)
    out: dict[str, set[str]] = {}
    for table, column, _what in _ID_COLUMNS:
        if table not in tables:
            continue
        ids = {str(r[0]) for r in conn.execute(f"SELECT DISTINCT {column} FROM {table}") if r[0] is not None}
        key = table if column in ("device_id", "asset_id") or table != "vehicle_sessions" else f"{table}.{column}"
        out.setdefault(key, set()).update(ids)
    return out


def _move_rows(conn: sqlite3.Connection, table: str, column: str, old: str, new: str) -> int:
    """Rows of *old* to *new*; where *new* has the same key, its row stays."""
    moved = conn.execute(f"UPDATE OR IGNORE {table} SET {column} = ? WHERE {column} = ?", (new, old)).rowcount
    conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (old,))
    return moved


def _move_history_1h(conn: sqlite3.Connection, old: str, new: str) -> int:
    # A measured hour of the old id wins over an hour imported for the new one.
    conn.execute(
        "DELETE FROM history_1h WHERE device_id = ? AND source = 'imported' AND timestamp IN"
        " (SELECT timestamp FROM history_1h WHERE device_id = ?"
        "  AND (source IS NULL OR source <> 'imported'))", (new, old))
    return _move_rows(conn, "history_1h", "device_id", old, new)


def _move_weekly_plan(conn: sqlite3.Connection, old: str, new: str) -> int:
    # A weekly plan is one whole: the one the user set under the new id stays.
    if conn.execute("SELECT 1 FROM ev_weekly_plan WHERE asset_id = ? LIMIT 1", (new,)).fetchone():
        conn.execute("DELETE FROM ev_weekly_plan WHERE asset_id = ?", (old,))
        return 0
    return conn.execute("UPDATE ev_weekly_plan SET asset_id = ? WHERE asset_id = ?", (new, old)).rowcount


def _move_sessions(conn: sqlite3.Connection, old: str, new: str) -> int:
    # A charger has one open session: the new id's, when it has one.
    for column in ("charger_id", "vehicle_id"):
        open_new = conn.execute(
            f"SELECT MIN(started_at) FROM vehicle_sessions WHERE {column} = ? AND ended_at IS NULL",
            (new,)).fetchone()[0]
        if open_new is not None:
            conn.execute(
                f"UPDATE vehicle_sessions SET ended_at = ? WHERE {column} = ? AND ended_at IS NULL",
                (open_new, old))
    moved = conn.execute("UPDATE vehicle_sessions SET charger_id = ? WHERE charger_id = ?", (new, old)).rowcount
    moved += conn.execute("UPDATE vehicle_sessions SET vehicle_id = ? WHERE vehicle_id = ?", (new, old)).rowcount
    return moved


def _move_alerts(conn: sqlite3.Connection, old: str, new: str) -> int:
    rows = conn.execute("SELECT key, since, kind FROM alerts WHERE device_id = ?", (old,)).fetchall()
    for key, since, kind in rows:
        conn.execute("UPDATE OR IGNORE alerts SET key = ?, device_id = ? WHERE key = ? AND since = ?",
                     (f"{kind}.{new}" if key == f"{kind}.{old}" else key, new, key, since))
    conn.execute("DELETE FROM alerts WHERE device_id = ?", (old,))
    return len(rows)


def _move_day_types(conn: sqlite3.Connection, old: str, new: str) -> int:
    moved = _move_rows(conn, "day_type_entries", "owner", _CAR_OWNER + old, _CAR_OWNER + new)
    moved += _move_rows(conn, "day_type_cars", "owner", _CAR_OWNER + old, _CAR_OWNER + new)
    moved += conn.execute("UPDATE day_type_cars SET car = ? WHERE car = ?", (new, old)).rowcount
    moved += conn.execute("UPDATE day_type_calendar SET owner = ? WHERE owner = ?",
                          (_CAR_OWNER + new, _CAR_OWNER + old)).rowcount
    moved += conn.execute("UPDATE day_type_calendar SET car = ? WHERE car = ?", (new, old)).rowcount
    moved += conn.execute("UPDATE charger_next_vehicle SET choice = ? WHERE choice = ?", (new, old)).rowcount
    return moved


def _move_json(conn: sqlite3.Connection, old: str, new: str) -> int:
    moved = 0
    for table, key, column in _json_columns(conn):
        rows = conn.execute(
            f"SELECT {key}, {column} FROM {table} WHERE {column} LIKE ? ESCAPE '\\'"
            f" OR {column} LIKE ? ESCAPE '\\'", (_quoted(old), _car_quoted(old))).fetchall()
        updates = []
        for k, raw in rows:
            try:
                value = json.loads(raw)
            except (TypeError, ValueError):
                continue
            renamed = rename_json(value, old, new)
            if renamed != value:
                updates.append((json.dumps(renamed), k))
        conn.executemany(f"UPDATE {table} SET {column} = ? WHERE {key} = ?", updates)
        moved += len(updates)
    return moved


_SPECIAL: dict[tuple[str, str], Callable[[sqlite3.Connection, str, str], int]] = {
    ("history_1h", "device_id"): _move_history_1h,
    ("ev_weekly_plan", "asset_id"): _move_weekly_plan,
    ("vehicle_sessions", "charger_id"): _move_sessions,
    ("vehicle_sessions", "vehicle_id"): lambda *_: 0,  # with the charger column
    ("alerts", "device_id"): _move_alerts,
}


def rename_device_data_sync(
    conn: sqlite3.Connection, old: str, new: str, site: dict[str, Any] | None = None,
    *, fail_after: str | None = None,
) -> dict[str, int]:
    """Move every row and JSON value of *old* to *new* in one transaction.

    *site*: ``site_values`` to write in the same transaction (the kept device
    state, the marker of the move).  All or nothing: on any error the
    transaction is rolled back and the error raised.  *fail_after*: a table
    after which to fail (tests of an interrupted move).  Returns the rows
    changed per table."""
    if conn.in_transaction:
        conn.commit()
    tables = _tables(conn)
    counts: dict[str, int] = {}
    conn.execute("BEGIN IMMEDIATE")
    try:
        for table, column, _what in _ID_COLUMNS:
            if table not in tables:
                continue
            move = _SPECIAL.get((table, column))
            n = move(conn, old, new) if move is not None else _move_rows(conn, table, column, old, new)
            counts[table] = counts.get(table, 0) + n
            if fail_after == table:
                raise RuntimeError(f"stopped after {table}")
        counts["day_types"] = _move_day_types(conn, old, new)
        counts["json"] = _move_json(conn, old, new)
        if fail_after == "json":
            raise RuntimeError("stopped after json")
        for key, value in (site or {}).items():
            conn.execute(
                "INSERT INTO site_values (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return counts


class DeviceIdStore:
    """The inventory of a device's data and the move to another id."""

    async def _on_connection(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run *fn(conn, …)* on the database's own thread, with nothing else in
        between: other reads and writes of the app wait until it is done."""
        assert self._db is not None
        db = self._db
        return await db._execute(fn, db._conn, *args, **kwargs)  # noqa: SLF001

    async def stored_ids(self) -> dict[str, set[str]]:
        """Ids every per-device table holds rows for, by table (the startup
        check for data without a device)."""
        assert self._db is not None, "Call start() before stored_ids()"
        return await self._on_connection(stored_ids_sync)

    async def has_device_data(self, device_id: str) -> bool:
        return await self._on_connection(has_device_data_sync, device_id)

    async def stored_kinds(self, device_id: str) -> list[str]:
        return await self._on_connection(stored_kinds_sync, device_id)

    async def rename_device_data(
        self, old: str, new: str, site: dict[str, Any] | None = None, *, fail_after: str | None = None,
    ) -> dict[str, int]:
        """``rename_device_data_sync`` on the app's connection, after the open
        history buckets are stored (the open buckets of *old* go along)."""
        assert self._db is not None
        await self.flush()
        self._buckets.pop(old, None)
        self._last_seen.pop(old, None)
        await self._db.commit()
        return await self._on_connection(rename_device_data_sync, old, new, site, fail_after=fail_after)
