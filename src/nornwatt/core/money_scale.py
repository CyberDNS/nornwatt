"""The magnitude of the installation's currency, for constants calibrated in euros.

Prices and money are never converted: everything is in the installation's
currency (``core/regional``).  Some constants of the planner and the control
loop are amounts, calibrated in euros: penalties "above every tariff", solver
gaps and tolerances, tie-breaks "far below a cent", a default price.  In a
currency of another magnitude (HUF ≈ 70–100 per kWh, SEK ≈ 1–5) they would be
too small or too large, so they are multiplied by the *money scale*.

The scale comes from the prices themselves, not from an exchange-rate table:
the median absolute import price over the plan, divided by the euro reference
price, rounded to one significant digit of the 1-2-5 series (so the scale does
not jitter from one plan to the next).  For the euro it is exactly 1.0,
whatever the prices: euro plans are exactly what they were.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable

from . import regional

#: The typical import price (€/kWh) the euro constants were calibrated at,
#: also the default price without any tariff or forecast.
EUR_REFERENCE_PRICE = 0.30

# Geometric midpoints between the steps of the 1-2-5 series (in a decade).
_STEPS = ((math.sqrt(2.0), 1), (math.sqrt(10.0), 2), (math.sqrt(50.0), 5))


def round_125(x: float) -> float:
    """*x* (> 0) rounded to the nearest of …, 0.5, 1, 2, 5, 10, 20, … (nearest
    on a logarithmic scale)."""
    exp = math.floor(math.log10(x))
    mantissa = x / 10.0 ** exp
    step = next((s for bound, s in _STEPS if mantissa < bound), 10)
    return float(step * 10 ** exp) if exp >= 0 else step / 10 ** -exp


def money_scale(prices: Iterable[float | None], currency: str | None = None) -> float:
    """The factor for euro-calibrated amounts in *currency* (default: the
    installation's), from the import *prices* (per kWh) of the plan.

    1.0 for the euro, and without a usable price (none, or a median of 0)."""
    code = currency or regional.current().currency
    if code == "EUR":
        return 1.0
    values = [abs(p) for p in prices if p is not None and math.isfinite(p)]
    if not values:
        return 1.0
    typical = statistics.median(values)
    if typical <= 0.0:
        return 1.0
    return round_125(typical / EUR_REFERENCE_PRICE)
