"""Planned journeys and away days of a car: the charge it needs at departure.

A **journey** is a run of days of a car typed ``journey`` (``core/ev/day_types``)
that come from one event (the same title and start) or, entered by hand,
directly follow each other.  Its first day is the departure; the days after
it, up to its end, the car is away.  Its target:

    target = reserve + distance covered × consumption per km / capacity

* **Distance**: entered by hand on the car page, else read from the event's
  title (``parse_distance_km``: exactly one number followed by ``km``).
  Without either the journey is incomplete and sets no target.
* **One way or there and back**: entered by hand, else by the event's length:
  a journey of one day is there and back (the distance is driven twice), one
  over several days is one way.
* **Departure**: entered by hand, else the event's start, else for an all-day
  event the time of the day's weekly target, else the car's learned usual
  departure, else the car's journey departure setting.
* **Consumption** (``consumption``): the car's recent days with an odometer
  (``recent_kwh_per_km``), else its learned value over all days, else the
  car's "consumption for journeys" setting.
* **Cap**: at most ``MAX_TARGET_SOC_PCT``, the highest a target may ask for,
  as for a day override (above the car's charge limit the plan tops off just
  before departure).  A journey that needs more says that charging on the
  way will be needed.

**Away**: the days typed ``away`` and the days of a journey after its
departure.  No weekly target, no learned trip, no expected charging session;
the car is expected back at the end of the period with its reserve
(``AwayPeriod``).

Pure computation; the server builds the inputs (``server/_car_days``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any

from .day_types import AWAY, JOURNEY, DayType

#: Consumption when nothing is learned (the per-car setting's default).
DEFAULT_KWH_PER_100KM = 20.0
#: Departure of an all-day journey without a weekly target or a learned
#: departure (the per-car setting's default).
DEFAULT_DEPARTURE = "08:00"
#: Return of an all-day event (away or a journey) without a learned arrival.
DEFAULT_RETURN = time(18, 0)
#: Recent consumption: the days with an odometer of this many last days …
RECENT_DAYS = 28
#: … counted once there are at least this many of them.
RECENT_MIN_DAYS = 5
#: A day counts for the consumption from this many kilometres on.
MIN_KM_PER_DAY = 5.0
#: The highest SoC a target may ask for (a day override's too).
MAX_TARGET_SOC_PCT = 100.0
#: How far back a journey that is under way is looked for.
LOOK_BACK_DAYS = 14
#: How far ahead journeys are planned (the days a plan and its look-ahead reach).
DAYS_AHEAD = 16

# A number directly followed by "km" (a space allowed), not part of a longer
# word or number; what follows tells a distance from a speed or an area.
_KM = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s?km(?P<after>/|²|2|\^|\w)?", re.IGNORECASE)


def parse_distance_km(title: Any) -> float | None:
    """The distance in an event title: exactly one number directly followed
    by ``km`` (``380 km``, ``380km``, ``12,5 km``).  None for a speed
    (``km/h``), an area (``km²``), several such numbers, or none."""
    found = list(_KM.finditer(str(title or "")))
    if len(found) != 1 or found[0].group("after"):
        return None
    value = float(found[0].group(1).replace(",", "."))
    return value if value > 0 else None


@dataclass(frozen=True)
class JourneyEntry:
    """What the user entered for a journey on the car page (by its departure
    date); None: not entered, the title or the default counts."""

    distance_km: float | None = None
    round_trip: bool | None = None
    departure: str | None = None
    """``HH:MM`` local."""

    def to_dict(self) -> dict[str, Any]:
        return {"distance_km": self.distance_km, "round_trip": self.round_trip,
                "departure": self.departure}


@dataclass(frozen=True)
class JourneySpan:
    """The days of one journey."""

    first: date
    last: date
    title: str | None = None
    start: datetime | None = None
    """The event's start (a timed event)."""
    end: datetime | None = None
    """The event's end (a timed event)."""
    source: str = "manual"
    """Where the day type came from (``DayType.source``)."""

    @property
    def multi_day(self) -> bool:
        return self.last > self.first


@dataclass(frozen=True)
class AwayPeriod:
    """Days a car is gone: from *leave* until it is back at *back* (local)."""

    first: date
    last: date
    leave: datetime
    back: datetime

    def covers(self, when: datetime) -> bool:
        return self.leave <= when < self.back


