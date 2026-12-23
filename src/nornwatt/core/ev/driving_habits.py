"""Driving habits of a car — daily energy use, departure and arrival — learned
from its history.

Pure computation on plain Python data (no backend), in three steps:

1. **Daily use** (``daily_use``): the energy the car's battery lost per local
   day, from its SoC per hour: the sum of the drops × capacity.  A deadband
   (``SOC_DEADBAND_PCT``) keeps a reading flipping between two values from
   counting as driving; the slow drain of a parked car does count, as it
   has to be charged too.  The odometer, when known, gives the kilometres of
   the day; the energy per km over the days with both is the cross-check,
   and it fills a day whose SoC is missing.

2. **Presence** (``presence_days``): when the car left home and came back,
   and whether it was plugged in in the evening, per local day, from the
   intervals it was at home (location) and plugged in.

3. **Model** (``fit_habits``): per ISO weekday the spread of the daily use
   (mean, P50, P80, P95), the typical departure and arrival (median) and the
   share of evenings it was plugged in.  A weekday with too few days takes
   the days of its kind (Monday–Friday or the weekend).  Long trips are
   outliers (far above the rest) and are left out, as are excluded periods
   and days typed away or on a journey (``core/ev/day_types``).  Days with a
   day type are also learned per day type and weekday (``by_type``) and per
   day type alone (``types``); ``habit_on`` picks the most specific one with
   enough days, else the weekday model.

4. **Plug-in** (``plug_in_probability``): the chance the car is plugged in
   in the evening, a logistic model on the SoC it came home with, around
   the weekday's share of plugged-in evenings: a car that comes home nearly
   full is plugged in less often.  The slope is regularised towards zero, so
   a few evenings cannot make it extreme.

The planner uses the model through ``assets/loader.build_journey``: the
trips a car is expected to make over the next days, between the targets of
its week.  ``expected_arrival`` says when a car that is away is expected
back, with which SoC and how likely it is plugged in then;
``likely_arrival`` walks evening by evening to the first one it is likely
plugged in (an expected session).  What the car has used today already
(``DayUse``, from its recorded SoC; else ``estimated_use_today``, by the
time of day) is not taken off again.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any, ClassVar

from .day_types import AWAY, DAY_OFF, JOURNEY, NOT_LEARNED, PUBLIC_HOLIDAY

#: A change of the SoC smaller than this (percentage points) against the
#: last counted value is noise (integer readings flipping, hourly means).
SOC_DEADBAND_PCT = 1.5
#: Hours with a SoC a day needs to count (cars report every 15–60 min, the
#: hourly statistics carry the last value on, so a whole day is normal).
MIN_HOURS_PER_DAY = 20
#: A weekday needs this many days to stand on its own; with fewer it takes
#: all days of its kind.
MIN_DAYS_PER_WEEKDAY = 3
#: A day type needs this many days on a weekday to be learned for that
#: weekday, and this many days in all to be learned on its own.
MIN_DAYS_PER_DAY_TYPE = MIN_DAYS_PER_WEEKDAY
#: Fewer days of a day type than ``MIN_DAYS_PER_DAY_TYPE`` but at least this
#: many: the type still gets a habit of its own, from these few days, with a
#: wide energy spread (``WeekdayHabit.few_days``).
MIN_FEW_DAYS_PER_DAY_TYPE = 2
#: A habit on whose days the car mostly drives takes the typical (median)
#: departure or arrival of the times that were seen once there are this many,
#: also when they were seen on fewer than half of its days (presence history
#: from Home Assistant is short, so many driving days have no times).
MIN_SEEN_TIMES = 3
#: Day types on which a car without learned days of that type is not
#: expected to drive (no fall back to its weekday, which is a commute).
NO_TRIP_WITHOUT_DAYS = frozenset({PUBLIC_HOLIDAY, DAY_OFF, AWAY, JOURNEY})
DROVE_MIN_KWH = 1.0
"""A day the car used at least this much, it drove, whether or not it was
seen leaving (a car whose presence is only known from its plug is seen
leaving only when it was plugged in before)."""
#: Days far above the rest are long trips: above Q3 + this × IQR …
OUTLIER_IQR = 3.0
#: … where the IQR is at least this (kWh), so a very regular car does not
#: lose every slightly longer day …
MIN_OUTLIER_IQR_KWH = 5.0
#: … and at least this many times the median of the other days of its
#: weekday, so a weekday that is always long (a weekly trip) is a habit.
OUTLIER_WEEKDAY_FACTOR = 2.0
#: Days with both energy and odometer needed for the energy per km.
MIN_DAYS_PER_KM = 5
#: Plug-in (or arrival) gaps shorter than this are one stay: a car moved
#: or reassigned to another charger.
MERGE_GAP = timedelta(minutes=15)
#: The evening in which a car counts as plugged in for the night.
EVENING = (time(17, 0), time(23, 59, 59))
#: The part of the day a departure is looked for in (the trip of the day,
#: not a late drive back from somewhere).
DEPARTURE_WINDOW = (time(3, 0), time(15, 0))
#: A day without an arrival takes the SoC at this time for the plug-in model.
EVENING_SOC_AT = time(18, 0)
#: Plug-in model: evenings needed (with both outcomes) to learn a slope …
MIN_PLUG_EVENINGS = 6
#: … and how strongly the slope is held towards zero (L2, per 10 % SoC).
PLUG_SLOPE_PENALTY = 2.0

WEEKDAYS = range(1, 8)


def day_kind(weekday: int) -> str:
    """``"weekday"`` (ISO 1–5) or ``"weekend"`` (6–7)."""
    return "weekday" if weekday <= 5 else "weekend"


# ---------------------------------------------------------------------------
# One day
# ---------------------------------------------------------------------------


@dataclass
class DayRecord:
    """What is known about one local day of one car."""

    day: date
    kwh: float | None = None
    """Battery energy used (kWh), from the SoC; or from the odometer
    (``source == "odometer"``); None when unknown."""
    km: float | None = None
    source: str | None = None
    """``soc`` or ``odometer``: where ``kwh`` comes from."""
    departure_min: int | None = None
    """Local minute of the day the car left home, if it did."""
    arrival_min: int | None = None
    """Local minute of the day the car came back home last, if it did."""
    plugged_evening: bool | None = None
    """Plugged in during the evening; None when nothing was observed."""
    presence: str | None = None
    """Where departure, arrival and plug-in come from: ``recorder`` (the
    car's own sensors in Home Assistant) or ``sessions`` (only Nornwatt's
    charging sessions)."""
    evening_soc_pct: float | None = None
    """SoC when the car came home (else at ``EVENING_SOC_AT``): what the
    plug-in model learns the chance of plugging in from."""
    outlier: bool = False
    excluded: bool = False
    day_type: str | None = None
    """The car's day type that day (``core/ev/day_types``), set before each fit."""

    @property
    def weekday(self) -> int:
        return self.day.isoweekday()

    @property
    def used(self) -> bool:
        """Counts for the daily use."""
        return self.kwh is not None and not self.outlier and not self.excluded

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["day"] = self.day.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> DayRecord:
        fields_ = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        fields_["day"] = date.fromisoformat(str(d["day"]))
        return cls(**fields_)


