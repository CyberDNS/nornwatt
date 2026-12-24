"""OCPP wallbox plugin — any OCPP 1.6J wallbox, locally, without a cloud.

Registers the ``ocpp`` device type: one connector of a wallbox that connects
to Nornwatt's central system (``backends.ocpp``) with the backend URL
``ws://<nornwatt host>:<port>/<charge point id>``.

Example config::

    backends:
      ocpp:
        port: 9000
        allowed_tags: []        # RFID tags allowed to charge; empty = all
        password: !secret ocpp  # optional: HTTP Basic auth (Security Profile 1)

    devices:
      - id: wallbox
        category: charger
        type: ocpp
        charge_point_id: garage   # the last part of the URL set in the box
        connector_id: 1
        phases: 3
"""

from __future__ import annotations

from ...core.device_model import Capability as Cap
from ...core.device_model import DeviceCategory as C
from ...core.device_model import ParamSpec
from ...core.param_spec import spec_value
from ...core.plugin_registry import PluginRegistry, PluginUnavailable
from .._ocpp import get_central_system
from .device import OcppChargerDevice

SETTINGS = {
    "charge_point_id": ParamSpec(
        str, required=True, label="Charge point id",
        description="Last part of the backend URL set in the wallbox: for "
                    "ws://nornwatt:9000/garage it is garage. A wallbox that connects "
                    "under an id no device uses is named in the log"),
    "connector_id": ParamSpec(int, advanced=True, minimum=1, default=1, label="Connector",
                              description="Number of the socket or cable on the "
                                          "wallbox. 1 unless it has several"),
    "phases": ParamSpec(int, group="device", minimum=1, maximum=3, default=3,
                        description="Number of phases the wallbox charges with. Used "
                                    "to convert between current and power"),
    "voltage_v": ParamSpec(float, advanced=True, minimum=0, exclusive_minimum=True,
                           default=230.0,
                           description="Voltage of one phase. Used to convert between "
                                       "current and power"),
    "min_current_a": ParamSpec(float, advanced=True, minimum=0, default=6,
                               label="Lowest current (A)",
                               description="Lowest current a car charges with. Below "
                                           "it, Nornwatt pauses charging (0 A)"),
    "max_current_a": ParamSpec(float, advanced=True, minimum=0, exclusive_minimum=True,
                               default=16, label="Highest current (A)",
                               description="Highest current Nornwatt sets on the "
                                           "wallbox"),
    "id_tag": ParamSpec(str, advanced=True, default="nornwatt", label="Start tag",
                        description="RFID tag Nornwatt starts charging with when a car "
                                    "is plugged in and the wallbox waits for a tag. It "
                                    "is always accepted"),
}


def register(registry: PluginRegistry) -> None:
    registry.register_device(
        "ocpp", _build,
        source="native",
        title="OCPP wallbox",
        description="Any wallbox that speaks OCPP 1.6J, controlled locally. Needs the OCPP "
                    "server under Settings → Connections; enter "
                    "ws://<Nornwatt host>:<port>/<charge point id> as the backend URL in the "
                    "wallbox.",
        categories={C.CHARGER},
        provides={Cap.POWER_W, Cap.PLUGGED, Cap.POWER_SETPOINT},
        settings=SETTINGS,
    )


def _build(device_id: str, cfg: dict, ctx) -> OcppChargerDevice:  # type: ignore[type-arg]
    ocpp_cfg = ctx.backends.ocpp
    if ocpp_cfg is None:
        raise PluginUnavailable(
            f"ocpp device '{device_id}' needs the OCPP server: add it under Settings → "
            "Connections (backends.ocpp in config.yaml)",
            fatal=True,
        )
    if not cfg.get("charge_point_id"):
        raise ValueError(f"ocpp device '{device_id}' requires 'charge_point_id'")
    return OcppChargerDevice(
        device_id=device_id,
        central=get_central_system(ocpp_cfg),
        charge_point_id=str(cfg["charge_point_id"]),
        connector_id=spec_value(SETTINGS, cfg, "connector_id"),
        phases=spec_value(SETTINGS, cfg, "phases"),
        voltage_v=spec_value(SETTINGS, cfg, "voltage_v"),
        min_current_a=spec_value(SETTINGS, cfg, "min_current_a"),
        max_current_a=spec_value(SETTINGS, cfg, "max_current_a"),
        id_tag=cfg.get("id_tag") or "nornwatt",
    )
