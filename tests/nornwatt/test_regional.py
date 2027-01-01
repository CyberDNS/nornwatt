"""Regional settings (``core/regional``): resolution, validation, the
migration of the per-car and per-tariff time zones, and Home Assistant's
values in a running application."""

from __future__ import annotations

import socket
from pathlib import Path
from textwrap import dedent

import httpx
import pytest
import yaml
from helpers.fake_ha_websocket import FakeHAWebSocketServer, until

from nornwatt.config.migrate import migrate, migrate_document
from nornwatt.core import regional
from nornwatt.loader.config_validation import validate_sections
from nornwatt.plugins._homeassistant import client as client_mod
from nornwatt.server.application import Application

LONDON = {"time_zone": "Europe/London", "currency": "GBP", "language": "en-GB", "country": "GB",
          "unit_system": {"length": "mi", "temperature": "°C"}}


# ---------------------------------------------------------------------------
# Resolution: configured, then Home Assistant (live or kept), then fallback
# ---------------------------------------------------------------------------


def _values(settings: regional.RegionalSettings) -> dict[str, tuple[str | None, str]]:
    return {k: (settings.value(k), settings.source(k)) for k in regional.KEYS}


def test_without_anything_the_fallbacks_apply() -> None:
    assert _values(regional.resolve(None)) == {
        "time_zone": ("Europe/Berlin", "fallback"),
        "currency": ("EUR", "fallback"),
        "distance_unit": ("km", "fallback"),
        "temperature_unit": ("°C", "fallback"),
        "language": ("en", "fallback"),
        "country": (None, "fallback"),
    }


def test_home_assistants_values_apply_when_nothing_is_configured() -> None:
    ha = regional.from_homeassistant(LONDON)
    assert _values(regional.resolve({}, ha)) == {
        "time_zone": ("Europe/London", "homeassistant"),
        "currency": ("GBP", "homeassistant"),
        "distance_unit": ("mi", "homeassistant"),
        "temperature_unit": ("°C", "homeassistant"),
        "language": ("en", "homeassistant"),
        "country": ("GB", "homeassistant"),
    }


def test_a_configured_value_wins_over_home_assistant() -> None:
    ha = regional.from_homeassistant(LONDON)
    settings = regional.resolve({"time_zone": "Europe/Zurich", "currency": "CHF",
                                 "distance_unit": "km"}, ha)
    assert settings.settings["time_zone"] == regional.Setting("Europe/Zurich", "configured")
    assert settings.settings["currency"] == regional.Setting("CHF", "configured")
    assert settings.settings["distance_unit"] == regional.Setting("km", "configured")
    assert settings.settings["country"] == regional.Setting("GB", "homeassistant")
    # What it would take without the configured value.
    assert settings.inherited("time_zone") == regional.Setting("Europe/London", "homeassistant")


def test_a_language_the_ui_lacks_stays_english_from_home_assistant() -> None:
    settings = regional.resolve({}, regional.from_homeassistant({"language": "de-CH"}))
    assert settings.settings["language"] == regional.Setting("en", "homeassistant")
    assert settings.homeassistant["language"] == "de-CH"
    hint = regional.inherited_hints(settings)["language"]
    assert hint["default"] == "en"
    assert "German" in hint["default_note"] and "Home Assistant" in hint["default_note"]


def test_values_nornwatt_cannot_use_are_left_out_of_home_assistants() -> None:
    assert regional.from_homeassistant({
        "time_zone": "Mars/Olympus", "currency": "XXX", "country": "ZZ",
        "unit_system": {"length": "furlong", "temperature": "K"},
    }) == {}
    assert regional.from_homeassistant(None) == {}


def test_an_invalid_configured_value_is_passed_over() -> None:
    settings = regional.resolve({"time_zone": "Europe/Nowhere"}, {"time_zone": "Europe/Oslo"})
    assert settings.settings["time_zone"] == regional.Setting("Europe/Oslo", "homeassistant")