def _local_days(
    values: Mapping[datetime, float], tz: tzinfo,
) -> dict[date, list[tuple[datetime, float]]]:
    out: dict[date, list[tuple[datetime, float]]] = {}
    for ts, v in sorted(values.items()):
        if v is None or (isinstance(v, float) and math.isnan(v)):
            continue
        out.setdefault(ts.astimezone(tz).date(), []).append((ts, float(v)))
    return out


def daily_use(
    soc_hourly: Mapping[datetime, float],
    capacity_kwh: float,
    tz: tzinfo,
    today: date,
    odometer_hourly: Mapping[datetime, float] | None = None,
) -> dict[date, DayRecord]:
    """Energy and kilometres per complete local day before *today*.

    *soc_hourly*: SoC (%) per hour (start, UTC), e.g. the hourly mean from
    Home Assistant's statistics.  *odometer_hourly*: the odometer (km) at
    the end of each hour.  A day's drops include the step from the previous
    day's last hour into its first.
    """
    out: dict[date, DayRecord] = {}
    by_day = _local_days(soc_hourly, tz)
    last_counted: float | None = None
    prev_day: date | None = None
    for day in sorted(by_day):
        rows = by_day[day]
        if prev_day is None or (day - prev_day).days != 1:
            last_counted = None  # a gap: start afresh
        used = 0.0
        for _, soc in rows:
            if last_counted is None:
                last_counted = soc
            elif abs(soc - last_counted) >= SOC_DEADBAND_PCT:
                if soc < last_counted:
                    used += (last_counted - soc) / 100.0 * capacity_kwh
                last_counted = soc
        prev_day = day
        if day >= today or len(rows) < MIN_HOURS_PER_DAY:
            continue
        out[day] = DayRecord(day=day, kwh=round(used, 2), source="soc")

    if odometer_hourly:
        odo = _local_days(odometer_hourly, tz)
        end_of_day = {d: rows[-1][1] for d, rows in odo.items()}
        for day, end in end_of_day.items():
            before = end_of_day.get(day - timedelta(days=1))
            if before is None or day >= today:
                continue
            km = end - before
            if not 0 <= km <= 2000:
                continue  # a reset or a wrong reading
            rec = out.setdefault(day, DayRecord(day=day))
            rec.km = round(km, 1)
    return out


# ---------------------------------------------------------------------------
# Presence: departure, arrival, plugged in
# ---------------------------------------------------------------------------


Interval = tuple[datetime, datetime]


def merge_intervals(intervals: Iterable[Interval], gap: timedelta = MERGE_GAP) -> list[Interval]:
    """Sorted, with overlapping ones and those less than *gap* apart joined."""
    out: list[Interval] = []
    for start, end in sorted(i for i in intervals if i[1] > i[0]):
        if out and start - out[-1][1] <= gap:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def intervals_from_states(
    changes: Sequence[tuple[datetime, bool | None]], end: datetime,
) -> list[Interval]:
    """The intervals a state was true, from its changes ``(at, state)``
    (oldest first; ``None`` = unknown ends an interval)."""
    out: list[Interval] = []
    since: datetime | None = None
    for ts, state in changes:
        if state and since is None:
            since = ts
        elif not state and since is not None:
            out.append((since, ts))
            since = None
    if since is not None:
        out.append((since, end))
    return out


def _minute(ts: datetime, tz: tzinfo) -> int:
    local = ts.astimezone(tz)
    return local.hour * 60 + local.minute


def _overlaps(intervals: Sequence[Interval], start: datetime, end: datetime) -> bool:
    return any(s < end and start < e for s, e in intervals)


