"""Energy flows of a period: sources to sinks per bucket (core/energy_flows)."""

from datetime import UTC, datetime

import pytest

from nornwatt.core.energy_flows import (
    BATTERY,
    EXPORT,
    HOUSEHOLD,
    SOLAR,
    FlowBucket,
    MeasuredLoad,
    grid_node,
    split_bucket,
    summarize,
)

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
GRID = grid_node("household")
GRID_HP = grid_node("heatpump")


def bucket(**kw) -> FlowBucket:
    return FlowBucket(start=T0, hours=1.0, **{"grid_kw": 0.0, "solar_kw": 0.0, "battery_kw": 0.0, **kw})


def test_household_is_what_the_measured_loads_leave() -> None:
    r = split_bucket(
        bucket(grid_kw=3.0, loads=[MeasuredLoad("heating_cooling", 1.0), MeasuredLoad("mobility", 1.5)]),
        "household",
    )
    assert r.purposes_kw == pytest.approx({HOUSEHOLD: 0.5, "heating_cooling": 1.0, "mobility": 1.5})
    assert r.flows == pytest.approx(
        {(GRID, HOUSEHOLD): 0.5, (GRID, "heating_cooling"): 1.0, (GRID, "mobility"): 1.5}
    )


def test_solar_serves_loads_then_battery_then_export() -> None:
    # 5 kW solar: 1 kW household, 2 kW into the battery, 2 kW exported.
    r = split_bucket(bucket(grid_kw=-2.0, solar_kw=5.0, battery_kw=2.0), "household")
    assert r.flows == pytest.approx(
        {(SOLAR, HOUSEHOLD): 1.0, (SOLAR, BATTERY): 2.0, (SOLAR, EXPORT): 2.0}
    )


def test_battery_charged_from_the_grid() -> None:
    r = split_bucket(bucket(grid_kw=3.0, battery_kw=2.0), "household")
    assert r.flows == pytest.approx({(GRID, HOUSEHOLD): 1.0, (GRID, BATTERY): 2.0})


def test_load_on_its_own_tariff_takes_the_grid_at_that_tariff() -> None:
    # The battery covers the household; the heat pump draws from the grid.
    r = split_bucket(
        bucket(grid_kw=3.0, battery_kw=-0.5, loads=[MeasuredLoad("heating_cooling", 3.0, "heatpump")]),
        "household",
    )
    assert r.flows == pytest.approx({(BATTERY, HOUSEHOLD): 0.5, (GRID_HP, "heating_cooling"): 3.0})


def test_surplus_of_the_house_feeds_the_load_on_its_own_tariff() -> None:
    # 4 kW solar, 1 kW household: 3 kW left for a 2 kW heat pump, 1 kW exported.
    r = split_bucket(
        bucket(grid_kw=-1.0, solar_kw=4.0, loads=[MeasuredLoad("heating_cooling", 2.0, "heatpump")]),
        "household",
    )
    assert r.flows == pytest.approx(
        {(SOLAR, HOUSEHOLD): 1.0, (SOLAR, "heating_cooling"): 2.0, (SOLAR, EXPORT): 1.0}
    )


def test_loads_never_exceed_the_consumption() -> None:
    # Meters that disagree: 2 kW measured loads, 1 kW consumed.
    r = split_bucket(bucket(grid_kw=1.0, loads=[MeasuredLoad("mobility", 2.0)]), "household")
    assert r.purposes_kw == pytest.approx({HOUSEHOLD: 0.0, "mobility": 1.0})
    assert sum(r.flows.values()) == pytest.approx(1.0)


def test_summary_totals_and_cost_per_tariff() -> None:
    prices = {"household": 0.30, "heatpump": 0.18}
    s = summarize(
        [
            FlowBucket(T0, 0.5, grid_kw=4.0, solar_kw=0.0, battery_kw=0.0, prices=prices,
                       loads=[MeasuredLoad("heating_cooling", 3.0, "heatpump")]),
            FlowBucket(T0, 0.5, grid_kw=-1.0, solar_kw=2.0, battery_kw=0.0, prices=prices),
        ],
        "household",
    )
    assert s.grid_kwh == pytest.approx({"household": 0.5, "heatpump": 1.5})
    assert s.grid_cost == pytest.approx({"household": 0.15, "heatpump": 0.27})
    assert s.purposes_kwh == pytest.approx({HOUSEHOLD: 1.0, "heating_cooling": 1.5})
    assert s.solar_kwh == pytest.approx(1.0)
    assert s.export_kwh == pytest.approx(0.5)


def test_cost_unknown_without_a_price() -> None:
    s = summarize([bucket(grid_kw=1.0)], "household")
    assert s.grid_cost == {"household": None}
