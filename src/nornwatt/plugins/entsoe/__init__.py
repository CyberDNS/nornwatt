"""entsoe plugin — day-ahead spot price from the ENTSO-E Transparency Platform.

Covers dynamic electricity tariffs anywhere in the European day-ahead market:
the spot price of the bidding zone plus a formula for supplier markup, grid
fees, taxes and VAT.  Needs a free API token: register at
https://transparency.entsoe.eu, then ask for "Restful API access" (email to
transparency@entsoe.eu, subject "Restful API access"); the token is shown
under "My Account Settings" once granted.

Example config::

    tariffs:
      household:
        type: entsoe
        zone: DE-LU
        token: !secret entsoe_token
        formula:
          markup_eur_per_kwh: 0.025     # supplier margin
          grid_fee_eur_per_kwh: 0.09
          taxes_eur_per_kwh: 0.04       # levies, electricity tax
          vat: 0.19                     # applied to the sum, spot included
      feed_in:
        type: entsoe
        direction: export               # a feed-in tariff
        zone: DE-LU
        token: !secret entsoe_token
        factor: 1.0                     # spot × factor + offset
        offset_eur_per_kwh: -0.01

Purchase price = (spot + markup + grid fee + taxes) × (1 + vat); feed-in
price = spot × factor + offset; see ``tariff`` for the details.
Time-variable grid fees go on top with a ``time_of_use`` tariff whose
``base:`` is this tariff.

``type: solar_market_value`` is a feed-in tariff paid at the month's solar
market value (spot price weighted by the zone's solar generation), estimated
from the same data; see ``solar_value``.
"""

from __future__ import annotations

import logging
from typing import Any

from ...core.device_model import ParamSpec
from ...core.plugin_registry import BuildContext, PluginRegistry
from .api import ZONES, zone_eic

_log = logging.getLogger(__name__)

_FORMULA = ParamSpec(dict, label="Price formula", when={"direction": "import"}, fields={
    "markup_eur_per_kwh": ParamSpec(float, default=0.0, label="Supplier markup (€/kWh)",
                                    description="What your supplier adds to every kWh, before "
                                                "VAT. It is in your contract"),
    "grid_fee_eur_per_kwh": ParamSpec(float, default=0.0, label="Grid fee (€/kWh)",
                                      description="Grid charge for every kWh, before VAT, from "
                                                  "your bill"),
    "taxes_eur_per_kwh": ParamSpec(float, default=0.0, label="Taxes and levies (€/kWh)",
                                   description="Electricity tax and levies for every kWh, "
                                               "before VAT, from your bill"),
    "vat": ParamSpec(float, default=0.0, minimum=0, maximum=1, label="VAT",
                     description="As a fraction (0.19 = 19 %). It is applied to the spot price "
                                 "and the three amounts above"),
}, description="What is added to the spot price: price = (spot + markup + grid fee + taxes) "
               "× (1 + VAT)")

_EXPORT = {"direction": "export"}

_FEED_IN = {
    "factor": ParamSpec(float, default=1.0, label="Share of the spot price", when=_EXPORT,
                        description="The feed-in price is the spot price times this, plus the "
                                    "offset. 1.0 is the full spot price"),
    "offset_eur_per_kwh": ParamSpec(float, default=0.0, label="Offset (€/kWh)", when=_EXPORT,
                                    description="Added to the feed-in price. A fee is "
                                                "negative, e.g. -0.01 for a marketing fee"),
}


_ZONE = ParamSpec(str, required=True, choices=tuple(ZONES), label="Bidding zone",
                  choice_labels={k: name if name.endswith(f"({k})") else f"{name} ({k})"
                                 for k, (_, name) in ZONES.items()},
                  description="The market area your grid connection is in")
_TOKEN = ParamSpec(str, required=True, secret=True, label="ENTSO-E API token",
                   description="Free security token of your account at "
                               "transparency.entsoe.eu. Ask their support for "
                               "Restful API access first")
_API_URL = ParamSpec(str, advanced=True, label="ENTSO-E API URL", description="Tests only")


