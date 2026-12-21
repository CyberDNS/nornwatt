"""Reading the selected Home Assistant calendars into day types.

``CalendarSync`` reads every selected calendar through Home Assistant's
generic ``calendar.get_events`` service (calendars are never written), maps
the events with the user's rules (``core/ev/calendar_source``) and stores the
matches (``storage/sqlite`` ``day_type_calendar``), which the day-type
resolver uses (``core/ev/day_types``).

* At start-up, every ``read_interval_min`` and on "read now".  A calendar
  whose owner or whose rules changed since its matches were made (its
  ``fingerprint``) is read as far back as it gives events, and its whole
  history is replaced; otherwise a window of recent and upcoming days is.
* A calendar that cannot be read (an error, the entity is gone) keeps the
  day types it gave before, and raises the ``calendar_unreadable`` alert
  (``core/health``) until its next successful read.

``mount_calendar_api`` adds the setup help to the API: the calendars Home
Assistant has, the title suggestions and the preview of a rule, which read
Home Assistant live and keep nothing.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ..core.ev import public_holidays
from ..core.ev.calendar_source import (
    RULE_KIND_LABELS,
    RULE_KINDS,
    CalendarEvent,
    CalendarsCfg,
    calendar_matches,
    parse_events,
    preview,
    rule_problem,
    suggested_rule,
    title_suggestions,
)
from ..core.ev.day_types import (
    DAY_TYPE_LABELS,
    DAY_TYPES,
    HOUSEHOLD,
    CalendarMatch,
    person_owner,
)

if TYPE_CHECKING:
    from . import Application

_log = logging.getLogger(__name__)

#: A regular read covers these days back and ahead.
WINDOW_BACK_DAYS = 14
WINDOW_AHEAD_DAYS = 120
#: One ``get_events`` call asks for at most this many days.
CHUNK_DAYS = 180
#: The full read goes back until this many chunks in a row are empty, at most
#: ``HISTORY_MAX_DAYS``.
EMPTY_CHUNKS_TO_STOP = 4
HISTORY_MAX_DAYS = 10 * 366
#: The setup help (suggestions, preview) reads these days back and ahead.
SCAN_BACK_DAYS = 365
SCAN_AHEAD_DAYS = 120
PREVIEW_BACK_DAYS = 90
PREVIEW_AHEAD_DAYS = 90
#: After a failed read, try again after this long.
RETRY_S = 300.0
_CALL_TIMEOUT_S = 60.0


class CalendarReadError(Exception):
    """A calendar could not be read."""


@dataclass
class CalendarStatus:
    """How the last read of one calendar went."""

    entity: str
    name: str = ""
    last_ok: str | None = None
    error: str | None = None
    error_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"entity": self.entity, "name": self.name or self.entity, "last_ok": self.last_ok,
                "error": self.error, "error_at": self.error_at}


class CalendarSync:
    """Reads the selected calendars into day types (see the module)."""

    def __init__(self, app: Application) -> None:
        self._app = app
        self.cfg = CalendarsCfg()
        self.status: dict[str, CalendarStatus] = {}
        self._fingerprints: dict[str, str | None] = {}
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()
        self._last_read = 0.0

    # -- configuration -----------------------------------------------------

    async def configure(self, cfg: CalendarsCfg) -> None:
        """Take a (new) configuration: forget calendars no longer selected and
        load the stored matches into the resolver."""
        self.cfg = cfg
        storage = self._app._storage
        keep = {s.entity for s in cfg.sources}
        await storage.remove_calendars(keep)
        reads = await storage.load_calendar_reads()
        self._fingerprints = {e: (reads.get(e) or {}).get("fingerprint") for e in keep}
        self.status = {
            e: CalendarStatus(e, self.status.get(e, CalendarStatus(e)).name,
                              (reads.get(e) or {}).get("last_ok"),
                              (reads.get(e) or {}).get("last_error"),
                              (reads.get(e) or {}).get("error_at"))
            for e in keep
        }
        self._app._apply_calendar_matches(await storage.load_calendar_matches(), replan=False)

    @property
    def tz(self) -> tzinfo:
        return self._app._house_tz()

    def cars(self) -> dict[str, str]:
        """Car id → its configured name, for cars named in events."""
        return {a.asset_id: a.label for a in self._app._ev_assets
                if not a.asset_id.startswith("guest@")}

    def unreadable(self) -> list[CalendarStatus]:
        return [s for s in self.status.values() if s.error]

    # -- the loop ------------------------------------------------------------

    def request(self) -> None:
        """Read soon (a change or "read now")."""
        self._wake.set()

    async def run(self) -> None:
        """Read at once, then every ``read_interval_min`` (sooner after a
        failure, or when asked)."""
        while True:
            if self.cfg.active:
                try:
                    await self.read_all()
                except Exception:  # noqa: BLE001 — never stop the loop
                    _log.exception("Reading the calendars failed")
            wait = self.cfg.read_interval_min * 60.0
            if self.unreadable():
                wait = min(wait, RETRY_S)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=wait)
            except TimeoutError:
                pass

    async def read_all(self, *, full: bool = False) -> dict[str, Any]:
        """Read every selected calendar; *full*: its whole history."""
        async with self._lock:
            return await self._read_all(full)

    async def _read_all(self, full: bool) -> dict[str, Any]:
        ha = self._app.ha_client()
        today = datetime.now(self.tz).date()
        window = (today - timedelta(days=WINDOW_BACK_DAYS), today + timedelta(days=WINDOW_AHEAD_DAYS))
        events: dict[str, list[CalendarEvent]] = {}
        spans: dict[str, tuple[date | None, date | None]] = {}
        now = datetime.now(UTC)
        names = await self._names()
        for source in self.cfg.sources:
            entity = source.entity
            status = self.status.setdefault(entity, CalendarStatus(entity))
            status.name = names.get(entity, status.name)
            deep = full or self._fingerprints.get(entity) != self.cfg.fingerprint(entity)
            try:
                if ha is None:
                    raise CalendarReadError("Home Assistant is not connected")
                if entity not in names:
                    raise CalendarReadError("the calendar is not in Home Assistant (any more)")
                if deep:
                    events[entity] = await self._history(entity, today)
                    spans[entity] = (None, None)
                else:
                    events[entity] = await self.fetch(entity, *window)
                    spans[entity] = window
            except Exception as exc:  # noqa: BLE001 — the calendar keeps its day types
                text = str(exc) or type(exc).__name__
                if status.error is None:
                    _log.warning("Calendar %s cannot be read: %s", entity, text)
                status.error, status.error_at = text, now.isoformat()
                await self._app._storage.set_calendar_read(entity, error=text, error_at=now)
        found = calendar_matches(events, self.cfg, self.tz, people=self._app._day_types.people,
                                 cars=self.cars())
        for entity, matches in found.items():
            start, end = spans[entity]
            fingerprint = self.cfg.fingerprint(entity) if start is None else None
            await self._app._storage.replace_calendar_matches(entity, matches, start, end)
            await self._app._storage.set_calendar_read(entity, fingerprint=fingerprint, ok_at=now)
            if fingerprint is not None:
                self._fingerprints[entity] = fingerprint
            status = self.status[entity]
            if status.error:
                _log.info("Calendar %s is readable again", entity)
            status.error = status.error_at = None
            status.last_ok = now.isoformat()
        self._last_read = time.monotonic()
        changed = self._app._apply_calendar_matches(
            await self._app._storage.load_calendar_matches(), replan=True)
        return {"read": sorted(found), "changed": changed,
                "calendars": [s.to_dict() for s in self.status.values()]}

    async def _names(self) -> dict[str, str]:
        """Every calendar entity of Home Assistant → its name; {} when Home
        Assistant cannot be asked."""
        ha = self._app.ha_client()
        if ha is None:
            return {}
        try:
            entities = await ha.list_entities()
        except Exception as exc:  # noqa: BLE001
            _log.debug("Home Assistant entities not readable: %s", exc)
            return {}
        return {e["entity_id"]: e.get("name") or e["entity_id"] for e in entities
                if e["entity_id"].startswith("calendar.")}

    # -- reading -------------------------------------------------------------

    async def fetch(self, entity: str, first: date, last: date) -> list[CalendarEvent]:
        """The events of *entity* from *first* to *last* (local dates, both
        included), in calls of at most ``CHUNK_DAYS`` days."""
        out: list[CalendarEvent] = []
        start = first
        while start <= last:
            end = min(last, start + timedelta(days=CHUNK_DAYS - 1))
            out += await self._call(entity, start, end + timedelta(days=1))
            start = end + timedelta(days=1)
        return _unique(out)

    async def _history(self, entity: str, today: date) -> list[CalendarEvent]:
        """Everything *entity* gives: back in chunks until several in a row
        are empty (or ``HISTORY_MAX_DAYS``), and ahead as far as a regular
        read goes."""
        out = await self.fetch(entity, today - timedelta(days=WINDOW_BACK_DAYS),
                               today + timedelta(days=WINDOW_AHEAD_DAYS))
        end = today - timedelta(days=WINDOW_BACK_DAYS)
        empty = 0
        while empty < EMPTY_CHUNKS_TO_STOP and (today - end).days < HISTORY_MAX_DAYS:
            start = end - timedelta(days=CHUNK_DAYS)
            chunk = await self._call(entity, start, end)
            empty = 0 if chunk else empty + 1
            out += chunk
            end = start
        return _unique(out)

    async def _call(self, entity: str, start: date, end: date) -> list[CalendarEvent]:
        """One ``calendar.get_events`` call from local midnight of *start* to
        local midnight of *end*."""
        tz = self.tz
        ha = self._app.ha_client()
        if ha is None:
            raise CalendarReadError("Home Assistant is not connected")
        body = {
            "entity_id": entity,
            "start_date_time": datetime(start.year, start.month, start.day, tzinfo=tz).isoformat(),
            "end_date_time": datetime(end.year, end.month, end.day, tzinfo=tz).isoformat(),
        }
        response = await ha.call_service_with_response("calendar", "get_events", body,
                                                       timeout=_CALL_TIMEOUT_S)
        return parse_events(response, entity, tz)

    async def live_events(self, entities: Sequence[str], back: int, ahead: int) -> tuple[
            list[CalendarEvent], dict[str, str]]:
        """The events of *entities* around today, read now (setup help);
        and the calendars that could not be read, with why."""
        today = datetime.now(self.tz).date()
        events: list[CalendarEvent] = []
        errors: dict[str, str] = {}
        for entity in entities:
            try:
                events += await self.fetch(entity, today - timedelta(days=back),
                                           today + timedelta(days=ahead))
            except Exception as exc:  # noqa: BLE001
                errors[entity] = str(exc) or type(exc).__name__
        return events, errors


def _unique(events: list[CalendarEvent]) -> list[CalendarEvent]:
    """One calendar's events without those two chunks both returned."""
    seen: set[tuple[str, str, str]] = set()
    out = []
    for e in events:
        if e.key not in seen:
            seen.add(e.key)
            out.append(e)
    return out


