"""VehicleFleet — vehicles, chargers and the sessions between them, at runtime.

Composition step for EVs (see ``core/composition.py`` for the rest):

=====================================  ======================================
devices + sessions                     composed into
=====================================  ======================================
vehicle + charger (session)            ``EvChargingAsset`` with
                                       ``asset_id`` = vehicle,
                                       ``device_id`` = charger, the charger's
                                       power limits → goals and the charger's
                                       ``EvChargerContributor``
vehicle without session                asset with ``device_id == ""``: no
                                       goal, still shown (SoC, next target)
charger with a guest car               the contributor follows ``guest_mode``
=====================================  ======================================

``compose`` runs on every poll: it updates the sessions from the chargers'
plug states, feeds the SoC estimators, and lays each vehicle's (estimated)
SoC over its charger's state, so goals, control and the UI read the car's SoC
at the charger as before.  The vehicle's own state gets the estimate too.

The estimates live in memory.  After a start or reload a car whose own report
is old (the vendor's service is down, the car sleeps) would be back at that
report, although it has charged since: ``estimates_to_restore`` names those
cars once, and the server adds the energy their charger recorded since the
report (``restore_estimate``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from ..core.device_model import DeviceCategory, DeviceSpec
from ..core.ev.vehicles import (
    ChargingSession,
    SessionChange,
    SessionManager,
    SocEstimator,
)
from ..core.learning.power_curve import PowerCurve
from ..core.models import DeviceState
from .ev import EvChargerContributor, EvChargingAsset, learned_charge_curve
from .loader import at_charger, guest_asset, vehicle_assets

# Longest poll gap integrated as charging energy (longer gaps: the energy is
# unknown, the next car report corrects the estimate).
_MAX_STEP = timedelta(seconds=60)


def _ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


class VehicleFleet:
    """Vehicles, chargers and their sessions (see module docstring)."""

    def __init__(self, devices: Mapping[str, DeviceSpec]) -> None:
        self.vehicles: dict[str, DeviceSpec] = {
            s.id: s for s in devices.values() if s.category is DeviceCategory.VEHICLE
        }
        self.chargers: dict[str, DeviceSpec] = {
            s.id: s for s in devices.values() if s.category is DeviceCategory.CHARGER
        }
        self._templates = vehicle_assets(devices)
        self.sessions = SessionManager(
            default_vehicles={cid: s.params.get("default_vehicle") for cid, s in self.chargers.items()},
            vehicles=frozenset(self.vehicles),
        )
        self.estimators: dict[str, SocEstimator] = {
            vid: SocEstimator(
                asset.capacity_kwh,
                [(p.soc_pct, p.efficiency) for p in asset.charge_curve],
            )
            for vid, asset in self._templates.items()
        }
        self.contributors: dict[str, EvChargerContributor] = {
            cid: EvChargerContributor(guest_asset(spec)) for cid, spec in self.chargers.items()
        }
        self._last_poll: dict[str, datetime] = {}
        # vehicle id, its max power at the charger → learned power curve or None
        self.power_curves: Callable[[str, float], PowerCurve | None] | None = None
        # Vehicles whose estimate has not been checked against the charger's
        # recorded energy yet (see estimates_to_restore).
        self._restore_pending: set[str] = set(self.vehicles)

    # ── composition ────────────────────────────────────────────────────

    def assets(self) -> list[EvChargingAsset]:
        """One asset per vehicle; ``device_id`` is its charger, or "" when away."""
        out = []
        for vid, template in self._templates.items():
            cid = self.sessions.charger_of(vid)
            if cid is None:
                out.append(template)
            else:
                out.append(self.with_power_curve(at_charger(
                    template, self.chargers[cid], self.vehicles[vid].params.get("max_charge_kw"),
                )))
        return out

    def with_power_curve(self, asset: EvChargingAsset) -> EvChargingAsset:
        """*asset* (a car at a charger) with its learned charge power curve,
        when the plan uses it (``power_curves``, set by the server from the
        learners in plugins/learned/power_curve; #203)."""
        if self.power_curves is None:
            return asset
        curve = self.power_curves(asset.asset_id, asset.max_charge_kw)
        if curve is None:
            return asset
        return replace(asset, power_curve=curve, charge_curve=learned_charge_curve(asset.charge_curve))

    def apply(self, disabled: set[str], force_charge: Mapping[str, float]) -> None:
        """Point each charger's contributor at the vehicle (or guest) now there."""
        assets = {a.asset_id: a for a in self.assets()}
        for cid, contrib in self.contributors.items():
            session = self.sessions.sessions.get(cid)
            vid = session.vehicle_id if session is not None else None
            if vid is not None:
                contrib.set_asset(assets[vid])
                contrib.set_guest_mode(None)
                contrib.set_disabled(vid in disabled)
                contrib.set_force_charge(force_charge.get(vid))
            else:
                contrib.set_asset(guest_asset(self.chargers[cid]))
                contrib.set_guest_mode(self.guest_mode(cid) if session is not None else None)
                contrib.set_disabled(False)
                contrib.set_force_charge(None)

    def compose(self, states: dict[str, DeviceState], now: datetime) -> list[SessionChange]:
        """Update sessions and SoC estimates from one poll; overlay *states* in place."""
        plugged = {}
        for cid in self.chargers:
            st = states.get(cid)
            value = st.extra.get("plugged") if st is not None else None
            plugged[cid] = value if isinstance(value, bool) else None
        changes = self.sessions.update(plugged, now)

        for vid, est in self.estimators.items():
            vs = states.get(vid)
            if vs is not None and vs.available:
                est.observe(vs.soc_pct, _ts(vs.extra.get("soc_timestamp")))

        for cid in self.chargers:
            last = self._last_poll.get(cid)
            self._last_poll[cid] = now
            session = self.sessions.sessions.get(cid)
            st = states.get(cid)
            if last is None or session is None or session.vehicle_id is None or st is None:
                continue
            if st.power_w is not None and st.power_w > 0:
                hours = min(now - last, _MAX_STEP).total_seconds() / 3600.0
                self.estimators[session.vehicle_id].add_energy(st.power_w / 1000.0 * hours)

        for cid in self.chargers:
            if (st := states.get(cid)) is not None:
                states[cid] = self._charger_state(cid, st, states)
        for vid in self.vehicles:
            if (vs := states.get(vid)) is not None:
                states[vid] = self._vehicle_state(vid, vs)
        return changes

    def overlay(
        self, device_id: str, st: DeviceState, states: Mapping[str, DeviceState]
    ) -> DeviceState:
        """*st* of a charger or vehicle with the current estimate laid over it."""
        if device_id in self.chargers:
            return self._charger_state(device_id, st, states)
        return self._vehicle_state(device_id, st)

    def _charger_state(
        self, cid: str, st: DeviceState, states: Mapping[str, DeviceState]
    ) -> DeviceState:
        session = self.sessions.sessions.get(cid)
        vid = session.vehicle_id if session is not None else None
        nxt = self.sessions.next_vehicle.get(cid)
        extra = {
            **st.extra, "vehicle_id": vid, "guest": session is not None and vid is None,
            "next_vehicle": nxt,
            # A guest is plugged in here, or expected here next.
            "guest_here": (session is not None and vid is None) or (session is None and nxt == "guest"),
            "guest_mode": self.guest_mode(cid),
        }
        soc = None
        if vid is not None:
            est = self.estimators[vid].state
            soc = est.soc_pct
            vs = states.get(vid)
            extra.update(
                soc_estimated=est.estimated,
                soc_reported_at=est.reported_at.isoformat() if est.reported_at else None,
                range_km=vs.extra.get("range_km") if vs is not None else None,
            )
        return st.model_copy(update={"soc_pct": soc, "extra": extra})

    def _vehicle_state(self, vid: str, vs: DeviceState) -> DeviceState:
        est = self.estimators[vid].state
        cid = self.sessions.charger_of(vid)
        session = self.sessions.sessions.get(cid) if cid else None
        extra = {
            **vs.extra,
            "charger_id": cid,
            "session_since": session.started_at.isoformat() if session else None,
            "soc_estimated": est.estimated,
            "soc_reported_pct": est.reported_soc_pct,
            "soc_reported_at": est.reported_at.isoformat() if est.reported_at else None,
            "charger_status": self.sessions.status(vid),
        }
        soc = est.soc_pct if est.soc_pct is not None else vs.soc_pct
        return vs.model_copy(update={
            "soc_pct": soc, "available": vs.available or soc is not None, "extra": extra,
        })

    # ── estimates after a start ────────────────────────────────────────

    def estimates_to_restore(self) -> list[tuple[str, str, datetime]]:
        """``(vehicle, charger, since)`` for each car whose estimate should get
        the energy its charger recorded since *since*: the car's last report,
        or the plug-in if that was later.  Call after ``compose``; every car is
        named at most once — a car that is away needs nothing, one without a
        reading yet is named once it has one."""
        out: list[tuple[str, str, datetime]] = []
        for vid in sorted(self._restore_pending):
            cid = self.sessions.charger_of(vid)
            if cid is None:
                self._restore_pending.discard(vid)
                continue
            est = self.estimators[vid].state
            if est.soc_pct is None:
                continue
            self._restore_pending.discard(vid)
            session = self.sessions.sessions[cid]
            if est.reported_at is not None:
                out.append((vid, cid, max(est.reported_at, session.started_at)))
        return out

    def restore_estimate(self, vehicle_id: str, kwh: list[float]) -> float:
        """Add recorded charger energy (kWh per history bucket, oldest first) to
        *vehicle_id*'s estimate; returns the percentage points gained."""
        est = self.estimators[vehicle_id]
        before = est.state.soc_pct
        for wall_kwh in kwh:
            est.add_energy(wall_kwh)
        after = est.state.soc_pct
        return (after - before) if before is not None and after is not None else 0.0

    # ── helpers for the server ─────────────────────────────────────────

    def guest_mode(self, charger_id: str) -> str:
        """How a guest at *charger_id* charges: chosen for this guest, else
        the charger's configured ``guest_mode`` (default PV only)."""
        return self.sessions.guest_modes.get(charger_id) or str(
            self.chargers[charger_id].params.get("guest_mode", "pv_only"))

    def session(self, charger_id: str) -> ChargingSession | None:
        return self.sessions.sessions.get(charger_id)

    def charger_vehicle_id(self, vehicle_id: str | None, charger_id: str) -> Any:
        """*vehicle_id*'s id in *charger_id*'s system (``charger_ids``), 0 for a
        guest, or None when the vehicle has no id there."""
        charger = self.chargers[charger_id]
        if vehicle_id is None:
            return 0
        ids = self.vehicles[vehicle_id].params.get("charger_ids") or {}
        return ids.get(charger.type)

    def soc_push_target(self, vehicle_id: str) -> tuple[str, Any] | None:
        """``(charger_id, id in that charger system)`` to publish *vehicle_id*'s
        SoC to: its current charger, else any charger of a system it has an
        id in; None when it has none or ``push_soc_to_charger`` is off."""
        spec = self.vehicles[vehicle_id]
        if not spec.params.get("push_soc_to_charger"):
            return None
        ids = spec.params.get("charger_ids") or {}
        current = self.sessions.charger_of(vehicle_id)
        order = ([current] if current else []) + [c for c in self.chargers if c != current]
        for cid in order:
            vid = ids.get(self.chargers[cid].type)
            if vid is not None:
                return cid, vid
        return None