def presence_days(
    home: Sequence[Interval],
    plugged: Sequence[Interval],
    observed: Interval,
    tz: tzinfo,
    today: date,
) -> dict[date, tuple[int | None, int | None, bool]]:
    """Per complete local day inside *observed*: ``(departure_min,
    arrival_min, plugged_evening)``.

    *home*: when the car was at home (its location, else plugged in);
    *plugged*: when it was plugged in.  Departure is the first time it left
    home in the morning/midday window, arrival the last time it came back.
    """
    home = merge_intervals(home)
    plugged = merge_intervals(plugged)
    first, last = observed
    out: dict[date, tuple[int | None, int | None, bool]] = {}
    day = first.astimezone(tz).date() + timedelta(days=1)  # the first whole day
    while day < today:
        start = datetime.combine(day, time(0), tz)
        end = start + timedelta(days=1)
        if end > last:
            break
        lo = datetime.combine(day, DEPARTURE_WINDOW[0], tz)
        hi = datetime.combine(day, DEPARTURE_WINDOW[1], tz)
        departures = [e for _, e in home if lo <= e < hi]
        arrivals = [s for s, _ in home if start <= s < end]
        ev_lo = datetime.combine(day, EVENING[0], tz)
        ev_hi = datetime.combine(day, EVENING[1], tz)
        out[day] = (
            _minute(min(departures), tz) if departures else None,
            _minute(max(arrivals), tz) if arrivals else None,
            _overlaps(plugged, ev_lo, ev_hi),
        )
        day += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------