def matches_changed(before: Sequence[CalendarMatch], after: Sequence[CalendarMatch]) -> bool:
    return sorted(map(repr, before)) != sorted(map(repr, after))


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


class PreviewBody(BaseModel):
    rule: dict[str, Any]
    calendars: list[str] | None = None   # default: the rule's, else every selected one


class DayCarBody(BaseModel):
    owner: str                           # person:<id> or household
    date: str                            # YYYY-MM-DD
    car: str | None = None               # None: back to the calendar's car


def _selected(app: Application, wanted: Sequence[str] | None) -> list[str]:
    sync = app._calendar_sync
    entities = [e for e in (wanted or []) if e.startswith("calendar.")]
    return entities or [s.entity for s in sync.cfg.sources]


def mount_calendar_api(api: FastAPI, app: Application) -> None:
    """The setup help and the "read now" of the calendar sources."""

    @api.get("/api/calendar/sources")
    async def calendar_sources() -> dict:
        """The calendars Home Assistant has, which are selected and their
        owners, the rules in order, and how each calendar's last read went."""
        sync = app._calendar_sync
        names = await sync._names()
        selected = {s.entity: s.owner for s in sync.cfg.sources}
        raw = app._cfg.calendars if isinstance(app._cfg.calendars, Mapping) else {}
        return {
            "connected": app.ha_client() is not None,
            "calendars": [
                {"entity": e, "name": names.get(e, e), "selected": e in selected,
                 "owner": selected.get(e), "in_home_assistant": e in names,
                 **({"status": sync.status[e].to_dict()} if e in sync.status else {})}
                for e in sorted(set(names) | set(selected))
            ],
            "owners": [{"owner": person_owner(p.id), "id": p.id, "label": p.display}
                       for p in app._day_types.people]
                      + [{"owner": HOUSEHOLD, "id": HOUSEHOLD, "label": "Household"}],
            "cars": [{"id": cid, "label": name} for cid, name in sync.cars().items()],
            "rules": [
                {**r, "index": i, "problem": rule_problem(r) if isinstance(r, Mapping) else "invalid"}
                for i, r in enumerate(raw.get("rules") or [])
            ],
            "ignored_titles": list(raw.get("ignored_titles") or []),
            "day_types": [{"type": t, "label": DAY_TYPE_LABELS[t]} for t in DAY_TYPES],
            "rule_kinds": [{"kind": k, "label": RULE_KIND_LABELS[k]} for k in RULE_KINDS],
        }

    @api.get("/api/calendar/holiday-places")
    async def holiday_places(lang: str = public_holidays.DEFAULT_LOCALE) -> dict:
        """The countries with public holidays and their regions, by name in
        *lang* where the names exist (else English), for the People form."""
        return {
            "locale": lang,
            "countries": [
                {"code": code, "name": name,
                 "regions": [{"code": r, "name": n} for r, n in public_holidays.regions(code, lang).items()]}
                for code, name in public_holidays.countries(lang).items()
            ],
        }

    @api.get("/api/calendar/holiday-preview")
    async def holiday_preview(country: str | None = None, region: str | None = None,
                              lang: str = public_holidays.DEFAULT_LOCALE, count: int = 5) -> dict:
        """The next public holidays of *country* / *region* (as the form holds
        them, not saved yet), at most a year ahead, and what is wrong with them."""
        country = (country or "").strip().upper() or None
        region = (region or "").strip() or None
        today = datetime.now(app._house_tz()).date()
        code = public_holidays.country_code(country)
        region_code = public_holidays.region_code(country, region)
        return {
            "country": country,
            "country_name": public_holidays.country_name(country, lang) if code else None,
            "region": region,
            "region_code": region_code,
            "region_name": public_holidays.region_name(country, region, lang)
            if country and region_code else None,
            "problem": public_holidays.problem(country, region),
            "holidays": [
                {"date": d.isoformat(), "name": name}
                for d, name in public_holidays.next_holidays(
                    country, region, today, count=max(1, min(count, 20)), locale=lang)
            ],
        }

    @api.get("/api/calendar/suggestions")
    async def calendar_suggestions(calendars: str | None = None, include_ignored: bool = False) -> dict:
        """The titles that occur repeatedly in the calendars (comma-separated
        entities; default: the selected ones) over the last year and the
        coming months, most frequent first, each event counted once."""
        sync = app._calendar_sync
        entities = _selected(app, calendars.split(",") if calendars else None)
        events, errors = await sync.live_events(entities, SCAN_BACK_DAYS, SCAN_AHEAD_DAYS)
        found = title_suggestions(events, sync.cfg, include_ignored=include_ignored)
        return {"calendars": entities, "errors": errors, "events": len(events),
                "suggestions": found}

    @api.post("/api/calendar/suggestions/rule")
    async def calendar_suggested_rule(body: dict[str, Any]) -> dict:
        """The simple rule a suggestion (``suggestion``) becomes with a day type."""
        day_type = body.get("day_type")
        if day_type not in DAY_TYPES or not isinstance(body.get("suggestion"), Mapping):
            raise HTTPException(400, "suggestion and a known day_type are needed")
        return suggested_rule(body["suggestion"], day_type)

    @api.post("/api/calendar/preview")
    async def calendar_preview(body: PreviewBody) -> dict:
        """The recent and upcoming events *rule* (as the config writes it)
        would match, read now; ``problem`` says why the rule cannot work."""
        problem = rule_problem(body.rule)
        if problem is not None:
            return {"problem": problem, "matches": [], "errors": {}}
        sync = app._calendar_sync
        own = body.rule.get("calendar")
        entities = [own] if own else _selected(app, body.calendars)
        events, errors = await sync.live_events(entities, PREVIEW_BACK_DAYS, PREVIEW_AHEAD_DAYS)
        return {"problem": None, "matches": preview(body.rule, events, sync.tz), "errors": errors,
                "from": (datetime.now(sync.tz).date() - timedelta(days=PREVIEW_BACK_DAYS)).isoformat(),
                "to": (datetime.now(sync.tz).date() + timedelta(days=PREVIEW_AHEAD_DAYS)).isoformat()}

    @api.post("/api/calendar/read")
    async def calendar_read(full: bool = False) -> dict:
        """Read the selected calendars now (*full*: their whole history)."""
        sync = app._calendar_sync
        if not sync.cfg.active:
            raise HTTPException(400, "No calendar is selected")
        return await sync.read_all(full=full)

    @api.put("/api/calendar/car")
    async def calendar_day_car(body: DayCarBody) -> dict:
        """Pick the car one person's or the household's day applies to (null:
        back to the calendar's)."""
        try:
            day = date.fromisoformat(body.date)
        except ValueError as exc:
            raise HTTPException(400, f"Invalid date {body.date!r}") from exc
        owners = {person_owner(p.id) for p in app._day_types.people} | {HOUSEHOLD}
        if body.owner not in owners:
            raise HTTPException(404, f"Unknown owner {body.owner!r}")
        cars = app._calendar_sync.cars()
        if body.car is not None and body.car not in cars:
            raise HTTPException(404, f"Unknown car {body.car!r}")
        await app._set_day_car(body.owner, day, body.car)
        return {"status": "ok", "owner": body.owner, "date": day.isoformat(), "car": body.car}
