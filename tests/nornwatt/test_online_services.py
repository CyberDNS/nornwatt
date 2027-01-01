"""The online services the configuration contacts (``core/online_services``)."""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from nornwatt.core.config import AppConfig
from nornwatt.core.device_model import parse_devices
from nornwatt.core.online_services import (
    ENTSOE,
    FORECAST_SOLAR,
    ServiceClient,
    forget_contacts,
    last_contact,
    online_services,
    record_contact,
)
from nornwatt.core.plugin_registry import PluginRegistry
from nornwatt.plugins import BUILTIN_PLUGINS, registry

TOKEN = "tok-5f3a9c-never-shown"
PV = {"type": "forecast_solar", "latitude": 52.51763456, "longitude": 13.4,
      "planes": [{"declination": 20, "azimuth": -90, "kwp": 7.4},
                 {"declination": 35, "azimuth": 90, "kwp": 3}]}


def _services(**sections: Any) -> list[dict[str, Any]]:
    devices = parse_devices(sections.pop("devices", {}))
    return online_services(AppConfig(devices=devices, **sections), registry)


def _uses(services: list[dict[str, Any]]) -> list[tuple[str, str, str | None]]:
    return [(s["id"], u["setting"]["id"], u["setting"]["via"])
            for s in services for u in s["uses"]]


@pytest.fixture(autouse=True)
def _no_contacts():
    forget_contacts()
    yield
    forget_contacts()


def test_prices_and_a_solar_forecast_list_exactly_those_two_with_what_they_receive() -> None:
    services = _services(
        tariffs={"household": {"type": "entsoe", "zone": "DE-LU", "token": TOKEN},
                 "grid_fee": {"type": "flat_rate", "price_per_kwh": 0.1}},
        forecasts={"pv": PV},
    )
    assert [(s["id"], s["name"], s["url"]) for s in services] == [
        ("entsoe", "ENTSO-E Transparency Platform", "https://transparency.entsoe.eu"),
        ("forecast_solar", "Forecast.Solar", "https://forecast.solar"),
    ]
    entsoe, solar = services
    (use,) = entsoe["uses"]
    assert use["setting"] == {"kind": "tariff", "id": "household", "label": "household", "via": None}
    assert use["sends"] == [{"what": "zone", "values": {"zone": "DE-LU", "code": "10Y1001A1001A82H"}},
                            {"what": "token", "values": {}}]
    assert use["often"] == {"kind": "prices", "minutes": 60}
    (use,) = solar["uses"]
    # As the request carries them: Forecast.Solar's URL has 6 significant digits.
    assert use["sends"] == [
        {"what": "location", "values": {"latitude": "52.5176", "longitude": "13.4"}},
        {"what": "plane", "values": {"tilt": "20", "azimuth": "-90", "kwp": "7.4"}},
        {"what": "plane", "values": {"tilt": "35", "azimuth": "90", "kwp": "3"}},
    ]
    assert use["often"] == {"kind": "every_plane", "minutes": 60}
    assert entsoe["last_contact"] is None and solar["last_contact"] is None


def test_without_an_online_source_nothing_is_listed() -> None:
    assert _services(tariffs={"fixed": {"type": "flat_rate", "price_per_kwh": 0.3}},
                     forecasts={"pv": {"type": "static_profile"}}) == []
    assert _services() == []


def test_a_tariff_without_its_token_is_not_built_and_contacts_nothing() -> None:
    assert _services(tariffs={"household": {"type": "entsoe", "zone": "DE-LU", "token": " "}}) == []


_METER = {"category": "meter", "type": "tibber_local", "host": "192.0.2.5",
          "password": "bridge-pw-never-shown"}


def test_the_local_tibber_bridge_contacts_the_tibber_cloud_only_with_a_token() -> None:
    assert _services(devices={"meter": _METER}) == []
    (tibber,) = _services(devices={"meter": {**_METER, "token": TOKEN}})
    assert tibber["id"] == "tibber"
    (use,) = tibber["uses"]
    assert use["purpose"] == "live_power"
    assert use["often"]["kind"] == "while_bridge_down"
    assert [s["what"] for s in use["sends"]] == ["token", "tibber_home"]


_ZENDURE = {"category": "battery", "type": "zendure", "product_key": "pk1", "device_key": "dk1",
            "params": {"capacity_kwh": 2, "max_charge_kw": 1, "max_discharge_kw": 1}}


def test_zendure_contacts_its_cloud_only_in_cloud_mode() -> None:
    assert _services(devices={"bat": {**_ZENDURE, "connection": "local"}}) == []
    (cloud,) = _services(devices={"bat": {**_ZENDURE, "cloud_key": TOKEN}})   # cloud: the default
    assert cloud["id"] == "zendure_cloud"
    (use,) = cloud["uses"]
    assert use["sends"] == [{"what": "cloud_key", "values": {}},
                            {"what": "device_keys", "values": {"product_key": "pk1", "device_key": "dk1"}},
                            {"what": "battery_commands", "values": {}}]
    assert use["often"] == {"kind": "live", "minutes": 1.0}


def test_a_learned_pv_forecast_and_its_forecast_solar_fallback_are_both_listed() -> None:
    services = _services(forecasts={"pv": {
        "type": "learned_pv", "latitude": 52.52, "longitude": 13.44,
        "history_entity": "sensor.pv", "fallback": PV}})
    assert _uses(services) == [("open_meteo", "pv", None), ("forecast_solar", "pv", "fallback")]
    assert services[0]["uses"][0]["sends"] == [
        {"what": "location", "values": {"latitude": "52.52", "longitude": "13.44"}}]