def quantile(values: Sequence[float], q: float) -> float:
    """The *q*-th percentile (0–100), linear between the sorted values."""
    s = sorted(values)
    if not s:
        return 0.0
    pos = (len(s) - 1) * q / 100.0
    lo = math.floor(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _hhmm(minute: float | None) -> str | None:
    if minute is None:
        return None
    m = round(minute) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


@dataclass
class WeekdayHabit:
    """What one ISO weekday looks like."""

    weekday: int
    days: int
    """Days of daily use it is learned from."""
    pooled: bool
    """True when it took all days of its kind (too few of its own)."""
    mean_kwh: float
    p50_kwh: float
    p80_kwh: float
    p95_kwh: float
    departure: str | None = None
    """Typical (median) departure, ``HH:MM`` local: when it was seen leaving on
    at least half of its days, or on ``MIN_SEEN_TIMES`` days while the car
    drives on most of them; None when it rarely leaves."""
    arrival: str | None = None
    drives_share: float | None = None
    """Share of the observed days the car drove: it was seen leaving home, or
    it used energy (``DROVE_MIN_KWH``)."""
    plug_in_share: float | None = None
    """Share of the observed evenings it was plugged in."""
    observed_days: int = 0
    """Days its departure, arrival and plug-in were observed on."""
    plugged_days: int = 0
    """Of those, the evenings it was plugged in."""
    day_type: str | None = None
    """The day type it is learned for; None for the weekday model.  With a
    day type, ``weekday`` 0 means all its days."""
    origin: dict[str, str] = field(default_factory=dict)
    """Where a value it lacked of its own came from, per value
    (``departure``, ``arrival``, ``plug_in_share``): ``type`` (its day type
    over all weekdays), ``weekday`` (the weekday model), ``kind`` (all days of
    its kind, Monday to Friday or the weekend).  A value not named is its own.
    A borrowed plug-in share brings the wider level's ``observed_days`` and
    ``plugged_days`` along."""
    few_days: bool = False
    """A day type learned from only a few days (``MIN_FEW_DAYS_PER_DAY_TYPE``):
    times from those days, its busiest day as P80 (at most the P95 of its kind
    of day) and its kind's P95 as P95."""

    def need_kwh(self, q: int) -> float:
        return {50: self.p50_kwh, 80: self.p80_kwh, 95: self.p95_kwh}.get(q, self.p80_kwh)


@dataclass
class DrivingHabits:
    """The learned habits of one car."""

    fitted_at: str
    days: int
    """Days of daily use learned from (outliers and excluded days left out)."""
    first_day: str | None
    last_day: str | None
    weekdays: dict[int, WeekdayHabit]
    outliers: int = 0
    kwh_per_km: float | None = None
    mae_kwh: float | None = None
    """Mean absolute error of predicting each day by the mean of the other
    days of its weekday (leave-one-out): how predictable the car is."""
    confident: bool = False
    """Enough days to plan with."""
    odometer_days: int = 0
    """Days whose energy came from the odometer (no SoC that day)."""
    plug_slope: float = 0.0
    """Plug-in model: change of the log-odds per 10 % more SoC on arrival
    (negative: a fuller car is plugged in less often)."""
    plug_soc_center: float | None = None
    """Plug-in model: the mean SoC on arrival the slope is centred on."""
    plug_evenings: int = 0
    """Evenings with a SoC on arrival the plug-in model learned from."""
    by_type: dict[str, dict[int, WeekdayHabit]] = field(default_factory=dict)
    """Per day type, per ISO weekday with enough days of that type."""
    types: dict[str, WeekdayHabit] = field(default_factory=dict)
    """Per day type with enough days, over all its weekdays."""

    #: The car's day type of a date (``core/ev/day_types``), set at run time by
    #: whoever plans with the habits; None: the weekday model only.  Not a
    #: field: it is never stored.
    day_type_of: ClassVar[Callable[[date], Any] | None] = None

    def resolve(self, day: date, day_type: str | None = None) -> tuple[WeekdayHabit | None, str]:
        """The habit of *day*, and which one it is: ``type_weekday`` (its day
        type on its weekday), ``type`` (its day type alone), ``weekday`` (the
        weekday model) or ``none`` (a day type without learned days on which
        the car is not expected to drive).

        *day_type*: the day's type; None asks ``day_type_of``.
        """
        if day_type is None and self.day_type_of is not None:
            found = self.day_type_of(day)
            day_type = getattr(found, "type", found)
        if day_type:
            own = self.by_type.get(day_type, {}).get(day.isoweekday())
            if own is not None:
                return own, "type_weekday"
            alone = self.types.get(day_type)
            if alone is not None:
                return alone, "type"
            if day_type in NO_TRIP_WITHOUT_DAYS:
                return None, "none"
        return self.weekdays.get(day.isoweekday()), "weekday"

    def habit_on(self, day: date, day_type: str | None = None) -> WeekdayHabit | None:
        """The habit of *day* (``resolve``)."""
        return self.resolve(day, day_type)[0]

    def need_kwh(self, day: date, q: int = 80) -> float:
        """Expected battery energy the car uses on *day* (the *q*-th percentile)."""
        habit = self.habit_on(day)
        return habit.need_kwh(q) if habit is not None else 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["weekdays"] = {str(k): asdict(v) for k, v in self.weekdays.items()}
        d["by_type"] = {t: {str(k): asdict(v) for k, v in wds.items()} for t, wds in self.by_type.items()}
        d["types"] = {t: asdict(v) for t, v in self.types.items()}
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> DrivingHabits:
        def habit(v: Mapping[str, Any]) -> WeekdayHabit:
            return WeekdayHabit(**{k: x for k, x in v.items() if k in WeekdayHabit.__dataclass_fields__})
        weekdays = {int(k): habit(v) for k, v in (d.get("weekdays") or {}).items()}
        by_type = {t: {int(k): habit(v) for k, v in (wds or {}).items()}
                   for t, wds in (d.get("by_type") or {}).items()}
        types = {t: habit(v) for t, v in (d.get("types") or {}).items()}
        rest = {k: v for k, v in d.items() if k in cls.__dataclass_fields__
                and k not in ("weekdays", "by_type", "types")}
        return cls(weekdays=weekdays, by_type=by_type, types=types, **rest)


@dataclass
class HabitsFit:
    """Inputs the fit needs beyond the days."""

    min_days: int = 14
    exclude: list[Interval] = field(default_factory=list)
    """Excluded periods (holidays, a long trip): days touching them are left out."""


def mark_days(records: dict[date, DayRecord], tz: tzinfo, fit: HabitsFit) -> float | None:
    """Fill, exclude and flag outliers in place; returns the energy per km.

    A day without SoC but with kilometres gets the energy per km × km.
    """
    both = [r for r in records.values() if r.kwh is not None and r.source == "soc"
            and r.km is not None and r.km > 5]
    kwh_per_km = None
    if len(both) >= MIN_DAYS_PER_KM:
        km = sum(r.km for r in both if r.km is not None)
        kwh_per_km = sum(r.kwh for r in both if r.kwh is not None) / km if km > 0 else None
    for r in records.values():
        if r.kwh is None and r.km is not None and kwh_per_km is not None:
            r.kwh, r.source = round(r.km * kwh_per_km, 2), "odometer"
        start = datetime.combine(r.day, time(0), tz)
        r.excluded = (_overlaps(fit.exclude, start, start + timedelta(days=1))
                      or r.day_type in NOT_LEARNED)
        r.outlier = False
    values = [r.kwh for r in records.values() if r.kwh is not None and not r.excluded]
    if len(values) >= 7:
        q1, q3 = quantile(values, 25), quantile(values, 75)
        limit = q3 + OUTLIER_IQR * max(q3 - q1, MIN_OUTLIER_IQR_KWH)
        for r in records.values():
            if r.kwh is None or r.excluded or r.kwh <= limit:
                continue
            same = [o.kwh for o in records.values() if o is not r and o.kwh is not None
                    and not o.excluded and o.weekday == r.weekday]
            r.outlier = len(same) < 2 or r.kwh > OUTLIER_WEEKDAY_FACTOR * statistics.median(same)
    return kwh_per_km


def fit_habits(
    records: dict[date, DayRecord], tz: tzinfo, now: datetime, fit: HabitsFit | None = None,
) -> DrivingHabits | None:
    """The model from the day records (marked in place); None without days."""
    fit = fit or HabitsFit()
    kwh_per_km = mark_days(records, tz, fit)
    used = sorted((r for r in records.values() if r.used), key=lambda r: r.day)
    if not used:
        return None

    def pool(weekday: int) -> tuple[list[DayRecord], bool]:
        own = [r for r in used if r.weekday == weekday]
        if len(own) >= MIN_DAYS_PER_WEEKDAY:
            return own, False
        return [r for r in used if day_kind(r.weekday) == day_kind(weekday)] or used, True

    observed = [r for r in records.values() if r.plugged_evening is not None and not r.excluded]
    # All days of each kind (Monday to Friday, the weekend): the widest level
    # a habit takes a value it lacks from.
    kinds: dict[str, WeekdayHabit] = {}
    for kind in ("weekday", "weekend"):
        rows_k = [r for r in used if day_kind(r.weekday) == kind] or used
        kinds[kind] = _habit(0, rows_k, [r for r in observed if day_kind(r.weekday) == kind], True)

    raw_weekdays: dict[int, WeekdayHabit] = {}
    for wd in WEEKDAYS:
        rows, pooled = pool(wd)
        seen = [r for r in observed if r.weekday == wd]
        if len(seen) < MIN_DAYS_PER_WEEKDAY:
            # Too few days of its own for a typical departure and arrival
            # (the plan makes a trip of them): the days of its kind.
            seen = [r for r in observed if day_kind(r.weekday) == day_kind(wd)]
        raw_weekdays[wd] = _habit(wd, rows, seen, pooled)
    weekdays = {wd: _borrow(h, [("kind", kinds[day_kind(wd)])]) for wd, h in raw_weekdays.items()}

    # Per day type: on its weekday with enough days, and over all its days
    # (from a few days on).  A value a habit lacks comes from the next wider
    # level: its type, the weekday, the kind of day.
    by_type: dict[str, dict[int, WeekdayHabit]] = {}
    types: dict[str, WeekdayHabit] = {}
    for day_type in sorted({r.day_type for r in used if r.day_type}):
        rows_t = [r for r in used if r.day_type == day_type]
        seen_t = [r for r in observed if r.day_type == day_type]
        if len(rows_t) < MIN_FEW_DAYS_PER_DAY_TYPE:
            continue
        on_weekdays = sum(1 for r in rows_t if day_kind(r.weekday) == "weekday")
        kind = kinds["weekday" if on_weekdays * 2 >= len(rows_t) else "weekend"]
        alone = _habit(0, rows_t, seen_t, False, day_type)
        if len(rows_t) < MIN_DAYS_PER_DAY_TYPE:
            alone = _few_days(alone, rows_t, kind)
        types[day_type] = _borrow(alone, [("kind", kind)])
        for wd in WEEKDAYS:
            own = [r for r in rows_t if r.weekday == wd]
            if len(own) < MIN_DAYS_PER_DAY_TYPE:
                continue
            seen = [r for r in seen_t if r.weekday == wd]
            habit = _habit(wd, own, seen if len(seen) >= MIN_DAYS_PER_DAY_TYPE else seen_t, False, day_type)
            by_type.setdefault(day_type, {})[wd] = _borrow(
                habit, [("type", alone), ("weekday", raw_weekdays[wd]), ("kind", kinds[day_kind(wd)])])

    # Leave-one-out: each day by the mean of the other days of its bucket
    # (day type and weekday, day type, weekday, kind of day).
    errors = []
    for r in used:
        if r.kwh is None:
            continue
        others: list[float] = []
        if r.day_type:
            same = [o for o in used if o is not r and o.day_type == r.day_type and o.kwh is not None]
            others = [o.kwh for o in same if o.weekday == r.weekday]
            if len(others) < MIN_DAYS_PER_DAY_TYPE - 1:
                others = [o.kwh for o in same] if len(same) >= MIN_DAYS_PER_DAY_TYPE - 1 else []
        if not others:
            others = [o.kwh for o in used if o is not r and o.weekday == r.weekday and o.kwh is not None]
        if not others:
            others = [o.kwh for o in used if o is not r and day_kind(o.weekday) == day_kind(r.weekday)
                      and o.kwh is not None]
        if others:
            errors.append(abs(r.kwh - statistics.fmean(others)))

    slope, center, evenings = _fit_plug_slope(observed, weekdays)

    return DrivingHabits(
        plug_slope=slope, plug_soc_center=center, plug_evenings=evenings,
        fitted_at=now.isoformat(),
        days=len(used),
        first_day=used[0].day.isoformat(),
        last_day=used[-1].day.isoformat(),
        weekdays=weekdays,
        outliers=sum(1 for r in records.values() if r.outlier),
        kwh_per_km=round(kwh_per_km, 4) if kwh_per_km is not None else None,
        mae_kwh=round(statistics.fmean(errors), 2) if errors else None,
        confident=len(used) >= fit.min_days,
        odometer_days=sum(1 for r in used if r.source == "odometer"),
        by_type=by_type,
        types=types,
    )


def _habit(
    weekday: int, rows: Sequence[DayRecord], seen: Sequence[DayRecord], pooled: bool,
    day_type: str | None = None,
) -> WeekdayHabit:
    """One habit from the days of daily use (*rows*) and the days whose
    presence was observed (*seen*)."""
    kwh = [r.kwh for r in rows if r.kwh is not None]
    deps = [r.departure_min for r in seen if r.departure_min is not None]
    arrs = [r.arrival_min for r in seen if r.arrival_min is not None]
    drives = sum(1 for r in seen if r.departure_min is not None or (r.kwh or 0.0) >= DROVE_MIN_KWH)

    def typical(times: list[int]) -> str | None:
        # When it leaves on most of these days; or, while the car drives on
        # most of them, from enough seen times.
        if not seen or not times:
            return None
        if len(times) * 2 >= len(seen) or (drives * 2 >= len(seen) and len(times) >= MIN_SEEN_TIMES):
            return _hhmm(statistics.median(times))
        return None

    return WeekdayHabit(
        weekday=weekday,
        days=len(rows),
        pooled=pooled,
        mean_kwh=round(statistics.fmean(kwh), 2),
        p50_kwh=round(quantile(kwh, 50), 2),
        p80_kwh=round(quantile(kwh, 80), 2),
        p95_kwh=round(quantile(kwh, 95), 2),
        departure=typical(deps),
        arrival=typical(arrs),
        drives_share=round(drives / len(seen), 2) if seen else None,
        plug_in_share=round(sum(1 for r in seen if r.plugged_evening) / len(seen), 2)
        if seen else None,
        observed_days=len(seen),
        plugged_days=sum(1 for r in seen if r.plugged_evening),
        day_type=day_type,
    )


def drives_mostly(habit: WeekdayHabit) -> bool:
    """The car drives on most of the habit's days: it was seen leaving or used
    energy (``drives_share``); without observed days, its typical day used
    energy."""
    if habit.drives_share is not None:
        return habit.drives_share >= 0.5
    return habit.p50_kwh >= DROVE_MIN_KWH


def _borrow(habit: WeekdayHabit, wider: Sequence[tuple[str, WeekdayHabit | None]]) -> WeekdayHabit:
    """*habit* with the values it lacks taken from the first of the *wider*
    habits (``(level, habit)``, narrowest first) that has them.  A departure or
    arrival only while the car drives on most of its days (a habit that stays
    home keeps none); a plug-in share when none of its evenings was observed.
    Its energy is always its own."""
    changes: dict[str, Any] = {}
    origin = dict(habit.origin)
    drives = drives_mostly(habit)
    for name in ("departure", "arrival"):
        if getattr(habit, name) is not None or not drives:
            continue
        for level, other in wider:
            if other is not None and getattr(other, name) is not None:
                changes[name], origin[name] = getattr(other, name), level
                break
    if habit.observed_days == 0:
        for level, other in wider:
            if other is not None and other.observed_days > 0:
                changes.update(plug_in_share=other.plug_in_share, observed_days=other.observed_days,
                               plugged_days=other.plugged_days)
                origin["plug_in_share"] = level
                break
    return replace(habit, **changes, origin=origin) if changes else habit


def _few_days(habit: WeekdayHabit, rows: Sequence[DayRecord], kind: WeekdayHabit) -> WeekdayHabit:
    """A day type's habit from only a few days: its busiest day as P80, at
    most the P95 of its kind of day, and that P95 as its P95."""
    busiest = max(r.kwh for r in rows if r.kwh is not None)
    p80 = round(min(busiest, max(kind.p95_kwh, habit.p50_kwh)), 2)
    return replace(habit, p80_kwh=p80, p95_kwh=round(max(p80, kind.p95_kwh), 2), few_days=True)


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x)) if x > -60 else 0.0