@dataclass(frozen=True)
class Consumption:
    kwh_per_100km: float
    source: str
    """``recent`` (the recent days), ``learned`` (all learned days) or
    ``setting`` (the car's setting)."""
    days: int = 0
    """Days the recent value is from."""

    def to_dict(self) -> dict[str, Any]:
        return {"kwh_per_100km": round(self.kwh_per_100km, 1), "source": self.source,
                "days": self.days}


@dataclass(frozen=True)
class Journey:
    """A journey and the target it sets (``plan_journey``)."""

    span: JourneySpan
    departure: datetime
    """Local."""
    departure_source: str
    """``entered``, ``event``, ``weekly``, ``learned`` or ``setting``."""
    back: datetime
    """When the car is expected back (local)."""
    distance_km: float | None
    distance_source: str | None
    """``entered`` or ``title``; None: no distance (incomplete)."""
    round_trip: bool
    round_trip_source: str
    """``entered`` or ``default``."""
    consumption: Consumption
    capacity_kwh: float
    reserve_soc_pct: float
    charge_limit_soc_pct: float
    entry: JourneyEntry | None = None

    @property
    def complete(self) -> bool:
        return self.distance_km is not None and self.capacity_kwh > 0

    @property
    def covered_km(self) -> float | None:
        if self.distance_km is None:
            return None
        return self.distance_km * (2 if self.round_trip else 1)

    @property
    def need_kwh(self) -> float | None:
        km = self.covered_km
        return None if km is None else km * self.consumption.kwh_per_100km / 100.0

    @property
    def need_soc_pct(self) -> float | None:
        """Reserve + the journey's energy, uncapped."""
        need = self.need_kwh
        if need is None or self.capacity_kwh <= 0:
            return None
        return self.reserve_soc_pct + need / self.capacity_kwh * 100.0

    @property
    def target_soc_pct(self) -> float | None:
        """The day's target: the need rounded up to a whole percent, at most
        ``MAX_TARGET_SOC_PCT``."""
        need = self.need_soc_pct
        if need is None:
            return None
        return float(min(MAX_TARGET_SOC_PCT, math.ceil(need - 1e-9)))

    @property
    def capped(self) -> bool:
        """It needs more than a target may ask for: charging on the way."""
        need = self.need_soc_pct
        return need is not None and need > MAX_TARGET_SOC_PCT + 1e-9

    @property
    def use_kwh(self) -> float:
        """Battery energy the journey uses: from its target down to the
        reserve (what it needs beyond is charged on the way)."""
        target = self.target_soc_pct
        if target is None:
            return 0.0
        return max(0.0, (target - self.reserve_soc_pct) / 100.0 * self.capacity_kwh)

    @property
    def hhmm(self) -> str:
        return self.departure.strftime("%H:%M")

    def note(self) -> str | None:
        """For the plan's reason: the journey and, when it needs more than
        the target, that charging on the way will be needed."""
        if not self.complete:
            return None
        km = self.covered_km or 0.0
        dist = self.distance_km or 0.0
        how = f"{_km(dist)} there and back" if self.round_trip else f"{_km(dist)} one way"
        text = f"a journey of {_km(km)} ({how}, {self.need_kwh or 0.0:.0f} kWh)"
        if self.capped:
            text += "; it needs more than a full battery, so charging on the way will be needed"
        return text

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.span.first.isoformat(),
            "last": self.span.last.isoformat(),
            "title": self.span.title,
            "source": self.span.source,
            "multi_day": self.span.multi_day,
            "complete": self.complete,
            "departure": self.departure.isoformat(),
            "departure_hhmm": self.hhmm,
            "departure_source": self.departure_source,
            "back": self.back.isoformat(),
            "distance_km": self.distance_km,
            "distance_source": self.distance_source,
            "title_distance_km": parse_distance_km(self.span.title),
            "round_trip": self.round_trip,
            "round_trip_source": self.round_trip_source,
            "covered_km": self.covered_km,
            "consumption": self.consumption.to_dict(),
            "need_kwh": None if self.need_kwh is None else round(self.need_kwh, 1),
            "reserve_soc_pct": self.reserve_soc_pct,
            "need_soc_pct": None if self.need_soc_pct is None else round(self.need_soc_pct, 1),
            "target_soc_pct": self.target_soc_pct,
            "capped": self.capped,
            "max_target_soc_pct": MAX_TARGET_SOC_PCT,
            "charge_limit_soc_pct": self.charge_limit_soc_pct,
            "capacity_kwh": self.capacity_kwh,
            "entry": self.entry.to_dict() if self.entry is not None else None,
        }


