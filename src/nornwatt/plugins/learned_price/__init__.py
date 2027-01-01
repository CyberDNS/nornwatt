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

The spot prices it learns from are ENTSO-E's, in euros: in an installation
with another currency (``core/regional``) the forecast is a config problem and
is not built (prices are never converted).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from ...core import regional
from ...core.device_model import ParamSpec
from ...core.online_services import (
    ENTSOE,
    OPEN_METEO,
    Often,
    OnlineUse,
    Sent,
    has_value,
)
from ...core.param_spec import spec_value
from ...core.plugin_registry import BuildContext, PluginRegistry, PluginUnavailable
from ..entsoe import sent_zone
from ..entsoe.api import CURRENCY, ZONES, zone_eic

_log = logging.getLogger(__name__)


SETTINGS = {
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
}


def currency_problem(currency: str) -> str | None:
    """Why the forecast cannot be used with the installation's *currency*."""
    if currency == CURRENCY:
        return None
    return (f"The learned price forecast learns from ENTSO-E's day-ahead prices, which are in "
            f"euros; this installation's currency is {currency}. Remove this forecast: "
            "without it, the prices after the published ones are estimated from the "
            "tariff's own prices of the last week.")


def _online(cfg: Mapping[str, Any]) -> list[OnlineUse]:
    from .zones import ZONE_SPECS

    if not has_value(cfg, "token"):
        return []   # not built without a token
    zone = sent_zone(cfg)
    uses = [OnlineUse(ENTSOE, "price_history", (zone, Sent("token")), Often("every", 30))]
    spec = ZONE_SPECS.get(zone.values["zone"])
    if spec is not None:
        # Fixed weather points of the zone, not the home's location.
        uses.append(OnlineUse(OPEN_METEO, "zone_weather", (Sent(
            "zone_points", {"zone": zone.values["zone"], "count": str(len(spec.points))}),),
            Often("every", 30)))
    return uses


def register(registry: PluginRegistry) -> None:
    registry.register_forecast(
        "learned_price", _build,
        title="Learned from history (spot price)",
        description="Spot price of the days after the published day-ahead prices, learned from "
                    "the price history and weather forecasts.",
        scopes=("system",),
        settings=SETTINGS,
        currency_problem=currency_problem,
        online=_online,
    )


def _build(forecast_id: str, cfg: dict[str, Any], ctx: BuildContext) -> object | None:
    from ..entsoe.history import get_history
    from ..learned.store import models_dir
    from .forecast import LearnedPriceForecast
    from .weather import ZoneWeather
    from .zones import ZONE_SPECS

    # At build time too: the currency may have changed since the file was checked.
    if why := currency_problem(regional.current().currency):
        raise PluginUnavailable(f"Forecast {forecast_id!r} (learned_price): {why}")
    zone = str(cfg.get("zone") or "").strip().upper()
    eic = zone_eic(zone)
    token = str(cfg.get("token") or "").strip()
    if eic is None or not token:
        raise PluginUnavailable(
            f"Forecast {forecast_id!r} (learned_price): 'zone' (one of the ENTSO-E bidding "
            "zones) and 'token' are required")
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
        history_days=int(spec_value(SETTINGS, cfg, "history_days")),
        max_lead=int(spec_value(SETTINGS, cfg, "max_lead_days")),
        refit_interval_h=float(spec_value(SETTINGS, cfg, "refit_interval_h")),
        min_days=int(spec_value(SETTINGS, cfg, "min_days")),
        data_dir=models_dir(ctx.data_dir),
    )
