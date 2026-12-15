"""Optimizer protocol and OptimizationContext."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from .models import (
    DeviceState,
    EnergyPlan,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    ThresholdConstraints,
)

if TYPE_CHECKING:
    from ..assets.ev import EvChargingGoal
    from .constraint import Constraint
    from .power_charge import PowerChargeContext
    from .tariff import TariffModel
    from .thermal_model import ThermalModel


@dataclass
class SecondaryTariffLoad:
    """An inflexible load that is metered and billed separately.

    Typical case: a heat pump on its own tariff behind a cascaded meter
    (German "Messkonzept 8").  Everything the optimizer can move — batteries,
    EV chargers, threshold devices — sits on the *primary* metering point and
    pays the primary import price for every extra kWh.  This load pays its
    own price instead, and it is supplied by the primary side's surplus (PV,
    battery discharge) before that surplus is exported to the grid.

    load:
        Forecast power in kW.  It must also be contained in the context's
        ``ForecastQuantity.CONSUMPTION`` series, which is the site total.
    prices:
        Import price of this load's tariff in €/kWh.
    """

    tariff_id: str
    load: list[ForecastPoint]
    prices: list[ForecastPoint]


@dataclass
class OptimizationContext:
    """Everything the Optimizer needs to produce an EnergyPlan.

    Built by the planning loop and passed to the optimizer unchanged.

    fields
    ------
    device_states:
        Latest state snapshot per device, keyed by ``device_id``.
    storage_constraints:
        Physical limits declared by storage devices.
    tariffs:
        Active tariff models keyed by ``tariff_id``.
    feed_in_tariff_id:
        The site's feed-in tariff (``AppConfig.feed_in_tariff_id``): what
        every kWh fed in pays.  ``None``: nothing is paid.
    forecasts:
        Forecast series keyed by ``ForecastQuantity``.
    constraints:
        Active hard and soft constraints (e.g. EV charging deadlines).
    horizon:
        Planning window.  Defaults to 24 h.
    outlook:
        Time after the horizon planned along in coarse steps.
    battery_cost_basis:
        Cost basis per storage device (from the planner ledger).  The MILP
        values energy left at the end of the plan at this basis plus the
        battery's wear per stored kWh, so it won't use it for less.
    """

    device_states: dict[str, DeviceState]
    storage_constraints: list[StorageConstraints] = field(default_factory=list)
    threshold_constraints: list[ThresholdConstraints] = field(default_factory=list)
    """Physical limits for threshold-controlled devices (coolers, dehumidifiers, …).

    Each entry drives binary on/off scheduling in the MILP: the optimizer
    plans when to run these devices so the measured value stays within
    ``[bottom_threshold, top_threshold]`` at minimum energy cost.
    The current measured value must be in ``device_states[id].extra["measured_value"]``.
    """
    tariffs: dict[str, TariffModel] = field(default_factory=dict)
    feed_in_tariff_id: str | None = None
    forecasts: dict[ForecastQuantity, list[ForecastPoint]] = field(default_factory=dict)
    constraints: list[Constraint] = field(default_factory=list)
    horizon: timedelta = field(default_factory=lambda: timedelta(hours=24))
    outlook: timedelta = field(default_factory=timedelta)
    """Time after ``horizon`` that is planned along in coarse steps, on
    estimated prices and the forecasts that reach that far (#110).  Its
    slots are not part of the plan's intents; they let the plan see a
    deadline or a cheap day after the horizon.  Zero = none."""
    price_low: list[ForecastPoint] = field(default_factory=list)
    """Lower edge of the range of the estimated import prices (€/kWh), for
    the timestamps that have one (inside the horizon and in the outlook).
    A timestamp with an edge is an estimated price; a published one has
    none.  Grid-bought battery energy used at an estimated price is counted
    at this edge (the optimizer's ``estimated_price_caution``)."""
    price_high: list[ForecastPoint] = field(default_factory=list)
    """Upper edge of the range of the estimated import prices (€/kWh), for
    the timestamps that have one.  A battery charging from the grid at an
    estimated price is counted at this edge (``estimated_price_caution``)."""
    price_estimated: dict[datetime, bool] = field(default_factory=dict)
    """Per tariff slot start: whether the import price from there on is an
    estimate (not published yet).  The plan's reasons say "estimated" when
    they quote such a price; empty = all published."""
    battery_cost_basis: dict[str, float] = field(default_factory=dict)
    """Cost basis (€/kWh) per storage device, supplied by the planner ledger.

    The optimizer values energy left at the end of the plan at this basis plus
    the battery's wear per stored kWh (``degradation_cost_per_kwh``; added by
    the optimizer, not stored here), so it does not use stored energy for less
    than it cost.  A device absent from this dict has a basis of 0 (its end
    value is its wear alone)."""
    battery_refill_kwh: dict[str, float] = field(default_factory=dict)
    """Energy (kWh stored) each battery can expect to take in from PV surplus
    in the 24 h after the horizon.  Energy left at the end above
    ``max − refill`` would only push that PV out to the grid, so it is worth
    the feed-in price, not basis + wear.  Missing = unknown (the whole end
    energy is worth basis + wear)."""
    ev_charging_goals: list[EvChargingGoal] = field(default_factory=list)
    secondary_loads: list[SecondaryTariffLoad] = field(default_factory=list)
    """Separately billed inflexible loads — see ``SecondaryTariffLoad``.

    When present, ``ForecastQuantity.PRICE`` is the *primary* tariff's price
    and each entry here is carved out of the total consumption and priced at
    its own tariff.  Empty (the default) means one price for the whole site.
    """
    max_import_kw: float | None = None
    """Grid connection limit (kW) on import at the connection point, all
    tariffs together — from ``max_import_kw`` on the topology root.  None = no
    limit.  The realtime control loop enforces it per tick as well.
    """
    power_charges: PowerChargeContext | None = None
    """Power-dependent charges of the grid connection (``core/power_charge``)
    with this month's peak and the running interval's import.  None = none."""
    thermal_models: dict[str, ThermalModel] = field(default_factory=dict)
    """Thermal model per threshold device (learned, see ``core/thermal_model``).
    Devices without an entry use the configured constant rates."""
    ambient_forecasts: dict[str, list[ForecastPoint]] = field(default_factory=dict)
    """Ambient forecast per threshold device whose model has an ambient term."""
    threshold_state_since: dict[str, tuple[bool, datetime]] = field(default_factory=dict)
    """Per threshold device: the on/off state the control loop last switched
    it to and when (``ThresholdControlContributor.state_since``).  The
    optimizer holds a device in that state for what is left of its minimum
    run or off time, as the control loop will.  Missing = no hold."""
    now: datetime | None = None
    """The moment the plan is made.  None: the current time.  Set when the
    context is recorded, so a replay solves for the same moment (#68)."""
    producer_device_ids: set[str] = field(default_factory=set)
    """Device IDs of category pv (PV panels).

    When non-empty, the live-PV floor in the MILP reads ONLY these devices.
    Without this, bidirectional meters reporting negative power (exporting)
    would be mistakenly counted as PV production.
    """
    """Active EV charging goals (one per connected chargepoint with a target).

    Each goal carries the current SoC, deadline, phase1/phase2 energy split,
    and charge-curve data.  The MILP optimizer uses these to schedule grid
    charging slots while respecting the departure deadline.
    """


class Optimizer(Protocol):
    """Receives current state and forecasts; returns an EnergyPlan.

    The algorithm is a replaceable module.  The default is MILP (Mixed
    Integer Linear Programming via ``pulp``).  The same interface supports
    rule-based schedulers, ML models, or LLM-driven planners.
    """

    async def optimize(self, context: OptimizationContext) -> EnergyPlan:
        """Compute and return the optimal EnergyPlan for the given context."""
        ...
