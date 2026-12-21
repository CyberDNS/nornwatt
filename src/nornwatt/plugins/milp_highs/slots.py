"""The plan's slots: outlook steps, estimated prices, interpolation onto the slot grid."""

from __future__ import annotations

import bisect
from datetime import UTC, datetime, timedelta

from ...core.models import ForecastPoint


def _steps_covering(dur: list[float], t: int, hours: float) -> int:
    """Number of steps from *t* on (at least 1) whose real lengths add up to
    *hours*, capped at the end of the horizon."""
    total = 0.0
    k = 0
    while t + k < len(dur) and (k == 0 or total < hours - 1e-6):
        total += dur[t + k]
        k += 1
    return k


def _outlook_slots(
    start: datetime, end: datetime, step: timedelta, outlook_step: timedelta,
) -> list[tuple[datetime, datetime]]:
    """The outlook's slots ``(start, end)`` between *start* and *end*: on the
    clock grid of *outlook_step* (hourly forecasts and prices change there),
    so the first one is shorter when *start* is off that grid.  Every slot is
    a whole number of *step*; what is left of *end* below a step is dropped."""
    out: list[tuple[datetime, datetime]] = []
    end = start + step * int((end - start) / step)
    epoch = datetime(2000, 1, 1, tzinfo=UTC)
    cursor = start
    while cursor < end:
        nxt = epoch + outlook_step * (int((cursor - epoch) / outlook_step) + 1)
        nxt = min(nxt, end)
        out.append((cursor, nxt))
        cursor = nxt
    return out


def _estimated_slots(
    flags: dict[datetime, bool],
    timestamps: list[datetime],
    samples: list[int],
    step: timedelta,
) -> list[bool]:
    """Per slot, whether any plan step it covers has an estimated import
    price (*flags*: per tariff slot start, holding until the next one).
    Empty without flags."""
    if not flags or not any(flags.values()):
        return []
    starts = sorted(flags)
    out: list[bool] = []
    for ts, n in zip(timestamps, samples, strict=True):
        est = False
        for k in range(max(1, n)):
            j = bisect.bisect_right(starts, ts + step * k) - 1
            if j >= 0 and flags[starts[j]]:
                est = True
                break
        out.append(est)
    return out


def _edge_distance(
    edge: list[ForecastPoint],
    base: list[ForecastPoint],
    timestamps: list[datetime],
    samples: list[int],
    step: timedelta,
    sign: int,
) -> list[float]:
    """Per slot, how far the range's *edge* lies from the estimate (*base*,
    the import price), in the direction *sign* (+1: the upper edge above it,
    −1: the lower edge below it), as the mean over the plan steps the slot
    covers.  A step without an edge (a published price, or an estimate
    without a range) counts 0, and so does an edge on the wrong side of the
    estimate.  An edge holds for its tariff slot (an hour at most)."""
    if not edge or not base:
        return [0.0] * len(timestamps)
    pts = sorted(edge, key=lambda p: p.timestamp)
    starts = [p.timestamp for p in pts]
    steps = [ts + step * k for ts, n in zip(timestamps, samples) for k in range(max(1, n))]
    estimate = _interpolate_kw(base, steps)
    out: list[float] = []
    i = 0
    for n in samples:
        total = 0.0
        for _ in range(max(1, n)):
            ts = steps[i]
            j = bisect.bisect_right(starts, ts) - 1
            if j >= 0 and ts - starts[j] < timedelta(hours=1):
                total += max(0.0, sign * (float(pts[j].value) - estimate[i]))
            i += 1
        out.append(total / max(1, n))
    return out


def _interpolate_kw(
    points: list[ForecastPoint],
    timestamps: list[datetime],
    samples: list[int] | None = None,
    step: timedelta | None = None,
) -> list[float]:
    """Map forecast points onto *timestamps* via forward-fill (hold-previous).

    A point's value holds from its timestamp until the next point — the
    natural semantics of hourly forecasts and prices (the 13:00 value applies
    to the whole 13:00–14:00 hour) and the same convention the UI's
    ``/api/forecast`` series uses, so plan bars and forecast lines stay
    aligned.  (Nearest-neighbour shifted everything half a step early:
    12:45 took 13:00's value.)  Before the first point the first value is
    held.  Returns ``0.0`` for every timestamp when *points* is empty.

    *samples* (with *step*): how many steps of *step* each timestamp's slot
    covers; a slot of several takes the mean of their values (the outlook).
    """
    if not points:
        return [0.0] * len(timestamps)
    pts = sorted(points, key=lambda p: p.timestamp)
    out: list[float] = []
    j = 0
    prev = pts[0]

    def at(ts: datetime) -> float:
        nonlocal j, prev
        while j < len(pts) and pts[j].timestamp <= ts:
            prev = pts[j]
            j += 1
        return float(prev.value)

    for i, ts in enumerate(timestamps):  # timestamps are ascending
        n = samples[i] if samples is not None and step is not None else 1
        if n <= 1:
            out.append(at(ts))
        else:
            out.append(sum(at(ts + step * k) for k in range(n)) / n)
    return out
