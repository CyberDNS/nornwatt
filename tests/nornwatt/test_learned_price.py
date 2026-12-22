"""Tests for the learned spot price forecast (#205): the model, the ENTSO-E
and Open-Meteo data, the ``learned_price`` plugin and the server's estimates."""

from __future__ import annotations

import asyncio
import math
import shutil
from datetime import UTC, date, datetime, timedelta
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import pytest

from nornwatt.core.learning.price_model import (
    SLOTS,
    PowerModel,
    PriceModel,
    day_features,
    easter,
    fit_tariff_mapping,
    weekly_mean,
    wind_power_share,
)
from nornwatt.core.models import ForecastQuantity, TariffPoint
from nornwatt.core.plugin_registry import BuildContext
from nornwatt.core.price_history import TariffPriceHistory, weekly_mean_estimates
from nornwatt.core.regional import site_zone
from nornwatt.plugins import registry
from nornwatt.plugins.entsoe.api import parse_a44, parse_a44_sequences, parse_quantities
from nornwatt.plugins.entsoe.history import ZoneMarketHistory
from nornwatt.plugins.entsoe.history import per_quarter as _per_quarter
from nornwatt.plugins.learned_price.data import DayIndex, ZoneHistory
from nornwatt.plugins.learned_price.forecast import (
    LearnedPriceForecast,
    SpotCurve,
    SpotEstimate,
)
from nornwatt.plugins.learned_price.weather import ZoneWeather
from nornwatt.plugins.learned_price.zones import ZONE_SPECS, german_holidays
from nornwatt.server import Application
from nornwatt.server.plan_inputs import _extend_tariff_schedule_with_spot_forecast

BERLIN = ZoneInfo("Europe/Berlin")
QUARTER = timedelta(minutes=15)
SPEC = ZONE_SPECS["DE-LU"]
N_WIND, N_SOLAR = len(SPEC.wind_points), len(SPEC.solar_points)


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


# ---------------------------------------------------------------------------
# A synthetic zone: weather → load, wind, solar → price


def wind_speed(ts: datetime) -> float:
    """m/s, a slow wave of a few days."""
    return 7.5 + 3.5 * math.sin(ts.timestamp() / 86400.0 / 2.3)


def irradiance(ts: datetime) -> float:
    hour = ts.hour + ts.minute / 60.0
    clouds = 0.6 + 0.4 * math.sin(ts.timestamp() / 86400.0 / 3.1)
    return max(0.0, math.sin((hour - 5.0) / 14.0 * math.pi)) * 700.0 * clouds


def _power_at(ts: datetime) -> tuple[float, float, float]:
    """(load, wind, solar) in MW."""
    local = ts.astimezone(BERLIN)
    off = local.weekday() == 6 or local.date() in german_holidays(local.year)
    load = 52000.0 + 8000.0 * math.sin((local.hour - 6) / 24.0 * 2 * math.pi)
    load -= 9000.0 if off else 5000.0 if local.weekday() == 5 else 0.0
    return load, 45000.0 * float(wind_power_share(np.array(wind_speed(ts)))), 55.0 * irradiance(ts)


# The quarter hours the tests ask for, computed at once (one by one they cost seconds).
_TABLE_START = datetime(2025, 9, 1, tzinfo=UTC)
_TABLE_END = datetime(2026, 7, 15, tzinfo=UTC)


@cache
def _power_table() -> np.ndarray:
    """``[quarter hours from _TABLE_START, (load, wind, solar)]``, as ``_power_at``."""
    n = int((_TABLE_END - _TABLE_START) / QUARTER)
    seconds = _TABLE_START.timestamp() + 900.0 * np.arange(n)
    utc = [_TABLE_START + i * QUARTER for i in range(0, n, 4)]           # whole hours
    local = [t.astimezone(BERLIN) for t in utc]
    holidays = {y: german_holidays(y) for y in {t.year for t in local}}
    hour = np.repeat([t.hour for t in local], 4)
    weekday = np.repeat([t.weekday() for t in local], 4)
    off = (weekday == 6) | np.repeat([t.date() in holidays[t.year] for t in local], 4)
    load = 52000.0 + 8000.0 * np.sin((hour - 6) / 24.0 * 2 * np.pi)
    load -= np.where(off, 9000.0, np.where(weekday == 5, 5000.0, 0.0))
    wind = 45000.0 * wind_power_share(7.5 + 3.5 * np.sin(seconds / 86400.0 / 2.3))
    utc_hour = (seconds % 86400.0) / 3600.0
    clouds = 0.6 + 0.4 * np.sin(seconds / 86400.0 / 3.1)
    solar = 55.0 * np.maximum(0.0, np.sin((utc_hour - 5.0) / 14.0 * np.pi)) * 700.0 * clouds
    return np.column_stack([load, wind, solar])


def power(ts: datetime) -> tuple[float, float, float]:
    """(load, wind, solar) in MW."""
    if ts.tzinfo is UTC and _TABLE_START <= ts < _TABLE_END and ts.second == 0 \
            and ts.minute % 15 == 0:
        load, wind, solar = _power_table()[int((ts - _TABLE_START) / QUARTER)]
        return float(load), float(wind), float(solar)
    return _power_at(ts)


def spot(ts: datetime) -> float:
    """EUR/MWh: a level of 100 and a merit order that bends upwards."""
    load, wind, solar = power(ts)
    residual = (load - wind - solar) / 1000.0
    return 100.0 * (0.3 + residual / 50.0 + max(residual - 45.0, 0.0) / 20.0)


# ---------------------------------------------------------------------------
# Model


def _matrices(days: int) -> dict[str, np.ndarray]:
    start = datetime(2026, 1, 1, tzinfo=BERLIN).astimezone(UTC)
    ts = [[start + (d * SLOTS + q) * QUARTER for q in range(SLOTS)] for d in range(days)]
    weather = np.array([[[*[float(wind_power_share(np.array(wind_speed(t))))] * N_WIND,
                          *[irradiance(t)] * N_SOLAR, 10.0] for t in row] for row in ts])
    load, wind, solar = (np.array([[power(t)[i] for t in row] for row in ts]) for i in range(3))
    dates = [date(2026, 1, 1) + timedelta(days=d) for d in range(days)]
    return {"weather": weather, "load": load, "wind": wind, "solar": solar,
            "price": np.array([[spot(t) for t in row] for row in ts]),
            "feats": day_features(dates, SPEC.is_holiday, dates[0])}


