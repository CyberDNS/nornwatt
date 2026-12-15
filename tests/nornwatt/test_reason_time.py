"""Moments in plan reasons, named for the reader (core/reason_time.py)."""

from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from nornwatt.core.reason_time import render_reason, time_marker

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture(autouse=True)
def berlin(monkeypatch):
    """Local time is Europe/Berlin (UTC+1 in December)."""
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _at(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    """December 2026, Berlin time (the 15th is a Tuesday)."""
    return datetime(2026, 12, day, hour, minute, second, tzinfo=BERLIN)


# A charge on Wednesday 03:30 for use on Thursday 17:00: the reason is the
# same whichever slot carries it; only the reader's day names the moment.
REASON = f"Charging from grid at €0.35/kWh for use from {time_marker(_at(17, 17))} (estimated €0.63/kWh)."


@pytest.mark.parametrize(("now", "named"), [
    (_at(15, 14), "Thu 17:00"),               # read on Tuesday, the day before the slot
    (_at(15, 23, 59, 59), "Thu 17:00"),       # the last second of Tuesday
    (_at(16, 0), "tomorrow 17:00"),           # Wednesday from midnight on, the slot's day
    (_at(16, 23, 59, 59), "tomorrow 17:00"),
    (_at(17, 0), "17:00"),                    # Thursday, the moment's own day
    (_at(17, 18), "17:00"),
], ids=["tue", "tue-23:59:59", "wed-00:00", "wed-23:59:59", "thu-00:00", "thu-after"])
def test_the_moment_is_named_relative_to_the_reader(now: datetime, named: str) -> None:
    assert render_reason(REASON, now) == (
        f"Charging from grid at €0.35/kWh for use from {named} (estimated €0.63/kWh).")


@pytest.mark.parametrize(("moment", "named"), [
    (_at(16, 0), "tomorrow 00:00"),           # midnight right after today
    (_at(15, 23, 45), "23:45"),               # the last slot of today
    (_at(21, 17), "Mon 17:00"),               # six days ahead: the weekday
    (_at(22, 17), "Tue 22 Dec 17:00"),        # a week ahead: the weekday alone would be today's
    (_at(14, 17), "Mon 17:00"),               # an old plan's moment, read later
])
def test_days_further_away(moment: datetime, named: str) -> None:
    assert render_reason(f"by {time_marker(moment)}", _at(15, 14)) == f"by {named}"


def test_several_moments_in_one_reason() -> None:
    text = f"Instant charging from {time_marker(_at(16, 5))} to reach 80% by {time_marker(_at(16, 7))}."
    assert render_reason(text, _at(15, 20)) == "Instant charging from tomorrow 05:00 to reach 80% by tomorrow 07:00."


@pytest.mark.parametrize("text", [
    "Charging from grid at €0.35/kWh for use from tomorrow 17:00 (€0.63/kWh).",  # a plan saved before
    "", None,
])
def test_a_reason_without_markers_is_unchanged(text: str | None) -> None:
    assert render_reason(text, _at(15, 14)) == text
