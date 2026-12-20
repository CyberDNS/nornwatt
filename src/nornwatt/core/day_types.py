"""Day types: what kind of day a date is for a person, the household or a car.

A day type is one of a fixed set (``DAY_TYPES``).  Learners and the charge
plan use it instead of the bare weekday: a home office day is not a commuting
day, a public holiday has no commute, a day away is no normal day of its
weekday.

Where a day type comes from (``DayType.source``), in order of precedence:

* **manual**: an entry the user made in Nornwatt's calendar (for a person,
  the household or a car), also for past dates, so history can be labelled;
* **calendar**: an event of a Home Assistant calendar the user selected,
  matched by one of the user's rules (``core/calendar_source``); where
  several match, the rule highest in the list wins;
* **holiday**: a public holiday of the person's work region, on one of the
  person's working weekdays (a holiday on a day the person does not work
  changes nothing, and is only shown);
* **default**: ``working_away`` on the person's working weekdays.

Any other day has no type: it behaves as before day types existed.

A car's day type (``DayTypeResolver.for_car``): a manual entry for the car;
else the day type of a person or the household whose day names this car (a
calendar rule's car, a car named in the event, or the car the user picked
for that day, ``car_of``); else a household entry for ``away`` or
``journey``; else ``working_away`` as soon as one of the car's people has
it; else the type of its people in the order of ``CAR_ORDER``.  A person or
the household whose day names another car says nothing about this one.  A
car without people only has its own and the household's entries.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from typing import Any

_log = logging.getLogger(__name__)

WORKING_AWAY = "working_away"
HOME_OFFICE = "home_office"
DAY_OFF = "day_off"
PUBLIC_HOLIDAY = "public_holiday"
AWAY = "away"
JOURNEY = "journey"

#: The fixed set of day types.
DAY_TYPES: tuple[str, ...] = (WORKING_AWAY, HOME_OFFICE, DAY_OFF, PUBLIC_HOLIDAY, AWAY, JOURNEY)
#: How each is shown (a neutral name for a working day away from home).
DAY_TYPE_LABELS: dict[str, str] = {
    WORKING_AWAY: "Working day",
    HOME_OFFICE: "Home office",
    DAY_OFF: "Day off",
    PUBLIC_HOLIDAY: "Public holiday",
    AWAY: "Away",
    JOURNEY: "Journey",
}
#: A car whose people have different day types takes the first of these
#: (after ``working_away``, which wins as soon as one of them has it).
CAR_ORDER: tuple[str, ...] = (JOURNEY, AWAY, HOME_OFFICE, PUBLIC_HOLIDAY, DAY_OFF)
#: Day types whose days are no normal days: not learned from.
NOT_LEARNED: frozenset[str] = frozenset({AWAY, JOURNEY})
#: Household entries that apply to every car without an entry of its own.
HOUSEHOLD_FOR_CARS: frozenset[str] = frozenset({AWAY, JOURNEY})

HOUSEHOLD = "household"

#: The household's day class for the consumption learners
#: (``DayTypeResolver.household_class``).
CLASS_REGULAR = "regular"
CLASS_HOME = "home"
CLASS_AWAY = "away"
HOUSEHOLD_CLASSES: tuple[str, ...] = (CLASS_REGULAR, CLASS_HOME, CLASS_AWAY)
HOUSEHOLD_CLASS_LABELS: dict[str, str] = {
    CLASS_REGULAR: "Regular day",
    CLASS_HOME: "Someone home all day",
    CLASS_AWAY: "Away",
}
#: A person's day types that make the household "someone home all day".
HOME_ALL_DAY: frozenset[str] = frozenset({HOME_OFFICE, DAY_OFF, PUBLIC_HOLIDAY})
DEFAULT_WORKING_WEEKDAYS: tuple[int, ...] = (1, 2, 3, 4, 5)

SOURCE_LABELS: dict[str, str] = {
    "manual": "entered by hand",
    "calendar": "calendar",
    "holiday": "public holiday",
    "default": "working weekday",
    "household": "household",
    "people": "from its people",
    "named": "assigned to this car",
}


def label(day_type: str | None) -> str:
    return DAY_TYPE_LABELS.get(day_type or "", day_type or "")


def person_owner(person_id: str) -> str:
    return f"person:{person_id}"


def household_owner() -> str:
    return HOUSEHOLD


def car_owner(car_id: str) -> str:
    return f"car:{car_id}"


def valid_owner(owner: str) -> bool:
    kind, _, ident = owner.partition(":")
    return owner == HOUSEHOLD or (kind in ("person", "car") and bool(ident))


@dataclass(frozen=True)
class Person:
    """Someone a day type can belong to."""

    id: str
    name: str = ""
    working_weekdays: frozenset[int] = frozenset(DEFAULT_WORKING_WEEKDAYS)
    """ISO weekdays (1 = Monday) the person works."""
    country: str | None = None
    """ISO country code whose public holidays apply (where the person works)."""
    region: str | None = None
    """Subdivision of the country (a state, canton, …), as the holiday
    calendar names it; None for the national holidays only."""
    cars: tuple[str, ...] = ()
    """Ids of the cars the person drives."""

    @property
    def display(self) -> str:
        return self.name or self.id


_DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def parse_weekdays(raw: Any) -> frozenset[int]:
    """Working weekdays as the config writes them (``[mon-fri, sat]``, ranges
    allowed, or ISO numbers) → ISO weekdays; unset: Monday to Friday.
    Unknown items are skipped."""
    if raw is None or raw == []:
        return frozenset(DEFAULT_WORKING_WEEKDAYS)
    out: set[int] = set()
    for item in [raw] if isinstance(raw, (str, int)) else raw:
        token = str(item).strip().lower()
        if token.isdigit():
            if 1 <= int(token) <= 7:
                out.add(int(token))
            continue
        first, _, last = token.partition("-")
        if first not in _DAY_NAMES or (last and last not in _DAY_NAMES):
            continue
        a = _DAY_NAMES.index(first)
        b = _DAY_NAMES.index(last) if last else a
        out.update((a + i) % 7 + 1 for i in range((b - a) % 7 + 1))
    return frozenset(out)


def parse_people(raw: Any) -> list[Person]:
    """The ``people:`` list of the configuration; bad entries are skipped."""
    out: list[Person] = []
    seen: set[str] = set()
    for item in raw or []:
        if not isinstance(item, Mapping):
            continue
        pid = str(item.get("id") or "").strip()
        if not pid or pid in seen:
            continue
        seen.add(pid)
        weekdays = parse_weekdays(item.get("working_weekdays"))
        country = str(item.get("holiday_country") or "").strip().upper() or None
        region = str(item.get("holiday_region") or "").strip() or None
        cars = tuple(str(c) for c in (item.get("cars") or []) if c)
        out.append(Person(id=pid, name=str(item.get("name") or "").strip(),
                          working_weekdays=weekdays, country=country, region=region, cars=cars))
    return out


@lru_cache(maxsize=256)
def _holidays(country: str, region: str | None, year: int) -> dict[date, str]:
    try:
        import holidays as _lib
        cal = _lib.country_holidays(country, subdiv=region, years=year, language="en_US")
    except Exception as exc:  # noqa: BLE001 — an unknown country or region: no holidays
        _log.warning("No public holidays for %s%s: %s", country, f"-{region}" if region else "", exc)
        return {}
    return {d: str(name) for d, name in cal.items()}


def public_holiday(country: str | None, region: str | None, day: date) -> str | None:
    """The name of the public holiday on *day* in *country* / *region*, or None."""
    if not country:
        return None
    return _holidays(country, region, day.year).get(day)


def holiday_choices() -> dict[str, list[str]]:
    """Supported countries and their regions (for the settings form)."""
    try:
        import holidays as _lib
        return {c: list(r) for c, r in sorted(_lib.list_supported_countries().items())}
    except Exception:  # noqa: BLE001
        return {}


@dataclass(frozen=True)
class CalendarMatch:
    """A calendar event matched by a rule, for one owner and date: what is
    stored of it (``core/calendar_source``), nothing else of the event."""

    owner: str
    date: date
    day_type: str
    rule: int
    """The rule's place in the list (0 = highest); the lowest wins."""
    calendar: str
    """The calendar entity the event was read from."""
    title: str
    car: str | None = None
    start: str | None = None
    """The start of a timed event (ISO, with its offset); None all day."""
    end: str | None = None
    """The end of a timed event (ISO, with its offset); None all day."""

    def to_dict(self) -> dict[str, Any]:
        return {"date": self.date.isoformat(), "day_type": self.day_type,
                "label": label(self.day_type), "rule": self.rule, "calendar": self.calendar,
                "title": self.title, "car": self.car, "start": self.start, "end": self.end}


