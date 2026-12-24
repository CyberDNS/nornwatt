"""differential plugin — derives power as minuend − subtrahend."""

from __future__ import annotations

import logging
from typing import Any

from ...core.device_model import Capability as Cap
from ...core.device_model import DeviceCategory, ParamSpec
from ...core.device_model import DeviceCategory as C
from ...core.param_spec import spec_value
from ...core.plugin_registry import BuildContext, PluginRegistry, PluginUnavailable

_log = logging.getLogger(__name__)


_VALUES = ("power_w for its power, or extra.<name> for another value it reports, e.g. "
           "extra.import_w for the import alone")

SETTINGS = {
    "minuend": ParamSpec(str, required=True, ref=("*",), label="Total",
                         description="The device whose power is the larger amount, e.g. the "
                                     "meter at the grid connection"),
    "subtrahend": ParamSpec(str, required=True, ref=("*",), label="Minus",
                            description="The device whose power is taken off, e.g. the "
                                        "household meter"),
    "minuend_field": ParamSpec(str, advanced=True, default="power_w", label="Value of Total",
                               description=f"Which value of the Total device is used: {_VALUES}"),
    "subtrahend_field": ParamSpec(str, advanced=True, default="power_w", label="Value of Minus",
                                  description=f"Which value of the Minus device is used: {_VALUES}"),
    "min_w": ParamSpec(float, advanced=True, label="Lower bound (W)",
                       description="The result is never lower than this, e.g. 0 so that the "
                                   "difference cannot turn negative"),
    "max_w": ParamSpec(float, advanced=True, label="Upper bound (W)",
                       description="The result is never higher than this"),
}


def register(registry: PluginRegistry) -> None:
    # Deferred: needs other devices to be built first.
    registry.register_device(
        "differential", _build,
        source="derived",
        title="Difference of two devices",
        description="Power of one device minus another, e.g. grid meter minus household meter.",
        deferred=True,
        categories={C.CONSUMER, C.METER},
        provides={Cap.POWER_W},
        settings=SETTINGS,
    )


def _build(device_id: str, cfg: dict[str, Any], ctx: BuildContext) -> object | None:
    from .device import DifferentialDevice
    if ctx.device_registry is None:
        _log.error("Differential %r: device_registry not in context", device_id)
        return None
    minuend_id = cfg.get("minuend")
    subtrahend_id = cfg.get("subtrahend")
    if not minuend_id or not subtrahend_id:
        raise PluginUnavailable(f"Differential {device_id!r}: 'minuend' and 'subtrahend' required")
    minuend = ctx.device_registry.get(minuend_id)
    if minuend is None:
        raise PluginUnavailable(f"Differential {device_id!r}: minuend {minuend_id!r} not found")
    subtrahend = ctx.device_registry.get(subtrahend_id)
    if subtrahend is None:
        raise PluginUnavailable(
            f"Differential {device_id!r}: subtrahend {subtrahend_id!r} not found")
    min_w = cfg.get("min_w")
    max_w = cfg.get("max_w")
    return DifferentialDevice(
        device_id=device_id,
        category=DeviceCategory(cfg["category"]),
        minuend=minuend,
        subtrahend=subtrahend,
        minuend_field=spec_value(SETTINGS, cfg, "minuend_field"),
        subtrahend_field=spec_value(SETTINGS, cfg, "subtrahend_field"),
        min_power_w=float(min_w) if min_w is not None else None,
        max_power_w=float(max_w) if max_w is not None else None,
    )