"""What the control loop works on: the live situation of a tick and the protocol of a control contributor."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from ..models import ControlIntent, DeviceState


@dataclass
class _SlotEnergy:
    """Energy a storage device delivered since tracking of a charge intent began."""

    key: tuple[datetime, datetime]
    """(intent timestep, plan created_at) — tracking restarts when it changes."""
    tracked_h: float = 0.0
    delivered_kwh: float = 0.0


def surplus_opportunity_price(
    *,
    site_grid_w: float,
    zone_grid_w: float,
    storage_charge_w: float,
    export_price: float,
    secondary_price: float,
) -> float:
    """Opportunity price (€/kWh) of the default zone's PV surplus.

    With separately billed loads behind a cascaded meter (Messkonzept 8),
    PV surplus leaving the default zone (``zone_grid_w < 0``) first feeds
    those loads and only the rest leaves the site.  So energy the storage
    keeps inside the zone is worth:

    - ``secondary_price`` for the part the separately billed loads would
      otherwise have imported (main meter importing), and
    - ``export_price`` only for the part that would have left the site
      (main meter exporting).

    This is how the planner's two-zone model values it as well.

    Both meter readings are measured with the storage charging at
    ``storage_charge_w``; without that charge both would be lower by the
    same amount.  The charge is split by how much it lowered the main
    meter's import beyond the default zone meter's own import:

        to_secondary = (M⁺ − (M − B)⁺) − (Z⁺ − (Z − B)⁺)
        outflow      = (B − Z)⁺ − (−Z)⁺

    With no charge (``B ≈ 0``) the marginal price applies: the secondary
    price while the zone exports and the main meter imports, else export.
    """
    m, z, b = site_grid_w, zone_grid_w, max(0.0, storage_charge_w)

    def pos(x: float) -> float:
        return max(0.0, x)

    outflow_w = pos(b - z) - pos(-z)
    if outflow_w <= 1.0:
        return secondary_price if (z < 0.0 and m > 0.0) else export_price
    to_secondary_w = (pos(m) - pos(m - b)) - (pos(z) - pos(z - b))
    to_secondary_w = min(outflow_w, max(0.0, to_secondary_w))
    return (
        to_secondary_w * secondary_price + (outflow_w - to_secondary_w) * export_price
    ) / outflow_w


# ──────────────────────────────────────────────────────────────────────────────
# Live situation snapshot
# ──────────────────────────────────────────────────────────────────────────────


@dataclass
class LiveSituation:
    """Snapshot of the energy situation at a single control tick.

    Built by the outer orchestration layer and passed unchanged to
    ``ControlLoop.tick()``.  All contributors receive the same snapshot.
    """

    timestamp: datetime
    """Wall-clock time of this tick (UTC)."""

    grid_power_w: float
    """Net grid power in W.  Positive = importing; negative = exporting (PV surplus)."""

    dt_hours: float
    """Time elapsed since the previous tick, in hours.

    Used by the ledger to compute energy from average power and by the
    spot-floor decay to advance the exponential decay by the right amount.
    """

    device_states: dict[str, DeviceState] = field(default_factory=dict)
    """Latest measured state per device, keyed by ``device_id``."""

    current_price_eur_per_kwh: float = 0.0
    """Current spot / tariff price for grid import (€/kWh).

    Applied to the ledger when a storage device charges from the grid
    (``grid_fill`` mode).
    """

    pv_opportunity_price_eur_per_kwh: float = 0.0
    """Opportunity cost of self-consuming PV instead of exporting it (€/kWh).

    Typically the feed-in tariff (e.g. 0.08 €/kWh).  When PV surplus charges
    the battery in ``idle`` / overflow mode, the ledger records this as the
    effective charge price — the cost of holding each kWh is what you gave
    up by not selling it to the grid.

    Defaults to 0.0 (no feed-in tariff / no opportunity cost).
    """

    pv_power_w: float = 0.0
    """Current PV production in W (positive = generating).

    Used to compute the site-level blended market price.  Defaults to 0.0
    when no PV device is available.
    """

    storage_cost_bases: dict[str, float] = field(default_factory=dict)
    """Cost basis (€/kWh) per storage device, from the BatteryCostLedger.

    Keyed by ``device_id``.  Used by ``market_price_eur_per_kwh`` to include
    the opportunity cost of discharging batteries as a third supply source.
    """

    ev_pv_planned_ids: set[str] = field(default_factory=set)
    """Device ids of EV chargers with a PV-sourced charging intent in the
    current slot (``power_kw > 0`` and ``grid_allowed=False``).

    Populated by ``ControlLoop._compute_setpoints`` each tick.  EV
    contributors WITHOUT a planned charging slot use this to yield: they
    command Stop instead of opportunistic PV mode, so openWB gives the whole
    live surplus to the chargepoint the optimizer allocated it to instead of
    splitting it by its own internal priority.
    """

    ev_pv_reserved_w: float = 0.0
    """PV surplus (W) reserved for PV-planned EVs this tick.

    Sum over ``ev_pv_planned_ids`` of ``max(0, planned_w − actual_w)`` — the
    part of each EV's allocation it has not yet ramped up to.  Storage must
    not absorb this: openWB PV mode reacts to *visible* grid export, both to
    start charging at all and to decide 1→3 phase switching (which takes
    minutes).  A battery grabbing the reserved surplus would starve the EV
    at startup or pin it at its single-phase ceiling.  As the EV ramps up
    (including after a phase switch) the reservation shrinks to 0 and
    batteries get the genuine leftover.  Populated by
    ``ControlLoop._compute_setpoints``.
    """

    default_zone_grid_power_w: float | None = None
    """Grid import power (W) for the default tariff zone, if known.

    When set (typically to the reading of the sub-meter for the default tariff,
    e.g. ``household_meter`` / Z2 in Messkonzept 8), ``market_price_eur_per_kwh``
    uses this value instead of the site-level ``grid_power_w`` (Z1).

    This matters when different circuits are billed under different tariffs
    (e.g. heatpump on flat rate, household on Tibber spot): using Z1 for the
    household battery charge price would inflate the grid fraction when the
    heatpump is running, even though the household circuit may be fully PV-powered.
    """

    secondary_price_eur_per_kwh: float | None = None
    """Import price (€/kWh) of the loads billed on another tariff, if any.

    Set when the site has separately billed loads (e.g. a heat pump on its
    own tariff behind a cascaded meter, Messkonzept 8) and the default zone
    has its own meter.  Surplus leaving the default zone feeds those loads
    before it reaches the grid, so it is worth this price, not the export
    price (see ``pv_opportunity_price_eur_per_kwh_effective``).
    """

    @property
    def storage_charge_w(self) -> float:
        """Measured charging power (W) of the storage devices, ≥ 0."""
        return sum(
            state.power_w
            for dev_id in self.storage_cost_bases
            if (state := self.device_states.get(dev_id)) is not None
            and state.power_w is not None
            and state.power_w > 0.0
        )

    @property
    def pv_opportunity_price_eur_per_kwh_effective(self) -> float:
        """Opportunity price (€/kWh) of PV used inside the default zone.

        ``pv_opportunity_price_eur_per_kwh`` (export) when there are no
        separately billed loads; otherwise see ``surplus_opportunity_price``.
        """
        if self.secondary_price_eur_per_kwh is None or self.default_zone_grid_power_w is None:
            return self.pv_opportunity_price_eur_per_kwh
        return surplus_opportunity_price(
            site_grid_w=self.grid_power_w,
            zone_grid_w=self.default_zone_grid_power_w,
            storage_charge_w=self.storage_charge_w,
            export_price=self.pv_opportunity_price_eur_per_kwh,
            secondary_price=self.secondary_price_eur_per_kwh,
        )

    @property
    def market_price_eur_per_kwh(self) -> float:
        """Blended market price for the default (household) tariff (€/kWh).

        Three supply sources are considered:

        1. **PV** (opportunity cost = where the surplus would otherwise go:
           the separately billed loads first, then the grid — see
           ``surplus_opportunity_price``)
        2. **Grid import** (cost = default import tariff, e.g. Tibber spot)
        3. **Battery discharge** (cost = weighted-average ledger cost basis)

        Uses ``default_zone_grid_power_w`` (e.g. Z2 / household sub-meter)
        when available, falling back to the site-level ``grid_power_w`` (Z1).
        This avoids inflating the grid fraction when another tariff zone
        (e.g. heatpump) happens to be drawing from the grid simultaneously.
        """
        bat_w_total = 0.0
        bat_cost_total = 0.0
        for dev_id, basis in self.storage_cost_bases.items():
            state = self.device_states.get(dev_id)
            if state is not None and state.power_w is not None and state.power_w < 0.0:
                discharge_w = abs(state.power_w)
                bat_w_total += discharge_w
                bat_cost_total += discharge_w * basis

        pv_w = self.pv_power_w
        grid_ref = self.default_zone_grid_power_w if self.default_zone_grid_power_w is not None else self.grid_power_w
        grid_w = max(0.0, grid_ref)
        total_w = pv_w + grid_w + bat_w_total
        if total_w <= 0.0:
            return self.current_price_eur_per_kwh

        pv_frac   = min(1.0, pv_w / total_w)
        grid_frac = grid_w / total_w
        bat_frac  = bat_w_total / total_w
        bat_basis = bat_cost_total / bat_w_total if bat_w_total > 0.0 else 0.0

        return (
            pv_frac   * self.pv_opportunity_price_eur_per_kwh_effective
            + grid_frac * self.current_price_eur_per_kwh
            + bat_frac  * bat_basis
        )


# ──────────────────────────────────────────────────────────────────────────────
# ControlContributor protocol
# ──────────────────────────────────────────────────────────────────────────────


@runtime_checkable
class ControlContributor(Protocol):
    """Protocol for any device that participates in the fast control loop.

    Duck-typed — implementations do not inherit from this class.  Any object
    that provides these two members satisfies the protocol.

    Extension guide
    ---------------
    To add a new device category (e.g. EV charger, heat pump):

    1. Create a class with ``device_id`` property and ``desired_setpoint_w``
       method matching the signatures below.
    2. Optionally override ``charge_price_eur_per_kwh`` to return the
       marginal cost of the energy you're commanding (default: use
       ``live.current_price_eur_per_kwh``).  This is important for EV
       chargers that may have a separate tariff.
    3. Optionally implement ``behaviour_for(setpoint_w, intent, live, *,
       curtailed)`` returning the ``Behaviour`` the setpoint is for (batteries
       and chargers); it is sent with the command so a mode-controlled device
       can pick the matching mode.  Without it commands carry no behaviour.
    4. Set ``kind`` (``"storage"``, ``"ev"`` or ``"threshold"``) when the
       device is one of the kinds the loop treats specially: batteries are
       dispatched together, a car's PV charging is reserved before them, a
       threshold device shows its own modes.  Without it the device is
       simply asked for its setpoint.  A car's contributor also says whether
       the car is there (``car_present``).
    5. ``register_contributor(contributor)`` on the ``ControlLoop`` instance.

    No other changes are needed.
    """

    @property
    def device_id(self) -> str:
        """Stable identifier of the device this contributor controls."""
        ...

    def desired_setpoint_w(
        self,
        intent: ControlIntent | None,
        live: LiveSituation,
    ) -> float | None:
        """Return the desired power setpoint in W, or ``None`` to skip.

        Sign convention
        ---------------
        Positive = charging / consuming.
        Negative = discharging / generating.

        Returning ``None`` means "send no command this tick" (the device
        keeps its current behaviour).
        """
        ...

    def charge_price_eur_per_kwh(self, intent: ControlIntent | None, live: LiveSituation) -> float:
        """Effective marginal cost (€/kWh) for energy charged this tick.

        The default implementation returns the site-level blended market price
        (PV fraction × feed-in + grid fraction × import).  Override to use a
        device-specific tariff (e.g. a heat-pump with a separate flat rate).
        """
        return live.market_price_eur_per_kwh


ContributorKind = Literal["storage", "ev", "threshold"]


def contributor_kind(contributor: object) -> str | None:
    """The kind a contributor declares (``kind``), None when it declares none."""
    return getattr(contributor, "kind", None)