@dataclass(frozen=True)
class DayType:
    """The day type of one owner and date, and where it came from."""

    type: str
    source: str
    """``manual``, ``holiday``, ``default`` (a working weekday), or for a car
    ``household`` or ``people``."""
    detail: str | None = None
    """The holiday's name, the event's title, or the people a car's type
    was derived from."""
    matches: tuple[CalendarMatch, ...] = ()
    """``calendar``: the winning match first, then the others that also
    matched the date (each event and rule once)."""

    @property
    def label(self) -> str:
        return label(self.type)

    def describe(self) -> str:
        """For explanations: ``Home office, entered by hand``."""
        where = SOURCE_LABELS.get(self.source, self.source)
        if self.detail:
            where = f"{where}: {self.detail}"
        return f"{self.label}, {where}"

    def to_dict(self) -> dict[str, Any]:
        out = {"type": self.type, "label": self.label, "source": self.source, "detail": self.detail}
        if self.matches:
            out["calendar"] = self.matches[0].to_dict()
            out["also"] = [m.to_dict() for m in self.matches[1:]]
        return out


@dataclass
class DayTypeResolver:
    """Resolves the day type of a person, the household or a car on a date.

    *entries*: manual entries, owner (``person:<id>``, ``household``,
    ``car:<id>``) → date → day type.  *calendar*: the matched calendar
    events, owner → date → matches (``set_calendar`` sorts them).  *cars*:
    the car the user picked for one owner and date, over the calendar's.
    All kept by reference: a change to a mapping is seen at once.
    """

    people: list[Person] = field(default_factory=list)
    entries: dict[str, dict[date, str]] = field(default_factory=dict)
    calendar: dict[str, dict[date, tuple[CalendarMatch, ...]]] = field(default_factory=dict)
    cars: dict[str, dict[date, str]] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        """Anything at all to resolve (people or entries)."""
        return bool(self.people) or any(self.entries.values()) or any(self.calendar.values())

    def set_calendar(self, matches: Iterable[CalendarMatch]) -> None:
        """Replace the calendar matches: per owner and date by rule order,
        each event and rule once (one event seen through two calendars)."""
        grouped: dict[str, dict[date, list[CalendarMatch]]] = {}
        for m in matches:
            grouped.setdefault(m.owner, {}).setdefault(m.date, []).append(m)
        out: dict[str, dict[date, tuple[CalendarMatch, ...]]] = {}
        for owner, days in grouped.items():
            for day, found in days.items():
                seen: set[tuple[Any, ...]] = set()
                unique = []
                for m in sorted(found, key=lambda m: (m.rule, m.start or "", m.title, m.calendar)):
                    key = (m.rule, m.title, m.start)
                    if key not in seen:
                        seen.add(key)
                        unique.append(m)
                out.setdefault(owner, {})[day] = tuple(unique)
        self.calendar.clear()
        self.calendar.update(out)

    def person(self, person_id: str) -> Person | None:
        return next((p for p in self.people if p.id == person_id), None)

    def people_of(self, car_id: str) -> list[Person]:
        return [p for p in self.people if car_id in p.cars]

    def manual(self, owner: str, day: date) -> str | None:
        return self.entries.get(owner, {}).get(day)

    def calendar_matches(self, owner: str, day: date) -> tuple[CalendarMatch, ...]:
        return self.calendar.get(owner, {}).get(day, ())

    def _from_calendar(self, owner: str, day: date) -> DayType | None:
        found = self.calendar_matches(owner, day)
        if not found:
            return None
        return DayType(found[0].day_type, "calendar", found[0].title, matches=found)

    def car_of(self, owner: str, day: date) -> str | None:
        """The car *owner*'s day on *day* names: the one the user picked for
        that day, else the winning calendar match's (when no manual entry
        overrides the calendar); None: no particular car."""
        picked = self.cars.get(owner, {}).get(day)
        if picked:
            return picked
        if self.manual(owner, day) is None:
            found = self.calendar_matches(owner, day)
            if found:
                return found[0].car
        return None

    def for_owner(self, owner: str, day: date) -> DayType | None:
        """``for_person`` / ``for_household`` / ``for_car`` by owner key."""
        kind, _, ident = owner.partition(":")
        if owner == HOUSEHOLD:
            return self.for_household(day)
        if kind == "person":
            return self.for_person(ident, day)
        return self.for_car(ident, day)

    def for_person(self, person: Person | str, day: date) -> DayType | None:
        p = self.person(person) if isinstance(person, str) else person
        if p is None:
            return None
        owner = person_owner(p.id)
        found = self.manual(owner, day)
        if found:
            return DayType(found, "manual")
        from_calendar = self._from_calendar(owner, day)
        if from_calendar is not None:
            return from_calendar
        works = day.isoweekday() in p.working_weekdays
        holiday = public_holiday(p.country, p.region, day)
        if holiday and works:
            return DayType(PUBLIC_HOLIDAY, "holiday", holiday)
        if works:
            return DayType(WORKING_AWAY, "default")
        return None

    def for_household(self, day: date) -> DayType | None:
        found = self.manual(HOUSEHOLD, day)
        if found:
            return DayType(found, "manual")
        return self._from_calendar(HOUSEHOLD, day)

    def for_car(self, car_id: str, day: date) -> DayType | None:
        found = self.manual(car_owner(car_id), day)
        if found:
            return DayType(found, "manual")
        # A person's or the household's day that names this car.
        for p in self.people:
            if self.car_of(person_owner(p.id), day) == car_id:
                typed = self.for_person(p, day)
                if typed is not None:
                    return DayType(typed.type, "named", p.display, typed.matches)
        if self.car_of(HOUSEHOLD, day) == car_id:
            typed = self.for_household(day)
            if typed is not None:
                return DayType(typed.type, "named", "Household", typed.matches)
        household = self.for_household(day)
        if (household is not None and household.type in HOUSEHOLD_FOR_CARS
                and self.car_of(HOUSEHOLD, day) in (None, car_id)):
            return DayType(household.type, "household", matches=household.matches)
        typed = [(p, self.for_person(p, day)) for p in self.people_of(car_id)
                 if self.car_of(person_owner(p.id), day) in (None, car_id)]
        typed = [(p, t) for p, t in typed if t is not None]
        for wanted in (WORKING_AWAY, *CAR_ORDER):
            who = [(p, t) for p, t in typed if t.type == wanted]
            if who:
                # The first of them with an event keeps it (a journey's title and times).
                matches = next((t.matches for _p, t in who if t.matches), ())
                return DayType(wanted, "people", ", ".join(p.display for p, _t in who), matches)
        return None

    def car_function(self, car_id: str) -> Callable[[date], DayType | None] | None:
        """``for_car`` bound to *car_id*; None when nothing can type its days
        (no people and no entries), so the car behaves as before."""
        if not self.active:
            return None
        return lambda day: self.for_car(car_id, day)

    def holiday_of(self, person: Person, day: date) -> str | None:
        return public_holiday(person.country, person.region, day)

    def household_class(self, day: date) -> str:
        """The household's day class on *day* for the consumption learners
        (``HOUSEHOLD_CLASSES``):

        * ``away``: a household entry for away or a journey, or every person
          away or on a journey;
        * ``home``: someone is home all day: a household entry for a home
          office day, a day off or a public holiday; else at least one person
          with one of these (a public holiday of one person is enough), or a
          person on a weekday they do not work while someone else works away
          from home that day;
        * ``regular``: every other day.  A day nobody would work away from
          home (the weekend for everyone) stays regular: the weekday/weekend
          split of the learners covers it.
        """
        household = self.manual(HOUSEHOLD, day)
        if household in (AWAY, JOURNEY):
            return CLASS_AWAY
        if household in HOME_ALL_DAY:
            return CLASS_HOME
        if household is not None:
            return CLASS_REGULAR
        if not self.people:
            return CLASS_REGULAR
        typed = [self.for_person(p, day) for p in self.people]
        types = [t.type if t is not None else None for t in typed]
        if all(t in (AWAY, JOURNEY) for t in types):
            return CLASS_AWAY
        if any(t in HOME_ALL_DAY for t in types):
            return CLASS_HOME
        if None in types and WORKING_AWAY in types:
            return CLASS_HOME
        return CLASS_REGULAR

    def household_class_function(self) -> Callable[[date], str] | None:
        """``household_class``; None when nothing can type a day (no people
        and no entries), so the learners forecast as before."""
        if not self.active:
            return None
        return self.household_class


