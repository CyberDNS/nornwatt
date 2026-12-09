"""TariffModel protocol — describes the pricing structure of an energy flow.

A tariff is a purchase tariff (``direction == "import"``: the price of a kWh
drawn from the grid) or a feed-in tariff (``"export"``: what a kWh fed in
pays).  Which tariffs a device is billed on is decided by the meters
(``core/tariff_resolution``).

``feed_in_schedule`` / ``feed_in_price_now`` are the one way to the price of
the energy fed in, for the planner, the status, the savings and the replay.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable

from .models import TariffPoint

_log = logging.getLogger(__name__)


@runtime_checkable
class TariffModel(Protocol):
    """Describes the pricing structure of the energy flowing through a device.

    Implementations can be static (flat rate, ToU schedule) or dynamic
    (live feed from Tibber, ENTSO-E, etc.).  Implementations may have a
    ``direction`` attribute (``"import"`` / ``"export"``; ``"import"`` when
    absent).
    """

    @property
    def tariff_id(self) -> str:
        """Stable identifier for this tariff, e.g. ``"tibber"`` or ``"feed_in"``."""
        ...

    async def price_at(self, dt: datetime) -> float:
        """Return the price in EUR/kWh at the given moment."""
        ...

    async def price_schedule(self, horizon: timedelta) -> list[TariffPoint]:
        """Return price points covering approximately *horizon*: the purchase
        price of a purchase tariff, the feed-in price of a feed-in tariff.

        Points are ordered by timestamp, ascending.
        """
        ...


def direction_of(tariff: object) -> str:
    """``"import"`` or ``"export"`` of a built tariff."""
    return "export" if getattr(tariff, "direction", "import") == "export" else "import"


async def feed_in_schedule(
    tariffs: Mapping[str, TariffModel], feed_in_id: str | None, horizon: timedelta,
) -> list[TariffPoint]:
    """The feed-in prices of the site's feed-in tariff *feed_in_id*, ordered
    by time; ``[]`` without one (nothing is paid)."""
    tariff = tariffs.get(feed_in_id) if feed_in_id else None
    if tariff is None:
        return []
    try:
        return sorted(await tariff.price_schedule(horizon), key=lambda p: p.timestamp)
    except Exception as exc:  # noqa: BLE001 — no price: nothing is paid
        _log.warning("Feed-in tariff %r has no prices: %s", feed_in_id, exc)
        return []


async def feed_in_price_now(
    tariffs: Mapping[str, TariffModel], feed_in_id: str | None, now: datetime | None = None,
) -> float:
    """The feed-in price (€/kWh) in force at *now* (default: now); 0.0 without one.

    Schedules may start before now (spot tariffs list the whole day), so the
    point in force now is used, not the first one.
    """
    pts = await feed_in_schedule(tariffs, feed_in_id, timedelta(hours=1))
    if not pts:
        return 0.0
    now = now or datetime.now(UTC)
    current = [p for p in pts if p.timestamp <= now]
    return (current[-1] if current else pts[0]).price_eur_per_kwh
