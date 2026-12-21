"""Tests for the on/off cycle model and the short-term forecast it gives."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from itertools import pairwise

import pytest

from nornwatt.core.forecast import sum_forecasts
from nornwatt.core.learning.cycle_model import (
    CycleModel,
    fit_cycles,
    recent_rows,
    short_term,
)
from nornwatt.core.models import ForecastPoint

STEP = timedelta(minutes=5)
START = datetime(2026, 12, 1, tzinfo=UTC)
ON_W, OFF_W, SPIKE_W = 3000.0, 40.0, 4000.0
# Runs of 60, 75 and 90 min, pauses of 75, 90 and 105 min (in 5-minute steps).
RUNS = (12, 15, 18)
PAUSES = (15, 18, 21)


def _series(days: int = 4, *, spike: bool = True) -> list[tuple[datetime, float]]:
    """A device cycling through RUNS and PAUSES; every third pause carries a
    10-minute spike in its middle."""
    rows: list[tuple[datetime, float]] = []
    ts = START
    end = START + timedelta(days=days)
    i = 0
    while ts < end:
        for _ in range(RUNS[i % 3]):
            rows.append((ts, ON_W))
            ts += STEP
        pause = PAUSES[(i + 1) % 3]
        for k in range(pause):
            burst = spike and i % 3 == 0 and pause // 2 <= k < pause // 2 + 2
            rows.append((ts, SPIKE_W if burst else OFF_W))
            ts += STEP
        i += 1
    return [r for r in rows if r[0] < end]


def _day_kwh(rows: list[tuple[datetime, float]]) -> dict[date, float]:
    return {(START + timedelta(days=d)).date(): 30.0 for d in range(10)}


def _fit(days: int = 4, **kwargs) -> CycleModel:
    rows = _series(days, **kwargs)
    model, why = fit_cycles(rows, _day_kwh(rows), now=rows[-1][0], tz=UTC)
    assert model is not None, why
    return model


def test_fit_learns_levels_lengths_and_leaves_spikes_out():
    model = _fit()
    assert model.on_w == pytest.approx(ON_W)
    assert model.off_w == pytest.approx(OFF_W)
    assert OFF_W < model.threshold_w < ON_W
    assert ON_W < model.spike_w < SPIKE_W
    assert model.n_spikes > 0
    lengths = {int(r.split()[2]) for r in model.records}
    # No 10-minute "run": the spikes are part of the pause around them.
    assert lengths <= {5 * n for n in RUNS + PAUSES}
    assert model.typical_min(True, 30.0) == pytest.approx(75, abs=5)
    assert model.typical_min(False, 30.0) == pytest.approx(90, abs=5)
    assert model.usable
    assert 60 <= model.fade_min <= 240


def test_device_without_on_off_pattern_gets_no_cycle():
    rows = [(START + STEP * i, 500.0 + 10.0 * (i % 50)) for i in range(2000)]
    model, why = fit_cycles(rows, {}, now=rows[-1][0], tz=UTC)
    assert model is None
    assert why == "no clear on/off pattern"


def test_too_little_history_gets_no_cycle():
    rows = _series(4)[:200]
    model, why = fit_cycles(rows, {}, now=rows[-1][0], tz=UTC)
    assert model is None and why == "too little 5-minute history"


def test_just_started_expects_high_power():
    model = _fit()
    expected = model.expected_w(True, 1, 30.0, 6)
    # Every run lasts at least 12 steps: the next six are surely on.
    assert min(expected) == pytest.approx(ON_W)


def test_running_longer_than_usual_expects_low_power():
    model = _fit()
    expected = model.expected_w(True, max(RUNS) + 1, 30.0, 6)
    assert max(expected) == pytest.approx(OFF_W)


def test_paused_long_expects_rising_power():
    model = _fit()
    expected = model.expected_w(False, min(PAUSES), 30.0, 8)
    assert OFF_W < expected[0] < expected[3] < expected[7]
    # Just after a run ended nothing starts.
    assert model.expected_w(False, 1, 30.0, 6) == pytest.approx([OFF_W] * 6)


def test_record_survives_a_new_window_and_round_trips():
    model = _fit(4)
    rows = _series(8)[-4 * 288:]
    again, _ = fit_cycles(rows, _day_kwh(rows), previous=model, now=rows[-1][0], tz=UTC)
    assert again is not None
    assert again.n_runs > model.n_runs
    restored = CycleModel.from_dict(again.to_dict())
    assert restored.to_dict() == again.to_dict()
    assert restored.expected_w(True, 1, 30.0, 3) == again.expected_w(True, 1, 30.0, 3)


def test_run_lengths_follow_daily_energy():
    rows: list[tuple[datetime, float]] = []
    kwh: dict[date, float] = {}
    ts = START
    for d in range(8):
        cold = d % 2 == 0
        kwh[(START + timedelta(days=d)).date()] = 40.0 if cold else 25.0
        run = 24 if cold else 12
        while ts < START + timedelta(days=d + 1):
            rows += [(ts + STEP * k, ON_W) for k in range(run)]
            rows += [(ts + STEP * (run + k), OFF_W) for k in range(18)]
            ts += STEP * (run + 18)
    model, why = fit_cycles(rows, kwh, now=rows[-1][0], tz=UTC)
    assert model is not None, why
    assert model.typical_min(True, 40.0) > model.typical_min(True, 25.0) + 30
    # Outside the range seen: the ends of the range.
    assert model.typical_min(True, 80.0) == model.typical_min(True, 40.0)


def _base(ts: datetime) -> float:
    return 1.25


def test_short_term_blends_and_returns_to_the_daily_forecast():
    model = _fit()
    rows = _series(4)
    now = rows[-1][0] + timedelta(minutes=4)
    result = short_term(model, recent_rows(rows, now), now, 30.0, _base)
    assert not isinstance(result, str)
    points, state = result
    assert points[0][0] == now.replace(minute=now.minute - now.minute % 15)
    assert all(b[0] - a[0] == timedelta(minutes=15) for a, b in pairwise(points))
    assert points[-1][0].minute == 45  # up to the full hour after the fade
    # After the fade: exactly the daily forecast.
    fade_end = datetime.fromisoformat(state["reading_at"]) + STEP + timedelta(minutes=model.fade_min)
    assert all(kw == 1.25 for ts, kw in points if ts >= fade_end)
    assert points[0][1] != 1.25


def test_short_term_needs_a_fresh_reading_and_enough_cycles():
    model = _fit()
    rows = _series(4)
    late = rows[-1][0] + timedelta(minutes=25)
    assert short_term(model, recent_rows(rows, late), late, 30.0, _base) == "the power reading is stale"
    assert short_term(model, [], late, 30.0, _base) == "no current power reading"
    model.min_cycles = model.n_runs + 1
    now = rows[-1][0] + timedelta(minutes=4)
    assert short_term(model, recent_rows(rows, now), now, 30.0, _base) == "too few cycles seen"


def test_open_bucket_is_left_out_of_the_state():
    rows = _series(1)
    last = rows[-1][0]
    assert recent_rows(rows, last + timedelta(minutes=2))[-1][0] == last - STEP
    assert recent_rows(rows, last + timedelta(minutes=3))[-1][0] == last


def test_sum_forecasts_holds_hourly_values_between_quarter_points():
    hour = datetime(2026, 12, 1, 10, tzinfo=UTC)
    hourly = [ForecastPoint(timestamp=hour + timedelta(hours=h), value=1.0 + h) for h in range(3)]
    quarters = [ForecastPoint(timestamp=hour + timedelta(minutes=15 * q), value=3.0) for q in range(4)]
    quarters.append(ForecastPoint(timestamp=hour + timedelta(hours=1), value=0.5))
    total = {p.timestamp: p.value for p in sum_forecasts([hourly, quarters])}
    assert total[hour] == 4.0
    assert total[hour + timedelta(minutes=45)] == 4.0  # 1.0 held + 3.0
    assert total[hour + timedelta(hours=1)] == 2.5
    # The quarter forecast ended: only the hourly one counts after it.
    assert total[hour + timedelta(hours=2)] == 3.0
    assert sum_forecasts([hourly]) == hourly


# ── when the current run or pause likely ends ──────────────────────────────


def test_running_longer_stops_earlier_or_the_same():
    """With run lengths of one kind (here 60–90 min). With a short and a
    long kind, a run that has outlasted the short ones can likely stop later
    than a younger one: the times are the model's own, not forced."""
    model = _fit()
    young = model.timing(True, 6, 30.0, 48)["end"]
    old = model.timing(True, 10, 30.0, 48)["end"]
    # Same moment, steps ahead: the one running longer ends no later.
    for q in (0.25, 0.5, 0.75):
        assert old[q] is not None and young[q] is not None
        assert old[q] <= young[q]
    assert young[0.25] <= young[0.5] <= young[0.75]
    assert old[0.5] < young[0.5]


