"""Power curve: the most power a battery or car takes or gives at each SoC (#203).

Batteries and cars slow down near full (CC/CV taper), and many batteries
give less power near empty.  The rated power is right only in the middle.

Measurement
-----------
Every control tick, per device: the power the control loop asked for, the
measured power and the SoC.  A tick is **limited** when the device was
asked for clearly more than it gives (``requested ≥ measured × 1.1 + 100 W``,
same direction) and **followed** otherwise.  A car asked for its full
power (the most the charger is sent, at a charger that is not the
bottleneck) counts as limited already when it takes a little less
(``measured ≤ requested × 0.98 − 50 W``): a car that takes 10.4 kW at an
11 kW request does so steadily, and the full request is the charger's
highest current, never rounded down to a lower current step.  A car that
follows a lower request (a charger with a lower limit, a partial step of
the plan) keeps the coarse rule, so following never lowers its curve.

Ticks are averaged per minute; a minute counts when it is one kind of tick
throughout, and a limited minute only once the device has been limited for
``_SETTLE`` (the ramp after a new command is no limit).  A device that
stops by itself (power under ``stop_w``) gives no sample, and for a car
the minute it stopped in is dropped: a battery at its highest SoC or a car at its own
charge limit is not slowing down, it is done, and the ramp down to the
stop is no taper.

The minutes go into 5 % SoC bins per direction: limited samples (what the
device gave when asked for more) and followed samples (what it delivered on
request), each with the minute's mean SoC.  A battery whose SoC steps from
one reading to the next by ``_SOC_JUMP_PCT`` or more against its power at
that moment (down while it charges or rests, up while it discharges or
rests) corrects a wrong SoC: the minutes of the ``_SOC_JUMP_WINDOW`` before
it are unlearned, they were counted at the wrong charge level.  A jump with the power (96 to 100 % at
the end of a charge) is no correction.  Each bin keeps its ``_KEEP`` most recent samples, none older than
``_MAX_AGE``, so the curve follows ageing and seasons.

Fit
---
Per bin with at least ``MIN_LIMITED_MINUTES`` limited minutes: the mean of
those (the minutes spent in a bin already weight its slow end, so the mean
gives the time to cross it).  A limited minute counts never below a power
the device delivered on request at the same or a higher SoC (charge; the
same or a lower SoC when discharging) in as many minutes as the bin has
limited ones there, and in at least ``MIN_LIMITED_MINUTES``: that proves
the device can do more there.  Followed minutes overrule a limit only when
they outweigh the limited minutes, so a short stretch (a battery that takes
more for a moment after a pause, or while its SoC is wrong) does not lift a
bin that was limited for hours over several charges, while a device that
keeps taking more does lift it as its new minutes replace the old ones.  Following
below the knee proves nothing above it, and the knee often lies inside a
bin.  Samples stored without a SoC (older
model files) count at the bin centre when limited and are never used to
overrule a limit.  Taper is monotone:
above 50 % SoC a charge limit carries on to the bins above it (a battery
that takes 2 kW at 90 % does not take 5 kW at 95 %), below 50 % a
discharge limit carries on to the bins below.  Bins without data take the
rated power otherwise (the configured limit: nothing learned there).

Use
---
``PowerCurve.limit_kw(soc)`` interpolates between the bin centres.
``PowerCurve.slowest_kw(soc)`` is the least power the device normally
gives at *soc* when asked for more: a low quantile of the limited minutes
of the bin (``_SLOWEST_QUANTILE``), never raised by followed minutes, with
the same monotone carry as the limits.  The limit of a bin is the mean
that gives the time to cross it; at the slow end of a bin the device takes
much less than that (a battery that reports 96 % for most of an hour while
its power falls), so the "does not follow" check compares with the slowest
value, not with the mean.

A battery that takes much less than that (below ``CLEARLY_BELOW`` of it)
does not follow; such minutes are not learned in a bin that already has
its own limit (``PowerCurveMeasurement.guard``), so a battery that is stuck
cannot teach its curve that little power is normal.  Its normal slow end
lies above that and is learned, so the guard does not push the curve up.

The planner does not bound the power by the SoC directly: a CC/CV taper is
convex (fast drop after the knee, long tail), and "power ≤ a convex function
of the SoC" needs binaries.  ``PowerCurve.step_lines()`` bounds the SoC a
step can gain (or lose) by how far it gets at the most power from the SoC it
starts at.  That reach is concave in the start SoC for a flat-then-linear
taper (constant current, then a current proportional to what is left:
constant voltage), so its upper hull is exact as linear constraints, and
it follows the path through the taper within a step instead of using one
power for the whole step.
"""

