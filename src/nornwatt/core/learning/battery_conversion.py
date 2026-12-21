"""A battery inverter's efficiency and fixed loss, measured directly (#169).

A battery that reports its power on the battery side of the inverter
(``DeviceState.battery_power_w``, e.g. current × voltage of an SMA) next to
the power at its AC connection shows the conversion loss in every reading,
without the state of charge:

    charging:     P_battery = (P_ac − charge_loss) × charge_efficiency
    discharging:  P_ac      = P_battery × discharge_efficiency − discharge_loss

Per direction this is a straight line, fitted by least squares over the
readings: its slope is the efficiency, its intercept the fixed loss while
converting.  While the battery idles, what leaves it on the battery side is
its self-consumption (an inverter asleep draws nothing from the grid, but
its electronics still run from the battery).

Only sums are kept, per day (``DayStats``), so the estimate looks back over
the learner's history without storing the readings, and survives restarts.

A direction is confident with at least ``_MIN_HOURS`` of readings that span
``_MIN_RANGE`` of the battery's power (a line through readings at one power
does not tell slope from intercept), a fixed loss known to
``_MAX_LOSS_SE_W`` and a line that explains the readings (``_MIN_R2``).

What this cannot see is loss inside the battery pack and a state of charge
that drifts: those show only in the SoC balance (``core/learning/battery_efficiency``,
which fits the self-consumption with the values measured here as given).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

__all__ = ["ConversionEstimate", "ConversionMeasurement", "DirectionEstimate"]

_MAX_SAMPLE_S = 60.0
"""Longest time one reading stands for (a longer gap is a pause, not data)."""

_MIN_RATIO, _MAX_RATIO = 0.3, 1.05
"""Output ÷ input outside this range is a reading taken while the power was
changing (the two sides are not read at the same instant), not a loss."""

_MIN_HOURS = 1.0
_MIN_RANGE = 0.2
_MAX_LOSS_SE_W = 10.0
_MIN_R2 = 0.98
_MIN_IDLE_HOURS = 6.0


@dataclass
class _Line:
    """Sums for the least-squares line of y against x."""

    n: int = 0
    seconds: float = 0.0
    sx: float = 0.0
    sy: float = 0.0
    sxx: float = 0.0
    sxy: float = 0.0
    syy: float = 0.0
    x_min: float | None = None
    x_max: float | None = None

    def add(self, x: float, y: float, seconds: float) -> None:
        self.n += 1
        self.seconds += seconds
        self.sx += x
        self.sy += y
        self.sxx += x * x
        self.sxy += x * y
        self.syy += y * y
        self.x_min = x if self.x_min is None else min(self.x_min, x)
        self.x_max = x if self.x_max is None else max(self.x_max, x)

    def merge(self, other: _Line) -> None:
        for name in ("n", "seconds", "sx", "sy", "sxx", "sxy", "syy"):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        for name, pick in (("x_min", min), ("x_max", max)):
            mine, theirs = getattr(self, name), getattr(other, name)
            if theirs is not None:
                setattr(self, name, theirs if mine is None else pick(mine, theirs))

    def fit(self) -> tuple[float, float, float, float] | None:
        """``(slope, intercept, standard error of the intercept, R²)``."""
        if self.n < 3:
            return None
        mean_x, mean_y = self.sx / self.n, self.sy / self.n
        var_x = self.sxx - self.n * mean_x * mean_x
        var_y = self.syy - self.n * mean_y * mean_y
        if var_x <= 1e-9 or var_y <= 1e-9:
            return None
        cov = self.sxy - self.n * mean_x * mean_y
        slope = cov / var_x
        intercept = mean_y - slope * mean_x
        sse = max(0.0, var_y - slope * cov)
        se = math.sqrt(sse / (self.n - 2) * (1.0 / self.n + mean_x * mean_x / var_x))
        return slope, intercept, se, 1.0 - sse / var_y


@dataclass
class DayStats:
    """One day's sums: a line per direction and the idle battery-side power."""

    charge: _Line = field(default_factory=_Line)
    """x = AC power in, y = battery power in."""
    discharge: _Line = field(default_factory=_Line)
    """x = battery power out, y = AC power out."""
    idle_seconds: float = 0.0
    idle_wh_out: float = 0.0
    """Energy that left the battery (battery side) while it idled, Wh."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> DayStats:
        return cls(
            charge=_Line(**d.get("charge", {})),
            discharge=_Line(**d.get("discharge", {})),
            idle_seconds=float(d.get("idle_seconds", 0.0)),
            idle_wh_out=float(d.get("idle_wh_out", 0.0)),
        )


@dataclass
class DirectionEstimate:
    efficiency: float
    loss_w: float
    loss_se_w: float
    """Standard error of the fixed loss."""
    r2: float
    hours: float
    min_w: float
    max_w: float
    """Range of the power the readings cover (AC side when charging,
    battery side when discharging)."""
    confident: bool


@dataclass
class ConversionEstimate:
    """What the readings of the last days say (see the module docstring)."""

    charge: DirectionEstimate | None
    discharge: DirectionEstimate | None
    self_consumption_w: float | None
    """Mean power leaving the battery while idle; None with too little idle
    time (``_MIN_IDLE_HOURS``)."""
    idle_hours: float
    days: int

    @property
    def confident(self) -> bool:
        """Both directions are measured well enough to plan and command with."""
        return bool(self.charge and self.charge.confident
                    and self.discharge and self.discharge.confident)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "confident": self.confident}


class ConversionMeasurement:
    """Collects the readings of one battery and estimates its inverter."""

    def __init__(self, max_charge_w: float, max_discharge_w: float, standby_w: float = 50.0) -> None:
        self._max_charge_w = max_charge_w
        self._max_discharge_w = max_discharge_w
        self._standby_w = standby_w
        self.days: dict[str, DayStats] = {}
        self._last: datetime | None = None

    @property
    def has_data(self) -> bool:
        return bool(self.days)

    def observe(self, ts: datetime, ac_w: float | None, battery_w: float | None) -> None:
        """One reading: power at the AC connection and at the battery (W,
        positive = charging, both)."""
        previous, self._last = self._last, ts
        if ac_w is None or battery_w is None:
            return
        seconds = (ts - previous).total_seconds() if previous is not None else 0.0
        if seconds <= 0:
            return
        seconds = min(seconds, _MAX_SAMPLE_S)
        day = self.days.setdefault(ts.date().isoformat(), DayStats())
        idle = self._standby_w
        if ac_w > idle and battery_w > 0:
            if _MIN_RATIO <= battery_w / ac_w <= _MAX_RATIO:
                day.charge.add(ac_w, battery_w, seconds)
        elif battery_w < -idle and ac_w < 0:
            if _MIN_RATIO <= ac_w / battery_w <= _MAX_RATIO:
                day.discharge.add(-battery_w, -ac_w, seconds)
        elif abs(ac_w) <= idle and abs(battery_w) <= idle:
            day.idle_seconds += seconds
            day.idle_wh_out += -battery_w * seconds / 3600.0

    def prune(self, now: datetime, history: timedelta) -> None:
        first = (now - history).date().isoformat()
        self.days = {day: stats for day, stats in self.days.items() if day >= first}

    def _direction(self, line: _Line, max_w: float, charging: bool) -> DirectionEstimate | None:
        fitted = line.fit()
        if fitted is None or line.x_min is None or line.x_max is None:
            return None
        slope, intercept, se, r2 = fitted
        if slope <= 0:
            return None
        # charging:    battery = η·ac − η·loss      → loss = −intercept / η
        # discharging: ac      = η·battery − loss   → loss = −intercept
        loss = -intercept / slope if charging else -intercept
        loss_se = se / slope if charging else se
        hours = line.seconds / 3600.0
        confident = (
            hours >= _MIN_HOURS
            and line.x_max - line.x_min >= _MIN_RANGE * max_w
            and 0.7 <= slope <= 1.0
            and loss >= -loss_se
            and loss_se <= _MAX_LOSS_SE_W
            and r2 >= _MIN_R2
        )
        return DirectionEstimate(
            efficiency=round(min(slope, 1.0), 4), loss_w=round(max(0.0, loss), 1),
            loss_se_w=round(loss_se, 2), r2=round(r2, 5), hours=round(hours, 2),
            min_w=round(line.x_min), max_w=round(line.x_max), confident=confident,
        )

    def estimate(self) -> ConversionEstimate | None:
        """The estimate over every day kept, or None without readings."""
        if not self.days:
            return None
        charge, discharge = _Line(), _Line()
        idle_s = idle_wh = 0.0
        for stats in self.days.values():
            charge.merge(stats.charge)
            discharge.merge(stats.discharge)
            idle_s += stats.idle_seconds
            idle_wh += stats.idle_wh_out
        idle_h = idle_s / 3600.0
        return ConversionEstimate(
            charge=self._direction(charge, self._max_charge_w, charging=True),
            discharge=self._direction(discharge, self._max_discharge_w, charging=False),
            self_consumption_w=round(max(0.0, idle_wh / idle_h), 1) if idle_h >= _MIN_IDLE_HOURS else None,
            idle_hours=round(idle_h, 2),
            days=len(self.days),
        )

    def to_dict(self) -> dict[str, Any]:
        return {day: stats.to_dict() for day, stats in self.days.items()}

    def load(self, data: dict[str, Any]) -> None:
        self.days = {day: DayStats.from_dict(d) for day, d in data.items()}
