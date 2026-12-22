"""Learned consumption model — daily energy × hourly shape, fitted from history.

The model is deliberately small and dependency-free.  It predicts the
consumption of one device in two stages:

1. **Daily energy** (kWh/day)

   * *temperature mode* — a hinge regression on the daily mean outdoor
     temperature::

         kwh = floor + slope · max(0, base − T)      (direction "heating")
         kwh = floor + slope · max(0, T − base)      (direction "cooling")

     Both directions are tried and the better fit wins, so the same code
     serves heat pumps and air conditioning.

   * *level mode* — used when no temperature history is available: the mean
     daily energy of the most recent days, per day type (weekday / weekend).

   On top of either, the previous day's prediction error is carried forward
   with a fitted decay factor ``rho`` — whatever temperature does not explain
   (setpoint changes, occupancy, …) tends to persist for a few days.

2. **Hourly shape** — the fraction of the daily energy that falls into each
   local hour, learned per regime (hinge active / idle) and day type.

3. **Day classes** (optional) — the household's day class of a date
   (``core/ev/day_types``: someone home all day, away, regular).  A class gets
   its own daily-energy offset on top of stage 1 and its own hourly shape,
   but only where held-out days show that it improves the forecast
   (``_evaluate_classes``); otherwise its days count as regular days, as
   they did before day classes existed.

Everything here is pure computation on plain Python data so it can be unit
tested without any backend.  Fetching history and temperature forecasts is
the job of ``plugins/learned``.
"""

from __future__ import annotations

import statistics
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from ..ev.day_types import CLASS_AWAY, CLASS_HOME, CLASS_REGULAR
from ..regional import site_zone

# A day needs at least this many hourly values to count (23 covers the
# short DST day).
_MIN_HOURS_PER_DAY = 23
# … and this many hourly temperature values for a usable daily mean.
_MIN_TEMP_HOURS_PER_DAY = 20
# Hinge base temperatures are searched in steps of this many kelvin.
_BASE_STEP_K = 0.5
# A shape bucket needs this many days before it is trusted on its own.
_MIN_DAYS_PER_SHAPE = 7
# Days further than this many robust sigmas off the curve are treated as
# outliers and dropped before the final fit.
_OUTLIER_SIGMAS = 4.0
# Upper bound for the carry-forward factor; keeps a single odd day from
# dominating the forecast for a week.
_MAX_RHO = 0.9
# The carried-forward error is clamped to this many residual std-devs.
_MAX_CARRY_SIGMAS = 3.0
# Day classes (``core/ev/day_types.HOUSEHOLD_CLASSES``).  ``regular`` is the
# class every other day has; a class needs this many labelled days of
# history before it is tried.
REGULAR = CLASS_REGULAR
#: The classes a model may give a level and shape of their own.
CLASS_CANDIDATES: tuple[str, ...] = (CLASS_HOME, CLASS_AWAY)
MIN_CLASS_DAYS = 8
# Held-out days: the number of folds.
_CV_FOLDS = 5
# A class is used when its held-out error falls by at least this share and
# this many kWh/day …
MIN_GAIN_SHARE = 0.10
MIN_GAIN_KWH = 0.05
# … and the error on regular days rises by no more than this share.
_REGULAR_TOLERANCE = 0.01
# Level mode: a day's reference level is the mean of the days of the same
# weekday/weekend type within this many days.
_LOCAL_WINDOW_DAYS = 14


@dataclass(frozen=True)
class DaySample:
    """One complete local day of history."""

    day: date
    kwh: float
    #: Daily mean outdoor temperature (°C), ``None`` when unknown.
    temp: float | None
    #: Mean power (W) per local hour 0–23.
    hourly_w: tuple[float, ...]

    @property
    def day_type(self) -> str:
        return day_type(self.day)


def day_type(day: date) -> str:
    """``"weekday"`` (Mon–Fri) or ``"weekend"``."""
    return "weekday" if day.weekday() < 5 else "weekend"


