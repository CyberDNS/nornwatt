"""What a battery leaves at the meter while it regulates on it.

No control loop holds a meter at exactly 0 W: readings arrive late, the
inverter ramps, the load jumps.  While a battery follows the load (or stores
the surplus) the meter therefore shows a little import and a little export
instead of nothing.  The savings accounting's uncontrolled house regulated
perfectly, which no real battery does, so every watt the real control loop
left at the meter counted against it.

``RegulationMeasurement`` measures that remainder on the real house, per
battery and direction, from the control ticks in which that battery alone is
regulating and is not at a limit.  ``RegulationError`` is the result: mean
import and mean export at the meter (W) while discharging for the load and
while storing surplus.  The uncontrolled battery then leaves the same
(``core/savings``): it runs on a control loop as good as the real one, not on
a better one.

Import and export are kept apart, not netted: a meter swinging ±50 W around
zero buys 25 W and gives 25 W away, which costs the difference between the
two prices although the mean is zero.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

DISCHARGE = "discharge"
"""The battery covers the load at the meter."""
CHARGE = "charge"
"""The battery stores the surplus at the meter."""

MIN_HOURS = 2.0
"""Regulating time per direction before its values are used."""

KEEP_DAYS = 14
"""Days of measurements the values are the mean of."""

_MAX_GAP = timedelta(seconds=60)
"""Two control ticks further apart are not one stretch of regulating."""


@dataclass(frozen=True)
class RegulationError:
    """Mean power (W, ≥ 0) at the meter while a battery regulates on it."""

    discharge_import_w: float = 0.0
    """Bought while the battery covers the load: load it did not cover."""
    discharge_export_w: float = 0.0
    """Fed in while the battery covers the load: what it gave too much."""
    charge_import_w: float = 0.0
    """Bought while the battery stores surplus: what it took too much."""
    charge_export_w: float = 0.0
    """Fed in while the battery stores surplus: surplus it did not take."""

    def __bool__(self) -> bool:
        return any((self.discharge_import_w, self.discharge_export_w,
                    self.charge_import_w, self.charge_export_w))

    def to_dict(self) -> dict[str, float]:
        return {
            "discharge_import_w": self.discharge_import_w,
            "discharge_export_w": self.discharge_export_w,
            "charge_import_w": self.charge_import_w,
            "charge_export_w": self.charge_export_w,
        }


class RegulationMeasurement:
    """Running means of the meter while one battery regulates on it.

    ``observe`` once per control tick.  A tick counts when the tick before it
    was regulating in the same direction: the meter then shows what that
    regulating left, not the step into it.
    """

    def __init__(self) -> None:
        # day (ISO date) → direction → [seconds, import W·s, export W·s]
        self._days: dict[str, dict[str, list[float]]] = {}
        self._last: tuple[datetime, str] | None = None

    def observe(self, ts: datetime, direction: str | None, meter_w: float | None) -> None:
        """*direction*: ``DISCHARGE`` / ``CHARGE`` while the battery regulates
        and is at no limit, else ``None``.  *meter_w*: the meter it regulates
        on (+ import, − export)."""
        last, self._last = self._last, None
        if direction is None or meter_w is None:
            return
        self._last = (ts, direction)
        if last is None or last[1] != direction:
            return
        gap = ts - last[0]
        if gap <= timedelta(0) or gap > _MAX_GAP:
            return
        seconds = gap.total_seconds()
        day = self._days.setdefault(ts.date().isoformat(), {})
        acc = day.setdefault(direction, [0.0, 0.0, 0.0])
        acc[0] += seconds
        acc[1] += max(0.0, meter_w) * seconds
        acc[2] += max(0.0, -meter_w) * seconds
        if len(self._days) > KEEP_DAYS:
            for old in sorted(self._days)[:-KEEP_DAYS]:
                del self._days[old]

    def hours(self, direction: str) -> float:
        return sum(d[direction][0] for d in self._days.values() if direction in d) / 3600.0

    def _mean(self, direction: str) -> tuple[float, float] | None:
        """Mean (import, export) W of *direction*, ``None`` with too little time."""
        seconds = imp = exp = 0.0
        for day in self._days.values():
            if direction in day:
                seconds += day[direction][0]
                imp += day[direction][1]
                exp += day[direction][2]
        if seconds < MIN_HOURS * 3600.0:
            return None
        return round(imp / seconds, 1), round(exp / seconds, 1)

    def estimate(self) -> RegulationError | None:
        """The measured error; a direction without enough regulating time
        stays at 0 (perfect).  ``None`` while neither has enough."""
        discharge, charge = self._mean(DISCHARGE), self._mean(CHARGE)
        if discharge is None and charge is None:
            return None
        d_imp, d_exp = discharge or (0.0, 0.0)
        c_imp, c_exp = charge or (0.0, 0.0)
        return RegulationError(d_imp, d_exp, c_imp, c_exp)

    def to_dict(self) -> dict[str, Any]:
        return {"days": self._days}

    def load(self, data: dict[str, Any]) -> None:
        days = data.get("days") or {}
        self._days = {
            str(day): {
                str(direction): [float(v) for v in acc][:3]
                for direction, acc in dirs.items()
                if direction in (DISCHARGE, CHARGE) and len(acc) >= 3
            }
            for day, dirs in days.items()
        }
