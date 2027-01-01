"""Shared Home Assistant transport: client, capability bindings, actuators.

Not a plugin itself; the ``homeassistant_*`` plugins and the learners that
read Home Assistant's history build on it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...core.plugin_registry import PluginUnavailable

if TYPE_CHECKING:
    from .client import HAClient

GONE_STATES = frozenset({"unavailable", "unknown", "none", ""})
"""States (lower case) of an entity that has no value right now."""

#: Connects only to hosts in the home network, never to an online service
#: (``core/online_services``; checked by ``tests/nornwatt/test_online_services.py``).
HOME_NETWORK_ONLY = True


def require_ha(ctx: Any, device_id: str, type_name: str) -> HAClient:
    """The Home Assistant client of the build context *ctx*;
    ``PluginUnavailable`` (the device is left out) when the ``homeassistant``
    backend is not configured."""
    if ctx.ha_client is None:
        raise PluginUnavailable(
            f"Device {device_id!r} ({type_name}) requires Home Assistant backend")
    return ctx.ha_client


class _NoClient:
    """Stands in for the Home Assistant client while an entry is only checked:
    building stores the client, it does not call it."""


def config_check(factory: Any) -> Any:
    """A ``check`` for ``register_device`` from a Home Assistant plugin's
    *factory*: the config mistakes the factory reports (``DeviceConfigError``),
    found by building the device against no Home Assistant and throwing it
    away.  Anything else that goes wrong without a real client is not a
    config mistake and is left to the build."""
    from ...core.config import BackendsConfig
    from ...core.device_model import DeviceConfigError
    from ...core.plugin_registry import BuildContext

    def check(device_id: str, cfg: dict[str, Any]) -> list[str]:
        ctx = BuildContext(backends=BackendsConfig(), ha_client=_NoClient())  # type: ignore[arg-type]
        try:
            factory(device_id, dict(cfg), ctx)
        except DeviceConfigError as exc:
            return list(exc.errors) or ["invalid configuration"]
        except Exception:  # noqa: BLE001 — not a config mistake
            return []
        return []

    return check
