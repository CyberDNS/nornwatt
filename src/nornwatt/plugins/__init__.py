"""nornwatt plugin registry — auto-wires all built-in plugins.

Import this module to get a fully populated ``PluginRegistry``::

    from nornwatt.plugins import registry

The singleton is populated once at import time; each built-in plugin
calls ``register(registry)`` to add its factory functions.

Adding a new plugin
-------------------
1. Create ``plugins/my_plugin/__init__.py`` with a ``register(registry)`` function.
2. Add its name to ``BUILTIN_PLUGINS`` below.
"""

from __future__ import annotations

from importlib import import_module

from ..core.plugin_registry import PluginRegistry

registry = PluginRegistry()

# The built-in plugins.  Order matters for readability only; dependency
# ordering (deferred=True) is handled inside the registry, not here.
BUILTIN_PLUGINS: tuple[str, ...] = (
    "baseline",
    "differential",
    "entsoe",
    "flat_rate",
    "forecast_solar",
    "generic_consumer",
    "homeassistant_battery",
    "homeassistant_charger",
    "homeassistant_sensor",  # also the old name generic_homeassistant
    "homeassistant_switch",
    "homeassistant_thermal",
    "homeassistant_thermostat",
    "homeassistant_vehicle",
    "learned",
    "learned_price",
    "learned_pv",
    "modbus",
    "ocpp",
    "openwb_homeassistant",
    "openwb_mqtt",
    "static_profile",
    "tasmota",
    "tibber",
    "tibber_local",
    "time_of_use",
    "zendure",
)

for _name in BUILTIN_PLUGINS:
    import_module(f"{__name__}.{_name}").register(registry)
del _name
