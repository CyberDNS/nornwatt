"""Migration of configs from before purchase and feed-in tariffs were separate
(``config/migrate``)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from textwrap import dedent

import pytest
import yaml

from nornwatt.config.migrate import migrate, migrate_document
from nornwatt.config.store import BACKUP_DIR, ConfigDocument
from nornwatt.config.yaml import YamlConfigLoader
from nornwatt.core.tariff import feed_in_schedule
from nornwatt.loader.device_loader import build, validate_plugins

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "tariff_migration"
EXPECTED = json.loads((FIXTURES / "expected.json").read_text())


def _migrated(text: str) -> dict:
    raw, notes = migrate(yaml.safe_load(dedent(text)))
    assert notes
    return raw


def _devices(raw: dict) -> dict:
    devices = raw["devices"]
    return {d["id"]: d for d in devices} if isinstance(devices, list) else devices


# ---------------------------------------------------------------------------
# Same prices as before: the legacy configs against what the old code made of them
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(EXPECTED))
async def test_same_tariffs_and_feed_in_prices_as_before(name: str) -> None:
    expected = EXPECTED[name]
    cfg = YamlConfigLoader(FIXTURES / f"{name}.yaml").load()
    validate_plugins(cfg.devices, cfg.tariffs)
    resolution = cfg.tariff_resolution()
    assert cfg.default_tariff_id == expected["default_tariff"]
    for device_id, tariff_id in expected["device_tariffs"].items():
        if device_id == resolution.grid_meter_id:
            continue  # its old tariff billed nothing (the grid connection is no tariff zone)
        assert resolution.import_tariff_of(device_id) == tariff_id, device_id
    _, tariffs, _ = build(cfg)
    schedule = await feed_in_schedule(tariffs, cfg.feed_in_tariff_id, timedelta(hours=24))
    assert sorted({round(p.price_eur_per_kwh, 6) for p in schedule}) == expected["feed_in_prices"]


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_the_rewritten_file_reads_the_same(name: str, tmp_path: Path) -> None:
    text = (FIXTURES / f"{name}.yaml").read_text()
    new_text, notes = migrate_document(text)
    assert notes and new_text != text
    assert migrate_document(new_text) == (new_text, [])
    rewritten = tmp_path / "config.yaml"
    rewritten.write_text(new_text)
    before = YamlConfigLoader(FIXTURES / f"{name}.yaml").load()
    after = YamlConfigLoader(rewritten).load()
    assert after.tariffs == before.tariffs
    assert {d: s.to_dict() for d, s in after.devices.items()} == \
        {d: s.to_dict() for d, s in before.devices.items()}
    assert (after.default_tariff_id, after.feed_in_tariff_id) == \
        (before.default_tariff_id, before.feed_in_tariff_id)


# ---------------------------------------------------------------------------
# The steps, one case each
# ---------------------------------------------------------------------------


def test_flat_rate_with_both_prices_is_split() -> None:
    raw = _migrated("""\
        tariffs:
          grid: {type: flat_rate, import_price_eur_per_kwh: 0.3, export_price_eur_per_kwh: 0.08,
                 default: true}
        devices:
          - {id: m, category: meter, type: tasmota, tariff: grid}
    """)
    assert raw["tariffs"] == {
        "grid": {"type": "flat_rate", "price_eur_per_kwh": 0.3},
        "grid_feed_in": {"type": "flat_rate", "direction": "export", "price_eur_per_kwh": 0.08},
    }
    assert _devices(raw)["m"] == {"id": "m", "category": "meter", "type": "tasmota",
                                  "import_tariff": "grid", "default": True,
                                  "export_tariff": "grid_feed_in"}


def test_feed_in_only_tariff_on_the_grid_meter_is_converted_in_place() -> None:
    raw = _migrated("""\
        tariffs:
          grid: {type: flat_rate, export_price_eur_per_kwh: 0.082}
          household: {type: flat_rate, import_price_eur_per_kwh: 0.3, default: true}
        devices:
          - {id: m, category: meter, type: tasmota, tariff: grid}
    """)
    assert raw["tariffs"]["grid"] == {"type": "flat_rate", "direction": "export",
                                      "price_eur_per_kwh": 0.082}
    m = _devices(raw)["m"]
    assert (m["import_tariff"], m["export_tariff"]) == ("household", "grid")
    assert "tariff" not in m


def test_without_a_default_the_first_tariff_that_is_not_feed_in_only_is_the_default() -> None:
    raw = _migrated("""\
        tariffs:
          export_tariff: {type: flat_rate, export_price_eur_per_kwh: 0.082}
          household: {type: flat_rate, import_price_eur_per_kwh: 0.3}
        devices:
          - {id: m, category: meter, type: tasmota, tariff: export_tariff}
    """)
    assert _devices(raw)["m"]["import_tariff"] == "household"
    assert _devices(raw)["m"]["export_tariff"] == "export_tariff"


def test_sub_meter_tariff_becomes_its_purchase_tariff_and_the_default_meter() -> None:
    raw = _migrated("""\
        tariffs:
          household: {type: flat_rate, import_price_eur_per_kwh: 0.3, default: true}
          heat: {type: flat_rate, import_price_eur_per_kwh: 0.2}
        devices:
          - {id: grid, category: meter, type: tasmota}
          - {id: hp_circuit, category: meter, type: tasmota, metered_by: grid, tariff: heat}
          - {id: house, category: meter, type: tasmota, metered_by: grid, tariff: household}
    """)
    devices = _devices(raw)
    assert devices["hp_circuit"]["import_tariff"] == "heat"
    assert devices["house"]["import_tariff"] == "household"
    assert devices["house"]["default"] is True
    assert "default" not in devices["grid"] and "default" not in devices["hp_circuit"]


def test_differential_consumer_on_its_own_tariff_gets_a_difference_meter() -> None:
    raw = _migrated("""\
        tariffs:
          household: {type: flat_rate, import_price_eur_per_kwh: 0.3, default: true}
          heatpump: {type: flat_rate, import_price_eur_per_kwh: 0.18}
        devices:
          - {id: grid, category: meter, type: tasmota}
          - {id: house, category: meter, type: tasmota, metered_by: grid, tariff: household}
          - id: heatpump
            category: consumer
            type: differential
            label: Heat pump
            minuend: grid
            minuend_field: extra.import_w
            subtrahend: house
            min_w: 0.0
            metered_by: grid
            tariff: heatpump
          - {id: lamp, category: consumer, type: generic_consumer}
    """)
    ids = [d["id"] for d in raw["devices"]]
    assert ids == ["grid", "house", "heatpump", "heatpump_meter", "lamp"]
    devices = _devices(raw)
    assert devices["heatpump_meter"] == {
        "id": "heatpump_meter", "category": "meter", "type": "differential",
        "label": "Heat pump meter", "minuend": "grid", "subtrahend": "house",
        "minuend_field": "extra.import_w", "min_w": 0.0, "import_tariff": "heatpump",
        "metered_by": "grid",
    }
    hp = devices["heatpump"]
    assert hp["metered_by"] == "heatpump_meter" and hp["type"] == "differential"
    assert "tariff" not in hp and "import_tariff" not in hp


def test_device_tariffs_equal_to_the_meters_go_and_others_stay_as_overrides() -> None:
    raw = _migrated("""\
        tariffs:
          household: {type: flat_rate, import_price_eur_per_kwh: 0.3, default: true}
          night: {type: flat_rate, import_price_eur_per_kwh: 0.2}
          workshop: {type: flat_rate, import_price_eur_per_kwh: 0.25}
        devices:
          - {id: grid, category: meter, type: tasmota}
          - {id: shop, category: meter, type: tasmota, metered_by: grid, tariff: workshop}
          - {id: same, category: consumer, type: generic_consumer, tariff: household}
          - {id: own, category: consumer, type: generic_consumer, tariff: night}
          - {id: saw, category: consumer, type: generic_consumer, metered_by: shop, tariff: workshop}
          - {id: lamp, category: consumer, type: generic_consumer, metered_by: shop}
    """)
    devices = _devices(raw)
    assert "tariff" not in devices["same"] and "import_tariff" not in devices["same"]
    assert devices["own"]["import_tariff"] == "night"
    assert "import_tariff" not in devices["saw"]
    # Behind the workshop meter, but billed on the default tariff before.
    assert devices["lamp"]["import_tariff"] == "household"


def test_time_of_use_without_a_base_becomes_a_fixed_feed_in() -> None:
    raw = _migrated("""\
        tariffs:
          household:
            type: time_of_use
            periods: [{name: day, price_eur_per_kwh: 0.3, default: true}]
            export_price_eur_per_kwh: 0.075
            default: true
        devices:
          - {id: grid, category: meter, type: tasmota}
    """)
    assert raw["tariffs"]["household_feed_in"] == {"type": "flat_rate", "direction": "export",
                                                   "price_eur_per_kwh": 0.075}
    assert "export_price_eur_per_kwh" not in raw["tariffs"]["household"]


def test_time_of_use_on_a_spot_base_becomes_the_bases_feed_in_plus_its_own() -> None:
    raw = _migrated("""\
        tariffs:
          household:
            type: time_of_use
            base: spot
            timezone: Europe/Berlin
            periods: [{name: std, price_eur_per_kwh: 0.0, default: true}]
            export_price_eur_per_kwh: 0.01
            default: true
          spot:
            type: entsoe
            zone: DE-LU
            token: t
            formula: {vat: 0.19}
            export: {type: spot, factor: 0.9, offset_eur_per_kwh: -0.005}
        devices:
          - {id: grid, category: meter, type: tasmota}
    """)
    tariffs = raw["tariffs"]
    assert tariffs["spot_feed_in"] == {"type": "entsoe", "direction": "export", "zone": "DE-LU",
                                       "token": "t", "factor": 0.9, "offset_eur_per_kwh": -0.005}
    assert tariffs["household_feed_in"] == {
        "type": "time_of_use", "direction": "export", "timezone": "Europe/Berlin",
        "periods": [{"name": "feed_in", "price_eur_per_kwh": 0.01, "default": True}],
        "base": "spot_feed_in",
    }
    assert "export" not in tariffs["spot"]
    assert _devices(raw)["grid"]["export_tariff"] == "household_feed_in"


def test_time_of_use_on_a_base_without_own_feed_in_takes_the_bases() -> None:
    raw = _migrated("""\
        tariffs:
          household:
            type: time_of_use
            base: spot
            periods: [{name: std, price_eur_per_kwh: 0.0, default: true}]
            default: true
          spot: {type: entsoe, zone: DE-LU, token: t, export: {type: spot}}
        devices:
          - {id: grid, category: meter, type: tasmota}
    """)
    assert _devices(raw)["grid"]["export_tariff"] == "spot_feed_in"
    assert "household_feed_in" not in raw["tariffs"]


@pytest.mark.parametrize(("export", "expected"), [
    ({"type": "spot", "factor": 1.0}, {"type": "entsoe", "direction": "export", "zone": "NL",
                                       "token": "t", "factor": 1.0}),
    ({"type": "fixed", "price_eur_per_kwh": 0.07},
     {"type": "flat_rate", "direction": "export", "price_eur_per_kwh": 0.07}),
    ({"type": "none"}, None),
])
def test_entsoe_feed_in(export: dict, expected: dict | None) -> None:
    raw, _ = migrate({
        "tariffs": {"household": {"type": "entsoe", "zone": "NL", "token": "t",
                                  "export": export, "default": True}},
        "devices": [{"id": "grid", "category": "meter", "type": "tasmota"}],
    })
    assert "export" not in raw["tariffs"]["household"]
    grid = _devices(raw)["grid"]
    if expected is None:
        assert "export_tariff" not in grid and len(raw["tariffs"]) == 1
    else:
        assert raw["tariffs"][grid["export_tariff"]] == expected


def test_without_meters_the_default_and_the_feed_in_come_first() -> None:
    raw = _migrated((FIXTURES / "no_meters.yaml").read_text())
    assert list(raw["tariffs"])[:2] == ["household", "household_feed_in"]
    assert _devices(raw)["heat"]["import_tariff"] == "heatpump"


def test_secrets_are_copied_as_references() -> None:
    raw, _ = migrate({
        "tariffs": {"household": {"type": "entsoe", "zone": "NL", "token": {"!secret": "entsoe"},
                                  "export": {"type": "spot"}, "default": True}},
        "devices": {"grid": {"category": "meter", "type": "tasmota"}},
    })
    assert raw["tariffs"]["household_feed_in"]["token"] == {"!secret": "entsoe"}


def test_a_migrated_config_is_left_as_it_is() -> None:
    raw = yaml.safe_load((FIXTURES / "mk8_export_only_grid_tariff.yaml").read_text())
    once, notes = migrate(raw)
    assert notes
    assert migrate(once) == (once, [])


def test_a_new_config_is_left_as_it_is() -> None:
    raw = {"tariffs": {"household": {"type": "flat_rate", "price_eur_per_kwh": 0.3}},
           "devices": [{"id": "grid", "category": "meter", "type": "tasmota"}]}
    assert migrate(raw) == (raw, [])


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------


def test_the_file_keeps_comments_and_secret_tags() -> None:
    text = dedent("""\
        # My house
        tariffs:
          spot:
            type: entsoe
            zone: DE-LU
            token: !secret entsoe_token   # from transparency.entsoe.eu
            export: {type: spot}
            default: true

        devices:
          - id: main_grid_meter
            category: meter
            type: tasmota
            tariff: spot
            # Hichi IR head on the main meter
            host: 127.0.0.1:9
            profile: iskra_mt175
    """)
    new_text, _ = migrate_document(text)
    assert "# My house" in new_text and "# Hichi IR head on the main meter" in new_text
    assert "token: !secret entsoe_token   # from transparency.entsoe.eu" in new_text
    doc = ConfigDocument(new_text)
    assert doc.entry("tariffs", "spot_feed_in")["token"] == {"!secret": "entsoe_token"}
    assert doc.entry("main_grid_meter")["export_tariff"] == "spot_feed_in"


def test_the_server_rewrites_the_file_once_with_a_backup(tmp_path: Path) -> None:
    from nornwatt.server import Application

    config = tmp_path / "config.yaml"
    legacy = (FIXTURES / "flat_both_directions.yaml").read_text()
    config.write_text(legacy)
    app = Application.__new__(Application)
    app._config_path = config
    app._migrate_config_file()
    assert "import_tariff: grid" in config.read_text()
    backups = list((tmp_path / BACKUP_DIR).iterdir())
    assert len(backups) == 1 and backups[0].read_text() == legacy
    # A second start finds nothing to do.
    app._migrate_config_file()
    assert len(list((tmp_path / BACKUP_DIR).iterdir())) == 1
