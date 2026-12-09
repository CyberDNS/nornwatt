"""flat_rate plugin — a constant price per kWh, as purchase or feed-in tariff."""

from __future__ import annotations

from typing import Any

from ...core.device_model import ParamSpec
from ...core.plugin_registry import BuildContext, PluginRegistry


def register(registry: PluginRegistry) -> None:
    registry.register_tariff(
        "flat_rate", _build_tariff,
        title="Fixed price",
        description="Constant price per kWh.",
        directions=("import", "export"),
        settings={
            "price_eur_per_kwh": ParamSpec(float, minimum=0, default=0.0, label="Price (€/kWh)",
                                           description="Purchase tariff: what you pay for every "
                                                       "kWh drawn from the grid, all included. "
                                                       "Feed-in tariff: what you receive for "
                                                       "every kWh fed in"),
        },
    )


def _build_tariff(tariff_id: str, cfg: dict[str, Any], ctx: BuildContext) -> object:
    from .tariff import FlatRateTariff
    return FlatRateTariff(
        tariff_id=tariff_id,
        price_eur_per_kwh=float(cfg.get("price_eur_per_kwh") or 0.0),
        direction=str(cfg.get("direction") or "import"),
    )
