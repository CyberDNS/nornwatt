"""Moments in plan reasons, named the way the reader sees them.

A plan reason that points to a later moment ("for use from Thu 17:00") is
made when the plan is made, but read later and next to slots of other days.
"tomorrow" in it must mean the reader's tomorrow.  So the reason stores the
moment as a marker (``time_marker``), and ``render_reason`` names it when the
reason leaves the server: the bare time on the reader's today, "tomorrow"
on the next day, the short weekday within the week around it, and the date
further away.  A reason without markers (one of a plan saved before) passes
through unchanged.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from .regional import site_zone

_MARKER = re.compile(r"\{\{at:(-?\d+)\}\}")


def time_marker(ts: datetime) -> str:
    """The marker of the moment *ts* in a reason's text."""
    return f"{{{{at:{round(ts.timestamp())}}}}}"


def name_moment(ts: datetime, now: datetime) -> str:
    """*ts* in the server's local time, relative to the reader's *now*."""
    local, today = ts.astimezone(site_zone()), now.astimezone(site_zone()).date()
    days = (local.date() - today).days
    if days == 0:
        return local.strftime("%H:%M")
    if days == 1:
        return local.strftime("tomorrow %H:%M")
    if -6 <= days <= 6:
        return local.strftime("%a %H:%M")
    return local.strftime("%a %d %b %H:%M")


def moments(text: str | None) -> list[datetime]:
    """The moments *text* points to (none in a reason without markers)."""
    return [datetime.fromtimestamp(int(m), UTC) for m in _MARKER.findall(text or "")]


def render_reason(text: str | None, now: datetime) -> str | None:
    """*text* with every moment marker named for the reader at *now*."""
    if not text or "{{at:" not in text:
        return text
    return _MARKER.sub(lambda m: name_moment(datetime.fromtimestamp(int(m.group(1)), UTC), now), text)
