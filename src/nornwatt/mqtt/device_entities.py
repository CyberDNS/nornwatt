"""Entities of the devices Nornwatt reads itself: which devices, which fields, their readings."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from ..assets.ev import EvChargingAsset
from ..core.device_model import DeviceCategory, DeviceSpec
from ..core.models import DeviceState
from ..plugins import registry as plugin_registry
from .topics import _BASE, _DISC, _SITE_DEVICE, _STATUS_TOPIC

# Above this a charger counts as charging (below: standby / measurement noise).
_CHARGING_W = 100.0
_DEVICE_BASE = "nornwatt/device"
# Device types whose readings come from Home Assistant in the first place
# (re-publishing them would only duplicate HA's own entities), and virtual
# devices with no readings of their own.
_NOT_PUBLISHED_SOURCES = ("homeassistant", "virtual")


@dataclass(frozen=True)
class DiscoveryDevice:
    """A configured device exposed to Home Assistant as a sub-device."""

    device_id: str
    name: str
    category: DeviceCategory
    model: str
    published_id: str | None = None
    """The id its entities have in Home Assistant, when it is not the
    device id: the one it was first published with (``core/device_ids``)."""

    @property
    def identity(self) -> str:
        return self.published_id or self.device_id


@dataclass(frozen=True)
class _Field:
    """One publishable reading: DeviceState attribute or ``extra`` key."""

    key: str
    name: str
    fmt: str
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = "measurement"
    entity_category: str | None = None
    icon: str | None = None


# (source, field) — source is "attr" for DeviceState attributes, "extra" for
# DeviceState.extra keys.  Unknown extra keys are not published.
_DEVICE_FIELDS: tuple[tuple[str, _Field], ...] = (
    ("attr", _Field("power_w", "Power", ".0f", "W", "power")),
    ("attr", _Field("energy_kwh", "Energy", ".3f", "kWh", "energy", "total_increasing")),
    ("attr", _Field("soc_pct", "State of Charge", ".1f", "%", "battery")),
    ("extra", _Field("import_w", "Import power", ".0f", "W", "power")),
    ("extra", _Field("export_w", "Export power", ".0f", "W", "power")),
    ("extra", _Field("charge_w", "Charge power", ".0f", "W", "power")),
    ("extra", _Field("discharge_w", "Discharge power", ".0f", "W", "power")),
    ("extra", _Field("home_w", "Home output power", ".0f", "W", "power")),
    ("extra", _Field("grid_input_w", "Grid input power", ".0f", "W", "power")),
    ("extra", _Field("solar_w", "Solar input power", ".0f", "W", "power")),
    ("extra", _Field("meter_production_kwh", "Exported energy", ".3f", "kWh", "energy",
                     "total_increasing")),
    ("extra", _Field("accumulated_consumption_today_kwh", "Consumption today", ".3f", "kWh",
                     "energy", "total_increasing")),
    ("extra", _Field("frequency_hz", "Grid frequency", ".2f", "Hz", "frequency")),
    ("extra", _Field("max_cha_w", "Max charge power", ".0f", "W", "power",
                     entity_category="diagnostic")),
    ("extra", _Field("max_dsch_w", "Max discharge power", ".0f", "W", "power",
                     entity_category="diagnostic")),
    ("extra", _Field("input_limit_w", "Input limit", ".0f", "W", "power",
                     entity_category="diagnostic")),
    ("extra", _Field("output_limit_w", "Output limit", ".0f", "W", "power",
                     entity_category="diagnostic")),
    ("extra", _Field("min_soc_pct", "Min SoC", ".0f", "%", None,
                     entity_category="diagnostic", icon="mdi:battery-arrow-down")),
    ("extra", _Field("max_soc_pct", "Max SoC", ".0f", "%", None,
                     entity_category="diagnostic", icon="mdi:battery-arrow-up")),
    ("extra", _Field("pulse_battery_v", "Pulse battery voltage", ".2f", "V", "voltage",
                     entity_category="diagnostic")),
)
# Readings already shown on the EV device (the car's SoC) are not repeated
# on the chargepoint.
_CATEGORY_SKIP_FIELDS: dict[DeviceCategory, frozenset[str]] = {
    DeviceCategory.CHARGER: frozenset({"soc_pct"}),
}


def _reading_messages(
    asset: EvChargingAsset,
    state: DeviceState | None,
    charger: DeviceState | None = None,
    charger_label: str | None = None,
) -> list[tuple[str, str]]:
    """Return the live-reading (topic, payload) messages for one vehicle.

    *state* is the vehicle's (SoC with the estimate, range); *charger* the
    state of the charger it is at, if any (plug state).  All retained.
    Topics without a value are left out (the broker keeps the last one,
    hidden behind the matching availability topic).
    """
    base = f"{_BASE}/{asset.asset_id}"
    # Data availability: we could read the chargepoint (have a SoC).  This is
    # intentionally independent of plug state — an unplugged car still has a
    # valid last-known SoC.
    data_ok = state is not None and state.soc_pct is not None
    msgs: list[tuple[str, str]] = [
        (f"{base}/available", "online" if data_ok else "offline"),
    ]
    if state is not None and state.soc_pct is not None:
        msgs.append((f"{base}/soc", f"{state.soc_pct:.0f}"))

    range_km = state.extra.get("range_km") if state is not None else None
    msgs.append((f"{base}/range_available", "online" if range_km is not None else "offline"))
    if range_km is not None:
        msgs.append((f"{base}/range", f"{range_km:.0f}"))

    # Plugged in = at one of our chargers with the cable in; away = not.
    plugged = charger.extra.get("plugged") if charger is not None else False
    if plugged is not None:
        msgs.append((f"{base}/plugged", "ON" if plugged else "OFF"))
    # Where the car is and what it draws there (0 / OFF when away), so a
    # dashboard tile follows the car to whichever charger it is at.
    msgs.append((f"{base}/location", (charger_label or asset.device_id) if asset.device_id else "away"))
    power_w = (charger.power_w or 0.0) if charger is not None else 0.0
    msgs.append((f"{base}/charging_power", f"{max(power_w, 0.0) / 1000:.2f}"))
    msgs.append((f"{base}/charging_now", "ON" if power_w > _CHARGING_W else "OFF"))
    return msgs


# ------------------------------------------------------------------
# Pure helpers — device sub-devices
# ------------------------------------------------------------------

def select_discovery_devices(
    devices: Mapping[str, DeviceSpec],
    built: Collection[str],
    identities: Mapping[str, str] | None = None,
) -> list[DiscoveryDevice]:
    """Pick the configured devices to expose as HA sub-devices.

    *built* are the ids of the devices that were actually built.
    Skipped: devices fed from Home Assistant (plugin source
    ``homeassistant``), virtual devices without readings, devices that
    failed to build, and devices with ``ha_discovery: false``.  The HA
    device name is the device's ``label:`` (or its id, title-cased).
    """
    out: list[DiscoveryDevice] = []
    for device_id, spec in devices.items():
        type_name = spec.type
        if (
            device_id not in built
            or plugin_registry.source_of(type_name) in _NOT_PUBLISHED_SOURCES
            or not spec.ha_discovery
        ):
            continue
        out.append(DiscoveryDevice(
            device_id=device_id,
            name=spec.display_name,
            category=spec.category,
            model=type_name or "device",
            published_id=(identities or {}).get(device_id),
        ))
    return out


def device_config_topics(identity: str) -> list[str]:
    """Every discovery topic a sub-device published as *identity* can have
    (to remove its entities)."""
    return [f"{_DISC}/sensor/nw_dev_{identity}_{field.key}/config" for _source, field in _DEVICE_FIELDS]


def _device_value(source: str, field: _Field, state: DeviceState) -> float | None:
    raw = getattr(state, field.key, None) if source == "attr" else state.extra.get(field.key)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def _device_fields_present(
    device: DiscoveryDevice, state: DeviceState | None
) -> list[_Field]:
    """The fields *state* has a numeric value for (in table order)."""
    if state is None:
        return []
    skip = _CATEGORY_SKIP_FIELDS.get(device.category, frozenset())
    return [
        field for source, field in _DEVICE_FIELDS
        if field.key not in skip and _device_value(source, field, state) is not None
    ]


def _device_sensor_config(device: DiscoveryDevice, field: _Field) -> tuple[str, dict]:
    """Discovery (topic, config) for one sensor of a sub-device."""
    uid = f"nw_dev_{device.identity}_{field.key}"
    base = f"{_DEVICE_BASE}/{device.device_id}"
    config: dict[str, Any] = {
        "unique_id": uid,
        "name": field.name,
        "device": {
            "identifiers": [f"nornwatt_device_{device.identity}"],
            "name": device.name,
            "manufacturer": "Nornwatt",
            "model": device.model,
            "via_device": _SITE_DEVICE["identifiers"][0],
        },
        "state_topic": f"{base}/{field.key}",
        "availability": [
            {"topic": _STATUS_TOPIC},
            {"topic": f"{base}/available"},
        ],
        "availability_mode": "all",
    }
    for key in ("unit", "device_class", "state_class", "entity_category", "icon"):
        value = getattr(field, key)
        if value is not None:
            config["unit_of_measurement" if key == "unit" else key] = value
    return f"{_DISC}/sensor/{uid}/config", config


def _device_reading_messages(
    device: DiscoveryDevice, state: DeviceState | None
) -> list[tuple[str, str]]:
    """Live (topic, payload) messages for one sub-device.

    The device counts as available while it reports anything at all — the
    plugins' ``available`` flag can mean more than reachability (an openWB
    chargepoint is "unavailable" whenever no car is plugged in, yet its
    power reading is valid).
    """
    base = f"{_DEVICE_BASE}/{device.device_id}"
    present = _device_fields_present(device, state)
    online = state is not None and (state.available or bool(present))
    msgs: list[tuple[str, str]] = [(f"{base}/available", "online" if online else "offline")]
    if state is None:
        return msgs
    by_key = {field.key: source for source, field in _DEVICE_FIELDS}
    for field in present:
        value = _device_value(by_key[field.key], field, state)
        msgs.append((f"{base}/{field.key}", format(value, field.fmt)))
    return msgs