def test_the_hints_name_where_an_inherited_value_comes_from() -> None:
    hints = regional.inherited_hints(regional.resolve({}, {"time_zone": "Europe/Zurich"}))
    assert hints["time_zone"]["default_note"] == "Europe/Zurich, from Home Assistant"
    assert hints["currency"] == {"default": "EUR", "default_source": "fallback",
                                 "default_note": "Euro (EUR) (default)"}


def test_tariff_schedules_and_cars_follow_the_site_zone() -> None:
    from nornwatt.assets.loader import asset_zoneinfo
    from nornwatt.plugins.time_of_use.schedule import parse_schedule

    periods = {"periods": [{"name": "std", "price_per_kwh": 0.3, "default": True}]}
    assert str(parse_schedule(periods)[0].tz) == "Europe/Berlin"
    assert str(asset_zoneinfo()) == "Europe/Berlin"
    regional.use(regional.resolve({}, {"time_zone": "Europe/London"}))
    assert str(parse_schedule(periods)[0].tz) == "Europe/London"
    assert str(asset_zoneinfo()) == "Europe/London"


def test_the_days_of_savings_plans_and_learning_are_cut_in_the_site_zone() -> None:
    """Whatever zone the machine runs in (TZ), a house day starts at the site
    zone's midnight: 23:00 UTC in Berlin in winter, 11:00 UTC in Auckland."""
    from datetime import UTC, date, datetime, timedelta

    from nornwatt.core.learning.learned_model import aggregate_days
    from nornwatt.core.savings.reporting import day_ahead_window_end, window_start
    from nornwatt.core.timeutil import local_midnight_utc
    from nornwatt.server.savings_figures import _bucket_start

    now = datetime(2026, 12, 9, 22, 30, tzinfo=UTC)  # 23:30 in Berlin
    assert local_midnight_utc(date(2026, 12, 9)) == datetime(2026, 12, 8, 23, tzinfo=UTC)
    assert window_start(1, now) == datetime(2026, 12, 8, 23, tzinfo=UTC)
    assert _bucket_start(now, "day") == datetime(2026, 12, 8, 23, tzinfo=UTC)
    # Within the lead before Berlin's midnight the plan is for the coming day.
    assert day_ahead_window_end(now, timedelta(hours=1)) == datetime(2026, 12, 10, 23, tzinfo=UTC)
    assert day_ahead_window_end(now, timedelta(minutes=29)) == datetime(2026, 12, 9, 23, tzinfo=UTC)
    # A learned day is the hours from one Berlin midnight to the next.
    hours = {datetime(2026, 12, 8, 23, tzinfo=UTC) + timedelta(hours=h): 500.0 for h in range(24)}
    assert [d.day for d in aggregate_days(hours)] == [date(2026, 12, 9)]

    regional.use(regional.resolve({"time_zone": "Pacific/Auckland"}))
    assert local_midnight_utc(date(2026, 12, 10)) == datetime(2026, 12, 9, 11, tzinfo=UTC)
    assert window_start(1, now) == datetime(2026, 12, 9, 11, tzinfo=UTC)
    assert aggregate_days(hours) == []  # not one whole Auckland day


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("key", "value", "message"), [
    ("time_zone", "Europe/Nowhere", "'Europe/Nowhere' is not a known time zone"),
    ("currency", "EURO", "'EURO' is not an ISO 4217 currency code"),
    ("country", "XX", "'XX' is not an ISO 3166 country code"),
    ("language", "de", "must be one of en"),
    ("distance_unit", "miles", "must be one of km, mi"),
])
def test_invalid_values_are_rejected_readably(key: str, value: str, message: str) -> None:
    errors = validate_sections({"regional": {key: value}})
    assert len(errors) == 1
    assert errors[0].startswith(f"regional: {key}") and message in errors[0], errors


def test_any_iso_currency_and_zone_is_accepted() -> None:
    # USD is not offered by name, US/Eastern is an alias: both are valid.
    assert validate_sections({"regional": {"currency": "USD", "time_zone": "US/Eastern",
                                           "country": "CH", "temperature_unit": "°F"}}) == []


