"""What covers the house's consumption: solar, the batteries, the grid.

The house here is what it consumes without the cars (the household and its
heating and cooling).  Per step, solar covers it first, then what the
batteries give, and the grid the rest.  What the batteries give beyond that
goes to the cars or to the grid and covers nothing of the house; solar
beyond it is left over (it charges a battery or a car, or is fed in).
Home draws the expected consumption in these parts and names their shares
over the next hours.  With a power charge Home draws everything that goes
through the meter instead (``meter_cover``): the cars and the charging
batteries count, too.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Cover:
    """One step: the house's consumption split by what covers it (kW)."""

    solar_kw: float
    battery_kw: float
    grid_kw: float
    #: Solar the house does not need.
    solar_left_kw: float

    @property
    def house_kw(self) -> float:
        return self.solar_kw + self.battery_kw + self.grid_kw


def house_cover(
    solar_kw: float | None, household_kw: float | None, heating_kw: float | None,
    battery_kw: float | None,
) -> Cover | None:
    """The cover of one step: *solar_kw* produced, the house's consumption
    (*household_kw* and *heating_kw*), *battery_kw* of all batteries
    (+ = charging, − = giving).  None without any consumption value."""
    if household_kw is None and heating_kw is None:
        return None
    house = max(household_kw or 0.0, 0.0) + max(heating_kw or 0.0, 0.0)
    solar = max(solar_kw or 0.0, 0.0)
    from_solar = min(solar, house)
    rest = house - from_solar
    from_battery = min(max(-(battery_kw or 0.0), 0.0), rest)
    return Cover(solar_kw=from_solar, battery_kw=from_battery, grid_kw=rest - from_battery,
                 solar_left_kw=solar - from_solar)


def cover_shares(
    steps: Iterable[tuple[datetime, datetime, Cover | None]], start: datetime, end: datetime,
) -> dict[str, float | None]:
    """The shares of the house's energy in ``[start, end)`` that solar, the
    batteries and the grid cover, over *steps* ``(begin, end, cover)``
    (each counted with the part of it inside the window), the energy itself
    and the solar left over (kWh)::

        {"house_kwh", "solar_left_kwh", "solar", "battery", "grid"}

    The shares are 0..1 and None while the house uses no energy."""
    kwh = {"solar": 0.0, "battery": 0.0, "grid": 0.0, "left": 0.0}
    for a, b, c in steps:
        if c is None:
            continue
        hours = (min(b, end) - max(a, start)).total_seconds() / 3600.0
        if hours <= 0:
            continue
        kwh["solar"] += c.solar_kw * hours
        kwh["battery"] += c.battery_kw * hours
        kwh["grid"] += c.grid_kw * hours
        kwh["left"] += c.solar_left_kw * hours
    house = kwh["solar"] + kwh["battery"] + kwh["grid"]
    share = (lambda v: v / house) if house > 1e-6 else (lambda _v: None)
    return {"house_kwh": round(house, 3), "solar_left_kwh": round(kwh["left"], 3),
            "solar": share(kwh["solar"]), "battery": share(kwh["battery"]), "grid": share(kwh["grid"])}


def meter_cover(
    solar_kw: float | None, household_kw: float | None, heating_kw: float | None,
    mobility_kw: float | None, battery_kw: float | None,
) -> Cover | None:
    """The cover of one step of everything that goes through the meter: the
    house with its cars (*mobility_kw*) and the batteries while they charge.
    Solar covers it first, then what the batteries give, the grid the rest;
    with a power charge Home draws it with the grid at the bottom, where the
    limit is.  None without any consumption value."""
    if household_kw is None and heating_kw is None and mobility_kw is None:
        return None
    charging = max(battery_kw or 0.0, 0.0)
    rest = max(household_kw or 0.0, 0.0) + max(mobility_kw or 0.0, 0.0) + charging
    return house_cover(solar_kw, rest, heating_kw, battery_kw)
