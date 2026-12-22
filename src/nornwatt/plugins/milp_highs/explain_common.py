"""What the explanations of all device kinds share: their inputs and result, labels and wording helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ...assets.ev import EvChargingGoal, EvTopOff
from ...core import money
from ...core.models import StorageConstraints, ThresholdConstraints
from ...core.reason_time import time_marker
from .threshold_terms import ShownPath

_WH = 1000.0
# Energy below this (Wh per slot) counts as "nothing".
_EPS_WH = 1.0
# A dual below this (€/Wh) is zero: the constraint does not bind.
_EPS_DUAL = 1e-9


@dataclass
class SlotReason:
    """Explanation of one device's plan in one slot."""

    reason: str
    binding: list[str] = field(default_factory=list)
    energy_value: float | None = None
    """Battery only: €/kWh of one more kWh stored at the end of the slot."""


@dataclass
class PlanExplanation:
    """Everything ``explain`` found; empty when the duals are unavailable."""

    marginal: list[float | None] = field(default_factory=list)
    """Per slot: μ_t, cost of one more kWh of demand (€/kWh)."""
    reasons: dict[tuple[str, int], SlotReason] = field(default_factory=dict)
    """Per (device_id, slot)."""


# ──────────────────────────────────────────────────────────────────────────
# Formatting
# ──────────────────────────────────────────────────────────────────────────


def _eur(v: float) -> str:
    """An amount in the installation's currency: "€0.35", "SEK 0.35"."""
    return money.amount(v)


def _when(ts: datetime) -> str:
    """The moment *ts*, named when the reason is read (``core.reason_time``):
    "17:00", "tomorrow 17:00" or "Thu 17:00" as the reader sees it."""
    return time_marker(ts)


def _price(v: float, estimated: bool) -> str:
    """"€0.35/kWh" (in the installation's currency), or "estimated €0.35/kWh"
    when the price is not published."""
    return f"estimated {_eur(v)}/kWh" if estimated else f"{_eur(v)}/kWh"


# ──────────────────────────────────────────────────────────────────────────
# Reasons
# ──────────────────────────────────────────────────────────────────────────


@dataclass
class ExplainInputs:
    """The solved model and the inputs it was built from (see optimizer)."""

    variables: dict
    batteries: list[StorageConstraints]
    ev_goals: list[EvChargingGoal]
    threshold_devices: list[ThresholdConstraints]
    timestamps: list[datetime]
    slot_starts: list[datetime]
    dur_h: list[float]
    prices: list[float]
    export_prices: list[float]
    terminal_value: dict[str, float]
    mandatory_overlap_h: dict[tuple[str, int], float]
    """Per (ev device_id, slot): hours of the forced phase-2 window."""
    later_topoffs: dict[str, list[EvTopOff]] = field(default_factory=dict)
    """Per ev device_id: the top-offs of its later targets (``assets/ev.later_topoffs``)."""
    price_up: list[float] | None = None
    """Per slot: what a battery's grid charging was counted above the import
    price (the caution with an estimated price, €/kWh); None = no caution."""
    price_down: list[float] | None = None
    """Per slot: what grid-bought energy used there was counted below it."""
    start_loss_h: dict[str, float] = field(default_factory=dict)
    """Per threshold device: running time (h) a start loses in the plan
    (0 = none, also for a device on the simple plan model)."""
    threshold_values: dict[str, ShownPath] = field(default_factory=dict)
    """Per threshold device: the predicted value per slot the plan shows,
    when it is not the solver's (``optimizer._shown_threshold_values``)."""
    price_estimated: list[bool] | None = None
    """Per slot: whether its import price is an estimate (not published yet);
    a price a reason quotes from such a slot says "estimated".  None = all
    published."""

    def estimated(self, t: int) -> bool:
        return bool(self.price_estimated) and self.price_estimated[t]  # type: ignore[index]
