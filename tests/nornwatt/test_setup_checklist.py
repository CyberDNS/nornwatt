"""The setup checklist: what an installation still lacks for a good plan."""

from __future__ import annotations

import pytest

from nornwatt.core.config import AppConfig
from nornwatt.core.device_model import DeviceCategory, DeviceSpec
from nornwatt.core.setup_checklist import missing_setup


def _cfg(*categories: str, **kwargs) -> AppConfig:
    devices = {c: DeviceSpec(id=c, category=DeviceCategory(c), type="x") for c in categories}
    return AppConfig(devices=devices, **kwargs)


PRICES = {"default_tariff_id": "a", "feed_in_tariff_id": "b"}


@pytest.mark.parametrize(("cfg", "missing"), [
    (_cfg(), []),   # the first-start page
    (_cfg("meter", default_tariff_id="a"), []),
    (_cfg("battery"), ["grid_meter", "purchase_price"]),
    (_cfg("meter", "pv", default_tariff_id="a"), ["solar_forecast", "feed_in_price"]),
    (_cfg("meter", "pv", **PRICES, forecasts={"p": {"type": "learned_price"}}), ["solar_forecast"]),
    (_cfg("meter", "pv", **PRICES, forecasts={"p": {"type": "learned_pv"}}), []),
    (_cfg("meter", "charger", **PRICES), ["car"]),
    (_cfg("meter", "vehicle", **PRICES), ["charger"]),
    (_cfg("meter", "charger", "vehicle", **PRICES), []),
])
def test_missing_setup(cfg: AppConfig, missing: list[str]) -> None:
    assert missing_setup(cfg) == missing


def test_a_meter_behind_another_is_not_the_grid_connection() -> None:
    cfg = _cfg("meter", default_tariff_id="a")
    cfg.devices["meter"].metered_by = "elsewhere"
    assert missing_setup(cfg) == ["grid_meter"]
