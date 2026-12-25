"""The cost ledger of stored energy, settling energy against it, and a car's charging session."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Sequence

from ..models import StorageConstraints

# ---------------------------------------------------------------------------
# Tariff settlement
# ---------------------------------------------------------------------------


def settle(
    primary_net_kwh: float,
    secondary: Sequence[tuple[float, float]],
    import_price: float,
    export_price: float,
) -> float:
    """Cost (€) of one interval under the two-zone tariff rules.

    primary_net_kwh:
        Net energy of the primary metering zone: positive = import, negative
        = surplus.  Must not contain the separately billed loads.
    secondary:
        ``(energy_kwh, price_eur_per_kwh)`` per separately billed load (e.g.
        a heat pump on its own tariff).  Primary surplus feeds these loads
        first — most expensive first — and only the rest is exported.

    Mirrors the optimizer's formulation (see ``plugins/milp_highs``).
    """
    cost = max(0.0, primary_net_kwh) * import_price
    surplus = max(0.0, -primary_net_kwh)
    for load, price in sorted(secondary, key=lambda lp: -lp[1]):
        used = min(max(0.0, load), surplus)
        surplus -= used
        cost += (max(0.0, load) - used) * price
    return cost - surplus * export_price


def slot_start(ts: datetime, step_minutes: int) -> datetime:
    """Start (UTC) of the accounting slot *ts* falls into."""
    ts = ts.astimezone(timezone.utc)
    minutes = ts.hour * 60 + ts.minute
    floored = minutes - minutes % step_minutes
    return ts.replace(hour=floored // 60, minute=floored % 60, second=0, microsecond=0)


def _floor(sc: StorageConstraints) -> float:
    """Stored kWh of a battery at its minimum SoC."""
    return sc.capacity_kwh * sc.min_soc_pct / 100.0


def _self_loss(sc: StorageConstraints, hours: float) -> float:
    """Stored kWh a battery's constant self-consumption takes over *hours*."""
    return max(0.0, sc.self_consumption_w) / 1000.0 * hours


# ---------------------------------------------------------------------------
# Ledgers
# ---------------------------------------------------------------------------