def weekday_plug_share(habits: DrivingHabits | WeekdayHabit | None, weekday: int | None = None) -> float:
    """The weekday's share of plugged-in evenings, smoothed (Laplace): one
    plugged and one unplugged evening are assumed on top of what was seen."""
    habit = habits.weekdays.get(weekday or 0) if isinstance(habits, DrivingHabits) else habits
    if habit is None:
        return 0.5
    return (habit.plugged_days + 1) / (habit.observed_days + 2)


def _fit_plug_slope(
    observed: Sequence[DayRecord], weekdays: Mapping[int, WeekdayHabit],
) -> tuple[float, float | None, int]:
    """``(slope per 10 % SoC, centre SoC, evenings)`` of the plug-in model:
    a one-parameter logistic regression around each weekday's share
    (``weekday_plug_share``), L2-penalised; 0 without both outcomes."""
    rows = [(r.evening_soc_pct, bool(r.plugged_evening), r.weekday) for r in observed
            if r.evening_soc_pct is not None and r.plugged_evening is not None]
    if not rows:
        return 0.0, None, 0
    center = statistics.fmean(soc for soc, _, _ in rows)
    outcomes = {y for _, y, _ in rows}
    if len(rows) < MIN_PLUG_EVENINGS or len(outcomes) < 2:
        return 0.0, round(center, 1), len(rows)
    data = [((soc - center) / 10.0, 1.0 if y else 0.0, _logit(weekday_plug_share(weekdays.get(wd))))
            for soc, y, wd in rows]
    b = 0.0
    for _ in range(50):  # Newton on the penalised log-likelihood
        grad, hess = -PLUG_SLOPE_PENALTY * b, -PLUG_SLOPE_PENALTY
        for x, y, off in data:
            p = _sigmoid(off + b * x)
            grad += (y - p) * x
            hess -= p * (1 - p) * x * x
        step = grad / hess
        b -= step
        if abs(step) < 1e-6:
            break
    return round(b, 4), round(center, 1), len(rows)