def aggregate_days(
    power_w: dict[datetime, float],
    temp_c: dict[datetime, float] | None = None,
    excluded: set[datetime] | None = None,
    tz: tzinfo | None = None,
) -> list[DaySample]:
    """Group hourly history into complete local days.

    Parameters
    ----------
    power_w:
        Mean power in watts per hour, keyed by the (timezone-aware) start of
        the hour.
    temp_c:
        Mean outdoor temperature per hour, same keying.  Optional.
    excluded:
        Hour starts whose data must not be used.  A day containing any
        excluded hour is dropped entirely — its daily energy would be wrong.
    tz:
        Timezone that defines "a day".  ``None`` means the site's time zone
        (``core/regional``), matching how forecasts are queried.
    """
    tz = tz or site_zone()
    excluded = excluded or set()
    by_day: dict[date, dict[int, list[float]]] = {}
    bad_days: set[date] = set()
    for ts, value in power_w.items():
        local = ts.astimezone(tz)
        if ts in excluded:
            bad_days.add(local.date())
            continue
        by_day.setdefault(local.date(), {}).setdefault(local.hour, []).append(value)
    # An excluded hour may have no power row at all — still poison its day.
    for ts in excluded:
        bad_days.add(ts.astimezone(tz).date())

    temp_by_day: dict[date, list[float]] = {}
    for ts, value in (temp_c or {}).items():
        temp_by_day.setdefault(ts.astimezone(tz).date(), []).append(value)

    out: list[DaySample] = []
    for day in sorted(by_day):
        if day in bad_days:
            continue
        hours = by_day[day]
        n_values = sum(len(v) for v in hours.values())
        if n_values < _MIN_HOURS_PER_DAY or len(hours) < _MIN_HOURS_PER_DAY:
            continue
        hourly = tuple(
            statistics.fmean(hours[h]) if h in hours else 0.0 for h in range(24)
        )
        mean_w = statistics.fmean(v for vals in hours.values() for v in vals)
        temps = temp_by_day.get(day, [])
        out.append(
            DaySample(
                day=day,
                kwh=mean_w * 24.0 / 1000.0,
                temp=statistics.fmean(temps) if len(temps) >= _MIN_TEMP_HOURS_PER_DAY else None,
                hourly_w=hourly,
            )
        )
    return out