class TestModel:
    def test_easter_and_holidays(self) -> None:
        assert easter(2026) == date(2026, 4, 5)
        assert easter(2027) == date(2027, 3, 28)
        holidays = german_holidays(2026)
        assert {date(2026, 4, 3), date(2026, 4, 6), date(2026, 5, 14), date(2026, 5, 25),
                date(2026, 10, 3), date(2026, 12, 26)} <= holidays
        assert len(holidays) == 9

    def test_a_holiday_counts_as_a_sunday(self) -> None:
        feats = day_features([date(2026, 5, 1), date(2026, 5, 2), date(2026, 5, 3)],
                             SPEC.is_holiday, date(2026, 1, 1))
        assert feats[:, 0].tolist() == [0.0, 1.0, 0.0]      # Saturday
        assert feats[:, 1].tolist() == [1.0, 0.0, 1.0]      # Sunday or holiday

    def test_power_model_learns_load_wind_and_solar_from_the_weather(self) -> None:
        m = _matrices(120)
        model = PowerModel.fit(m["weather"][:90], m["feats"][:90], m["load"][:90], m["wind"][:90],
                               m["solar"][:90], n_wind=N_WIND, n_solar=N_SOLAR)
        assert model is not None
        pred = PowerModel.from_dict(model.to_dict()).predict(m["weather"][90:], m["feats"][90:])
        real = m["load"][90:] - m["wind"][90:] - m["solar"][90:]
        assert np.abs(pred["residual"] - real).mean() < 1500.0          # MW, of ~30 000

    def test_price_model_beats_the_weekly_mean_and_survives_a_roundtrip(self) -> None:
        m = _matrices(150)
        residual = m["load"] - m["wind"] - m["solar"]
        model = PriceModel.fit(m["price"][:120], residual[:120], {1: residual[:120], 2: residual[:120]})
        assert model is not None and set(model.leads) == {1, 2}
        model = PriceModel.from_dict(model.to_dict())
        errors, naive = [], []
        for target in range(125, 150):
            last = target - 2
            est = model.predict(2, m["price"][last - 27 : last + 1], residual[last - 6 : last + 1],
                                residual[target])
            assert est is not None
            assert (est.low <= est.price).all() and (est.price <= est.high).all()
            errors.append(np.abs(est.price - m["price"][target]).mean())
            naive.append(np.abs(weekly_mean(m["price"][: last + 1]) - m["price"][target]).mean())
        assert np.mean(errors) < 0.4 * np.mean(naive)
        assert np.mean(errors) < 6.0                                     # EUR/MWh, of ~100

    def test_price_model_follows_the_price_level(self) -> None:
        """Twice the prices of the last weeks: twice the estimate."""
        m = _matrices(150)
        residual = m["load"] - m["wind"] - m["solar"]
        model = PriceModel.fit(m["price"][:120], residual[:120], {1: residual[:120]})
        assert model is not None
        args = (residual[113:120], residual[120])
        low = model.predict(1, m["price"][92:120], *args)
        high = model.predict(1, 2.0 * m["price"][92:120], *args)
        assert low is not None and high is not None
        assert high.price == pytest.approx(2.0 * low.price)

    def test_no_estimate_without_weather_a_model_for_the_lead_or_a_week_of_prices(self) -> None:
        m = _matrices(100)
        residual = m["load"] - m["wind"] - m["solar"]
        model = PriceModel.fit(m["price"], residual, {1: residual})
        assert model is not None
        assert model.predict(2, m["price"][60:90], residual[83:90], residual[91]) is None
        assert model.predict(1, m["price"][60:90], residual[83:90], np.full(SLOTS, np.nan)) is None
        assert model.predict(1, m["price"][87:90], residual[83:90], residual[90]) is None
        assert PriceModel.fit(m["price"][:40], residual[:40], {1: residual[:40]}) is None

    def test_weekly_mean_needs_four_days(self) -> None:
        price = np.arange(7 * SLOTS, dtype=float).reshape(7, SLOTS)
        assert weekly_mean(price) == pytest.approx(price.mean(axis=0))
        price[:4, 0] = np.nan
        assert weekly_mean(price) is None


class TestTariffMapping:
    def _pairs(self, price_of, days: int = 1) -> list[tuple[int, float, float]]:
        return [(i % SLOTS * 900, s, price_of(i % SLOTS, s))
                for i, s in enumerate(0.05 + 0.1 * math.sin(i / 7.0) for i in range(days * SLOTS))]

    def test_spot_plus_fees_and_vat_is_exact(self) -> None:
        mapping = fit_tariff_mapping(self._pairs(lambda q, s: (s + 0.29) * 1.19))
        assert mapping is not None
        assert mapping.factor == pytest.approx(1.19) and mapping.offset == pytest.approx(0.3451)
        assert mapping.apply(0.5, 0) == pytest.approx((0.5 + 0.29) * 1.19)

    def test_fees_by_time_of_day_are_kept(self) -> None:
        """An evening grid fee on top of 1.19 × spot, seen on two days."""
        def tariff(q: int, s: float) -> float:
            return 1.19 * s + (0.05 if 68 <= q < 80 else 0.0)
        mapping = fit_tariff_mapping(self._pairs(tariff, days=2))
        assert mapping is not None and mapping.factor == pytest.approx(1.19)
        assert mapping.apply(0.2, 70 * 900) == pytest.approx(tariff(70, 0.2))
        assert mapping.apply(0.2, 10 * 900) == pytest.approx(tariff(10, 0.2))
        # One day cannot tell the fee from the spot price: a plain line, or nothing.
        one_day = fit_tariff_mapping(self._pairs(tariff))
        assert one_day is None or not one_day.offset_by_tod

    def test_a_tariff_that_does_not_follow_the_spot_price(self) -> None:
        assert fit_tariff_mapping(self._pairs(lambda q, s: 0.30)) is None                # flat
        assert fit_tariff_mapping(self._pairs(lambda q, s: 0.3 + 0.1 * math.cos(q))) is None
        assert fit_tariff_mapping(self._pairs(lambda q, s: s + 0.3)[:10]) is None         # too few


# ---------------------------------------------------------------------------
# ENTSO-E documents


def _period(start: datetime, values: list[float], tag: str) -> str:
    end = start + len(values) * QUARTER
    points = "".join(f"<Point><position>{i + 1}</position><{tag}>{v:.3f}</{tag}></Point>"
                     for i, v in enumerate(values))
    return (f"<Period><timeInterval><start>{start:%Y-%m-%dT%H:%MZ}</start>"
            f"<end>{end:%Y-%m-%dT%H:%MZ}</end></timeInterval>"
            f"<resolution>PT15M</resolution>{points}</Period>")