def plug_in_probability(
    habits: DrivingHabits, weekday: int, soc_pct: float | None, habit: WeekdayHabit | None = None,
) -> float:
    """Chance the car is plugged in in the evening of an ISO *weekday*,
    coming home with *soc_pct* (None: unknown, the weekday's share).
    *habit*: the day's habit (``DrivingHabits.habit_on``) whose share to
    start from, instead of the weekday's."""
    off = _logit(weekday_plug_share(habit) if habit is not None else weekday_plug_share(habits, weekday))
    if soc_pct is None or habits.plug_soc_center is None:
        return round(_sigmoid(off), 3)
    return round(_sigmoid(off + habits.plug_slope * (soc_pct - habits.plug_soc_center) / 10.0), 3)


def _parse_hhmm(value: str | None) -> time | None:
    if not value:
        return None
    hh, _, mm = value.partition(":")
    return time(int(hh), int(mm))


@dataclass(frozen=True)
class ExpectedArrival:
    """When a car that is away is expected back, and how likely it is then
    plugged in."""

    at: datetime
    """Expected arrival (UTC)."""
    soc_pct: float
    """Expected SoC on arrival."""
    probability: float
    """Chance it is plugged in that evening."""
    used_kwh: float
    """Energy still expected to be used before arriving."""


