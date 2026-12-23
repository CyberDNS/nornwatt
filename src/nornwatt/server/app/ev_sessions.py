"""Charging sessions: chargers and vehicles, expected sessions, learned habits, charge goals.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from ...assets.ev import (
    EvChargingAsset,
    EvChargingGoal,
    build_goal_from_parts,
    compute_wall_kwh,
)
from ...assets.loader import (
    asset_zoneinfo,
    at_charger,
    build_journey,
    effective_day_target,
    journey_soc_pct,
    with_day_type,
)
from ...core import regional
from ...core.ev.vehicles import MANUAL, SessionChange
from ...core.models import Behaviour, DeviceState, ev_current_mode
from ...core.savings import SavingsTracker
from ...core.timeutil import as_utc
from ...mqtt.ev_entities import charging_mode_from_behaviour
from ...replay.inputs import decompress as decompress_inputs
from ..timeline import booked_slots
from ..timeline import expected_json as _expected_json

_log = logging.getLogger(__name__)


_SOC_PUSH_MIN_INTERVAL_S = 60.0
#: The span of a row of the 5-minute history: a row is complete after it.
_HISTORY_BUCKET = timedelta(minutes=5)


def _evening_json(evening: Any) -> dict[str, Any]:
    """An evening of ``core/ev/driving_habits.likely_arrival`` for the API."""
    return {"at": evening.at.isoformat(), "soc_pct": evening.soc_pct,
            "probability": evening.probability}


def _local_at(day: date, hhmm: str, tz: Any) -> datetime:
    """*day* at ``HH:MM`` local time."""
    hh, _, mm = hhmm.partition(":")
    return datetime.combine(day, datetime.min.time(), tz).replace(hour=int(hh), minute=int(mm))


class EvSessionsMixin:
    """Charging sessions: chargers and vehicles, expected sessions, learned habits, charge goals."""

    # ------------------------------------------------------------------
    # Vehicles and charging sessions
    # ------------------------------------------------------------------

    def _apply_sessions(self) -> None:
        """Recompose the vehicle assets and contributors after a session change."""
        self._ev_assets[:] = self._fleet.assets()
        self._fleet.apply(self._disabled_chargepoints, self._ev_force_charge)

    async def _on_session_changes(
        self, changes: list[SessionChange], *, replan: bool, now: datetime | None = None,
    ) -> None:
        """Persist session changes and react: plug-in time, force charge, openWB
        vehicle assignment, an immediate replan.

        The plug-in time gates the missed-deadline catch-up (see
        ``resolve_active_goals``): set when a vehicle arrives at a charger —
        also on the first poll after a restart, so how long it had been
        plugged in before is unknown and counts as a fresh plug-in — and
        cleared when it leaves.
        """
        now = now or datetime.now(UTC)
        for ch in changes:
            vehicle = ch.vehicle_id or "guest"
            if ch.started:
                session = self._fleet.session(ch.charger_id)
                if session is not None:
                    session.session_id = await self._storage.open_vehicle_session(
                        ch.charger_id, ch.vehicle_id, session.started_at, now, session.source,
                    )
                _log.info("Session: %s at %s (%s)", vehicle, ch.charger_id,
                          session.source if session else "?")
                if ch.vehicle_id is not None:
                    self._ev_plugged_since[ch.vehicle_id] = now
                await self._sync_charger_assignment(ch.charger_id)
            else:
                await self._storage.close_vehicle_sessions(ch.charger_id, now)
                _log.info("Session: %s left %s%s", vehicle, ch.charger_id,
                          " (unplugged)" if ch.unplugged else "")
                if ch.vehicle_id is not None:
                    self._ev_plugged_since[ch.vehicle_id] = None
                    left = self._registry.latest_state(ch.vehicle_id)
                    if ch.unplugged and left is not None and left.soc_pct is not None:
                        self._ev_left_soc[ch.vehicle_id] = (left.soc_pct, now)
                    if ch.vehicle_id in self._ev_force_charge:
                        await self._clear_force_charge(
                            ch.vehicle_id,
                            "vehicle unplugged" if ch.unplugged else "vehicle reassigned",
                        )
        if any(ch.started for ch in changes):  # a pre-selection may have been used up
            await self._save_selections()
        self._apply_sessions()
        if replan:
            # A car arriving shortly after a planning cycle must not wait up
            # to plan_interval_s for a goal.
            asyncio.create_task(self._run_plan())

    async def _sync_charger_assignment(self, charger_id: str) -> None:
        """Make the charger system's own vehicle assignment match the session
        (openWB: the vehicle whose SoC limit and profile it uses)."""
        device = self._registry.get(charger_id)
        session = self._fleet.session(charger_id)
        if session is None or device is None or not hasattr(device, "assign_vehicle"):
            return
        wanted = self._fleet.charger_vehicle_id(session.vehicle_id, charger_id)
        # A manual reassignment is always passed on (the cached assignment may
        # be stale right after the previous one); on plug-in only when the
        # charger system has another vehicle assigned.
        current = getattr(device, "assigned_vehicle_id", None)
        if (wanted is None or self._dry_run or charger_id in self._observed
                or (session.source != MANUAL and wanted == current)):
            return
        try:
            await device.assign_vehicle(wanted)
            _log.info("Charger %s: assigned vehicle id %s in the charger system", charger_id, wanted)
        except Exception as exc:  # noqa: BLE001
            _log.warning("Charger %s: could not assign vehicle %s: %s", charger_id, wanted, exc)

    async def _restore_soc_estimates(self, states: dict[str, DeviceState], now: datetime) -> None:
        """After a start or reload: give each plugged-in car's SoC estimate the
        energy its charger recorded since the car's last report (the estimate
        itself is not stored).  Without it a car whose own report is hours old
        would be planned as if it had not charged since."""
        from ...core.ev.vehicles import charged_kwh
        from ...storage.sqlite import HISTORY_BUCKET

        for vid, cid, since in self._fleet.estimates_to_restore():
            if since >= now:
                continue
            try:
                rows = await self._storage.query_power_soc(cid, since - HISTORY_BUCKET, now)
            except Exception as exc:  # noqa: BLE001
                _log.warning("Vehicle %s: could not read the charging history of %s: %s", vid, cid, exc)
                continue
            kwh = charged_kwh(((ts, power) for ts, power, _ in rows), since, now, HISTORY_BUCKET)
            if not kwh:
                continue
            gained = self._fleet.restore_estimate(vid, kwh)
            _log.info(
                "Vehicle %s: SoC estimate restored: %.1f kWh charged at %s since the car's "
                "report of %s (+%.1f %%)", vid, sum(kwh), cid, since.isoformat(timespec="minutes"), gained,
            )
            # The states of this poll were composed before: lay the estimate over them again.
            for device_id in (cid, vid):
                if (st := states.get(device_id)) is not None:
                    states[device_id] = self._fleet.overlay(device_id, st, states)

    async def _sync_vehicles(self, states: dict[str, DeviceState]) -> None:
        """Push vehicle SoCs to their charger systems; press a car's refresh
        button when its SoC is old while it charges."""
        mono = time.monotonic()
        for vid, est in self._fleet.estimators.items():
            soc = est.state.soc_pct
            spec = self._fleet.vehicles[vid]
            target = self._fleet.soc_push_target(vid)
            if (soc is not None and target is not None and not self._dry_run
                    and target[0] not in self._observed):
                cid, ext_id = target
                last = self._soc_pushed.get(vid)
                key = round(soc, 1)
                if last is None or (last[0], last[1]) != (key, est.state.reported_at) and \
                        mono - last[2] >= _SOC_PUSH_MIN_INTERVAL_S:
                    device = self._registry.get(cid)
                    vs = states.get(vid)
                    try:
                        await device.push_vehicle_soc(  # type: ignore[union-attr]
                            ext_id, soc, vs.extra.get("range_km") if vs else None,
                            est.state.reported_at,
                        )
                        self._soc_pushed[vid] = (key, est.state.reported_at, mono)
                    except Exception as exc:  # noqa: BLE001
                        _log.debug("Vehicle %s: SoC push to %s failed: %s", vid, cid, exc)

            refresh_min = spec.params.get("refresh_after_min")
            cid = self._fleet.sessions.charger_of(vid)
            device = self._registry.get(vid)
            charger = states.get(cid) if cid else None
            reported = est.state.reported_at
            if (
                refresh_min and charger is not None and (charger.power_w or 0) > 100
                and device is not None and getattr(device, "can_refresh", False)
                and reported is not None
                and datetime.now(UTC) - reported > timedelta(minutes=refresh_min)
                and mono - self._refresh_pressed.get(vid, -1e9) > refresh_min * 60
                and not self._dry_run and cid not in self._observed
            ):
                self._refresh_pressed[vid] = mono
                try:
                    await device.refresh()  # type: ignore[attr-defined]
                    _log.info("Vehicle %s: SoC older than %g min while charging — refresh "
                              "requested", vid, refresh_min)
                except Exception as exc:  # noqa: BLE001
                    _log.warning("Vehicle %s: refresh failed: %s", vid, exc)

    async def select_charger(self, vehicle_id: str | None, charger_id: str | None) -> None:
        """Put a car (``None`` = a guest) on *charger_id* — the last selection
        wins (see ``SessionManager.select``); ``charger_id=None`` drops the
        car's selections.  Raises ValueError."""
        changes = self._fleet.sessions.select(vehicle_id, charger_id, datetime.now(UTC))
        await self._save_selections()
        _log.info("Charger selected: %s → %s", vehicle_id or "guest", charger_id or "none")
        if changes:
            await self._on_session_changes(changes, replan=True)
        else:
            self._apply_sessions()

    async def set_guest_mode(self, charger_id: str | None, mode: str) -> None:
        """Charge the guest car at *charger_id* (None: wherever the guest is)
        ``pv_only`` or ``instant``.  Raises ValueError."""
        if charger_id is None:
            charger_id = next((c for c in self._fleet.chargers if self._fleet.sessions.guest_at(c)), None)
            if charger_id is None:
                raise ValueError("no guest car at any charger — put the guest on a charger first")
        self._fleet.sessions.set_guest_mode(charger_id, mode)
        await self._save_selections()
        self._apply_sessions()
        _log.info("Guest car at %s: %s", charger_id, mode)
        asyncio.create_task(self._run_plan())

    async def _save_selections(self) -> None:
        """Store the cars expected at the chargers' next plug-ins and the guest modes."""
        self._fleet.sessions.prune_guest_modes()
        await self._storage.save_next_vehicles(dict(self._fleet.sessions.next_vehicle))
        await self._storage.save_guest_modes(dict(self._fleet.sessions.guest_modes))

    def _charger_status(self, status: dict) -> dict:
        """``SessionManager.status`` with display names for the API."""
        out = dict(status)
        cid = status.get("charger_id")
        out["label"] = self._fleet.chargers[cid].display_name if cid in self._fleet.chargers else None
        by = status.get("by")
        if by is not None:
            out["by_label"] = (
                "Guest" if by == "guest"
                else self._fleet.vehicles[by].display_name if by in self._fleet.vehicles else by
            )
        return out

    async def _publish_ev_live_states(self) -> None:
        """Push each EV's charging state (UI mode) and commanded openWB mode
        to MQTT.  Runs every control tick; the publisher dedups."""
        if self._mqtt_publisher is None:
            return
        now = datetime.now(timezone.utc)
        plan = self._display_plan or self._control_loop.active_plan
        setpoints = self._control_loop.last_setpoints
        behaviours = self._control_loop.last_behaviours
        states: dict[str, tuple[str | None, str | None]] = {}
        for asset in self._ev_assets:
            goal = next((g for g in self._last_ev_goals if g.asset_id == asset.asset_id), None)
            charging_state = ev_current_mode(
                plan, asset.device_id, goal.phase2_start_time if goal else None, now,
                force_charge=asset.asset_id in self._ev_force_charge,
                disabled=asset.asset_id in self._disabled_chargepoints,
            )
            # No tick has computed setpoints yet (no plan) → leave mode as is.
            charging_mode = (
                charging_mode_from_behaviour(
                    behaviours.get(asset.device_id),
                    disabled=asset.asset_id in self._disabled_chargepoints,
                )
                if asset.device_id in setpoints
                else None
            )
            states[asset.asset_id] = (charging_state, charging_mode)
        await self._mqtt_publisher.publish_live_states(states)

    async def _recorded_ev_goals(
        self, sessions: list[Any], begin: datetime, end: datetime,
    ) -> dict[str, list[tuple[datetime, dict[str, Any]]]]:
        """Per charger the goals the recorded plans of ``[begin, end)`` gave
        its car while it was plugged in (``rebuild_slots``' *goals*): the
        time each plan was made and the arguments of ``set_ev_goal``, as
        live.  Plans without recorded inputs (older ones) give none."""
        from ...replay.inputs import load_inputs

        out: dict[str, list[tuple[datetime, dict[str, Any]]]] = {}
        for snap in await self._storage.list_plan_snapshots(begin, end):
            if not snap["inputs"]:
                continue
            created = as_utc(datetime.fromisoformat(snap["created_at"]))
            plugged = {s.charger_id for s in sessions if s.covers(created)}
            if not plugged:
                continue
            try:
                blob = await self._storage.load_plan_inputs(created)
                if blob is None:
                    continue
                ctx, _site = load_inputs(decompress_inputs(blob))
            except Exception as exc:  # noqa: BLE001 — an unreadable plan gives no goal
                _log.debug("Savings: no goals from the plan of %s: %s", snap["created_at"], exc)
                continue
            for cid in plugged:
                goal = next((g for g in ctx.ev_charging_goals
                             if g.device_id == cid and not g.predicted), None)
                out.setdefault(cid, []).append((created, self._ev_goal_args(goal)))
        return out

    def _session_deadline(
        self, vehicle_id: str | None, plugged: datetime, ended: datetime | None,
    ) -> datetime | None:
        """The planned time a past session was charged for: the first enabled
        target of the car's weekly plan after the plug-in — or the unplug,
        when the car left before it.  None: no plan (a guest, no day enabled)."""
        plan = self._ev_weekly_plans.get(vehicle_id or "", {})
        spec = self._fleet.vehicles.get(vehicle_id or "")
        if not plan or spec is None:
            return None
        tz = regional.site_zone()
        local = plugged.astimezone(tz)
        days = self._car_days(vehicle_id or "")
        for offset in range(8):
            day = (local + timedelta(days=offset)).date()
            found = effective_day_target(plan, {}, day, days)
            if found is None:
                continue
            hour, _, minute = found[1].partition(":")
            due = datetime(day.year, day.month, day.day, int(hour), int(minute or 0), tzinfo=tz)
            if due <= plugged:
                continue
            return ended if ended is not None and ended < due else due.astimezone(UTC)
        return None

    def _update_savings_ev_needs(
        self, ev_goals: list[EvChargingGoal], device_states: dict[str, Any]
    ) -> None:
        """Give each plugged-in car's charge plan to the uncontrolled car.

        With a deadline it charges as late as possible to reach the target; a
        PV-only plan charges from PV only; no plan (disabled chargepoint,
        force charge, no schedule) charges like the real car.
        """
        goals = {g.device_id: g for g in ev_goals}
        for cid in self._fleet.chargers:
            st = device_states.get(cid)
            if st is None or st.extra.get("plugged") is not True:
                continue
            goal = goals.get(cid)
            for tracker in self._savings_trackers():
                self._set_ev_goal(tracker, cid, goal)

    def _hand_over_real_sessions(
        self, goals: list[EvChargingGoal], device_states: dict[str, Any],
        active_assets: list[EvChargingAsset],
    ) -> list[EvChargingGoal]:
        """Give the goals of the real sessions to the savings, the control
        loop's contributors and the chargers' SoC limit; an expected session
        (a car that is away, ``predicted``) reaches none of them: they wait
        for the real plug-in.  Returns the real goals."""
        ev_goals = [g for g in goals if not g.predicted]
        self._update_savings_ev_needs(ev_goals, device_states)
        # Assets with a chargepoint that isn't currently reporting `connected`
        # get no goal at all this cycle — worth surfacing since it means the
        # car won't be charged even if a schedule exists for it.
        goal_device_ids = {g.device_id for g in ev_goals}
        for asset in active_assets:
            if not asset.device_id:
                continue  # vehicle away: not at any charger
            state = device_states.get(asset.device_id)
            connected = state is not None and state.available
            if not connected and asset.device_id not in goal_device_ids:
                _log.debug(
                    "EV %r: chargepoint %r not connected/available — no goal this cycle",
                    asset.asset_id, asset.device_id,
                )
        # Push updated goals to contributors so the control loop uses them.
        # Also propagate the target SoC to devices that write it to hardware
        # (e.g. openWB instant-charging SoC limit register).  While a force
        # charge is active its target wins.
        assets_by_device = {a.device_id: a for a in self._ev_assets}
        for contrib in self._ev_contributors:
            # Only the goal of the vehicle still at this charger (a session
            # may have changed while the plan was being solved).
            goal = next(
                (g for g in ev_goals
                 if g.device_id == contrib.device_id and g.asset_id == contrib.asset.asset_id),
                None,
            )
            contrib.update_goal(goal)
            device = self._registry.get(contrib.device_id)
            if device is not None and hasattr(device, "update_target_soc"):
                asset = assets_by_device.get(contrib.device_id)
                force = self._ev_force_charge.get(asset.asset_id) if asset else None
                device.update_target_soc(
                    force if force is not None else (goal.stop_soc_pct if goal else None)
                )
        return ev_goals

    def _expected_sessions(
        self,
        away: list[EvChargingAsset],
        device_states: dict[str, Any],
        busy_chargers: set[str],
        horizon_end: datetime,
        now: datetime | None = None,
        plan_end: datetime | None = None,
    ) -> list[EvChargingGoal]:
        """An expected session per car that is away (not plugged in) and has
        something to charge towards: for the optimizer only, so its plan is
        seen before it is plugged in.  Control, savings and the charger wait
        for the real plug-in.

        At its default (or selected) charger, when no plugged-in car uses it:

        - With learned driving habits in use: from its first likely evening
          (``core/ev/driving_habits.likely_arrival``: evening by evening, the SoC
          carried down by each day's use, an evening below the car's
          ``plug_in_threshold_pct`` skipped; the evening before a day
          override's deadline counts as likely), with the SoC expected then,
          towards the next weekly target or override after it, else the
          learned need of the next day by its usual departure.
        - Without: assumed plugged in from the next step on with its current
          SoC, towards the next weekly target or override.

        Two cars expecting the same charger: the earlier target gets it.  Why
        a car has no session is kept in ``_expected_why`` (for the API)."""
        from ...core.ev.driving_habits import likely_arrival

        now = now or datetime.now(UTC)
        plan_end = max(plan_end or horizon_end, horizon_end)
        step = timedelta(minutes=self._optimizer.step_minutes)
        why: dict[str, dict[str, Any]] = {}
        self._expected_why = why
        candidates: list[EvChargingGoal] = []
        for template in away:
            vid = template.asset_id
            learner = getattr(self, "_habits_learners", {}).get(vid)
            habits = learner.habits if learner is not None else None
            use_habits = learner is not None and habits is not None and learner.in_use
            status = self._fleet.sessions.status(vid)
            cid = status.get("charger_id")
            if status.get("state") not in ("default", "selected") or not cid \
                    or cid not in self._fleet.chargers:
                why[vid] = {"reason": "charger_taken" if status.get("state") == "taken" else "no_charger",
                            "charger_id": cid, "by": status.get("by")}
                continue
            if cid in busy_chargers:
                why[vid] = {"reason": "charger_taken", "charger_id": cid, "by": None}
                continue
            state = device_states.get(vid)
            if state is None or state.soc_pct is None:
                why[vid] = {"reason": "no_soc", "charger_id": cid}
                continue
            asset = self._fleet.with_power_curve(at_charger(
                template, self._fleet.chargers[cid],
                self._fleet.vehicles[vid].params.get("max_charge_kw")))
            skipped: tuple = ()
            # The periods it is gone (away days, journeys): no session then,
            # back at their end with its reserve (core/ev/journeys).
            car_days = self._car_days(vid, now)
            gone = [(p.leave.astimezone(UTC), p.back.astimezone(UTC))
                    for p in (car_days.away if car_days is not None else [])]
            if use_habits:
                used = self._used_today_kwh(vid, learner.tz, habits, now, state.soc_pct,
                                            template.capacity_kwh)
                walk = likely_arrival(
                    habits, now, learner.tz, state.soc_pct, template.capacity_kwh,
                    until=horizon_end, threshold=learner.plug_in_threshold, used_today_kwh=used,
                    sure_before=self._override_deadlines(asset, now, plan_end),
                    away=gone, back_soc_pct=self._reserve_soc_pct(vid),
                )
                skipped = tuple((e.at, e.soc_pct, e.probability) for e in walk.skipped)
                if walk.arrival is None:
                    why[vid] = {"reason": "unlikely", "charger_id": cid,
                                "evenings": [_evening_json(e) for e in walk.skipped]}
                    if any(lo <= horizon_end and hi >= horizon_end for lo, hi in gone):
                        why[vid] = {"reason": "away", "charger_id": cid,
                                    "back": max(hi for _lo, hi in gone).isoformat()}
                    continue
                start = max(walk.arrival.at, now + step)  # never the slot running now
                soc, probability = walk.arrival.soc_pct, walk.arrival.probability
                basis = ("return" if walk.arrival.for_return
                         else "override" if walk.arrival.for_override else "habits")
            else:
                start, soc, probability, basis = now + step, state.soc_pct, None, "assumed"
                back = next((hi for lo, hi in gone if lo <= start < hi), None)
                if back is not None:
                    if back >= horizon_end:
                        why[vid] = {"reason": "away", "charger_id": cid, "back": back.isoformat()}
                        continue
                    start, basis = back, "return"
                    soc = min(soc, self._reserve_soc_pct(vid))
            target = self._expected_target(asset, habits if use_habits else None, learner,
                                           start, plan_end)
            if target is None:
                why[vid] = {"reason": "no_target", "charger_id": cid}
                continue
            target_soc, target_by, source = target
            goal = build_goal_from_parts(
                asset_id=vid, device_id=cid, capacity_kwh=asset.capacity_kwh,
                max_charge_kw=asset.max_charge_kw, min_charge_kw=asset.min_charge_kw,
                charge_limit_soc_pct=asset.charge_limit_soc_pct, target_soc_pct=target_soc,
                target_by=target_by, charge_curve=asset.charge_curve,
                current_soc_pct=soc, connected=True, now=start,
                feasibility_margin=self._ev_feasibility_margin, power_curve=asset.power_curve,
            )
            goal = with_day_type(goal, self._car_days(vid), asset_zoneinfo(asset))
            candidates.append(dataclasses.replace(
                goal, available_from=start, predicted=True, plug_in_probability=probability,
                expected_basis=basis, expected_target_source=source, expected_skipped=skipped,
            ))
        # One car per charger: the earlier target first.
        labels = {a.asset_id: a.label for a in away}
        out: list[EvChargingGoal] = []
        claimed: dict[str, str] = {}
        for goal in sorted(candidates, key=lambda g: (g.target_by, g.asset_id)):
            if goal.device_id in claimed:
                by = claimed[goal.device_id]
                why[goal.asset_id] = {"reason": "charger_claimed", "charger_id": goal.device_id,
                                      "by": by, "by_label": labels.get(by, by)}
                continue
            claimed[goal.device_id] = goal.asset_id
            out.append(goal)
            _log.info(
                "Expected session %s at %s from %s with %.0f%% (%s, %s) → %.0f%% by %s (%s)",
                goal.asset_id, goal.device_id, goal.available_from.isoformat(timespec="minutes"),
                goal.current_soc_pct, goal.expected_basis,
                "?" if goal.plug_in_probability is None else f"{goal.plug_in_probability:.0%} likely",
                goal.target_soc_pct, goal.target_by.isoformat(timespec="minutes"),
                goal.expected_target_source,
            )
        return out

    async def _track_used_today(self, away: list[EvChargingAsset], now: datetime | None = None) -> None:
        """Bring what each car that is away and has learned habits in use has
        used today (``core/ev/driving_habits.DayUse``) up to date from its
        recorded SoC (Nornwatt's 5-minute history): the whole day from local
        midnight on the first call of a day (also after a restart), then
        only the readings since.  A bucket still filling is left for later."""
        from ...core.ev.driving_habits import DayUse

        storage = getattr(self, "_storage", None)
        if storage is None or not hasattr(storage, "query_history"):
            return
        now = now or datetime.now(UTC)
        tracked = self._ev_used_today
        learners = getattr(self, "_habits_learners", {})
        for template in away:
            vid = template.asset_id
            learner = learners.get(vid)
            if learner is None or learner.habits is None or not learner.in_use:
                continue
            local = now.astimezone(learner.tz)
            day = local.date()
            use = tracked.get(vid)
            if use is None or use.day != day:
                use = DayUse(day)
                start = datetime.combine(day, datetime.min.time(), learner.tz).astimezone(UTC)
            else:
                start = use.last or datetime.combine(day, datetime.min.time(), learner.tz).astimezone(UTC)
            try:
                rows = await storage.query_history(vid, start, now)
            except Exception as exc:  # noqa: BLE001
                _log.warning("Used today of %s: no SoC history (%s)", vid, exc)
                continue
            for row in rows:
                if row.soc_pct is not None and row.timestamp + _HISTORY_BUCKET <= now:
                    use.add(row.timestamp, row.soc_pct)
            tracked[vid] = use

    def _used_today_kwh(
        self, vid: str, tz: Any, habits: Any, now: datetime, soc_pct: float, capacity_kwh: float,
    ) -> float | None:
        """What a car that is away has used today already (kWh), not to be
        taken off its expected arrival SoC again: the drops of its recorded
        SoC since midnight with its live SoC as the latest
        (``_track_used_today``), or since it left its charger today if that
        says more.  Without either: estimated by the time of day
        (``estimated_use_today``); None: unknown, the whole day counts."""
        from ...core.ev.driving_habits import estimated_use_today

        today = now.astimezone(tz).date()
        found: list[float] = []
        use = getattr(self, "_ev_used_today", {}).get(vid)
        if use is not None and use.day == today:
            recorded = use.used_kwh(capacity_kwh, soc_pct)
            if recorded is not None:
                found.append(recorded)
        left = self._ev_left_soc.get(vid)
        if left is not None and left[1].astimezone(tz).date() == today:
            found.append(max(0.0, (left[0] - soc_pct) / 100.0 * capacity_kwh))
        if found:
            return max(found)
        return estimated_use_today(habits, now, tz)

    def _override_deadlines(
        self, asset: EvChargingAsset, now: datetime, until: datetime,
    ) -> list[datetime]:
        """The deadlines of the car's day overrides and journeys between *now*
        and *until*: the car is needed by then, whatever its habits say."""
        tz = asset_zoneinfo(asset)
        weekly = self._ev_weekly_plans.get(asset.asset_id, {})
        overrides = self._ev_day_overrides.get(asset.asset_id, {})
        days = self._car_days(asset.asset_id)
        out = []
        for day in set(overrides) | set(days.journeys if days is not None else ()):
            found = effective_day_target(weekly, overrides, day, days)
            if found is None or found[2] not in ("override", "journey"):
                continue
            by = _local_at(day, found[1], tz)
            if now < by <= until:
                out.append(by.astimezone(UTC))
        return out

    def _expected_target(
        self, asset: EvChargingAsset, habits: Any, learner: Any, start: datetime,
        until: datetime | None = None,
    ) -> tuple[float, datetime, str] | None:
        """``(target SoC, by, source)`` of an expected session starting at
        *start*: the first weekly target or day override after it, up to
        *until* (the end of the plan, at least two days on), else with
        *habits* the learned need of the next day by its usual departure."""
        from ...core.ev.driving_habits import next_departure

        tz = asset_zoneinfo(asset)
        weekly = self._ev_weekly_plans.get(asset.asset_id, {})
        overrides = self._ev_day_overrides.get(asset.asset_id, {})
        days = self._car_days(asset.asset_id)
        day = start.astimezone(tz).date()
        last = day + timedelta(days=2)
        if until is not None:
            last = max(last, until.astimezone(tz).date())
        while day <= last:
            found = effective_day_target(weekly, overrides, day, days)
            day += timedelta(days=1)
            if found is None:
                continue
            soc, hhmm, source = found
            by = _local_at(day - timedelta(days=1), hhmm, tz)
            if by > start:
                return soc, by.astimezone(UTC), source
        if habits is None:
            return None
        dep = next_departure(habits, start, learner.tz)
        if dep is None:
            return None
        need = habits.need_kwh(dep.astimezone(learner.tz).date(), learner.need_quantile)
        soc = min(asset.charge_limit_soc_pct,
                  learner.reserve_soc_pct + need / asset.capacity_kwh * 100.0)
        return soc, dep.astimezone(UTC), "learned"

    async def _apply_learned_habits(
        self, goals: list[EvChargingGoal], plan_end: datetime, horizon_prices: list[float],
    ) -> list[EvChargingGoal]:
        """Give each goal of a car that plans with its learned driving habits
        its journey up to *plan_end* (``assets/loader.build_journey``): the
        trips it is expected to make and the targets after its next one, so
        the plan follows the car over all of them.

        With it go the SoC worth charging to before the next deadline for
        what the journey holds (the charger may go that far beyond the
        target) and what a kWh of that is worth to the planned saving: what
        charging it later is expected to cost (``core/ev/driving_habits``).

        Not for a PV-only, overdue or unreachable goal: it stays as it is."""
        from ...core.ev.driving_habits import later_charging_price, quantile

        learners = getattr(self, "_habits_learners", {})
        out: list[EvChargingGoal] = []
        slots: list[dict] | None = None
        now = datetime.now(UTC)
        for goal in goals:
            learner = learners.get(goal.asset_id)
            habits = learner.habits if learner is not None else None
            if (learner is None or habits is None or not learner.in_use or not goal.connected
                    or goal.pv_only or goal.overdue or goal.infeasible
                    or goal.capacity_kwh <= 0):
                out.append(goal)
                continue
            asset = next((a for a in self._ev_assets if a.asset_id == goal.asset_id), None)
            limit = float(asset.charge_limit_soc_pct if asset is not None
                          else goal.charge_limit_soc_pct)
            # As far as the plan looks, at most the days to look ahead after
            # the day of the next target.
            last_day = goal.target_by.astimezone(learner.tz).date() + timedelta(
                days=learner.lookahead_days + 1)
            end = min(plan_end, datetime.combine(last_day, datetime.min.time(), learner.tz))
            journey = build_journey(
                self._ev_weekly_plans.get(goal.asset_id, {}),
                self._ev_day_overrides.get(goal.asset_id, {}),
                habits, learner.tz,
                start=goal.available_from or now, after=goal.target_by, end=end,
                charge_limit_soc_pct=limit, reserve_soc_pct=learner.reserve_soc_pct,
                quantile=learner.need_quantile, days=self._car_days(goal.asset_id),
            )
            if not journey.trips and not journey.targets:
                out.append(goal)
                continue
            goal = dataclasses.replace(goal, journey=journey)
            need_kwh = sum(t.use_kwh for t in journey.trips)
            from_soc = max(goal.target_soc_pct, goal.current_soc_pct)
            soc = journey_soc_pct(journey, goal.target_by, goal.capacity_kwh, limit)
            _log.info(
                "Journey %s: %d trips (%.1f kWh), %d later targets, up to %.0f%% before %s",
                goal.asset_id, len(journey.trips), need_kwh, len(journey.targets),
                max(soc, from_soc), goal.target_by.isoformat(timespec="minutes"),
            )
            if soc <= from_soc + 0.05:
                out.append(goal)
                continue
            wall = compute_wall_kwh(from_soc, soc, goal.capacity_kwh, goal.charge_curve)
            # What charging later costs: the cheapest hours of the past days
            # for a day's use; without them, the lower quarter of the plan's prices.
            if slots is None:
                try:
                    slots = await booked_slots(self, now - timedelta(days=8), now)
                except Exception as exc:  # noqa: BLE001
                    _log.debug("Learned habits: no past prices: %s", exc)
                    slots = []
            day_kwh = need_kwh / max(1, len(journey.trips))
            hours = max(day_kwh, 1.0) / max(goal.max_charge_kw, 0.1)
            value = later_charging_price(
                ((r["slot_start"], r["hours"], r["import_price"]) for r in slots), learner.tz, hours,
            )
            if value is None and horizon_prices:
                value = quantile(horizon_prices, 25)
            out.append(dataclasses.replace(
                goal, learned_extra_kwh=round(wall, 3),
                learned_value_eur_per_kwh=round(max(value or 0.0, 0.0), 4),
                learned_soc_pct=round(soc, 1), learned_need_kwh=round(need_kwh, 2),
            ))
        return out

    def _vehicle_habits(self, vehicle_id: str, goal: EvChargingGoal | None) -> dict | None:
        """The car's learned driving habits as ``/api/vehicles`` shows them."""
        learner = getattr(self, "_habits_learners", {}).get(vehicle_id)
        if learner is None:
            return None
        out = learner.summary()
        if goal is not None and goal.predicted:
            out["expected"] = _expected_json(goal)
        if goal is not None and goal.learned_extra_kwh > 0.01:
            out["ahead"] = {
                "extra_kwh": goal.learned_extra_kwh,
                "soc_pct": goal.learned_soc_pct,
                "value_eur_per_kwh": goal.learned_value_eur_per_kwh,
                "need_kwh": goal.learned_need_kwh,
            }
        if goal is not None and goal.journey is not None:
            out["journey"] = {
                "reserve_soc_pct": goal.journey.reserve_soc_pct,
                "trips": [
                    {"depart": t.depart.isoformat(), "arrive": t.arrive.isoformat(),
                     "use_kwh": t.use_kwh, "plugged": t.plugged}
                    for t in goal.journey.trips
                ],
                "targets": [
                    {"by": t.by.isoformat(), "soc_pct": t.soc_pct} for t in goal.journey.targets
                ],
            }
        return out

    @staticmethod
    def _ev_goal_args(goal: EvChargingGoal | None) -> dict[str, Any]:
        """Keyword arguments of ``SavingsTracker.set_ev_goal`` for a car's
        charge plan (None: no plan)."""
        if goal is None or not goal.connected:
            return {"remaining_kwh": None, "deadline": None}
        if goal.pv_only:
            return {"remaining_kwh": None, "deadline": None, "pv_only": True,
                    "vehicle_id": goal.asset_id}
        remaining = goal.phase1_required_kwh + goal.phase2_required_kwh
        if remaining <= 0.01:
            # At or above the target (kept to charge ahead): how far above,
            # so the uncontrolled car does not copy what is charged ahead.
            remaining = -compute_wall_kwh(goal.target_soc_pct, goal.current_soc_pct,
                                          goal.capacity_kwh, goal.charge_curve)
        return {
            "remaining_kwh": remaining, "deadline": goal.target_by, "vehicle_id": goal.asset_id,
            # What the car holds: it cannot be ahead by more.
            "held_kwh": compute_wall_kwh(0.0, goal.current_soc_pct, goal.capacity_kwh,
                                         goal.charge_curve),
            # What it can still take: the uncontrolled car cannot be ahead by more.
            "room_kwh": compute_wall_kwh(goal.current_soc_pct, 100.0, goal.capacity_kwh,
                                         goal.charge_curve),
        }

    @classmethod
    def _set_ev_goal(cls, tracker: SavingsTracker, cid: str, goal: EvChargingGoal | None) -> None:
        tracker.set_ev_goal(cid, **cls._ev_goal_args(goal))

    def _vehicle_power_curve(self, vehicle_id: str, max_charge_kw: float) -> Any:
        """A car's learned charge power curve when the plan uses it, else None
        (``VehicleFleet.power_curves``)."""
        learner = getattr(self, "_power_curve_learners", {}).get(vehicle_id)
        return learner.vehicle_curve(max_charge_kw) if learner is not None else None

    def _observe_power_curves(self, now: datetime, device_states: dict[str, Any]) -> None:
        """Feed the power curve learners (plugins/learned/power_curve): per
        battery and per car at a charger, what the control loop asked for
        (its last setpoint, in force since the previous tick), what the
        device does and its SoC.

        A device that follows the surplus or the load by itself counts as
        limited only when the meter shows what it left (export while it
        should charge more, import while it should discharge more).  Cars
        only learn while charging at a commanded power: a charger following
        the surplus by itself keeps a reserve and switches phases."""
        learners = getattr(self, "_power_curve_learners", None)
        if not learners or self._dry_run:
            return
        loop = self._control_loop
        zone_w = self._default_zone_grid_power_w(device_states)
        if zone_w is None and self._grid_meter_id:
            grid = device_states.get(self._grid_meter_id)
            zone_w = grid.power_w if grid is not None and grid.available else None

        def confirmed(behaviour: Any, setpoint: float) -> bool:
            if behaviour in (Behaviour.CHARGE, Behaviour.DISCHARGE):
                return True
            if zone_w is None:
                return False
            return zone_w < -100.0 if setpoint > 0 else zone_w > 100.0

        for sc in self._storage_constraints:
            did = sc.device_id
            learner = learners.get(did)
            state = device_states.get(did)
            if learner is None or did in self._observed:
                continue
            if state is None or not state.available:
                learner.observe(now, None, None, None)
                continue
            setpoint = loop.last_setpoints.get(did)
            behaviour = loop.last_behaviours.get(did)
            learner.observe(
                now, setpoint, state.power_w, state.soc_pct,
                confirmed=setpoint is not None and confirmed(behaviour, setpoint),
            )
        for cid in self._fleet.chargers:
            session = self._fleet.sessions.sessions.get(cid)
            vid = session.vehicle_id if session is not None else None
            learner = learners.get(vid) if vid is not None else None
            if learner is None:
                continue
            state = device_states.get(cid)
            behaviour = loop.last_behaviours.get(cid)
            if (cid in self._observed or state is None or not state.available
                    or behaviour is not Behaviour.CHARGE):
                learner.observe(now, None, None, None)
                continue
            setpoint = loop.last_setpoints.get(cid)
            learner.observe(
                now, setpoint, state.power_w,
                self._fleet.estimators[vid].state.soc_pct,
                full_request=self._full_car_request(cid, vid, setpoint, learner),
            )

    def _full_car_request(
        self, charger_id: str, vehicle_id: str, setpoint_w: float | None, learner: Any,
    ) -> bool:
        """True when *charger_id* was sent the most *vehicle_id* may take
        there (the lower of the charger's and the car's limit) and the
        charger is not the bottleneck (its limit reaches the car's
        reference).  Then a car that takes a little less is limited
        (core/learning/power_curve); at a charger with a lower limit the car follows
        the charger, which says nothing about the car."""
        from ...assets.loader import charger_limits
        from ...core.learning.power_curve import CHARGE

        charger = self._fleet.chargers.get(charger_id)
        if setpoint_w is None or charger is None:
            return False
        charger_kw = charger_limits(charger)[1]
        reference_kw = learner.rated.get(CHARGE) or 0.0
        if reference_kw <= 0 or charger_kw < reference_kw - 1e-6:
            return False
        car_kw = self._fleet.vehicles[vehicle_id].params.get("max_charge_kw")
        full_kw = min(charger_kw, float(car_kw)) if car_kw else charger_kw
        return setpoint_w >= full_kw * 1000.0 - 1.0