def _price_doc(*series: tuple[int, datetime, list[float]]) -> str:
    body = "".join(
        "<TimeSeries><classificationSequence_AttributeInstanceComponent.position>"
        f"{seq}</classificationSequence_AttributeInstanceComponent.position>"
        f"{_period(start, values, 'price.amount')}</TimeSeries>" for seq, start, values in series)
    return f'<Publication_MarketDocument xmlns="urn:x">{body}</Publication_MarketDocument>'


def _quantity_doc(*series: tuple[str, datetime, list[float]]) -> str:
    body = "".join(
        "<TimeSeries>" + (f"<MktPSRType><psrType>{psr}</psrType></MktPSRType>" if psr else "")
        + f"{_period(start, values, 'quantity')}</TimeSeries>" for psr, start, values in series)
    return f'<GL_MarketDocument xmlns="urn:x">{body}</GL_MarketDocument>'


def test_price_series_are_kept_apart_by_sequence() -> None:
    """Sequence 2 is another auction: it is there for days that have no day-ahead price yet."""
    day1, day2 = _utc("2026-12-04T23:00"), _utc("2026-12-05T23:00")
    doc = _price_doc((2, day1, [274.0] * 4), (1, day1, [272.0] * 4), (2, day2, [250.0] * 4))
    by_seq = parse_a44_sequences(doc)
    assert [p.price_eur_per_kwh for p in by_seq[1]] == pytest.approx([0.272] * 4)
    assert [p.timestamp for p in by_seq[2]] == [day1 + i * QUARTER for i in range(4)] + [
        day2 + i * QUARTER for i in range(4)]
    # The tariff reads the lowest sequence of the answer: the second day has no price yet.
    assert [p.timestamp for p in parse_a44(doc)] == [day1 + i * QUARTER for i in range(4)]
    assert len(parse_a44(doc, sequence=2)) == 8 and parse_a44(doc, sequence=3) == []


def test_quantities_by_production_type() -> None:
    start = _utc("2026-06-01T00:00")
    series = parse_quantities(_quantity_doc(("B16", start + 20 * QUARTER, [5.0, 6.0]),
                                            ("B19", start, [100.0, 110.0])))
    assert series["B19"] == {start: 100.0, start + QUARTER: 110.0}
    assert series["B16"] == {start + 20 * QUARTER: 5.0, start + 21 * QUARTER: 6.0}
    ack = ('<Acknowledgement_MarketDocument xmlns="urn:x"><Reason><code>999</code>'
           "<text>No matching data found</text></Reason></Acknowledgement_MarketDocument>")
    assert parse_quantities(ack) == {}


# ---------------------------------------------------------------------------
# History


def test_day_index_handles_clock_changes() -> None:
    start = _utc("2026-03-27T00:00")
    index = DayIndex(start, 5 * 24, BERLIN)
    values = np.arange(5 * 96, dtype=float)
    matrix = index.matrix(values)
    spring = index.days.index(date(2026, 3, 29))            # 23 hours: 02:00 is skipped
    assert len(index.slots(spring)) == 92
    assert not np.isnan(matrix[spring]).any()               # the gap is interpolated
    assert not np.isnan(matrix[spring - 1]).any()
    assert np.isnan(matrix[0]).sum() == 0 and np.isnan(matrix[-1]).any()   # the last day is partial
    ts, tod = index.slots(spring)[8]
    assert ts.astimezone(BERLIN).hour == 3 and tod == 12


def test_history_roundtrip_and_reference_weather(tmp_path: Path) -> None:
    start = _utc("2026-06-01T00:00")
    hist = ZoneHistory(start, 2, (1, 2))
    hist.resize(start + timedelta(hours=47))
    hist.put("price", {start + QUARTER: 80.0, start + timedelta(days=5): 1.0})   # outside: ignored
    hist.put_weather(1, start, np.ones((24, 2)))
    hist.put_weather(2, start, np.ones((12, 2)))
    fetched = start + timedelta(hours=21)
    hist.put_weather(None, start + timedelta(hours=20), np.full((10, 2), 3.0), at=fetched)
    assert hist.live_at == fetched
    assert hist.last("price") == start + QUARTER and hist.last("load") is None
    assert hist.last_weather() == start + timedelta(hours=11)
    ref = hist.reference_weather()
    assert ref[19, 0] == 1.0 and ref[20, 0] == 3.0 and ref[29, 0] == 3.0 and np.isnan(ref[30, 0])

    hist.save(tmp_path / "h.npz")
    loaded = ZoneHistory.load(tmp_path / "h.npz", 2, (1, 2))
    assert loaded is not None and loaded.start == start and loaded.hours == hist.hours
    # The current forecast is saved with the time it was fetched.
    assert loaded.live_at == fetched and loaded.live[20, 0] == 3.0 and np.isnan(loaded.live[30, 0])
    # Only the weather is saved here; the series are the shared market history's.
    assert np.isnan(loaded.series["price"]).all() and len(loaded.series["price"]) == hist.hours * 4
    assert loaded.weather[1][0, 0] == 1.0
    assert ZoneHistory.load(tmp_path / "h.npz", 3, (1, 2)) is None          # other inputs
    loaded.trim(start + timedelta(hours=24))
    assert loaded.start == start + timedelta(hours=24) and loaded.hours == hist.hours - 24

    # A file from before the current forecast was saved: none, the rest is read.
    hist.live_at = None
    hist.save(tmp_path / "old.npz")
    old = ZoneHistory.load(tmp_path / "old.npz", 2, (1, 2))
    assert old is not None and old.live_at is None and np.isnan(old.live).all()
    assert old.weather[1][0, 0] == 1.0


# ---------------------------------------------------------------------------
# The plugin against fake services


