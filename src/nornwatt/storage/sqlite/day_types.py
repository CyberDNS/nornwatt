"""Day types: entries by hand, calendar matches and reads, the car of a day.

Part of ``SqliteStorageBackend`` (``backend.py``); ``self`` is that object.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from ...core.ev.day_types import CalendarMatch

_UPSERT_DAY_TYPE_ENTRY = """
INSERT INTO day_type_entries (owner, date, day_type) VALUES (?, ?, ?)
ON CONFLICT(owner, date) DO UPDATE SET day_type = excluded.day_type
"""


class DayTypeStore:
    """Day types: entries by hand, calendar matches and reads, the car of a day."""

    # ------------------------------------------------------------------
    # Day types (``core/ev/day_types``)
    # ------------------------------------------------------------------

    async def set_day_types(self, owner: str, days: dict[date, str | None]) -> None:
        """Set (a type) or remove (None) the day type of *owner* on each date."""
        assert self._db is not None, "Call start() before set_day_types()"
        for day, day_type in days.items():
            if day_type:
                await self._db.execute(_UPSERT_DAY_TYPE_ENTRY, (owner, day.isoformat(), day_type))
            else:
                await self._db.execute("DELETE FROM day_type_entries WHERE owner = ? AND date = ?",
                                       (owner, day.isoformat()))
        await self._db.commit()

    async def load_day_types(self) -> dict[str, dict[date, str]]:
        """Every entry: owner → date → day type."""
        assert self._db is not None, "Call start() before load_day_types()"
        async with self._db.execute("SELECT owner, date, day_type FROM day_type_entries") as cursor:
            rows = await cursor.fetchall()
        out: dict[str, dict[date, str]] = {}
        for owner, date_str, day_type in rows:
            out.setdefault(str(owner), {})[date.fromisoformat(date_str)] = str(day_type)
        return out

    async def replace_calendar_matches(
        self, calendar: str, matches: list[CalendarMatch],
        start: date | None = None, end: date | None = None,
    ) -> None:
        """Replace *calendar*'s matches from *start* to *end* (both included;
        None: unbounded) by *matches*."""
        assert self._db is not None, "Call start() before replace_calendar_matches()"
        sql, args = "DELETE FROM day_type_calendar WHERE calendar = ?", [calendar]
        if start is not None:
            sql += " AND date >= ?"
            args.append(start.isoformat())
        if end is not None:
            sql += " AND date <= ?"
            args.append(end.isoformat())
        await self._db.execute(sql, args)
        await self._db.executemany(
            "INSERT INTO day_type_calendar (calendar, owner, date, rule, day_type, title, car, start,"
            ' "end") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            [(calendar, m.owner, m.date.isoformat(), m.rule, m.day_type, m.title, m.car, m.start,
              m.end)
             for m in matches if (start is None or m.date >= start) and (end is None or m.date <= end)],
        )
        await self._db.commit()

    async def remove_calendars(self, keep: set[str]) -> None:
        """Forget the matches and read state of every calendar not in *keep*
        (no longer selected)."""
        assert self._db is not None, "Call start() before remove_calendars()"
        marks = ",".join("?" * len(keep)) or "''"
        await self._db.execute(f"DELETE FROM day_type_calendar WHERE calendar NOT IN ({marks})", list(keep))
        await self._db.execute(f"DELETE FROM calendar_reads WHERE calendar NOT IN ({marks})", list(keep))
        await self._db.commit()

    async def load_calendar_matches(self) -> list[CalendarMatch]:
        assert self._db is not None, "Call start() before load_calendar_matches()"
        async with self._db.execute(
            'SELECT calendar, owner, date, rule, day_type, title, car, start, "end"'
            " FROM day_type_calendar"
        ) as cursor:
            rows = await cursor.fetchall()
        return [CalendarMatch(owner=str(owner), date=date.fromisoformat(d), day_type=str(dt),
                              rule=int(rule), calendar=str(cal), title=str(title),
                              car=str(car) if car else None, start=str(st) if st else None,
                              end=str(en) if en else None)
                for cal, owner, d, rule, dt, title, car, st, en in rows]

    async def set_calendar_read(
        self, calendar: str, *, fingerprint: str | None = None, ok_at: datetime | None = None,
        error: str | None = None, error_at: datetime | None = None,
    ) -> None:
        """Record a read of *calendar*: a success (*ok_at*, clears the error;
        *fingerprint* when it was a full read) or a failure (*error*)."""
        assert self._db is not None, "Call start() before set_calendar_read()"
        await self._db.execute(
            "INSERT INTO calendar_reads (calendar) VALUES (?) ON CONFLICT(calendar) DO NOTHING",
            (calendar,))
        if ok_at is not None:
            await self._db.execute(
                "UPDATE calendar_reads SET last_ok = ?, last_error = NULL, error_at = NULL"
                " WHERE calendar = ?", (ok_at.isoformat(), calendar))
        if fingerprint is not None:
            await self._db.execute("UPDATE calendar_reads SET fingerprint = ? WHERE calendar = ?",
                                   (fingerprint, calendar))
        if error is not None:
            await self._db.execute(
                "UPDATE calendar_reads SET last_error = ?, error_at = ? WHERE calendar = ?",
                (error, (error_at or datetime.now(timezone.utc)).isoformat(), calendar))
        await self._db.commit()

    async def load_calendar_reads(self) -> dict[str, dict[str, Any]]:
        """calendar → ``{fingerprint, last_ok, last_error, error_at}``."""
        assert self._db is not None, "Call start() before load_calendar_reads()"
        async with self._db.execute(
            "SELECT calendar, fingerprint, last_ok, last_error, error_at FROM calendar_reads"
        ) as cursor:
            rows = await cursor.fetchall()
        return {str(c): {"fingerprint": f, "last_ok": ok, "last_error": err, "error_at": at}
                for c, f, ok, err, at in rows}

    async def set_day_type_car(self, owner: str, day: date, car: str | None) -> None:
        """Pick the car of *owner*'s day (None: back to the calendar's)."""
        assert self._db is not None, "Call start() before set_day_type_car()"
        if car:
            await self._db.execute(
                "INSERT INTO day_type_cars (owner, date, car) VALUES (?, ?, ?)"
                " ON CONFLICT(owner, date) DO UPDATE SET car = excluded.car",
                (owner, day.isoformat(), car))
        else:
            await self._db.execute("DELETE FROM day_type_cars WHERE owner = ? AND date = ?",
                                   (owner, day.isoformat()))
        await self._db.commit()

    async def load_day_type_cars(self) -> dict[str, dict[date, str]]:
        assert self._db is not None, "Call start() before load_day_type_cars()"
        async with self._db.execute("SELECT owner, date, car FROM day_type_cars") as cursor:
            rows = await cursor.fetchall()
        out: dict[str, dict[date, str]] = {}
        for owner, d, car in rows:
            out.setdefault(str(owner), {})[date.fromisoformat(d)] = str(car)
        return out