@dataclass
class Ledger:
    """Stored energy of one battery and what it cost (average cost)."""

    stored_kwh: float = 0.0
    value_eur: float = 0.0
    drift_kwh: float = 0.0
    """Real ledgers: kWh by which the SoC readings moved the stored energy
    apart from the modelled flows since the last correction (+ = more than
    modelled).  They are in ``stored_kwh`` at no value of their own."""
    wear_eur: float = 0.0
    """The part of ``value_eur`` that is battery wear (each stored kWh costs
    ``degradation_cost_per_kwh``); it leaves with the energy, pro rata."""

    @property
    def cost_per_kwh(self) -> float:
        return self.value_eur / self.stored_kwh if self.stored_kwh > 1e-9 else 0.0

    @property
    def paid_per_kwh(self) -> float:
        """What a stored kWh cost without its wear: the money paid for it."""
        return (self.value_eur - self.wear_eur) / self.stored_kwh if self.stored_kwh > 1e-9 else 0.0

    def add(self, stored_kwh: float, cost_eur: float, wear_eur: float = 0.0) -> None:
        """Store *stored_kwh* at *cost_eur* plus their *wear_eur*."""
        self.stored_kwh += stored_kwh
        self.value_eur += cost_eur + wear_eur
        self.wear_eur += wear_eur

    def take(self, stored_kwh: float) -> float:
        """Remove *stored_kwh*; return their cost at the average cost."""
        return self.take_split(stored_kwh)[0]

    def take_split(self, stored_kwh: float) -> tuple[float, float]:
        """Remove *stored_kwh*; return their cost at the average cost and the
        part of it that is wear."""
        if stored_kwh <= 0.0:
            return 0.0, 0.0
        wear = self._wear_share(stored_kwh)
        cost = self.cost_per_kwh * stored_kwh
        if self.value_eur > 0:
            cost = min(cost, self.value_eur)  # SoC readings may lag the flows
        self.value_eur -= cost
        self.wear_eur -= wear
        self.stored_kwh = max(0.0, self.stored_kwh - stored_kwh)
        return cost, wear

    def _wear_share(self, stored_kwh: float) -> float:
        """Wear of *stored_kwh* of the stored energy (average, at most all)."""
        if self.wear_eur <= 0.0:
            return 0.0
        if self.stored_kwh <= 1e-9:
            return self.wear_eur
        return self.wear_eur * min(1.0, stored_kwh / self.stored_kwh)

    def follow(self, stored_kwh: float, band_kwh: float) -> float:
        """Set the stored energy to a reading; return the value (€) taken out
        of (−) or put into (+) the ledger for what the model does not explain.

        The value is kept while the unexplained kWh stay within *band_kwh*
        (reading steps); beyond it the ledger gets back the average cost it
        had before they came or went, so they cost nothing and are worth
        nothing.  The wear in it follows the same way.
        """
        stored_kwh = max(0.0, stored_kwh)
        self.drift_kwh += stored_kwh - self.stored_kwh
        self.stored_kwh = stored_kwh
        if abs(self.drift_kwh) <= band_kwh:
            return 0.0
        modelled = stored_kwh - self.drift_kwh
        self.drift_kwh = 0.0
        if modelled <= 1e-9 or self.value_eur <= 0.0:
            return 0.0   # nothing modelled to take the average cost from
        value = self.value_eur * stored_kwh / modelled
        self.wear_eur *= stored_kwh / modelled
        change, self.value_eur = value - self.value_eur, value
        return change

    def resize(self, stored_kwh: float) -> None:
        """Set the stored energy, keeping the average cost (and wear)."""
        avg = self.cost_per_kwh
        wear = self.wear_eur / self.stored_kwh if self.stored_kwh > 1e-9 else 0.0
        self.stored_kwh = max(0.0, stored_kwh)
        self.value_eur = avg * self.stored_kwh
        self.wear_eur = wear * self.stored_kwh

    def match(self, other: Ledger, stored_kwh: float | None = None) -> None:
        """Take over *other*'s stored energy and its cost (housekeeping).

        *stored_kwh*: hold this much instead of *other*'s energy, at
        *other*'s average cost.
        """
        self.drift_kwh = 0.0
        if stored_kwh is None:
            self.stored_kwh = max(0.0, other.stored_kwh)
            self.value_eur = max(0.0, other.value_eur) if self.stored_kwh > 0 else 0.0
            self.wear_eur = max(0.0, other.wear_eur) if self.stored_kwh > 0 else 0.0
            return
        self.stored_kwh = max(0.0, stored_kwh)
        self.value_eur = max(0.0, other.cost_per_kwh * self.stored_kwh)
        wear = other.wear_eur / other.stored_kwh if other.stored_kwh > 1e-9 else 0.0
        self.wear_eur = max(0.0, wear * self.stored_kwh)


@dataclass
class EvSession:
    """One charging session: the real car next to the uncontrolled one."""

    mode: str = "follow"
    """``deadline`` (charge plan: as late as possible), ``pv_only`` or
    ``follow`` (no plan: charge like the real car)."""
    need_kwh: float = 0.0
    """What the uncontrolled car's count (``unc_kwh``) must reach by the
    deadline; it charges nothing while it is at or above it."""
    deadline: str | None = None
    """ISO time by which ``need_kwh`` must be in (``deadline`` mode)."""
    real_kwh: float = 0.0
    unc_kwh: float = 0.0
    real_queue: list[list[float]] = field(default_factory=list)
    """``[kWh, €]`` the real car charged that is not matched yet (FIFO)."""
    unc_queue: list[list[float]] = field(default_factory=list)
    plugged_at: str | None = None
    """ISO time the session started (plug-in)."""
    unc_by_slot: dict[str, float] = field(default_factory=dict)
    """Energy the uncontrolled car charged per slot (ISO start), so a
    recalculation at an early unplug knows which slots are still free."""
    vehicle_id: str | None = None
    """The car of the session (None: a guest, or not known yet)."""
    carry_kwh: float = 0.0
    """Energy the real car held beyond the uncontrolled one when the session
    got its plan, put in front of ``real_queue`` (see the module docstring)."""
    unc_carry_kwh: float = 0.0
    """The same for the uncontrolled car: energy it held beyond the real one
    when the session got its plan, put in front of ``unc_queue``."""
    deadline_passed: bool = False
    """A deadline of this session has come with the car still plugged in:
    leaving is then a normal departure, not an early unplug."""

    @property
    def matched_kwh(self) -> float:
        return min(self.real_kwh, self.unc_kwh)

    def deadline_dt(self) -> datetime | None:
        return datetime.fromisoformat(self.deadline) if self.deadline else None