def expand_range(start: date, end: date) -> Iterable[date]:
    """Every date from *start* to *end*, both included."""
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


# ---------------------------------------------------------------------------
# Charge-target templates per day type (cars)
# ---------------------------------------------------------------------------

#: ``weekly``: the weekly plan of the day's weekday; ``none``: no deadline;
#: ``target``: the template's own SoC and time.
TEMPLATE_MODES = ("weekly", "none", "target")

#: Defaults: no deadline on days the car is not needed for a commute.
DEFAULT_TEMPLATE_MODES: dict[str, str] = {
    WORKING_AWAY: "weekly",
    HOME_OFFICE: "none",
    DAY_OFF: "none",
    PUBLIC_HOLIDAY: "none",
    AWAY: "none",
    JOURNEY: "weekly",
}


@dataclass(frozen=True)
class DayTypeTarget:
    """A car's charge target on the days of one day type."""

    day_type: str
    mode: str = "weekly"
    target_soc_pct: float | None = None
    target_by: str | None = None
    """``HH:MM`` local."""

    def to_dict(self) -> dict[str, Any]:
        return {"day_type": self.day_type, "label": label(self.day_type), "mode": self.mode,
                "target_soc_pct": self.target_soc_pct, "target_by": self.target_by}


def day_type_targets(stored: Mapping[str, DayTypeTarget] | None) -> dict[str, DayTypeTarget]:
    """Every day type's template: the stored ones over the defaults."""
    stored = stored or {}
    return {t: stored.get(t) or DayTypeTarget(t, DEFAULT_TEMPLATE_MODES[t]) for t in DAY_TYPES}