from __future__ import annotations

import bisect
import itertools
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

CHARGE = "charge"
DISCHARGE = "discharge"
DIRECTIONS = (CHARGE, DISCHARGE)

BIN_PCT = 5.0
N_BINS = int(100 / BIN_PCT)

MIN_LIMITED_MINUTES = 10
"""Limited minutes a bin needs before its limit is used."""

_KEEP = 120
"""Samples kept per bin and kind (the most recent)."""

_MAX_AGE = timedelta(days=180)

_SETTLE = timedelta(seconds=60)
"""How long a device must have been limited before a minute counts."""

_MAX_GAP = timedelta(seconds=90)
"""Longer between two ticks ends a run: what happened in between is unknown."""

_MIN_REQUEST_W = 300.0
"""Requests below this tell nothing about a limit."""

_LIMITED_FACTOR = 1.1
_LIMITED_MARGIN_W = 100.0

_FULL_FACTOR = 0.98
_FULL_MARGIN_W = 50.0
"""A full request is limited below ``requested × 0.98 − 50 W`` (10.73 kW at
11 kW): above meter noise, below a car that steadily takes less."""

_STOPPED = "stopped"

_MIN_COVERAGE = 0.5
"""Share of a minute its ticks must cover to make a sample."""

_LINE_TOLERANCE = 0.5
"""SoC percentage points the planner's bound may lie under the exact reach,
to keep the number of lines per step small."""

_TAPER_FROM = 1.0 - 0.05
"""A limit counts as taper below this share of the rated power."""

_SAME_SOC = 1e-6
"""SoC percentage points within which a followed minute counts as at the
same SoC as a limited one (float noise of the per-minute mean)."""

_SOC_JUMP_PCT = 3.0
"""SoC percentage points a battery's SoC must step from one reading to the
next against its power at that moment (down while it charges or rests, up
while it discharges or rests) to count as a correction of a wrong SoC:
clearly more than whole-percent rounding."""

_SOC_JUMP_WINDOW = timedelta(minutes=15)
"""A correction unlearns the minutes of this long before it: their SoC was
wrong, so they were counted at the wrong place of the curve."""

CLEARLY_BELOW = 0.5
"""A battery that takes less than this share of what it normally takes at
its slowest at that SoC (``PowerCurve.slowest_kw``) does not follow
(``core/health``), and such a minute is not learned."""

_SLOWEST_QUANTILE = 0.1
"""The share of a bin's limited minutes that may lie below its slowest
value: the slow end of the bin, not a single dip."""

_DONE_MARGIN = 1.0
"""SoC percentage points from full (charge) or empty (discharge) within
which a device is finishing: its last trickle is left out of the slowest
value (the "does not follow" check is quiet there anyway)."""