def expected_arrival(
    habits: DrivingHabits,
    now: datetime,
    tz: tzinfo,
    soc_pct: float,
    capacity_kwh: float,
    *,
    used_today_kwh: float | None = None,
    latest: time = time(23, 0),
) -> ExpectedArrival | None:
    """The car's next expected arrival home after *now*, from the learned
    arrival time of its weekday; None when the weekday has none, or it is
    later than *latest* already.

    The SoC on arrival is *soc_pct* less what the day is still expected to
    use: the weekday's typical use (P50) less *used_today_kwh*, what it has
    used since it left (None: unknown, the whole day's use).  An arrival time
    that has passed while the car is still away moves to *now*: it is late.
    """
    local = now.astimezone(tz)
    habit = habits.habit_on(local.date())
    arrival = _parse_hhmm(habit.arrival if habit else None)
    if habit is None or arrival is None or local.time() >= latest:
        return None
    at = datetime.combine(local.date(), arrival, tz)
    at = max(at, now)
    left = habit.p50_kwh if used_today_kwh is None else max(0.0, habit.p50_kwh - used_today_kwh)
    soc = max(0.0, soc_pct - left / capacity_kwh * 100.0) if capacity_kwh > 0 else soc_pct
    return ExpectedArrival(
        at=at.astimezone(now.tzinfo or tz), soc_pct=round(soc, 1),
        probability=plug_in_probability(habits, local.isoweekday(), soc, habit),
        used_kwh=round(left, 2),
    )


@dataclass
class DayUse:
    """What a car has used so far on one local day, from its recorded SoC:
    the sum of the drops, counted as ``daily_use`` does (a change within
    ``SOC_DEADBAND_PCT`` of the last counted value is noise).  A rise (it
    charged, at home or elsewhere) is no use: the drops after it count from
    the higher level.  Fed reading by reading, oldest first (``add``)."""

    day: date
    used_pct: float = 0.0
    """The drops so far (percentage points)."""
    counted_pct: float | None = None
    """The last counted SoC; None: no reading of the day yet."""
    last: datetime | None = None
    """The time of the last reading added."""

    def add(self, at: datetime, soc_pct: float) -> None:
        """One recorded reading; one not after the last is ignored."""
        if self.last is not None and at <= self.last:
            return
        self.last = at
        self.used_pct += self._drop(soc_pct)
        if self.counted_pct is None or abs(soc_pct - self.counted_pct) >= SOC_DEADBAND_PCT:
            self.counted_pct = soc_pct

    def _drop(self, soc_pct: float) -> float:
        if self.counted_pct is None or self.counted_pct - soc_pct < SOC_DEADBAND_PCT:
            return 0.0
        return self.counted_pct - soc_pct

    def used_kwh(self, capacity_kwh: float, soc_now_pct: float | None = None) -> float | None:
        """The day's use so far (kWh), with *soc_now_pct* (the live reading,
        not recorded yet) as the latest; None without a recorded reading."""
        if self.counted_pct is None:
            return None
        drops = self.used_pct + (self._drop(soc_now_pct) if soc_now_pct is not None else 0.0)
        return drops / 100.0 * capacity_kwh


def estimated_use_today(habits: DrivingHabits, now: datetime, tz: tzinfo) -> float | None:
    """What a car that is away has likely used today (kWh) when its SoC of
    the day is not known: the day's typical use (P50) times the share of the
    time from its learned departure to its learned arrival that is over.
    Before the departure nothing; None (unknown, the whole day counts) when
    the day has no learned departure and arrival, and after the arrival (it
    is late: the whole day counts, as before)."""
    local = now.astimezone(tz)
    habit = habits.habit_on(local.date())
    if habit is None:
        return None
    dep, arr = _parse_hhmm(habit.departure), _parse_hhmm(habit.arrival)
    if dep is None or arr is None or arr <= dep:
        return None
    leave = datetime.combine(local.date(), dep, tz)
    back = datetime.combine(local.date(), arr, tz)
    if local <= leave:
        return 0.0
    if local >= back:
        return None
    return habit.p50_kwh * (local - leave) / (back - leave)


@dataclass(frozen=True)
class Evening:
    """One evening of a car that is away (``likely_arrival``)."""

    at: datetime
    """Expected arrival (UTC)."""
    soc_pct: float
    """Expected SoC on arrival, after the use of this day and of every day
    before it that it was not plugged in."""
    probability: float
    """Chance it is plugged in that evening, at that SoC."""
    likely: bool
    """At least the threshold, or a day override needs the car this night."""
    for_override: bool = False
    """Likely only because a day override needs the car (``sure_before``)."""
    for_return: bool = False
    """The car comes back from days away (``away``): expected then, with
    its reserve or less."""


@dataclass(frozen=True)
class ArrivalWalk:
    """The evenings looked at until the first likely one."""

    arrival: Evening | None
    """The first likely evening; None when there is none before *until*."""
    skipped: tuple[Evening, ...] = ()
    """The evenings before it, each below the threshold: the car is assumed
    to stay unplugged and keep driving."""


