"""The plan: active plan, snapshots and their inputs, execution, forecasts, what each controllable device is planned to do.

Routes of the HTTP API, mounted by ``Application._build_api``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

from fastapi import FastAPI, HTTPException

from ..core.models import EnergyPlan, ev_current_mode, ev_step_mode, intent_display_mode
from ..core.reason_time import render_reason
from ..core.timeutil import as_utc
from ..replay.inputs import decompress as decompress_inputs
from .field_names import NeutralJSONResponse
from .forecast_accuracy import build_forecast_accuracy
from .plan_inputs import _collect_forecasts, _infer_effective_horizon
from .timeline import car_away_spans, level_is_away, next_change, plan_steps
from .timeline import expected_json as _expected_json

if TYPE_CHECKING:
    from . import Application


def mount_plan_api(api: FastAPI, app: Application) -> None:
    """The plan: active plan, snapshots and their inputs, execution, forecasts, what each controllable device is planned to do."""

    @api.get("/api/plan")
    async def get_plan(detail: bool = False) -> dict:
        """Active EnergyPlan: all intents with planned power and mode.

        ``detail=true`` returns every field of each flow (load, storage
        and EV power, stored energy per battery, prices — the plan's
        economics) instead of the slim set the UI needs.
        """
        plan = app._display_plan or app._control_loop.active_plan
        if plan is None:
            return {"created_at": None, "step_minutes": app._optimizer.step_minutes, "intents": []}
        return _plan_payload(plan, detail)

    def _plan_payload(
        plan: EnergyPlan,
        detail: bool,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> dict:
        """JSON view of *plan*; flows/intents limited to ``[start, end)``."""
        def keep(ts: datetime) -> bool:
            ts = as_utc(ts)
            return (start is None or ts >= start) and (end is None or ts < end)

        return {
            "created_at": plan.created_at.isoformat(),
            "step_minutes": plan.step_minutes,
            # How the plan was solved (build / solve / polish time, model
            # size, gap, time limit, warm start); None for older plans.
            "solve": plan.solve.model_dump(mode="json") if plan.solve is not None else None,
            # The days after the plan in coarse steps (each with its
            # ``hours``), on estimated prices: what the plan expects to do
            # there.  Not followed; the next plans decide those days.
            "outlook": [
                f.model_dump(mode="json") for f in plan.outlook
                if start is None and end is None
            ],
            # Solved site flows (effective PV incl. live floor, grid
            # import/export) — the UI should use these instead of
            # re-deriving import from the raw forecast series.
            "flows": [
                f.model_dump(mode="json") if detail else {
                    "timestep": f.timestep.isoformat(),
                    "pv_kw": f.pv_kw,
                    "grid_import_kw": f.grid_import_kw,
                    "grid_export_kw": f.grid_export_kw,
                    "marginal_price_eur_per_kwh": f.marginal_price_eur_per_kwh,
                }
                for f in plan.flows
                if keep(f.timestep)
            ],
            "intents": [
                {
                    "device_id": i.device_id,
                    "timestep": i.timestep.isoformat(),
                    "mode": intent_display_mode(i),
                    "planned_kw": i.power_kw,
                    "grid_allowed": i.grid_allowed,
                    "export_allowed": i.export_allowed,
                    # The device does this on its own (a battery
                    # calibrating its state of charge), whatever it is sent.
                    "device_forced": i.device_forced,
                    "reserved_kwh": i.reserved_kwh,
                    "stored_energy_kwh": i.stored_energy_kwh,
                    # Why (plugins/milp_highs/explain.py): a sentence,
                    # the constraints that limit the slot and, for
                    # batteries, the value of 1 kWh stored.
                    # Its moments named for the reader now (core.reason_time).
                    "reason": render_reason(i.reason, datetime.now(UTC)),
                    "binding_constraints": i.binding_constraints,
                    "energy_value_eur_per_kwh": i.energy_value_eur_per_kwh,
                }
                for i in plan.intents
                if keep(i.timestep)
            ],
        }

    @api.get("/api/plan/snapshots")
    async def list_plan_snapshots(start: datetime, end: datetime | None = None) -> dict:
        """Stored plans made in ``[start, end)`` (creation time and whether
        it is the plan made shortly before local midnight for the coming
        day).  Kept as long as
        the measurement history.  Naive times are read as UTC."""
        start = as_utc(start)
        end = as_utc(end) if end is not None else datetime.now(timezone.utc)
        return {"snapshots": await app._storage.list_plan_snapshots(start, end)}

    @api.get("/api/plan/snapshot")
    async def get_plan_snapshot(
        at: datetime | None = None,
        day_ahead_date: date | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        detail: bool = True,
    ) -> dict:
        """A stored plan in the ``/api/plan`` format: the last plan made at
        or before *at*, or the day-ahead plan of the local day
        *day_ahead_date*.  *start*/*end* limit the flows and intents."""
        if (at is None) == (day_ahead_date is None):
            raise HTTPException(status_code=400, detail="give exactly one of at, day_ahead_date")
        if day_ahead_date is not None:
            midnight = datetime(
                day_ahead_date.year, day_ahead_date.month, day_ahead_date.day
            ).astimezone(timezone.utc)
            plan = await app._storage.load_plan_snapshot(midnight, day_ahead_only=True)
        else:
            plan = await app._storage.load_plan_snapshot(as_utc(at))
        if plan is None:
            raise HTTPException(status_code=404, detail="no stored plan")
        return _plan_payload(
            plan, detail,
            as_utc(start) if start is not None else None,
            as_utc(end) if end is not None else None,
        )

    @api.get("/api/plan/snapshot/inputs")
    async def get_plan_snapshot_inputs(at: datetime) -> NeutralJSONResponse:
        """The optimizer's inputs of the plan made at exactly *at* (its
        ``created_at``): the context it was solved from, to make it again
        (``replay``, #68).  404 for plans from before inputs were recorded."""
        blob = await app._storage.load_plan_inputs(as_utc(at))
        if blob is None:
            raise HTTPException(status_code=404, detail="no recorded inputs for this plan")
        return NeutralJSONResponse(decompress_inputs(blob))

    @api.get("/api/execution")
    async def get_execution(
        start: datetime, end: datetime | None = None, device_ids: str = ""
    ) -> dict:
        """Control execution log in ``[start, end)``: per slot and device
        the dominant intent mode, time-averaged planned power, setpoint
        sent and measured power (W, + = charge/consume).  ``observed``:
        the device was in observe mode, ``setpoint_w`` is what would have
        been sent."""
        start = as_utc(start)
        end = as_utc(end) if end is not None else datetime.now(timezone.utc)
        if end - start > timedelta(days=8):
            raise HTTPException(status_code=400, detail="window is limited to 8 days")
        ids = [d.strip() for d in device_ids.split(",") if d.strip()]
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "slots": await app._storage.query_execution(start, end, ids or None),
        }

    @api.post("/api/plan/refresh")
    async def trigger_plan_refresh() -> dict:
        """Trigger an immediate plan recomputation outside the normal interval."""
        await app._run_plan()
        plan = app._display_plan or app._control_loop.active_plan
        return {"ok": True, "created_at": plan.created_at.isoformat() if plan else None}

    @api.get("/api/debug/plan_inputs")
    async def debug_plan_inputs() -> dict:
        """Debug: show what the optimizer would receive on the next plan run."""
        device_states = {
            did: state
            for device in app._registry.all()
            if (state := app._registry.latest_state(device.device_id)) is not None
            for did in (device.device_id,)
        }
        forecasts = await _collect_forecasts(app._forecast_providers, app._horizon)
        effective_horizon = _infer_effective_horizon(
            forecasts, app._optimizer.step_minutes, app._horizon
        )
        return {
            "storage_constraints": [s.device_id for s in app._storage_constraints],
            "device_states": {did: {"soc_pct": s.soc_pct, "available": s.available} for did, s in device_states.items()},
            "forecast_quantities": {str(k): len(v) for k, v in forecasts.items()},
            "effective_horizon_h": effective_horizon.total_seconds() / 3600,
            "n_steps": int(effective_horizon.total_seconds() / (app._optimizer.step_minutes * 60)),
        }

    @api.get("/api/forecast")
    async def get_forecast() -> dict:
        """Last forecast snapshot aligned to the active plan timesteps."""
        return await app._aligned_forecast()

    @api.get("/api/forecast/accuracy")
    async def get_forecast_accuracy(days: int = 7) -> dict:
        """How well the forecasts the planner used worked, over the last
        *days* local days (today so far included), per hour (``t``):
        ``price`` (import price of the default tariff, per kWh), ``solar``
        (production, kWh) and ``load`` (consumption Nornwatt does not
        control: household, consumers and separately billed loads;
        batteries, cars and the devices it schedules left out), each
        with ``actual`` and per lead (days between the start of the day
        the forecast was made and the day it is for; 0 = made as the
        day began) ``forecast`` and ``deviation`` (``value``: price as
        the mean difference per hour, solar and load as the mean
        difference of the day's total over whole days; ``days``).
        ``leads``: the leads recorded in the range.  The forecasts are
        those of the day-ahead plan of each day and its outlook."""
        try:
            return await build_forecast_accuracy(app, days, datetime.now(UTC))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    # ── Controllable devices (EV chargers + storage + threshold loads) ──

    @api.get("/api/controllable")
    async def get_controllable() -> dict:
        """Plan data for all controllable devices."""
        plan = app._display_plan or app._control_loop.active_plan
        now = datetime.now(timezone.utc)
        step_min: int = app._optimizer.step_minutes

        def _sorted_intents(device_id: str) -> list:
            if plan is None:
                return []
            return sorted(
                [i for i in plan.intents if i.device_id == device_id],
                key=lambda i: i.timestep,
            )

        def _split_active(steps: list[dict]) -> tuple[dict | None, list[dict]]:
            """Return (active_step, steps_from_active) for plain step dicts.

            The active slot is the one with the greatest timestamp ≤ now —
            slot timestamps mark slot *starts*; same semantics as the
            control loop's ``_find_intent()``.
            """
            past   = [s for s in steps if datetime.fromisoformat(s["ts"]) <= now]
            future = [s for s in steps if datetime.fromisoformat(s["ts"]) > now]
            active = past[-1] if past else None
            return active, ([active] if active else []) + future

        # All plan timestamps in order (used to fill EV idle gaps)
        all_plan_ts: list[datetime] = sorted(
            {i.timestep for i in plan.intents} if plan else []
        )
        step_h: float = step_min / 60.0
        # The import price of each step (a car's chart shows it).
        price_by_ts = {f.timestep: f.import_price for f in (plan.flows if plan else [])}

        devices = []

        # ── EV chargers ─────────────────────────────────────────────
        for asset in app._ev_assets:
            state = (
                app._registry.latest_state(asset.device_id) if asset.device_id
                else app._registry.latest_state(asset.asset_id)
            )
            soc_pct = state.soc_pct if state is not None else None
            power_w = state.power_w if state is not None and asset.device_id else None
            connected = state.available if state is not None and asset.device_id else False

            # EV intents are sparse (only charging steps); build a lookup
            # and walk every plan timestamp to reconstruct the SoC trajectory.
            ev_goal = next((g for g in app._last_ev_goals if g.asset_id == asset.asset_id), None)
            # A car that is away: the charging the plan expects once it is
            # back (an expected session), from the SoC it comes home with.
            expected = ev_goal if ev_goal is not None and ev_goal.predicted else None
            plan_device = asset.device_id or (expected.device_id if expected else "")
            intent_by_ts = {i.timestep: i for i in _sorted_intents(plan_device)} if plan_device else {}
            phase2_start = ev_goal.phase2_start_time if ev_goal else None
            energy_kwh = (soc_pct or 0.0) / 100.0 * asset.capacity_kwh
            if expected is not None:
                energy_kwh = expected.current_soc_pct / 100.0 * asset.capacity_kwh
            cap_limit = asset.capacity_kwh * asset.charge_limit_soc_pct / 100.0
            # The charge level is the plan's own (trips and charging included),
            # none while the car is away.  Only without one (no goal of the
            # car) it is the level measured now plus what is planned to charge,
            # and none for a car that is not plugged in and not expected.
            planned_soc = {f.timestep: f.ev_soc_pct.get(plan_device) for f in (plan.flows if plan else [])
                           } if plan_device else {}
            plan_has_levels = any(v is not None for v in planned_soc.values())
            has_level = plan_has_levels or connected or expected is not None
            away = car_away_spans(ev_goal)
            steps = []
            for ts in all_plan_ts:
                intent = intent_by_ts.get(ts)
                mode = ev_step_mode(intent, ts, phase2_start)
                planned_kw = intent.power_kw if intent else 0.0
                if planned_kw > 0:
                    energy_kwh = min(cap_limit, energy_kwh + planned_kw * step_h)
                level = (planned_soc.get(ts) if plan_has_levels
                         else round(energy_kwh / asset.capacity_kwh * 100, 1))
                if not has_level or level_is_away(away, ts + timedelta(hours=step_h)):
                    level = None
                steps.append({
                    "ts": ts.isoformat(),
                    "mode": mode,
                    "planned_kw": planned_kw,
                    "soc_pct": level,
                    "reason": render_reason(intent.reason, now) if intent else None,
                    "price": price_by_ts.get(ts),
                })

            active, from_active = _split_active(steps)
            # Same helper as the HA ``charging_state`` sensor.
            current_mode = ev_current_mode(
                plan, asset.device_id, phase2_start, now,
                force_charge=asset.asset_id in app._ev_force_charge,
                disabled=asset.asset_id in app._disabled_chargepoints,
            )

            devices.append({
                "device_id": asset.asset_id,
                "vehicle_id": asset.asset_id,
                "charger_id": asset.device_id or None,
                "label": asset.label,
                "category": "vehicle",
                "capacity_kwh": asset.capacity_kwh,
                "soc_pct": soc_pct,
                "connected": connected,
                "power_w": power_w,
                "plan": {
                    "current_mode": current_mode,
                    # Why the plan does this now (the active slot's reason).
                    "current_reason": active["reason"] if active else None,
                    "steps": steps,
                    "next_change": next_change(from_active, now),
                },
                "expected": _expected_json(expected) if expected else None,
                # A car that is away without one: why (no target, no
                # likely evening, its charger taken or not assigned).
                "not_expected": (None if expected is not None or asset.device_id
                                 else app._expected_why.get(asset.asset_id)),
            })

        # ── Storage devices ─────────────────────────────────────────
        for sc in app._storage_constraints:
            state = app._registry.latest_state(sc.device_id)
            soc_pct = state.soc_pct if state is not None else None
            power_w = state.power_w if state is not None else None

            steps = plan_steps(_sorted_intents(sc.device_id), capacity_kwh=sc.capacity_kwh, now=now)
            active, from_active = _split_active(steps)
            current_mode = (
                active["mode"] if active
                else (from_active[0]["mode"] if from_active else "idle")
            )

            devices.append({
                "device_id": sc.device_id,
                "label": app._label(sc.device_id),
                "category": "battery",
                "capacity_kwh": sc.capacity_kwh,
                "max_charge_kw": sc.max_charge_kw,
                "max_discharge_kw": sc.max_discharge_kw,
                "min_soc_pct": sc.min_soc_pct,
                "max_soc_pct": sc.max_soc_pct,
                "soc_pct": soc_pct,
                "power_w": power_w,
                "plan": {
                    "current_mode": current_mode,
                    # Why the plan does this now (the active slot's reason).
                    "current_reason": active["reason"] if active else None,
                    "steps": steps,
                    "next_change": next_change(from_active, now),
                },
            })

        # ── Threshold devices ───────────────────────────────────────
        for tc in app._threshold_constraints:
            state = app._registry.latest_state(tc.device_id)
            current_value: float | None = None
            power_w: float | None = None
            if state is not None:
                raw = state.extra.get("measured_value")
                current_value = float(raw) if raw is not None else None
                power_w = state.power_w

            steps = plan_steps(_sorted_intents(tc.device_id), threshold=True, now=now)
            active, from_active = _split_active(steps)
            current_mode = (
                active["mode"] if active
                else (from_active[0]["mode"] if from_active else "standby")
            )

            devices.append({
                "device_id": tc.device_id,
                "label": tc.label or app._label(tc.device_id),
                "category": "thermal_load",
                "unit": tc.unit,
                "bottom_threshold": tc.bottom_threshold,
                "top_threshold": tc.top_threshold,
                "direction": tc.direction,
                "rated_power_kw": tc.rated_power_kw,
                "current_value": current_value,
                "power_w": power_w,
                "plan": {
                    "current_mode": current_mode,
                    # Why the plan does this now (the active slot's reason).
                    "current_reason": active["reason"] if active else None,
                    "steps": steps,
                    "next_change": next_change(from_active, now),
                },
            })

        return {"devices": devices, "step_minutes": step_min}