def bin_of(soc_pct: float) -> int:
    return min(N_BINS - 1, max(0, int(soc_pct // BIN_PCT)))


def bin_centre(i: int) -> float:
    return (i + 0.5) * BIN_PCT


def is_limited(requested_w: float, measured_w: float, *, full: bool = False) -> bool:
    """True when the device gives clearly less than it was asked for
    (magnitudes, same direction).  *full*: the request is the device's full
    power (see module docstring), where a smaller shortfall counts."""
    if full:
        return measured_w <= requested_w * _FULL_FACTOR - _FULL_MARGIN_W
    return requested_w >= measured_w * _LIMITED_FACTOR + _LIMITED_MARGIN_W


# ---------------------------------------------------------------------------
# The curve
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PowerCurve:
    """The most power (kW, magnitude) per 5 % SoC bin, for one direction.

    ``limits[i]`` is ``None`` where the rated power applies.

    *any_limit*: every learned limit below the rated power shapes the curve
    (a car, whose flat limit a little under its rated power is its real
    power); otherwise only a taper does (a battery)."""

    rated_kw: float
    limits: tuple[float | None, ...] = (None,) * N_BINS
    any_limit: bool = False
    slowest: tuple[float | None, ...] = field(default=(None,) * N_BINS, compare=False)
    """Per bin, the least power the device normally gives there when asked
    for more (kW, see ``slowest_kw``); ``None`` where the limit applies."""

    @property
    def tapers(self) -> bool:
        """True when some bin is limited clearly below the rated power."""
        return any(v is not None and v < self.rated_kw * _TAPER_FROM for v in self.limits)

    @property
    def limited(self) -> bool:
        """True when some bin has a learned limit below the rated power."""
        return any(v is not None and v < self.rated_kw for v in self.limits)

    @property
    def shaped(self) -> bool:
        """True when the curve differs from the rated power for the planner:
        ``limited`` with *any_limit*, else ``tapers``."""
        return self.limited if self.any_limit else self.tapers

    def values(self) -> list[float]:
        """The limit of every bin (kW), the rated power where none is learned."""
        return [self.rated_kw if v is None else min(self.rated_kw, v) for v in self.limits]

    def limit_kw(self, soc_pct: float) -> float:
        """The most power at *soc_pct* (kW), interpolated between bin centres."""
        return _interp(self.values(), soc_pct)

    def slowest_kw(self, soc_pct: float) -> float:
        """The least power the device normally gives at *soc_pct* when asked
        for more (kW): the slowest value of its bin, never above the bin's
        limit, toward a neighbour with less power interpolated down.  What
        the "does not follow" check compares with."""
        vals = [v if s is None else min(s, v) for s, v in zip(self.slowest, self.values(), strict=True)]
        return min(_interp(vals, soc_pct), vals[bin_of(soc_pct)])

    def step_lines(
        self, hours: float, capacity_kwh: float, efficiency: float = 1.0,
        direction: str = CHARGE,
    ) -> list[tuple[float, float]]:
        """Lines ``ΔSoC ≤ a + b × SoC`` (percentage points; SoC at the start
        of the step) bounding how far a step of *hours* at the most power
        moves the stored energy, as ``(a, b)``: up for ``CHARGE`` (stored =
        *efficiency* × power drawn), down for ``DISCHARGE`` (stored taken =
        power given / *efficiency*).  Without the line of the rated power
        (the planner's power bound has it).  Empty when the curve is not
        ``shaped``."""
        if not self.shaped or hours <= 0 or capacity_kwh <= 0:
            return []
        vals = self.values()
        pts = [(float(x), self._reach(vals, x, hours, capacity_kwh, efficiency, direction))
               for x in range(101)]
        if direction == CHARGE:
            rated = self.rated_kw * efficiency * hours / capacity_kwh * 100.0
        else:
            rated = self.rated_kw / max(efficiency, 0.01) * hours / capacity_kwh * 100.0
        lines: list[tuple[float, float]] = []
        for (x0, y0), (x1, y1) in itertools.pairwise(_simplify(_upper_hull(pts), _LINE_TOLERANCE)):
            if x1 - x0 <= 1e-9:
                continue
            b = (y1 - y0) / (x1 - x0)
            a = y0 - b * x0
            if abs(b) < 1e-9 and a >= rated - 1e-6:
                continue  # the rated power itself
            lines.append((a, b))
        return lines

    def _reach(
        self, vals: list[float], soc: float, hours: float, capacity_kwh: float,
        efficiency: float, direction: str,
    ) -> float:
        """Percentage points the stored energy moves in *hours* at the most
        power from *soc* on (until full / empty)."""
        step = 0.25
        left = hours
        x = soc
        while left > 1e-12:
            if direction == CHARGE:
                if x >= 100.0 - 1e-9:
                    break
                kw = _interp(vals, x + step / 2.0) * efficiency
            else:
                if x <= 1e-9:
                    break
                kw = _interp(vals, x - step / 2.0) / max(efficiency, 0.01)
            dx = min(step, 100.0 - x if direction == CHARGE else x)
            need = dx / 100.0 * capacity_kwh / max(kw, 1e-6)
            if need > left:
                dx *= left / need
                need = left
            x = x + dx if direction == CHARGE else x - dx
            left -= need
        return abs(x - soc)

    def hours_to_charge(
        self, from_soc_pct: float, to_soc_pct: float, capacity_kwh: float,
        efficiency: float = 1.0, cap_kw: float | None = None,
    ) -> float:
        """Hours to charge from *from_soc_pct* to *to_soc_pct* at the most
        power the curve allows (capped at *cap_kw*), with *efficiency* the
        share of the energy drawn that is stored."""
        if to_soc_pct <= from_soc_pct or capacity_kwh <= 0:
            return 0.0
        hours = 0.0
        soc = from_soc_pct
        step = 0.5
        while soc < to_soc_pct - 1e-9:
            nxt = min(to_soc_pct, soc + step)
            kw = self.limit_kw((soc + nxt) / 2.0)
            if cap_kw is not None:
                kw = min(kw, cap_kw)
            stored_kwh = (nxt - soc) / 100.0 * capacity_kwh
            hours += stored_kwh / max(efficiency, 0.01) / max(kw, 0.05)
            soc = nxt
        return hours

    def to_dict(self) -> dict[str, Any]:
        return {"rated_kw": self.rated_kw, "limits": list(self.limits)}


def _interp(vals: list[float], soc_pct: float) -> float:
    """*vals* (one per bin) at *soc_pct*, linear between the bin centres."""
    x = (soc_pct / BIN_PCT) - 0.5
    if x <= 0:
        return vals[0]
    if x >= N_BINS - 1:
        return vals[-1]
    i = math.floor(x)
    f = x - i
    return vals[i] * (1.0 - f) + vals[i + 1] * f


def flat(rated_kw: float) -> PowerCurve:
    return PowerCurve(rated_kw=rated_kw)


def _simplify(hull: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    """*hull* with the vertices left out whose removal lowers it by at most
    *tol* (a chord of a concave hull lies below it: the bound only gets a
    little tighter), so the planner gets few lines per step.  The first and
    the last segment stay exact: they end where the device is full or empty,
    and a chord there would never let it get all the way."""
    if len(hull) <= 3:
        return hull
    out = [hull[0], hull[1]]
    i = 1
    while i < len(hull) - 2:
        j = i + 1
        # Extend the chord from hull[i] as far as every vertex under it stays within tol.
        while j + 2 < len(hull):
            (x0, y0), (x1, y1) = hull[i], hull[j + 1]
            ok = all(
                y - (y0 + (y1 - y0) * (x - x0) / (x1 - x0)) <= tol
                for x, y in hull[i + 1:j + 1]
            )
            if not ok:
                break
            j += 1
        out.append(hull[j])
        i = j
    if out[-1] != hull[-1]:
        out.append(hull[-1])
    return out


def _upper_hull(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Upper concave hull of points sorted by x (monotone chain)."""
    hull: list[tuple[float, float]] = []
    for p in sorted(points):
        while len(hull) >= 2:
            (x1, y1), (x2, y2) = hull[-2], hull[-1]
            # Drop the middle point when it lies on or below the line from
            # hull[-2] to p.
            if (x2 - x1) * (p[1] - y1) - (y2 - y1) * (p[0] - x1) >= 0:
                hull.pop()
            else:
                break
        hull.append(p)
    return hull


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------


Sample = tuple[float, float, float | None]
"""(epoch s, kW, mean SoC %); the SoC is ``None`` in older model files."""


def _sample(row: Any) -> Sample:
    """A stored sample: ``[t, kW, SoC]``, or ``[t, kW]`` from older files."""
    soc = row[2] if len(row) > 2 else None
    return float(row[0]), float(row[1]), None if soc is None else float(soc)


@dataclass
class _Bin:
    limited: list[Sample] = field(default_factory=list)
    followed: list[Sample] = field(default_factory=list)

    def add(self, kind: str, ts: float, kw: float, soc: float) -> None:
        samples = self.limited if kind == "limited" else self.followed
        samples.append((ts, round(kw, 3), round(soc, 2)))
        del samples[:-_KEEP]

    def prune(self, oldest: float) -> None:
        self.limited = [s for s in self.limited if s[0] >= oldest]
        self.followed = [s for s in self.followed if s[0] >= oldest]


@dataclass
class _Minute:
    start: datetime
    direction: str
    kind: str
    seconds: float = 0.0
    kw_s: float = 0.0    # Σ kW × s
    soc_s: float = 0.0   # Σ SoC × s


class PowerCurveMeasurement:
    """Collects limited and followed minutes per SoC bin and direction, and
    fits a ``PowerCurve`` per direction from them (see module docstring)."""

    def __init__(
        self, stop_w: float = 50.0, *, drop_stop_minute: bool = False,
        soc_corrections: bool = False,
    ) -> None:
        self.stop_w = stop_w
        self.soc_corrections = soc_corrections
        """Unlearn the last minutes when the SoC jumps against the power (a
        battery that corrects a wrong SoC, ``_SOC_JUMP_PCT``).  Not for a
        car, whose SoC between its reports is estimated and corrected by
        the next report as a matter of course."""
        self._prev_soc: tuple[datetime, float] | None = None
        self.drop_stop_minute = drop_stop_minute
        """Drop the minute a device stopped in and the one before (a car: its
        ramp down to the stop is no taper, and may begin in the minute
        before).  The last closed minute waits for the next one."""
        self.guard: dict[str, PowerCurve] = {}
        """Per direction, the learned curve a limited tick is checked against
        (a battery): below ``CLEARLY_BELOW`` of its slowest value, in a bin
        with its own limit, the device does not follow and the tick is not
        learned."""
        self._pending: list[_Minute] = []
        self.bins: dict[str, list[_Bin]] = {d: [_Bin() for _ in range(N_BINS)] for d in DIRECTIONS}
        self._last: datetime | None = None
        self._run: tuple[str, str] | None = None     # (direction, kind) of the running streak
        self._run_since: datetime | None = None
        self._minute: _Minute | None = None

    # ── observing ──────────────────────────────────────────────────────

    def observe(
        self, ts: datetime, requested_w: float | None, measured_w: float | None,
        soc_pct: float | None, *, confirmed: bool = True, full_request: bool = False,
    ) -> None:
        """One control tick: what the device was asked for (W, + charge),
        what it does (W, same sign convention) and its SoC.

        *confirmed*: for a device that follows the surplus or the load by
        itself, whether the meter shows what it left (export while it
        charges, import while it discharges); a shortfall without that is
        less to do, not a limit.

        *full_request*: the request is the device's full power (a car at a
        charger that is not its bottleneck, sent the most it may take)."""
        if self.soc_corrections and soc_pct is not None and measured_w is not None:
            self._watch_soc(ts, float(soc_pct), float(measured_w))
        last, self._last = self._last, ts
        if last is not None and (ts <= last or ts - last > _MAX_GAP):
            self._reset()
            return
        state = self._classify(requested_w, measured_w, soc_pct, confirmed, full_request)
        if state == _STOPPED:
            # Stopped by itself.  For a car the minute it stopped in holds
            # the ramp down, which is no limit.
            if self.drop_stop_minute:
                self._minute = None
                self._pending.clear()
            self._reset()
            return
        if state is None or last is None:
            self._reset()
            return
        direction, kind, kw = state  # type: ignore[misc]
        if self._run != (direction, kind):
            self._close_minute()
            self._run, self._run_since = (direction, kind), last
        dt = (ts - last).total_seconds()
        if kind == "limited" and self._run_since is not None and ts - self._run_since < _SETTLE:
            return
        minute_start = ts.replace(second=0, microsecond=0)
        m = self._minute
        if m is not None and (m.start != minute_start or m.direction != direction or m.kind != kind):
            self._close_minute()
            m = None
        if m is None:
            m = self._minute = _Minute(minute_start, direction, kind)
        m.seconds += dt
        m.kw_s += kw * dt
        m.soc_s += float(soc_pct) * dt  # type: ignore[arg-type]

    def _watch_soc(self, ts: datetime, soc_pct: float, measured_w: float) -> None:
        """Unlearn the minutes of the last ``_SOC_JUMP_WINDOW`` when the SoC
        steps from its previous reading by ``_SOC_JUMP_PCT`` or more against
        the power at that moment (down while charging or at rest, up while
        discharging or at rest).  Only the step itself counts: a battery that
        charged or discharged a long way and then rests corrects nothing."""
        prev, self._prev_soc = self._prev_soc, (ts, soc_pct)
        if prev is None or not (ts - _SOC_JUMP_WINDOW <= prev[0] < ts):
            return
        step = soc_pct - prev[1]
        if not ((step <= -_SOC_JUMP_PCT and measured_w >= -self.stop_w)
                or (step >= _SOC_JUMP_PCT and measured_w <= self.stop_w)):
            return
        self._minute = None
        self._pending.clear()
        self._run = self._run_since = None
        oldest = (ts - _SOC_JUMP_WINDOW).timestamp()
        for bins in self.bins.values():
            for b in bins:
                b.limited = [x for x in b.limited if x[0] < oldest]
                b.followed = [x for x in b.followed if x[0] < oldest]

    def _classify(
        self, requested_w: float | None, measured_w: float | None,
        soc_pct: float | None, confirmed: bool, full_request: bool = False,
    ) -> tuple[str, str, float] | str | None:
        if requested_w is None or measured_w is None or soc_pct is None:
            return None
        if not (0.0 <= soc_pct <= 100.0) or abs(requested_w) < _MIN_REQUEST_W:
            return None
        direction = CHARGE if requested_w > 0 else DISCHARGE
        req, meas = abs(requested_w), measured_w if direction == CHARGE else -measured_w
        if meas < self.stop_w:
            return _STOPPED   # stopped by itself, or the other way round
        if is_limited(req, meas, full=full_request and direction == CHARGE):
            if not confirmed or self._clearly_below(direction, soc_pct, meas / 1000.0):
                return None
            return direction, "limited", meas / 1000.0
        return direction, "followed", meas / 1000.0

    def _clearly_below(self, direction: str, soc_pct: float, kw: float) -> bool:
        """True when *kw* is far below the guard curve at *soc_pct*, in a bin
        that has its own limit (a bin without one still learns its first)."""
        curve = self.guard.get(direction)
        if curve is None or len(self.bins[direction][bin_of(soc_pct)].limited) < MIN_LIMITED_MINUTES:
            return False
        return kw < CLEARLY_BELOW * curve.slowest_kw(soc_pct)

    def _close_minute(self, *, flush: bool = False) -> None:
        m, self._minute = self._minute, None
        if m is not None and m.seconds >= 60.0 * _MIN_COVERAGE:
            self._pending.append(m)
        keep = 1 if self.drop_stop_minute and not flush else 0
        while len(self._pending) > keep:
            m = self._pending.pop(0)
            soc = m.soc_s / m.seconds
            self.bins[m.direction][bin_of(soc)].add(
                m.kind, m.start.timestamp(), m.kw_s / m.seconds, soc,
            )

    def _reset(self) -> None:
        self._close_minute(flush=True)
        self._run = self._run_since = None

    def prune(self, now: datetime) -> None:
        oldest = (now - _MAX_AGE).timestamp()
        for bins in self.bins.values():
            for b in bins:
                b.prune(oldest)

    # ── fitting ────────────────────────────────────────────────────────

    def fit(self, direction: str, rated_kw: float, *, any_limit: bool = False) -> PowerCurve:
        """The learned curve of *direction* against *rated_kw* (*any_limit*:
        see ``PowerCurve``)."""
        bins = self.bins[direction]
        raw: list[float | None] = []
        low: list[float | None] = []
        for i, b in enumerate(bins):
            if len(b.limited) < MIN_LIMITED_MINUTES:
                raw.append(None)
                low.append(None)
                continue
            raw.append(_bin_limit(b, direction, bin_centre(i)))
            low.append(_bin_slowest(b, direction))
        out = _carry(raw, direction)
        slowest = _carry(low, direction)
        limits = tuple(None if v is None or v >= rated_kw else round(v, 3) for v in out)
        return PowerCurve(
            rated_kw=rated_kw,
            limits=limits,
            any_limit=any_limit,
            slowest=tuple(None if lim is None or s is None else round(s, 3)
                          for s, lim in zip(slowest, limits, strict=True)),
        )

    def minutes(self, direction: str) -> list[dict[str, int]]:
        """Limited and followed minutes per bin, for the diagnostics."""
        return [{"limited": len(b.limited), "followed": len(b.followed)} for b in self.bins[direction]]

    # ── persistence ────────────────────────────────────────────────────

    def to_dict(self) -> dict[str, Any]:
        return {
            d: [{"limited": b.limited, "followed": b.followed} for b in bins]
            for d, bins in self.bins.items()
        }

    def load(self, data: dict[str, Any]) -> None:
        for d in DIRECTIONS:
            rows = data.get(d)
            if not isinstance(rows, list) or len(rows) != N_BINS:
                continue
            self.bins[d] = [
                _Bin(
                    limited=[_sample(s) for s in row.get("limited", [])][-_KEEP:],
                    followed=[_sample(s) for s in row.get("followed", [])][-_KEEP:],
                )
                for row in rows
            ]


def _carry(raw: list[float | None], direction: str) -> list[float | None]:
    """*raw* with the taper made monotone: above 50 % a charge value carries
    on to the bins above it, below 50 % a discharge value to the bins below."""
    out = list(raw)
    if direction == CHARGE:
        order = [i for i in range(N_BINS) if bin_centre(i) > 50.0]
    else:
        order = [i for i in reversed(range(N_BINS)) if bin_centre(i) < 50.0]
    carry: float | None = None
    for i in order:
        if out[i] is not None:
            carry = out[i] if carry is None else min(carry, out[i])  # type: ignore[type-var]
        out[i] = carry
    return out


def _bin_slowest(b: _Bin, direction: str) -> float | None:
    """The slowest the device normally gave in the bin when asked for more:
    the ``_SLOWEST_QUANTILE`` of its limited minutes, not raised by followed
    ones (those prove more is possible, not that less is unusual), without
    the minutes in which it was finishing (``_DONE_MARGIN``)."""
    def finishing(soc: float | None) -> bool:
        if soc is None:
            return False
        return soc >= 100.0 - _DONE_MARGIN if direction == CHARGE else soc <= _DONE_MARGIN

    kws = sorted(kw for _, kw, soc in b.limited if not finishing(soc))
    if len(kws) < MIN_LIMITED_MINUTES:
        return None
    return kws[int(_SLOWEST_QUANTILE * (len(kws) - 1))]


def _bin_limit(b: _Bin, direction: str, centre: float) -> float:
    """The mean of the bin's limited minutes, each raised to a power the
    device delivered in as many followed minutes as the bin has limited ones
    at the same SoC or one further on (higher when charging, lower when
    discharging), and in at least ``MIN_LIMITED_MINUTES``."""
    sign = 1.0 if direction == CHARGE else -1.0
    followed = sorted(sign * soc for _, _, soc in b.followed if soc is not None)
    followed_kw = [(sign * soc, kw) for _, kw, soc in b.followed if soc is not None]
    limited = sorted(sign * (centre if soc is None else soc) for _, _, soc in b.limited)
    values = []
    for _, kw, soc in b.limited:
        at = sign * (centre if soc is None else soc) - _SAME_SOC
        need = max(MIN_LIMITED_MINUTES, len(limited) - bisect.bisect_left(limited, at))
        if len(followed) - bisect.bisect_left(followed, at) >= need:
            beyond = sorted(f_kw for f_soc, f_kw in followed_kw if f_soc >= at)
            kw = max(kw, beyond[-need])
        values.append(kw)
    return sum(values) / len(values)
