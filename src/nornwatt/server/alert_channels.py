"""Where alerts go outside the web UI: Home Assistant notifications and push.

``AlertNotifier.sync()`` runs after every evaluation of the health checks
(``Application._alerts_tick``) and brings both channels in line with the
active alerts:

Home Assistant notification (the bell in the sidebar)
    ``persistent_notification.create`` with one fixed ``notification_id``
    per alert, so an alert that changes replaces its notification, and
    ``persistent_notification.dismiss`` once the alert is cleared.
Push (optional)
    A ``notify`` action of Home Assistant (the companion app, or any other
    notify service or entity), once when an alert reaches the configured
    severity and again when it escalates.  The companion app's notification
    is removed when the alert is cleared.

A call that fails (Home Assistant restarting) is tried again on the next
sync; the failure is logged once.  MQTT is the publisher's job
(``mqtt/alert_entities.py``), the history the database's.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from typing import Any

from ..core import regional
from ..core.alerts import Alert, Severity, key_slug

_log = logging.getLogger(__name__)

_MOBILE_APP = "mobile_app_"


@dataclass(frozen=True)
class NotifierSettings:
    """``alerts.homeassistant`` and ``alerts.push`` of config.yaml."""

    bell: bool = True
    bell_min: Severity = Severity.WARNING
    push_target: str = ""
    push_min: Severity = Severity.CRITICAL

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None) -> NotifierSettings:
        cfg = cfg or {}
        bell = cfg.get("homeassistant") or {}
        push = cfg.get("push") or {}
        return cls(
            bell=bool(bell.get("enabled", True)),
            bell_min=Severity(bell.get("min_severity", "warning")),
            push_target=str(push.get("target") or "").strip(),
            push_min=Severity(push.get("min_severity", "critical")),
        )


def notification_id(key: str) -> str:
    """The Home Assistant notification id (and push tag) of an alert."""
    return f"nornwatt_{key_slug(key)}"


def _local_time(alert: Alert) -> str:
    return alert.since.astimezone(regional.site_zone()).strftime("%H:%M")


class AlertNotifier:
    """Keeps the notifications in Home Assistant in line with the alerts."""

    def __init__(self) -> None:
        self.settings = NotifierSettings()
        self._client: Any = None
        # Alert key → what its notification in Home Assistant shows
        # (None: one may exist from before a restart; create or dismiss it).
        self._bell: dict[str, tuple[str, str] | None] = {}
        # Alert key → severity pushed, for alerts that are still active.
        self._pushed: dict[str, str] = {}
        # Calls that failed last time (logged once per streak).
        self._failing: set[str] = set()

    def configure(self, settings: NotifierSettings, client: Any) -> None:
        """Apply the settings and the Home Assistant client of a (re)built
        runtime.  *client* ``None`` (no Home Assistant, or a dry run, which
        must not touch another instance's notifications) switches both
        channels off."""
        self.settings = settings
        self._client = client

    def restore(self, alerts: list[Alert]) -> None:
        """Alerts that were active before a restart: their notification may
        still be shown, and a push that was sent is not sent again."""
        for alert in alerts:
            self._bell.setdefault(alert.key, None)
            if alert.pushed:
                self._pushed[alert.key] = alert.pushed

    async def sync(self, active: list[Alert]) -> list[Alert]:
        """Bring the notifications in line with *active*.

        Returns the alerts whose ``pushed`` changed (to be stored)."""
        if self._client is None:
            return []
        await self._sync_bell(active)
        return await self._sync_push(active)

    # ------------------------------------------------------------------
    # Home Assistant notifications
    # ------------------------------------------------------------------

    async def _sync_bell(self, active: list[Alert]) -> None:
        s = self.settings
        wanted = {a.key: a for a in active if s.bell and a.severity.at_least(s.bell_min)}
        for key, alert in wanted.items():
            shown = (alert.severity.value, alert.title)
            if self._bell.get(key) == shown:
                continue
            if await self._call("persistent_notification", "create", {
                "notification_id": notification_id(key),
                "title": f"Nornwatt: {alert.title}",
                "message": "\n\n".join(
                    part for part in (alert.message, f"Since {_local_time(alert)}.") if part
                ),
            }):
                self._bell[key] = shown
        for key in [k for k in self._bell if k not in wanted]:
            if await self._call("persistent_notification", "dismiss",
                                {"notification_id": notification_id(key)}):
                del self._bell[key]

    # ------------------------------------------------------------------
    # Push
    # ------------------------------------------------------------------

    async def _sync_push(self, active: list[Alert]) -> list[Alert]:
        s = self.settings
        changed: list[Alert] = []
        by_key = {a.key: a for a in active}
        if s.push_target:
            for alert in active:
                if not alert.severity.at_least(s.push_min):
                    continue
                sent = self._pushed.get(alert.key)
                if sent is not None and Severity(sent).at_least(alert.severity):
                    continue
                if await self._push(alert):
                    self._pushed[alert.key] = alert.pushed = alert.severity.value
                    changed.append(alert)
        for key in [k for k in self._pushed if k not in by_key]:
            if not s.push_target or await self._clear_push(key):
                del self._pushed[key]
        return changed

    async def _target(self) -> tuple[str, dict[str, Any]] | None:
        """``(service, extra data)`` of the configured push target: a notify
        entity is written through ``notify.send_message``, anything else is
        the name of a notify action (``notify.mobile_app_phone``)."""
        target = self.settings.push_target
        name = target.split(".", 1)[1] if target.startswith("notify.") else target
        if not name:
            return None
        if target.startswith("notify."):
            with contextlib.suppress(Exception):  # not readable: treat it as an action
                if await self._client.get_entity(target) is not None:
                    return "send_message", {"entity_id": target}
        return name, {}

    async def _push(self, alert: Alert) -> bool:
        resolved = await self._target()
        if resolved is None:
            return False
        service, data = resolved
        data = {**data, "title": f"Nornwatt: {alert.title}", "message": alert.message or alert.title}
        if service.startswith(_MOBILE_APP):
            extra: dict[str, Any] = {"tag": notification_id(alert.key), "group": "nornwatt"}
            if alert.severity is Severity.CRITICAL:
                # Shown at once, also in a focus / do-not-disturb mode.
                extra.update({"ttl": 0, "priority": "high",
                              "push": {"interruption-level": "time-sensitive"}})
            data["data"] = extra
        return await self._call("notify", service, data)

    async def _clear_push(self, key: str) -> bool:
        """Remove the companion app's notification of a cleared alert."""
        resolved = await self._target()
        if resolved is None or not resolved[0].startswith(_MOBILE_APP):
            return True
        return await self._call("notify", resolved[0], {
            "message": "clear_notification", "data": {"tag": notification_id(key)},
        })

    # ------------------------------------------------------------------

    async def _call(self, domain: str, service: str, data: dict[str, Any]) -> bool:
        what = f"{domain}.{service}"
        try:
            await self._client.call_service(domain, service, data)
        except Exception as exc:  # noqa: BLE001 — tried again on the next sync
            if what not in self._failing:
                self._failing.add(what)
                _log.warning("Alerts: %s failed, trying again: %s", what, exc)
            return False
        if what in self._failing:
            self._failing.discard(what)
            _log.info("Alerts: %s works again", what)
        return True
