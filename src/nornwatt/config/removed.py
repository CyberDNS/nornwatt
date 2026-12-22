"""Forms of the configuration that were removed: what the loader says when a file still has one.

Where older forms are handled, all in one list:

* here: removed sections and plugin types (the file is refused with what to write instead);
* ``config/migrate.py``: the tariff split and the money keys named for the euro, rewritten
  in the file once at the start;
* ``config/yaml.py``: ``source:`` blocks and habit excludes, read in the old form;
* ``loader/baseline.py``: a baseline written as a device before it was built in;
* ``plugins/openwb_homeassistant``: its settings translated to the generic charger's;
* ``mqtt/legacy.py``: retained topics of earlier versions, removed from the broker;
* ``storage/sqlite/schema.py``: ``MIGRATIONS`` of the database.
"""

from __future__ import annotations

from typing import Any

#: Device plugin types that were renamed: old → new.
_RENAMED_DEVICE_TYPES = {"tibber": "tibber_cloud"}

#: Plugin types that were removed, with what to use instead.
_REMOVED_TYPES = {
    "generic_iobroker": "homeassistant_sensor (capabilities.power_w), tasmota or tibber_local",
    "sma_modbus_iobroker": "modbus (profile: sma_sunny_boy_storage)",
    "zendure_iobroker": "zendure",
    "tibber_iobroker": "tibber (tariff) or tibber_cloud (meter)",
    "pvforecast_iobroker": "forecast_solar",
}


def _removed_types(sections: dict[str, dict[str, Any]]) -> list[str]:
    """Errors for devices, tariffs and forecasts that use a removed plugin
    type.  *sections*: the entries of ``devices``, ``tariffs`` and
    ``forecasts`` by id."""
    errors = []
    for section, entries in sections.items():
        for entry_id, cfg in entries.items():
            type_name = cfg.get("type") if isinstance(cfg, dict) else None
            if section == "devices" and type_name in _RENAMED_DEVICE_TYPES:
                errors.append(f"devices: {entry_id}: type {type_name!r} was renamed to "
                              f"{_RENAMED_DEVICE_TYPES[type_name]!r}")
            if type_name in _REMOVED_TYPES:
                errors.append(f"{section}: {entry_id}: type {type_name!r} was removed with the "
                              f"ioBroker support — use {_REMOVED_TYPES[type_name]}")
    return errors


def _assets_hint(assets: Any) -> str:
    """Migration hint for a leftover ``assets:`` section."""
    kinds = {
        str(cfg.get("type")) if isinstance(cfg, dict) and cfg.get("type") == "threshold" else "ev"
        for cfg in (assets.values() if isinstance(assets, dict) else [])
    }
    parts = []
    if "ev" in kinds:
        parts.append("EVs are 'category: vehicle' devices (capacity, charge curve, SoC entity) with "
                     "'params: {default_vehicle: <car>, min_power_kw, max_power_kw}' on the charger")
    if "threshold" in kinds:
        parts.append("threshold loads are 'category: thermal_load' devices (thresholds, rates "
                     "and run times under 'params:', 'model: fixed' → 'learning: false') "
                     "'controlled_by' a 'category: switch' device with a power sensor or "
                     "params.rated_power_w; "
                     "keep the device id so stored models and savings stay")
    return "the 'assets:' section was removed — " + "; ".join(parts)
