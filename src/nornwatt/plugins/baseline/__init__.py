"""baseline plugin — the household baseline, computed from the other devices.

Built in: a house with a meter has one without any configuration
(``loader/baseline.py``).  An entry in config.yaml is only needed to give it
a label, a tariff, past data or learning options::

    - id: baseline
      category: consumer
      type: baseline
      history:                       # optional: the past, from Home Assistant
        power: sensor.power_consumption_household   # the whole consumption
      learning:                      # optional
        temperature_entity: sensor.outdoor_temperature
      forecast:                      # optional: used until enough is measured
        type: static_profile
        profile: …

What it is and which devices are taken off: ``core/baseline.py``.
"""

from __future__ import annotations

import logging
from typing import Any

from ...core.baseline import BASELINE_TYPE
from ...core.device_model import Capability as Cap
from ...core.device_model import DeviceCategory as C
from ...core.plugin_registry import BuildContext, PluginRegistry

_log = logging.getLogger(__name__)


def register(registry: PluginRegistry) -> None:
    # Deferred: reads the other devices' readings from the registry.
    registry.register_device(
        BASELINE_TYPE, _build,
        source="derived",
        title="Household baseline",
        description="What the house consumes apart from the devices with their own meter. "
                    "Calculated: the consumption behind the household meter minus those devices. "
                    "Every house with a meter has one; add it here only to change its settings.",
        deferred=True,
        categories={C.CONSUMER},
        provides={Cap.POWER_W},
        settings={},
    )


def _build(device_id: str, cfg: dict[str, Any], ctx: BuildContext) -> object | None:
    from .device import BaselineDevice

    if ctx.device_registry is None:
        _log.error("Baseline %r: device_registry not in context", device_id)
        return None
    return BaselineDevice(device_id, ctx.device_registry, tariff_id=cfg.get("tariff"))
