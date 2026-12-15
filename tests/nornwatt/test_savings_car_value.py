"""What a car's kWh charged ahead are expected to bring follows the newest
plan: the price the uncontrolled car pays for them in the plan's forecast
(core/savings.py, ``SavingsTracker.forecast_car_values``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.savings import (
    CAR_DEFAULT,
    CAR_FORECAST,
    EvLive,
    LiveSample,
    SavingsSlot,
    SavingsTracker,
    saved_series,
)
from nornwatt.core.savings_rebuild import HistoryBucket, RebuildSession, rebuild_slots

NOON = datetime(2026, 11, 15, 12, 0).astimezone().astimezone(UTC)   # local noon
DEADLINE = NOON + timedelta(hours=16)                                 # 04:00 the next day
CHEAP, ESTIMATED, PUBLISHED = 0.20, 0.40, 0.30


def _live(tracker: SavingsTracker, minutes: int, kw: float, price: float,
          plugged: bool = True) -> list[SavingsSlot]:
    return tracker.tick(LiveSample(
        timestamp=NOON + timedelta(minutes=minutes), site_net_kw=kw, storage_kw={}, stored_kwh={},
        ev={"cp": EvLive(plugged=plugged, power_kw=kw, max_kw=11.0)}, secondary=[],
        import_price=price, export_price=0.08,
    ))


def _steps(from_h: int, to_h: int, night: float, *, plugged: bool = True,
           max_kw: float = 11.0) -> list[LiveSample]:
    """A plan's hourly steps from *from_h* to *to_h* (hours after noon): the
    real car does not charge; the night hours (from 02:00) cost *night*."""
    return [LiveSample(
        timestamp=NOON + timedelta(hours=h + 1), site_net_kw=0.0, storage_kw={}, stored_kwh={},
        ev={"cp": EvLive(plugged=plugged, power_kw=0.0, max_kw=max_kw)}, secondary=[],
        import_price=night if h >= 14 else ESTIMATED, export_price=0.08,
    ) for h in range(from_h, to_h)]


def _plan(tracker: SavingsTracker, at_h: int, steps: list[LiveSample]) -> None:
    """A plan made *at_h* hours after noon, as the server applies it."""
    tracker.forecast(NOON + timedelta(hours=at_h), steps)
    tracker.set_held_values(car_forecast=tracker.forecast_car_values)


def _charged_ahead(base: float = 0.35) -> tuple[SavingsTracker, list[SavingsSlot]]:
    """The car charges 6 kWh at 0.20 in the first hour for a target due at
    04:00 (the uncontrolled car buys them then, at the last moment); *base*:
    its value without a forecast."""
    tracker = SavingsTracker([], step_minutes=60)
    tracker._max_gap_s = 600.0                        # samples every 5 minutes
    tracker.set_held_values(cars={"ev1": base, CAR_DEFAULT: 0.25})
    slots = _live(tracker, 0, 0.0, CHEAP)
    tracker.set_ev_goal("cp", 6.0, DEADLINE, vehicle_id="ev1")
    for m in range(5, 65, 5):
        slots += _live(tracker, m, 6.0 if m <= 60 else 0.0, CHEAP)
    tracker.set_ev_goal("cp", 0.0, DEADLINE, vehicle_id="ev1")
    return tracker, slots


def _row(slot: SavingsSlot) -> dict:
    return {"slot_start": slot.start, "saving": slot.saving, "components": slot.components,
            "uncontrolled_cost": slot.uncontrolled_cost, "real_cost": slot.real_cost,
            "held": slot.held}


def test_published_prices_change_the_expectation_when_they_arrive() -> None:
    """Charged ahead while the night is estimated at 0.40; at 16:00 the night
    is published at 0.30: the expectation drops in the slot after that plan,
    on the day it became known, and the purchase at 03:00 books what was
    last expected, so the next day carries no correction."""
    tracker, slots = _charged_ahead()
    _plan(tracker, 1, _steps(1, 16, ESTIMATED))
    for m in range(65, 245, 5):
        slots += _live(tracker, m, 0.0, ESTIMATED)
    _plan(tracker, 4, _steps(4, 16, PUBLISHED))
    for m in range(245, 1025, 5):
        slots += _live(tracker, m, 0.0, PUBLISHED if m > 14 * 60 else ESTIMATED)
    rows = [_row(s) for s in slots]
    held = {r["slot_start"]: r["held"].get("ev1") for r in rows}

    at = NOON + timedelta(hours=3)                    # the slot before the second plan
    assert held[at]["value_eur_per_kwh"] == pytest.approx(ESTIMATED)
    assert held[at]["expected_eur"] == pytest.approx(6.0 * (ESTIMATED - CHEAP))
    after = held[NOON + timedelta(hours=4)]
    assert after["value_eur_per_kwh"] == pytest.approx(PUBLISHED)
    last_expected = after["expected_eur"]
    assert last_expected == pytest.approx(6.0 * (PUBLISHED - CHEAP))
    assert held[NOON + timedelta(hours=15)] is None   # bought by 04:00

    booked = sum(r["saving"] for r in rows)
    assert booked == pytest.approx(6.0 * (PUBLISHED - CHEAP))
    assert booked == pytest.approx(last_expected)
    series = saved_series(rows, rows[0]["slot_start"], 60)
    assert series["saved"] == pytest.approx(booked)   # what was counted is released
    first, second = series["days"]
    assert first["change"] == pytest.approx(last_expected)
    assert second["change"] == pytest.approx(0.0, abs=1e-6)


def test_a_car_away_keeps_its_value() -> None:
    """Charged 6 kWh beyond a target due at 13:00, left after it: the car
    carries them, and a plan whose steps keep it away does not see them
    bought."""
    tracker = SavingsTracker([], step_minutes=60)
    tracker._max_gap_s = 600.0
    tracker.set_held_values(cars={"ev1": 0.35})
    _live(tracker, 0, 0.0, CHEAP)
    tracker.set_ev_goal("cp", 0.0, NOON + timedelta(hours=1), vehicle_id="ev1")
    for m in range(5, 75, 5):
        _live(tracker, m, 6.0 if m <= 60 else 0.0, CHEAP)
    _live(tracker, 80, 0.0, ESTIMATED, plugged=False)      # gone after its deadline
    assert tracker.state.ev_carry["ev1"][0][0] == pytest.approx(6.0)
    _plan(tracker, 2, _steps(2, 16, PUBLISHED, plugged=False))
    assert tracker.forecast_car_values == {}
    entry = tracker.held()["ev1"]
    assert entry["kwh"] == pytest.approx(6.0) and entry["value_eur_per_kwh"] == pytest.approx(0.35)


def test_a_deadline_beyond_the_plan_mixes_the_part_it_sees_with_the_cars_value() -> None:
    """At 4 kW the uncontrolled car buys 2 kWh from 02:30, which the plan
    (ending at 03:00) sees at 0.30, and 4 kWh after it: those keep 0.35."""
    tracker, _slots = _charged_ahead()
    _plan(tracker, 1, _steps(1, 15, PUBLISHED, max_kw=4.0))
    value = (2.0 * PUBLISHED + 4.0 * 0.35) / 6.0
    assert tracker.forecast_car_values == {"ev1": pytest.approx(value)}
    assert tracker.held()["ev1"]["value_eur_per_kwh"] == pytest.approx(value, abs=1e-5)
    # The next plan sees all of it: its value replaces the mix.
    _plan(tracker, 2, _steps(2, 16, PUBLISHED, max_kw=4.0))
    assert tracker.held()["ev1"]["value_eur_per_kwh"] == pytest.approx(PUBLISHED)


def test_a_car_holding_nothing_gets_no_forecast_value() -> None:
    tracker = SavingsTracker([], step_minutes=60)
    tracker._max_gap_s = 600.0
    _live(tracker, 0, 0.0, CHEAP)
    tracker.set_ev_goal("cp", 6.0, DEADLINE, vehicle_id="ev1")
    _plan(tracker, 0, _steps(0, 16, PUBLISHED))
    assert tracker.forecast_car_values == {}
    assert "ev1" not in tracker.held()
    assert not tracker.holds_car_energy()


def test_a_recompute_values_the_car_from_each_recorded_plans_forecast() -> None:
    """The replay runs each recorded plan's forecast from the state it has
    reached then, as live: the slot after the plan carries its value, and a
    plan made while the car holds nothing clears it."""
    five = timedelta(minutes=5)
    buckets = [HistoryBucket(
        start=NOON + n * five, site_net_kw=6.0 if n < 12 else 0.0, storage_kw={}, stored_kwh={},
        ev_kw={"cp": 6.0 if n < 12 else 0.0}, secondary=[], import_price=CHEAP, export_price=0.08,
    ) for n in range(36)]
    sessions = [RebuildSession("cp", NOON, NOON + timedelta(hours=18))]
    goals = {"cp": [(NOON, {"remaining_kwh": 6.0, "deadline": DEADLINE, "vehicle_id": "ev1"}),
                    (NOON + timedelta(minutes=61), {"remaining_kwh": 0.0, "deadline": DEADLINE,
                                                    "vehicle_id": "ev1"})]}
    tracker = SavingsTracker([], step_minutes=60)
    slots = rebuild_slots(
        tracker, buckets, sessions, five, {"cp": 11.0}, goals=goals,
        held_values=[(NOON, {"cars": {"ev1": 0.35}})],
        forecasts=[(NOON, NOON, _steps(0, 16, ESTIMATED)),            # holds nothing yet
                   (NOON + timedelta(hours=2), NOON + timedelta(hours=2), _steps(2, 16, PUBLISHED))],
    )
    values = [s.held.get("ev1", {}).get("value_eur_per_kwh") for s in slots]
    assert values == [pytest.approx(0.35), pytest.approx(0.35), pytest.approx(PUBLISHED)]
    assert tracker.state.held_values[CAR_FORECAST] == {"ev1": pytest.approx(PUBLISHED)}
