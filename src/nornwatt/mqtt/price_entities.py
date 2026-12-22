"""The price sensor with the price curve as its attributes."""

from __future__ import annotations

from ..core import regional
from .topics import _DISC, _PRICE_ATTR_TOPIC, _PRICE_TOPIC, _SITE_DEVICE, _STATUS_TOPIC


def _price_discovery_configs() -> list[tuple[str, dict]]:
    """Current import price (with the curve as attributes) and effective price,
    in the installation's currency per kWh."""
    common = {
        "device": _SITE_DEVICE,
        "state_topic": _PRICE_TOPIC,
        "availability_topic": _STATUS_TOPIC,
        "unit_of_measurement": f"{regional.current().currency}/kWh",
        "state_class": "measurement",
        "suggested_display_precision": 3,
        "icon": "mdi:cash-clock",
    }
    return [
        (
            f"{_DISC}/sensor/nw_electricity_price/config",
            {
                **common,
                "unique_id": "nw_electricity_price",
                "name": "Electricity price",
                "value_template": "{{ value_json.price }}",
                "json_attributes_topic": _PRICE_ATTR_TOPIC,
            },
        ),
        (
            f"{_DISC}/sensor/nw_effective_electricity_price/config",
            {
                **common,
                "unique_id": "nw_effective_electricity_price",
                "name": "Effective electricity price",
                "value_template": "{{ value_json.effective }}",
            },
        ),
    ]
