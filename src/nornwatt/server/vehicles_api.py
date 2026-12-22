"""Cars and chargers: charge plans, journeys, the day-type calendar, force charge, sessions.

Routes of the HTTP API, mounted by ``Application._build_api``.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ..assets.ev import (
    EvChargingAsset,
    EvDayOverride,
    EvWeeklyTarget,
    default_weekly_target,
)
from ..assets.loader import asset_zoneinfo, resolve_active_goals, upcoming_days
from ..core import regional
from ..core.ev.day_types import (
    DAY_TYPE_LABELS,
    DAY_TYPES,
    TEMPLATE_MODES,
    DayTypeTarget,
    car_owner,
    day_type_targets,
    expand_range,
    household_owner,
    person_owner,
)
from ..core.ev.journeys import JourneyEntry, valid_hhmm
from ..core.timeutil import as_utc
from .timeline import expected_json as _expected_json
from .timeline import planned_soc_at

if TYPE_CHECKING:
    from . import Application

_log = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Application
# ──────────────────────────────────────────────────────────────────────────────


class WeeklyPlanRow(BaseModel):
    weekday: int              # ISO 1=Mon … 7=Sun
    enabled: bool
    target_soc_pct: float
    target_by: str            # "HH:MM" asset-local


class WeeklyPlanBody(BaseModel):
    weekly: list[WeeklyPlanRow]


class DayOverrideBody(BaseModel):
    skip: bool = False
    target_soc_pct: float | None = None
    target_by: str | None = None   # "HH:MM" asset-local


class JourneyBody(BaseModel):
    distance_km: float | None = None   # None: the title's
    round_trip: bool | None = None     # None: by the event's length
    departure: str | None = None       # "HH:MM" asset-local; None: the event's


class DayTypeBody(BaseModel):
    owner: str                     # person:<id>, household or car:<id>
    start: str                     # YYYY-MM-DD
    end: str | None = None         # YYYY-MM-DD, both included; default: start
    day_type: str | None = None    # None removes the entries


class DayTypeTargetRow(BaseModel):
    day_type: str
    mode: str = "weekly"           # weekly | none | target
    target_soc_pct: float | None = None
    target_by: str | None = None


class DayTypeTargetsBody(BaseModel):
    targets: list[DayTypeTargetRow]


def mount_vehicles_api(api: FastAPI, app: Application) -> None:
    """Cars and chargers: charge plans, journeys, the day-type calendar, force charge, sessions."""

    # ── EV charging targets ────────────────────────────────────────

    @api.get("/api/vehicles")
    async def get_vehicles() -> list[dict]:
        """Every vehicle: where it is, its SoC, charging goal and plans."""
        device_states = {
            did: state
            for device in app._registry.all()
            if (state := app._registry.latest_state(device.device_id)) is not None
            for did in (device.device_id,)
        }
        # Compute fresh goals so target always reflects the current plan/overrides,
        # not the (potentially stale) last plan run.
        fresh_goals = resolve_active_goals(
            app._ev_assets, device_states,
            app._ev_weekly_plans, app._ev_day_overrides,
            overdue_dismissed=app._ev_overdue_dismissed,
            plugged_since=app._ev_plugged_since,
            feasibility_margin=app._ev_feasibility_margin,
            keep_met={vid for vid, lr in getattr(app, "_habits_learners", {}).items()
                      if lr.in_use},
            # The day types, as for the plan and the day list: a day whose
            # target its day type removed is no deadline.
            car_days=app._all_car_days(),
        )
        loop = getattr(app, "_control_loop", None)
        vehicles_plan = app._display_plan or (loop.active_plan if loop is not None else None)
        result = []
        for asset in app._ev_assets:
            # At a charger: the charger's state with the vehicle's SoC;
            # away: the vehicle's own state.
            charger_state = (
                app._registry.latest_state(asset.device_id) if asset.device_id else None
            )
            vehicle_state = app._registry.latest_state(asset.asset_id)
            state = charger_state or vehicle_state
            vx = vehicle_state.extra if vehicle_state is not None else {}
            charger_spec = app._fleet.chargers.get(asset.device_id)
            goal = next((g for g in fresh_goals if g.asset_id == asset.asset_id), None)
            # phase1/phase2 kWh come from the last optimizer run (more accurate energy split)
            planned = next((g for g in app._last_ev_goals if g.asset_id == asset.asset_id), None)
            force = app._ev_force_charge.get(asset.asset_id)
            result.append({
                "vehicle_id":     asset.asset_id,
                # The charger it is at (its plan intents are the
                # charger's); None while away.
                "charger_id":     asset.device_id or None,
                "charger_label":  charger_spec.display_name if charger_spec else None,
                "session_since":  vx.get("session_since"),
                "label":          asset.label,
                "connected":      charger_state.available if charger_state else False,
                # The charger's measured power while the car has its
                # session there; None while away.
                "power_w":        (charger_state.power_w
                                   if charger_state is not None and charger_state.available
                                   else None),
                "soc_pct":        state.soc_pct if state else None,
                "soc_estimated":  bool(vx.get("soc_estimated")),
                "soc_reported_pct": vx.get("soc_reported_pct"),
                "soc_reported_at": vx.get("soc_reported_at"),
                "range_km":       vx.get("range_km"),
                "car_plugged":    vx.get("car_plugged"),
                # Its charger: plugged in / selected for the next plug-in /
                # its default / taken by another car (greyed out in the UI).
                "charger_status": app._charger_status(
                    app._fleet.sessions.status(asset.asset_id)),
                "location_home":  vx.get("location_home"),
                "charge_limit_soc_pct": asset.charge_limit_soc_pct,
                "max_charge_kw":  asset.max_charge_kw,
                "goal": {
                    "target_soc_pct":   goal.target_soc_pct,
                    "target_by":        goal.target_by.isoformat(),
                    "phase1_kwh":       round(planned.phase1_required_kwh, 2) if planned else 0.0,
                    "phase2_kwh":       round(planned.phase2_required_kwh, 2) if planned else 0.0,
                    "phase2_start":     planned.phase2_start_time.isoformat() if planned else goal.target_by.isoformat(),
                    # What the plan expects the car to have at target_by
                    # (None: the plan does not reach it yet).
                    "expected_soc_pct": planned_soc_at(
                        vehicles_plan, asset.device_id, goal.target_by),
                } if goal else None,
                "force_charge": {"target_soc_pct": force} if force is not None else None,
                # What the learned driving habits add to the last plan:
                # energy beyond the target charged ahead for the next days.
                "habits": app._vehicle_habits(asset.asset_id, planned),
                # Away: the session the plan expects (also without learned
                # habits), else why there is none.
                "expected": (_expected_json(planned)
                             if planned is not None and planned.predicted else None),
                "not_expected": (None if asset.device_id or (planned is not None and planned.predicted)
                                 else app._expected_why.get(asset.asset_id)),
                "next_days": upcoming_days(
                    asset,
                    app._ev_weekly_plans.get(asset.asset_id, {}),
                    app._ev_day_overrides.get(asset.asset_id, {}),
                    car_days=app._car_days(asset.asset_id),
                ),
                # Its coming journeys and the target each sets (core/ev/journeys).
                "journeys": app._journeys_json(asset, state.soc_pct if state else None),
                "disabled": asset.asset_id in app._disabled_chargepoints,
            })
        return result

    def _parse_ev_asset(asset_id: str) -> EvChargingAsset:
        asset = next((a for a in app._ev_assets if a.asset_id == asset_id), None)
        if asset is None:
            raise HTTPException(404, f"Unknown EV asset: {asset_id!r}")
        return asset

    def _validate_soc(soc: float) -> None:
        if not (0 <= soc <= 100):
            raise HTTPException(400, "target_soc_pct must be 0–100")

    def _validate_hhmm(s: str) -> str:
        parts = s.split(":")
        try:
            h, m = int(parts[0]), int(parts[1])
            if len(parts) < 2 or not (0 <= h <= 23 and 0 <= m <= 59):
                raise ValueError
        except (ValueError, IndexError):
            raise HTTPException(400, f"Invalid target_by time: {s!r} (expected HH:MM)")
        return f"{h:02d}:{m:02d}"

    def _parse_date(s: str) -> date:
        try:
            return date.fromisoformat(s)
        except ValueError:
            raise HTTPException(400, f"Invalid date: {s!r} (expected YYYY-MM-DD)")

    @api.get("/api/vehicles/{vehicle_id}/plan")
    async def get_ev_plan(vehicle_id: str) -> dict:
        """Weekly plan, active dated overrides, and the effective next 7 days."""
        asset = _parse_ev_asset(vehicle_id)
        weekly = app._ev_weekly_plans.get(vehicle_id, {})
        overrides = app._ev_day_overrides.get(vehicle_id, {})
        return {
            "vehicle_id": vehicle_id,
            "timezone": regional.current().time_zone,
            "weekly": [
                {
                    "weekday": wd,
                    "enabled": (wt := default_weekly_target(asset, weekly, wd)).enabled,
                    "target_soc_pct": wt.target_soc_pct,
                    "target_by": wt.target_by,
                }
                for wd in range(1, 8)
            ],
            "overrides": [
                {
                    "date": d.isoformat(),
                    "skip": ov.skip,
                    "target_soc_pct": ov.target_soc_pct,
                    "target_by": ov.target_by,
                }
                for d, ov in sorted(overrides.items())
            ],
            "days": upcoming_days(asset, weekly, overrides,
                                  car_days=app._car_days(vehicle_id)),
            "day_type_targets": [
                t.to_dict() for t in day_type_targets(
                    app._ev_day_type_targets.get(vehicle_id)).values()
            ],
        }

    @api.put("/api/vehicles/{vehicle_id}/plan")
    async def put_ev_weekly_plan(vehicle_id: str, body: WeeklyPlanBody) -> dict:
        """Replace the weekly plan (one row per ISO weekday)."""
        _parse_ev_asset(vehicle_id)
        entries: list[EvWeeklyTarget] = []
        seen: set[int] = set()
        for row in body.weekly:
            if not (1 <= row.weekday <= 7) or row.weekday in seen:
                raise HTTPException(400, f"Invalid or duplicate weekday: {row.weekday}")
            seen.add(row.weekday)
            _validate_soc(row.target_soc_pct)
            entries.append(EvWeeklyTarget(
                weekday=row.weekday,
                enabled=row.enabled,
                target_soc_pct=row.target_soc_pct,
                target_by=_validate_hhmm(row.target_by),
            ))
        await app._save_ev_weekly_plan(vehicle_id, entries)
        return {"status": "ok", "vehicle_id": vehicle_id}

    @api.put("/api/vehicles/{vehicle_id}/plan/{day}")
    async def put_ev_day_override(vehicle_id: str, day: str, body: DayOverrideBody) -> dict:
        """Skip or re-target one concrete date. Expires after that local day."""
        asset = _parse_ev_asset(vehicle_id)
        d = _parse_date(day)
        today_local = datetime.now(timezone.utc).astimezone(asset_zoneinfo(asset)).date()
        if d < today_local:
            raise HTTPException(400, f"Date {day} is in the past")
        if body.skip:
            override = EvDayOverride(date=d, skip=True)
        else:
            if body.target_soc_pct is None or body.target_by is None:
                raise HTTPException(400, "Provide skip=true or target_soc_pct + target_by")
            _validate_soc(body.target_soc_pct)
            override = EvDayOverride(
                date=d, skip=False,
                target_soc_pct=body.target_soc_pct,
                target_by=_validate_hhmm(body.target_by),
            )
        await app._set_ev_day_override(vehicle_id, override)
        _log.info("EV day override: %r %s → %s", vehicle_id, day,
                  "skip" if override.skip else f"{override.target_soc_pct:.0f}% by {override.target_by}")
        asyncio.create_task(app._run_plan())
        return {"status": "ok", "vehicle_id": vehicle_id, "date": day}

    @api.delete("/api/vehicles/{vehicle_id}/plan/{day}")
    async def delete_ev_day_override(vehicle_id: str, day: str) -> dict:
        """Revert one date to the weekly plan."""
        _parse_ev_asset(vehicle_id)
        d = _parse_date(day)
        if d not in app._ev_day_overrides.get(vehicle_id, {}):
            raise HTTPException(404, f"No override for {vehicle_id!r} on {day}")
        await app._clear_ev_day_override(vehicle_id, d)
        _log.info("EV day override cleared: %r %s", vehicle_id, day)
        asyncio.create_task(app._run_plan())
        return {"status": "ok", "vehicle_id": vehicle_id, "date": day}

    # ── Journeys (core/ev/journeys): what the user enters on the car page ──

    @api.put("/api/vehicles/{vehicle_id}/journeys/{day}")
    async def put_ev_journey(vehicle_id: str, day: str, body: JourneyBody) -> dict:
        """Set the distance, one way / there and back and the departure of
        the car's journey departing on *day*; a field left empty keeps the
        event's (the title's distance, the default by its length, its
        start)."""
        _parse_ev_asset(vehicle_id)
        d = _parse_date(day)
        if body.distance_km is not None and not (0 < body.distance_km <= 10000):
            raise HTTPException(400, "distance_km must be above 0 and at most 10000")
        if body.departure is not None and not valid_hhmm(body.departure):
            raise HTTPException(400, "departure must be HH:MM")
        entry = JourneyEntry(distance_km=body.distance_km, round_trip=body.round_trip,
                             departure=body.departure)
        await app._set_ev_journey(vehicle_id, d, entry)
        _log.info("Journey of %r on %s: %s", vehicle_id, day, entry)
        return {"status": "ok", "vehicle_id": vehicle_id, "date": day}

    @api.delete("/api/vehicles/{vehicle_id}/journeys/{day}")
    async def delete_ev_journey(vehicle_id: str, day: str) -> dict:
        """Forget what was entered for the journey: back to the event's."""
        _parse_ev_asset(vehicle_id)
        await app._set_ev_journey(vehicle_id, _parse_date(day), None)
        return {"status": "ok", "vehicle_id": vehicle_id, "date": day}

    # ── Day types (core/ev/day_types): the calendar ──

    def _calendar_owners() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [
            {"owner": person_owner(p.id), "kind": "person", "id": p.id, "label": p.display,
             "working_weekdays": sorted(p.working_weekdays), "holiday_country": p.country,
             "holiday_region": p.region, "cars": list(p.cars)}
            for p in app._day_types.people
        ]
        out.append({"owner": household_owner(), "kind": "household", "id": "household",
                    "label": "Household"})
        for a in app._ev_assets:
            if a.asset_id.startswith("guest@"):
                continue
            out.append({"owner": car_owner(a.asset_id), "kind": "car", "id": a.asset_id,
                        "label": a.label,
                        "people": [p.display for p in app._day_types.people_of(a.asset_id)]})
        return out

    def _calendar_day(owner: dict[str, Any], day: date) -> dict[str, Any]:
        kind = owner["kind"]
        holiday: str | None = None
        if kind == "person":
            person = app._day_types.person(owner["id"])
            found = app._day_types.for_person(person, day) if person else None
            holiday = app._day_types.holiday_of(person, day) if person else None
        elif kind == "household":
            found = app._day_types.for_household(day)
        else:
            found = app._day_types.for_car(owner["id"], day)
        return {"date": day.isoformat(),
                **(found.to_dict() if found else {"type": None, "label": None, "source": None,
                                                  "detail": None}),
                "manual": app._day_types.manual(owner["owner"], day),
                "holiday": holiday,
                **({"car": app._day_types.car_of(owner["owner"], day),
                    "car_picked": app._day_types.cars.get(owner["owner"], {}).get(day)}
                   if kind != "car" else {})}

    @api.get("/api/calendar")
    async def get_calendar(start: str | None = None, end: str | None = None) -> dict:
        """Day types of every person, the household and every car from
        *start* to *end* (dates, both included; default: two weeks back,
        five weeks ahead), with where each came from."""
        cars = [a for a in app._ev_assets if not a.asset_id.startswith("guest@")]
        today = datetime.now(asset_zoneinfo(cars[0])).date() if cars else date.today()
        first = _parse_date(start) if start else today - timedelta(days=14)
        last = _parse_date(end) if end else today + timedelta(days=34)
        if last < first or (last - first).days > 400:
            raise HTTPException(400, "end must be after start, at most 400 days")
        owners = _calendar_owners()
        dates = list(expand_range(first, last))
        return {
            "today": today.isoformat(),
            "start": first.isoformat(),
            "end": last.isoformat(),
            "day_types": [{"type": t, "label": DAY_TYPE_LABELS[t]} for t in DAY_TYPES],
            "owners": [{**o, "days": [_calendar_day(o, d) for d in dates]} for o in owners],
            "calendars": {e: s.name or e for e, s in app._calendar_sync.status.items()},
            "cars": [{"id": cid, "label": name}
                     for cid, name in app._calendar_sync.cars().items()],
        }

    @api.put("/api/calendar")
    async def put_calendar(body: DayTypeBody) -> dict:
        """Set (``day_type``) or remove (null) the day type of one owner
        from *start* to *end* (both included), also in the past."""
        owners = {o["owner"] for o in _calendar_owners()}
        if body.owner not in owners:
            raise HTTPException(404, f"Unknown owner {body.owner!r}")
        if body.day_type is not None and body.day_type not in DAY_TYPES:
            raise HTTPException(400, f"Unknown day type {body.day_type!r}")
        first = _parse_date(body.start)
        last = _parse_date(body.end or body.start)
        if last < first or (last - first).days > 400:
            raise HTTPException(400, "end must be after start, at most 400 days")
        await app._set_day_types(
            body.owner, dict.fromkeys(expand_range(first, last), body.day_type))
        return {"status": "ok", "owner": body.owner, "start": first.isoformat(),
                "end": last.isoformat(), "day_type": body.day_type}

    @api.put("/api/vehicles/{vehicle_id}/day_type_targets")
    async def put_ev_day_type_targets(vehicle_id: str, body: DayTypeTargetsBody) -> dict:
        """Replace the car's charge-target template per day type."""
        _parse_ev_asset(vehicle_id)
        targets: list[DayTypeTarget] = []
        for row in body.targets:
            if row.day_type not in DAY_TYPES or row.mode not in TEMPLATE_MODES:
                raise HTTPException(400, f"Invalid day type or mode: {row.day_type!r} {row.mode!r}")
            if row.mode == "target":
                if row.target_soc_pct is None or row.target_by is None:
                    raise HTTPException(400, "A target needs target_soc_pct and target_by")
                _validate_soc(row.target_soc_pct)
                targets.append(DayTypeTarget(row.day_type, "target", row.target_soc_pct,
                                             _validate_hhmm(row.target_by)))
            else:
                targets.append(DayTypeTarget(row.day_type, row.mode))
        await app._save_ev_day_type_targets(vehicle_id, targets)
        return {"status": "ok", "vehicle_id": vehicle_id}

    @api.post("/api/vehicles/{vehicle_id}/force_charge")
    async def force_charge(vehicle_id: str, target_soc_pct: float) -> dict:
        """Charge at full speed until *target_soc_pct*.

        Resets automatically on vehicle unplug or when the target is
        reached.  Only allowed while a vehicle is connected — otherwise
        the flag could never clear.
        """
        asset = _parse_ev_asset(vehicle_id)
        _validate_soc(target_soc_pct)
        if asset.asset_id in app._disabled_chargepoints:
            raise HTTPException(409, f"Chargepoint {vehicle_id!r} is disabled")
        state = app._registry.latest_state(asset.device_id)
        if state is None or not state.available:
            raise HTTPException(409, f"No vehicle connected at {vehicle_id!r}")
        await app._apply_force_charge(vehicle_id, target_soc_pct)
        return {"status": "ok", "vehicle_id": vehicle_id, "target_soc_pct": target_soc_pct}

    @api.delete("/api/vehicles/{vehicle_id}/force_charge")
    async def cancel_force_charge(vehicle_id: str) -> dict:
        """Cancel an active force charge (control returns to the plan)."""
        _parse_ev_asset(vehicle_id)
        if vehicle_id not in app._ev_force_charge:
            raise HTTPException(404, f"No active force charge for {vehicle_id!r}")
        await app._clear_force_charge(vehicle_id, "cancelled via API")
        return {"status": "ok", "vehicle_id": vehicle_id}

    @api.post("/api/vehicles/{vehicle_id}/disable")
    async def disable_chargepoint(vehicle_id: str) -> dict:
        """Exclude this chargepoint from optimizer and control."""
        if not any(a.asset_id == vehicle_id for a in app._ev_assets):
            raise HTTPException(404, f"Unknown EV asset: {vehicle_id!r}")
        await app._storage.set_ev_disabled(vehicle_id)
        app._disabled_chargepoints.add(vehicle_id)
        app._fleet.apply(app._disabled_chargepoints, app._ev_force_charge)
        _log.info("Chargepoint disabled: %r", vehicle_id)
        asyncio.create_task(app._run_plan())
        return {"status": "ok", "vehicle_id": vehicle_id, "disabled": True}

    @api.delete("/api/vehicles/{vehicle_id}/disable")
    async def enable_chargepoint(vehicle_id: str) -> dict:
        """Re-include this chargepoint in optimizer and control."""
        if not any(a.asset_id == vehicle_id for a in app._ev_assets):
            raise HTTPException(404, f"Unknown EV asset: {vehicle_id!r}")
        await app._storage.clear_ev_disabled(vehicle_id)
        app._disabled_chargepoints.discard(vehicle_id)
        app._fleet.apply(app._disabled_chargepoints, app._ev_force_charge)
        _log.info("Chargepoint enabled: %r", vehicle_id)
        asyncio.create_task(app._run_plan())
        return {"status": "ok", "vehicle_id": vehicle_id, "disabled": False}

    # ── Chargers and charging sessions ──────────────────────────────

    @api.get("/api/chargers")
    async def get_chargers() -> list[dict]:
        """Every charger with the car at it (vehicle, guest or none) and the
        vehicles it can be assigned to."""
        out = []
        for cid, spec in app._fleet.chargers.items():
            session = app._fleet.session(cid)
            state = app._registry.latest_state(cid)
            out.append({
                "charger_id": cid,
                "label": spec.display_name,
                "plugged": bool(state.extra.get("plugged")) if state else False,
                "power_w": state.power_w if state else None,
                "default_vehicle": spec.params.get("default_vehicle"),
                # Pre-selected for the next plug-in: a vehicle id, "guest",
                # or None (the default applies).
                "next_vehicle": app._fleet.sessions.next_vehicle.get(cid),
                # How a guest car charges here: chosen for this guest, else configured.
                "guest_mode": app._fleet.guest_mode(cid),
                "session": {
                    "vehicle_id": session.vehicle_id,
                    "guest": session.is_guest,
                    "since": session.started_at.isoformat(),
                    "source": session.source,
                } if session is not None else None,
                "vehicles": [
                    {"vehicle_id": vid, "label": v.display_name}
                    for vid, v in app._fleet.vehicles.items()
                ],
            })
        return out

    @api.put("/api/guest/mode")
    async def put_guest_mode(mode: str, charger_id: str | None = None) -> dict:
        """How the guest car charges: ``pv_only`` (PV surplus) or ``instant``
        (full power now).  At *charger_id*, or wherever the guest is.
        Back to the charger's configured mode when the guest leaves."""
        try:
            await app.set_guest_mode(charger_id, mode)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"status": "ok", "mode": mode}

    @api.put("/api/vehicles/{vehicle_id}/charger")
    async def put_ev_charger(vehicle_id: str, charger_id: str) -> dict:
        """Put a car (or ``guest``) on a charger — the last selection wins.
        A car plugged in there is reassigned now; a free charger expects
        this car at its next plug-in.  ``charger_id=none`` drops the
        car's selections."""
        try:
            await app.select_charger(
                None if vehicle_id == "guest" else vehicle_id,
                None if charger_id == "none" else charger_id,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"status": "ok", "vehicle_id": vehicle_id, "charger_id": charger_id}

    @api.get("/api/sessions")
    async def get_sessions(start: datetime, end: datetime | None = None) -> dict:
        """Charging sessions overlapping ``[start, end)`` (default end: now)."""
        end_ = as_utc(end) if end is not None else datetime.now(UTC)
        return {"sessions": await app._storage.query_vehicle_sessions(as_utc(start), end_)}
