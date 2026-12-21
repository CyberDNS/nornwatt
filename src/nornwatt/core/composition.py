"""Composition: from configured devices to optimizer and control inputs.

The optimizer (``OptimizationContext``) and the control contributors keep
their shape; this step derives their inputs from the ``DeviceSpec`` list
(``core/device_model``):

==========================  ==========================================
devices                     composed into
==========================  ==========================================
``battery``                 ``StorageConstraints`` (from ``params``)
``thermal_load`` + switch   ``ThresholdConstraints`` (thresholds and rates
                            from the load, rated power from its switch)
``metered_by`` connections  the metering tree (``TopologyNode``)
grid meter ``params``       the grid connection limit on the tree root
==========================  ==========================================

Vehicles and chargers are composed at runtime by ``assets/fleet.py``
(their sessions change while the app runs).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .category_schemas import BATTERY_PARAMS
from .device_model import DeviceCategory, DeviceSpec
from .models import StorageConstraints, ThresholdConstraints
from .param_spec import spec_value
from .topology import TopologyNode, build_topology


@dataclass
class Composition:
    """Everything composed from the device list."""

    topology: TopologyNode | None
    storage_constraints: list[StorageConstraints]
    threshold_constraints: list[ThresholdConstraints]


ParamDefaults = Callable[[str, Mapping[str, Any]], Mapping[str, Any]]
"""``(plugin type, flat device config) -> params`` the plugin knows for that
hardware (``PluginRegistry.param_defaults``)."""


def compose(
    devices: Mapping[str, DeviceSpec], param_defaults: ParamDefaults | None = None,
    switch_power_w: Mapping[str, float | None] | None = None,
) -> Composition:
    """Compose the optimizer / control inputs from validated *devices*.

    *param_defaults*: battery parameters a device plugin knows for its
    hardware; they apply where the configuration leaves them out.
    *switch_power_w*: see ``threshold_constraints``."""
    return Composition(
        topology=build_topology(devices),
        storage_constraints=storage_constraints(devices, param_defaults),
        threshold_constraints=threshold_constraints(devices, switch_power_w),
    )


def storage_constraints(
    devices: Mapping[str, DeviceSpec], param_defaults: ParamDefaults | None = None,
) -> list[StorageConstraints]:
    """``StorageConstraints`` for every ``battery``, in config order."""
    return [
        _storage_constraint(
            spec, param_defaults(spec.type, spec.plugin_config()) if param_defaults else {})
        for spec in devices.values()
        if spec.category is DeviceCategory.BATTERY
    ]


def _storage_constraint(
    spec: DeviceSpec, defaults: Mapping[str, Any] | None = None,
) -> StorageConstraints:
    p = {**(defaults or {}), **spec.params}
    cycle_life = p.get("cycle_life")
    purchase_price = p.get("purchase_price_eur")
    margin = p.get("trade_margin_eur_per_kwh")
    return StorageConstraints(
        device_id=spec.id,
        capacity_kwh=float(p["capacity_kwh"]),
        max_charge_kw=float(p["max_charge_kw"]),
        max_discharge_kw=float(p["max_discharge_kw"]),
        charge_efficiency=float(spec_value(BATTERY_PARAMS, p, "charge_efficiency")),
        discharge_efficiency=float(spec_value(BATTERY_PARAMS, p, "discharge_efficiency")),
        min_soc_pct=float(spec_value(BATTERY_PARAMS, p, "min_soc_pct")),
        max_soc_pct=float(spec_value(BATTERY_PARAMS, p, "max_soc_pct")),
        purchase_price_eur=float(purchase_price) if purchase_price is not None else None,
        cycle_life=int(cycle_life) if cycle_life is not None else None,
        capacity_left_pct=float(p.get("capacity_left_pct", 70.0)),
        trade_margin_eur_per_kwh=float(margin) if margin is not None else None,
        no_grid_charge=bool(p.get("no_grid_charge", False)),
        own_meter=str(p.get("own_meter", "zone")),
        standby_w=float(p.get("standby_w", 50.0)),
        self_consumption_w=float(p.get("self_consumption_w", 0.0)),
        charge_loss_w=float(p.get("charge_loss_w", 0.0)),
        discharge_loss_w=float(p.get("discharge_loss_w", 0.0)),
    )


def threshold_constraints(
    devices: Mapping[str, DeviceSpec],
    switch_power_w: Mapping[str, float | None] | None = None,
) -> list[ThresholdConstraints]:
    """``ThresholdConstraints`` for every ``thermal_load`` whose power while
    running is known, in config order.

    The rated power is the switch's (``controlled_by``): the switch is the
    means, the thermal load holds the needs (thresholds, rates, run times).
    *switch_power_w*: the power while on in use per switch (learned or
    configured, ``plugins/learned/on_power``); a switch not in it has its
    ``rated_power_w``.  A switch whose power is not known yet (a measuring
    plug without a configured value, before enough on-time) leaves its
    thermal load out: it is not planned.  A thermal load that switches
    itself (a thermostat) has its own ``rated_power_w``.
    """
    switch_power_w = switch_power_w or {}
    out = []
    for spec in devices.values():
        if spec.category is not DeviceCategory.THERMAL_LOAD:
            continue
        p = spec.params
        switch = devices[spec.controlled_by] if spec.controlled_by else None
        if switch is None:
            rated_w = p.get("rated_power_w")
        elif switch.id in switch_power_w:
            rated_w = switch_power_w[switch.id]
        else:
            rated_w = switch.params.get("rated_power_w")
        if rated_w is None:  # not known yet, or reported by validation
            continue
        out.append(ThresholdConstraints(
            device_id=spec.id,
            bottom_threshold=float(p["bottom_threshold"]),
            top_threshold=float(p["top_threshold"]),
            unit=str(p.get("unit", "°C")),
            direction=str(p.get("direction", "reduces")),  # type: ignore[arg-type]
            rated_power_kw=float(rated_w) / 1000.0,
            active_rate_per_h=float(p["active_rate_per_h"]),
            drift_rate_per_h=float(p["drift_rate_per_h"]),
            min_runtime_h=float(p.get("min_runtime_h", 0.0)),
            min_offtime_h=float(p.get("min_offtime_h", 0.0)),
            label=spec.label or "",
            plan_model=str(p.get("plan_model", "simple")),  # type: ignore[arg-type]
        ))
    return out