def _km(value: float) -> str:
    return f"{value:.0f} km" if value == int(value) else f"{value:.1f} km"


def recent_kwh_per_km(
    days: Iterable[Any], today: date, *, window: int = RECENT_DAYS, min_days: int = RECENT_MIN_DAYS,
) -> tuple[float, int] | None:
    """Energy per km of the last *window* days whose energy comes from the
    SoC and whose kilometres from the odometer (``DayRecord``s), and how many
    days that is; None with fewer than *min_days*.  Journey days count: a
    long drive is what a journey is."""
    first = today - timedelta(days=window)
    both = [r for r in days if first <= r.day < today and r.kwh is not None
            and getattr(r, "source", None) == "soc" and r.km is not None and r.km > MIN_KM_PER_DAY]
    km = sum(r.km for r in both)
    if len(both) < min_days or km <= 0:
        return None
    return sum(r.kwh for r in both) / km, len(both)


def consumption(
    recent: tuple[float, int] | None, learned_kwh_per_km: float | None, setting_kwh_per_100km: float,
) -> Consumption:
    """The consumption a journey target uses: recent, else learned, else the setting."""
    if recent is not None and recent[0] > 0:
        return Consumption(recent[0] * 100.0, "recent", recent[1])
    if learned_kwh_per_km is not None and learned_kwh_per_km > 0:
        return Consumption(learned_kwh_per_km * 100.0, "learned")
    return Consumption(setting_kwh_per_100km, "setting")


def _match_of(found: DayType) -> Any:
    return found.matches[0] if found.matches else None


def _parse_iso(raw: str | None, tz: tzinfo) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).astimezone(tz)
    except ValueError:
        return None


def _span_key(found: DayType) -> tuple[Any, ...]:
    m = _match_of(found)
    if m is None:
        return (found.source,)
    return (m.title, m.start, getattr(m, "end", None))


def find_journeys(
    day_type_of: Callable[[date], DayType | None], first: date, last: date, tz: tzinfo,
    *, under_way: bool = False,
) -> list[JourneySpan]:
    """The journeys whose departure is from *first* to *last*: runs of days
    typed journey from one event (or entered by hand), each with its days.
    *under_way*: also a journey that departed before *first* and is not
    back yet (its last day is *first* or later)."""
    out: list[JourneySpan] = []
    day = first - timedelta(days=LOOK_BACK_DAYS)
    current: list[tuple[date, DayType]] = []

    def close() -> None:
        if current:
            d0, found = current[0]
            if d0 <= last and (first <= d0 or (under_way and current[-1][0] >= first)):
                m = _match_of(found)
                out.append(JourneySpan(
                    first=d0, last=current[-1][0],
                    title=m.title if m is not None else None,
                    start=_parse_iso(m.start if m is not None else None, tz),
                    end=_parse_iso(getattr(m, "end", None) if m is not None else None, tz),
                    source=found.source,
                ))
            current.clear()

    while day <= last + timedelta(days=LOOK_BACK_DAYS):
        found = day_type_of(day)
        if found is None or found.type != JOURNEY:
            close()
        else:
            if current and (current[-1][0] != day - timedelta(days=1)
                            or _span_key(current[-1][1]) != _span_key(found)):
                close()
            current.append((day, found))
        if day > last and not current:
            break
        day += timedelta(days=1)
    close()
    return out


