"""Browser test: the household's day classes in the learned consumption
forecasts, on the Learning page (which models use day types) and on a
device page (the Day types section and the class of each forecast day).

The models are the real ones (``LearnedConsumptionForecast`` on a faked
history with neutral example data): one with a clear effect on the days
someone is home, one without an effect, one on an installation without day
types.  ``DAY_TYPES_SCREENSHOTS=<dir>`` saves a screenshot of each view.

Needs the built frontend and Playwright with Chromium (see test_savings_ranges).
"""

from __future__ import annotations

import asyncio
import os
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from test_savings_ranges import page  # noqa: F401
from test_time_sections import server  # noqa: F401

from nornwatt.core.ev.day_types import CLASS_HOME, CLASS_REGULAR
from nornwatt.core.regional import site_zone
from nornwatt.plugins.learned.forecast import LearnedConsumptionForecast

NOW = datetime.now(site_zone()).replace(minute=0, second=0, microsecond=0)
TODAY = NOW.date()
SHOTS = os.environ.get("DAY_TYPES_SCREENSHOTS")
N_DAYS = 70
# Every fifth weekday of the history, and tomorrow, someone is home all day.
HOME = {TODAY - timedelta(days=i) for i in range(1, N_DAYS) if i % 5 == 2
        and (TODAY - timedelta(days=i)).weekday() < 5} | {TODAY + timedelta(days=1)}


def _class(day: date) -> str:
    return CLASS_HOME if day in HOME else CLASS_REGULAR


def _source(effect_kwh: float):
    hours: dict[datetime, float] = {}
    for i in range(N_DAYS, 0, -1):
        day = TODAY - timedelta(days=i)
        kwh = 1.0 + 0.05 * (i % 3) + (effect_kwh if day in HOME else 0.0)
        for h in range(24):
            ts = datetime(day.year, day.month, day.day, h, tzinfo=site_zone()).astimezone(UTC)
            hours[ts] = kwh * 1000.0 / 24.0

    async def source(start: datetime, end: datetime) -> dict[datetime, float]:
        return {ts: w for ts, w in hours.items() if start <= ts < end}

    return source


def _learned(device_id: str, label: str, effect_kwh: float, typed: bool) -> dict:
    provider = LearnedConsumptionForecast(f"{device_id}_forecast", None, history_source=_source(effect_kwh),
                                          clock=lambda: NOW.astimezone(UTC), cycle_correction=False)
    if typed:
        provider.day_class_of = _class

    async def build() -> dict:
        await provider.get_forecast(timedelta(hours=1))
        return await provider.diagnostics(timedelta(hours=48))

    item = asyncio.run(build())
    return {**item, "kind": "consumption", "device_id": device_id, "label": label}


@pytest.fixture(scope="module")
def learned() -> list[dict]:
    return [
        _learned("hp", "Appliance A", 2.0, typed=True),
        _learned("app_b", "Appliance B", 0.0, typed=True),
        _learned("app_c", "Appliance C", 0.0, typed=False),
    ]


def _route(page, items: list[dict]) -> None:  # noqa: F811
    def answer(route) -> None:
        url = route.request.url
        mine = [i for i in items if f"device_id={i['device_id']}" in url]
        route.fulfill(json=mine if "device_id=" in url else items)

    page.route("**/api/learned*", answer)


def _shot(page, name: str, target=None) -> None:  # noqa: F811
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        (target or page).screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def test_the_learning_page_marks_the_models_that_use_day_types(server, page, learned) -> None:  # noqa: F811
    expect = sync_api.expect
    assert learned[0]["day_types"]["used"] == [CLASS_HOME]
    assert learned[1]["day_types"]["used"] == []
    _route(page, learned)
    page.goto(f"{server}/#/learning")
    page.get_by_test_id("learned-models").locator("summary").click()
    badges = page.get_by_test_id("day-types-badge")
    expect(badges).to_have_count(1)
    expect(badges.first).to_have_attribute("title", "Uses day types: Someone home all day")
    _shot(page, "learning-list", page.get_by_test_id("learned-models"))
    assert page.errors == []


def test_the_device_page_shows_the_day_types_and_the_class_of_each_forecast_day(
        server, page, learned) -> None:  # noqa: F811
    expect = sync_api.expect
    _route(page, learned)
    page.goto(f"{server}/#/devices/hp")
    # What was learned is behind Details of its panel (and stays open below).
    page.locator("#learned").get_by_test_id("details-toggle").first.click(timeout=20_000)
    section = page.get_by_test_id("day-types")
    section.scroll_into_view_if_needed()
    # The data adds 2 kWh on home days; the fit finds about that (1.9x or 2.xx by the date).
    expect(section).to_contain_text(re.compile(r"Uses day types: Someone home all day \(\+(1\.9\d|2\.\d\d) kWh/day\)"))
    expect(section).to_contain_text("Too few days: 0 of 8")
    _shot(page, "device-day-types", section)
    tags = page.get_by_test_id("forecast-day-class")
    expect(tags.filter(has_text="Someone home all day")).to_have_count(1)
    expect(tags.filter(has_text="Regular day").first).to_be_visible()
    _shot(page, "device-forecast-days", tags.first.locator("xpath=ancestor::div[contains(@class,'subpanel')][1]"))

    # A model without an effect says why it does not use day types; one
    # without day types says they are not configured.
    # (Shown on the page of the one device the mocked house has.)
    for item, text, name in ((learned[1], "they do not improve", "device-no-improvement"),
                             (learned[2], "not configured", "device-not-configured")):
        page.unroute("**/api/learned*")
        _route(page, [{**item, "device_id": "hp"}])
        page.goto(f"{server}/#/devices/hp")
        page.reload()
        section = page.get_by_test_id("day-types")
        expect(section).to_contain_text(text)
        section.scroll_into_view_if_needed()
        _shot(page, name, section)
    expect(page.get_by_test_id("forecast-day-class")).to_have_count(0)
    assert page.errors == []