def test_a_time_beyond_the_window_is_left_out():
    model = _fit()
    # Every run lasts at least 12 steps: within 6 steps it surely runs on.
    timing = model.timing(True, 1, 30.0, 6)
    assert timing["end"] == {0.25: None, 0.5: None, 0.75: None}
    assert timing["next"] is None


def test_short_term_says_when_a_run_likely_stops_and_the_next_starts():
    model = _fit()
    rows = _series(4)
    now = rows[-1][0] + timedelta(minutes=4)
    result = short_term(model, recent_rows(rows, now), now, 30.0, _base)
    assert not isinstance(result, str)
    points, state = result
    end = {k: datetime.fromisoformat(v) for k, v in state["end"].items() if v is not None}
    assert end["p25"] <= end["p50"] <= end["p75"]
    assert all(t.minute % 5 == 0 for t in end.values())
    if state["on"]:
        assert state["run_min"] is None
        assert state["next_start"] is None or datetime.fromisoformat(state["next_start"]) > end["p50"]
    else:
        assert state["next_start"] is None and state["run_min"] == pytest.approx(75, abs=5)
    # Each corrected slot has the probabilities; the slots after the fade none.
    assert state["slots"] and state["slots"][0]["t"] == points[0][0].isoformat()
    assert len(state["slots"]) < len(points)
    assert all(0.0 <= s["hold"] <= 1.0 and 0.0 <= s["on"] <= 1.0 for s in state["slots"])


def test_a_paused_device_gets_its_start_and_the_run_length():
    model = _fit()
    rows = [(START + STEP * k, ON_W) for k in range(15)]
    rows += [(START + STEP * (15 + k), OFF_W) for k in range(10)]
    now = rows[-1][0] + timedelta(minutes=4)
    result = short_term(model, recent_rows(rows, now), now, 30.0, _base)
    assert not isinstance(result, str)
    _points, state = result
    assert state["on"] is False and state["minutes"] == 50
    # Pauses last 75 to 105 min: the likely start is within that.
    pause = datetime.fromisoformat(state["end"]["p50"]) - datetime.fromisoformat(state["since"])
    assert timedelta(minutes=75) <= pause <= timedelta(minutes=105)
    assert state["next_start"] is None
    assert state["run_min"] == pytest.approx(75, abs=5)