def _arrival_on(habits: DrivingHabits, day: date, tz: tzinfo) -> datetime:
    """The learned arrival of *day*, local; the start of the evening when its
    weekday has none (it rarely drives that day)."""
    habit = habits.habit_on(day)
    arrival = _parse_hhmm(habit.arrival if habit else None) or EVENING[0]
    return datetime.combine(day, arrival, tz)


def likely_arrival(
    habits: DrivingHabits,
    now: datetime,
    tz: tzinfo,
    soc_pct: float,
    capacity_kwh: float,
    *,
    until: datetime,
    threshold: float,
    used_today_kwh: float | None = None,
    sure_before: Iterable[datetime] = (),
    away: Iterable[tuple[datetime, datetime]] = (),
    back_soc_pct: float | None = None,
) -> ArrivalWalk:
    """The first evening from today on a car that is away is likely plugged
    in, before *until*.

    Evening by evening: the SoC on arrival is *soc_pct* less the typical use
    (P50) of that day and of every day before it (today: less
    *used_today_kwh*, what it used since it left; None: unknown, the whole
    day).  An evening whose plug-in probability at that SoC is below
    *threshold* is skipped: the car stays unplugged and drives on.  The
    evening before a deadline in *sure_before* (a day override) counts as
    likely: the car is needed by then.  A day without a learned arrival
    takes the start of the evening; an arrival that has passed while the car
    is still away moves to *now* (it is late), also late at night.

    *away*: periods ``(leave, back)`` the car is gone (days away, a
    journey).  An evening in one is no evening at home: the car is expected
    back at its end, with *back_soc_pct* (its reserve) or the lower SoC it
    would have by then, and that evening counts as likely.
    """
    local = now.astimezone(tz)
    deadlines = sorted(d for d in sure_before if d > now)
    periods = sorted(p for p in away if p[1] > now)
    out_tz = now.tzinfo or tz
    soc = soc_pct
    skipped: list[Evening] = []
    day = local.date()
    while True:
        habit = habits.habit_on(day)
        p50 = habit.p50_kwh if habit is not None else 0.0
        if day == local.date() and used_today_kwh is not None:
            p50 = max(0.0, p50 - used_today_kwh)
        if capacity_kwh > 0:
            soc = max(0.0, soc - p50 / capacity_kwh * 100.0)
        at = max(_arrival_on(habits, day, tz), now)
        gone = next((p for p in periods if p[0] <= at < p[1]), None)
        if gone is not None:
            back = max(gone[1], now)
            if back >= until:
                return ArrivalWalk(None, tuple(skipped))
            if back_soc_pct is not None:
                soc = min(soc, back_soc_pct)
            return ArrivalWalk(Evening(
                at=back.astimezone(out_tz), soc_pct=round(soc, 1),
                probability=plug_in_probability(habits, back.astimezone(tz).isoweekday(), soc),
                likely=True, for_return=True,
            ), tuple(skipped))
        if at >= until:
            return ArrivalWalk(None, tuple(skipped))
        nxt = _arrival_on(habits, day + timedelta(days=1), tz)
        probability = plug_in_probability(habits, day.isoweekday(), soc, habit)
        sure = any(at < d <= nxt for d in deadlines)
        evening = Evening(at=at.astimezone(out_tz), soc_pct=round(soc, 1), probability=probability,
                          likely=probability >= threshold or sure,
                          for_override=sure and probability < threshold)
        if evening.likely:
            return ArrivalWalk(evening, tuple(skipped))
        skipped.append(evening)
        day += timedelta(days=1)


def next_departure(habits: DrivingHabits, after: datetime, tz: tzinfo) -> datetime | None:
    """The first learned departure after *after* (within a week), UTC."""
    local = after.astimezone(tz)
    for k in range(8):
        day = local.date() + timedelta(days=k)
        habit = habits.habit_on(day)
        dep = _parse_hhmm(habit.departure if habit is not None else None)
        if dep is None:
            continue
        at = datetime.combine(day, dep, tz)
        if at > local:
            return at.astimezone(after.tzinfo or tz)
    return None


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def later_charging_price(
    slot_prices: Iterable[tuple[datetime, float, float | None]],
    tz: tzinfo,
    hours_needed: float,
    min_days: int = 2,
) -> float | None:
    """What charging later is expected to cost (€/kWh at the wall): over the
    past days, the mean import price of the cheapest *hours_needed* hours of
    each day, averaged over the days.

    *slot_prices*: ``(slot start, hours, import price)``.  Only whole days
    (at least 20 h of prices) count; None with fewer than *min_days*.
    """
    by_day: dict[date, list[tuple[float, float]]] = {}
    for ts, hours, price in slot_prices:
        if price is None or hours <= 0:
            continue
        by_day.setdefault(ts.astimezone(tz).date(), []).append((price, hours))
    per_day = []
    need = max(0.25, hours_needed)
    for slots in by_day.values():
        if sum(h for _, h in slots) < 20:
            continue
        left, cost = need, 0.0
        for price, hours in sorted(slots):
            take = min(hours, left)
            cost += price * take
            left -= take
            if left <= 1e-9:
                break
        per_day.append(cost / (need - left))
    if len(per_day) < min_days:
        return None
    return statistics.fmean(per_day)