class _Services:
    """ENTSO-E and Open-Meteo for the synthetic zone; prices end at *published_until*."""

    def __init__(self, published_until: datetime, early_until: datetime | None = None) -> None:
        self.published_until = published_until
        self.early_until = early_until               # an earlier auction: 5 % above the result
        self.requests: list[str] = []
        self.fail = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = urlparse(str(request.url))
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.requests.append(q.get("documentType") or url.netloc)
        if self.fail:
            return httpx.Response(503, text="down")
        if "documentType" in q:
            return httpx.Response(200, text=self._entsoe(q))
        return httpx.Response(200, json=self._weather(q))

    def _entsoe(self, q: dict[str, str]) -> str:
        start = datetime.strptime(q["periodStart"], "%Y%m%d%H%M").replace(tzinfo=UTC)
        end = datetime.strptime(q["periodEnd"], "%Y%m%d%H%M").replace(tzinfo=UTC)
        if q["documentType"] == "A44":
            series = [(1, start, [spot(start + i * QUARTER) for i in range(
                max(0, int((min(end, self.published_until) - start) / QUARTER)))])]
            if self.early_until is not None:
                series.insert(0, (2, start, [1.05 * spot(start + i * QUARTER) for i in range(
                    max(0, int((min(end, self.early_until) - start) / QUARTER)))]))
            return _price_doc(*[s for s in series if s[2]])
        ts = [start + i * QUARTER for i in range(max(0, int((end - start) / QUARTER)))]
        if q["documentType"] == "A65":
            return _quantity_doc(("", start, [power(t)[0] for t in ts]))
        return _quantity_doc(("B19", start, [power(t)[1] for t in ts]),
                             ("B16", start, [power(t)[2] for t in ts]))

    def _weather(self, q: dict[str, str]) -> list[dict]:
        if "start_date" in q:
            first = datetime.fromisoformat(q["start_date"]).replace(tzinfo=UTC)
            last = datetime.fromisoformat(q["end_date"]).replace(tzinfo=UTC) + timedelta(days=1)
        else:
            today = NOW.replace(hour=0, minute=0)
            first = today - timedelta(days=int(q["past_days"]))
            last = today + timedelta(days=int(q["forecast_days"]))
        hours = [first + timedelta(hours=i) for i in range(int((last - first) / timedelta(hours=1)))]
        hourly: dict[str, list] = {"time": [h.strftime("%Y-%m-%dT%H:%M") for h in hours]}
        for name in q["hourly"].split(","):
            value = (wind_speed if name.startswith("wind") else irradiance
                     if name.startswith("shortwave") else lambda _t: 10.0)
            hourly[name] = [value(h) for h in hours]
        return [{"hourly": hourly} for _ in q["latitude"].split(",")]


NOW = _utc("2026-06-10T14:00")
PUBLISHED_UNTIL = _utc("2026-06-11T22:00")          # tomorrow's prices are out
HISTORY_DAYS = 55                                    # with MIN_DAYS: a model, and fast
MIN_DAYS = 20


def _market(tmp_path: Path, http: httpx.AsyncClient, zone: str = "DE-LU",
            eic: str = "10Y1001A1001A82H") -> ZoneMarketHistory:
    return ZoneMarketHistory("tok", eic, zone, data_dir=tmp_path, http=http)


def _forecast(tmp_path: Path, services: _Services, **kwargs) -> LearnedPriceForecast:
    http = httpx.AsyncClient(transport=httpx.MockTransport(services))
    return LearnedPriceForecast(
        "spot_price", zone="DE-LU", market=_market(tmp_path, http), spec=SPEC,
        weather=ZoneWeather(SPEC, http=http, pause_s=0), history_days=HISTORY_DAYS, max_lead=2, min_days=MIN_DAYS,
        data_dir=tmp_path, clock=lambda: NOW, **kwargs,
    )


@pytest.fixture(scope="session")
def _saved_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """What a fitted forecast saved at NOW (history, model, weather): made once."""
    path = tmp_path_factory.mktemp("saved_forecast")
    asyncio.run(_forecast(path, _Services(PUBLISHED_UNTIL)).refresh())
    return path


@pytest.fixture
def saved(_saved_dir: Path, tmp_path: Path) -> Path:
    """A data directory as a fitted forecast left it at NOW, before a restart."""
    shutil.copytree(_saved_dir, tmp_path, dirs_exist_ok=True)
    return tmp_path


