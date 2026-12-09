"""Tests for the shared ENTSO-E history of a bidding zone (``plugins/entsoe/history.py``)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import numpy as np
import pytest

from nornwatt.core.plugin_registry import BuildContext
from nornwatt.plugins import registry
from nornwatt.plugins.entsoe.api import fetch_actual_solar, parse_quantities
from nornwatt.plugins.entsoe.history import MarketSeries, ZoneMarketHistory
from nornwatt.plugins.entsoe.tariff import EntsoeTariff
from nornwatt.plugins.learned_price.data import ZoneHistory
from nornwatt.plugins.learned_price.forecast import LearnedPriceForecast

QUARTER = timedelta(minutes=15)
EIC = "10Y1001A1001A82H"


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


def price(t: datetime) -> float:
    return 50.0 + t.hour + t.minute / 100.0


def solar(t: datetime) -> float:
    return max(0.0, 1000.0 * (1 - abs(t.hour - 12) / 6))


def _period(start: datetime, end: datetime, values: dict[int, float], tag: str) -> str:
    points = "".join(f"<Point><position>{i}</position><{tag}>{v:.3f}</{tag}></Point>"
                     for i, v in sorted(values.items()))
    return (f"<Period><timeInterval><start>{start:%Y-%m-%dT%H:%MZ}</start>"
            f"<end>{end:%Y-%m-%dT%H:%MZ}</end></timeInterval>"
            f"<resolution>PT15M</resolution>{points}</Period>")


class _Entsoe:
    """A fake ENTSO-E: prices until *published_until*, forecasts for any span,
    measured solar until *measured_until*, sent compressed (curve type A03)."""

    def __init__(self, published_until: datetime, measured_until: datetime) -> None:
        self.published_until = published_until
        self.measured_until = measured_until
        self.requests: list[tuple[str, datetime, datetime]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        q = {k: v[0] for k, v in parse_qs(urlparse(str(request.url)).query).items()}
        start = datetime.strptime(q["periodStart"], "%Y%m%d%H%M").replace(tzinfo=UTC)
        end = datetime.strptime(q["periodEnd"], "%Y%m%d%H%M").replace(tzinfo=UTC)
        self.requests.append((q["documentType"], start, end))
        for _ in range(3):
            await asyncio.sleep(0)               # let a concurrent caller in
        return httpx.Response(200, text=self._doc(q["documentType"], start, end))

    def _doc(self, kind: str, start: datetime, end: datetime) -> str:
        def ts(until: datetime) -> list[datetime]:
            return [start + i * QUARTER for i in range(max(0, int((min(end, until) - start) / QUARTER)))]

        if kind == "A44":
            times = ts(self.published_until)
            if not times:
                return ('<Acknowledgement_MarketDocument xmlns="urn:x"><Reason><code>999</code>'
                        '</Reason></Acknowledgement_MarketDocument>')
            values = {i + 1: price(t) for i, t in enumerate(times)}
            return ('<Publication_MarketDocument xmlns="urn:x"><TimeSeries>'
                    f"{_period(start, times[-1] + QUARTER, values, 'price.amount')}"
                    "</TimeSeries></Publication_MarketDocument>")
        if kind == "A65":
            series = [("", {i + 1: 50000.0 for i in range(len(ts(end)))})]
        elif kind == "A69":
            times = ts(end)
            series = [("B19", {i + 1: 1000.0 for i in range(len(times))}),
                      ("B16", {i + 1: solar(t) for i, t in enumerate(times) if solar(t) > 0})]
        else:                                    # A75: repeated values left out
            times = ts(self.measured_until)
            values: dict[int, float] = {}
            for i, t in enumerate(times):
                if not values or values[max(values)] != 0.9 * solar(t):
                    values[i + 1] = 0.9 * solar(t)
            series = [("B16", values)] if times else []
            end = times[-1] + QUARTER if times else end
        body = "".join(
            "<TimeSeries>" + (f"<MktPSRType><psrType>{psr}</psrType></MktPSRType>" if psr else "")
            + _period(start, end, values, "quantity") + "</TimeSeries>"
            for psr, values in series if values)
        return f'<GL_MarketDocument xmlns="urn:x">{body}</GL_MarketDocument>'

    def kinds(self) -> list[str]:
        return [k for k, _, _ in self.requests]


NOW = _utc("2026-06-10T14:00")


def _history(tmp_path: Path, fake: _Entsoe) -> ZoneMarketHistory:
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return ZoneMarketHistory("tok", EIC, "DE-LU", data_dir=tmp_path, http=http)


def _fake() -> _Entsoe:
    return _Entsoe(_utc("2026-06-10T22:00"), NOW - timedelta(hours=1))


# ---------------------------------------------------------------------------
# Fetching


async def test_first_start_fetches_the_span_then_only_what_is_new(tmp_path: Path) -> None:
    fake = _fake()
    hist = _history(tmp_path, fake)
    hist.require("a", past_days=70, ahead_days=4,
                 series=("price", "early", "load", "wind", "solar"))
    await hist.update(NOW)
    start = _utc("2026-04-01T00:00")                       # 70 days back, at midnight
    assert hist.start == start
    assert [r for r in fake.requests if r[0] == "A44"] == [
        ("A44", start, start + timedelta(days=30)),
        ("A44", start + timedelta(days=30), start + timedelta(days=60)),
        ("A44", start + timedelta(days=60), NOW + timedelta(days=4))]
    assert max(e for k, _, e in fake.requests if k == "A65") == NOW + timedelta(days=2)
    assert "A75" not in fake.kinds()                       # nobody needs the measured solar
    p = hist.window("price", NOW, NOW + 2 * QUARTER)
    assert list(p) == [price(NOW), price(NOW + QUARTER)]
    assert hist.last("price") == _utc("2026-06-10T21:45")
    night = hist.window("solar", _utc("2026-06-10T02:00"), _utc("2026-06-10T02:15"))
    assert list(night) == [0.0]                            # left out at night: zero where wind is

    fake.requests.clear()
    fake.published_until += timedelta(days=1)
    later = NOW + timedelta(days=1)
    await hist.update(later)
    # One request per kind, from two days before the last value on.
    assert sorted(fake.kinds()) == ["A44", "A65", "A69"]
    a44 = next(r for r in fake.requests if r[0] == "A44")
    assert a44[1:] == (_utc("2026-06-08T21:45"), later + timedelta(days=4))
    assert hist.last("price") == _utc("2026-06-11T21:45")


async def test_only_limits_the_series_fetched(tmp_path: Path) -> None:
    fake = _fake()
    hist = _history(tmp_path, fake)
    hist.require("a", 10, 2, ("price", "load"))
    await hist.update(NOW, only=("price", "early"))
    assert set(fake.kinds()) == {"A44"}
    await hist.update(NOW, only=("solar_actual",))         # nobody needs it: nothing
    assert set(fake.kinds()) == {"A44"}
    with pytest.raises(ValueError):
        hist.require("b", 10, 2, ("nonsense",))


async def test_needs_merge_a_longer_past_is_fetched_backwards_and_old_data_dropped(
    tmp_path: Path,
) -> None:
    fake = _fake()
    hist = _history(tmp_path, fake)
    hist.require("tariff", 31, 2, ("price", "solar", "solar_actual"))
    await hist.update(NOW)
    assert hist.start == _utc("2026-05-10T00:00")
    assert set(fake.kinds()) == {"A44", "A69", "A75"}     # the tariff's only

    fake.requests.clear()
    hist.require("forecast", 100, 4, ("price", "early", "load", "wind", "solar"))
    await hist.update(NOW)
    assert hist.start == _utc("2026-03-02T00:00")
    a44 = sorted(r[1:] for r in fake.requests if r[0] == "A44")
    # Backwards from what was there, then forward from the last value.
    assert a44[0][0] == _utc("2026-03-02T00:00") and a44[-1][1] == NOW + timedelta(days=4)
    assert (_utc("2026-04-10T00:00"), _utc("2026-05-10T00:00")) in a44
    assert not np.isnan(hist.window("price", hist.start, hist.start + QUARTER)).any()
    # The measured solar is still only the tariff's 31 days.
    a75 = [r for r in fake.requests if r[0] == "A75"]
    assert len(a75) == 1 and a75[0][1] >= _utc("2026-05-10T00:00")

    # Interrupted backfills resume: nothing is fetched again once it is there.
    fake.requests.clear()
    await hist.update(NOW)
    assert sorted(fake.kinds()) == ["A44", "A65", "A69", "A75"]

    # The longest need decides what is kept: its span plus 30 days.
    hist.require("forecast", 10, 4)
    await hist.update(NOW + timedelta(days=1))
    assert hist.start == _utc("2026-04-11T14:00")           # 31 + 30 days before


async def test_concurrent_updates_fetch_once(tmp_path: Path) -> None:
    fake = _fake()
    hist = _history(tmp_path, fake)
    hist.require("a", 20, 2, ("price", "load"))
    await asyncio.gather(hist.update(NOW), hist.update(NOW), hist.update(NOW, only=("price",)))
    assert sorted(fake.kinds()) == ["A44", "A65"]
    await hist.update(NOW)                                 # one after the other: fetches again
    assert len(fake.requests) == 4


async def test_saved_and_read_again(tmp_path: Path) -> None:
    fake = _fake()
    hist = _history(tmp_path, fake)
    hist.require("a", 31, 2, ("price", "solar_actual"))
    await hist.update(NOW)
    assert hist.path is not None and hist.path.parent == tmp_path / "entsoe"
    assert hist.path.name.startswith("DE-LU_") and "tok" not in hist.path.name

    again = _history(tmp_path, fake)
    assert again.start == hist.start
    t0, t1 = NOW - timedelta(days=3), NOW
    for name in ("price", "solar_actual"):
        assert np.array_equal(again.window(name, t0, t1),
                              hist.window(name, t0, t1).astype(np.float32).astype(float),
                              equal_nan=True)
    fake.requests.clear()
    again.require("a", 31, 2, ("price", "solar_actual"))
    await again.update(NOW)
    assert sorted(fake.kinds()) == ["A44", "A75"]          # only what is new

    # Another token is another file.
    other = ZoneMarketHistory("other", EIC, "DE-LU", data_dir=tmp_path)
    assert other.path != hist.path and other.start is None
    await other.close()


def test_market_series_grid() -> None:
    start = _utc("2026-06-01T00:00")
    s = MarketSeries(start + timedelta(minutes=20), ("a",))
    assert s.start == start
    s.resize(start + timedelta(hours=1, minutes=10))
    assert s.quarters == 8
    s.put("a", {start + QUARTER: 1.0, start + timedelta(days=3): 9.0})
    assert s.last("a") == start + QUARTER
    s.extend_back(start - timedelta(hours=1))
    assert s.quarters == 12 and s.last("a") == start + QUARTER
    w = s.window("a", start - timedelta(hours=2), start + timedelta(minutes=30))
    assert len(w) == 10 and w[9] == 1.0 and np.isnan(w[:9]).all()
    s.trim(start)
    assert s.start == start and s.quarters == 8


# ---------------------------------------------------------------------------
# Measured solar (A75)


def test_measured_solar_repeats_left_out_values() -> None:
    start = _utc("2026-12-07T06:00")
    doc = ('<GL_MarketDocument xmlns="urn:x"><TimeSeries><MktPSRType><psrType>B16</psrType>'
           "</MktPSRType>" + _period(start, start + 8 * QUARTER, {1: 0.0, 4: 10.0, 5: 20.0},
                                     "quantity") + "</TimeSeries></GL_MarketDocument>")
    filled = parse_quantities(doc, repeat_omitted=True)["B16"]
    assert [filled[start + i * QUARTER] for i in range(8)] == [0, 0, 0, 10, 20, 20, 20, 20]
    assert len(parse_quantities(doc)["B16"]) == 3              # forecasts: left out stays out


async def test_fetch_actual_solar_asks_for_a75_b16(tmp_path: Path) -> None:
    fake = _fake()
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    seen: list[str] = []
    http.event_hooks["request"] = [lambda r: _record(seen, r)]
    start = _utc("2026-06-09T00:00")
    values = await fetch_actual_solar(http, "tok", EIC, start, NOW)
    q = parse_qs(urlparse(seen[0]).query)
    assert q["documentType"] == ["A75"] and q["processType"] == ["A16"]
    assert q["psrType"] == ["B16"] and q["in_Domain"] == [EIC]
    assert values[_utc("2026-06-09T12:00")] == pytest.approx(900.0)
    assert values[_utc("2026-06-09T02:00")] == 0.0              # night: repeated
    assert max(values) == NOW - timedelta(hours=1, minutes=15)


async def _record(seen: list[str], request: httpx.Request) -> None:
    seen.append(str(request.url))


# ---------------------------------------------------------------------------
# Taking over the learned price forecast's history


def test_seeded_from_an_older_learned_price_file(tmp_path: Path) -> None:
    start = _utc("2026-05-01T00:00")
    old = ZoneHistory(start, 2, (1, 2))
    old.resize(start + timedelta(days=10))
    old.put("price", {start + i * QUARTER: float(i) for i in range(96 * 10)})
    old.put("wind", {start: 5.0})
    old.put_weather(1, start, np.ones((24, 2)))
    # The file as it was written before the series were shared.
    path = tmp_path / "learned_models" / "spot_price_history.npz"
    path.parent.mkdir()
    np.savez_compressed(
        path, meta=np.array(json.dumps({"start": start.isoformat(), "n_features": 2,
                                        "leads": [1, 2]})),
        **{n: a.astype(np.float32) for n, a in old.series.items()},
        **{f"weather_{n}": a.astype(np.float32) for n, a in old.weather.items()})

    hist = ZoneMarketHistory("tok", EIC, "DE-LU", data_dir=tmp_path)
    assert hist.seed_from(path)
    assert hist.start == start and hist.last("price") == start + (96 * 10 - 1) * QUARTER
    assert np.isnan(hist.window("solar_actual", start, start + QUARTER)).all()
    assert hist.path is not None and hist.path.exists()
    assert not hist.seed_from(path)                        # only once

    # The old file still loads, weather and series.
    loaded = ZoneHistory.load(path, 2, (1, 2))
    assert loaded is not None and loaded.series["price"][5] == 5.0 and loaded.weather[1][0, 0] == 1.0


async def test_a_learned_forecast_takes_over_its_old_history(tmp_path: Path) -> None:
    """After the update the first start reads the old file and downloads no history again."""
    fake = _fake()
    first = _history(tmp_path / "a", fake)
    old = LearnedPriceForecast("spot_price", zone="DE-LU", market=first, spec=None,
                               history_days=40, max_lead=2, data_dir=tmp_path / "lm",
                               clock=lambda: NOW)
    await old.refresh()
    # Write the forecast's file as the version before the shared history did.
    hist = old._history
    assert hist is not None
    np.savez_compressed(
        tmp_path / "lm" / "spot_price_history.npz",
        meta=np.array(json.dumps({"start": hist.start.isoformat(), "n_features": 1,
                                  "leads": [1, 2, 3]})),
        **{n: a.astype(np.float32) for n, a in hist.series.items()},
        **{f"weather_{n}": a.astype(np.float32) for n, a in hist.weather.items()})

    fake.requests.clear()
    market = _history(tmp_path / "b", fake)                # no shared file yet
    forecast = LearnedPriceForecast("spot_price", zone="DE-LU", market=market, spec=None,
                                    history_days=40, max_lead=2, data_dir=tmp_path / "lm",
                                    clock=lambda: NOW)
    curve = await forecast.spot_curve()
    assert curve is not None                               # at once, from the old file
    await forecast._task
    assert sorted(fake.kinds()) == ["A44", "A65", "A69"]   # only what is new
    assert market.start == hist.start


# ---------------------------------------------------------------------------
# One history for the learned forecast and the tariff


async def test_forecast_and_tariff_share_one_history_and_one_set_of_requests(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    fake = _Entsoe(now + timedelta(days=1), now - timedelta(hours=1))
    market = _history(tmp_path, fake)
    forecast = LearnedPriceForecast("spot_price", zone="DE-LU", market=market, spec=None,
                                    history_days=40, max_lead=2, data_dir=tmp_path,
                                    clock=lambda: now)
    tariff = EntsoeTariff("household", api=None, history=market)  # type: ignore[arg-type]
    start = now.replace(minute=0) - timedelta(days=2)
    _, (spot, sun) = await asyncio.gather(forecast.refresh(),
                                          tariff.market_history(start, start + timedelta(days=1)))
    kinds = fake.kinds()
    # Prices, load and wind/solar forecasts from 40 days back, the measured solar
    # from 31 days back: two requests of 30 days each, once.
    assert sorted(kinds) == ["A44", "A44", "A65", "A65", "A69", "A69", "A75", "A75"]
    assert spot[start] == pytest.approx(price(start) / 1000.0)
    noon = next(t for t in sorted(sun) if t.hour == 12 and t.minute == 0)
    assert sun[noon] == pytest.approx(0.9 * solar(noon))   # measured where there is
    assert await forecast.spot_curve() is not None


def test_registry_gives_the_forecast_and_the_tariff_the_same_history(tmp_path: Path) -> None:
    ctx = BuildContext(backends=None, data_dir=tmp_path)  # type: ignore[arg-type]
    forecast = registry.build_forecast(
        "spot", {"type": "learned_price", "zone": "DE-LU", "token": "shared"}, ctx)
    tariff = registry.build_tariff(
        "household", {"type": "entsoe", "zone": "de-lu", "token": "shared"}, ctx)
    other = registry.build_tariff(
        "other", {"type": "entsoe", "zone": "DE-LU", "token": "another"}, ctx)
    assert forecast._market is tariff._history
    assert other._history is not tariff._history