def test_the_price_forecast_sends_fixed_weather_points_of_the_zone_not_the_home() -> None:
    services = _services(
        tariffs={"household": {"type": "entsoe", "zone": "DE-LU", "token": TOKEN}},
        forecasts={"spot": {"type": "learned_price", "zone": "DE-LU", "token": TOKEN}})
    # ENTSO-E once, with both settings that use it.
    assert _uses(services) == [("entsoe", "household", None), ("entsoe", "spot", None),
                               ("open_meteo", "spot", None)]
    (weather,) = services[1]["uses"]
    assert weather["sends"][0]["what"] == "zone_points"
    assert weather["sends"][0]["values"]["zone"] == "DE-LU"
    # A zone without weather points: only ENTSO-E.
    services = _services(forecasts={"spot": {"type": "learned_price", "zone": "FR", "token": TOKEN}})
    assert _uses(services) == [("entsoe", "spot", None)]


def test_a_consumer_forecast_inside_a_device_is_found() -> None:
    services = _services(devices={"pv": {"category": "pv", "type": "generic_consumer",
                                         "forecast": PV}})
    assert _uses(services) == [("forecast_solar", "pv", "forecast")]


# ── last contact ─────────────────────────────────────────────────────


async def test_the_client_records_each_request_as_the_last_contact() -> None:
    codes = iter([200, 401])

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(codes))

    async with ServiceClient(ENTSOE, transport=httpx.MockTransport(answer)) as http:
        await http.get("https://example.invalid/a")
        assert last_contact(ENTSOE).ok is True
        await http.get("https://example.invalid/b")
    contact = last_contact(ENTSOE)
    assert (contact.ok, contact.problem, contact.status) == (False, "refused", 401)


async def test_no_answer_is_recorded_as_unreachable() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    async with ServiceClient(FORECAST_SOLAR, transport=httpx.MockTransport(fail)) as http:
        with pytest.raises(httpx.ConnectError):
            await http.get("https://example.invalid/")
    contact = last_contact(FORECAST_SOLAR)
    assert (contact.ok, contact.problem, contact.status) == (False, "unreachable", None)


def test_the_list_carries_the_last_contact() -> None:
    record_contact(FORECAST_SOLAR, ok=False, problem="unreachable")
    (solar,) = _services(forecasts={"pv": PV})
    assert solar["last_contact"]["ok"] is False
    assert solar["last_contact"]["problem"] == "unreachable"


# ── the API ──────────────────────────────────────────────────────────


async def test_the_api_names_secrets_but_never_returns_them() -> None:
    from helpers.fleet_app import fleet_app

    app = fleet_app()
    app._cfg = AppConfig(
        tariffs={"household": {"type": "entsoe", "zone": "DE-LU", "token": TOKEN},
                 "tibber": {"type": "tibber", "token": TOKEN}},
        forecasts={"pv": {**PV, "api_key": TOKEN}},
        devices=parse_devices({"bat": {**_ZENDURE, "cloud_key": TOKEN},
                               "meter": {**_METER, "token": TOKEN}}),
    )
    transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
        r = await c.get("/api/online-services")
    assert r.status_code == 200, r.text
    assert [s["id"] for s in r.json()["services"]] == ["entsoe", "tibber", "forecast_solar",
                                                      "zendure_cloud"]
    assert TOKEN not in r.text and "bridge-pw-never-shown" not in r.text
    assert "api_key" in r.text and "cloud_key" in r.text


# ── every plugin that makes outbound requests declares it ────────────

_PLUGINS = Path(importlib.import_module("nornwatt.plugins").__file__).parent
_OUTBOUND = re.compile(
    r"^\s*(?:import|from)\s+(?:httpx|aiohttp|aiomqtt|paho|websockets|requests|urllib\.request"
    r"|pymodbus|socket)\b|\bServiceClient\b|\bopen_connection\(", re.M)
_SHARED = re.compile(r"^\s*from\s+\.\.(_\w+)", re.M)


def _source(package: Path) -> str:
    return "\n".join(p.read_text() for p in sorted(package.rglob("*.py")))


def makes_outbound_requests(package: Path) -> bool:
    """Whether the plugin in *package* has a network client of its own, or
    uses a shared package that has one and is not marked ``HOME_NETWORK_ONLY``."""
    text = _source(package)
    if _OUTBOUND.search(text):
        return True
    for shared in set(_SHARED.findall(text)):
        module = importlib.import_module(f"nornwatt.plugins.{shared}")
        if not getattr(module, "HOME_NETWORK_ONLY", False) and _OUTBOUND.search(
                _source(_PLUGINS / shared)):
            return True
    return False


def test_the_detector_finds_a_network_client(tmp_path: Path) -> None:
    (tmp_path / "__init__.py").write_text("def build():\n    import httpx\n")
    assert makes_outbound_requests(tmp_path)
    (tmp_path / "__init__.py").write_text('"""Fetches nothing; 12 requests per hour."""\n')
    assert not makes_outbound_requests(tmp_path)


@pytest.mark.parametrize("name", BUILTIN_PLUGINS)
def test_a_plugin_that_makes_outbound_requests_declares_them(name: str) -> None:
    if not makes_outbound_requests(_PLUGINS / name):
        return
    own = PluginRegistry()
    importlib.import_module(f"nornwatt.plugins.{name}").register(own)
    infos = [*own.device_infos(), *own.tariff_infos(), *own.forecast_infos()]
    assert infos
    for info in infos:
        assert info.online is not None or info.home_network, (
            f"plugin {name!r}, type {info.type_name!r} makes outbound requests: declare the "
            "online services it contacts (online=…) or home_network=True at its registration")


def test_the_known_online_sources_are_detected() -> None:
    for name in ("entsoe", "forecast_solar", "learned_pv", "learned_price", "tibber",
                 "tibber_local", "zendure"):
        assert makes_outbound_requests(_PLUGINS / name), name
