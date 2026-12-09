"""learned_price plugin — spot price forecast beyond the published days.

The day-ahead prices are published for today and, from about 13:00, for
tomorrow.  For the days after them this forecast estimates the **spot price
of the bidding zone**, learned from its price history and from the residual
load (load − wind − solar) that weather forecasts imply.  Every tariff that
follows the spot price (ENTSO-E, Tibber, …) gets its estimated prices from
it: the relation between its published prices and the spot price is applied
to the estimates.  Published prices always win; estimated prices stay flagged
as estimated.

Example config::

    forecasts:
      spot_price:
        type: learned_price
        zone: DE-LU
        token: !secret entsoe_token     # the same token as an ENTSO-E tariff
        # max_lead_days: 4              # days estimated after the published ones
        # history_days: 730

The model with weather needs weather points for the zone; they are defined
for DE-LU.  For any other zone the estimate is the mean of the last week's
prices per time of day (also used until enough history is there).

Data: prices and load, wind and solar forecasts from the ENTSO-E Transparency
Platform (free token), weather forecasts from https://open-meteo.com (free
for non-commercial use, no account).  The first start fetches the history,
which takes a few minutes; it is shared with ENTSO-E tariffs of the same zone
and token (``entsoe/history.py``).
"""

from __future__ import annotations

import logging
from typing import Any

from ...core.device_model import ParamSpec
from ...core.plugin_registry import BuildContext, PluginRegistry
from ..entsoe.api import ZONES, zone_eic

_log = logging.getLogger(__name__)


def register(registry: PluginRegistry) -> None:
    registry.register_forecast(
        "learned_price", _build,
        title="Learned from history (spot price)",
        description="Spot price of the days after the published day-ahead prices, learned from "
                    "the price history and weather forecasts.",
        scopes=("system",),
        settings={
            "zone": ParamSpec(str, required=True, choices=tuple(ZONES), label="Bidding zone",
                              description="Bidding zone whose spot price is estimated. The model "
                                          "with weather forecasts is available for DE-LU; other "
                                          "zones use the mean of the last week's prices"),
            "token": ParamSpec(str, required=True, secret=True, label="ENTSO-E API token",
                               description="Free security token of your account at "
                                           "transparency.entsoe.eu, the same as for an ENTSO-E "
                                           "tariff"),
            "max_lead_days": ParamSpec(int, minimum=1, maximum=6, default=4, advanced=True,
                                       label="Days estimated",
                                       description="How many days after the last published day "
                                                   "are estimated"),
            "history_days": ParamSpec(int, minimum=90, default=730, advanced=True,
                                      description="Days of history the forecast is learned "
                                                  "from"),
            "min_days": ParamSpec(int, minimum=14, default=60, advanced=True,
                                  label="Days needed",
                                  description="Days of history needed before the learned "
                                              "forecast is used"),
            "refit_interval_h": ParamSpec(float, minimum=1, default=24, advanced=True,
                                          description="Hours between two refits, when the "
                                                      "forecast is learned again from the "
                                                      "history"),
            "api_url": ParamSpec(str, advanced=True, label="ENTSO-E API URL",
                                 description="Tests only"),
            "forecast_url": ParamSpec(str, advanced=True, description="Tests only"),
            "previous_runs_url": ParamSpec(str, advanced=True, description="Tests only"),
        },
    )


def _build(forecast_id: str, cfg: dict[str, Any], ctx: BuildContext) -> object | None:
    from ..entsoe.history import get_history
    from .forecast import LearnedPriceForecast
    from .weather import ZoneWeather
    from .zones import ZONE_SPECS

    zone = str(cfg.get("zone") or "").strip().upper()
    eic = zone_eic(zone)
    token = str(cfg.get("token") or "").strip()
    if eic is None or not token:
        _log.warning("Forecast %r (learned_price): 'zone' (one of the ENTSO-E bidding zones) and "
                     "'token' are required — skipping", forecast_id)
        return None
    spec = ZONE_SPECS.get(zone)
    if spec is None:
        _log.info("Forecast %r (learned_price): no weather points for %s — estimating with the "
                  "mean of the last week's prices", forecast_id, zone)
    weather = None
    if spec is not None:
        weather = ZoneWeather(
            spec,
            forecast_url=str(cfg.get("forecast_url") or "").strip() or None,
            previous_runs_url=str(cfg.get("previous_runs_url") or "").strip() or None,
        )
    market = get_history(token, eic, zone, ctx.data_dir,
                         str(cfg.get("api_url") or "").strip() or None)
    return LearnedPriceForecast(
        forecast_id, zone=zone, market=market, spec=spec, weather=weather,
        history_days=int(cfg.get("history_days", 730)),
        max_lead=int(cfg.get("max_lead_days", 4)),
        refit_interval_h=float(cfg.get("refit_interval_h", 24)),
        min_days=int(cfg.get("min_days", 60)),
        data_dir=ctx.data_dir / "learned_models" if ctx.data_dir is not None else None,
    )
