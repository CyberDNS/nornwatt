"""Whether a saved figure has a measurement behind it: none (no figure, not
0), still measuring (the profile's first day) or measured
(core/savings/reporting.measurement, saved_figures, level_figures)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.savings import (
    MEASURED,
    MEASURING,
    MEASURING_FOR,
    NOT_MEASURED,
    measurement,
    saved_figures,
    window_start,
)
from nornwatt.core.savings.profiles import Site, level_figures

NOW = datetime(2026, 11, 16, 12, 0).astimezone().astimezone(UTC)   # local noon
TODAY = window_start(1, NOW)
STEP = timedelta(minutes=15)


def _row(start: datetime, components: dict[str, float], held: dict | None = None,
         detail: dict | None = None) -> dict:
    saving = sum(components.values())
    return {"slot_start": start, "saving": saving, "uncontrolled_cost": 1.0 + saving,
            "real_cost": 1.0, "components": components, "held": held, "detail": detail or {}}


def _today(rows: list[dict], ids=("batteries",)) -> dict:
    (fig,) = saved_figures(rows, NOW, list(ids), 15, windows=(1,))
    return fig


def test_a_window_without_a_measured_slot_has_no_figure() -> None:
    fig = _today([])
    assert fig["state"] == NOT_MEASURED and fig["since"] is None
    assert fig["saved"] is None and fig["by_group"] == {"batteries": None}
    # Slots of the profile only before the window (a gap since): still none.
    old = [_row(TODAY - timedelta(days=3), {"batteries": 0.5})]
    fig = _today(old)
    assert fig["state"] == NOT_MEASURED and fig["saved"] is None
    assert fig["since"] == old[0]["slot_start"].isoformat()


@pytest.mark.parametrize("saving", [0.0, 0.1, 0.11, -0.11])
def test_measured_slots_give_their_figure_however_small(saving: float) -> None:
    """Exactly 0 and around the even margin (0.10) are measured results; how
    they read ("about even" or the amount) is the UI's wording."""
    first = NOW - MEASURING_FOR - timedelta(days=1)
    rows = [_row(first, {"batteries": 1.0}),
            _row(TODAY, {"batteries": saving / 2}), _row(TODAY + STEP, {"batteries": saving / 2})]
    fig = _today(rows)
    assert fig["state"] == MEASURED
    assert fig["saved"] == pytest.approx(saving) and fig["by_group"]["batteries"] == pytest.approx(saving)


def test_the_first_slot_after_a_profile_start_is_measuring() -> None:
    first = TODAY + timedelta(hours=2)
    fig = _today([_row(first, {"batteries": 0.0})])
    assert fig["state"] == MEASURING and fig["since"] == first.isoformat()
    assert fig["saved"] == 0.0


@pytest.mark.parametrize(("age", "state"), [
    (MEASURING_FOR - timedelta(seconds=1), MEASURING),
    (MEASURING_FOR, MEASURED),
])
def test_measuring_ends_after_one_whole_day(age: timedelta, state: str) -> None:
    rows = [_row(NOW - age, {"batteries": 0.0}), _row(NOW - STEP, {"batteries": 0.0})]
    assert measurement(rows, window_start(7, NOW), NOW)["state"] == state


def test_a_group_without_records_has_no_figure_where_others_have() -> None:
    first = NOW - timedelta(days=3)
    rows = [_row(first, {"batteries": 0.2}),
            # The car charged once, days ago: measured, nothing since (0).
            _row(first + STEP, {"batteries": 0.0}, detail={"evs": {"cp": {"real_kwh": 1.0}}}),
            # The cooler is part of every slot, but booked nothing.
            _row(TODAY, {"batteries": 0.3}, detail={"devices": {"cooler": {"real_kwh": 0.0}}}),
            # A car's held energy names its charger as its group.
            _row(TODAY + STEP, {"batteries": 0.0},
                 held={"ev2": {"kind": "car", "kwh": 2.0, "open_eur": 0.4, "group": "cp2"}})]
    fig = _today(rows, ids=("batteries", "cp", "cooler", "cp2", "heater"))
    assert fig["state"] == MEASURED and fig["saved"] == pytest.approx(0.3)
    assert fig["group_states"] == {"batteries": MEASURED, "cp": MEASURED, "cooler": MEASURED,
                                   "cp2": MEASURED, "heater": NOT_MEASURED}
    assert fig["by_group"] == {"batteries": pytest.approx(0.3), "cp": 0.0, "cooler": 0.0,
                               "cp2": 0.0, "heater": None}
    # Only that group asked for: no figure either.
    (one,) = saved_figures(rows, NOW, ["heater"], 15, {"heater"}, windows=(1,))
    assert one["state"] == NOT_MEASURED and one["saved"] is None


def test_levels_say_whether_they_are_measured() -> None:
    site = Site(pv="pv", batteries=["bat"])
    keys = ["without_pv_and_battery", "pv_only", "pv_battery"]
    start = window_start(7, NOW)
    nothing = level_figures(site, {k: [] for k in keys}, dict.fromkeys(keys), start, now=NOW)
    assert nothing["state"] == NOT_MEASURED and nothing["total"]["final"] is None
    first = NOW - timedelta(hours=3)
    rows = {k: [_row(first, {}), _row(first + STEP, {})] for k in keys}
    young = level_figures(site, rows, dict.fromkeys(keys, first), start, now=NOW)
    assert young["state"] == MEASURING and young["total"]["final"] == 0.0
    later = NOW + MEASURING_FOR
    grown = level_figures(site, rows, dict.fromkeys(keys, first), start, now=later)
    assert grown["state"] == MEASURED
