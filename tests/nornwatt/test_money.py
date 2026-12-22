"""Money in the backend's texts is in the installation's currency."""

from __future__ import annotations

from nornwatt.core import money, regional


def test_the_euro_reads_as_before() -> None:
    assert money.amount(0.35) == "€0.35"
    assert money.amount(-0.35) == "-€0.35"
    assert money.amount(0.0) == "€0.00"
    # Rounds to zero: no minus sign.
    assert money.amount(-0.004) == "€0.00"
    assert money.amount(0.1234, 3) == "€0.123"
    assert money.sign() == "€"


def test_other_currencies_are_written_with_their_code() -> None:
    regional.use(regional.resolve({"currency": "SEK"}))
    assert money.amount(1.5) == "SEK 1.50"
    assert money.amount(-1.5) == "-SEK 1.50"
    assert money.sign() == "SEK"
    assert money.amount(0.25, currency="GBP") == "£0.25"
    assert money.amount(70, 0, currency="HUF") == "HUF 70"
