"""Tests for the solar market value feed-in tariff (``plugins/entsoe/solar_value.py``)."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from nornwatt.core.models import TariffPoint
from nornwatt.core.plugin_registry import BuildContext
from nornwatt.core.tariff import TariffModel, feed_in_price_now, feed_in_schedule
from nornwatt.loader.config_validation import validate_sections
from nornwatt.plugins import registry
from nornwatt.plugins.entsoe.api import SpotPrices
from nornwatt.plugins.entsoe.history import STEP, MarketSeries, ZoneMarketHistory
from nornwatt.plugins.entsoe.solar_value import (
    LAST_30_DAYS,
    MONTH,
    SolarMarketValueTariff,
    pick_window,
    solar_weighted_price,
)
from nornwatt.plugins.entsoe.tariff import EntsoeTariff, FeedIn

BERLIN = ZoneInfo("Europe/Berlin")
EIC = "10Y1001A1001A82H"


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


class _FakeApi:
    def __init__(self, points: list[TariffPoint] | None = None) -> None:
        self.points = points

    async def prices(self) -> SpotPrices | None:
        return None if self.points is None else SpotPrices(points=self.points, end=None)


def _market(start: datetime, days: int) -> ZoneMarketHistory:
    """A history holding *days* of empty series from *start*, never fetching."""
    hist = ZoneMarketHistory("tok", EIC, "DE-LU")
    hist._loaded = True
    hist._data = MarketSeries(start, ("price", "early", "load", "wind", "solar", "solar_actual"))
    hist._data.resize(start + timedelta(days=days))

    async def _no_update(now, only=None):
        return None

    hist.update = _no_update  # type: ignore[method-assign]
    return hist


def _fill(hist: ZoneMarketHistory, start: datetime, end: datetime,
          price, solar, actual=None) -> None:
    """Put price (EUR/MWh), solar forecast and measured solar for each quarter hour."""
    t = start
    p, s, a = {}, {}, {}
    while t < end:
        p[t], s[t] = price(t), solar(t)
        if actual is not None:
            a[t] = actual(t)
        t += STEP
    assert hist._data is not None
    hist._data.put("price", p)
    hist._data.put("solar", s)
    if a:
        hist._data.put("solar_actual", a)


def _tariff(hist: ZoneMarketHistory, now: datetime, points=None, **kw) -> SolarMarketValueTariff:
    clock = {"now": now}
    spot = EntsoeTariff("feed_in", _FakeApi(points), feed_in=FeedIn(), history=hist)
    t = SolarMarketValueTariff("feed_in", spot, tz=BERLIN, clock=lambda: clock["now"], **kw)
    t._test_clock = clock  # type: ignore[attr-defined]
    return t


def _day_solar(t: datetime) -> float:
    return max(0.0, 1000.0 * (1 - abs(t.hour - 11) / 6))


# ---------------------------------------------------------------------------
# The formula and the window


def test_weighted_mean_of_a_hand_made_month() -> None:
    t0 = _utc("2026-06-01T10:00")
    spot = {t0: 0.10, t0 + STEP: 0.02, t0 + 2 * STEP: 0.50}
    solar = {t0: 100.0, t0 + STEP: 300.0, t0 + 2 * STEP: 0.0}   # night: no weight
    assert solar_weighted_price(spot, solar) == pytest.approx((0.10 * 100 + 0.02 * 300) / 400)
    assert solar_weighted_price(spot, {t0: 0.0}) is None
    assert solar_weighted_price({}, solar) is None


def test_window_is_the_month_from_seven_full_days_on() -> None:
    start, end, basis = pick_window(_utc("2026-06-08T10:00"), BERLIN)
    assert (start, end, basis) == (_utc("2026-05-31T22:00"), _utc("2026-06-08T10:00"), MONTH)
    start, _, basis = pick_window(_utc("2026-06-03T10:00"), BERLIN)
    assert (start, basis) == (_utc("2026-05-04T10:00"), LAST_30_DAYS)
    # 7 June evening local time: only 6 full days
    assert pick_window(_utc("2026-06-07T21:00"), BERLIN)[2] == LAST_30_DAYS
    # 7 June 22:30 UTC is already 8 June in Berlin
    assert pick_window(_utc("2026-06-07T22:30"), BERLIN)[2] == MONTH


def test_month_starts_at_local_midnight_also_across_a_dst_change() -> None:
    # April begins in summer time (UTC+2), March in winter time (UTC+1).
    assert pick_window(_utc("2026-04-10T12:00"), BERLIN)[0] == _utc("2026-03-31T22:00")
    assert pick_window(_utc("2026-03-10T12:00"), BERLIN)[0] == _utc("2026-02-28T23:00")


# ---------------------------------------------------------------------------
# The tariff on the zone's history


async def test_value_is_the_month_so_far_weighted_by_solar() -> None:
    now = _utc("2026-04-10T12:00")
    hist = _market(_utc("2026-03-01T00:00"), 45)
    month = _utc("2026-03-31T22:00")
    # March: 100 €/MWh, April: 40 €/MWh in the morning, 80 in the afternoon
    _fill(hist, _utc("2026-03-01T00:00"), month, lambda t: 100.0, _day_solar)
    _fill(hist, month, now, lambda t: 40.0 if t.hour < 11 else 80.0, _day_solar)
    tariff = _tariff(hist, now)
    assert isinstance(tariff, TariffModel)
    assert tariff.direction == "export"
    v = await tariff.value()
    assert v is not None and v.basis == MONTH and v.start == month

    times = [month + i * STEP for i in range(int((now - month) / STEP))]
    expected = (sum((40.0 if t.hour < 11 else 80.0) * _day_solar(t) for t in times)
                / sum(_day_solar(t) for t in times) / 1000.0)
    assert v.value_eur_per_kwh == pytest.approx(expected)
    assert 0.04 < expected < 0.08


async def test_measured_solar_wins_over_the_forecast() -> None:
    now = _utc("2026-06-10T12:00")
    hist = _market(_utc("2026-05-05T00:00"), 40)
    start = _utc("2026-05-31T22:00")
    # Forecast: morning only; measured: afternoon only.  Morning 0.02, afternoon 0.10.
    _fill(hist, start, now, lambda t: 20.0 if t.hour < 11 else 100.0,
          solar=lambda t: 1000.0 if t.hour < 11 else 0.0,
          actual=lambda t: 0.0 if t.hour < 11 else 1000.0)
    v = await _tariff(hist, now).value()
    assert v is not None and v.value_eur_per_kwh == pytest.approx(0.10)


async def test_early_in_the_month_the_last_30_days_count() -> None:
    now = _utc("2026-06-03T12:00")
    hist = _market(_utc("2026-05-01T00:00"), 40)
    _fill(hist, _utc("2026-05-01T00:00"), now,
          lambda t: 50.0 if t < _utc("2026-05-04T12:00") else 70.0, _day_solar)
    v = await _tariff(hist, now).value()
    assert v is not None and v.basis == LAST_30_DAYS
    assert v.start == _utc("2026-05-04T12:00")
    assert v.value_eur_per_kwh == pytest.approx(0.07)        # what is before is left out


async def test_a_month_without_solar_falls_back_to_the_last_30_days() -> None:
    now = _utc("2026-06-10T12:00")
    hist = _market(_utc("2026-05-01T00:00"), 45)
    month = _utc("2026-05-31T22:00")
    _fill(hist, _utc("2026-05-01T00:00"), month, lambda t: 60.0, _day_solar)
    _fill(hist, month, now, lambda t: 90.0, lambda t: 0.0)   # e.g. no solar data yet
    v = await _tariff(hist, now).value()
    assert v is not None and v.basis == LAST_30_DAYS
    assert v.value_eur_per_kwh == pytest.approx(0.06)


async def test_factor_offset_and_a_flat_schedule_over_the_horizon() -> None:
    now = _utc("2026-06-10T12:07")
    hist = _market(_utc("2026-05-05T00:00"), 40)
    _fill(hist, _utc("2026-05-05T00:00"), now, lambda t: 80.0, _day_solar)
    published = [TariffPoint(timestamp=_utc("2026-06-09T22:00") + i * STEP,
                             price_eur_per_kwh=-0.01 if i == 50 else 0.05) for i in range(96)]
    tariff = _tariff(hist, now, published, factor=0.9, offset_eur_per_kwh=-0.004)
    sched = await tariff.price_schedule(timedelta(hours=48))
    price = 0.08 * 0.9 - 0.004
    assert [p.price_eur_per_kwh for p in sched] == pytest.approx([price] * len(sched))
    assert [p.timestamp for p in sched[:96]] == [p.timestamp for p in published]
    tail = sched[96:]
    assert tail[0].timestamp == _utc("2026-06-10T22:00")
    assert all(b.timestamp - a.timestamp == timedelta(hours=1) for a, b in itertools.pairwise(tail))
    assert sched[-1].timestamp >= now + timedelta(hours=47)
    assert await tariff.price_at(_utc("2026-06-10T00:30")) == pytest.approx(price)


async def test_no_payment_in_published_slots_with_negative_spot() -> None:
    now = _utc("2026-06-10T12:00")
    hist = _market(_utc("2026-05-05T00:00"), 40)
    _fill(hist, _utc("2026-05-05T00:00"), now, lambda t: 80.0, _day_solar)
    published = [TariffPoint(timestamp=_utc("2026-06-09T22:00") + i * STEP,
                             price_eur_per_kwh=-0.01 if 50 <= i < 54 else 0.05)
                 for i in range(96)]
    tariff = _tariff(hist, now, published, no_payment_at_negative_prices=True)
    sched = await tariff.price_schedule(timedelta(hours=36))
    zero = [p.timestamp for p in sched if p.price_eur_per_kwh == 0.0]
    assert zero == [published[i].timestamp for i in range(50, 54)]
    assert all(p.price_eur_per_kwh == pytest.approx(0.08) for p in sched[96:])   # beyond: flat
    assert await tariff.price_at(published[51].timestamp + timedelta(minutes=5)) == 0.0
    assert await tariff.price_at(published[60].timestamp) == pytest.approx(0.08)
    # Without the switch the same slots pay the value
    plain = _tariff(hist, now, published)
    assert min(p.price_eur_per_kwh for p in await plain.price_schedule(timedelta(hours=36))) \
        == pytest.approx(0.08)


async def test_the_last_value_is_kept_when_an_update_fails() -> None:
    now = _utc("2026-06-10T12:00")
    hist = _market(_utc("2026-05-05T00:00"), 40)
    _fill(hist, _utc("2026-05-05T00:00"), now, lambda t: 80.0, _day_solar)
    tariff = _tariff(hist, now)
    first = await tariff.value()
    assert first is not None

    async def _broken(start, end):
        raise RuntimeError("down")

    tariff._spot.market_history = _broken  # type: ignore[method-assign]
    tariff._test_clock["now"] = now + timedelta(minutes=10)      # type: ignore[attr-defined]
    assert await tariff.value() is first                           # not due yet
    tariff._test_clock["now"] = now + timedelta(hours=1)          # type: ignore[attr-defined]
    assert await tariff.value() is first                           # failed: kept
    assert (await tariff.price_schedule(timedelta(hours=2)))[0].price_eur_per_kwh \
        == pytest.approx(0.08)


async def test_without_any_data_the_feed_in_pays_nothing() -> None:
    now = _utc("2026-06-10T12:00")
    tariff = _tariff(_market(_utc("2026-05-05T00:00"), 40), now)
    sched = await tariff.price_schedule(timedelta(hours=3))
    assert sched and {p.price_eur_per_kwh for p in sched} == {0.0}
    assert tariff.value_info() is None


async def test_feed_in_price_now_is_the_value() -> None:
    now = datetime.now(UTC)
    start = now - timedelta(days=40)
    hist = _market(start, 42)
    hist._data.arrays["price"][:] = 75.0                           # type: ignore[union-attr]
    hist._data.arrays["solar"][:] = 500.0                          # type: ignore[union-attr]
    tariffs = {"feed_in": _tariff(hist, now)}
    assert await feed_in_price_now(tariffs, "feed_in") == pytest.approx(0.075)
    assert (await feed_in_schedule(tariffs, "feed_in", timedelta(hours=5)))[0] \
        .price_eur_per_kwh == pytest.approx(0.075)
    info = tariffs["feed_in"].value_info()
    assert info is not None and info["basis"] in (MONTH, LAST_30_DAYS)


# ---------------------------------------------------------------------------
# Config


def test_shares_api_and_history_with_an_entsoe_tariff_of_the_zone(tmp_path: Path) -> None:
    ctx = BuildContext(backends=None, data_dir=tmp_path)  # type: ignore[arg-type]
    household = registry.build_tariff(
        "household", {"type": "entsoe", "zone": "DE-LU", "token": "shared"}, ctx)
    feed_in = registry.build_tariff(
        "feed_in", {"type": "solar_market_value", "direction": "export", "zone": "de-lu",
                    "token": "shared", "factor": 0.95, "no_payment_at_negative_prices": True},
        ctx)
    assert isinstance(feed_in, SolarMarketValueTariff)
    assert feed_in._spot._history is household._history
    assert feed_in._spot._api is household._api
    assert (feed_in._factor, feed_in._no_negative) == (0.95, True)


def test_only_a_feed_in_tariff() -> None:
    errors = validate_sections({"tariffs": {
        "a": {"type": "solar_market_value", "zone": "DE-LU", "token": "t"},
        "b": {"type": "solar_market_value", "direction": "export", "zone": "DE-LU", "token": "t",
              "offset_eur_per_kwh": -0.004, "no_payment_at_negative_prices": True},
        "c": {"type": "solar_market_value", "direction": "export", "zone": "XX", "token": "t"},
    }})
    text = "\n".join(errors)
    assert ("tariffs: a: type 'solar_market_value' cannot be a purchase tariff "
            "(only a feed-in tariff)") in text
    assert "tariffs: b" not in text
    assert "tariffs: c: zone" in text