@dataclass
class LearnedModel:
    """Fitted parameters.  JSON-serialisable via ``to_dict`` / ``from_dict``."""

    mode: str  # "temperature" | "level"
    # --- temperature mode -------------------------------------------------
    direction: str = "heating"  # "heating" | "cooling"
    base_temp: float = 0.0
    floor_kwh: float = 0.0
    slope_kwh_per_k: float = 0.0
    # --- level mode: day type (or "all") → kWh/day -------------------------
    level_kwh: dict[str, float] = field(default_factory=dict)
    # --- carry-forward ----------------------------------------------------
    rho: float = 0.0
    resid_std: float = 0.0
    last_residual: float = 0.0
    last_day: str | None = None  # ISO date of the day ``last_residual`` belongs to
    # --- hourly shape: key → 24 fractions summing to 1 ---------------------
    shapes: dict[str, list[float]] = field(default_factory=dict)
    # --- diagnostics ------------------------------------------------------
    n_days: int = 0
    n_outliers: int = 0
    outlier_days: list[str] = field(default_factory=list)  # ISO dates dropped by the robust pass
    r2: float = 0.0
    mae_kwh: float = 0.0
    recent_temp: float | None = None
    fitted_at: str | None = None  # ISO timestamp, set by the caller
    # --- on/off cycle of the device (``core.learning.cycle_model.CycleModel``), if any
    cycle: dict[str, Any] | None = None
    # --- day classes: class → kWh/day on top of the daily energy, for the
    # classes the model uses (their shapes are ``shapes["class:<class>"]``)
    class_offset_kwh: dict[str, float] = field(default_factory=dict)
    # What the evaluation of day classes found (``_evaluate_classes``); None
    # when the model was fitted without day classes.
    day_classes: dict[str, Any] | None = None

    # ------------------------------------------------------------------ I/O

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        # A model without day classes is saved as before they existed.
        if not out["class_offset_kwh"]:
            out.pop("class_offset_kwh")
        if out["day_classes"] is None:
            out.pop("day_classes")
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LearnedModel:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})

    # ----------------------------------------------------------- prediction

    def hinge(self, temp: float) -> float:
        """Degrees beyond the base temperature in the active direction."""
        if self.direction == "cooling":
            return max(0.0, temp - self.base_temp)
        return max(0.0, self.base_temp - temp)

    def uses_class(self, day_class: str | None) -> bool:
        """Whether *day_class* has a model of its own (else it is a regular day)."""
        return day_class is not None and day_class in self.class_offset_kwh

    def base_kwh(self, day: date, temp: float | None, day_class: str | None = None) -> float:
        """Daily energy before the carry-forward correction."""
        offset = self.class_offset_kwh.get(day_class, 0.0) if day_class else 0.0
        if self.mode == "temperature":
            t = temp if temp is not None else self.recent_temp
            if t is None:
                return self.floor_kwh + offset
            return self.floor_kwh + self.slope_kwh_per_k * self.hinge(t) + offset
        return self.level_kwh.get(day_type(day), self.level_kwh.get("all", 0.0)) + offset

    def daily_kwh(self, day: date, temp: float | None = None, day_class: str | None = None) -> float:
        """Predicted energy (kWh) for local *day* of *day_class*."""
        kwh = self.base_kwh(day, temp, day_class)
        if self.last_day and self.rho > 0.0:
            ahead = (day - date.fromisoformat(self.last_day)).days
            if ahead >= 1:
                limit = _MAX_CARRY_SIGMAS * self.resid_std
                carried = max(-limit, min(limit, self.last_residual))
                kwh += (self.rho**ahead) * carried
        return max(0.0, kwh)

    def observe(self, day: date, kwh: float, temp: float | None = None,
                day_class: str | None = None) -> None:
        """Record the actual energy of a completed *day*.

        Updates the carry-forward state without refitting, so the next
        prediction is corrected by this day's error.  The error is taken
        after the offset of the day's class, so a special day does not make
        the next regular day look wrong.
        """
        self.last_residual = kwh - self.base_kwh(day, temp, day_class)
        self.last_day = day.isoformat()

    def shape(self, day: date, temp: float | None = None, day_class: str | None = None) -> list[float]:
        """24 hourly fractions for *day*, most specific bucket available."""
        dt = day_type(day)
        keys: list[str] = [f"class:{day_class}"] if self.uses_class(day_class) else []
        if self.mode == "temperature":
            t = temp if temp is not None else self.recent_temp
            regime = "active" if t is not None and self.hinge(t) > 0.0 else "idle"
            keys += [f"{regime}|{dt}", regime]
        keys += [dt, "all"]
        for key in keys:
            if key in self.shapes:
                return self.shapes[key]
        return [1.0 / 24.0] * 24

    def power_kw(self, local_ts: datetime, temp: float | None = None,
                 day_class: str | None = None) -> float:
        """Predicted mean power (kW) for the local hour containing *local_ts*.

        *temp* is the daily mean temperature expected for that local day,
        *day_class* the household's day class of that day.
        """
        day = local_ts.date()
        # fraction of the day's kWh in a one-hour slot == mean kW in that slot
        return self.daily_kwh(day, temp, day_class) * self.shape(day, temp, day_class)[local_ts.hour]


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------


