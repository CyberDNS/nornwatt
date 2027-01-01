"""Alerts: problems that need the user's attention, raised and cleared with
hysteresis (#67).

The health checks (``core/health.py``) look at the installation every few
seconds and return a ``Finding`` for every problem they see *right now*.  The
``AlertRegistry`` turns those into alerts that do not flap:

* a finding becomes an **active alert** once it has been seen continuously
  for its ``raise_after_s``;
* an active alert is **cleared** once its finding has been absent for its
  ``clear_after_s``;
* an alert that lasts **escalates** to a higher severity after
  ``escalate_after_s`` (a device that does not answer is a warning after a
  few minutes and critical after half an hour).

``evaluate()`` returns what changed (raised, escalated, cleared); the
channels — Home Assistant notifications, push, MQTT, the alert history in
the database — act on those changes.  The registry holds no I/O.

Every alert has a stable ``key`` (``device_unavailable.sma_battery``): the
same problem of the same device is the same alert, so a notification can be
replaced and dismissed, and an MQTT entity per alert exists before the alert
is raised for the first time (``AlertDef``, the catalog of possible alerts).
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from typing import Any


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return _RANK[self]

    def at_least(self, other: Severity) -> bool:
        return self.rank >= other.rank


_RANK = {Severity.INFO: 0, Severity.WARNING: 1, Severity.CRITICAL: 2}

def alert_key(kind: str, device_id: str | None = None) -> str:
    """Stable id of an alert: its kind, and the device it is about."""
    return f"{kind}.{device_id}" if device_id else kind


def key_slug(key: str) -> str:
    """*key* as part of an MQTT topic, entity id or notification id."""
    return re.sub(r"[^a-z0-9_]+", "_", key.lower()).strip("_")


@dataclass(frozen=True)
class AlertDef:
    """An alert that can be raised in this installation (the catalog)."""

    key: str
    kind: str
    name: str
    """What the alert says while it is on ("SMA Battery is not responding")."""
    device_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "kind": self.kind, "name": self.name, "device_id": self.device_id}


@dataclass(frozen=True)
class Finding:
    """A problem a health check sees right now."""

    kind: str
    severity: Severity
    title: str
    """One sentence that stands alone (notification title, banner text)."""
    message: str = ""
    """What is behind it and what to do; may change while the alert lasts."""
    device_id: str | None = None
    raise_after_s: float = 0.0
    clear_after_s: float = 0.0
    escalate_to: Severity | None = None
    escalate_after_s: float = 0.0
    """With ``escalate_to``: the alert gets that severity once the problem
    has lasted this long (counted from when it was first seen)."""
    link: str | None = None
    """Page of the UI that helps (``/plan``, ``/devices/<id>``)."""

    @property
    def key(self) -> str:
        return alert_key(self.kind, self.device_id)

    def severity_at(self, since: datetime, now: datetime) -> Severity:
        if (self.escalate_to is not None
                and (now - since).total_seconds() >= self.escalate_after_s
                and self.escalate_to.rank > self.severity.rank):
            return self.escalate_to
        return self.severity


@dataclass
class Alert:
    """A problem that lasted long enough to be reported."""

    key: str
    kind: str
    severity: Severity
    title: str
    message: str
    since: datetime
    """When the problem was first seen."""
    raised_at: datetime
    """When it became an alert (``since`` + the raise delay)."""
    last_seen: datetime
    device_id: str | None = None
    link: str | None = None
    cleared_at: datetime | None = None
    clear_after_s: float = 0.0
    pushed: str | None = None
    """Severity of the push notification sent for it (None: none sent); kept
    with the alert so a restart does not push it again."""

    @property
    def active(self) -> bool:
        return self.cleared_at is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "severity": self.severity.value,
            "title": self.title,
            "message": self.message,
            "device_id": self.device_id,
            "link": self.link,
            "since": self.since.isoformat(),
            "raised_at": self.raised_at.isoformat(),
            "cleared_at": self.cleared_at.isoformat() if self.cleared_at else None,
            "active": self.active,
        }


@dataclass
class AlertChanges:
    """What one ``evaluate()`` changed."""

    raised: list[Alert] = field(default_factory=list)
    escalated: list[Alert] = field(default_factory=list)
    cleared: list[Alert] = field(default_factory=list)
    updated: list[Alert] = field(default_factory=list)
    """Active alerts whose title changed or whose severity went down.  A
    changed message alone is not reported: it may carry live numbers."""

    def __bool__(self) -> bool:
        return bool(self.raised or self.escalated or self.cleared or self.updated)


class AlertRegistry:
    """Active alerts and the recent history (see module docstring)."""

    def __init__(self, history_limit: int = 200) -> None:
        self._active: dict[str, Alert] = {}
        self._pending: dict[str, datetime] = {}
        self._history: deque[Alert] = deque(maxlen=history_limit)

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    @property
    def active(self) -> list[Alert]:
        """Active alerts, the most severe first, then the oldest first."""
        return sorted(self._active.values(), key=lambda a: (-a.severity.rank, a.since))

    @property
    def history(self) -> list[Alert]:
        """Cleared alerts of this run, the newest first."""
        return list(reversed(self._history))

    def get(self, key: str) -> Alert | None:
        return self._active.get(key)

    def highest_severity(self) -> Severity | None:
        return max((a.severity for a in self._active.values()), key=lambda s: s.rank, default=None)

    def restore(self, alerts: Iterable[Alert]) -> None:
        """Take over the alerts that were active when the process stopped.

        They keep their ``since``; one whose problem is gone is cleared by
        the first evaluations like any other (after its clear delay), which
        also dismisses its notification."""
        for alert in alerts:
            if alert.active:
                self._active[alert.key] = alert

    def clear(self, key: str, now: datetime) -> Alert | None:
        """End the alert *key* at once (its question was answered): no clear
        delay, no hold.  Returns the cleared alert, or None if it was not active."""
        self._pending.pop(key, None)
        alert = self._active.pop(key, None)
        if alert is None:
            return None
        cleared = replace(alert, cleared_at=now)
        self._history.append(cleared)
        return cleared

    def rename_device(self, old: str, new: str) -> None:
        """The device *old* is called *new* now (its data moved): its active
        and pending alerts go on under the new id.  One the new id already
        has stays as it is."""
        for key, alert in list(self._active.items()):
            if alert.device_id != old:
                continue
            del self._active[key]
            new_key = alert_key(alert.kind, new)
            if new_key not in self._active:
                alert.key, alert.device_id = new_key, new
                if alert.link:
                    alert.link = alert.link.replace(f"device={old}", f"device={new}")
                self._active[new_key] = alert
        for key, since in list(self._pending.items()):
            kind, _, device_id = key.partition(".")
            if device_id == old:
                del self._pending[key]
                self._pending.setdefault(alert_key(kind, new), since)

    def hold(self, now: datetime, seconds: float, *, except_kinds: Iterable[str] = ()) -> None:
        """Keep the active alerts for *seconds* even if their problem is not
        seen: after a (re)start the checks need a moment until they can see
        it again (first read of the devices, first plan), and an alert must
        not be cleared and raised again meanwhile."""
        skip = set(except_kinds)
        for alert in self._active.values():
            if alert.kind not in skip:
                alert.last_seen = now
                alert.clear_after_s = max(alert.clear_after_s, seconds)

    # ------------------------------------------------------------------
    # Evaluation
    # ------------------------------------------------------------------

    def evaluate(self, findings: Iterable[Finding], now: datetime) -> AlertChanges:
        """Apply what the checks see at *now*; returns the changes."""
        changes = AlertChanges()
        seen: set[str] = set()
        for finding in findings:
            key = finding.key
            if key in seen:
                continue  # one alert per key; the first finding wins
            seen.add(key)
            alert = self._active.get(key)
            if alert is None:
                first = self._pending.setdefault(key, now)
                if (now - first).total_seconds() < finding.raise_after_s:
                    continue
                del self._pending[key]
                alert = Alert(
                    key=key, kind=finding.kind, severity=finding.severity_at(first, now),
                    title=finding.title, message=finding.message, since=first, raised_at=now,
                    last_seen=now, device_id=finding.device_id, link=finding.link,
                    clear_after_s=finding.clear_after_s,
                )
                self._active[key] = alert
                changes.raised.append(alert)
                continue
            severity = finding.severity_at(alert.since, now)
            title_changed = alert.title != finding.title
            alert.title, alert.message, alert.link = finding.title, finding.message, finding.link
            alert.last_seen, alert.clear_after_s = now, finding.clear_after_s
            if severity != alert.severity:
                more = severity.rank > alert.severity.rank
                alert.severity = severity
                (changes.escalated if more else changes.updated).append(alert)
            elif title_changed:
                changes.updated.append(alert)

        for key in [k for k in self._pending if k not in seen]:
            del self._pending[key]
        for key, alert in list(self._active.items()):
            if key in seen:
                continue
            if (now - alert.last_seen).total_seconds() < alert.clear_after_s:
                continue
            del self._active[key]
            cleared = replace(alert, cleared_at=now)
            self._history.append(cleared)
            changes.cleared.append(cleared)
        return changes

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        """Short form for the status payload and the MQTT summary sensor."""
        active = self.active
        highest = self.highest_severity()
        return {
            "count": len(active),
            "severity": highest.value if highest else None,
            "active": [a.to_dict() for a in active],
        }