def register(registry: PluginRegistry) -> None:
    registry.register_tariff(
        "entsoe", _build_tariff,
        title="Day-ahead spot price (ENTSO-E)",
        description="Spot price of your bidding zone from ENTSO-E, plus markup, grid fees, "
                    "taxes and VAT. Works for any dynamic tariff in Europe. As a feed-in "
                    "tariff: the spot price times a factor plus an offset.",
        directions=("import", "export"),
        settings={
            "zone": _ZONE,
            "token": _TOKEN,
            "formula": _FORMULA,
            **_FEED_IN,
            "api_url": _API_URL,
        },
    )
    registry.register_tariff(
        "solar_market_value", _build_solar_value_tariff,
        title="Solar market value (ENTSO-E)",
        description="Feed-in paid at the monthly market value of solar power: this month's "
                    "spot price weighted by the solar output of your bidding zone, worked out "
                    "from ENTSO-E data and updated automatically. Early in the month, the last "
                    "30 days are used.",
        directions=("export",),
        settings={
            "zone": _ZONE,
            "token": _TOKEN,
            "factor": ParamSpec(float, default=1.0, label="Share of the market value",
                                description="The feed-in price is the solar market value "
                                            "times this, plus the offset. 1.0 is the full "
                                            "value"),
            "offset_eur_per_kwh": ParamSpec(float, default=0.0, label="Offset (€/kWh)",
                                            description="Added to the feed-in price. A fee is "
                                                        "negative, e.g. -0.004 for a "
                                                        "marketing fee"),
            "no_payment_at_negative_prices": ParamSpec(
                bool, default=False, label="No payment at negative spot prices",
                description="Feed-in pays nothing in quarter hours with a negative spot "
                            "price, so the plan stores or curtails then. In Germany this "
                            "applies to systems commissioned from 25 February 2025 on"),
            "api_url": _API_URL,
        },
    )


def _float(d: dict[str, Any], key: str, default: float) -> float:
    v = d.get(key)
    return default if v in (None, "") else float(v)


def _build_tariff(tariff_id: str, cfg: dict[str, Any], ctx: BuildContext) -> object | None:
    from .api import get_api
    from .history import get_history
    from .tariff import EntsoeTariff, FeedIn, Formula

    token = str(cfg.get("token") or "").strip()
    if not token:
        _log.warning("Tariff %r (entsoe): 'token' is required — skipping", tariff_id)
        return None
    zone = str(cfg.get("zone") or "").strip().upper()
    eic = zone_eic(zone)
    if eic is None:
        _log.warning("Tariff %r (entsoe): unknown bidding zone %r — skipping",
                     tariff_id, cfg.get("zone"))
        return None
    f = cfg.get("formula") or {}
    feed_in = None
    if cfg.get("direction") == "export":
        feed_in = FeedIn(factor=_float(cfg, "factor", 1.0),
                         offset_eur_per_kwh=_float(cfg, "offset_eur_per_kwh", 0.0))
    api_url = str(cfg.get("api_url") or "").strip() or None
    return EntsoeTariff(
        tariff_id=tariff_id,
        api=get_api(token, eic, api_url),
        history=get_history(token, eic, zone, ctx.data_dir, api_url),
        formula=Formula(
            markup_eur_per_kwh=_float(f, "markup_eur_per_kwh", 0.0),
            grid_fee_eur_per_kwh=_float(f, "grid_fee_eur_per_kwh", 0.0),
            taxes_eur_per_kwh=_float(f, "taxes_eur_per_kwh", 0.0),
            vat=_float(f, "vat", 0.0),
        ),
        feed_in=feed_in,
    )


def _build_solar_value_tariff(tariff_id: str, cfg: dict[str, Any],
                              ctx: BuildContext) -> object | None:
    from .api import get_api
    from .history import get_history
    from .solar_value import SolarMarketValueTariff
    from .tariff import EntsoeTariff, FeedIn

    token = str(cfg.get("token") or "").strip()
    if not token:
        _log.warning("Tariff %r (solar_market_value): 'token' is required — skipping", tariff_id)
        return None
    zone = str(cfg.get("zone") or "").strip().upper()
    eic = zone_eic(zone)
    if eic is None:
        _log.warning("Tariff %r (solar_market_value): unknown bidding zone %r — skipping",
                     tariff_id, cfg.get("zone"))
        return None
    api_url = str(cfg.get("api_url") or "").strip() or None
    spot = EntsoeTariff(
        tariff_id=tariff_id,
        api=get_api(token, eic, api_url),
        history=get_history(token, eic, zone, ctx.data_dir, api_url),
        feed_in=FeedIn(),
    )
    return SolarMarketValueTariff(
        tariff_id, spot,
        factor=_float(cfg, "factor", 1.0),
        offset_eur_per_kwh=_float(cfg, "offset_eur_per_kwh", 0.0),
        no_payment_at_negative_prices=bool(cfg.get("no_payment_at_negative_prices")),
    )
