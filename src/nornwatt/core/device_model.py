"""Unified device model: categories, capabilities, params and connections.

Every entry of the ``devices:`` config section is parsed into a
``DeviceSpec``: *what* the device is (``category``), *what it can do*
(``capabilities``, each bound to a data source), its model parameters
(``params``) and how it is linked to other devices (connections).  The plugin
``type:`` says *how* to talk to the device; all remaining keys are the
plugin's own settings (host, profile, …).

Config shape::

    devices:
      - id: main_grid_meter
        category: meter                     # no metered_by: the grid connection
        type: tasmota                       # plugin
        host: 192.168.1.20                  # plugin settings
        profile: iskra_mt175
        import_tariff: household            # tariffs of the devices behind it
        export_tariff: feed_in
        params: { max_import_kw: 24 }

      - id: pv_production
        category: pv
        type: homeassistant_sensor
        capabilities:
          power_w: { entity: sensor.power_production_pv, invert_sign: true }
        metered_by: main_grid_meter

Each category has a schema (``CATEGORY_SCHEMAS``) with the capabilities it
requires or may bind, the params it accepts and the connections it may have.
``parse_devices`` checks a config against them and raises
``DeviceConfigError`` listing every problem; the plugin-specific checks
(known ``type``, category allowed for that plugin, capabilities provided by
the plugin) are in ``loader/device_loader.validate_plugins``.  The schemas
are also meant to drive a configuration UI later.

Connections
-----------
``metered_by``     the meter this device sits behind.  Builds the metering
                   tree (``core/topology.build_topology``) whose root is the
                   meter without ``metered_by`` — the grid connection.
``controlled_by``  the switch (or charger) that executes this device's plan.
``included_in``    a consumer whose meter already contains this consumer's
                   load (HA Energy dashboard nesting, residual learning).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .appearance import known_colour
from .category_schemas import (  # noqa: F401  (re-exported: the device model as one import)
    _GRID_PARAMS,
    ACTIVE,
    CAPABILITY_TITLES,
    CATEGORY_SCHEMAS,
    CHARGER_BASELINES,
    CONTROL_MODES,
    GUEST_MODES,
    OBSERVE,
    READ_EVERY_LABEL,
    UNAVAILABLE_AFTER_LABEL,
    Capability,
    CategorySchema,
    ConnectionType,
    DeviceCategory,
    parse_time_of_day,
)
from .param_spec import (  # noqa: F401  (re-exported: the device model as one import)
    DeviceConfigError,
    ParamSpec,
    check_fields,
    file_keys,
    humanize,
    specs_to_dict,
)

#: Categories the control loop commands — the only ones ``control:`` is for.
CONTROLLED_CATEGORIES = frozenset({
    DeviceCategory.BATTERY, DeviceCategory.CHARGER, DeviceCategory.THERMAL_LOAD,
})


# ---------------------------------------------------------------------------
# Purpose: what a device is for (how the UI groups devices)
# ---------------------------------------------------------------------------


class Purpose(str, Enum):
    """What a device is *for*.  The category says how Nornwatt treats a
    device (a heat pump that is only measured is a ``consumer``); the purpose
    says where a user looks for it (heating and cooling)."""

    GENERATION = "generation"
    STORAGE = "storage"
    MOBILITY = "mobility"
    HEATING_COOLING = "heating_cooling"
    APPLIANCE = "appliance"
    METERING = "metering"


_CATEGORY_PURPOSE = {
    DeviceCategory.PV: Purpose.GENERATION,
    DeviceCategory.BATTERY: Purpose.STORAGE,
    DeviceCategory.VEHICLE: Purpose.MOBILITY,
    DeviceCategory.CHARGER: Purpose.MOBILITY,
    DeviceCategory.THERMAL_LOAD: Purpose.HEATING_COOLING,
    DeviceCategory.CONSUMER: Purpose.APPLIANCE,
    DeviceCategory.SWITCH: Purpose.APPLIANCE,
    DeviceCategory.METER: Purpose.METERING,
    DeviceCategory.SENSOR: Purpose.METERING,
}


def controlled_devices(switch_id: str, specs: Mapping[str, DeviceSpec]) -> list[str]:
    """The devices whose plan *switch_id* executes (``controlled_by`` reversed)."""
    return [s.id for s in specs.values() if s.controlled_by == switch_id]


def device_purpose(spec: DeviceSpec, specs: Mapping[str, DeviceSpec]) -> Purpose:
    """What *spec* is for: fixed by the category, chosen for a consumer
    (``params.purpose``), and for a switch that of the device it switches."""
    if spec.category is DeviceCategory.CONSUMER:
        try:
            return Purpose(spec.params.get("purpose") or Purpose.APPLIANCE.value)
        except ValueError:
            return Purpose.APPLIANCE
    if spec.category is DeviceCategory.SWITCH:
        for target in controlled_devices(spec.id, specs):
            return device_purpose(specs[target], specs)
    return _CATEGORY_PURPOSE[spec.category]


def history_fields(category: DeviceCategory) -> tuple[str, ...]:
    """Fields of ``history:`` (past data from Home Assistant) for *category*:
    the power, and the state of charge of what has one."""
    if category in (DeviceCategory.BATTERY, DeviceCategory.VEHICLE):
        return ("power", "soc")
    return ("power",)


def _entity_id(value: Any) -> bool:
    return isinstance(value, str) and "." in value


def history_source_problem(field_name: str, source: Any) -> str | None:
    """What is wrong with one ``history:`` field, or ``None``.

    An entity id, ``{entity: …}``, or for ``power`` one entity per direction
    (``{import_entity: …, export_entity: …}``) — the forms of a binding."""
    if _entity_id(source):
        return None
    if not isinstance(source, Mapping):
        return "must be a Home Assistant entity id or a mapping"
    keys = set(source)
    if keys == {"entity"} and _entity_id(source["entity"]):
        return None
    if field_name == "power" and keys == {"import_entity", "export_entity"}:
        if all(_entity_id(source[k]) for k in keys):
            return None
        return "import_entity and export_entity must be Home Assistant entity ids"
    allowed = "entity" + (" or import_entity + export_entity" if field_name == "power" else "")
    return f"expects {allowed}"


# ---------------------------------------------------------------------------
# DeviceSpec
# ---------------------------------------------------------------------------

#: Keys of a device entry that belong to the model; all others are plugin settings.
MODEL_KEYS = frozenset({
    "id", "label", "color", "category", "type", "import_tariff", "export_tariff", "default",
    "forecast", "learning", "history",
    "capabilities", "params", "ha_discovery", "energy_dashboard", "control",
    *(c.value for c in ConnectionType),
})


@dataclass
class DeviceSpec:
    """One configured device."""

    id: str
    category: DeviceCategory
    type: str
    """Plugin type name: how to talk to the device."""
    label: str | None = None
    color: str | None = None
    """The device's colour in the UI: a swatch of ``core/appearance`` (None:
    automatic).  An unknown name is dropped while loading."""
    import_tariff: str | None = None
    """Purchase tariff: on a meter, that of the devices behind it; on any
    other device an override (``core/tariff_resolution``)."""
    export_tariff: str | None = None
    """Feed-in tariff, as ``import_tariff``."""
    default: bool = False
    """Meters only: the meter whose tariffs the devices outside the metering
    tree are billed on (``core/tariff_resolution``)."""
    capabilities: dict[Capability, dict[str, Any]] = field(default_factory=dict)
    """Explicit capability bindings (``{entity: …}``, ``{field: …}``)."""
    params: dict[str, Any] = field(default_factory=dict)
    """Category model parameters (validated against the category schema)."""
    settings: dict[str, Any] = field(default_factory=dict)
    """Plugin settings (host, profile, …), validated by the plugin."""
    metered_by: str | None = None
    controlled_by: str | None = None
    included_in: str | None = None
    forecast: dict[str, Any] | None = None
    learning: bool | dict[str, Any] = True
    """Default learning for consumers (see ``loader/forecast_config``)."""
    history: dict[str, Any] | None = None
    """Home Assistant entities with this device's past data (``power``,
    ``soc``), imported once as hourly history (``core/history_import``).
    Each is an entity id, ``{entity: …}``, or — power only — one entity per
    direction ``{import_entity: …, export_entity: …}``, as in bindings."""
    ha_discovery: bool = True
    energy_dashboard: str | None = None
    """Statistic id this device was imported from (HA Energy dashboard)."""
    control: str | None = None
    """``observe`` / ``active`` (``CONTROL_MODES``) for a device the control
    loop commands.  Not set = ``active``: configurations from before observe
    mode keep controlling their devices.  Devices added from the UI, presets
    or the onboarding are written with ``control: observe``."""

    @property
    def controlled(self) -> bool:
        """Whether the control loop commands this device."""
        return self.category in CONTROLLED_CATEGORIES

    @property
    def observed(self) -> bool:
        """A controlled device in observe mode: planned, never commanded."""
        return self.controlled and self.control == OBSERVE

    @property
    def display_name(self) -> str:
        return self.label or self.id.replace("_", " ").title()

    def binding(self, capability: Capability) -> dict[str, Any] | None:
        return self.capabilities.get(capability)

    def bound_entity(self, capability: Capability) -> str | None:
        """The HA entity bound to *capability*, if its state is the value as is.

        ``None`` when nothing is bound, or the binding reads an attribute,
        scales the value or combines entities: the entity's history (learned
        forecasts and models) would then not be the capability's value.
        """
        b = self.capabilities.get(capability) or {}
        if any(b.get(key) not in (None, "", 1, 1.0) for key in ("attribute", "scale")):
            return None
        entity = b.get("entity")
        return entity if isinstance(entity, str) and entity else None

    def plugin_config(self) -> dict[str, Any]:
        """The flat dict handed to the plugin factory: settings, params,
        ``category``, connections and ``capabilities`` (keyed by name)."""
        cfg: dict[str, Any] = {**self.settings, **self.params}
        cfg["type"] = self.type
        cfg["category"] = self.category.value
        for conn in ConnectionType:
            if (target := getattr(self, conn.value)) is not None:
                cfg[conn.value] = target
        cfg["capabilities"] = {c.value: dict(b) for c, b in self.capabilities.items()}
        return cfg

    def to_dict(self) -> dict[str, Any]:
        """Config form of this device (as written in config.yaml)."""
        out: dict[str, Any] = {"id": self.id, "category": self.category.value, "type": self.type}
        if self.label:
            out["label"] = self.label
        if self.color:
            out["color"] = self.color
        if self.import_tariff:
            out["import_tariff"] = self.import_tariff
        if self.export_tariff:
            out["export_tariff"] = self.export_tariff
        if self.default:
            out["default"] = True
        out.update(self.settings)
        if self.capabilities:
            out["capabilities"] = {c.value: dict(b) for c, b in self.capabilities.items()}
        if self.params:
            out["params"] = dict(self.params)
        for conn in ConnectionType:
            if (target := getattr(self, conn.value)) is not None:
                out[conn.value] = target
        if self.forecast is not None:
            out["forecast"] = self.forecast
        if self.learning is not True:
            out["learning"] = self.learning
        if self.history:
            out["history"] = dict(self.history)
        if not self.ha_discovery:
            out["ha_discovery"] = False
        if self.energy_dashboard:
            out["energy_dashboard"] = self.energy_dashboard
        if self.control:
            out["control"] = self.control
        return out


# ---------------------------------------------------------------------------
# Parsing and validation
# ---------------------------------------------------------------------------


def parse_device(device_id: str, raw: Mapping[str, Any], errors: list[str]) -> DeviceSpec | None:
    """Parse one device entry; append problems to *errors*."""
    where = f"device {device_id!r}"
    start = len(errors)

    raw_cat = raw.get("category")
    if raw_cat is None:
        if "role" in raw:
            errors.append(f"{where}: 'role:' was replaced by 'category:' "
                          f"(one of {', '.join(c.value for c in DeviceCategory)})")
        else:
            errors.append(f"{where}: 'category:' is required "
                          f"(one of {', '.join(c.value for c in DeviceCategory)})")
        return None
    if raw_cat == "grid_meter":
        errors.append(f"{where}: category 'grid_meter' was merged into 'meter' — write "
                      "'category: meter' (the meter without 'metered_by' is the grid connection)")
        return None
    try:
        category = DeviceCategory(raw_cat)
    except ValueError:
        errors.append(f"{where}: unknown category {raw_cat!r} "
                      f"(one of {', '.join(c.value for c in DeviceCategory)})")
        return None
    schema = CATEGORY_SCHEMAS[category]

    type_name = raw.get("type")
    if not isinstance(type_name, str) or not type_name:
        errors.append(f"{where}: 'type:' (the plugin) is required")

    # Capabilities
    capabilities: dict[Capability, dict[str, Any]] = {}
    raw_caps = raw.get("capabilities") or {}
    if not isinstance(raw_caps, Mapping):
        errors.append(f"{where}: 'capabilities:' must be a mapping of capability → binding")
        raw_caps = {}
    for name, binding in raw_caps.items():
        try:
            cap = Capability(name)
        except ValueError:
            errors.append(f"{where}: unknown capability {name!r} "
                          f"(one of {', '.join(c.value for c in Capability)})")
            continue
        if cap not in schema.capabilities:
            errors.append(f"{where}: capability {cap.value!r} is not allowed for category "
                          f"{category.value!r} (allowed: {_names(schema.capabilities)})")
            continue
        if not isinstance(binding, Mapping) or not binding:
            errors.append(f"{where}: capability {cap.value!r} needs a binding such as "
                          "{entity: sensor.…}")
            continue
        capabilities[cap] = dict(binding)

    # Params
    params: dict[str, Any] = {}
    raw_params = raw.get("params") or {}
    if not isinstance(raw_params, Mapping):
        errors.append(f"{where}: 'params:' must be a mapping")
        raw_params = {}
    for name, value in raw_params.items():
        spec = schema.params.get(name)
        if spec is None and name == "previous_ids":
            errors.append(f"{where}: params.previous_ids is no longer used — remove it (stored "
                          "plans were moved to the vehicle long ago)")
            continue
        if spec is None:
            allowed = ", ".join(schema.params) or "none"
            errors.append(f"{where}: unknown param {name!r} for category {category.value!r} "
                          f"(allowed: {allowed})")
            continue
        if (problem := spec.check(value)) is not None:
            errors.append(f"{where}: params.{name} {problem}")
            continue
        params[name] = float(value) if spec.kind is float else value
    for name, spec in schema.params.items():
        if spec.required and name not in raw_params:
            errors.append(f"{where}: params.{name} is required for category {category.value!r}"
                          + (f" ({spec.description})" if spec.description else ""))

    # Connections
    connections: dict[ConnectionType, str] = {}
    for conn in ConnectionType:
        target = raw.get(conn.value)
        if target is None:
            continue
        if conn not in schema.connections:
            errors.append(f"{where}: category {category.value!r} cannot have '{conn.value}'")
            continue
        if not isinstance(target, str) or not target:
            errors.append(f"{where}: '{conn.value}' must be a device id")
            continue
        connections[conn] = target

    settings = {k: v for k, v in raw.items() if k not in MODEL_KEYS}
    if "role" in settings:
        errors.append(f"{where}: 'role:' was replaced by 'category:'")
    if "topology" in settings:
        errors.append(f"{where}: unexpected key 'topology'")
    for name in settings:
        if name in schema.params:
            errors.append(f"{where}: {name!r} is a model parameter — move it under 'params:'")

    forecast = raw.get("forecast")
    if forecast is not None and not isinstance(forecast, Mapping):
        errors.append(f"{where}: 'forecast:' must be a mapping")
    learning = raw.get("learning", True)
    if not isinstance(learning, (bool, Mapping)):
        errors.append(f"{where}: 'learning:' must be true, false or a mapping")
    history = raw.get("history")
    if history is not None:
        allowed = history_fields(category)
        if not isinstance(history, Mapping):
            errors.append(f"{where}: 'history:' must map {', '.join(allowed)} to entities")
        else:
            for key, source in history.items():
                if key not in allowed:
                    errors.append(f"{where}: history: unknown field {key!r} "
                                  f"(allowed: {', '.join(allowed)})")
                elif (problem := history_source_problem(key, source)) is not None:
                    errors.append(f"{where}: history: {key}: {problem}")
    if "tariff" in raw:
        errors.append(f"{where}: 'tariff:' was replaced by 'import_tariff:' (and "
                      "'export_tariff:' for feed-in); a meter's tariffs apply to the devices "
                      "behind it")
    tariffs: dict[str, str | None] = {}
    for key in ("import_tariff", "export_tariff"):
        value = raw.get(key)
        if value is not None and not isinstance(value, str):
            errors.append(f"{where}: '{key}:' must be a tariff id")
        tariffs[key] = value or None
    default = raw.get("default", False)
    if not isinstance(default, bool):
        errors.append(f"{where}: 'default:' must be true or false")
    elif default and category is not DeviceCategory.METER:
        errors.append(f"{where}: 'default:' is only for meters (the meter whose tariffs the "
                      "devices outside the metering tree are billed on)")
    control = raw.get("control")
    if control is not None:
        if control not in CONTROL_MODES:
            errors.append(f"{where}: 'control:' must be one of {', '.join(CONTROL_MODES)}")
        elif category not in CONTROLLED_CATEGORIES:
            errors.append(f"{where}: 'control:' is only for devices Nornwatt commands "
                          f"({_names(CONTROLLED_CATEGORIES)})")

    if len(errors) > start:
        return None
    label = raw.get("label")
    return DeviceSpec(
        id=device_id,
        category=category,
        type=str(type_name),
        label=str(label) if label else None,
        color=known_colour(raw.get("color")),
        import_tariff=tariffs["import_tariff"],
        export_tariff=tariffs["export_tariff"],
        default=default is True,
        capabilities=capabilities,
        params=params,
        settings=settings,
        metered_by=connections.get(ConnectionType.METERED_BY),
        controlled_by=connections.get(ConnectionType.CONTROLLED_BY),
        included_in=connections.get(ConnectionType.INCLUDED_IN),
        forecast=dict(forecast) if forecast is not None else None,
        learning=dict(learning) if isinstance(learning, Mapping) else learning,
        history={str(k): (dict(v) if isinstance(v, Mapping) else str(v))
                 for k, v in history.items() if v} or None
        if isinstance(history, Mapping) else None,
        ha_discovery=raw.get("ha_discovery", True) is not False,
        energy_dashboard=raw.get("energy_dashboard"),
        control=control,
    )


def parse_devices(raw: Mapping[str, Mapping[str, Any]]) -> dict[str, DeviceSpec]:
    """Parse and validate the normalised ``devices:`` section.

    Raises ``DeviceConfigError`` with every problem found.
    """
    errors: list[str] = []
    specs: dict[str, DeviceSpec] = {}
    for device_id, entry in raw.items():
        if not isinstance(entry, Mapping):
            errors.append(f"device {device_id!r}: must be a mapping")
            continue
        spec = parse_device(device_id, entry, errors)
        if spec is not None:
            specs[device_id] = spec
    if not errors:
        errors.extend(validate_connections(specs))
    if errors:
        raise DeviceConfigError(errors)
    return specs


def _thermal_load_errors(spec: DeviceSpec, specs: Mapping[str, DeviceSpec]) -> list[str]:
    """A thermal load needs a switch with a rated power or a power sensor
    (its power while on is then learned), or its own rated power when it
    switches itself; and a valid range."""
    errors: list[str] = []
    where = f"device {spec.id!r}"
    bottom, top = spec.params.get("bottom_threshold"), spec.params.get("top_threshold")
    if isinstance(bottom, (int, float)) and isinstance(top, (int, float)) and bottom >= top:
        errors.append(f"{where}: params.bottom_threshold ({bottom:g}) must be below "
                      f"top_threshold ({top:g})")
    if not spec.controlled_by:
        if spec.params.get("rated_power_w") is None:
            errors.append(f"{where}: a thermal_load needs 'controlled_by: <switch device>', "
                          "or 'params: {rated_power_w: …}' when it switches itself "
                          "(a thermostat)")
        return errors
    switch = specs.get(spec.controlled_by)
    if (switch is not None and switch.category is DeviceCategory.SWITCH
            and switch.params.get("rated_power_w") is None
            and Capability.POWER_W not in switch.capabilities):
        errors.append(f"{where}: its switch {switch.id!r} needs a power sensor "
                      "('capabilities: {power_w: …}', the power while on is then learned) "
                      "or 'params: {rated_power_w: …}' (the power the load draws while on)")
    return errors


def validate_connections(specs: Mapping[str, DeviceSpec]) -> list[str]:
    """Check connection targets, the metering tree and the grid meter params."""
    errors: list[str] = []
    for spec in specs.values():
        schema = CATEGORY_SCHEMAS[spec.category]
        for conn in ConnectionType:
            target_id = getattr(spec, conn.value)
            if target_id is None:
                continue
            target = specs.get(target_id)
            where = f"device {spec.id!r}: {conn.value} {target_id!r}"
            if target_id == spec.id:
                errors.append(f"{where} points to itself")
            elif target is None:
                errors.append(f"{where} is not a configured device")
            elif target.category not in schema.connections[conn]:
                errors.append(f"{where} is a {target.category.value!r}, expected "
                              f"{_names(schema.connections[conn])}")

        if spec.category is DeviceCategory.THERMAL_LOAD:
            errors.extend(_thermal_load_errors(spec, specs))

        if spec.category is DeviceCategory.CHARGER:
            default = spec.params.get("default_vehicle")
            target = specs.get(default) if default else None
            if default and (target is None or target.category is not DeviceCategory.VEHICLE):
                errors.append(f"device {spec.id!r}: params.default_vehicle {default!r} is not a "
                              "configured vehicle")

    controllers: dict[str, list[str]] = {}
    for spec in specs.values():
        if spec.controlled_by:
            controllers.setdefault(spec.controlled_by, []).append(spec.id)
    for switch_id, users in controllers.items():
        if len(users) > 1:
            errors.append(f"device {switch_id!r} controls more than one device: "
                          + ", ".join(users))

    grid_meters = [s for s in specs.values() if is_grid_meter(s)]
    if len(grid_meters) > 1:
        errors.append("only one meter can be the grid connection (the meter without "
                      "'metered_by'), found: " + ", ".join(s.id for s in grid_meters)
                      + " — give the sub-meters 'metered_by: <meter>'")
    defaults = [s.id for s in specs.values() if s.default]
    if len(defaults) > 1:
        errors.append("only one meter can be the default meter, found: " + ", ".join(defaults))
    for spec in specs.values():
        if spec.category is DeviceCategory.METER and spec.metered_by is not None:
            for name in _GRID_PARAMS:
                if name in spec.params:
                    errors.append(f"device {spec.id!r}: params.{name} belongs to the grid "
                                  "connection meter (the meter without 'metered_by')")
    if errors:
        return errors

    # metered_by must form a tree under the grid meter
    for spec in specs.values():
        seen = [spec.id]
        node = spec
        while node.metered_by is not None:
            if node.metered_by in seen:
                errors.append("metered_by forms a loop: " + " → ".join([*seen, node.metered_by]))
                break
            seen.append(node.metered_by)
            node = specs[node.metered_by]
        else:
            if len(seen) > 1 and not is_grid_meter(node):
                errors.append(f"device {spec.id!r}: metered_by chain ends at {node.id!r}, "
                              "which is not a meter")

    for gm in grid_meters:
        for dev_id in gm.params.get("curtail_order", []):
            if dev_id not in specs:
                errors.append(f"device {gm.id!r}: params.curtail_order names unknown "
                              f"device {dev_id!r}")
    return errors


def is_grid_meter(spec: DeviceSpec) -> bool:
    """True for the grid connection meter: the meter that is behind no other."""
    return spec.category is DeviceCategory.METER and spec.metered_by is None


def _names(items: frozenset[Any]) -> str:
    return ", ".join(sorted(i.value for i in items)) or "none"