def plan_journey(
    span: JourneySpan,
    entry: JourneyEntry | None,
    *,
    tz: tzinfo,
    capacity_kwh: float,
    reserve_soc_pct: float,
    charge_limit_soc_pct: float,
    consumption: Consumption,
    usual_departure: Callable[[date], tuple[str, str]],
    usual_arrival: Callable[[date], time | None],
) -> Journey:
    """The journey *span* with what the user entered (*entry*), and its
    target.  *usual_departure*: a day's ``(HH:MM, source)`` without an event
    time (``weekly``, ``learned`` or ``setting``); *usual_arrival*: a day's
    learned arrival, or None."""
    entry = entry if entry is not None and entry != JourneyEntry() else None
    day = span.first
    if entry is not None and entry.departure:
        departure, dep_source = _at(day, entry.departure, tz), "entered"
    elif span.start is not None and span.start.date() == day:
        departure, dep_source = span.start, "event"
    else:
        hhmm, dep_source = usual_departure(day)
        departure = _at(day, hhmm, tz)
    if span.end is not None and span.end > departure:
        back = span.end
    else:
        back = datetime.combine(span.last, usual_arrival(span.last) or DEFAULT_RETURN, tz)
        if back <= departure:
            back = max(departure + timedelta(hours=1),
                       datetime.combine(span.last, time(23, 0), tz))
    if entry is not None and entry.distance_km is not None:
        distance, dist_source = float(entry.distance_km), "entered"
    else:
        distance = parse_distance_km(span.title)
        dist_source = "title" if distance is not None else None
    if entry is not None and entry.round_trip is not None:
        round_trip, rt_source = bool(entry.round_trip), "entered"
    else:
        round_trip, rt_source = not span.multi_day, "default"
    return Journey(
        span=span, departure=departure, departure_source=dep_source, back=back,
        distance_km=distance, distance_source=dist_source,
        round_trip=round_trip, round_trip_source=rt_source,
        consumption=consumption, capacity_kwh=capacity_kwh,
        reserve_soc_pct=reserve_soc_pct, charge_limit_soc_pct=charge_limit_soc_pct, entry=entry,
    )


def away_periods(
    day_type_of: Callable[[date], DayType | None],
    journeys: Iterable[Journey],
    first: date,
    last: date,
    tz: tzinfo,
    *,
    usual_departure: Callable[[date], tuple[str, str]],
    usual_arrival: Callable[[date], time | None],
) -> list[AwayPeriod]:
    """The periods the car is gone between *first* and *last* (a period under
    way on *first* too): each run of days typed away, and each journey from
    its departure until it is back.  A run of away days that directly
    follows a journey belongs to it."""
    by_first = {j.span.first: j for j in journeys}
    out: list[AwayPeriod] = []
    day = first - timedelta(days=LOOK_BACK_DAYS)
    end = last + timedelta(days=LOOK_BACK_DAYS)
    while day <= end:
        journey = by_first.get(day)
        found = day_type_of(day)
        if journey is None and (found is None or found.type != AWAY):
            day += timedelta(days=1)
            continue
        start = day
        leave = journey.departure if journey is not None else _at(day, usual_departure(day)[0], tz)
        stop = journey.span.last if journey is not None else day
        back_at: datetime | None = journey.back if journey is not None else None
        # Further away days (also a further journey's days) extend it.
        nxt = stop + timedelta(days=1)
        while nxt <= end:
            more = day_type_of(nxt)
            if more is None or more.type != AWAY:
                break
            stop, back_at = nxt, None
            m = _match_of(more)
            ends = _parse_iso(getattr(m, "end", None) if m is not None else None, tz)
            if ends is not None and ends.date() == nxt:
                back_at = ends
            nxt += timedelta(days=1)
        if back_at is None:
            back_at = datetime.combine(stop, usual_arrival(stop) or DEFAULT_RETURN, tz)
            if back_at <= leave:
                back_at = datetime.combine(stop, time(23, 0), tz)
        if stop >= first and start <= last:
            out.append(AwayPeriod(first=start, last=stop, leave=leave, back=back_at))
        day = stop + timedelta(days=1)
    return out


def away_dates(periods: Iterable[AwayPeriod], journeys: Mapping[date, Journey]) -> set[date]:
    """The dates without a weekly target or a learned trip: every day of an
    away period except a journey's departure day."""
    out: set[date] = set()
    for p in periods:
        day = p.first
        while day <= p.last:
            if day not in journeys:
                out.add(day)
            day += timedelta(days=1)
    return out


def _at(day: date, hhmm: str, tz: tzinfo) -> datetime:
    h, _, m = hhmm.partition(":")
    return datetime(day.year, day.month, day.day, int(h), int(m or 0), tzinfo=tz)


def valid_hhmm(raw: Any) -> bool:
    return isinstance(raw, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", raw) is not None
