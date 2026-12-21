"""All per-device learners of a configuration, built in one place.

``build_learners`` is what the application calls; the ``build_*_learners``
functions of the single modules stay for the cases that need one kind alone
(the power while on is needed before the devices are composed).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...core.device_model import DeviceSpec
from ...core.models import StorageConstraints, ThresholdConstraints
from .efficiency import EfficiencyLearner, build_efficiency_learners
from .habits import HabitsLearner, build_habits_learners
from .on_power import OnPowerLearner, build_on_power_learners
from .power_curve import PowerCurveLearner, build_power_curve_learners
from .regulation import RegulationLearner, build_regulation_learners
from .thermal import ThermalLearner, build_thermal_learners


@dataclass
class Learners:
    """The learners of a configuration, each map keyed by device id."""

    on_power: dict[str, OnPowerLearner] = field(default_factory=dict)
    """Switches with a power sensor: their power while on."""
    thermal: dict[str, ThermalLearner] = field(default_factory=dict)
    """Thermal loads: how fast their value changes."""
    efficiency: dict[str, EfficiencyLearner] = field(default_factory=dict)
    """Batteries: round-trip efficiency and self-consumption."""
    power_curve: dict[str, PowerCurveLearner] = field(default_factory=dict)
    """Batteries and cars: charge / discharge power by state of charge."""
    habits: dict[str, HabitsLearner] = field(default_factory=dict)
    """Cars: driving habits."""
    regulation: dict[str, RegulationLearner] = field(default_factory=dict)
    """Batteries: what they leave at the meter while regulating."""


def build_learners(
    devices: Mapping[str, DeviceSpec],
    storage_constraints: list[StorageConstraints],
    threshold_constraints: list[ThresholdConstraints],
    *,
    ha_client: Any,
    storage: Any,
    data_dir: Path | None,
    on_power: dict[str, OnPowerLearner] | None = None,
) -> Learners:
    """Every learner of the configured *devices*.

    *storage_constraints* / *threshold_constraints*: the batteries and thermal
    loads as composed from the devices.  *on_power*: the learners of the
    power while on when they were built already (composing the devices needs
    them); otherwise they are built here.
    """
    return Learners(
        on_power=on_power if on_power is not None
        else build_on_power_learners(devices, ha_client, data_dir),
        thermal=build_thermal_learners(threshold_constraints, devices, ha_client, data_dir),
        efficiency=build_efficiency_learners(storage_constraints, devices, storage, data_dir),
        power_curve=build_power_curve_learners(storage_constraints, devices, data_dir),
        habits=build_habits_learners(devices, ha_client, storage, data_dir),
        regulation=build_regulation_learners(storage_constraints, data_dir),
    )
