"""openWB EV charger plugin — direct MQTT simpleAPI control (no Home Assistant).

Registers the ``openwb_mqtt`` device type which:
- Reads SoC, charging power, plug state, and charge mode from the openWB
  broker's ``{root}/simpleAPI/chargepoint/{id}/…`` topics.
- Writes chargemode / chargecurrent / instant SoC limit via the
  ``{root}/simpleAPI/set/chargepoint/{id}/…`` topics.

Uses the ``backends.mqtt`` broker connection.  All chargepoints sharing the
same broker and root topic share one MQTT connection.

Example config::

    - id: openwb_chargepoint_5
      category: charger
      type: openwb_mqtt
      chargepoint_id: 5
      root_topic: openwbbox   # default: openWB
      release_mode: pv           # when Nornwatt lets go: pv (default),
                                 # instant, stop or leave

The mode-encoding convention is documented in ``assets/ev.py``.
"""

from __future__ import annotations

from ...core.device_model import Capability as Cap
from ...core.device_model import DeviceCategory as C
from ...core.device_model import ParamSpec
from ...core.param_spec import spec_value
from ...core.plugin_registry import PluginRegistry, PluginUnavailable
from .device import RELEASE_MODES, OpenWBMqttDevice, get_bridge

_OTHER_NAME = "Change it only if your openWB uses another name"


SETTINGS = {
    "chargepoint_id": ParamSpec(int, required=True, minimum=0, label="Chargepoint number",
                                description="Number of the chargepoint in openWB: the "
                                            "number in its MQTT topics, "
                                            "openWB/chargepoint/<number>/…"),
    "root_topic": ParamSpec(str, advanced=True, default="openWB", label="MQTT root topic",
                            description="First part of openWB's MQTT topics. Change it "
                                        "only if your openWB uses another one"),
    "phases": ParamSpec(int, group="device", minimum=1, maximum=3, default=3,
                        description="Number of phases the chargepoint charges with. "
                                    "Used to convert between current and power"),
    "voltage_v": ParamSpec(float, advanced=True, minimum=0, exclusive_minimum=True, default=230.0,
                           description="Voltage of one phase. Used to convert between "
                                       "current and power"),
    "min_current_a": ParamSpec(float, advanced=True, minimum=0, default=6,
                               label="Lowest current (A)",
                               description="Lowest current a car charges with. Below "
                                           "it, Nornwatt stops charging"),
    "max_current_a": ParamSpec(float, advanced=True, minimum=0, exclusive_minimum=True, default=16,
                               label="Highest current (A)",
                               description="Highest current Nornwatt sets on the "
                                           "chargepoint"),
    "mode_instant": ParamSpec(str, advanced=True, default="instant",
                              label="Name of instant charging",
                              description=f"What openWB calls its instant charging mode. {_OTHER_NAME}"),
    "mode_pv": ParamSpec(str, advanced=True, default="pv", label="Name of PV charging",
                         description=f"What openWB calls its PV charging mode. {_OTHER_NAME}"),
    "mode_stop": ParamSpec(str, advanced=True, default="stop", label="Name of stop",
                           description=f"What openWB calls its stop mode. {_OTHER_NAME}"),
    "release_mode": ParamSpec(
        str, group="control", choices=RELEASE_MODES, default="pv", label="When released",
        choice_labels={"pv": "PV charging", "instant": "Instant charging",
                       "stop": "Stop", "leave": "Leave as is"},
        description="Charge mode set when Nornwatt stops or lets go of the "
                    "chargepoint. The current and the SoC limit of instant charging "
                    "that Nornwatt changed are put back too"),
}


def register(registry: PluginRegistry) -> None:
    registry.register_device(
        "openwb_mqtt", _build,
        source="native",
        home_network=True,
        title="openWB (MQTT)",
        description="openWB chargepoint over its MQTT API. Needs the MQTT broker under "
                    "Settings → Connections.",
        categories={C.CHARGER},
        provides={Cap.POWER_W, Cap.PLUGGED, Cap.POWER_SETPOINT},
        settings=SETTINGS,
    )


def _build(device_id: str, cfg: dict, ctx) -> OpenWBMqttDevice:  # type: ignore[type-arg]
    mqtt_cfg = ctx.backends.mqtt
    if mqtt_cfg is None:
        raise PluginUnavailable(
            f"openwb_mqtt device '{device_id}' requires an MQTT backend "
            "(backends.mqtt in config.yaml)",
            fatal=True,
        )
    if "chargepoint_id" not in cfg:
        raise ValueError(f"openwb_mqtt device '{device_id}' requires 'chargepoint_id'")

    bridge = get_bridge(mqtt_cfg, spec_value(SETTINGS, cfg, "root_topic"))
    return OpenWBMqttDevice(
        device_id=device_id,
        bridge=bridge,
        chargepoint_id=cfg["chargepoint_id"],
        phases=spec_value(SETTINGS, cfg, "phases"),
        voltage_v=spec_value(SETTINGS, cfg, "voltage_v"),
        min_current_a=spec_value(SETTINGS, cfg, "min_current_a"),
        max_current_a=spec_value(SETTINGS, cfg, "max_current_a"),
        mode_instant=spec_value(SETTINGS, cfg, "mode_instant"),
        mode_pv=spec_value(SETTINGS, cfg, "mode_pv"),
        mode_stop=spec_value(SETTINGS, cfg, "mode_stop"),
        release_mode=spec_value(SETTINGS, cfg, "release_mode"),
    )
