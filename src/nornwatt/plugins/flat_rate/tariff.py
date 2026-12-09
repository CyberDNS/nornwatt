"""FlatRateTariff — constant price, no time-of-use variation.

Use cases
---------
- A fixed purchase price (``direction: import``, the default).
- A fixed feed-in payment (``direction: export``), e.g. the EEG feed-in tariff.
- Wärmepumpentarif (heat-pump tariff) — a fixed off-peak price granted
  by the utility for heat-pump circuits metered separately (Messkonzept 8).
- Baseline price for testing and simulation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ...core.models import TariffPoint


class FlatRateTariff:
    """A ``TariffModel`` that returns the same price at every moment.

    Implements the ``TariffModel`` protocol structurally (no inheritance).

    Parameters
    ----------
    tariff_id:
        Stable identifier, e.g. ``"household"`` or ``"feed_in"``.
    price_eur_per_kwh:
        The price in EUR/kWh: paid per kWh drawn (purchase tariff) or received
        per kWh fed in (feed-in tariff).
    direction:
        ``"import"`` or ``"export"``.
    """

    def __init__(
        self,
        tariff_id: str,
        price_eur_per_kwh: float = 0.0,
        direction: str = "import",
    ) -> None:
        self._tariff_id = tariff_id
        self._price = price_eur_per_kwh
        self.direction = direction

    @property
    def tariff_id(self) -> str:
        return self._tariff_id

    async def price_at(self, dt: datetime) -> float:
        return self._price

    async def price_schedule(self, horizon: timedelta) -> list[TariffPoint]:
        """Return hourly price points for the full *horizon*."""
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        hours = int(horizon.total_seconds() / 3600) + 1
        return [
            TariffPoint(timestamp=now + timedelta(hours=i), price_eur_per_kwh=self._price)
            for i in range(hours)
        ]
