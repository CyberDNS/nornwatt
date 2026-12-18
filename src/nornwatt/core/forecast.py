"""ForecastProvider protocol — supplies predictions over a planning horizon."""

from __future__ import annotations

from datetime import timedelta
from typing import Protocol, runtime_checkable

from .models import ForecastPoint, ForecastQuantity


@runtime_checkable
class ForecastProvider(Protocol):
    """Supplies predictions for a scalar quantity over a planning horizon.

    Multiple providers for the same quantity can coexist; the optimizer
    selects or blends them.
    """

    @property
    def quantity(self) -> ForecastQuantity:
        """The physical quantity this provider predicts."""
        ...

    async def get_forecast(self, horizon: timedelta) -> list[ForecastPoint]:
        """Return forecast points covering approximately *horizon*.

        Points are ordered by timestamp, ascending.
        """
        ...


def sum_forecasts(series: list[list[ForecastPoint]]) -> list[ForecastPoint]:
    """The sum of several forecasts of one quantity, one point per timestamp.

    Each point holds until the next point of its own forecast (as the
    optimizer reads it), so forecasts of different resolutions add up
    correctly: a forecast with 15-minute points next to an hourly one gets
    the hourly value at :15, :30 and :45 too.  A forecast counts from its
    first to its last point.
    """
    stamps = sorted({p.timestamp for pts in series for p in pts})
    total = dict.fromkeys(stamps, 0.0)
    for pts in series:
        ordered = sorted(pts, key=lambda p: p.timestamp)
        if not ordered:
            continue
        first, last = ordered[0].timestamp, ordered[-1].timestamp
        i = 0
        for ts in stamps:
            if ts < first or ts > last:
                continue
            while i + 1 < len(ordered) and ordered[i + 1].timestamp <= ts:
                i += 1
            total[ts] += float(ordered[i].value)
    return [ForecastPoint(timestamp=ts, value=v) for ts, v in total.items()]
