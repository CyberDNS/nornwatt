"""Day types from Home Assistant calendars: rules that map events to day types.

The user selects calendars (``calendars.sources``), each with an owner (a
person or the household), and maps their events to day types with an ordered
list of rules (``calendars.rules``).  Nothing about titles is built in: the
rules are the user's, made from a scan of the titles that occur in their own
calendars (``title_suggestions``).

Rule kinds (``RULE_KINDS``):

* ``equals``: the title is the rule's title (the simple rule);
* ``contains`` / ``starts_with``: the title contains / starts with it;
* ``regex``: the title matches a regular expression (``re.search``);
* ``calendar``: every event of the rule's calendar, whatever its title.

Titles are compared after ``normalize_title``: Unicode NFKC, case folded,
surrounding and repeated whitespace removed, so any language or script works.

An event that no rule matches is ignored.  A matched event gives a
``CalendarMatch`` per date it covers (``event_dates``): all-day and multi-day
events cover each local date from the start up to the exclusive end, a timed
event each local date it touches.  Inside a multi-day event, home office and
a day off apply only to the person's working weekdays that are not public
holidays; away and a journey apply to every day.

Where several rules match the same owner and date, the rule highest in the
list wins (``DayTypeResolver`` sorts the matches by ``rule``).  Only what the
day type needs is kept: owner, date, day type, car, the title, the calendar,
the rule and the start and end of a timed event; never the description, the location
or attendees.  Nothing here does I/O (``server/calendars.py`` reads).
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any

from .day_types import (
    AWAY,
    DAY_OFF,
    DAY_TYPES,
    HOME_OFFICE,
    HOUSEHOLD,
    JOURNEY,
    CalendarMatch,
    Person,
    label,
    person_owner,
    public_holiday,
)

EQUALS = "equals"
CONTAINS = "contains"
STARTS_WITH = "starts_with"
REGEX = "regex"
WHOLE_CALENDAR = "calendar"

RULE_KINDS: tuple[str, ...] = (EQUALS, CONTAINS, STARTS_WITH, REGEX, WHOLE_CALENDAR)
RULE_KIND_LABELS: dict[str, str] = {
    EQUALS: "Title is",
    CONTAINS: "Title contains",
    STARTS_WITH: "Title starts with",
    REGEX: "Title matches the regular expression",
    WHOLE_CALENDAR: "Every event in the calendar",
}

#: Longest regular expression accepted (titles are short and come from outside).
MAX_PATTERN_LENGTH = 200
#: Only this much of a title is matched.
MAX_TITLE_LENGTH = 500
#: Day types that a multi-day event sets only on the owner's working days.
WORKING_DAYS_ONLY: frozenset[str] = frozenset({HOME_OFFICE, DAY_OFF})
#: Day types whose timed event keeps its start (the departure).
KEEPS_START: frozenset[str] = frozenset({AWAY, JOURNEY})
#: A title is suggested from this many events on.
SUGGEST_MIN_COUNT = 2

DEFAULT_READ_INTERVAL_MIN = 60


def normalize_title(title: Any) -> str:
    """*title* as rules compare it: NFKC, case folded, whitespace collapsed."""
    text = unicodedata.normalize("NFKC", str(title or ""))[:MAX_TITLE_LENGTH]
    return " ".join(text.casefold().split())


def _regex_text(title: Any) -> str:
    """*title* as a regular expression sees it: NFKC, whitespace collapsed,
    case kept (the expression is matched ignoring case)."""
    return " ".join(unicodedata.normalize("NFKC", str(title or ""))[:MAX_TITLE_LENGTH].split())


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CalendarSourceCfg:
    """A selected calendar and whose days it describes."""

    entity: str
    owner: str
    """``person:<id>`` or ``household``."""


@dataclass(frozen=True)
class CalendarRule:
    """One rule of the ordered list; *index* is its place (0 = highest)."""

    index: int
    kind: str
    day_type: str
    title: str = ""
    calendar: str | None = None
    """The calendar entity the rule is for; None: every selected calendar."""
    car: str | None = None
    """The car the day type applies to by default."""
    _pattern: re.Pattern[str] | None = field(default=None, compare=False, repr=False)

    def matches(self, title: str, calendar: str) -> bool:
        if self.calendar and self.calendar != calendar:
            return False
        if self.kind == WHOLE_CALENDAR:
            return True
        if self.kind == REGEX:
            return self._pattern is not None and self._pattern.search(_regex_text(title)) is not None
        wanted, text = normalize_title(self.title), normalize_title(title)
        if not wanted:
            return False
        if self.kind == EQUALS:
            return text == wanted
        if self.kind == CONTAINS:
            return wanted in text
        if self.kind == STARTS_WITH:
            return text.startswith(wanted)
        return False

    def describe(self) -> str:
        """``Title contains "x" → Home office``."""
        what = RULE_KIND_LABELS.get(self.kind, self.kind)
        cond = what if self.kind == WHOLE_CALENDAR else f'{what} "{self.title}"'
        return f"{cond} → {label(self.day_type)}"


@dataclass(frozen=True)
class CalendarsCfg:
    """The ``calendars:`` section."""

    sources: tuple[CalendarSourceCfg, ...] = ()
    rules: tuple[CalendarRule, ...] = ()
    ignored_titles: frozenset[str] = frozenset()
    """Normalised titles the user said mean nothing (hidden from suggestions)."""
    read_interval_min: float = DEFAULT_READ_INTERVAL_MIN

    @property
    def active(self) -> bool:
        return bool(self.sources)

    def owner_of(self, entity: str) -> str | None:
        return next((s.owner for s in self.sources if s.entity == entity), None)

    def fingerprint(self, entity: str) -> str:
        """What a calendar's stored matches depend on: its owner and the
        rules.  A change asks for a full read of its history."""
        rules = [(r.kind, r.title, r.calendar, r.day_type, r.car) for r in self.rules]
        return repr((self.owner_of(entity), rules))


def owner_key(raw: Any) -> str:
    """The configured owner (a person id or ``household``) as a day-type owner."""
    text = str(raw or "").strip()
    return HOUSEHOLD if text in ("", HOUSEHOLD) else person_owner(text)


def rule_problem(raw: Mapping[str, Any]) -> str | None:
    """What is wrong with one configured rule, or None."""
    kind = raw.get("match") or EQUALS
    if kind not in RULE_KINDS:
        return f"unknown match {kind!r} (one of {', '.join(RULE_KINDS)})"
    if raw.get("day_type") not in DAY_TYPES:
        return f"unknown day type {raw.get('day_type')!r} (one of {', '.join(DAY_TYPES)})"
    title = str(raw.get("title") or "")
    if kind == WHOLE_CALENDAR:
        if not raw.get("calendar"):
            return "a rule for every event in a calendar needs the calendar"
        return None
    if not title.strip():
        return "the rule needs a title to match"
    if kind == REGEX:
        if len(title) > MAX_PATTERN_LENGTH:
            return f"the regular expression is longer than {MAX_PATTERN_LENGTH} characters"
        try:
            re.compile(title)
        except re.error as exc:
            return f"the regular expression {title!r} is not valid: {exc}"
    return None


def parse_rule(index: int, raw: Mapping[str, Any]) -> CalendarRule | None:
    """One rule of the configuration; None when it is not valid."""
    if rule_problem(raw) is not None:
        return None
    kind = str(raw.get("match") or EQUALS)
    title = str(raw.get("title") or "")
    pattern = re.compile(title, re.IGNORECASE) if kind == REGEX else None
    return CalendarRule(
        index=index, kind=kind, day_type=str(raw["day_type"]), title=title,
        calendar=str(raw.get("calendar") or "").strip() or None,
        car=str(raw.get("car") or "").strip() or None, _pattern=pattern,
    )


def parse_calendars(raw: Any) -> CalendarsCfg:
    """The ``calendars:`` section; bad entries are skipped (the loader reports
    them, ``rules_errors``)."""
    if not isinstance(raw, Mapping):
        return CalendarsCfg()
    sources: list[CalendarSourceCfg] = []
    seen: set[str] = set()
    for item in raw.get("sources") or []:
        if not isinstance(item, Mapping):
            continue
        entity = str(item.get("entity") or "").strip()
        if not entity.startswith("calendar.") or entity in seen:
            continue
        seen.add(entity)
        sources.append(CalendarSourceCfg(entity, owner_key(item.get("owner"))))
    rules = tuple(
        rule for i, item in enumerate(raw.get("rules") or [])
        if isinstance(item, Mapping) and (rule := parse_rule(i, item)) is not None
    )
    ignored = frozenset(normalize_title(t) for t in raw.get("ignored_titles") or [] if str(t).strip())
    try:
        interval = max(5.0, float(raw.get("read_interval_min") or DEFAULT_READ_INTERVAL_MIN))
    except (TypeError, ValueError):
        interval = DEFAULT_READ_INTERVAL_MIN
    return CalendarsCfg(tuple(sources), rules, ignored, interval)


def rules_errors(raw: Any, people: Iterable[str] = ()) -> list[str]:
    """Problems of the ``calendars:`` section beyond its field types: rules
    that cannot work, owners that are no configured person."""
    if not isinstance(raw, Mapping):
        return []
    errors: list[str] = []
    for i, item in enumerate(raw.get("rules") or []):
        if isinstance(item, Mapping) and (problem := rule_problem(item)) is not None:
            errors.append(f"calendars: rule {i + 1}: {problem}")
    known = set(people)
    for item in raw.get("sources") or []:
        if not isinstance(item, Mapping):
            continue
        owner = str(item.get("owner") or "").strip()
        if owner and owner != HOUSEHOLD and owner not in known:
            errors.append(f"calendars: {item.get('entity')}: owner {owner!r} is no configured "
                          f"person (one of {', '.join(sorted(known)) or 'none'}, or household)")
    return errors


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CalendarEvent:
    """An event as Home Assistant's ``calendar.get_events`` returns it.

    *start* / *end* are dates for an all-day event (*end* exclusive) and
    aware datetimes for a timed one.  The description is only looked at for
    the name of a car; it is never stored."""

    calendar: str
    title: str
    start: date | datetime
    end: date | datetime
    description: str = ""

    @property
    def all_day(self) -> bool:
        return not isinstance(self.start, datetime)

    @property
    def key(self) -> tuple[str, str, str]:
        """The same event seen through several calendars has the same key
        (``get_events`` gives no uid)."""
        return (self.title, self.start.isoformat(), self.end.isoformat())


def _parse_when(raw: Any, tz: tzinfo) -> date | datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        if "T" not in text and " " not in text:
            return date.fromisoformat(text)
        ts = datetime.fromisoformat(text)
    except ValueError:
        return None
    return ts.replace(tzinfo=tz) if ts.tzinfo is None else ts


def parse_events(response: Mapping[str, Any], entity: str, tz: tzinfo) -> list[CalendarEvent]:
    """The events of *entity* in a ``calendar.get_events`` service response."""
    out: list[CalendarEvent] = []
    for item in (response.get(entity) or {}).get("events") or []:
        if not isinstance(item, Mapping):
            continue
        start = _parse_when(item.get("start"), tz)
        end = _parse_when(item.get("end"), tz) or start
        if start is None or end is None or isinstance(start, datetime) != isinstance(end, datetime):
            continue
        out.append(CalendarEvent(entity, str(item.get("summary") or ""), start, end,
                                 str(item.get("description") or "")))
    return out


def dedupe(events: Iterable[CalendarEvent]) -> list[CalendarEvent]:
    """*events* with each event (title, start, end) once; the first seen stays."""
    seen: set[tuple[str, str, str]] = set()
    out: list[CalendarEvent] = []
    for e in events:
        if e.key not in seen:
            seen.add(e.key)
            out.append(e)
    return out


def event_dates(event: CalendarEvent, tz: tzinfo) -> list[date]:
    """The local dates *event* covers: from its start up to its exclusive end
    (all-day), or every date it touches (timed).  Calendar dates, so a
    daylight saving change neither adds nor drops a day."""
    if isinstance(event.start, datetime) and isinstance(event.end, datetime):
        first = event.start.astimezone(tz).date()
        end = event.end.astimezone(tz)
        last = end.date()
        if end > event.start.astimezone(tz) and end.time() == time(0):
            last -= timedelta(days=1)       # ends at midnight: does not touch that day
        last = max(first, last)
    else:
        first = event.start if isinstance(event.start, date) else event.start.date()
        end_d = event.end if isinstance(event.end, date) else event.end.date()
        last = max(first, end_d - timedelta(days=1))
    out: list[date] = []
    day = first
    while day <= last and len(out) < 3700:
        out.append(day)
        day += timedelta(days=1)
    return out


def car_named(event: CalendarEvent, cars: Mapping[str, str]) -> str | None:
    """The car whose configured name (*cars*: id → name) the event's title or
    description contains as a whole word; the first in *cars* if several."""
    text = f"{normalize_title(event.title)}\n{normalize_title(event.description[:2000])}"
    for car_id, name in cars.items():
        wanted = normalize_title(name)
        if wanted and re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", text):
            return car_id
    return None


def matching_rules(event: CalendarEvent, rules: Sequence[CalendarRule]) -> list[CalendarRule]:
    """The rules that match *event*, in list order."""
    return [r for r in rules if r.matches(event.title, event.calendar)]


def _working_day(person: Person | None, day: date) -> bool:
    if person is None:
        return True
    return (day.isoweekday() in person.working_weekdays
            and public_holiday(person.country, person.region, day) is None)


def event_matches(
    event: CalendarEvent,
    owner: str,
    rules: Sequence[CalendarRule],
    tz: tzinfo,
    *,
    person: Person | None = None,
    cars: Mapping[str, str] | None = None,
) -> list[CalendarMatch]:
    """What *event* of a calendar of *owner* gives: one ``CalendarMatch`` per
    matching rule and date it covers.  Inside a multi-day event, home office
    and a day off only apply to the working days of *person*."""
    found = matching_rules(event, rules)
    if not found:
        return []
    dates = event_dates(event, tz)
    named = car_named(event, cars or {})
    start = event.start.isoformat() if isinstance(event.start, datetime) else None
    end = event.end.isoformat() if isinstance(event.end, datetime) else None
    out: list[CalendarMatch] = []
    for rule in found:
        for day in dates:
            if len(dates) > 1 and rule.day_type in WORKING_DAYS_ONLY and not _working_day(person, day):
                continue
            out.append(CalendarMatch(
                owner=owner, date=day, day_type=rule.day_type, rule=rule.index,
                calendar=event.calendar, title=event.title[:MAX_TITLE_LENGTH],
                car=named or rule.car, start=start, end=end,
            ))
    return out


def calendar_matches(
    events: Mapping[str, Sequence[CalendarEvent]],
    cfg: CalendarsCfg,
    tz: tzinfo,
    *,
    people: Sequence[Person] = (),
    cars: Mapping[str, str] | None = None,
) -> dict[str, list[CalendarMatch]]:
    """Calendar entity → its matches, for the events read from each.  An
    event that another calendar of the same owner shows too (same title,
    start and end) is counted once, under the first calendar whose copy a
    rule matches: a rule scoped to the second calendar still applies."""
    by_person = {person_owner(p.id): p for p in people}
    seen: dict[str, set[tuple[str, str, str]]] = {}
    out: dict[str, list[CalendarMatch]] = {}
    for entity, items in events.items():
        owner = cfg.owner_of(entity)
        if owner is None:
            continue
        keys = seen.setdefault(owner, set())
        found: list[CalendarMatch] = []
        for event in items:
            if event.key in keys:
                continue
            hits = event_matches(event, owner, cfg.rules, tz,
                                 person=by_person.get(owner), cars=cars)
            if hits:
                keys.add(event.key)
                found += hits
        out[entity] = found
    return out


# ---------------------------------------------------------------------------
# Setup help: the titles that occur often, and what a rule would match
# ---------------------------------------------------------------------------


def title_suggestions(
    events: Iterable[CalendarEvent],
    cfg: CalendarsCfg,
    *,
    min_count: int = SUGGEST_MIN_COUNT,
    include_ignored: bool = False,
) -> list[dict[str, Any]]:
    """The titles that occur at least *min_count* times (each event once,
    however many calendars show it), most frequent first.

    Each: ``title`` (its most common spelling), ``key`` (normalised),
    ``count``, ``calendars`` (entity → how many of them it shows), ``rule`` (the index of the
    first rule that already maps it, or None), ``day_type`` (that rule's),
    ``ignored`` (the user said it means nothing; left out unless
    *include_ignored*)."""
    shown_in: dict[tuple[str, str, str], set[str]] = {}
    unique: list[CalendarEvent] = []
    for e in events:
        if e.key not in shown_in:
            shown_in[e.key] = set()
            unique.append(e)
        shown_in[e.key].add(e.calendar)
    counts: Counter[str] = Counter()
    spellings: dict[str, Counter[str]] = {}
    per_calendar: dict[str, Counter[str]] = {}
    for e in unique:
        key = normalize_title(e.title)
        if not key:
            continue
        counts[key] += 1
        spellings.setdefault(key, Counter())[" ".join(e.title.split())] += 1
        # Every calendar that shows the event, so a suggested rule is not
        # scoped to whichever calendar happened to be read first.
        per_calendar.setdefault(key, Counter()).update(shown_in[e.key])
    out: list[dict[str, Any]] = []
    for key, count in counts.items():
        if count < min_count:
            continue
        ignored = key in cfg.ignored_titles
        if ignored and not include_ignored:
            continue
        title = spellings[key].most_common(1)[0][0]
        cals = per_calendar[key]
        rule = next((r for r in cfg.rules if any(r.matches(title, c) for c in cals)), None)
        out.append({
            "title": title, "key": key, "count": count,
            "calendars": dict(cals.most_common()),
            "rule": rule.index if rule else None,
            "day_type": rule.day_type if rule else None,
            "ignored": ignored,
        })
    out.sort(key=lambda s: (-s["count"], s["key"]))
    return out


def suggested_rule(suggestion: Mapping[str, Any], day_type: str) -> dict[str, Any]:
    """The simple rule (as the config writes it) a suggestion becomes: its
    calendar when it occurs in one only, else every selected calendar."""
    cals = list(suggestion.get("calendars") or {})
    rule: dict[str, Any] = {"match": EQUALS, "title": suggestion["title"], "day_type": day_type}
    if len(cals) == 1:
        rule["calendar"] = cals[0]
    return rule


def preview(
    raw_rule: Mapping[str, Any],
    events: Iterable[CalendarEvent],
    tz: tzinfo,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """The events *raw_rule* (as the config writes it) would match: date,
    end date, calendar and title, each event once, by date."""
    rule = parse_rule(0, raw_rule)
    if rule is None:
        return []
    out: list[dict[str, Any]] = []
    for e in sorted(dedupe(events), key=lambda e: e.start.isoformat()):
        if not rule.matches(e.title, e.calendar):
            continue
        dates = event_dates(e, tz)
        out.append({"date": dates[0].isoformat(), "end": dates[-1].isoformat(),
                    "calendar": e.calendar, "title": e.title,
                    "start": e.start.isoformat() if isinstance(e.start, datetime) else None})
        if len(out) >= limit:
            break
    return out
