"""
Pure data models for the energy management platform.

All models use Pydantic v2 for validation and serialisation.
No I/O or imports from other application modules live here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

from .learning.power_curve import N_BINS, PowerCurve
from .learning.regulation import RegulationError


class DeviceState(BaseModel):
    """Normalised snapshot of a device's current readings.

    Sign convention
    ---------------
    ``power_w > 0``  — device is consuming / grid is importing
    ``power_w < 0``  — device is producing / grid is exporting
    """

    device_id: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    power_w: float | None = None
    """Net power in watts.  Positive = consuming/importing.  Negative = producing/exporting."""

    energy_kwh: float | None = None
    """Cumulative energy counter, kWh (optional — not all devices expose this)."""

    soc_pct: float | None = None
    """State of charge, 0–100.  Only meaningful for storage devices."""

    battery_power_w: float | None = None
    """A battery's power on the battery side of its inverter (W, positive =
    charging), when the device reports it.  Next to ``power_w`` (at the AC
    connection) it gives the inverter's loss directly
    (``core/learning/battery_conversion``)."""

    available: bool = True
    """False when the device is unreachable or returned an error."""

    forced_charge_w: float | None = None
    """A battery that charges on its own right now, whatever it is sent (its
    firmware calibrates the state of charge, …): the power it charges with
    (W), until it is full.  None: it does what it is sent.  The plan counts
    on that charge, the control loop holds the battery until it is over, and
    the savings book it in both houses (``core/savings``)."""

    extra: dict[str, Any] = Field(default_factory=dict)
    """Plugin-specific extras (e.g. ``import_w``, ``export_w`` for bidirectional meters)."""


class Behaviour(str, Enum):
    """What the control loop wants a battery or charger to do this tick.

    Sent with every ``set_power_w`` command (``DeviceCommand.behaviour``).
    A device under *setpoint control* only uses the watt value (Nornwatt computes
    it every tick, also for surplus following); a device under *mode
    control* switches to the matching mode and lets its own logic follow
    surplus and load.

    ``CHARGE``            charge at the commanded power (W > 0)
    ``DISCHARGE``         discharge at the commanded power (W < 0)
    ``HOLD``              neither charge nor discharge (W = 0)
    ``ABSORB_SURPLUS``    charge from PV surplus only, never discharge (W = Nornwatt's
                          estimate of the surplus)
    ``SELF_CONSUMPTION``  charge surplus and cover the load (W = Nornwatt's
                          load-following setpoint)
    ``STOP``              a charger does not charge (W = 0)
    """

    CHARGE = "charge"
    DISCHARGE = "discharge"
    HOLD = "hold"
    ABSORB_SURPLUS = "absorb_surplus"
    SELF_CONSUMPTION = "self_consumption"
    STOP = "stop"


#: Readable names of the behaviours (config UI).
BEHAVIOUR_LABELS: dict[str, str] = {
    "charge": "Charge (forced)",
    "discharge": "Discharge (forced)",
    "hold": "Hold (neither charge nor discharge)",
    "absorb_surplus": "Store PV surplus only",
    "self_consumption": "Self-consumption (cover the load)",
    "stop": "Stop",
}


def resolve_behaviour(
    behaviour: Behaviour | None, value_w: float | None, supported: frozenset[Behaviour] | None,
) -> Behaviour | None:
    """*behaviour*, or the closest one a device supports.

    *supported* ``None``: the device takes any behaviour.  Otherwise an
    unsupported behaviour falls back to the forced one its watt value means
    (> 0 charge, < 0 discharge, 0 hold, then stop) — Nornwatt then does the surplus
    or load following itself through the watt value.  ``None`` when nothing
    fits (the device gets the watt value only).
    """
    if behaviour is None or supported is None or behaviour in supported:
        return behaviour
    value = value_w or 0.0
    if value > 0:
        candidates = (Behaviour.CHARGE,)
    elif value < 0:
        candidates = (Behaviour.DISCHARGE,)
    else:
        candidates = (Behaviour.HOLD, Behaviour.STOP)
    return next((b for b in candidates if b in supported), None)


class DeviceCommand(BaseModel):
    """A command sent to a device via ``Device.send_command``."""

    device_id: str
    command: str
    """E.g. ``"turn_on"``, ``"turn_off"``, ``"set_power_w"``."""
    value: Any = None
    behaviour: Behaviour | None = None
    """``set_power_w`` of a battery or charger: what *value* is for (see
    ``Behaviour``).  ``None`` for other devices (switches, thermal loads)."""


def charger_behaviour(command: DeviceCommand) -> Behaviour:
    """``CHARGE``, ``ABSORB_SURPLUS`` or ``STOP`` for a charger's ``set_power_w``.

    A command without a behaviour (sent by something other than the control
    loop) charges at its value when > 0 and stops otherwise.
    """
    b = command.behaviour
    if b in (Behaviour.CHARGE, Behaviour.ABSORB_SURPLUS):
        return b
    if b is None:
        value = float(command.value) if command.value is not None else 0.0
        return Behaviour.CHARGE if value > 0.0 else Behaviour.STOP
    return Behaviour.STOP


DEFAULT_TRADE_MARGIN_EUR_PER_KWH = 0.05
"""Planning margin of a battery with wear configured and no margin set."""


class StorageConstraints(BaseModel):
    """Physical limits for a storage device, declared for the MILP optimizer."""

    device_id: str
    capacity_kwh: float
    max_charge_kw: float
    max_discharge_kw: float
    charge_efficiency: float = 0.95
    discharge_efficiency: float = 0.95
    min_soc_pct: float = 0.0
    max_soc_pct: float = 100.0
    purchase_price_eur: float | None = None
    """Total purchase price of the battery system in EUR (hardware only, excl. installation)."""
    cycle_life: int | None = None
    """Rated full-cycle lifetime of the battery (manufacturer spec, e.g. 3000 cycles at 80% DoD)."""
    capacity_left_pct: float = 70.0
    """Capacity (% of new) the data sheet rates as left after ``cycle_life``
    cycles.  Only the capacity lost over the rated cycles is wear: the
    battery still works and has value afterwards."""
    trade_margin_eur_per_kwh: float | None = None
    """What a grid trade must gain per stored kWh, beyond losses and wear,
    before the plan makes it (€/kWh).  A planning hurdle, not a cost: it is
    booked nowhere.  ``None``: ``DEFAULT_TRADE_MARGIN_EUR_PER_KWH`` for a
    battery with a purchase price and cycle life, 0 without (see
    ``planning_margin_per_kwh``)."""
    no_grid_charge: bool = False
    """When True the battery may only charge from local PV surplus, never from grid import."""
    own_meter: Literal["zone", "grid_connection"] = "zone"
    """Meter the battery regulates on by itself, without Nornwatt:
    its tariff zone's, or the grid connection point's (e.g. an SMA Sunny Boy
    Storage with its Energy Meter at the grid connection).  Used for the
    uncontrolled house of the savings accounting."""
    standby_w: float = 50.0
    """Battery power up to this magnitude (W) is the system's own standby
    draw or sensor noise, not a charge or discharge.  The savings accounting
    treats it as fixed load in both the real and the unplanned site."""
    self_consumption_w: float = 0.0
    """Constant draw from the *stored* energy (W), at all times: battery
    management, inverter, communication.  Next to the proportional
    conversion loss (``charge_efficiency`` / ``discharge_efficiency``)::

        stored energy:  ΔE = η_c·charged − discharged/η_d − self_consumption_w·Δt
        battery side:   P_battery = P_ac/η_d + self_consumption_w   (discharging)

    The planner, the savings accounting's uncontrolled house and the control
    of battery-side commanded devices all use it."""
    charge_loss_w: float = 0.0
    discharge_loss_w: float = 0.0
    """Fixed loss (W) while the inverter converts, per direction, next to
    the proportional loss.  It makes low power less efficient than high
    power (#169)::

        charging:     P_battery = (P_ac − charge_loss_w) × charge_efficiency
        discharging:  P_ac      = P_battery × discharge_efficiency − discharge_loss_w

    ``P_battery`` is what changes the stored energy.  Nothing is lost while
    the battery neither charges nor discharges (see ``standby_w`` and
    ``self_consumption_w`` for that)."""

    charge_limits: list[float | None] = Field(default_factory=list)
    discharge_limits: list[float | None] = Field(default_factory=list)
    """The most power (kW) per 5 % SoC bin while charging / discharging,
    learned from the battery (``core/learning/power_curve``, #203); empty or ``None``
    where ``max_charge_kw`` / ``max_discharge_kw`` applies.  The planner and
    the savings accounting's uncontrolled house both use it."""

    regulation: RegulationError = RegulationError()
    """What the battery leaves at the meter while it regulates on it
    (``core/learning/regulation``): measured on the real house, never configured.
    Only the savings accounting's uncontrolled house uses it."""

    def charge_curve(self) -> PowerCurve:
        """The charge power by SoC (flat at ``max_charge_kw`` unless learned)."""
        return _curve(self.max_charge_kw, self.charge_limits)

    def discharge_curve(self) -> PowerCurve:
        """The discharge power by SoC (flat at ``max_discharge_kw`` unless learned)."""
        return _curve(self.max_discharge_kw, self.discharge_limits)

    def charge_limit_kw(self, soc_pct: float | None) -> float:
        """The most the battery charges with at *soc_pct* (kW)."""
        if not self.charge_limits or soc_pct is None:
            return self.max_charge_kw
        return self.charge_curve().limit_kw(soc_pct)

    def discharge_limit_kw(self, soc_pct: float | None) -> float:
        """The most the battery discharges with at *soc_pct* (kW)."""
        if not self.discharge_limits or soc_pct is None:
            return self.max_discharge_kw
        return self.discharge_curve().limit_kw(soc_pct)

    def stored_from_ac_kwh(self, ac_kwh: float, hours: float) -> float:
        """Stored energy gained by charging *ac_kwh* (AC side) over *hours*."""
        if ac_kwh <= 0:
            return 0.0
        return max(0.0, ac_kwh - self.charge_loss_w / 1000.0 * hours) * self.charge_efficiency

    def ac_for_stored_kwh(self, stored_kwh: float, hours: float) -> float:
        """AC energy that charging *stored_kwh* into the battery over *hours* takes."""
        if stored_kwh <= 0:
            return 0.0
        return stored_kwh / self.charge_efficiency + self.charge_loss_w / 1000.0 * hours

    def stored_for_ac_kwh(self, ac_kwh: float, hours: float) -> float:
        """Stored energy that delivering *ac_kwh* (AC side) over *hours* takes."""
        if ac_kwh <= 0:
            return 0.0
        return (ac_kwh + self.discharge_loss_w / 1000.0 * hours) / self.discharge_efficiency

    def ac_from_stored_kwh(self, stored_kwh: float, hours: float) -> float:
        """AC energy delivered by taking *stored_kwh* out of the battery over *hours*."""
        if stored_kwh <= 0:
            return 0.0
        return max(0.0, stored_kwh * self.discharge_efficiency - self.discharge_loss_w / 1000.0 * hours)

    @property
    def degradation_cost_per_kwh(self) -> float:
        """Wear per kWh *stored* (€/kWh): the share of the purchase price
        that the capacity lost over the rated cycles stands for.

        Computed as ``purchase_price_eur × (1 − capacity_left_pct/100)
        / (cycle_life × capacity_kwh)``.  Returns 0.0 when the price or the
        cycle life is absent or zero.

        Every kWh that passes through the battery costs this much in wear:
        the plan adds it to the charge cost, the savings book it as a cost.
        """
        if self.purchase_price_eur and self.cycle_life and self.capacity_kwh:
            lost = min(1.0, max(0.0, 1.0 - self.capacity_left_pct / 100.0))
            return self.purchase_price_eur * lost / (self.cycle_life * self.capacity_kwh)
        return 0.0

    @property
    def planning_margin_per_kwh(self) -> float:
        """What a grid trade must gain per stored kWh beyond losses and wear
        before the plan makes it (€/kWh).  Used only inside the plan's
        objective, never booked as a cost or shown as a value."""
        if self.trade_margin_eur_per_kwh is not None:
            return max(0.0, self.trade_margin_eur_per_kwh)
        if self.purchase_price_eur and self.cycle_life:
            return DEFAULT_TRADE_MARGIN_EUR_PER_KWH
        return 0.0


def _curve(rated_kw: float, limits: list[float | None]) -> PowerCurve:
    if len(limits) != N_BINS:
        return PowerCurve(rated_kw=rated_kw)
    return PowerCurve(rated_kw=rated_kw, limits=tuple(limits))


class ThresholdConstraints(BaseModel):
    """Physical limits for a threshold-controlled device, declared for the MILP optimizer.

    A threshold device is any load that keeps a measured environmental value
    (temperature, humidity, CO₂, …) between ``bottom_threshold`` and
    ``top_threshold``.  Examples: aquarium cooler, dehumidifier, space heater.

    The MILP models the device as a binary on/off variable and tracks the
    value trajectory over the horizon, scheduling runtime during cheap hours
    while guaranteeing the value stays within bounds.

    Direction semantics
    -------------------
    ``"reduces"``  — device reduces the value when running and the value drifts
                     *upward* when off (cooler, dehumidifier).
    ``"increases"`` — device increases the value when running and the value
                      drifts *downward* when off (heater, humidifier).

    The current measured value must be supplied as
    ``DeviceState.extra["measured_value"]`` for the optimizer to use as the
    initial condition.
    """

    device_id: str
    bottom_threshold: float
    """Lower bound of the allowed range (e.g. 24 °C, 40 % RH)."""
    top_threshold: float
    """Upper bound of the allowed range (e.g. 28 °C, 70 % RH)."""
    unit: str = ""
    """Display unit — informational only (e.g. '°C', '%RH')."""
    direction: Literal["reduces", "increases"] = "reduces"
    rated_power_kw: float
    """Electrical power drawn when the device is running (kW)."""
    active_rate_per_h: float
    """Absolute rate of change while running (value units per hour).

    E.g. a cooler that drops 2 °C/h → ``active_rate_per_h = 2.0``.
    """
    drift_rate_per_h: float
    """Absolute rate of natural drift when the device is off (value units per hour).

    E.g. an aquarium warming 1 °C/h when the cooler is off → ``drift_rate_per_h = 1.0``.
    """
    min_runtime_h: float = 0.0
    """Minimum continuous runtime once started (compressor protection), in hours."""
    min_offtime_h: float = 0.0
    """Minimum off time after stopping (compressor protection), in hours."""
    label: str = ""
    """Human-readable display name shown in the UI (defaults to device_id if empty)."""
    plan_model: Literal["simple", "detailed"] = "simple"
    """Which thermal model the plan uses.  ``"simple"``: a drift that does not
    depend on the value (the learned drift at the threshold the value drifts
    towards) and no start-up loss, so the plan stays quick to prove.
    ``"detailed"``: the learned model as it is (drift depending on the value,
    start-up loss).  The savings and the shown forecast use the learned model
    either way."""


class Measurement(BaseModel):
    """A single time-series data point persisted to the storage backend."""

    device_id: str
    timestamp: datetime
    power_w: float | None = None
    energy_kwh: float | None = None
    soc_pct: float | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class TariffPoint(BaseModel):
    """A single price point in a tariff schedule."""

    timestamp: datetime
    price_eur_per_kwh: float


class ForecastQuantity(str, Enum):
    """The physical quantity a ForecastProvider predicts."""

    PRICE = "price"
    SPOT_PRICE = "spot_price"      # the bidding zone's day-ahead price, before a tariff's formula
    PV_GENERATION = "pv_generation"
    CONSUMPTION = "consumption"


class ForecastPoint(BaseModel):
    """A single point in a forecast time series."""

    timestamp: datetime
    value: float


class ControlIntent(BaseModel):
    """A single timestep intent within an EnergyPlan.

    Two orthogonal fields fully describe what a device should do:

    ``power_kw``       Signed planned power (kW).
                       Positive  = charge / consume (battery charging, EV, threshold device on).
                       Negative  = discharge / produce (battery discharging).
                       Zero      = idle; for storage this means "absorb whatever PV surplus
                                   arrives" rather than "do nothing".
    ``grid_allowed``   True  → grid import is permitted to meet ``power_kw``.
                       False → charging is capped to live PV surplus only.
    ``export_allowed`` True  → device may actively push power past the site boundary
                               into the grid (battery feed-in).
                       False → discharge is capped to live site import (no export).
    """

    device_id: str
    timestep: datetime
    power_kw: float
    """Signed planned power (kW). + = charge/consume, − = discharge/produce."""

    grid_allowed: bool = True
    """False → PV surplus only; no grid import for charging."""

    export_allowed: bool = False
    """True → may actively export past the site boundary into the grid."""

    zone_id: str | None = None
    reserved_kwh: float | None = None
    """Energy budget reserved by the optimizer for this timestep (kWh)."""

    stored_energy_kwh: float | None = None
    """Stored energy in the battery at the END of this timestep (kWh).

    Populated by the MILP optimizer from the e[b,t] variable. Used by the
    UI to display the SoC trajectory chart.
    """

    device_forced: bool = False
    """The device does this on its own, whatever it is sent (a battery
    calibrating its state of charge, ``DeviceState.forced_charge_w``): the
    plan counts on it and nothing is commanded for it."""

    # ── Explanation (MILP optimizer, see plugins/milp_highs/explain.py) ──
    reason: str | None = None
    """Why the plan does this in this slot, in a sentence or two."""
    binding_constraints: list[str] = Field(default_factory=list)
    """Constraints that limit this slot (``min_soc``, ``max_charge_power``,
    ``grid_limit``, ``ev_deadline``, …; see ``explain_battery.CONSTRAINT_LABELS``)."""
    energy_value_eur_per_kwh: float | None = None
    """Batteries: what one more kWh stored at the end of this slot is worth
    to the plan (€/kWh; shadow price of the state of charge)."""


def intent_display_mode(intent: ControlIntent, is_threshold: bool = False) -> str:
    """Derive a human-readable mode string from an intent's numeric fields.

    Used by the API layer to produce backward-compatible JSON for the frontend.
    """
    if is_threshold:
        return "run" if intent.power_kw > 0.001 else "standby"
    if intent.power_kw > 0.001:
        return "charge_from_grid" if intent.grid_allowed else "charge_from_pv"
    if intent.power_kw < -0.001:
        return "grid_feed_in" if intent.export_allowed else "discharge"
    return "idle"


# Every value ``ev_step_mode`` / ``ev_current_mode`` can return.
EV_DISPLAY_MODES = (
    "charge_from_pv", "charge_from_grid", "charge_phase2", "idle",
    "force_charging", "disabled",
)


def ev_step_mode(
    intent: ControlIntent | None, timestep: datetime, phase2_start: datetime | None
) -> str:
    """Display mode of one EV plan slot (EV intents are sparse: no intent = idle)."""
    if intent is None:
        return "idle"
    if phase2_start is not None and timestep >= phase2_start:
        return "charge_phase2"
    return intent_display_mode(intent)


def ev_current_mode(
    plan: EnergyPlan | None,
    device_id: str,
    phase2_start: datetime | None,
    now: datetime,
    *,
    force_charge: bool = False,
    disabled: bool = False,
) -> str:
    """Display mode of the EV's currently active plan slot — what the UI shows.

    The active slot is the plan timestep with the greatest timestamp ≤ *now*
    (falling back to the first one when the plan starts in the future).

    Disabled and force-charged chargepoints are excluded from planning, so
    their plan slots say nothing: they report ``disabled`` / ``force_charging``
    instead (disabled wins — the contributor is hands-off even when a force
    charge is set, see ``EvChargerContributor.desired_setpoint_w``).
    """
    if disabled:
        return "disabled"
    if force_charge:
        return "force_charging"
    if plan is None:
        return "idle"
    timesteps = sorted({i.timestep for i in plan.intents})
    if not timesteps:
        return "idle"
    past = [ts for ts in timesteps if ts <= now]
    active_ts = past[-1] if past else timesteps[0]
    intent = next(
        (i for i in plan.intents if i.device_id == device_id and i.timestep == active_ts),
        None,
    )
    return ev_step_mode(intent, active_ts, phase2_start)


class PlanFlow(BaseModel):
    """Solved site-level energy flows for one plan timestep.

    Carries the values the optimizer actually solved with — including
    internal adjustments like the live-PV floor for the current hour —
    so the UI can display grid import/export consistent with the plan
    instead of re-deriving them from the raw forecast series.
    """

    timestep: datetime
    pv_kw: float
    """Effective PV used by the solver (forecast, possibly live-floored)."""
    grid_import_kw: float
    grid_export_kw: float

    # ── Economics (see ``core/savings/``) ───────────────────────────
    # Everything needed to price this slot and to simulate the unplanned
    # site on the same inputs.  ``load_kw is None`` means the plan carries
    # no economics.
    hours: float | None = None
    """Duration of this slot as solved (the first slot may be partial)."""
    load_kw: float | None = None
    """Inflexible load of the primary zone, planned threshold devices
    included; batteries, EVs and separately billed loads excluded."""
    storage_kw: float = 0.0
    """Net AC power of all batteries (positive = charging)."""
    stored_kwh: dict[str, float] = Field(default_factory=dict)
    """Stored energy per battery at the END of this slot."""
    ev_kw: dict[str, float] = Field(default_factory=dict)
    """Charging power per chargepoint device, mandatory top-off included."""
    device_kw: dict[str, float] = Field(default_factory=dict)
    """Planned power per controlled device (kW, + = charge/consume, − =
    discharge): each battery's net power, each chargepoint's charging power
    and each threshold device's power (in an outlook step its rated power
    times the share of the step it runs).  Empty in plans made before it
    existed."""
    ev_soc_pct: dict[str, float] = Field(default_factory=dict)
    """Planned state of charge (%) of the car at each chargepoint device at
    the END of this slot.  Empty in plans made before it existed."""
    secondary_kw: list[float] = Field(default_factory=list)
    """Separately billed loads (e.g. heat pump), one entry per load."""
    secondary_prices: list[float] = Field(default_factory=list)
    """Import price (€/kWh) of each separately billed load."""
    import_price: float | None = None
    """Primary-zone import price (€/kWh)."""
    export_price: float | None = None
    """Feed-in price (€/kWh)."""
    marginal_price_eur_per_kwh: float | None = None
    """What one more kWh of demand in this slot would cost the plan
    (€/kWh; shadow price of the energy balance): the import price while
    importing, the feed-in price while exporting, in between when a battery
    is the marginal source, above the import price when a grid limit or
    power charge binds."""


class SolveStats(BaseModel):
    """How a plan was solved (diagnostics, #72): where the time went, how
    large the model was and how close to the optimum the solver got."""

    build_s: float = 0.0
    """Building the model (PuLP)."""
    solve_s: float = 0.0
    """The MILP solve(s), handing the model to the solver included."""
    polish_s: float = 0.0
    """Re-solving the plan as an LP with its on/off decisions fixed (the
    plan's reasons come from this solve too)."""
    steps: int = 0
    """Time steps of the model, the outlook's included."""
    variables: int = 0
    binaries: int = 0
    """On/off decisions (battery direction, chargers, threshold devices, …)."""
    constraints: int = 0
    gap: float | None = None
    """Relative distance (fraction) between the plan and the best bound the
    solver proved when it stopped; None when the solver does not tell."""
    gap_eur: float | None = None
    """The same in euros (objective of the plan − proven bound)."""
    time_limit_s: float | None = None
    hit_time_limit: bool = False
    """The solver stopped at its time limit: the plan is the best one found
    by then, not proven to be within the gap."""
    warm_start: bool | None = None
    """The previous plan's decisions were offered as a start: True = the
    solver used them, False = it rejected them; None = none offered."""
    repair_rounds: int = 0
    """Solves repeated because a battery was planned to charge and discharge
    in the same step (see the optimizer's ``u`` relaxation)."""
    dropped_car_goals: list[str] = Field(default_factory=list)
    """Cars (asset ids) whose charging goal was left out: no plan with it
    was found, without it the plan solved (why: ``dropped_car_goal_reasons``)."""
    dropped_car_goal_reasons: dict[str, Literal["infeasible", "time_limit"]] = Field(default_factory=dict)
    """Why each of ``dropped_car_goals`` was left out: ``infeasible`` = no
    plan with it can exist; ``time_limit`` = the solver ran out of time
    before it found a plan with it, also on the retry."""
    no_plan_by_time_limit: bool = False
    """The first solve stopped at its time limit before it found any plan
    (not proven infeasible)."""
    retried: bool = False
    """After that, the solve was tried once more with every car's goal kept,
    from a start built for it."""
    retry_found_plan: bool | None = None
    """Whether that retry found a plan (None: no retry)."""


class EnergyPlan(BaseModel):
    """Time-indexed schedule of control intents for all controllable devices.

    Produced by the Optimizer and consumed by the fast control loop.
    """

    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    horizon_hours: int = 24
    step_minutes: int = 15
    """Slot length of the plan grid.  An intent is active from its timestep
    for exactly one step — critical for sparse intent sets (EVs only get
    intents for charging slots), where the most-recent-≤-now lookup would
    otherwise keep a stale intent active until the end of the plan."""
    intents: list[ControlIntent] = Field(default_factory=list)
    flows: list[PlanFlow] = Field(default_factory=list)
    """Solved per-timestep site flows (empty for plans without a solve)."""
    outlook: list[PlanFlow] = Field(default_factory=list)
    """Solved flows of the days after the plan, in coarse steps (each flow's
    ``hours``): what the plan expects to do there, on estimated prices.  Not
    followed by the control loop; the next plans decide those days."""
    solve: SolveStats | None = None
    """How the plan was solved (None: plans without a solve, or made before
    it was recorded)."""

