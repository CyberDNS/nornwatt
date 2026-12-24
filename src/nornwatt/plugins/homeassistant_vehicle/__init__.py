"""homeassistant_vehicle plugin — an electric car read from Home Assistant.

The car's own data comes from its integration in Home Assistant (VW group,
Nissan, …), bound to capabilities::

    - id: bandit
      category: vehicle
      type: homeassistant_vehicle
      label: Bandit
      capabilities:
        soc_pct:       { entity: sensor.bandit_state_of_charge_car }
        range_km:      { entity: sensor.large_garage_bandit_range }      # optional
        odometer_km:   { entity: sensor.large_garage_bandit_odometer }   # optional
        plugged:       { entity: binary_sensor.large_garage_bandit_plugged_in }  # optional
        location_home: { entity: device_tracker.bandit }                 # optional
      refresh_entity: button.large_garage_bandit_refresh_data  # optional
      poll_interval_s: 30            # optional, default 30
      params:
        capacity_kwh: 77
        charge_limit_soc_pct: 90
        charger_ids: { openwb_mqtt: 1 }
        push_soc_to_charger: true

Car integrations update every 15–60 min and not at all while the car sleeps,
so the reading carries the time the integration last reported it
(``extra["soc_timestamp"]``); the session logic estimates the SoC in between
from the charger's energy (``core/ev/vehicles.py``).  The car's own plug sensor
is informational only (``extra["car_plugged"]``): the charger's plug state
starts and ends a charging session.
"""

from __future__ import annotations

from typing import Any

from ...core.device_model import READ_EVERY_LABEL, ParamSpec
from ...core.device_model import Capability as Cap
from ...core.device_model import DeviceCategory as C
from ...core.param_spec import spec_value
from ...core.plugin_registry import BuildContext, PluginRegistry
from .._homeassistant import config_check, require_ha
from .._homeassistant.bindings import bindings_for, parse_bindings

_BINDABLE = {Cap.SOC_PCT, Cap.RANGE_KM, Cap.ODOMETER_KM, Cap.PLUGGED, Cap.LOCATION_HOME}


SETTINGS = {
    "refresh_entity": ParamSpec(str, group="sensors", entity=True, label="Refresh button",
                                description="Button entity of the car's integration "
                                            "that makes the car report fresh values"),
    "poll_interval_s": ParamSpec(float, advanced=True, minimum=0, exclusive_minimum=True, default=30.0,
                                 label=READ_EVERY_LABEL,
                                 description="Seconds between two reads of the car's "
                                             "values from Home Assistant"),
}


def register(registry: PluginRegistry) -> None:
    registry.register_device(
        "homeassistant_vehicle", _build,
        check=config_check(_build),
        source="homeassistant",
        title="Car from Home Assistant",
        description="Charge level, range, odometer, plug and location from the car integration in Home Assistant.",
        categories={C.VEHICLE},
        bindable=_BINDABLE,
        bindings=bindings_for(_BINDABLE),
        settings=SETTINGS,
    )


def _build(device_id: str, cfg: dict[str, Any], ctx: BuildContext) -> object | None:
    from .device import HAVehicleDevice

    readings = parse_bindings(device_id, "homeassistant_vehicle", cfg, _BINDABLE)
    ha = require_ha(ctx, device_id, "homeassistant_vehicle")
    refresh = cfg.get("refresh_entity")
    return HAVehicleDevice(
        device_id=device_id,
        client=ha,
        bindings=readings,
        refresh_entity=str(refresh) if refresh else None,
        poll_interval_s=float(spec_value(SETTINGS, cfg, "poll_interval_s")),
    )