def _fit_line(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """Least squares ``y = a + b·x`` with ``a ≥ 0`` and ``b ≥ 0``.

    Returns ``(a, b, sse)``.
    """
    n = len(xs)
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    b = sxy / sxx if sxx > 0 else 0.0
    b = max(0.0, b)
    a = my - b * mx
    if a < 0.0:
        # Refit through the origin rather than predict negative energy.
        a = 0.0
        sx2 = sum(x * x for x in xs)
        b = max(0.0, sum(x * y for x, y in zip(xs, ys)) / sx2) if sx2 > 0 else 0.0
    sse = sum((y - (a + b * x)) ** 2 for x, y in zip(xs, ys))
    return a, b, sse if n else 0.0


def _fit_hinge(
    temps: list[float], kwhs: list[float]
) -> tuple[str, float, float, float, float]:
    """Best hinge over both directions.  Returns (direction, base, floor, slope, sse)."""
    # Search bases across the whole observed range.  With only one season of
    # history the base is weakly identified, but a base near the warm end
    # extrapolates best into the season not yet seen.
    lo, hi = min(temps), max(temps)
    steps = max(1, int((hi - lo) / _BASE_STEP_K) + 1)
    best: tuple[str, float, float, float, float] | None = None
    for direction in ("heating", "cooling"):
        for i in range(steps + 1):
            base = lo + i * _BASE_STEP_K
            if direction == "heating":
                xs = [max(0.0, base - t) for t in temps]
            else:
                xs = [max(0.0, t - base) for t in temps]
            floor, slope, sse = _fit_line(xs, kwhs)
            if best is None or sse < best[4]:
                best = (direction, base, floor, slope, sse)
    assert best is not None
    return best


def _fit_rho(days: list[DaySample], residuals: list[float]) -> float:
    """Lag-1 regression of residuals over pairs of consecutive calendar days."""
    num = den = 0.0
    pairs = 0
    for i in range(1, len(days)):
        if (days[i].day - days[i - 1].day).days != 1:
            continue
        num += residuals[i] * residuals[i - 1]
        den += residuals[i - 1] ** 2
        pairs += 1
    if pairs < 10 or den <= 0.0:
        return 0.0
    return max(0.0, min(_MAX_RHO, num / den))


def _fit_shapes(days: list[DaySample], model: LearnedModel) -> dict[str, list[float]]:
    sums: dict[str, list[float]] = {}
    counts: dict[str, int] = {}
    for d in days:
        total = sum(d.hourly_w)
        if total <= 0.0:
            continue
        keys = [d.day_type, "all"]
        if model.mode == "temperature" and d.temp is not None:
            regime = "active" if model.hinge(d.temp) > 0.0 else "idle"
            keys += [f"{regime}|{d.day_type}", regime]
        for key in keys:
            acc = sums.setdefault(key, [0.0] * 24)
            for h in range(24):
                # Average of per-day fractions: every day counts equally, so a
                # few very cold days do not dictate the shape.
                acc[h] += d.hourly_w[h] / total
            counts[key] = counts.get(key, 0) + 1
    shapes: dict[str, list[float]] = {}
    for key, acc in sums.items():
        if key != "all" and counts[key] < _MIN_DAYS_PER_SHAPE:
            continue
        s = sum(acc)
        shapes[key] = [v / s for v in acc] if s > 0 else [1.0 / 24.0] * 24
    return shapes


def _class_shape(days: list[DaySample]) -> list[float] | None:
    """The mean hourly fractions of *days*; None with fewer than
    ``_MIN_DAYS_PER_SHAPE`` days that used anything."""
    acc = [0.0] * 24
    n = 0
    for d in days:
        total = sum(d.hourly_w)
        if total <= 0.0:
            continue
        for h in range(24):
            acc[h] += d.hourly_w[h] / total
        n += 1
    if n < _MIN_DAYS_PER_SHAPE:
        return None
    s = sum(acc)
    return [v / s for v in acc]


class _LocalLevels:
    """The mean daily energy of the days of the same weekday/weekend type
    within ``_LOCAL_WINDOW_DAYS`` of a date: the level mode's reference,
    which follows a level that drifts over the history."""

    def __init__(self, pool: list[DaySample]) -> None:
        self._by_type: dict[str, tuple[list[int], list[float]]] = {}
        for d in sorted(pool, key=lambda d: d.day):
            ords, vals = self._by_type.setdefault(d.day_type, ([], []))
            ords.append(d.day.toordinal())
            vals.append(d.kwh)

    def ref(self, day: date) -> float | None:
        ords, vals = self._by_type.get(day_type(day), ([], []))
        o = day.toordinal()
        lo = bisect_left(ords, o - _LOCAL_WINDOW_DAYS)
        hi = bisect_right(ords, o + _LOCAL_WINDOW_DAYS)
        found = [vals[i] for i in range(lo, hi) if ords[i] != o]
        return statistics.fmean(found) if found else None


def _fit_daily(
    used: list[DaySample],
    class_of: Callable[[DaySample], str],
    classes: set[str],
    temperature: bool,
    recency_days: int,
) -> LearnedModel:
    """Stage 1 on *used*: the days of *classes* get an offset of their own
    and are left out of the regular fit; every other day is a regular day."""
    regular = [d for d in used if class_of(d) not in classes] or used
    if temperature:
        direction, base, floor, slope, _ = _fit_hinge(
            [d.temp for d in regular], [d.kwh for d in regular]  # type: ignore[misc]
        )
        model = LearnedModel(
            mode="temperature", direction=direction, base_temp=base,
            floor_kwh=floor, slope_kwh_per_k=slope,
        )
        for c in sorted(classes):
            res = [d.kwh - model.base_kwh(d.day, d.temp) for d in used if class_of(d) == c]
            if res:
                model.class_offset_kwh[c] = statistics.fmean(res)
        return model
    cutoff = regular[-1].day - timedelta(days=recency_days)
    recent = [d for d in regular if d.day > cutoff] or regular
    level = {"all": statistics.fmean(d.kwh for d in recent)}
    for dt in ("weekday", "weekend"):
        vals = [d.kwh for d in recent if d.day_type == dt]
        if len(vals) >= 4:
            level[dt] = statistics.fmean(vals)
    model = LearnedModel(mode="level", level_kwh=level)
    model.class_offset_kwh = _level_offsets(used, class_of, classes)
    return model


def _level_offsets(
    used: list[DaySample], class_of: Callable[[DaySample], str], classes: set[str]
) -> dict[str, float]:
    """Level mode: each class's mean difference to the regular days around it."""
    if not classes:
        return {}
    levels = _LocalLevels([d for d in used if class_of(d) not in classes])
    diffs: dict[str, list[float]] = {}
    for d in used:
        c = class_of(d)
        if c in classes and (ref := levels.ref(d.day)) is not None:
            diffs.setdefault(c, []).append(d.kwh - ref)
    return {c: statistics.fmean(v) for c, v in sorted(diffs.items())}


def _predictor(
    train: list[DaySample],
    class_of: Callable[[DaySample], str],
    classes: set[str],
    temperature: bool,
    recency_days: int,
) -> tuple[Callable[[DaySample], float | None], LearnedModel]:
    """The daily energy of a held-out day from a fit on *train*, and the
    model whose regular shapes go with it."""
    model = _fit_daily(train, class_of, classes, temperature, recency_days)
    model.shapes = _fit_shapes([d for d in train if class_of(d) not in classes] or train, model)
    if temperature:
        return (lambda d: model.base_kwh(d.day, d.temp, class_of(d))), model
    levels = _LocalLevels([d for d in train if class_of(d) not in classes])
    offsets = model.class_offset_kwh

    def predict(d: DaySample) -> float | None:
        ref = levels.ref(d.day)
        return None if ref is None else ref + offsets.get(class_of(d), 0.0)

    return predict, model


def _hourly_error(d: DaySample, kwh: float, shape: list[float]) -> float:
    """kWh/day the hourly forecast is off by, summed over the hours."""
    return sum(abs(kwh * f - w / 1000.0) for f, w in zip(shape, d.hourly_w))


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 3) if values else None


