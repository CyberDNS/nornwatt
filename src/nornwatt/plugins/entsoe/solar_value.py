"""SolarMarketValueTariff — feed-in paid at the solar market value of the month.

In some countries (e.g. Germany, Austria) feed-in is paid at the monthly
market value of solar power: the month's day-ahead spot price weighted by
the solar generation of the bidding zone.  The official value is published
only after the month ends, so this tariff estimates it from the ENTSO-E data
of the month so far::

    value = Σ (spot × solar) / Σ solar       over the quarter hours of the month so far
    price = value × factor + offset

``spot`` is the day-ahead price (EUR/kWh), ``solar`` the zone's solar
generation (measured where it is published, else the day-ahead forecast),
both from the zone's shared history (``history.py``).  Until 7 full days of
the month are known (or while the month has no solar at all), the last 30
days are used instead.  The month is a calendar month in local time.

The value is the same for every hour of the plan: with a monthly value, the
hour of feed-in does not change what it pays.  With
``no_payment_at_negative_prices`` a published quarter hour with a negative
spot price pays nothing, so the plan stores or curtails there instead.

Example, next to a fixed purchase price::

    tariffs:
      household:
        type: flat_rate
        price_eur_per_kwh: 0.32
      feed_in:
        type: solar_market_value
        direction: export
        zone: DE-LU
        token: !secret entsoe_token
        offset_eur_per_kwh: -0.004     # marketing fee
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo

from ...core.models import TariffPoint
from ...core.regional import site_zone
from .tariff import EntsoeTariff

_log = logging.getLogger(__name__)

#: The month so far counts from this many full days of the month on.
MIN_MONTH_DAYS = 7
#: What is used before: the last days.
FALLBACK_DAYS = 30
_REFRESH = timedelta(minutes=30)
_RETRY = timedelta(minutes=10)

MONTH = "month"
LAST_30_DAYS = "last_30_days"


def solar_weighted_price(
    spot: Mapping[datetime, float], solar: Mapping[datetime, float],
) -> float | None:
    """Σ(spot × solar) / Σ solar over the quarter hours that have both; None
    when there is no solar generation in them."""
    weight = total = 0.0
    for t, s in solar.items():
        p = spot.get(t)
        if p is None or s <= 0:
            continue
        weight += s
        total += p * s
    return total / weight if weight > 0 else None


def month_start(now: datetime, tz: tzinfo) -> datetime:
    """Midnight of the first day of *now*'s month in *tz*, in UTC."""
    local = now.astimezone(tz)
    return datetime(local.year, local.month, 1, tzinfo=tz).astimezone(UTC)


def pick_window(now: datetime, tz: tzinfo) -> tuple[datetime, datetime, str]:
    """``(start, end, basis)`` of the value at *now*: the month so far from
    ``MIN_MONTH_DAYS`` full days on, else the last ``FALLBACK_DAYS`` days."""
    now = now.astimezone(UTC)
    start = month_start(now, tz)
    local = now.astimezone(tz)
    full_days = local.day - 1          # the days of the month before today
    if full_days >= MIN_MONTH_DAYS:
        return start, now, MONTH
    return now - timedelta(days=FALLBACK_DAYS), now, LAST_30_DAYS


@dataclass(frozen=True)
class SolarValue:
    """The estimate and what it was computed from."""

    value_eur_per_kwh: float
    basis: str            # MONTH or LAST_30_DAYS
    start: datetime
    end: datetime
    computed_at: datetime


