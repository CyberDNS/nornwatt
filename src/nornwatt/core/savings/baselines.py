"""What a charger does in the uncontrolled house: the baseline kinds and their windows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from ..regional import site_zone

PLUG_IN = "plug_in"
PV_SURPLUS = "pv_surplus"
PV_CAR_FIRST = "pv_car_first"
MIN_PV = "min_pv"
START_AT = "start_at"
LAST_MOMENT = "last_moment"
WINDOW = "window"
CHARGER_BASELINES = (PLUG_IN, PV_SURPLUS, PV_CAR_FIRST, MIN_PV, START_AT, LAST_MOMENT, WINDOW)
"""Baseline behaviours of a charger (see the module docstring)."""

START_AT_WINDOW = timedelta(hours=8)
"""``start_at``: a car plugged in up to this long after the start time starts
at once (the timer's night is still running); later it waits for the next."""


@dataclass(frozen=True)
class Window:
    """A daily time window in local time (the machine's, like the plan's
    days), from *start_minute* up to *end_minute* (minutes of the day); it
    crosses midnight when the end is before the start."""

    start_minute: int
    end_minute: int

    def contains(self, moment: datetime) -> bool:
        local = moment.astimezone(site_zone())
        minute = local.hour * 60 + local.minute + (local.second + local.microsecond / 1e6) / 60.0
        if self.start_minute <= self.end_minute:
            return self.start_minute <= minute < self.end_minute
        return minute >= self.start_minute or minute < self.end_minute

    def during(self, end: datetime, hours: float) -> bool:
        """Whether the interval of *hours* that ends at *end* is in the
        window: its middle is (a 5-minute bucket and an hourly plan step
        alike)."""
        return self.contains(end - timedelta(hours=hours / 2.0))


@dataclass(frozen=True)
class ChargerBaseline:
    """What a charger does with a planned car without Nornwatt."""

    profile: str = PV_SURPLUS
    start_minute: int = 22 * 60
    """``start_at``: minute of the local day charging starts."""
    min_kw: float = 0.0
    """``min_pv``: the charger's lowest charging power."""
    end_minute: int = 6 * 60
    """``window``: minute of the local day charging stops (from
    *start_minute*; crosses midnight when it is earlier)."""

    @property
    def window(self) -> Window:
        """``window``: the hours it charges in."""
        return Window(self.start_minute, self.end_minute)

    def started(self, now: datetime, plugged_at: datetime | None) -> bool:
        """``start_at``: whether the start time has come for a car plugged in
        at *plugged_at* (local time of the machine, like the plan's days)."""
        local = now.astimezone(site_zone())
        start = local.replace(hour=self.start_minute // 60, minute=self.start_minute % 60,
                              second=0, microsecond=0)
        if start > local:
            start -= timedelta(days=1)
        if plugged_at is None:
            return True
        return start >= plugged_at or plugged_at - start <= START_AT_WINDOW