# ---------------------------------------------------------------------------
# Migration: the time zones of cars and time-of-use tariffs
# ---------------------------------------------------------------------------


def _config(cars: list[str | None], tariff: str | None = None, site: str | None = None) -> str:
    lines = []
    if site:
        lines += ["regional:", f"  time_zone: {site}"]
    lines.append("devices:")
    for i, zone in enumerate(cars, 1):
        lines += [f"  car{i}:", "    category: vehicle", "    type: homeassistant_vehicle",
                  "    params:", "      capacity_kwh: 60"]
        if zone:
            lines.append(f"      timezone: {zone}")
    if tariff:
        lines += ["tariffs:", "  daynight:", "    type: time_of_use", f"    timezone: {tariff}",
                  "    periods: [{name: std, price_per_kwh: 0.3, default: true}]"]
    return "\n".join(lines) + "\n"


def _migrated(text: str) -> tuple[dict, list[str]]:
    new_text, notes = migrate_document(text)
    raw = yaml.safe_load(new_text)
    assert "timezone" not in str(raw), new_text
    assert migrate_document(new_text) == (new_text, [])    # idempotent
    return raw, notes


def test_a_cars_zone_becomes_the_site_zone() -> None:
    raw, notes = _migrated(_config(["Europe/Zurich"]))
    assert raw["regional"] == {"time_zone": "Europe/Zurich"}
    assert raw["devices"]["car1"]["params"] == {"capacity_kwh": 60}
    assert notes == ["the time zone Europe/Zurich of car 'car1' is now the installation's "
                     "time zone (regional: time_zone)"]


def test_a_site_zone_that_is_set_stays_and_other_zones_are_reported() -> None:
    raw, notes = _migrated(_config(["Europe/Zurich"], tariff="Europe/Lisbon", site="Europe/Paris"))
    assert raw["regional"] == {"time_zone": "Europe/Paris"}
    assert notes == [
        "car 'car1': its own time zone Europe/Zurich was removed; Europe/Paris applies to it now",
        "tariff 'daynight': its own time zone Europe/Lisbon was removed; Europe/Paris applies "
        "to it now",
    ]


def test_with_two_cars_the_first_cars_zone_wins() -> None:
    raw, notes = _migrated(_config(["Europe/Oslo", "Europe/Helsinki"]))
    assert raw["regional"] == {"time_zone": "Europe/Oslo"}
    assert notes[1] == ("car 'car2': its own time zone Europe/Helsinki was removed; "
                        "Europe/Oslo applies to it now")


def test_without_a_car_the_tariffs_zone_moves() -> None:
    raw, notes = _migrated(_config([], tariff="Europe/Warsaw"))
    assert raw["regional"] == {"time_zone": "Europe/Warsaw"}
    assert notes == ["the time zone Europe/Warsaw of tariff 'daynight' is now the "
                     "installation's time zone (regional: time_zone)"]


def test_default_zones_are_dropped_quietly() -> None:
    raw, notes = _migrated(_config(["Europe/Berlin", None], tariff="Europe/Berlin"))
    assert "regional" not in raw
    assert len(notes) == 1 and "anyway" in notes[0]     # the file is rewritten all the same


def test_the_loader_reads_the_old_form_in_memory() -> None:
    raw, notes = migrate(yaml.safe_load(_config(["Europe/Zurich"], tariff="Europe/Zurich")))
    assert raw["regional"] == {"time_zone": "Europe/Zurich"}
    assert "timezone" not in raw["tariffs"]["daynight"]
    assert len(notes) == 1
    assert migrate(yaml.safe_load(_config([None]))) == (yaml.safe_load(_config([None])), [])


