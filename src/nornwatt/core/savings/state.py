"""The uncontrolled house and the state the tracker persists between samples."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

from ..power_charge import PowerChargeMeter
from .baselines import Window
from .constants import STATE_VERSION
from .ledger import EvSession, Ledger


@dataclass
class DeviceSim:
    """A threshold device: the uncontrolled thermostat next to the real one."""

    value: float | None = None
    """Simulated measured value of the uncontrolled device."""
    running: bool = False
    since: str | None = None
    """ISO time the uncontrolled device last switched (min run/off times)."""
    lose_h: float = 0.0
    """Running time the current run still loses to its start (start-up
    loss, ``ThermalModel.start_loss_h``): it runs, but does not act yet."""
    real_kwh: float = 0.0
    unc_kwh: float = 0.0
    real_queue: list[list[float]] = field(default_factory=list)
    unc_queue: list[list[float]] = field(default_factory=list)
    last_resync: str | None = None
    pending_eur: list[float] = field(default_factory=lambda: [0.0, 0.0])
    """``[real, uncontrolled]`` € matched at a resync, booked in the next slot."""
    resynced: bool = False
    """A resync happened since the last booking (marks the slot's detail)."""

    @property
    def matched_kwh(self) -> float:
        return min(self.real_kwh, self.unc_kwh)


def _dev(device_id: str) -> str:
    """Key of a threshold device among the consumers in ``_house_costs``."""
    return f"dev:{device_id}"


def _release(queue: list[list[float]], kwh: float) -> float:
    """Remove *kwh* from the front of a FIFO ``[kWh, €]`` queue; return €."""
    cost = 0.0
    while kwh > 1e-12 and queue:
        q_kwh, q_cost = queue[0]
        take = min(kwh, q_kwh)
        part = q_cost * take / q_kwh if q_kwh > 0 else 0.0
        cost += part
        kwh -= take
        if take >= q_kwh - 1e-12:
            queue.pop(0)
        else:
            queue[0] = [q_kwh - take, q_cost - part]
    return cost


@dataclass(frozen=True)
class UncontrolledHouse:
    """Which devices the uncontrolled house has (a comparison profile,
    ``core/savings/profiles``).  The real house always has all of them.

    *pv* False: the measured PV is not there, the uncontrolled house's
    household energy is the measured load alone (no production, no feed-in),
    and what the PV was worth there is booked as the ``PV`` component.  An
    interval without a PV reading is a gap for such a house (nothing is
    booked, in neither house), not a guess.

    *absent*: batteries the uncontrolled house does not have: no storage, no
    wear and no open money for them; the real house keeps its ledgers.

    *grid_charge*: batteries on a night timer, each with its window and the
    level (% of capacity, at most its maximum) it charges up to from the
    grid in it, as fast as it takes; it does not discharge in the window.
    Outside it, self-consumption as usual.

    *discharge_window*: batteries that store PV surplus at any time but
    cover the load only in their window (peak hours).

    *device_hours*: threshold devices whose thermostat may run only in
    these hours: outside them it stays off, past its threshold too.

    The mappings are not part of the hash (a house is compared by
    ``core/savings/profiles.Resolved.key``)."""

    pv: bool = True
    absent: frozenset[str] = frozenset()
    grid_charge: Mapping[str, tuple[Window, float]] = field(default_factory=dict, hash=False)
    discharge_window: Mapping[str, Window] = field(default_factory=dict, hash=False)
    device_hours: Mapping[str, Window] = field(default_factory=dict, hash=False)


@dataclass
class SavingsState:
    """Everything the accounting carries from one tick to the next."""

    real: dict[str, Ledger] = field(default_factory=dict)
    """Accounting ledger of each real battery (plain average cost)."""
    unc: dict[str, Ledger] = field(default_factory=dict)
    """Simulated battery of the uncontrolled house (its state *is* its ledger)."""
    last_resync: dict[str, str] = field(default_factory=dict)
    evs: dict[str, EvSession] = field(default_factory=dict)
    devices: dict[str, DeviceSim] = field(default_factory=dict)
    power: dict[str, PowerChargeMeter] = field(default_factory=dict)
    """Power-charge meter per house (``real`` / ``unc``)."""
    baseline: int = 0
    """``BASELINE_VERSION`` the recorded slots were made with."""
    repaired: int = 0
    """``PROFILE_REPAIR`` the recorded slots went through."""
    rebuilt: dict[str, Any] | None = None
    """The last recomputation of recorded slots: ``from`` / ``to`` (ISO) and
    ``at``, the totals ``before`` and ``after`` (€) and the slot count."""
    ev_carry: dict[str, list[list[float]]] = field(default_factory=dict)
    """Per car: ``[kWh, €]`` the real car charged beyond the uncontrolled one
    in past sessions and that is not matched yet (FIFO)."""
    ev_unc_carry: dict[str, list[list[float]]] = field(default_factory=dict)
    """Per car: ``[kWh, €]`` the uncontrolled car charged beyond the real one
    in past sessions and that is not matched yet (FIFO, € what the
    uncontrolled car paid).  A car carries in one direction at a time."""
    battery_open: dict[str, list[list[float]]] = field(default_factory=dict)
    """Per battery group (``BATTERIES``): ``[kWh, €]`` set aside while the
    held energy moved away from zero, oldest first (FIFO); € real minus
    uncontrolled.  See the module docstring, *Neutral holding*."""
    battery_usable: dict[str, list[float]] = field(default_factory=dict)
    """Per battery group: ``[real, uncontrolled]`` usable kWh (above the
    minimum SoC) the open queue was last brought up to date with."""
    pending: dict[str, list[float]] = field(default_factory=dict)
    """Per component: ``[real, uncontrolled]`` € booked outside a slot (a
    car's charge-ahead cut back, a session that ended between slots), booked
    with the next slot."""
    held_since: dict[str, list[Any]] = field(default_factory=dict)
    """Per ``held`` entry: ``[ISO time, sign]`` since when it holds energy
    in that direction."""

    def to_dict(self) -> dict[str, Any]:
        return {"version": STATE_VERSION, **asdict(self)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SavingsState | None":
        """Restore a saved state; ``None`` for an older format.  A state of
        version 2 (before open money) is taken over with nothing open: the
        batteries' open queue starts at what they hold, at no money."""
        if data.get("version") not in (2, STATE_VERSION):
            return None
        return cls(
            real={k: Ledger(**v) for k, v in (data.get("real") or {}).items()},
            unc={k: Ledger(**v) for k, v in (data.get("unc") or {}).items()},
            last_resync=dict(data.get("last_resync") or {}),
            evs={k: EvSession(**v) for k, v in (data.get("evs") or {}).items()},
            devices={k: DeviceSim(**v) for k, v in (data.get("devices") or {}).items()},
            power={k: PowerChargeMeter.from_dict(v) for k, v in (data.get("power") or {}).items()},
            baseline=int(data.get("baseline") or 0),
            repaired=int(data.get("repaired") or 0),
            rebuilt=data.get("rebuilt"),
            ev_carry={k: [list(q) for q in v] for k, v in (data.get("ev_carry") or {}).items()},
            ev_unc_carry={k: [list(q) for q in v]
                          for k, v in (data.get("ev_unc_carry") or {}).items()},
            battery_open={k: [list(q) for q in v] for k, v in (data.get("battery_open") or {}).items()},
            battery_usable={k: list(v) for k, v in (data.get("battery_usable") or {}).items()},
            pending={k: list(v) for k, v in (data.get("pending") or {}).items()},
            held_since={k: list(v) for k, v in (data.get("held_since") or {}).items()},
        )