class TestLearnedPriceForecast:
    async def test_learns_and_estimates_the_days_after_the_published_ones(self, tmp_path: Path) -> None:
        forecast = _forecast(tmp_path, _Services(PUBLISHED_UNTIL))
        assert forecast.quantity is ForecastQuantity.SPOT_PRICE
        await forecast.refresh()
        assert forecast.model is not None and set(forecast.model.leads) == {1, 2}
        curve = await forecast.spot_curve()
        assert curve is not None and curve.source == "model"
        assert curve.last_published_day == date(2026, 6, 11)
        assert len(curve.estimates) == 2 * 96
        assert curve.estimates[0].timestamp == PUBLISHED_UNTIL and curve.estimates[0].lead == 1
        assert curve.estimates[-1].lead == 2
        assert curve.published[PUBLISHED_UNTIL - QUARTER] == pytest.approx(
            spot(PUBLISHED_UNTIL - QUARTER) / 1000.0, abs=1e-5)
        errors = [abs(e.price * 1000.0 - spot(e.timestamp)) for e in curve.estimates]
        assert sum(errors) / len(errors) < 8.0                        # EUR/MWh, of ~100
        assert all(e.low <= e.price <= e.high for e in curve.estimates)

        points = await forecast.get_forecast(timedelta(hours=48))
        assert points[0].timestamp == PUBLISHED_UNTIL
        assert points[-1].timestamp <= NOW + timedelta(hours=48)

    async def test_an_earlier_auction_is_the_estimate_for_the_days_it_covers(self, tmp_path: Path) -> None:
        """On a Friday the earlier auction has Saturday to Monday; the result only Saturday."""
        services = _Services(PUBLISHED_UNTIL, early_until=PUBLISHED_UNTIL + timedelta(days=1))
        forecast = _forecast(tmp_path, services)
        await forecast.refresh()
        curve = await forecast.spot_curve()
        assert curve is not None and curve.source == "model"
        first, second = curve.estimates[:96], curve.estimates[96:]
        assert {e.source for e in first} == {"auction"} and {e.source for e in second} == {"model"}
        assert first[10].price * 1000.0 == pytest.approx(1.05 * spot(first[10].timestamp), abs=0.01)
        # Its band: where it was against the result on the days that have both (always 5 % above).
        assert first[10].high == pytest.approx(first[10].price / 1.05, rel=0.02)
        # Never a published price.
        assert PUBLISHED_UNTIL not in curve.published
        assert curve.last_published_day == date(2026, 6, 11)

    async def test_only_what_is_new_is_fetched_again(self, tmp_path: Path) -> None:
        services = _Services(PUBLISHED_UNTIL)
        forecast = _forecast(tmp_path, services)
        await forecast.refresh()
        first = len(services.requests)
        await forecast.refresh()
        # prices, load, wind and solar, past weather forecasts, the current forecast
        assert len(services.requests) - first == 5

    async def test_after_a_restart_the_saved_forecast_serves_while_the_sources_fail(
        self, saved: Path,
    ) -> None:
        down = _Services(PUBLISHED_UNTIL)
        down.fail = True
        forecast = _forecast(saved, down)
        curve = await forecast.spot_curve()
        # The saved weather forecast: the model estimates at once.
        assert curve is not None and curve.source == "model" and len(curve.estimates) == 2 * 96
        assert {e.source for e in curve.estimates} == {"model"} and curve.weather_at == NOW
        assert forecast.model is not None and forecast.estimate_problem() is None
        await forecast._task                                        # the refresh fails …
        assert forecast.last_error is not None and forecast.refresh_attempts == 1
        again = await forecast.spot_curve()                         # … and nothing is lost
        assert again is not None and again.source == "model"
        assert forecast._next_refresh == NOW + timedelta(minutes=10)

        # Once the sources answer, the next refresh renews it and clears the error.
        down.fail = False
        await forecast._guarded_refresh()
        assert forecast.last_error is None
        renewed = await forecast.spot_curve()
        assert renewed is not None and renewed.source == "model" and renewed is not again

    async def test_the_weather_is_fetched_when_entsoe_fails(self, saved: Path) -> None:
        tmp_path = saved
        services = _Services(PUBLISHED_UNTIL)
        http = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r: httpx.Response(599, text="Unable to access service within time limit")
            if "documentType" in str(r.url) else services(r)))
        clock = [NOW + timedelta(hours=1)]
        forecast = LearnedPriceForecast(
            "spot_price", zone="DE-LU", market=_market(tmp_path, http), spec=SPEC,
            weather=ZoneWeather(SPEC, http=http, pause_s=0), history_days=HISTORY_DAYS, max_lead=2,
            min_days=MIN_DAYS, data_dir=tmp_path, clock=lambda: clock[0])
        await forecast._guarded_refresh()
        assert forecast._last_error_source == "entsoe" and forecast._history is not None
        assert forecast._history.live_at == clock[0]                # the weather is renewed
        assert forecast.estimate_problem() is None
        diag = await forecast.diagnostics(detail=False)
        assert diag["last_error_source"] == "entsoe"

    @pytest.mark.parametrize(("age", "source"), [
        (timedelta(hours=48) - timedelta(minutes=1), "model"),
        (timedelta(hours=48), "model"),
        (timedelta(hours=48) + timedelta(minutes=1), "weekly_mean"),
    ])
    async def test_a_saved_weather_forecast_is_used_for_48_hours(
        self, saved: Path, age: timedelta, source: str,
    ) -> None:
        tmp_path = saved
        down = _Services(PUBLISHED_UNTIL)
        down.fail = True
        http = httpx.AsyncClient(transport=httpx.MockTransport(down))
        forecast = LearnedPriceForecast(
            "spot_price", zone="DE-LU", market=_market(tmp_path, http), spec=SPEC,
            weather=ZoneWeather(SPEC, http=http, pause_s=0), history_days=HISTORY_DAYS, max_lead=2,
            min_days=MIN_DAYS, data_dir=tmp_path, clock=lambda: NOW + age)
        forecast._ensure_loaded(NOW + age)
        curve = forecast._curve
        assert curve is not None and curve.source == source
        problem = forecast.estimate_problem()
        assert (problem is None) == (source == "model")
        if source != "model":
            assert problem is not None and "too old" in problem

    async def test_a_failed_update_keeps_the_model_estimates(self, saved: Path) -> None:
        """The weather forecast is gone and the update fails: the estimates made before stay."""
        tmp_path = saved
        clock = [NOW]
        services = _Services(PUBLISHED_UNTIL)
        http = httpx.AsyncClient(transport=httpx.MockTransport(services))
        forecast = LearnedPriceForecast(
            "spot_price", zone="DE-LU", market=_market(tmp_path, http), spec=SPEC,
            weather=ZoneWeather(SPEC, http=http, pause_s=0), history_days=HISTORY_DAYS, max_lead=2,
            min_days=MIN_DAYS, data_dir=tmp_path, clock=lambda: clock[0])
        forecast._ensure_loaded(NOW)
        before = forecast._curve
        assert before is not None and before.source == "model"
        forecast._history.live[:] = np.nan                         # nothing to estimate from
        services.fail = True
        clock[0] = NOW + timedelta(hours=1)
        await forecast._guarded_refresh()
        assert forecast._curve is before and forecast.last_error is not None

    async def test_a_zone_without_weather_points_uses_the_weekly_mean(self, tmp_path: Path) -> None:
        services = _Services(PUBLISHED_UNTIL)
        http = httpx.AsyncClient(transport=httpx.MockTransport(services))
        forecast = LearnedPriceForecast(
            "spot_price", zone="NL", market=_market(tmp_path, http, "NL", "10YNL----------L"), spec=None,
            history_days=30, max_lead=2, data_dir=tmp_path, clock=lambda: NOW)
        await forecast.refresh()
        curve = await forecast.spot_curve()
        assert curve is not None and curve.source == "weekly_mean"
        assert (await forecast.diagnostics(detail=False))["status"] == "weekly_mean"
        assert curve.estimates[0].low is None and forecast.model is None
        assert set(services.requests) == {"A44", "A65", "A69"}

    async def test_a_request_refused_for_the_limit_per_minute_is_made_again(self, tmp_path: Path) -> None:
        services = _Services(PUBLISHED_UNTIL)
        refused: list[str] = []
        waits: list[float] = []

        def limited(request: httpx.Request) -> httpx.Response:
            if "previous-runs" in str(request.url) and len(refused) < 2:
                refused.append(str(request.url))
                return httpx.Response(429, json={"error": True, "reason": "Minutely API request "
                                                 "limit exceeded. Please try again in one minute."})
            return services(request)

        async def sleep(seconds: float) -> None:
            waits.append(seconds)

        http = httpx.AsyncClient(transport=httpx.MockTransport(limited))
        forecast = LearnedPriceForecast(
            "spot_price", zone="DE-LU", market=_market(tmp_path, http), spec=SPEC,
            weather=ZoneWeather(SPEC, http=http, pause_s=6, sleep=sleep), history_days=HISTORY_DAYS,
            max_lead=2, min_days=MIN_DAYS, data_dir=tmp_path, clock=lambda: NOW)
        await forecast.refresh()
        assert forecast.model is not None and forecast.last_error is None
        assert waits.count(65.0) == 2                       # waited a minute, twice
        # … and spaced the large requests out: a pause after each of the past forecasts.
        runs = services.requests.count("previous-runs-api.open-meteo.com")
        assert runs >= 2 and waits.count(6) == runs

    async def test_nothing_until_the_first_prices_are_in(self, tmp_path: Path) -> None:
        forecast = _forecast(tmp_path, _Services(PUBLISHED_UNTIL))
        assert await forecast.spot_curve() is None          # the refresh runs in the background
        assert await forecast.get_forecast(timedelta(hours=48)) == []
        assert (await forecast.diagnostics(detail=False))["status"] == "no_data"
        await forecast._task
        assert await forecast.spot_curve() is not None

    async def test_until_the_model_is_fitted_the_status_is_learning(self, tmp_path: Path) -> None:
        """With the earlier auction as the estimate, but too little history for a model."""
        services = _Services(PUBLISHED_UNTIL, early_until=PUBLISHED_UNTIL + timedelta(days=1))
        http = httpx.AsyncClient(transport=httpx.MockTransport(services))
        forecast = LearnedPriceForecast(
            "spot_price", zone="DE-LU", market=_market(tmp_path, http), spec=SPEC,
            weather=ZoneWeather(SPEC, http=http, pause_s=0), history_days=30, max_lead=2,
            min_days=60, data_dir=tmp_path, clock=lambda: NOW)
        await forecast.refresh()
        diag = await forecast.diagnostics()
        assert forecast.model is None and diag["status"] == "learning"
        assert diag["forecast"]["estimates"][0]["source"] == "auction"


