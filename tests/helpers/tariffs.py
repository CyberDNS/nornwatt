"""Tariffs for optimizer tests: a purchase and a feed-in tariff."""

from __future__ import annotations

from typing import Any

from nornwatt.plugins.flat_rate.tariff import FlatRateTariff


def site_tariffs(import_price: float, export_price: float) -> dict[str, Any]:
    """``tariffs`` and ``feed_in_tariff_id`` of an ``OptimizationContext``: a
    flat purchase tariff ``grid`` and a flat feed-in tariff ``feed_in``."""
    return {
        "tariffs": {
            "grid": FlatRateTariff("grid", import_price),
            "feed_in": FlatRateTariff("feed_in", export_price, direction="export"),
        },
        "feed_in_tariff_id": "feed_in",
    }
