"""What goes into the tracker (live samples) and what comes out (accounting slots, corrections)."""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping, Sequence

# ---------------------------------------------------------------------------
# Live samples and slot results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvLive:
    plugged: bool | None
    """``None`` = unknown (e.g. connection lost): the session is left as is."""
    power_kw: float
    max_kw: float


@dataclass(frozen=True)
class DeviceLive:
    """A threshold device right now; ``None`` = no usable reading."""

    power_kw: float | None
    value: float | None


@dataclass(frozen=True)
class LiveSample:
    """One consistent snapshot of the real site."""

    timestamp: datetime
    site_net_kw: float
    """Grid connection point: positive = import, negative = export."""
    storage_kw: Mapping[str, float]
    """AC power per battery: positive = charging."""
    stored_kwh: Mapping[str, float]
    """Stored energy per battery (from its SoC)."""
    ev: Mapping[str, EvLive]
    secondary: Sequence[tuple[float, float]]
    """``(power_kw, price_eur_per_kwh)`` per separately billed load."""
    import_price: float
    export_price: float
    cost_basis: Mapping[str, float] = field(default_factory=dict)
    """Only used to start a battery's ledgers (value = stored × basis)."""
    pv_kw: float | None = None
    """Measured PV production (≥ 0), ``None`` if unknown.  Caps the surplus
    the uncontrolled house can store: a household reading below zero without
    PV (e.g. grid meter and wallbox sampled at different moments while a car
    draws 11 kW) is measurement skew, not free energy."""
    devices: Mapping[str, DeviceLive] = field(default_factory=dict)
    """Threshold devices (see ``SavingsTracker`` *devices*)."""
    forced_charge: AbstractSet[str] = frozenset()
    """Batteries charging on their own in this interval, whatever they are
    sent (``DeviceState.forced_charge_w``): the uncontrolled battery charges
    the same."""
    mirrored: AbstractSet[str] = frozenset()
    """Batteries under a device self-test in this interval: the uncontrolled
    battery charges and discharges the same AC energy as the real one, and
    nothing else (``SavingsSlot.mirrored_kwh``)."""
    uncontrolled_devices: Mapping[str, DeviceLive] | None = None
    """Replay only (``core/savings/rebuild``): what the uncontrolled
    thermostat of each threshold device did, as recorded.  Given, the
    thermostat is not simulated: its energy and value are taken from here."""


@dataclass
class SavingsSlot:
    """Result of one accounting slot."""

    start: datetime
    hours: float = 0.0
    """Time actually covered by valid measurements (≤ slot length)."""
    real_cost: float = 0.0
    """What the real house's consumption cost (ledger-based)."""
    uncontrolled_cost: float = 0.0
    real_bill: float = 0.0
    """Plain grid bill of the real house (charging included)."""
    uncontrolled_bill: float = 0.0
    ev_saving: float = 0.0
    """Part of the saving booked for cars."""
    # What the batteries and cars did (AC kWh; battery + = charge, − = discharge)
    real_battery_kwh: float = 0.0
    uncontrolled_battery_kwh: float = 0.0
    real_ev_kwh: float = 0.0
    uncontrolled_ev_kwh: float = 0.0
    real_stored: dict[str, float] = field(default_factory=dict)
    """Stored energy per battery at the end of the slot (kWh)."""
    uncontrolled_stored: dict[str, float] = field(default_factory=dict)
    real_stored_value: dict[str, float] = field(default_factory=dict)
    """Ledger value per battery at the end of the slot (€)."""
    uncontrolled_stored_value: dict[str, float] = field(default_factory=dict)
    real_stored_wear: dict[str, float] = field(default_factory=dict)
    """The part of the ledger value per battery that is wear (€)."""
    uncontrolled_stored_wear: dict[str, float] = field(default_factory=dict)
    price_hours: float = 0.0
    """Σ import price × hours; see ``import_price``."""
    components: dict[str, float] = field(default_factory=dict)
    """Saving per component: ``batteries``, each car and each threshold
    device (by device id).  Sums to ``saving``."""
    evs: dict[str, dict[str, float]] = field(default_factory=dict)
    """Per car: ``real_kwh`` / ``unc_kwh`` charged in the slot."""
    devices: dict[str, dict[str, float | None]] = field(default_factory=dict)
    """Per threshold device: ``real_kwh`` / ``unc_kwh`` used and the measured
    (``real_value``) and simulated (``unc_value``) value at slot end."""
    forced_kwh: dict[str, float] = field(default_factory=dict)
    """Per battery: energy it charged on its own in the slot (AC kWh, see
    ``LiveSample.forced_charge``), mirrored onto the uncontrolled battery."""
    mirrored_kwh: dict[str, float] = field(default_factory=dict)
    """Per battery: energy it moved under a device self-test in the slot (AC
    kWh charged plus discharged, see ``LiveSample.mirrored``), done the same
    by the uncontrolled battery."""
    held: dict[str, dict[str, Any]] = field(default_factory=dict)
    """What the real house holds beyond the uncontrolled one at the end of
    the slot, per group, with its open money (``SavingsTracker.held``)."""
    real_wear: float = 0.0
    """Battery wear the real house expensed in the slot (part of
    ``real_cost``): the wear of the stored energy it used."""
    uncontrolled_wear: float = 0.0
    position: float | None = None
    """What the real house holds beyond the uncontrolled one at the end of
    the slot, at what it cost, as the accounting carries it
    (``SavingsTracker.position``): the term that links the saving to the two
    bills (``core/savings/bridge``)."""

    @property
    def saving(self) -> float:
        return self.uncontrolled_cost - self.real_cost

    def add_component(self, key: str, saving: float) -> None:
        self.components[key] = self.components.get(key, 0.0) + saving

    @property
    def import_price(self) -> float | None:
        """Time-weighted import price of the slot."""
        return self.price_hours / self.hours if self.hours > 0 else None


@dataclass(frozen=True)
class SlotCorrection:
    """Change to an already closed slot (car recalculated at early unplug)."""

    start: datetime
    uncontrolled_ev_kwh: float
    uncontrolled_cost: float
    real_cost: float
    component: str = "ev"
    """Component the correction belongs to (the car's device id)."""
    note: str | None = None
    """A correction booked outside the accounting's own course (a repair of
    recorded slots): what it is, kept with the slot (``detail["booked"]``)
    so it is booked once."""

    @property
    def ev_saving(self) -> float:
        return self.uncontrolled_cost - self.real_cost
