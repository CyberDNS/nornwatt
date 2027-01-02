"""The figures Home shows: the saving of the last 30 days as a share of what
the house without Nornwatt paid and how it added up (core/savings/reporting
saved_share, saved_curve), and what covers the house's consumption ahead
(core/house_cover)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.house_cover import Cover, cover_shares, house_cover, meter_cover
from nornwatt.core.regional import site_zone
from nornwatt.core.savings import (
    MEASURED,
    MEASURING_FOR,
    NOT_MEASURED,
    saved_curve,
    saved_figures,
    saved_share,
    window_start,
)

NOW = datetime(2026, 11, 16, 12, 0).astimezone().astimezone(UTC)   # local noon
START = window_start(30, NOW)
HOUR = timedelta(hours=1)


def _row(start: datetime, saving: float, cost: float = 1.0) -> dict:
    """A slot whose house without Nornwatt paid *cost*, the real one *cost* − *saving*."""
    return {"slot_start": start, "saving": saving, "uncontrolled_cost": cost, "real_cost": cost - saving,
            "components": {"batteries": saving}, "held": None, "detail": {}}


def _figure(rows: list[dict]) -> dict:
    (fig,) = saved_figures(rows, NOW, ["batteries"], 15, windows=(30,))
    return {**fig, **saved_share(rows, START, fig["saved"]), "curve": saved_curve(rows, START, 15)}


def test_thirty_whole_days_give_the_saving_its_share_and_a_curve_per_day() -> None:
    rows = [_row(START + timedelta(days=d, hours=12), 0.5, 10.0) for d in range(30)]
    fig = _figure(rows)
    assert fig["state"] == MEASURED
    assert fig["saved"] == pytest.approx(15.0)
    assert fig["cost"] == pytest.approx(300.0)
    assert fig["share"] == pytest.approx(0.05)
    assert len(fig["curve"]) == 30
    assert fig["curve"][0]["saved"] == pytest.approx(0.5)
    assert fig["curve"][-1]["saved"] == pytest.approx(fig["saved"])
    # A slot before the window counts in neither figure.
    fig = _figure([_row(START - HOUR, 9.0, 9.0), *rows])
    assert fig["saved"] == pytest.approx(15.0) and fig["cost"] == pytest.approx(300.0)
    assert fig["curve"][0]["date"] == START.astimezone(site_zone()).date().isoformat()


def test_fewer_days_of_data_say_since_when() -> None:
    first = NOW - MEASURING_FOR - timedelta(days=2)
    fig = _figure([_row(first, 0.3), _row(first + HOUR, -0.1)])
    assert fig["state"] == MEASURED
    assert fig["since"] == first.isoformat()
    assert datetime.fromisoformat(fig["since"]) > START
    assert fig["saved"] == pytest.approx(0.2)
    assert [d["saved"] for d in fig["curve"]] == [pytest.approx(0.2)]


def test_nothing_measured_has_no_figure_share_or_curve() -> None:
    fig = _figure([])
    assert fig["state"] == NOT_MEASURED
    assert fig["saved"] is None and fig["share"] is None and fig["cost"] is None
    assert saved_share([], START, None) == {"cost": None, "share": None}


@pytest.mark.parametrize(("cost", "share"), [(-0.01, None), (0.0, None), (0.01, 10.0)])
def test_a_cost_of_zero_or_below_has_no_share(cost: float, share: float | None) -> None:
    out = saved_share([_row(START + HOUR, 0.1, cost)], START, 0.1)
    assert out["cost"] == pytest.approx(cost)
    assert out["share"] == (pytest.approx(share) if share is not None else None)


def test_a_loss_has_a_negative_share() -> None:
    assert saved_share([_row(START + HOUR, -1.0, 20.0)], START, -1.0)["share"] == pytest.approx(-0.05)


# ── what covers the house ──

def test_without_solar_the_grid_covers_what_the_batteries_do_not() -> None:
    assert house_cover(None, 2.0, 1.0, -1.0) == Cover(solar_kw=0.0, battery_kw=1.0, grid_kw=2.0, solar_left_kw=0.0)
    assert house_cover(0.0, 2.0, None, 0.0) == Cover(0.0, 0.0, 2.0, 0.0)


def test_solar_covers_first_and_what_is_left_over_is_named() -> None:
    c = house_cover(5.0, 0.8, 0.2, 3.0)                 # the batteries charge from the rest
    assert c == Cover(solar_kw=1.0, battery_kw=0.0, grid_kw=0.0, solar_left_kw=4.0)
    assert c.house_kw == pytest.approx(1.0)
    # Just below, at and above the house's need.
    assert house_cover(0.99, 1.0, 0.0, 0.0).grid_kw == pytest.approx(0.01)
    assert house_cover(1.0, 1.0, 0.0, 0.0) == Cover(1.0, 0.0, 0.0, 0.0)
    assert house_cover(1.01, 1.0, 0.0, 0.0).solar_left_kw == pytest.approx(0.01)


def test_a_battery_feeding_a_car_covers_only_the_house() -> None:
    # The batteries give 5 kW, the house needs 1 kW: the rest goes to the car, not to the house.
    c = house_cover(0.0, 1.0, 0.0, -5.0)
    assert c == Cover(solar_kw=0.0, battery_kw=1.0, grid_kw=0.0, solar_left_kw=0.0)


def test_through_the_meter_the_car_and_the_charging_battery_count() -> None:
    # House 1 kW, car 2 kW, battery charging 1 kW, solar 1.5 kW: the grid brings the rest.
    assert meter_cover(1.5, 0.8, 0.2, 2.0, 1.0) == Cover(solar_kw=1.5, battery_kw=0.0, grid_kw=2.5, solar_left_kw=0.0)
    # A discharging battery covers the car as well, beyond the house.
    assert meter_cover(0.0, 1.0, 0.0, 2.0, -2.5) == Cover(0.0, 2.5, 0.5, 0.0)
    # Feeding in: what is not used is left over, nothing from the grid.
    assert meter_cover(4.0, 1.0, 0.0, 0.0, 0.0) == Cover(1.0, 0.0, 0.0, 3.0)
    assert meter_cover(None, None, None, 2.0, None) == Cover(0.0, 0.0, 2.0, 0.0)
    assert meter_cover(1.0, None, None, None, 1.0) is None


def test_no_consumption_value_has_no_cover() -> None:
    assert house_cover(2.0, None, None, 0.0) is None


def test_the_shares_count_the_part_of_each_step_in_the_window() -> None:
    a = NOW
    steps = [
        (a - HOUR, a + HOUR, Cover(1.0, 0.0, 1.0, 0.0)),          # half of it in the window
        (a + HOUR, a + 2 * HOUR, Cover(0.0, 1.0, 0.0, 2.0)),
        (a + 2 * HOUR, a + 3 * HOUR, None),
        (a + 24 * HOUR, a + 25 * HOUR, Cover(0.0, 0.0, 9.0, 0.0)),  # after the window
    ]
    out = cover_shares(steps, a, a + 24 * HOUR)
    assert out["house_kwh"] == pytest.approx(3.0)
    assert out["solar"] == pytest.approx(1 / 3) and out["battery"] == pytest.approx(1 / 3)
    assert out["grid"] == pytest.approx(1 / 3)
    assert out["solar_left_kwh"] == pytest.approx(2.0)
    empty = cover_shares([(a, a + HOUR, Cover(0.0, 0.0, 0.0, 1.0))], a, a + 24 * HOUR)
    assert empty["solar"] is None and empty["grid"] is None and empty["house_kwh"] == 0.0
