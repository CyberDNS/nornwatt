"""Cycle model of an on/off consumer: short-term forecast from its live state.

A heat pump, a freezer or a fridge does not draw its average power: it runs
at about its full power for a while, then pauses.  The daily model
(``core/learning/learned_model.py``) spreads the day's energy over an average hourly
shape, which is right on average but almost never what happens in the next
quarter of an hour.  Knowing whether the device runs now and for how long, the
next slots are much better predicted.

This module learns from a device's own 5-minute history

* the power while on and while off, and the threshold between them,
* the run and pause lengths, as a scale (a line over the day's energy, so runs
  get longer on cold days) times a distribution of ratios to that scale,
* which short bursts are not cycles (a defrost or hot-water spike well above
  the usual power while on): they are left out of the run and pause lengths
  (the pause around a spike counts as one pause) and stay in the daily model,

and from a state (on or off, since when) computes the expected power per
5 minutes ahead by a renewal calculation over the run and pause lengths,
given the time already spent in the current state.  ``blend_weight`` fades
that into the daily model's forecast, which takes over completely after one
typical cycle.

A compact record of the runs and pauses seen (day, length, the day's energy)
is kept in the fitted model, so the dependence on the day's energy covers far
more than the ~2 weeks of 5-minute history that are kept.

Pure computation on plain Python data, like ``learned_model``.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from ..regional import site_zone

STEP_MIN = 5
"""Resolution of the history and of the expected power (minutes)."""
_STEP = timedelta(minutes=STEP_MIN)

# The power levels come from the 5th and 95th percentile of the history; a
# device is cycling when the upper one is clearly above the lower one …
_MIN_ON_OFF_RATIO = 3.0
# … and few 5-minute values lie between the two levels (a household baseline
# or a modulating heater spreads over the whole range).
_MAX_BETWEEN_SHARE = 0.15
# A cycling device is on in at least this share of the 5-minute values (and
# off in as many).
_MIN_STATE_SHARE = 0.02
# A spike is above the usual power while on by this many times the spread of
# that power (median to 90th percentile).
_SPIKE_SPREADS = 4.0
# The record of runs and pauses reaches back this far.
_RECORD_DAYS = 400
# A line of length over daily energy needs cycles on this many days and this
# range of daily energy; else the lengths do not depend on it.
_MIN_LINE_DAYS = 5
_MIN_LINE_RANGE_KWH = 2.0
# The scale of a length is never below this share of the mean length.
_MIN_SCALE_SHARE = 0.25
# The correction is used once the device's cycles of this many days are seen …
_MIN_CYCLE_DAYS = 3
# … and never with fewer runs than this.
_MIN_CYCLES_FLOOR = 20
# The fade lasts one typical cycle (median run + median pause), within these.
_MIN_FADE_MIN = 60
_MAX_FADE_MIN = 240
# The history needs at least this many 5-minute values to learn from (a day).
_MIN_ROWS = 288
# The quantiles of when the current state ends that are shown.
_QUANTILES = (0.25, 0.5, 0.75)


def _quantile(sorted_values: list[float], q: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, int(q * len(sorted_values))))
    return sorted_values[idx]


@dataclass(frozen=True)
class Segment:
    """A run (``on``) or a pause, in 5-minute steps."""

    on: bool
    start: datetime
    steps: int
    peak_w: float


@dataclass
class CycleModel:
    """Fitted cycle parameters.  JSON-serialisable via ``to_dict`` / ``from_dict``."""

    on_w: float
    off_w: float
    threshold_w: float
    #: A run of at most ``spike_max_min`` peaking above ``spike_w`` is a spike.
    spike_w: float
    spike_max_min: int
    #: Length of a run (minutes) = run_a + run_b · daily kWh, times a ratio.
    run_a: float = 0.0
    run_b: float = 0.0
    pause_a: float = 0.0
    pause_b: float = 0.0
    #: Daily energy range the lines were fitted on (prediction is clamped to it).
    kwh_min: float | None = None
    kwh_max: float | None = None
    n_runs: int = 0
    n_pauses: int = 0
    n_spikes: int = 0
    n_days: int = 0
    min_cycles: int = _MIN_CYCLES_FLOOR
    fade_min: int = 120
    #: "YYYY-MM-DD r|p minutes kwh|-" per run / pause, oldest first.
    records: list[str] = field(default_factory=list)

    _run_ratios: list[float] = field(default_factory=list, init=False, repr=False, compare=False)
    _pause_ratios: list[float] = field(default_factory=list, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._ratios()

    # ------------------------------------------------------------------ I/O

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__ if not k.startswith("_")}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CycleModel:
        known = {k for k in cls.__dataclass_fields__ if not k.startswith("_")}
        return cls(**{k: v for k, v in data.items() if k in known})

    # -------------------------------------------------------------- lengths

    def _records(self) -> list[tuple[date, bool, int, float | None]]:
        out = []
        for rec in self.records:
            day, kind, minutes, kwh = rec.split()
            out.append((date.fromisoformat(day), kind == "r", int(minutes),
                        None if kwh == "-" else float(kwh)))
        return out

    def _ratios(self) -> None:
        runs: list[float] = []
        pauses: list[float] = []
        for _day, on, minutes, kwh in self._records():
            scale = self.scale_min(on, kwh)
            if scale > 0:
                (runs if on else pauses).append(minutes / scale)
        self._run_ratios = sorted(runs)
        self._pause_ratios = sorted(pauses)

    def scale_min(self, on: bool, kwh: float | None) -> float:
        """Typical length (minutes) of a run or pause on a day of *kwh*;
        *kwh* is clamped to the range the line was fitted on."""
        a, b = (self.run_a, self.run_b) if on else (self.pause_a, self.pause_b)
        if b == 0.0 or self.kwh_min is None or self.kwh_max is None:
            return a
        lo, hi = self.kwh_min, self.kwh_max
        middle = a + b * (lo + hi) / 2
        if kwh is None:
            return middle
        return max(_MIN_SCALE_SHARE * middle, a + b * min(hi, max(lo, kwh)))

    def lengths_min(self, on: bool, kwh: float | None) -> list[float]:
        """The run (or pause) lengths expected on a day of *kwh* (minutes)."""
        scale = self.scale_min(on, kwh)
        return [r * scale for r in (self._run_ratios if on else self._pause_ratios)]

    def typical_min(self, on: bool, kwh: float | None) -> float:
        """Median run (or pause) length on a day of *kwh* (minutes)."""
        lengths = self.lengths_min(on, kwh)
        return statistics.median(lengths) if lengths else 0.0

    @property
    def usable(self) -> bool:
        """Enough runs are seen for the short-term correction."""
        return self.n_runs >= self.min_cycles and bool(self._run_ratios) and bool(self._pause_ratios)

    # ----------------------------------------------------------- prediction

    def state(self, rows: list[tuple[datetime, float]]) -> tuple[bool, int, datetime] | None:
        """``(on, steps in that state, start of the last row)`` from the
        latest 5-minute rows (oldest first), or ``None`` without rows.

        A spike while paused does not end the pause.  A state longer than
        *rows* counts as long as *rows*.
        """
        if not rows:
            return None
        segments = _segments(_blocks(sorted(rows))[-1], self.threshold_w)
        segments = _drop_spikes(segments, self.spike_w, self.spike_max_min // STEP_MIN)
        # A short burst that is still going counts as a run: it may become one.
        last = segments[-1]
        return last.on, last.steps, max(rows)[0]

    def expected_w(self, on: bool, steps_in_state: int, kwh: float | None,
                   n_steps: int) -> list[float]:
        """Expected mean power (W) of each of the next *n_steps* 5-minute
        steps, for a device that has been on (or off) for *steps_in_state*
        steps (the last of them the step just observed)."""
        p_on = self.on_probability(on, steps_in_state, kwh, n_steps)
        return [self.off_w + (self.on_w - self.off_w) * p for p in p_on]

    def on_probability(self, on: bool, steps_in_state: int, kwh: float | None,
                       n_steps: int) -> list[float]:
        """Probability that the device is on in each of the next *n_steps*
        steps (a renewal calculation over the run and pause lengths)."""
        return self._renewal(on, steps_in_state, kwh, n_steps)[2]

    def _renewal(self, on: bool, steps_in_state: int, kwh: float | None,
                 n_steps: int) -> tuple[list[float], list[float], list[float]]:
        """Per step ahead (0 = the next): the probability that the current
        state still holds, that the state after it ends (the next run of a
        running device starts) in that step, and that the device is on.
        Each value depends only on the steps before it, so a longer
        *n_steps* does not change the earlier ones."""
        run_pmf = _pmf(self.lengths_min(True, kwh))
        pause_pmf = _pmf(self.lengths_min(False, kwh))
        run_surv = _survival(run_pmf)
        cur_pmf = run_pmf if on else pause_pmf
        next_pmf = pause_pmf if on else run_pmf
        cur_surv = _survival(cur_pmf)
        n = max(1, steps_in_state)
        seen = _at(cur_surv, n - 1)

        # Probability that the current state still holds at step k (0 = next).
        if seen <= 0.0:
            # Longer than ever seen: it ends now.
            holds = [0.0] * n_steps
        else:
            holds = [_at(cur_surv, n + k) / seen for k in range(n_steps)]

        run_start = [0.0] * n_steps
        pause_start = [0.0] * n_steps
        ends = [0.0] * n_steps
        after = [0.0] * n_steps
        prev = 1.0
        for k in range(n_steps):
            ends[k] = prev - holds[k]
            prev = holds[k]
            if on:
                pause_start[k] += ends[k]
            else:
                run_start[k] += ends[k]
            for j in range(k):
                d = k - j
                run_start[k] += pause_start[j] * _at(pause_pmf, d)
                pause_start[k] += run_start[j] * _at(run_pmf, d)
                after[k] += ends[j] * _at(next_pmf, d)
        out = []
        for k in range(n_steps):
            p = holds[k] if on else 0.0
            p += sum(run_start[j] * _at(run_surv, k - j) for j in range(k + 1))
            out.append(min(1.0, max(0.0, p)))
        return holds, after, out

    def timing(self, on: bool, steps_in_state: int, kwh: float | None,
               n_steps: int) -> dict[str, Any]:
        """When the current state likely ends, in steps ahead (0 = the next
        step is the first of the new state): ``end`` maps the quantiles
        0.25, 0.5 and 0.75 to a step, ``next`` is the median step in which
        the state after this one ends (for a running device: the next run
        starts).  A step is ``None`` when the quantile is not reached within
        *n_steps*.  ``holds`` and ``on`` are the per-step probabilities they
        come from."""
        holds, after, p_on = self._renewal(on, steps_in_state, kwh, n_steps)

        def first(cdf: list[float], q: float) -> int | None:
            return next((k for k, v in enumerate(cdf) if v >= q - 1e-9), None)

        ended = [1.0 - h for h in holds]
        done: list[float] = []
        total = 0.0
        for v in after:
            total += v
            done.append(total)
        return {"end": {q: first(ended, q) for q in _QUANTILES}, "next": first(done, 0.5),
                "holds": holds, "on": p_on}

    def blend_weight(self, lead: timedelta) -> float:
        """Weight of the short-term value *lead* ahead of the last reading:
        1 now, falling linearly to 0 after ``fade_min``."""
        minutes = lead.total_seconds() / 60.0
        if minutes <= 0:
            return 1.0
        return max(0.0, 1.0 - minutes / self.fade_min)

    def summary(self, kwh: float | None) -> dict[str, Any]:
        """What was learned, for the Learning tab: lengths at a few daily
        energies (the typical day and the ends of the range)."""
        points = sorted({round(v, 1) for v in (self.kwh_min, kwh, self.kwh_max) if v is not None})
        return {
            "on_kw": round(self.on_w / 1000.0, 3),
            "off_kw": round(self.off_w / 1000.0, 3),
            "threshold_kw": round(self.threshold_w / 1000.0, 3),
            "spike_kw": round(self.spike_w / 1000.0, 3),
            "spike_max_min": self.spike_max_min,
            "n_runs": self.n_runs,
            "n_pauses": self.n_pauses,
            "n_spikes": self.n_spikes,
            "n_days": self.n_days,
            "min_cycles": self.min_cycles,
            "fade_min": self.fade_min,
            "lengths": [
                {"kwh": e, "run_min": round(self.typical_min(True, e)),
                 "pause_min": round(self.typical_min(False, e))}
                for e in points
            ],
        }


def _at(values: list[float], i: int) -> float:
    return values[i] if 0 <= i < len(values) else 0.0


def _pmf(lengths_min: list[float]) -> list[float]:
    """Probability of each length in steps (index = steps; index 0 is 0)."""
    if not lengths_min:
        return [0.0, 1.0]
    steps = [max(1, round(m / STEP_MIN)) for m in lengths_min]
    pmf = [0.0] * (max(steps) + 1)
    for s in steps:
        pmf[s] += 1.0 / len(steps)
    return pmf


def _survival(pmf: list[float]) -> list[float]:
    """``P(length > i)`` for i = 0 … len(pmf) − 1."""
    out = []
    remaining = 1.0
    for p in pmf:
        remaining -= p
        out.append(max(0.0, remaining))
    return out


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------


def _segments(rows: list[tuple[datetime, float]], threshold_w: float) -> list[Segment]:
    """Runs and pauses in contiguous *rows* (no gaps)."""
    out: list[Segment] = []
    for ts, watts in rows:
        on = watts > threshold_w
        if out and out[-1].on == on:
            last = out[-1]
            out[-1] = Segment(on, last.start, last.steps + 1, max(last.peak_w, watts))
        else:
            out.append(Segment(on, ts, 1, watts))
    return out


def _drop_spikes(segments: list[Segment], spike_w: float, spike_max_steps: int,
                 counter: list[int] | None = None) -> list[Segment]:
    """Turn spikes (short runs peaking above *spike_w*) into pause and merge
    them with the pauses around them.  The last segment (still going) is kept."""
    out: list[Segment] = []
    for i, seg in enumerate(segments):
        if (seg.on and i < len(segments) - 1 and seg.steps <= spike_max_steps
                and seg.peak_w > spike_w):
            if counter is not None:
                counter[0] += 1
            seg = Segment(False, seg.start, seg.steps, 0.0)
        if out and out[-1].on == seg.on:
            last = out[-1]
            out[-1] = Segment(seg.on, last.start, last.steps + seg.steps, max(last.peak_w, seg.peak_w))
        else:
            out.append(seg)
    return out


def _blocks(rows: list[tuple[datetime, float]]) -> list[list[tuple[datetime, float]]]:
    """*rows* split at gaps."""
    blocks: list[list[tuple[datetime, float]]] = []
    prev: datetime | None = None
    for ts, watts in rows:
        if prev is None or ts - prev != _STEP:
            blocks.append([])
        blocks[-1].append((ts, watts))
        prev = ts
    return blocks


def _levels(values: list[float]) -> tuple[float, float, float] | str:
    """``(off, on, threshold)`` in W, or why the device does not cycle."""
    ws = sorted(values)
    lo, hi = _quantile(ws, 0.05), _quantile(ws, 0.95)
    if hi <= 0 or hi < _MIN_ON_OFF_RATIO * max(lo, 0.0) or hi - lo <= 0:
        return "no clear on/off pattern"
    mid = (lo + hi) / 2
    off = statistics.median([w for w in ws if w < mid] or [lo])
    on = statistics.median([w for w in ws if w >= mid] or [hi])
    if on < _MIN_ON_OFF_RATIO * max(off, 0.0) or on <= off:
        return "no clear on/off pattern"
    span = on - off
    between = sum(1 for w in ws if off + 0.25 * span < w < on - 0.25 * span) / len(ws)
    on_share = sum(1 for w in ws if w > mid) / len(ws)
    if between > _MAX_BETWEEN_SHARE:
        return "no clear on/off pattern"
    if not _MIN_STATE_SHARE <= on_share <= 1 - _MIN_STATE_SHARE:
        return "no on/off cycles"
    return off, on, (off + on) / 2


def _fit_line(xs: list[float], ys: list[float]) -> tuple[float, float]:
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return my, 0.0
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return my - b * mx, b


def fit_cycles(
    rows: list[tuple[datetime, float]],
    day_kwh: dict[date, float],
    *,
    previous: CycleModel | None = None,
    now: datetime,
    tz: tzinfo | None = None,
) -> tuple[CycleModel | None, str | None]:
    """Fit the cycle model on 5-minute *rows* (``(bucket start, mean W)``,
    oldest first) and the known energy of each local day (*day_kwh*).

    *previous* contributes its record of older runs and pauses.  Returns
    ``(model, None)`` or ``(None, why not)``.  *tz*: the zone of the local
    days (None: the site's, ``core/regional``).
    """
    tz = tz or site_zone()
    rows = sorted((ts, w) for ts, w in rows if w is not None)
    if len(rows) < _MIN_ROWS:
        if previous is not None:
            return previous, None
        return None, "too little 5-minute history"
    levels = _levels([w for _, w in rows])
    if isinstance(levels, str):
        return None, levels
    off, on, threshold = levels

    blocks = [_segments(b, threshold) for b in _blocks(rows)]
    # The usual power while on: the inner steps of the longer runs.
    inner = sorted(w for block in _blocks(rows) for w in _inner_on(block, threshold))
    if not inner:
        return None, "no complete runs"
    med = statistics.median(inner)
    spike_w = med + _SPIKE_SPREADS * max(_quantile(inner, 0.9) - med, 0.02 * med)
    # How long the bursts above it last: most are a step or two.
    bursts = sorted(b for block in _blocks(rows) for b in _bursts(block, spike_w))
    spike_max_steps = (int(_quantile([float(b) for b in bursts], 0.9)) + 1) if bursts else 1

    spikes = [0]
    complete: list[Segment] = []
    for block in blocks:
        segs = _drop_spikes(block, spike_w, spike_max_steps, spikes)
        # The first and the last segment of a block are cut off.
        complete += segs[1:-1]
    runs = [s for s in complete if s.on]
    pauses = [s for s in complete if not s.on]
    if not runs or not pauses:
        return None, "no complete runs"

    # Records: the new window replaces what the previous record has for the
    # days it covers completely.
    first_day = (rows[0][0].astimezone(tz) + timedelta(days=1)).date()
    cutoff = (now.astimezone(tz) - timedelta(days=_RECORD_DAYS)).date()
    kept = [r for r in (previous.records if previous else [])
            if cutoff <= date.fromisoformat(r.split()[0]) < first_day]
    new = []
    for seg in complete:
        day = seg.start.astimezone(tz).date()
        if day < first_day:
            continue
        kwh = day_kwh.get(day)
        new.append(f"{day.isoformat()} {'r' if seg.on else 'p'} {seg.steps * STEP_MIN} "
                   f"{'-' if kwh is None else f'{kwh:.1f}'}")
    records = kept + new

    model = CycleModel(on_w=on, off_w=off, threshold_w=threshold, spike_w=spike_w,
                       spike_max_min=spike_max_steps * STEP_MIN, records=records)
    parsed = model._records()
    known_kwh = [k for _d, _r, _m, k in parsed if k is not None]
    if known_kwh and max(known_kwh) - min(known_kwh) >= _MIN_LINE_RANGE_KWH:
        model.kwh_min, model.kwh_max = min(known_kwh), max(known_kwh)
    for is_run in (True, False):
        items = [(kwh, minutes) for _d, r, minutes, kwh in parsed if r == is_run]
        known = [(k, m) for k, m in items if k is not None]
        days = {d for d, r, _m, k in parsed if r == is_run and k is not None}
        if model.kwh_min is not None and len(days) >= _MIN_LINE_DAYS:
            a, b = _fit_line([k for k, _ in known], [m for _, m in known])
        else:
            a, b = statistics.fmean(m for _, m in items), 0.0
        if is_run:
            model.run_a, model.run_b = a, b
        else:
            model.pause_a, model.pause_b = a, b
    model._ratios()
    model.n_runs = sum(1 for _d, r, _m, _k in parsed if r)
    model.n_pauses = len(parsed) - model.n_runs
    model.n_spikes = spikes[0]
    model.n_days = len({d for d, *_ in parsed})
    window_days = max(1.0, (rows[-1][0] - rows[0][0]).total_seconds() / 86400.0)
    per_day = len(runs) / window_days
    model.min_cycles = max(_MIN_CYCLES_FLOOR, math.ceil(_MIN_CYCLE_DAYS * per_day))
    cycle = statistics.median(s.steps for s in runs) + statistics.median(s.steps for s in pauses)
    model.fade_min = int(min(_MAX_FADE_MIN, max(_MIN_FADE_MIN, cycle * STEP_MIN)))
    return model, None


def _inner_on(rows: list[tuple[datetime, float]], threshold: float) -> list[float]:
    """Powers of the inner steps of runs of at least three steps."""
    out: list[float] = []
    run: list[float] = []
    for _ts, w in [*rows, (None, -math.inf)]:
        if w > threshold:
            run.append(w)
            continue
        if len(run) >= 3:
            out += run[1:-1]
        run = []
    return out


def _bursts(rows: list[tuple[datetime, float]], level: float) -> list[int]:
    """Lengths (steps) of the stretches above *level*."""
    out: list[int] = []
    n = 0
    for _ts, w in rows:
        if w > level:
            n += 1
        elif n:
            out.append(n)
            n = 0
    if n:
        out.append(n)
    return out


# ---------------------------------------------------------------------------
# Short-term forecast
# ---------------------------------------------------------------------------

SLOT = timedelta(minutes=15)
"""Resolution of the short-term points (the plan's step)."""
MAX_STATE_AGE = timedelta(minutes=15)
"""The latest reading must be this recent for the state to be trusted."""


def recent_rows(rows: list[tuple[datetime, float]], now: datetime) -> list[tuple[datetime, float]]:
    """The 5-minute rows that tell the current state: at least half of
    their bucket has passed (the open bucket of the last minutes is too
    noisy to tell whether the device just started or stopped)."""
    return sorted((ts, w) for ts, w in rows if w is not None and ts + _STEP / 2 <= now)


def short_term(
    model: CycleModel,
    rows: list[tuple[datetime, float]],
    now: datetime,
    kwh: float | None,
    base_kw: Any,
) -> tuple[list[tuple[datetime, float]], dict[str, Any]] | str:
    """Blended short-term points ``(slot start, kW)`` from the slot of *now*
    up to the full hour after the fade ends, and the state they come from;
    or why there are none.

    *rows* are the device's latest 5-minute rows (``recent_rows``), *kwh* the
    expected energy of today, *base_kw(ts)* the daily model's value for the
    slot starting at *ts*.  The last points carry the daily model's value
    unchanged, so the forecast continues with it.
    """
    if not model.usable:
        return "too few cycles seen"
    state = model.state(rows)
    if state is None:
        return "no current power reading"
    on, steps, last_ts = state
    first_future = last_ts + _STEP
    if now - first_future > MAX_STATE_AGE:
        return "the power reading is stale"
    fade = timedelta(minutes=model.fade_min)
    n_steps = int(fade / _STEP) + 1
    start = now - timedelta(minutes=now.minute % 15, seconds=now.second,
                            microseconds=now.microsecond)
    fade_end = first_future + fade
    end = fade_end.replace(minute=0, second=0, microsecond=0)
    if end < fade_end:
        end += timedelta(hours=1)
    # The times reach to the end of the points; the power to the fade's end.
    timing = model.timing(on, steps, kwh, max(n_steps, int((end - first_future) / _STEP)))
    expected = [model.off_w + (model.on_w - model.off_w) * p for p in timing["on"][:n_steps]]
    points: list[tuple[datetime, float]] = []
    slots: list[dict[str, Any]] = []
    slot = start
    per_slot = int(SLOT / _STEP)
    while slot < end:
        base = base_kw(slot)
        weight = model.blend_weight(slot + SLOT / 2 - first_future)
        value = base
        if weight > 0:
            idxs = [idx for i in range(per_slot)
                    if 0 <= (idx := int((slot + _STEP * i - first_future) / _STEP)) < n_steps]
            # The rest of the current slot (its steps already read): what comes next.
            idxs = idxs or [0]
            value = (weight * statistics.fmean(expected[i] for i in idxs) / 1000.0
                     + (1 - weight) * base)
            slots.append({"t": slot.isoformat(),
                          "hold": round(statistics.fmean(timing["holds"][i] for i in idxs), 3),
                          "on": round(statistics.fmean(timing["on"][i] for i in idxs), 3)})
        points.append((slot, value))
        slot += SLOT

    def at(k: int | None) -> str | None:
        return (first_future + _STEP * k).isoformat() if k is not None else None

    info = {"on": on, "since": (first_future - _STEP * steps).isoformat(),
            "minutes": steps * STEP_MIN, "reading_at": last_ts.isoformat(),
            # When the current state likely ends: the median and the middle half.
            "end": {"p25": at(timing["end"][0.25]), "p50": at(timing["end"][0.5]),
                    "p75": at(timing["end"][0.75])},
            # A running device: when the next run likely starts; a paused one:
            # how long the run it starts likely lasts.
            "next_start": at(timing["next"]) if on else None,
            "run_min": None if on else round(model.typical_min(True, kwh)),
            # Per corrected slot: the probability that the state still holds and
            # that the device is on.
            "slots": slots}
    return points, info
