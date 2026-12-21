"""Helpers shared by the stores: UTC timestamps as stored, per-profile table names."""

from __future__ import annotations

from datetime import datetime

from ...core.savings.profiles import FIRST_PROFILE
from ...core.timeutil import as_utc as _as_utc


def _profile_table(base: str, profile: int) -> str:
    """Table *base* (``_PROFILE_TABLES``) of comparison profile *profile*:
    user profile 1 has the tables of before profiles."""
    return base if int(profile) == FIRST_PROFILE else f"{base}_p{int(profile)}"


def _utc_ts(ts: datetime) -> str:
    """History timestamp text: ISO in UTC, sub-second precision kept.

    ``isoformat()`` omits a zero microsecond part, but "+" sorts before ".",
    so ``…:13+00:00`` still orders before ``…:13.5+00:00``.
    """
    return _as_utc(ts).isoformat()


def _utc_iso(ts: datetime) -> str:
    """ISO string in UTC — one fixed format, so text comparison orders by time."""
    return _as_utc(ts).isoformat(timespec="seconds")
