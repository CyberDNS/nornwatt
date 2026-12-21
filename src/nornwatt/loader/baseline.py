"""The built-in household baseline device.

Every house with a meter has one baseline (``core/baseline.py``): the
consumption behind the household meter minus the devices that are forecast
or planned on their own.  ``ensure_baseline`` makes sure the configuration
holds exactly that device:

* an entry of ``type: baseline`` is used as it is;
* the baseline of earlier versions — a ``generic_consumer`` whose ``learned``
  forecast subtracts ``auto`` from a total-consumption sensor — becomes the
  built-in device under its id, so its history, its learned model and its
  entities keep their names;
* otherwise one is added with the id ``baseline``.

``baseline_forecast_cfg`` is the forecast such a device gets: learned from
its own hourly history in Nornwatt's storage (measured hours, and the hours
imported from its ``history:`` entity).
"""

from __future__ import annotations

import logging
from typing import Any

from ..core.baseline import BASELINE_TYPE, VIRTUAL_TYPE, is_baseline
from ..core.config import AppConfig
from ..core.device_model import DeviceCategory, DeviceSpec

_log = logging.getLogger(__name__)

DEFAULT_ID = "baseline"
DEFAULT_LABEL = "Baseline"

#: The options of the learned forecast (``plugins.learned.LEARNING_OPTIONS``) a
#: baseline may set under ``learning:``.
BASELINE_LEARNING_KEYS = (
    "temperature_entity", "weather_entity", "history_days", "refit_interval_h",
    "min_days", "exclude", "exclude_when",
)


def is_legacy_baseline(spec: DeviceSpec) -> bool:
    """A consumer without a meter whose learned forecast is "the total minus
    every consumer with its own forecast": the baseline before it was built in."""
    fc = spec.forecast or {}
    return (
        spec.category is DeviceCategory.CONSUMER
        and spec.type == VIRTUAL_TYPE
        and fc.get("type") == "learned"
        and "auto" in (fc.get("subtract") or [])
    )


def _convert(spec: DeviceSpec) -> None:
    """Turn the earlier baseline *spec* into the built-in device, in place."""
    fc = dict(spec.forecast or {})
    spec.type = BASELINE_TYPE
    entity = fc.get("history_entity")
    if entity and not spec.history:
        spec.history = {"power": {"entity": str(entity)}}
    learning = {k: fc[k] for k in BASELINE_LEARNING_KEYS if fc.get(k) is not None}
    if isinstance(spec.learning, dict):
        learning.update(spec.learning)
    spec.learning = learning or True
    fallback = fc.get("fallback")
    spec.forecast = dict(fallback) if isinstance(fallback, dict) else None
    extra = [e for e in fc.get("subtract") or [] if e != "auto"]
    _log.info(
        "Baseline %r: now the built-in baseline (type: baseline). Its past data comes from %s; "
        "the devices with their own meter are taken off automatically%s.",
        spec.id, entity or "what Nornwatt measures",
        f" ('subtract' is no longer used: {', '.join(map(str, extra))})" if extra else "",
    )


def ensure_baseline(app_config: AppConfig) -> str | None:
    """Make ``app_config.devices`` hold the built-in baseline; return its id.

    ``None`` when the house has no meter: nothing to compute it from.  With
    several candidates the first one is the baseline; the others stay what
    they are (and are reported).
    """
    devices = app_config.devices
    found = [s for s in devices.values() if is_baseline(s)]
    if not found:
        legacy = [s for s in devices.values() if is_legacy_baseline(s)]
        if legacy:
            _convert(legacy[0])
            found = [legacy[0]]
    if len(found) > 1:
        _log.warning(
            "More than one device of type 'baseline' (%s): %r is used, the others read nothing.",
            ", ".join(s.id for s in found), found[0].id,
        )
    if found:
        return found[0].id
    if not any(s.category is DeviceCategory.METER for s in devices.values()):
        return None
    device_id, n = DEFAULT_ID, 2
    while device_id in devices:
        device_id, n = f"{DEFAULT_ID}_{n}", n + 1
    devices[device_id] = DeviceSpec(
        id=device_id, category=DeviceCategory.CONSUMER, type=BASELINE_TYPE, label=DEFAULT_LABEL,
    )
    return device_id


def baseline_forecast_cfg(spec: DeviceSpec) -> dict[str, Any]:
    """The forecast of a baseline device: learned from its own history."""
    out: dict[str, Any] = {"type": "learned", "history_device": spec.id}
    if isinstance(spec.learning, dict):
        out.update({k: v for k, v in spec.learning.items() if k in BASELINE_LEARNING_KEYS})
    if spec.forecast and spec.forecast.get("type") != "learned":
        out["fallback"] = dict(spec.forecast)
    return out
