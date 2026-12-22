"""Day classes in the learned consumption model (``core/learning/learned_model``) and
the household's day class (``core/ev/day_types.DayTypeResolver.household_class``)."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta

import pytest

from nornwatt.core.ev.day_types import (
    AWAY,
    CLASS_AWAY,
    CLASS_HOME,
    CLASS_REGULAR,
    DAY_OFF,
    HOME_OFFICE,
    HOUSEHOLD,
    JOURNEY,
    WORKING_AWAY,
    DayTypeResolver,
    Person,
    person_owner,
)
from nornwatt.core.learning.learned_model import (
    MIN_CLASS_DAYS,
    DaySample,
    LearnedModel,
    fit,
)
from nornwatt.core.regional import site_zone
from nornwatt.plugins.learned.forecast import LearnedConsumptionForecast

START = date(2026, 3, 2)  # a Monday
N_DAYS = 70


def _weekdays(n: int = N_DAYS) -> list[date]:
    return [d for d in (START + timedelta(days=i) for i in range(n)) if d.weekday() < 5]


def _home_days(count: int) -> set[date]:
    """*count* weekdays spread over the history."""
    days = _weekdays()
    step = len(days) // count
    return {days[i * step + 1] for i in range(count)}


def _sample(day: date, kwh: float, temp: float | None = None, *, evening: bool = False) -> DaySample:
    """A day of *kwh*; on an *evening* day half of it falls in 18–21 h."""
    if evening:
        hourly = [kwh * 500.0 / 20.0] * 24
        for h in (18, 19, 20, 21):
            hourly[h] = kwh * 500.0 / 4.0
    else:
        hourly = [kwh * 1000.0 / 24.0] * 24
    return DaySample(day=day, kwh=kwh, temp=temp, hourly_w=tuple(hourly))


def _appliance(home: set[date], effect: float = 2.0, seed: int = 1) -> list[DaySample]:
    """An appliance: 1.5 kWh a day, *effect* more on the *home* days."""
    rng = random.Random(seed)
    out = []
    for i in range(N_DAYS):
        day = START + timedelta(days=i)
        kwh = 1.5 + rng.uniform(-0.1, 0.1) + (effect if day in home else 0.0)
        out.append(_sample(day, kwh, evening=day in home and effect > 0))
    return out


def _labels(home: set[date]) -> dict[date, str]:
    return {START + timedelta(days=i): CLASS_HOME if START + timedelta(days=i) in home else CLASS_REGULAR
            for i in range(N_DAYS)}


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------


def test_clear_home_office_effect_learns_two_levels_and_forecasts_the_labelled_day():
    home = _home_days(10)
    model = fit(_appliance(home), day_classes=_labels(home))
    assert model is not None
    assert model.day_classes["used"] == [CLASS_HOME]
    assert model.class_offset_kwh[CLASS_HOME] == pytest.approx(2.0, abs=0.1)
    entry = model.day_classes["classes"][CLASS_HOME]
    assert entry["mae_with"] < entry["mae_without"]
    day = START + timedelta(days=N_DAYS + 1)  # a weekday after the history
    assert day.weekday() < 5
    assert model.daily_kwh(day, day_class=CLASS_HOME) == pytest.approx(3.5, abs=0.15)
    assert model.daily_kwh(day, day_class=CLASS_REGULAR) == pytest.approx(1.5, abs=0.1)
    assert model.daily_kwh(day) == model.daily_kwh(day, day_class=CLASS_REGULAR)
    # The home days' own hourly shape: the evening.
    assert entry["shape"] is True
    shape = model.shape(day, day_class=CLASS_HOME)
    assert shape[19] > 3 * shape[3]
    assert model.shape(day) == model.shape(day, day_class=CLASS_REGULAR)


def test_device_without_an_effect_keeps_its_model():
    home = _home_days(10)
    days = _appliance(home, effect=0.0)
    plain = fit(days)
    model = fit(days, day_classes=_labels(home))
    assert model.class_offset_kwh == {}
    assert model.day_classes["classes"][CLASS_HOME]["reason"] == "no_improvement"
    with_report = model.to_dict()
    assert with_report.pop("day_classes") is not None
    assert with_report == plain.to_dict()


def test_labels_recurring_with_the_period_of_the_folds_are_learned():
    # Regression: with folds of every fifth day, labels on every fifth day
    # all fell into one fold and were never trained on.
    home = {START + timedelta(days=i) for i in range(2, N_DAYS, 5)}
    model = fit(_appliance(home), day_classes=_labels(home))
    assert model.day_classes["used"] == [CLASS_HOME]


def test_minimum_number_of_labelled_days():
    for count, used in ((MIN_CLASS_DAYS - 1, False), (MIN_CLASS_DAYS, True), (MIN_CLASS_DAYS + 1, True)):
        home = _home_days(count)
        model = fit(_appliance(home), day_classes=_labels(home))
        entry = model.day_classes["classes"][CLASS_HOME]
        assert entry["days"] == count
        assert entry["used"] is used, count
        if not used:
            assert entry["reason"] == "too_few_days"
            assert entry["needed"] == MIN_CLASS_DAYS
            assert model.class_offset_kwh == {}


def test_temperature_mode_adds_the_class_on_top_of_the_curve():
    rng = random.Random(3)
    home = _home_days(12)
    days = []
    for i in range(N_DAYS):
        day = START + timedelta(days=i)
        temp = -5.0 + 25.0 * ((i * 7) % N_DAYS) / N_DAYS
        kwh = 3.0 + 2.0 * max(0.0, 15.0 - temp) + rng.uniform(-0.3, 0.3) + (4.0 if day in home else 0.0)
        days.append(_sample(day, kwh, temp))
    model = fit(days, day_classes=_labels(home))
    assert model.mode == "temperature"
    assert model.slope_kwh_per_k == pytest.approx(2.0, abs=0.15)
    assert model.class_offset_kwh[CLASS_HOME] == pytest.approx(4.0, abs=0.4)
    # The day after a home day is not corrected by the home day's offset.
    last = max(home)
    model.observe(last, 3.0 + 2.0 * 10.0 + 4.0, 5.0, CLASS_HOME)
    assert abs(model.last_residual) < 0.5


def test_without_day_classes_the_model_is_saved_as_before_and_old_files_load():
    days = _appliance(set())
    model = fit(days)
    data = model.to_dict()
    assert "class_offset_kwh" not in data and "day_classes" not in data
    loaded = LearnedModel.from_dict(data)
    assert loaded.class_offset_kwh == {} and loaded.day_classes is None
    assert loaded.daily_kwh(START, day_class=CLASS_HOME) == model.daily_kwh(START)


# ---------------------------------------------------------------------------
# The household's day class
# ---------------------------------------------------------------------------

MON, FRI, SAT = date(2026, 12, 14), date(2026, 12, 18), date(2026, 12, 19)


def _resolver(**entries: dict[date, str]) -> DayTypeResolver:
    people = [
        Person("ann", working_weekdays=frozenset({1, 2, 3, 4, 5}), country="DE", region="BY"),
        Person("ben", working_weekdays=frozenset({1, 2, 3, 4}), country="AT"),
    ]
    owners = {name: person_owner(name) if name != HOUSEHOLD else HOUSEHOLD for name in entries}
    return DayTypeResolver(people, {owners[k]: v for k, v in entries.items()})


def test_household_class_regular_and_weekend():
    r = _resolver()
    assert r.household_class(MON) == CLASS_REGULAR
    assert r.household_class(SAT) == CLASS_REGULAR  # nobody would work away


def test_household_class_home_from_one_person():
    assert _resolver(ann={MON: HOME_OFFICE}).household_class(MON) == CLASS_HOME
    assert _resolver(ben={MON: DAY_OFF}).household_class(MON) == CLASS_HOME


def test_household_class_public_holiday_of_only_one_person():
    # 8 December: a holiday in Austria, not in Bavaria.
    day = date(2026, 12, 8)
    r = _resolver()
    assert r.for_person("ann", day).type == WORKING_AWAY
    assert r.household_class(day) == CLASS_HOME


def test_household_class_part_timers_free_weekday():
    r = _resolver()
    # Ben does not work on Fridays while Ann works away: someone is home.
    assert r.household_class(FRI) == CLASS_HOME
    # Ann is away on a journey that Friday: nobody works away from home.
    assert _resolver(ann={FRI: JOURNEY}).household_class(FRI) == CLASS_REGULAR


def test_household_class_away_wins():
    assert _resolver(household={MON: AWAY}).household_class(MON) == CLASS_AWAY
    assert _resolver(ann={MON: AWAY}, ben={MON: JOURNEY}).household_class(MON) == CLASS_AWAY
    # Only one person away, the other home office: someone is home.
    assert _resolver(ann={MON: AWAY}, ben={MON: HOME_OFFICE}).household_class(MON) == CLASS_HOME
    assert _resolver(household={MON: AWAY}, ann={MON: HOME_OFFICE}).household_class(MON) == CLASS_AWAY


def test_household_class_function_without_people_or_entries():
    assert DayTypeResolver().household_class_function() is None
    only_entries = DayTypeResolver([], {HOUSEHOLD: {MON: DAY_OFF}})
    fn = only_entries.household_class_function()
    assert fn(MON) == CLASS_HOME and fn(FRI) == CLASS_REGULAR


# ---------------------------------------------------------------------------
# The learned forecast
# ---------------------------------------------------------------------------

NOW = datetime.combine(START + timedelta(days=N_DAYS), datetime.min.time(), site_zone()).astimezone(
    UTC) + timedelta(hours=10)


def _source(days: list[DaySample]):
    hours = {}
    for d in days:
        for h in range(24):
            ts = datetime(d.day.year, d.day.month, d.day.day, h, tzinfo=site_zone()).astimezone(UTC)
            hours[ts] = d.hourly_w[h]

    async def source(start, end):
        return {ts: w for ts, w in hours.items() if start <= ts < end}

    return source


def _forecast(days: list[DaySample]) -> LearnedConsumptionForecast:
    return LearnedConsumptionForecast("appliance_forecast", None, history_source=_source(days),
                                      clock=lambda: NOW, cycle_correction=False)


async def test_forecast_without_day_types_is_unchanged():
    home = _home_days(10)
    days = _appliance(home)
    plain = _forecast(days)
    labelled = _forecast(days)
    labelled.day_class_of = lambda d: CLASS_REGULAR
    a = await plain.get_forecast(timedelta(hours=48))
    b = await labelled.get_forecast(timedelta(hours=48))
    assert [p.value for p in a] == [p.value for p in b]
    diag = await plain.diagnostics(timedelta(hours=48))
    assert diag["day_types"]["configured"] is False
    assert "day_class" not in diag["forecast"]["days"][0]
    assert "class_offset_kwh" not in diag["model"]


async def test_forecast_uses_the_day_class_and_names_it():
    home = _home_days(10)
    labels = _labels(home)
    today = NOW.astimezone(site_zone()).date()
    tomorrow = today + timedelta(days=1)
    labels[tomorrow] = CLASS_HOME
    provider = _forecast(_appliance(home))
    provider.day_class_of = lambda d: labels.get(d, CLASS_REGULAR)
    diag = await provider.diagnostics(timedelta(hours=48))
    view = diag["day_types"]
    assert view["configured"] and view["evaluated"] and view["used"] == [CLASS_HOME]
    days = {d["date"]: d for d in diag["forecast"]["days"]}
    assert days[tomorrow.isoformat()]["day_class"] == CLASS_HOME
    assert days[tomorrow.isoformat()]["kwh"] > 3.0
    assert days[today.isoformat()]["day_class"] == CLASS_REGULAR
    assert days[today.isoformat()]["kwh"] < 2.0
    assert any(r.get("day_class") == CLASS_HOME for r in diag["days"])

    # A day type entered later: refit at the next chance.
    provider.invalidate()
    fitted = provider.model.fitted_at
    labels.clear()
    await provider.get_forecast(timedelta(hours=24))
    await provider._refit_task
    assert provider.model.fitted_at == fitted  # same clock …
    assert provider.model.class_offset_kwh == {}  # … but refitted without labels