class TestAccuracy:
    async def test_estimates_are_scored_once_their_day_is_published(self, saved: Path) -> None:
        tmp_path = saved                                    # fitted and estimated at NOW
        services = _Services(PUBLISHED_UNTIL)
        clock = [NOW]
        http = httpx.AsyncClient(transport=httpx.MockTransport(services))
        forecast = LearnedPriceForecast(
            "spot_price", zone="DE-LU", market=_market(tmp_path, http), spec=SPEC,
            weather=ZoneWeather(SPEC, http=http, pause_s=0), history_days=HISTORY_DAYS, max_lead=2, min_days=MIN_DAYS,
            data_dir=tmp_path, clock=lambda: clock[0])
        diag = await forecast.diagnostics()
        assert diag["kind"] == "price" and diag["status"] == "fitted" and diag["accuracy"] == []
        assert [lead["lead"] for lead in diag["model"]["leads"]] == [1, 2]
        assert len(diag["forecast"]["estimates"]) == 2 * 96
        assert diag["forecast"]["estimates"][0]["low"] < diag["forecast"]["estimates"][0]["price"]

        # The next afternoon: 12 June is published and scored as "one day after".
        clock[0] = NOW + timedelta(days=1)
        services.published_until = PUBLISHED_UNTIL + timedelta(days=1)
        await forecast.refresh()
        diag = await forecast.diagnostics()
        assert [(a["lead"], a["days"], a["model_days"]) for a in diag["accuracy"]] == [(1, 1, 1)]
        score = diag["accuracy"][0]
        assert score["mae"] < 8.0 and score["repeat_mae"] is not None
        assert score["mean_price"] == pytest.approx(
            sum(spot(PUBLISHED_UNTIL + i * QUARTER) for i in range(96)) / 96, abs=0.01)
        assert diag["days"][0]["date"] == "2026-06-12"
        assert len(diag["recent"][0]["real"]) == 96 and set(diag["recent"][0]["leads"]) == {"1"}
        # The first estimate of a day and lead is the one that counts.
        first = forecast._issued["2026-06-13"]["1"]["at"]
        await forecast.refresh()
        assert forecast._issued["2026-06-13"]["1"]["at"] == first

        # Scores survive a restart.
        again = _forecast(tmp_path, services)
        summary = await again.diagnostics(detail=False)
        assert summary["accuracy"] == diag["accuracy"] and "forecast" not in summary

    async def test_refit_fits_now(self, tmp_path: Path) -> None:
        forecast = _forecast(tmp_path, _Services(PUBLISHED_UNTIL))
        model = await forecast.refit()
        assert model is not None and model.fitted_at == NOW.isoformat()


def test_hourly_prices_fill_their_hour() -> None:
    """Before 2025-10-01 the prices were hourly: such days must count as complete days."""
    start = _utc("2025-06-01T00:00")
    hourly = {start + timedelta(hours=h): float(h) for h in range(3)}
    hourly[start + timedelta(hours=6)] = 6.0                       # after a gap
    out = _per_quarter(hourly)
    assert [out[start + i * QUARTER] for i in range(12)] == [0.0] * 4 + [1.0] * 4 + [2.0] * 4
    assert start + timedelta(hours=3) not in out                   # the gap stays a gap
    assert out[start + timedelta(hours=6, minutes=45)] == 6.0
    quarters = {start + i * QUARTER: float(i) for i in range(8)}
    assert _per_quarter(quarters) == quarters
    assert _per_quarter({}) == {}


def test_registry_builds_learned_price(tmp_path: Path) -> None:
    ctx = BuildContext(backends=None, data_dir=tmp_path)  # type: ignore[arg-type]
    built = registry.build_forecast("spot", {"type": "learned_price", "zone": "de-lu",
                                             "token": "tok"}, ctx)
    assert isinstance(built, LearnedPriceForecast) and built.zone == "DE-LU"
    assert registry.build_forecast("spot", {"type": "learned_price", "zone": "DE-LU"}, ctx) is None
    assert registry.build_forecast("spot", {"type": "learned_price", "zone": "XX",
                                            "token": "tok"}, ctx) is None


# ---------------------------------------------------------------------------
# Server: a tariff's estimated prices from the spot forecast


def _curve(published_from: datetime, published_to: datetime, estimates_to: datetime) -> SpotCurve:
    n = int((published_to - published_from) / QUARTER)
    published = {published_from + i * QUARTER: spot(published_from + i * QUARTER) / 1000.0
                 for i in range(n)}
    m = int((estimates_to - published_to) / QUARTER)
    estimates = [SpotEstimate(published_to + i * QUARTER, 0.05 + 0.001 * (i % 96)) for i in range(m)]
    return SpotCurve(published, estimates, "model", published_to.astimezone(BERLIN).date())


