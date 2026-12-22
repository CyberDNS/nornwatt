"""Money in the texts the backend writes (plan reasons, alerts): in the
installation's currency (``core/regional``), never converted.

The euro and the pound are written with their sign, as the texts always did
("€0.35/kWh", "0.12 €"); any other currency with its ISO 4217 code
("SEK 0.35/kWh", "0.12 SEK").  The web UI formats the numbers of the API
itself (with the platform's currency formatting).
"""

from __future__ import annotations

from . import regional

#: Currencies written with a sign instead of their code.
_SIGNS = {"EUR": "€", "GBP": "£"}


def sign(currency: str | None = None) -> str:
    """The sign of *currency* (default: the installation's), else its code."""
    code = currency or regional.current().currency
    return _SIGNS.get(code, code)


def amount(value: float, decimals: int = 2, currency: str | None = None) -> str:
    """*value* with the currency in front: "€0.35", "-€0.35", "SEK 0.35"."""
    s = sign(currency)
    gap = "" if s in _SIGNS.values() else " "
    text = f"{abs(value):.{decimals}f}"
    negative = value < 0 and float(text) != 0.0
    return f"{'-' if negative else ''}{s}{gap}{text}"
