"""Per bidding zone: where the weather is read and which days are public holidays.

Only zones listed here get the learned model; any other zone is estimated
with the mean of the last week's prices.  The points of DE-LU are the ones of
the backtest in ``scripts/price_study``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache

from ...core.learning.price_model import easter


@dataclass(frozen=True)
class WeatherPoint:
    name: str
    latitude: float
    longitude: float
    wind: bool = False
    solar: bool = False
    temp: bool = False


@dataclass(frozen=True)
class ZoneSpec:
    """Wind points follow the installed wind power, solar points the installed
    PV, temperature points the population."""

    points: tuple[WeatherPoint, ...]
    holidays: Callable[[int], frozenset[date]]

    def is_holiday(self, day: date) -> bool:
        return day in self.holidays(day.year)

    @property
    def wind_points(self) -> list[int]:
        return [i for i, p in enumerate(self.points) if p.wind]

    @property
    def solar_points(self) -> list[int]:
        return [i for i, p in enumerate(self.points) if p.solar]

    @property
    def temp_points(self) -> list[int]:
        return [i for i, p in enumerate(self.points) if p.temp]


@lru_cache(maxsize=64)
def german_holidays(year: int) -> frozenset[date]:
    """Public holidays of all German states."""
    e = easter(year)
    return frozenset({
        date(year, 1, 1), e - timedelta(days=2), e + timedelta(days=1), date(year, 5, 1),
        e + timedelta(days=39), e + timedelta(days=50), date(year, 10, 3),
        date(year, 12, 25), date(year, 12, 26),
    })


_P = WeatherPoint
ZONE_SPECS: dict[str, ZoneSpec] = {
    "DE-LU": ZoneSpec(
        points=(
            _P("north_sea_offshore", 54.3, 6.5, wind=True),
            _P("baltic_offshore", 54.8, 13.8, wind=True),
            _P("schleswig_holstein", 54.4, 9.2, wind=True),
            _P("lower_saxony_nw", 53.3, 7.8, wind=True),
            _P("lower_saxony_e", 52.7, 10.0, wind=True, solar=True),
            _P("mecklenburg", 53.8, 12.2, wind=True),
            _P("brandenburg", 52.4, 13.5, wind=True, solar=True, temp=True),
            _P("saxony_anhalt", 51.9, 11.6, wind=True, solar=True),
            _P("nrw", 51.4, 7.4, wind=True, solar=True, temp=True),
            _P("hesse", 50.2, 8.7, solar=True, temp=True),
            _P("franconia", 49.5, 10.9, solar=True, temp=True),
            _P("bavaria", 48.5, 12.0, solar=True, temp=True),
            _P("baden_wuerttemberg", 48.6, 9.2, solar=True, temp=True),
            _P("hamburg", 53.55, 10.0, temp=True),
        ),
        holidays=german_holidays,
    ),
}
