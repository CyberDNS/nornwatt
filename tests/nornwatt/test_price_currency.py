"""Price sources deliver the installation's currency or are not used
(``core/regional``): Tibber, ENTSO-E (tariff, solar market value, the
learned price forecast built on its prices)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from nornwatt.core import regional
from nornwatt.core.device_model import DeviceConfigError
from nornwatt.core.health import TARIFF_CURRENCY, HealthChecks, HealthSnapshot
from nornwatt.core.plugin_registry import BuildContext
from nornwatt.loader.config_validation import validate_sections
from nornwatt.plugins import registry
from nornwatt.plugins.entsoe.api import EntsoeApiError, parse_a44
from nornwatt.plugins.entsoe.solar_value import SolarMarketValueTariff
from nornwatt.plugins.entsoe.tariff import EntsoeTariff
from nornwatt.plugins.learned_price.forecast import LearnedPriceForecast
from nornwatt.plugins.tibber.api import TibberApi
from nornwatt.plugins.tibber.tariff import TibberTariff

ENTSOE_MSG = ("ENTSO-E publishes day-ahead prices in euros; this installation's currency is "
              "SEK. Use a tariff in SEK (Tibber, fixed price or time of use).")


def _use_currency(currency: str) -> None:
    """The conftest fixture restores the fallback settings after the test."""
    regional.use(regional.resolve({"currency": currency}))


# ---------------------------------------------------------------------------
# Tibber


def _tibber(currency: str | None) -> TibberTariff:
    extra = {} if currency is None else {"currency": currency}
    start = datetime(2026, 11, 15, tzinfo=UTC)
    entries = [{"startsAt": (start + timedelta(minutes=15 * i)).isoformat(), "total": p, **extra}
               for i, p in enumerate([0.30, 0.31])]
    body = {"data": {"viewer": {"homes": [{
        "id": "home-a", "timeZone": "Europe/Oslo",
        "currentSubscription": {"priceInfo": {"today": entries, "tomorrow": []}},
    }]}}}
    queries: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        queries.append(request.content.decode())
        return httpx.Response(200, json=body)

    api = TibberApi("tok", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    tariff = TibberTariff("household", api)
    tariff.queries = queries  # type: ignore[attr-defined]
    return tariff


async def test_tibber_prices_in_the_installations_currency_are_used() -> None:
    _use_currency("NOK")
    tariff = _tibber("NOK")
    schedule = await tariff.price_schedule(timedelta(hours=1))
    assert [p.price_eur_per_kwh for p in schedule] == pytest.approx([0.30, 0.31])
    assert tariff.price_problem is None
    assert "currency" in tariff.queries[0]  # type: ignore[attr-defined]


async def test_tibber_prices_in_another_currency_are_not_used() -> None:
    tariff = _tibber("NOK")                        # installation: EUR (fallback)
    schedule = await tariff.price_schedule(timedelta(hours=2))
    assert all(p.price_eur_per_kwh == 0.0 for p in schedule)   # as without prices
    assert await tariff.price_at(datetime(2026, 11, 15, 0, 5, tzinfo=UTC)) == 0.0
    assert tariff.price_problem == (
        "Tibber home 'home-a' is priced in NOK, but the installation's currency is EUR; its "
        "prices are not used. Set the currency under Regional settings.")
    # Once the currency is set, the same prices are used.
    _use_currency("NOK")
    assert len(await tariff.price_schedule(timedelta(hours=1))) == 2
    assert tariff.price_problem is None


async def test_tibber_prices_without_a_currency_are_taken_as_the_installations() -> None:
    tariff = _tibber(None)
    assert len(await tariff.price_schedule(timedelta(hours=1))) == 2
    assert tariff.price_problem is None


def test_a_tariff_problem_is_an_alert() -> None:
    snapshot = HealthSnapshot(now=datetime(2026, 11, 15, tzinfo=UTC), uptime_s=600.0,
                              tariff_problems=(("household", "Priced in NOK."),))
    [finding] = HealthChecks().run(snapshot)
    assert (finding.kind, finding.device_id) == (TARIFF_CURRENCY, "household")
    assert finding.title == "The prices of tariff household are not used"
    assert finding.message.startswith("Priced in NOK.")


# ---------------------------------------------------------------------------
# ENTSO-E documents


def _doc(currency: str | None, unit: str | None = "MWH") -> str:
    cur = f"<currency_Unit.name>{currency}</currency_Unit.name>" if currency else ""
    measure = f"<price_Measure_Unit.name>{unit}</price_Measure_Unit.name>" if unit else ""
    return ('<?xml version="1.0" encoding="utf-8"?>'
            '<Publication_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-3:'
            'publicationdocument:7:3"><mRID>x</mRID><type>A44</type>'
            f"<TimeSeries><mRID>1</mRID>{cur}{measure}<curveType>A03</curveType>"
            "<Period><timeInterval><start>2026-11-25T23:00Z</start>"
            "<end>2026-11-26T00:00Z</end></timeInterval><resolution>PT60M</resolution>"
            "<Point><position>1</position><price.amount>80.0</price.amount></Point>"
            "</Period></TimeSeries></Publication_MarketDocument>")


@pytest.mark.parametrize(("currency", "unit"), [("EUR", "MWH"), (None, None)])
def test_entsoe_document_in_eur_per_mwh(currency: str | None, unit: str | None) -> None:
    [point] = parse_a44(_doc(currency, unit))
    assert point.price_eur_per_kwh == pytest.approx(0.08)


@pytest.mark.parametrize(("currency", "unit", "said"), [
    ("SEK", "MWH", "SEK per MWH"), ("EUR", "KWH", "EUR per KWH")])
def test_entsoe_document_in_another_currency_or_unit_is_an_error(
        currency: str, unit: str, said: str) -> None:
    with pytest.raises(EntsoeApiError, match=f"prices in {said}, expected EUR per MWH"):
        parse_a44(_doc(currency, unit))


# ---------------------------------------------------------------------------
# ENTSO-E tariffs and the learned price forecast in the installation's currency

_TARIFFS = {
    "household": {"type": "entsoe", "zone": "SE3", "token": "t"},
    "feed_in": {"type": "solar_market_value", "direction": "export", "zone": "SE3",
                "token": "t"},
}
_FORECAST = {"spot": {"type": "learned_price", "zone": "SE3", "token": "t"}}


def test_entsoe_sources_are_valid_in_a_euro_installation() -> None:
    assert validate_sections({"tariffs": _TARIFFS, "forecasts": _FORECAST}) == []


def test_entsoe_sources_are_config_problems_in_another_currency() -> None:
    errors = validate_sections({"regional": {"currency": "SEK"}, "tariffs": _TARIFFS,
                                "forecasts": _FORECAST})
    assert errors[0] == f"tariffs: household: {ENTSOE_MSG}"
    assert errors[1].startswith("tariffs: feed_in: The solar market value is worked out from "
                                "ENTSO-E's day-ahead prices, which are in euros; this "
                                "installation's currency is SEK.")
    assert errors[2].startswith("forecasts: spot: The learned price forecast learns from "
                                "ENTSO-E's day-ahead prices")
    assert len(errors) == 3


def test_currency_reported_by_home_assistant_counts() -> None:
    regional.use(regional.resolve(None, {"currency": "SEK"}))
    assert validate_sections({"tariffs": _TARIFFS}) == [
        f"tariffs: household: {ENTSOE_MSG}",
        validate_sections({"regional": {"currency": "SEK"}, "tariffs": _TARIFFS})[1],
    ]
    # A configured EUR wins over Home Assistant's.
    assert validate_sections({"regional": {"currency": "EUR"}, "tariffs": _TARIFFS}) == []


def test_built_in_a_euro_installation(tmp_path: Path) -> None:
    ctx = BuildContext(backends=None, data_dir=tmp_path)  # type: ignore[arg-type]
    assert isinstance(registry.build_tariff("household", _TARIFFS["household"], ctx),
                      EntsoeTariff)
    assert isinstance(registry.build_tariff("feed_in", _TARIFFS["feed_in"], ctx),
                      SolarMarketValueTariff)
    assert isinstance(registry.build_forecast("spot", _FORECAST["spot"], ctx),
                      LearnedPriceForecast)


def test_not_built_in_another_currency(tmp_path: Path) -> None:
    """The currency may change after the file was checked (Home Assistant):
    building checks it again."""
    _use_currency("SEK")
    ctx = BuildContext(backends=None, data_dir=tmp_path)  # type: ignore[arg-type]
    with pytest.raises(DeviceConfigError) as exc:
        registry.build_tariff("household", _TARIFFS["household"], ctx)
    assert exc.value.errors == [f"tariffs: household: {ENTSOE_MSG}"]
    with pytest.raises(DeviceConfigError):
        registry.build_tariff("feed_in", _TARIFFS["feed_in"], ctx)
    assert registry.build_forecast("spot", _FORECAST["spot"], ctx) is None