class SolarMarketValueTariff:
    """A feed-in ``TariffModel`` paying the estimated solar market value."""

    direction = "export"

    def __init__(
        self,
        tariff_id: str,
        spot: EntsoeTariff,
        *,
        factor: float = 1.0,
        offset_eur_per_kwh: float = 0.0,
        no_payment_at_negative_prices: bool = False,
        tz: tzinfo | None = None,
        clock=None,
    ) -> None:
        """*spot* gives the published spot prices and the zone's history
        (an ``EntsoeTariff`` on the shared API and history of the zone)."""
        self._tariff_id = tariff_id
        self._spot = spot
        self._factor = factor
        self._offset = offset_eur_per_kwh
        self._no_negative = no_payment_at_negative_prices
        self._tz = tz
        self._clock = clock or (lambda: datetime.now(UTC))
        self._value: SolarValue | None = None
        self._next: datetime | None = None
        self._warned = False

    @property
    def tariff_id(self) -> str:
        return self._tariff_id

    def _local_tz(self) -> tzinfo:
        return self._tz or site_zone()

    # ------------------------------------------------------------------ value

    async def _compute(self, now: datetime) -> SolarValue | None:
        tz = self._local_tz()
        start, end, basis = pick_window(now, tz)
        # The history is read over the longer of the two windows once, both come from it.
        lo = min(start, now - timedelta(days=FALLBACK_DAYS))
        spot, solar = await self._spot.market_history(lo, end)
        value = solar_weighted_price(
            {t: v for t, v in spot.items() if start <= t < end},
            {t: v for t, v in solar.items() if start <= t < end})
        if value is None and basis == MONTH:            # no solar this month (yet)
            start, basis = now - timedelta(days=FALLBACK_DAYS), LAST_30_DAYS
            value = solar_weighted_price(
                {t: v for t, v in spot.items() if t >= start},
                {t: v for t, v in solar.items() if t >= start})
        if value is None:
            return None
        return SolarValue(value, basis, start, end, now)

    async def value(self) -> SolarValue | None:
        """The current estimate, computed again at most every 30 minutes; the
        last one is kept when an update fails."""
        now = self._clock()
        if self._next is not None and now < self._next:
            return self._value
        try:
            fresh = await self._compute(now)
        except Exception as exc:  # noqa: BLE001 — the last value stays
            _log.warning("Tariff %r: solar market value update failed: %s",
                         self._tariff_id, exc)
            fresh = None
        if fresh is not None:
            self._value = fresh
            self._next = now + _REFRESH
            self._warned = False
            _log.debug("Tariff %r: solar market value %.4f €/kWh (%s, %s … %s)",
                       self._tariff_id, fresh.value_eur_per_kwh, fresh.basis,
                       fresh.start.isoformat(), fresh.end.isoformat())
        else:
            self._next = now + _RETRY
            if self._value is None and not self._warned:
                self._warned = True
                _log.warning("Tariff %r: no ENTSO-E data for the solar market value yet — "
                             "feed-in pays 0 until there is", self._tariff_id)
        return self._value

    def value_info(self) -> dict[str, object] | None:
        """The last estimate for logs and support dumps (None before the first)."""
        v = self._value
        if v is None:
            return None
        return {"value_eur_per_kwh": v.value_eur_per_kwh, "basis": v.basis,
                "start": v.start.isoformat(), "end": v.end.isoformat(),
                "computed_at": v.computed_at.isoformat(),
                "price_eur_per_kwh": self._price(v.value_eur_per_kwh)}

    def _price(self, value: float) -> float:
        return value * self._factor + self._offset

    async def _flat(self) -> float:
        v = await self.value()
        return 0.0 if v is None else self._price(v.value_eur_per_kwh)

    # ------------------------------------------------------------------ TariffModel

    async def price_at(self, dt: datetime) -> float:
        price = await self._flat()
        if self._no_negative:
            spot = await self._spot.spot_at(dt)
            if spot is not None and spot < 0:
                return 0.0
        return price

    async def price_schedule(self, horizon: timedelta) -> list[TariffPoint]:
        """The flat price: per published spot slot (0 where the spot price is
        negative, with the switch on), then hourly to the end of *horizon*."""
        price = await self._flat()
        now = self._clock()
        points = await self._spot.spot_points()
        out = [TariffPoint(timestamp=p.timestamp,
                           price_eur_per_kwh=0.0 if self._no_negative and p.price_eur_per_kwh < 0
                           else price)
               for p in points]
        if points:
            step = (points[-1].timestamp - points[-2].timestamp) if len(points) > 1 \
                else timedelta(hours=1)
            t = points[-1].timestamp + step
        else:
            t = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        end = now + horizon
        while t <= end:
            out.append(TariffPoint(timestamp=t, price_eur_per_kwh=price))
            t += timedelta(hours=1)
        return out