def _tariff(curve: SpotCurve, step: timedelta = QUARTER, until: datetime | None = None,
            price_of=lambda s, ts: (s + 0.29) * 1.19) -> list[TariffPoint]:
    out = []
    for ts in sorted(curve.published):
        if until is not None and ts >= until:
            break
        if (ts - min(curve.published)) % step == timedelta(0):
            mean = sum(curve.published[ts + i * QUARTER] for i in range(step // QUARTER)) / (step // QUARTER)
            out.append(TariffPoint(timestamp=ts, price_eur_per_kwh=price_of(mean, ts)))
    return out


class TestServerEstimates:
    FROM, TO, END = _utc("2026-06-09T22:00"), _utc("2026-06-11T22:00"), _utc("2026-06-13T22:00")

    def test_the_tariff_formula_is_applied_to_the_estimated_spot_prices(self) -> None:
        curve = _curve(self.FROM, self.TO, self.END)
        ext = _extend_tariff_schedule_with_spot_forecast(
            _tariff(curve), curve, timedelta(hours=48), now=_utc("2026-06-10T14:00"), tz=BERLIN)
        assert ext is not None
        points, estimated = ext
        assert min(estimated) == self.TO and max(estimated) == _utc("2026-06-12T14:00")
        by_ts = {p.timestamp: p.price_eur_per_kwh for p in points}
        assert by_ts[self.TO + 5 * QUARTER] == pytest.approx((0.055 + 0.29) * 1.19)
        assert by_ts[self.TO - QUARTER] == pytest.approx((spot(self.TO - QUARTER) / 1000 + 0.29) * 1.19)

    def test_the_band_of_the_estimates_becomes_a_band_of_tariff_prices(self) -> None:
        curve = _curve(self.FROM, self.TO, self.END)
        curve.estimates = [SpotEstimate(e.timestamp, e.price, e.price - 0.02, e.price + 0.03)
                           for e in curve.estimates]
        band: dict[datetime, tuple[float, float]] = {}
        ext = _extend_tariff_schedule_with_spot_forecast(
            _tariff(curve, timedelta(hours=1)), curve, timedelta(hours=40),
            now=_utc("2026-06-10T14:00"), tz=BERLIN, band=band)
        assert ext is not None and set(band) == ext[1]
        low, high = band[self.TO]
        assert low == pytest.approx((0.0515 - 0.02 + 0.29) * 1.19)
        assert high == pytest.approx((0.0515 + 0.03 + 0.29) * 1.19)

    def test_an_hourly_tariff_gets_hourly_estimates(self) -> None:
        curve = _curve(self.FROM, self.TO, self.END)
        ext = _extend_tariff_schedule_with_spot_forecast(
            _tariff(curve, timedelta(hours=1)), curve, timedelta(hours=40),
            now=_utc("2026-06-10T14:00"), tz=BERLIN)
        assert ext is not None
        points, estimated = ext
        assert all(ts.minute == 0 for ts in estimated)
        first = next(p for p in points if p.timestamp == self.TO)
        assert first.price_eur_per_kwh == pytest.approx((0.0515 + 0.29) * 1.19)

    def test_spot_prices_published_before_the_tariffs_fill_the_gap(self) -> None:
        """ENTSO-E has tomorrow, the tariff's source not yet."""
        curve = _curve(self.FROM, self.TO, self.END)
        tariff = _tariff(curve, until=_utc("2026-06-10T22:00"))
        ext = _extend_tariff_schedule_with_spot_forecast(
            tariff, curve, timedelta(hours=48), now=_utc("2026-06-10T14:00"), tz=BERLIN)
        assert ext is not None
        points, estimated = ext
        ts = _utc("2026-06-11T10:00")
        assert ts in estimated
        assert next(p.price_eur_per_kwh for p in points if p.timestamp == ts) == pytest.approx(
            (spot(ts) / 1000 + 0.29) * 1.19)

    def test_none_when_the_tariff_does_not_follow_the_spot_price_or_nothing_continues(self) -> None:
        curve = _curve(self.FROM, self.TO, self.END)
        now = _utc("2026-06-10T14:00")
        flat = _tariff(curve, price_of=lambda s, ts: 0.30)
        assert _extend_tariff_schedule_with_spot_forecast(flat, curve, timedelta(hours=48),
                                                          now=now, tz=BERLIN) is None
        no_estimates = SpotCurve(curve.published, [], "model", curve.last_published_day)
        assert _extend_tariff_schedule_with_spot_forecast(
            _tariff(curve), no_estimates, timedelta(hours=48), now=now, tz=BERLIN) is None


class _SpotForecast:
    quantity = ForecastQuantity.SPOT_PRICE
    forecast_id = "spot_price"

    def __init__(self, curve: SpotCurve | None, fail: bool = False) -> None:
        self._curve, self._fail = curve, fail

    async def spot_curve(self) -> SpotCurve | None:
        if self._fail:
            raise RuntimeError("boom")
        return self._curve


class TestApplicationEstimates:
    """``Application._extend_tariff_schedule``: the spot forecast, else the last day repeated."""

    def _published(self) -> tuple[SpotCurve, list[TariffPoint]]:
        # A day of this machine's time zone: the repeat takes its template day in local time.
        today = datetime.now(site_zone()).replace(hour=0, minute=0, second=0, microsecond=0)
        start, end = today.astimezone(UTC), (today + timedelta(days=1)).astimezone(UTC)
        curve = _curve(start, end, end + timedelta(days=2))
        return curve, _tariff(curve)

    def _app(self, *providers: object) -> Application:
        app = Application.__new__(Application)
        app._horizon = timedelta(hours=48)
        app._forecast_providers = list(providers)
        return app

    async def test_estimates_come_from_the_spot_forecast(self) -> None:
        curve, tariff = self._published()
        curve.estimates = [SpotEstimate(e.timestamp, e.price, e.price - 0.01, e.price + 0.01)
                           for e in curve.estimates]
        app = self._app(_SpotForecast(curve))
        points, estimated = await app._extend_tariff_schedule(tariff, "household")
        first = min(estimated)
        assert next(p.price_eur_per_kwh for p in points if p.timestamp == first) == pytest.approx(
            (0.05 + 0.29) * 1.19)
        assert app._price_estimate_source["household"] == "spot_forecast"
        steps = [first - QUARTER, first, first + QUARTER]
        low, high = app._price_band_series("household", steps, [False, True, True])
        assert low[0] is None and high[0] is None
        assert low[1] == pytest.approx((0.04 + 0.29) * 1.19, abs=1e-5)
        assert high[2] == pytest.approx((0.061 + 0.29) * 1.19, abs=1e-5)

    async def test_a_longer_span_is_estimated_as_far_as_the_forecast_reaches(self) -> None:
        """The plan's outlook (#110) asks further than the planning horizon."""
        curve, tariff = self._published()
        app = self._app(_SpotForecast(curve))
        short, _ = await app._extend_tariff_schedule(tariff, "household")
        points, estimated = await app._extend_tariff_schedule(tariff, "household", timedelta(hours=120))
        assert max(estimated) == max(e.timestamp for e in curve.estimates)
        assert points[:len(short)] == short

    @pytest.mark.parametrize("provider", [_SpotForecast(None), _SpotForecast(None, fail=True)])
    async def test_without_a_usable_forecast_the_last_day_is_repeated(self, provider) -> None:
        tariff = self._published()[1]
        app = self._app(provider)
        points, estimated = await app._extend_tariff_schedule(tariff, "household")
        assert estimated and app._price_estimate_source["household"] == "daily_repeat"
        assert app._price_band_series("household", [min(estimated)], [True]) == ([None], [None])
        first = min(estimated)
        mean = sum(p.price_eur_per_kwh for p in tariff) / len(tariff)
        same_time = next(p.price_eur_per_kwh for p in tariff
                         if p.timestamp == first - timedelta(days=1))
        assert next(p.price_eur_per_kwh for p in points if p.timestamp == first) == pytest.approx(
            mean + 0.5 * (same_time - mean))


    @pytest.mark.parametrize(("source", "diag", "state", "reason"), [
        (None, {}, "no_plan", "No plan"),
        ("spot_forecast", {"estimate_problem": None}, "used", None),
        ("spot_weekly_mean", {"estimate_problem": "ENTSO-E is not reachable: HTTP 599",
                              "has_weather_model": True}, "weekly_mean", "ENTSO-E"),
        ("spot_weekly_mean", {"has_weather_model": False}, "weekly_mean", "no weather model"),
        ("weekly_mean", {"estimate_problem": "The last weather forecast is 50 hours old"},
         "not_used", "50 hours old"),
    ])
    def test_the_learning_page_is_told_whether_the_plan_uses_the_estimates(
        self, source: str | None, diag: dict, state: str, reason: str | None,
    ) -> None:
        app = self._app()
        app._cfg = SimpleNamespace(default_tariff_id="household")
        app._plan_price_estimates = ({"household": source} if source else {}, {})
        app._plan_has_outlook = source == "spot_forecast"
        use = app._spot_forecast_plan_use(diag)
        assert use["state"] == state and use["outlook"] == (source == "spot_forecast")
        assert (use["reason"] is None) if reason is None else reason in use["reason"]


# ---------------------------------------------------------------------------
# Without a forecast: the mean of the last week of the tariff's own prices


def _local_day(day: date, price_at) -> list[TariffPoint]:
    start = datetime(day.year, day.month, day.day, tzinfo=BERLIN).astimezone(UTC)
    return [TariffPoint(timestamp=start + i * QUARTER, price_eur_per_kwh=price_at(i)) for i in range(SLOTS)]


class TestWeeklyMean:
    def test_history_is_kept_pruned_and_saved(self, tmp_path: Path) -> None:
        now = _utc("2026-06-10T14:00")
        store = TariffPriceHistory(tmp_path / "prices.json")
        store.record("household", _local_day(date(2026, 5, 20), lambda i: 0.2), now)    # too old
        later = now + timedelta(minutes=11)                  # saved at most every 10 minutes
        store.record("household", _local_day(date(2026, 6, 9), lambda i: 0.3), later)
        store.record("household", _local_day(date(2026, 6, 10), lambda i: 0.0), later)  # no prices
        assert len(store.prices("household")) == SLOTS
        assert len(TariffPriceHistory(tmp_path / "prices.json").prices("household")) == SLOTS
        assert store.prices("other") == {}

    def test_the_mean_of_the_last_week_per_time_of_day(self) -> None:
        history = {}
        for n in range(1, 10):          # 1 … 9 June; the day's price is its number, +1 in the evening
            for p in _local_day(date(2026, 6, n), lambda i, n=n: n / 100 + (0.01 if i >= 72 else 0.0)):
                history[p.timestamp] = p.price_eur_per_kwh
        schedule = _local_day(date(2026, 6, 10), lambda i: 0.10 + (0.01 if i >= 72 else 0.0))
        until = schedule[-1].timestamp + timedelta(hours=30)
        ext = weekly_mean_estimates(schedule, history, until, BERLIN)
        assert ext is not None
        points, estimated = ext
        assert len(estimated) == 120 and max(estimated) == until
        by_ts = {p.timestamp: p.price_eur_per_kwh for p in points}
        noon = datetime(2026, 6, 11, 12, tzinfo=BERLIN).astimezone(UTC)
        assert by_ts[noon] == pytest.approx(0.07)                       # mean of 4 … 10 June
        assert by_ts[noon + timedelta(hours=8)] == pytest.approx(0.08)

    def test_fewer_than_four_days_is_not_enough(self) -> None:
        history = {p.timestamp: p.price_eur_per_kwh
                   for n in (8, 9) for p in _local_day(date(2026, 6, n), lambda i: 0.3)}
        schedule = _local_day(date(2026, 6, 10), lambda i: 0.3)
        assert weekly_mean_estimates(schedule, history, schedule[-1].timestamp + timedelta(hours=6),
                                     BERLIN) is None

    async def test_the_application_uses_it_once_a_week_of_prices_is_known(self, tmp_path: Path) -> None:
        local = datetime.now(site_zone()).tzinfo
        today = datetime.now(site_zone()).replace(hour=0, minute=0, second=0, microsecond=0)

        def day(offset: int, price: float) -> list[TariffPoint]:
            start = (today + timedelta(days=offset)).astimezone(UTC)
            return [TariffPoint(timestamp=start + i * QUARTER, price_eur_per_kwh=price)
                    for i in range(SLOTS)]

        app = Application.__new__(Application)
        app._horizon = timedelta(hours=48)
        app._forecast_providers = []
        app._tariff_price_history = TariffPriceHistory(tmp_path / "prices.json")
        for offset, price in ((-5, 0.10), (-4, 0.20), (-3, 0.30), (-2, 0.40), (-1, 0.50)):
            app._tariff_price_history.record("household", day(offset, price))
        published = day(0, 0.60) + day(1, 0.90)
        points, estimated = await app._extend_tariff_schedule(published, "household")
        assert estimated and local is not None
        value = next(p.price_eur_per_kwh for p in points if p.timestamp == min(estimated))
        assert value == pytest.approx((0.10 + 0.20 + 0.30 + 0.40 + 0.50 + 0.60 + 0.90) / 7)
        # A tariff nothing is known about: the last day at half its swing, as before.
        points, estimated = await app._extend_tariff_schedule(published, "other")
        assert next(p.price_eur_per_kwh for p in points if p.timestamp == min(estimated)) == pytest.approx(0.90)