def _evaluate_classes(
    used: list[DaySample],
    class_of: Callable[[DaySample], str],
    candidates: tuple[str, ...],
    temperature: bool,
    recency_days: int,
) -> dict[str, Any]:
    """Decide for each class of *candidates* whether the model uses it.

    Held-out days decide (``_CV_FOLDS`` folds, each class dealt to them in turn): the
    in-sample error always falls when a class gets an offset of its own.
    A class with at least ``MIN_CLASS_DAYS`` days is used when its held-out
    error falls by ``MIN_GAIN_SHARE`` and ``MIN_GAIN_KWH`` while the error
    of the regular days rises by no more than ``_REGULAR_TOLERANCE``.  Its
    hourly shape is used when it fits the class's held-out hours better.
    """
    counts = Counter(class_of(d) for d in used)
    report: dict[str, Any] = {"classes": {}, "regular": {"days": counts.get(REGULAR, 0)}, "used": []}
    for c in candidates:
        report["classes"][c] = {"days": counts.get(c, 0), "needed": MIN_CLASS_DAYS, "used": False,
                                "shape": False, "reason": "too_few_days",
                                "mae_without": None, "mae_with": None}
    eligible = {c for c in candidates if counts.get(c, 0) >= MIN_CLASS_DAYS}
    if not eligible:
        return report

    without: dict[str, list[float]] = {}
    with_: dict[str, list[float]] = {}
    hour_generic: dict[str, list[float]] = {}
    hour_class: dict[str, list[float]] = {}
    # The days of each class are dealt to the folds in turn, so every fold
    # trains on days of every class, also when the labels recur regularly.
    seen: Counter[str] = Counter()
    fold: list[int] = []
    for d in used:
        c = class_of(d)
        fold.append(seen[c] % _CV_FOLDS)
        seen[c] += 1
    for k in range(_CV_FOLDS):
        train = [d for d, f in zip(used, fold) if f != k]
        test = [d for d, f in zip(used, fold) if f == k]
        if not train or not test:
            continue
        base, _ = _predictor(train, class_of, set(), temperature, recency_days)
        cand, cand_model = _predictor(train, class_of, eligible, temperature, recency_days)
        shapes = {c: _class_shape([d for d in train if class_of(d) == c]) for c in eligible}
        for d in test:
            a, b = base(d), cand(d)
            if a is None or b is None:
                continue
            c = class_of(d)
            key = c if c in eligible else REGULAR
            without.setdefault(key, []).append(abs(max(0.0, a) - d.kwh))
            with_.setdefault(key, []).append(abs(max(0.0, b) - d.kwh))
            if key in eligible and shapes[key] is not None:
                generic = cand_model.shape(d.day, d.temp)
                hour_generic.setdefault(key, []).append(_hourly_error(d, max(0.0, b), generic))
                hour_class.setdefault(key, []).append(_hourly_error(d, max(0.0, b), shapes[key]))

    reg_without, reg_with = _mean(without.get(REGULAR, [])), _mean(with_.get(REGULAR, []))
    report["regular"].update(mae_without=reg_without, mae_with=reg_with)
    regular_ok = (reg_without is None or reg_with is None
                  or reg_with <= reg_without * (1.0 + _REGULAR_TOLERANCE) + 1e-9)
    for c in sorted(eligible):
        entry = report["classes"][c]
        mae_without, mae_with = _mean(without.get(c, [])), _mean(with_.get(c, []))
        entry.update(mae_without=mae_without, mae_with=mae_with)
        if mae_without is None or mae_with is None:
            entry["reason"] = "too_few_days"
            continue
        gain = mae_without - mae_with
        if gain < max(MIN_GAIN_KWH, MIN_GAIN_SHARE * mae_without):
            entry["reason"] = "no_improvement"
        elif not regular_ok:
            entry["reason"] = "worse_on_regular_days"
        else:
            entry.update(used=True, reason=None)
            generic, own = hour_generic.get(c, []), hour_class.get(c, [])
            entry["shape"] = bool(own) and statistics.fmean(own) <= statistics.fmean(generic)
            report["used"].append(c)
    return report


