"""What an installation still lacks for a good plan: the setup checklist.

Nothing here is an error: Nornwatt runs without it, but plans worse or shows
less.  The UI words each item and links to where it is fixed.
"""

from __future__ import annotations

from .config import AppConfig
from .device_model import DeviceCategory

#: Forecast types that predict the production of the solar system.
SOLAR_FORECASTS = frozenset({"forecast_solar", "learned_pv"})


def missing_setup(cfg: AppConfig) -> list[str]:
    """The ids of the open items, the most important first; empty without devices
    (then the first-start page says what to do)."""
    if not cfg.devices:
        return []
    by_category = {spec.category for spec in cfg.devices.values()}
    has_grid = any(s.category is DeviceCategory.METER and not s.metered_by for s in cfg.devices.values())
    solar = DeviceCategory.PV in by_category
    out = []
    if not has_grid:
        out.append("grid_meter")
    if cfg.default_tariff_id is None:
        out.append("purchase_price")
    if solar and not any(f.get("type") in SOLAR_FORECASTS for f in cfg.forecasts.values()):
        out.append("solar_forecast")
    if solar and cfg.feed_in_tariff_id is None:
        out.append("feed_in_price")
    if DeviceCategory.CHARGER in by_category and DeviceCategory.VEHICLE not in by_category:
        out.append("car")
    if DeviceCategory.VEHICLE in by_category and DeviceCategory.CHARGER not in by_category:
        out.append("charger")
    return out
