"""Following Home Assistant's Energy dashboard while Nornwatt runs.

The dashboard's individual devices are made into devices when the runtime is
built (``loader/energy_dashboard``).  Home Assistant has no event for a
change of the energy settings, so this looks at them over the open WebSocket
every few minutes (a few hundred bytes).  It compares what the dashboard
would make of the running configuration with what runs, ignoring the order,
and takes a real difference over with a reload of the running configuration
(the file is not read again: an edit that is not applied yet stays so).  A
difference must stay the same for ``QUIET_S`` before it is taken over, so
several edits in a row lead to one reload.

A dashboard that could not be read when the runtime was built is read again
every ``RETRY_S`` until it works.  An empty answer while devices run is only
believed after ``EMPTY_READS`` reads in a row.

``sync_energy_dashboard`` is the same for the button on the settings page:
at once, and with a summary of what came of it.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from ...config.yaml import YamlConfigLoader
from ...core.config import AppConfig
from ...core.device_model import Capability
from ...loader.energy_dashboard import (
    DashboardStatus,
    add_with_ids,
    dashboard_entries,
    fetch_prefs,
    has_consumers,
    imported_fingerprint,
    read_cache,
    write_cache,
)

_log = logging.getLogger(__name__)

POLL_S = 120.0
"""How often the dashboard is looked at."""
RETRY_S = 60.0
"""… while the copy in use is an old one."""
QUIET_S = 60.0
"""How long a difference must stay the same before it is taken over."""
EMPTY_READS = 3
"""Empty answers in a row before the devices of the dashboard are removed."""


class DashboardWatchMixin:
    """Taking over changes of the Energy dashboard's individual devices."""

    _dashboard_status: DashboardStatus
    _dashboard_lock: asyncio.Lock
    _dashboard_empty_reads: int

    def dashboard_status(self) -> dict[str, Any]:
        """Which copy of the Energy dashboard the running devices come from."""
        return self._dashboard_status.to_dict()

    def data_dir(self) -> Any:
        return getattr(getattr(self, "_build_ctx", None), "data_dir", None)

    async def forecast_power_w(self, device_id: str | None) -> float | None:
        """The estimated power now of a device without a power sensor (None:
        not estimated, or its forecast is not learned yet)."""
        from ..plan_inputs import _virtual_forecast_power_w  # noqa: PLC0415

        spec = self._cfg.devices.get(device_id or "")
        return await _virtual_forecast_power_w(spec, self._device_forecast_providers.get(device_id or ""))

    def _dashboard_watched(self) -> bool:
        options = self._cfg.energy_dashboard or {}
        return (bool(options.get("import_consumers")) and not self._config_problems
                and self._build_ctx.ha_client is not None)

    def _dashboard_candidate(self, prefs: dict[str, Any]) -> AppConfig:
        """The running configuration's file with the devices *prefs* make."""
        cfg = YamlConfigLoader(self._config_path).load_text(self._config_text)
        add_with_ids(cfg, prefs, self._build_ctx.data_dir, store=False)
        return cfg

    async def _dashboard_read(self) -> tuple[dict[str, Any] | None, AppConfig | None]:
        """The dashboard now and what it would make (``None, None``: it
        cannot be read, or its empty answer is not believed yet)."""
        status = self._dashboard_status
        try:
            prefs = await fetch_prefs(self._build_ctx.ha_client)
        except Exception as exc:  # noqa: BLE001 — tried again later
            _log.info("Energy dashboard not readable: %s", exc)
            return None, None
        if not has_consumers(prefs) and has_consumers(read_cache(self._build_ctx.data_dir)):
            self._dashboard_empty_reads += 1
            if self._dashboard_empty_reads < EMPTY_READS:
                return None, None
            status.accept_empty = True
        else:
            self._dashboard_empty_reads = 0
        return prefs, self._dashboard_candidate(prefs)

    def _dashboard_settled(self, prefs: dict[str, Any]) -> None:
        """What runs is what the dashboard says now."""
        status = self._dashboard_status
        if not status.fresh:
            write_cache(self._build_ctx.data_dir, prefs)
            status.fresh, status.problem, status.read_at = True, None, datetime.now(UTC)
            _log.info("Energy dashboard read again: nothing changed")

    async def _dashboard_check(self) -> str | None:
        """The fingerprint of a difference to take over (None: none)."""
        if not self._dashboard_watched():
            return None
        prefs, candidate = await self._dashboard_read()
        if prefs is None or candidate is None:
            return None
        found = imported_fingerprint(candidate)
        if found == self._dashboard_status.applied:
            self._dashboard_settled(prefs)
            return None
        return found

    async def _dashboard_take_over(self) -> bool:
        """Apply the running configuration again with the dashboard as it is
        now; False when a reload is already under way (tried again later)."""
        if self._reload_lock.locked() or self._dashboard_lock.locked():
            return False
        async with self._dashboard_lock:
            _log.info("Energy dashboard changed — taking its devices over")
            await self.reload_config(running=True)
        return True

    async def _dashboard_watch(self) -> None:
        """Service loop: look at the dashboard, take a settled difference over."""
        pending: str | None = None
        while True:
            stale = not self._dashboard_status.fresh
            await asyncio.sleep(QUIET_S if pending else RETRY_S if stale else POLL_S)
            try:
                found = await self._dashboard_check()
                if found is None:
                    pending = None
                elif found != pending:
                    pending = found  # wait whether more edits follow
                elif await self._dashboard_take_over():
                    pending = None
                    if self._dashboard_status.applied != found:
                        # The reload made something else of it: do not
                        # reload for the same answer again.
                        self._dashboard_status.applied = found
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — the next round tries again
                _log.warning("Could not take the Energy dashboard over: %s", exc)
                pending = None

    async def sync_energy_dashboard(self) -> dict[str, Any]:
        """Read the dashboard now and take a difference over (the button on
        the settings page).  ``reachable`` false: Home Assistant did not
        answer, nothing changed.  Otherwise what came of it: ``new``,
        ``measured`` (estimated before), ``gone`` and ``changed`` device
        names, ``not_used`` (entries not taken over, with the reason) and
        ``applied``."""
        if not self._dashboard_watched():
            return {"reachable": self._build_ctx.ha_client is not None, "enabled": False}
        try:
            prefs = await fetch_prefs(self._build_ctx.ha_client)
        except Exception as exc:  # noqa: BLE001
            _log.info("Energy dashboard not readable: %s", exc)
            return {"reachable": False, "enabled": True}
        if not has_consumers(prefs) and has_consumers(read_cache(self._build_ctx.data_dir)):
            # Home Assistant may answer empty while it starts: the watcher
            # believes it only when it stays so.
            return {"reachable": True, "enabled": True, "empty": True, "applied": False}
        candidate = self._dashboard_candidate(prefs)
        before = {s.id: s for s in self._cfg.devices.values() if s.energy_dashboard}
        after = {s.id: s for s in candidate.devices.values() if s.energy_dashboard}
        measured = [after[i].display_name for i in sorted(after.keys() & before.keys())
                    if after[i].bound_entity(Capability.POWER_W)
                    and not before[i].bound_entity(Capability.POWER_W)]
        changed = [after[i].display_name for i in sorted(after.keys() & before.keys())
                   if after[i].to_dict() != before[i].to_dict() and after[i].display_name not in measured]
        not_used = [
            {"name": e["name"], "reason": e["state"], "device_id": e["device_id"]}
            for e in dashboard_entries(prefs, candidate.energy_dashboard or {}, candidate.devices.values())
            if e["state"] in ("own", "no_learning")
        ]
        applied = False
        if imported_fingerprint(candidate) != self._dashboard_status.applied:
            async with self._dashboard_lock:
                await self.reload_config(running=True)
            applied = True
        else:
            self._dashboard_settled(prefs)
        return {
            "reachable": True, "enabled": True, "applied": applied,
            "new": [after[i].display_name for i in sorted(after.keys() - before.keys())],
            "measured": measured, "changed": changed,
            "gone": [before[i].display_name for i in sorted(before.keys() - after.keys())],
            "not_used": not_used,
        }