# ---------------------------------------------------------------------------
# A running application with Home Assistant
# ---------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _start(tmp_path: Path, monkeypatch, ha_url: str, regional_section: str = "",
                 *, reachable: bool = True) -> tuple[Application, httpx.AsyncClient]:
    """The app on *ha_url*.  Reads wait for the websocket's first sync (it comes
    at once, the long limit is for a busy machine); with nobody listening
    (``reachable=False``) they give up after a moment, as Home Assistant's
    absence is what the test is about."""
    monkeypatch.setenv("NORNWATT_PORT", str(_free_port()))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.setattr(client_mod, "_STARTUP_WAIT_S", 30.0 if reachable else 0.3)
    config = tmp_path / "config.yaml"
    config.write_text(dedent(f"""\
        backends:
          homeassistant: {{url: "{ha_url}", token: token}}
        """) + regional_section)
    app = Application(config_path=config, db_path=tmp_path / "data" / "history.db")
    await app.start()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app._api, client=("127.0.0.1", 1)),
                               base_url="http://test")
    return app, client


async def _regional(client: httpx.AsyncClient) -> dict[str, tuple[str | None, str]]:
    body = (await client.get("/api/regional")).json()
    return {k: (v["value"], v["source"]) for k, v in body["settings"].items()}


async def test_home_assistants_values_apply_and_are_kept(tmp_path, monkeypatch) -> None:
    async with FakeHAWebSocketServer({}) as server:
        server.core_config = LONDON
        app, client = await _start(tmp_path, monkeypatch, server.url)
        try:
            await until(lambda: regional.current().time_zone == "Europe/London")
            values = await _regional(client)
            assert values["time_zone"] == ("Europe/London", "homeassistant")
            assert values["currency"] == ("GBP", "homeassistant")
            assert values["distance_unit"] == ("mi", "homeassistant")
            schema = (await client.get("/api/config/schema")).json()
            fields = next(s for s in schema["sections"] if s["name"] == "regional")["fields"]
            assert fields["time_zone"]["default"] == "Europe/London"
            assert fields["time_zone"]["default_note"] == "Europe/London, from Home Assistant"
        finally:
            await client.aclose()
            await app.stop()

    # Home Assistant is gone: the kept values apply, not the fallbacks.
    regional.use(regional.resolve(None))
    app, client = await _start(tmp_path, monkeypatch, f"http://127.0.0.1:{_free_port()}", reachable=False)
    try:
        values = await _regional(client)
        assert values["time_zone"] == ("Europe/London", "homeassistant")
        assert values["currency"] == ("GBP", "homeassistant")
        assert (await client.get("/api/regional")).json()["homeassistant"]["live"] is False
    finally:
        await client.aclose()
        await app.stop()


async def test_a_configured_value_overrides_home_assistant(tmp_path, monkeypatch) -> None:
    async with FakeHAWebSocketServer({}) as server:
        server.core_config = LONDON
        app, client = await _start(tmp_path, monkeypatch, server.url,
                                   "regional:\n  currency: EUR\n  time_zone: Europe/Dublin\n")
        try:
            await until(lambda: regional.current().value("country") == "GB")
            values = await _regional(client)
            assert values["time_zone"] == ("Europe/Dublin", "configured")
            assert values["currency"] == ("EUR", "configured")
            assert values["country"] == ("GB", "homeassistant")
            body = (await client.get("/api/regional")).json()
            assert body["settings"]["currency"]["inherited"] == {"value": "GBP",
                                                                 "source": "homeassistant"}
        finally:
            await client.aclose()
            await app.stop()


async def test_a_new_currency_from_home_assistant_rebuilds_the_runtime(tmp_path, monkeypatch) -> None:
    async with FakeHAWebSocketServer({}) as server:
        server.core_config = LONDON
        app, client = await _start(tmp_path, monkeypatch, server.url)
        try:
            await until(lambda: regional.current().currency == "GBP")
            # The new time zone's reload.
            await until(lambda: not app._reloading)
            reloads: list[str] = []

            async def reload_config() -> None:
                reloads.append(regional.current().currency)

            monkeypatch.setattr(app, "reload_config", reload_config)
            await app._apply_ha_regional(dict(app._regional_ha or {}))
            assert reloads == []
            await app._apply_ha_regional({**(app._regional_ha or {}), "currency": "SEK"})
            assert reloads == ["SEK"]
        finally:
            await client.aclose()
            await app.stop()
