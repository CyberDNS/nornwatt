"""Power curve: the most power a battery or car takes or gives at each SoC (#203).

Batteries and cars slow down near full (CC/CV taper), and many batteries
give less power near empty.  The rated power is right only in the middle.

Measurement
-----------
Every control tick, per device: the power the control loop asked for, the
measured power and the SoC.  A tick is **limited** when the device was
asked for clearly more than it gives (``requested ≥ measured × 1.1 + 100 W``,
same direction) and **followed** otherwise.  Ticks are averaged per minute;
a minute counts when it is one kind of tick throughout, and a limited
minute only once the device has been limited for ``_SETTLE`` (the ramp
after a new command is no limit).  A device that stops by itself (power
under ``stop_w``) gives no sample: a battery at its highest SoC or a car at
its own charge limit is not slowing down, it is done.

The minutes go into 5 % SoC bins per direction: limited samples (what the
device gave when asked for more) and followed samples (what it delivered on
request).  Each bin keeps its ``_KEEP`` most recent samples, none older than
``_MAX_AGE``, so the curve follows ageing and seasons.

Fit
---
Per bin with at least ``MIN_LIMITED_MINUTES`` limited minutes: the median of
those, never below what the bin delivered when it followed (a higher
followed power proves the device can do more there).  Taper is monotone:
above 50 % SoC a charge limit carries on to the bins above it (a battery
that takes 2 kW at 90 % does not take 5 kW at 95 %), below 50 % a
discharge limit carries on to the bins below.  Bins without data take the
rated power otherwise.

Use
---
``PowerCurve.limit_kw(soc)`` interpolates between the bin centres.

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

import itertools
import math
import statistics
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

_MIN_COVERAGE = 0.5
"""Share of a minute its ticks must cover to make a sample."""

_LINE_TOLERANCE = 0.5
"""SoC percentage points the planner's bound may lie under the exact reach,
to keep the number of lines per step small."""

_TAPER_FROM = 1.0 - 0.05
"""A limit counts as taper below this share of the rated power."""


def bin_of(soc_pct: float) -> int:
    return min(N_BINS - 1, max(0, int(soc_pct // BIN_PCT)))


def bin_centre(i: int) -> float:
    return (i + 0.5) * BIN_PCT


def is_limited(requested_w: float, measured_w: float) -> bool:
    """True when the device gives clearly less than it was asked for
    (magnitudes, same direction)."""
    return requested_w >= measured_w * _LIMITED_FACTOR + _LIMITED_MARGIN_W


# ---------------------------------------------------------------------------
# The curve
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PowerCurve:
    """The most power (kW, magnitude) per 5 % SoC bin, for one direction.

    ``limits[i]`` is ``None`` where the rated power applies."""

    rated_kw: float
    limits: tuple[float | None, ...] = (None,) * N_BINS

    @property
    def tapers(self) -> bool:
        """True when some bin is limited below the rated power."""
        return any(v is not None and v < self.rated_kw * _TAPER_FROM for v in self.limits)

    def values(self) -> list[float]:
        """The limit of every bin (kW), the rated power where none is learned."""
        return [self.rated_kw if v is None else min(self.rated_kw, v) for v in self.limits]

    def limit_kw(self, soc_pct: float) -> float:
        """The most power at *soc_pct* (kW), interpolated between bin centres."""
        return _interp(self.values(), soc_pct)

    def step_lines(
        self, hours: float, capacity_kwh: float, efficiency: float = 1.0,
        direction: str = CHARGE,
    ) -> list[tuple[float, float]]:
        """Lines ``ΔSoC ≤ a + b × SoC`` (percentage points; SoC at the start
        of the step) bounding how far a step of *hours* at the most power
        moves the stored energy, as ``(a, b)``: up for ``CHARGE`` (stored =
        *efficiency* × power drawn), down for ``DISCHARGE`` (stored taken =
        power given / *efficiency*).  Without the line of the rated power
        (the planner's power bound has it).  Empty when the curve does not
        taper."""
        if not self.tapers or hours <= 0 or capacity_kwh <= 0:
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
    little tighter), so the planner gets few lines per step."""
    if len(hull) <= 2:
        return hull
    out = [hull[0]]
    i = 0
    while i < len(hull) - 1:
        j = i + 1
        # Extend the chord from hull[i] as far as every vertex under it stays within tol.
        while j + 1 < len(hull):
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


@dataclass
class _Bin:
    limited: list[tuple[float, float]] = field(default_factory=list)   # (epoch s, kW)
    followed: list[tuple[float, float]] = field(default_factory=list)

    def add(self, kind: str, ts: float, kw: float) -> None:
        samples = self.limited if kind == "limited" else self.followed
        samples.append((ts, round(kw, 3)))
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

    def __init__(self, stop_w: float = 50.0) -> None:
        self.stop_w = stop_w
        self.bins: dict[str, list[_Bin]] = {d: [_Bin() for _ in range(N_BINS)] for d in DIRECTIONS}
        self._last: datetime | None = None
        self._run: tuple[str, str] | None = None     # (direction, kind) of the running streak
        self._run_since: datetime | None = None
        self._minute: _Minute | None = None

    # ── observing ──────────────────────────────────────────────────────

    def observe(
        self, ts: datetime, requested_w: float | None, measured_w: float | None,
        soc_pct: float | None, *, confirmed: bool = True,
    ) -> None:
        """One control tick: what the device was asked for (W, + charge),
        what it does (W, same sign convention) and its SoC.

        *confirmed*: for a device that follows the surplus or the load by
        itself, whether the meter shows what it left (export while it
        charges, import while it discharges); a shortfall without that is
        less to do, not a limit."""
        last, self._last = self._last, ts
        if last is not None and (ts <= last or ts - last > _MAX_GAP):
            self._reset()
            return
        state = self._classify(requested_w, measured_w, soc_pct, confirmed)
        if state is None or last is None:
            self._reset()
            return
        direction, kind, kw = state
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

    def _classify(
        self, requested_w: float | None, measured_w: float | None,
        soc_pct: float | None, confirmed: bool,
    ) -> tuple[str, str, float] | None:
        if requested_w is None or measured_w is None or soc_pct is None:
            return None
        if not (0.0 <= soc_pct <= 100.0) or abs(requested_w) < _MIN_REQUEST_W:
            return None
        direction = CHARGE if requested_w > 0 else DISCHARGE
        req, meas = abs(requested_w), measured_w if direction == CHARGE else -measured_w
        if meas < self.stop_w:
            return None   # stopped by itself, or the other way round
        if is_limited(req, meas):
            if not confirmed:
                return None
            return direction, "limited", meas / 1000.0
        return direction, "followed", meas / 1000.0

    def _close_minute(self) -> None:
        m, self._minute = self._minute, None
        if m is None or m.seconds < 60.0 * _MIN_COVERAGE:
            return
        soc = m.soc_s / m.seconds
        self.bins[m.direction][bin_of(soc)].add(m.kind, m.start.timestamp(), m.kw_s / m.seconds)

    def _reset(self) -> None:
        self._close_minute()
        self._run = self._run_since = None

    def prune(self, now: datetime) -> None:
        oldest = (now - _MAX_AGE).timestamp()
        for bins in self.bins.values():
            for b in bins:
                b.prune(oldest)

    # ── fitting ────────────────────────────────────────────────────────

    def fit(self, direction: str, rated_kw: float) -> PowerCurve:
        """The learned curve of *direction* against *rated_kw*."""
        bins = self.bins[direction]
        raw: list[float | None] = []
        for b in bins:
            if len(b.limited) < MIN_LIMITED_MINUTES:
                raw.append(None)
                continue
            limit = statistics.median(kw for _, kw in b.limited)
            if b.followed:
                followed = sorted(kw for _, kw in b.followed)
                # What it delivered on request (a high quantile, not one outlier).
                limit = max(limit, followed[int(0.9 * (len(followed) - 1))])
            raw.append(limit)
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
        return PowerCurve(
            rated_kw=rated_kw,
            limits=tuple(None if v is None or v >= rated_kw else round(v, 3) for v in out),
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
                    limited=[(float(t), float(v)) for t, v in row.get("limited", [])][-_KEEP:],
                    followed=[(float(t), float(v)) for t, v in row.get("followed", [])][-_KEEP:],
                )
                for row in rows
            ]