def fit(
    days: list[DaySample],
    *,
    min_days: int = 14,
    min_temp_days: int = 30,
    recency_days: int = 28,
    day_classes: Mapping[date, str] | None = None,
) -> LearnedModel | None:
    """Fit a model to *days* (as returned by ``aggregate_days``).

    Returns ``None`` when there are fewer than *min_days* usable days.
    Temperature mode needs *min_temp_days* days with a known temperature;
    otherwise the fit falls back to level mode over the last *recency_days*.

    *day_classes*: the household's day class of each date (a date not in it
    is a regular day).  With it the fit tries a model per class
    (``_evaluate_classes``) and records what it found in ``day_classes``;
    without it the model is the same as before day classes existed.
    """
    days = sorted(days, key=lambda d: d.day)
    if len(days) < min_days:
        return None

    labels = day_classes or {}

    def class_of(d: DaySample) -> str:
        return labels.get(d.day, REGULAR)

    with_temp = [d for d in days if d.temp is not None]
    temperature = len(with_temp) >= min_temp_days
    used = with_temp if temperature else days
    report = None
    if day_classes is not None:
        report = _evaluate_classes(used, class_of, CLASS_CANDIDATES, temperature, recency_days)
    classes = set(report["used"]) if report else set()
    model = _fit_daily(used, class_of, classes, temperature, recency_days)
    if temperature:
        # One robust pass: drop days far off the curve (meter faults, guests,
        # a backup heater running) and refit.
        res = [d.kwh - model.base_kwh(d.day, d.temp, class_of(d)) for d in used]
        sigma = 1.4826 * statistics.median(abs(r) for r in res)
        if sigma > 0.0:
            kept = [d for d, r in zip(used, res) if abs(r) <= _OUTLIER_SIGMAS * sigma]
            if min_temp_days <= len(kept) < len(used):
                n_outliers = len(used) - len(kept)
                kept_days = {d.day for d in kept}
                outlier_days = [d.day.isoformat() for d in used if d.day not in kept_days]
                used = kept
                model = _fit_daily(used, class_of, classes, temperature, recency_days)
                model.n_outliers = n_outliers
                model.outlier_days = outlier_days
        tail = used[-3:]
        model.recent_temp = statistics.fmean(d.temp for d in tail)  # type: ignore[misc]

    residuals = [d.kwh - model.base_kwh(d.day, d.temp, class_of(d)) for d in used]
    mean_kwh = statistics.fmean(d.kwh for d in used)
    sst = sum((d.kwh - mean_kwh) ** 2 for d in used)
    sse = sum(r * r for r in residuals)
    model.n_days = len(used)
    model.r2 = 1.0 - sse / sst if sst > 0 else 0.0
    model.mae_kwh = statistics.fmean(abs(r) for r in residuals)
    model.resid_std = statistics.pstdev(residuals) if len(residuals) > 1 else 0.0
    model.rho = _fit_rho(used, residuals)
    model.last_residual = residuals[-1]
    model.last_day = used[-1].day.isoformat()
    model.shapes = _fit_shapes([d for d in used if class_of(d) not in classes] or used, model)
    for c in sorted(classes):
        if report and report["classes"][c]["shape"]:
            shape = _class_shape([d for d in used if class_of(d) == c])
            if shape is not None:
                model.shapes[f"class:{c}"] = shape
    model.day_classes = report
    return model
