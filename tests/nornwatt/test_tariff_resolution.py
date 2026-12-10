"""Which tariffs a device is billed on (``core/tariff_resolution``) and the
checks of tariff references."""

from __future__ import annotations

import pytest

from nornwatt.core.device_model import DeviceConfigError, parse_devices
from nornwatt.core.tariff_resolution import TariffResolution
from nornwatt.loader.config_validation import validate_sections
from nornwatt.loader.device_loader import validate_plugins

TARIFFS = {
    "household": {"type": "flat_rate", "price_eur_per_kwh": 0.30},
    "heatpump": {"type": "flat_rate", "price_eur_per_kwh": 0.18},
    "special": {"type": "flat_rate", "price_eur_per_kwh": 0.25},
    "feed_in": {"type": "flat_rate", "direction": "export", "price_eur_per_kwh": 0.08},
    "bonus": {"type": "flat_rate", "direction": "export", "price_eur_per_kwh": 0.10},
}
_METER = {"category": "meter", "type": "tasmota", "host": "h", "profile": "iskra_mt175"}
_LOAD = {"category": "consumer", "type": "generic_consumer"}


def _resolution(devices: dict, tariffs: dict = TARIFFS) -> TariffResolution:
    return TariffResolution(parse_devices(devices), tariffs)


HOUSE = {
    "grid": {**_METER, "import_tariff": "household", "export_tariff": "feed_in"},
    "house": {**_METER, "metered_by": "grid", "default": True},
    "hp_meter": {"category": "meter", "type": "differential", "minuend": "grid",
                 "subtrahend": "house", "metered_by": "grid", "import_tariff": "heatpump"},
    "heatpump": {**_LOAD, "metered_by": "hp_meter"},
    "fridge": {**_LOAD, "metered_by": "house"},
    "car": {**_LOAD},                                        # outside the tree
    "sauna": {**_LOAD, "import_tariff": "special", "export_tariff": "bonus"},
}


def test_a_device_gets_the_tariffs_of_the_meter_it_is_behind() -> None:
    r = _resolution(HOUSE)
    assert r.import_tariff_of("heatpump") == "heatpump"
    assert r.import_tariff_of("hp_meter") == "heatpump"
    assert r.export_tariff_of("heatpump") == "feed_in"       # up the chain to the grid
    assert r.import_tariff_of("fridge") == "household"


def test_devices_outside_the_tree_get_the_default_meters() -> None:
    devices = {**HOUSE, "house": {**HOUSE["house"], "import_tariff": "special"}}
    r = _resolution(devices)
    assert r.default_meter_id == "house"
    assert r.import_tariff_of("car") == "special"
    assert r.site_import_tariff == "special"
    assert r.feed_in_tariff == "feed_in"


def test_an_override_wins() -> None:
    r = _resolution(HOUSE)
    assert (r.import_tariff_of("sauna"), r.export_tariff_of("sauna")) == ("special", "bonus")
    assert r.feed_in_tariff == "feed_in"                      # the site's stays


def test_without_a_default_flag_the_grid_meter_is_the_default() -> None:
    devices = {k: {kk: vv for kk, vv in v.items() if kk != "default"} for k, v in HOUSE.items()}
    r = _resolution(devices)
    assert r.default_meter_id == "grid"
    assert r.import_tariff_of("car") == "household"


def test_without_meters_the_first_tariff_of_each_direction() -> None:
    r = _resolution({"car": _LOAD, "sauna": {**_LOAD, "import_tariff": "special"}})
    assert (r.site_import_tariff, r.feed_in_tariff) == ("household", "feed_in")
    assert r.import_tariff_of("car") == "household"
    assert r.import_tariff_of("sauna") == "special"


def test_without_feed_in_tariffs_nothing_is_paid() -> None:
    tariffs = {k: v for k, v in TARIFFS.items() if v.get("direction") != "export"}
    r = _resolution({"grid": {**_METER, "import_tariff": "household"}}, tariffs)
    assert r.feed_in_tariff is None


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def test_references_must_name_a_tariff_of_their_direction() -> None:
    specs = parse_devices({
        "grid": {**_METER, "import_tariff": "feed_in", "export_tariff": "household"},
        "car": {**_LOAD, "import_tariff": "missing"},
    })
    with pytest.raises(DeviceConfigError) as exc:
        validate_plugins(specs, TARIFFS)
    errors = "\n".join(exc.value.errors)
    assert ("device 'grid': import_tariff 'feed_in' is a feed-in tariff, expected a purchase "
            "tariff") in errors
    assert ("device 'grid': export_tariff 'household' is a purchase tariff, expected a feed-in "
            "tariff") in errors
    assert "device 'car': import_tariff 'missing' is not a configured purchase tariff" in errors


def test_old_tariff_key_and_default_on_other_devices_are_refused() -> None:
    with pytest.raises(DeviceConfigError) as exc:
        parse_devices({"car": {**_LOAD, "tariff": "household", "default": True}})
    errors = "\n".join(exc.value.errors)
    assert "'tariff:' was replaced by 'import_tariff:'" in errors
    assert "'default:' is only for meters" in errors


def test_only_one_default_meter() -> None:
    with pytest.raises(DeviceConfigError, match="only one meter can be the default meter"):
        parse_devices({"grid": {**_METER, "default": True},
                       "house": {**_METER, "metered_by": "grid", "default": True}})


def test_a_type_only_offers_its_directions() -> None:
    errors = validate_sections({"tariffs": {
        "tibber_in": {"type": "tibber", "token": "t", "direction": "export"},
    }})
    assert errors == [("tariffs: tibber_in: type 'tibber' cannot be a feed-in tariff "
                       "(only a purchase tariff)")]


def test_a_solar_market_value_is_a_meter_s_export_tariff_only() -> None:
    tariffs = {**TARIFFS, "market_value": {"type": "solar_market_value", "direction": "export",
                                           "zone": "DE-LU", "token": "t"}}
    validate_plugins(parse_devices({
        "grid": {**_METER, "import_tariff": "household", "export_tariff": "market_value"},
    }), tariffs)
    with pytest.raises(DeviceConfigError, match="import_tariff 'market_value' is a feed-in"):
        validate_plugins(parse_devices({
            "grid": {**_METER, "import_tariff": "market_value"},
        }), tariffs)


def test_power_charges_belong_to_the_site_purchase_tariff() -> None:
    pc = [{"type": "monthly_peak", "eur_per_kw_month": 4.2}]
    tariffs = {**TARIFFS, "heatpump": {**TARIFFS["heatpump"], "power_charges": pc}}
    specs = parse_devices({"grid": {**_METER, "import_tariff": "household"}})
    with pytest.raises(DeviceConfigError, match="tariffs: heatpump: power_charges: only the "
                                                "purchase tariff of the default meter"):
        validate_plugins(specs, tariffs)
    validate_plugins(parse_devices({"grid": {**_METER, "import_tariff": "heatpump"}}), tariffs)


def test_energy_dashboard_tariff_must_be_a_purchase_tariff() -> None:
    errors = validate_sections({"tariffs": TARIFFS,
                                "energy_dashboard": {"import_consumers": True,
                                                     "tariff": "feed_in"}})
    assert ("energy_dashboard: tariff 'feed_in' is a feed-in tariff, expected a purchase tariff"
            in errors)
