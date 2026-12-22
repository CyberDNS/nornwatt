"""The installation's regional settings (``core/regional``): what Home
Assistant reports for the home, kept in the database, and resolved with
``regional:`` of config.yaml at every build of the runtime.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from ...core import regional

_log = logging.getLogger(__name__)

#: The key of the values Home Assistant reported last (``site_values``).
_KEPT_KEY = "homeassistant_regional"
#: How long a start without kept values waits for Home Assistant's answer.
_FIRST_READ_TIMEOUT_S = 5.0


class RegionalMixin:
    """Resolves the regional settings and follows Home Assistant's."""

    _regional_ha: dict[str, str] | None = None
    """What Home Assistant reported (None: not loaded yet)."""
    _regional_ha_at: str | None = None
    _regional_ha_live = False
    _regional_listening: Any = None

    async def _load_regional(self, cfg: Any, ha_client: Any) -> None:
        """Resolve the settings for *cfg* (step 1 of every build): the values
        kept from Home Assistant's last report, or on a first start, what it
        answers now."""
        if self._regional_ha is None:
            kept = await self._storage.load_site_value(_KEPT_KEY)
            if isinstance(kept, dict) and isinstance(kept.get("values"), dict):
                self._regional_ha = {str(k): str(v) for k, v in kept["values"].items()}
                self._regional_ha_at = kept.get("at")
            else:
                self._regional_ha = {}
                if ha_client is not None and hasattr(ha_client, "fetch_core_config"):
                    core = await ha_client.fetch_core_config(timeout=_FIRST_READ_TIMEOUT_S)
                    if core is not None:
                        await self._keep_regional(regional.from_homeassistant(core))
        regional.use(regional.resolve(cfg.regional, self._regional_ha))
        self._listen_regional(ha_client)

    def _listen_regional(self, ha_client: Any) -> None:
        """Follow Home Assistant's reports on every connect of *ha_client*."""
        if ha_client is None or not hasattr(ha_client, "on_core_config"):
            return
        if self._regional_listening is not None:
            client, remove = self._regional_listening
            if client is ha_client:
                return
            remove()
        remove = ha_client.on_core_config(self._on_ha_core_config)
        self._regional_listening = (ha_client, remove)

    def _on_ha_core_config(self, core: dict[str, Any]) -> None:
        values = regional.from_homeassistant(core)
        self._regional_ha_live = True
        if values == self._regional_ha:
            return
        asyncio.get_running_loop().create_task(self._apply_ha_regional(values))

    async def _apply_ha_regional(self, values: dict[str, str]) -> None:
        """Home Assistant reported other values: keep them and apply them; a
        new time zone or currency rebuilds the runtime (config reload: the
        tariffs check their currency again, the Home Assistant sensors get
        the new unit)."""
        before = regional.current()
        await self._keep_regional(values)
        after = regional.resolve(self._cfg.regional, values)
        regional.use(after)
        changed = [k for k in regional.KEYS if before.value(k) != after.value(k)]
        if changed:
            _log.info("Home Assistant's regional settings applied: %s",
                      ", ".join(f"{k} {after.value(k)}" for k in changed))
        rebuild = before.time_zone != after.time_zone or before.currency != after.currency
        if rebuild and not self._config_problems and not self._reloading:
            try:
                await self.reload_config()
            except Exception as exc:  # noqa: BLE001 — the next start picks it up
                _log.warning("Reload for Home Assistant's new regional settings failed: %s", exc)

    async def _keep_regional(self, values: dict[str, str]) -> None:
        self._regional_ha = dict(values)
        self._regional_ha_at = datetime.now(UTC).isoformat(timespec="seconds")
        try:
            await self._storage.save_site_value(
                _KEPT_KEY, {"values": values, "at": self._regional_ha_at})
        except Exception as exc:  # noqa: BLE001 — they still apply until the next start
            _log.warning("Could not keep Home Assistant's regional settings: %s", exc)

    def regional_state(self) -> dict[str, Any]:
        """The effective settings with their sources, what each would be
        without a configured value, and what Home Assistant reported
        (``GET /api/regional``)."""
        current = regional.current()
        ha = current.homeassistant
        return {
            "settings": {
                key: {**current.settings[key].to_dict(),
                      "inherited": current.inherited(key).to_dict(),
                      "homeassistant": ha.get(key)}
                for key in regional.KEYS
            },
            "homeassistant": {
                "values": dict(ha),
                "received_at": self._regional_ha_at,
                "live": self._regional_ha_live,
            },
        }
