"""The planning loop: optimizer inputs, the plan run, the forecast archive.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from ...assets.loader import resolve_active_goals
from ...core.config_schema import setting
from ...core.device_model import DeviceCategory
from ...core.forecast_archive import forecast_hours, origin_day
from ...core.models import (
    EnergyPlan,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
)
from ...core.money_scale import money_scale
from ...core.optimizer import OptimizationContext
from ...core.plan_schedule import aligned_plan_period, next_plan_run
from ...core.regional import site_zone
from ...core.savings import day_ahead_window_end
from ...core.tariff import direction_of, feed_in_price_now
from ...core.tariff_resolution import IMPORT
from ...replay.inputs import PlanRecorder
from ...replay.inputs import compress as compress_inputs
from ..plan_inputs import (
    _REFILL_WINDOW,
    _battery_refill_kwh,
    _collect_forecasts,
    _estimated_price_caution,
    _extend_forecast_points_with_daily_repeat,
    _infer_effective_horizon,
    _infer_outlook,
)

_log = logging.getLogger(__name__)


class PlanningMixin:
    """The planning loop: optimizer inputs, the plan run, the forecast archive."""

    # ------------------------------------------------------------------
    # Planning loop
    # ------------------------------------------------------------------

    async def _planning_loop(self) -> None:
        """Run the MILP optimizer periodically and publish the resulting plan.

        After an immediate first run, runs are aligned to the slot grid
        (``plan_lead_s`` before a boundary) instead of sleeping a fixed
        interval, so the optimizer's runtime never accumulates into drift.
        Event-triggered replans run outside this schedule and don't move it.
        """
        await self._first_poll_done.wait()  # ensure registry has live SoC before first run
        period = aligned_plan_period(self._plan_interval_s, self._optimizer.step_minutes)
        if period.total_seconds() != self._plan_interval_s:
            _log.warning(
                "plan_interval_s=%g is not aligned with %d-min slots — planning every %d s instead",
                self._plan_interval_s, self._optimizer.step_minutes, period.total_seconds(),
            )
        # The lead must leave the run inside the period it belongs to.
        lead = timedelta(seconds=min(max(0.0, self._plan_lead_s), period.total_seconds() / 2))
        scheduled: datetime | None = None
        while True:
            try:
                await self._run_plan()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                _log.warning("Planning run failed, will retry: %s", exc)
            now = datetime.now(timezone.utc)
            scheduled = next_plan_run(now, period, lead, after=scheduled)
            _log.debug("Next planning run at %s", scheduled.isoformat())
            await asyncio.sleep((scheduled - now).total_seconds())

    async def _battery_refill(
        self, effective_horizon: timedelta, batteries: list[StorageConstraints]
    ) -> dict[str, float]:
        """PV surplus each battery can take in during the 24 h after the
        plan (see ``_battery_refill_kwh``); empty when unknown."""
        start = datetime.now(UTC) + effective_horizon
        span = max(effective_horizon, self._forecast_span) + _REFILL_WINDOW + timedelta(hours=1)
        providers = [
            p for p in self._forecast_providers
            if getattr(p, "quantity", None) in (ForecastQuantity.PV_GENERATION, ForecastQuantity.CONSUMPTION)
        ]
        try:
            ahead = await _collect_forecasts(providers, span)
            refill = _battery_refill_kwh(
                ahead.get(ForecastQuantity.PV_GENERATION, []),
                ahead.get(ForecastQuantity.CONSUMPTION, []),
                start, batteries,
            )
        except Exception as exc:  # noqa: BLE001 — never break planning
            _log.warning("PV refill after the horizon unavailable: %s", exc)
            return {}
        self._last_battery_refill = refill
        if refill:
            _log.debug("PV refill in the 24 h after the plan: %s kWh", refill)
        return refill

    async def _run_plan(self) -> None:
        """Assemble context, optimize, publish plan, refresh price cache."""
        if self._reloading:
            return  # the new runtime plans as soon as it is up
        self._plan_active_count += 1
        try:
            await self._run_plan_inner()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._alerts.plan_failed(exc)
            raise
        finally:
            self._plan_active_count -= 1

    async def _run_plan_inner(self) -> None:
        # Refresh cached PV opportunity price
        self._pv_opportunity_price = await feed_in_price_now(
            self._tariffs, self._cfg.feed_in_tariff_id)

        device_states = {
            did: state
            for device in self._registry.all()
            if (state := self._registry.latest_state(device.device_id)) is not None
            for did in (device.device_id,)
        }

        # For storage devices whose cached SoC is unavailable (e.g. ioBroker not
        # ready on startup), poll the device directly to get a fresh reading.
        # This ensures the plan always starts from the same SoC shown in the
        # live view. Falls back to ledger stored energy if the poll also fails.
        for sc in self._storage_constraints:
            state = device_states.get(sc.device_id)
            if state is not None and state.soc_pct is None:
                device = self._registry.get(sc.device_id)
                if device is not None:
                    try:
                        fresh = await device.get_state()
                        if fresh.soc_pct is not None:
                            device_states[sc.device_id] = fresh
                            self._registry.update_state(fresh)
                            _log.debug(
                                "_run_plan: fresh SoC poll for %r → %.1f%%",
                                sc.device_id, fresh.soc_pct,
                            )
                            continue
                    except Exception as exc:  # noqa: BLE001
                        _log.warning(
                            "_run_plan: fresh poll for %r failed: %s", sc.device_id, exc
                        )
                # Poll also returned None — fall back to ledger stored energy
                if sc.capacity_kwh > 0:
                    stored_kwh = self._ledger.stored_energy(sc.device_id)
                    if stored_kwh is not None:
                        derived_soc = min(100.0, max(0.0, stored_kwh / sc.capacity_kwh * 100.0))
                        device_states[sc.device_id] = state.model_copy(update={"soc_pct": derived_soc})
                        _log.debug(
                            "_run_plan: soc_pct missing for %r — using ledger %.2f kWh → %.1f%%",
                            sc.device_id, stored_kwh, derived_soc,
                        )

        # Prices and forecasts are asked for the horizon and the outlook after
        # it; the horizon itself is still capped at ``horizon_hours`` below.
        forecasts = await _collect_forecasts(self._forecast_providers, self._forecast_span)

        # Price the plan per metering zone: the default tariff's price is what
        # every flexible device pays, and consumers on another tariff (e.g. a
        # heat pump) are handed to the optimizer as separately billed loads.
        (
            primary_prices,
            price_estimated_by_ts,
            secondary_loads,
        ) = await self._build_tariff_zone_inputs(self._forecast_span)
        if primary_prices:
            forecasts[ForecastQuantity.PRICE] = primary_prices
        self._last_price_estimated_by_ts = price_estimated_by_ts
        # How the plan's estimated prices were made and their range, per
        # tariff, over plan and outlook (the timeline shows them; estimating
        # again for a shorter horizon later must not cut them).
        self._plan_price_estimates = (
            dict(getattr(self, "_price_estimate_source", {})),
            {k: dict(v) for k, v in getattr(self, "_price_estimate_band", {}).items()},
        )
        # Only a spot price forecast says something about the days after the
        # plan; a repeated day or the last week's mean does not (no outlook).
        primary_key = self._cfg.default_tariff_id or ""
        price_reaches_ahead = bool(primary_prices) and getattr(
            self, "_price_estimate_source", {}).get(primary_key) == "spot_forecast"
        # The range of the estimated prices, over horizon and outlook: the
        # plan counts a battery's grid trade at its edges.
        band = sorted(getattr(self, "_price_estimate_band", {}).get(primary_key, {}).items())
        price_low = [ForecastPoint(timestamp=ts, value=low) for ts, (low, _high) in band]
        price_high = [ForecastPoint(timestamp=ts, value=high) for ts, (_low, high) in band]

        # UI chart series: keep a dedicated variable-only import price curve
        # (e.g. Tibber spot) so the chart is not blended with flat tariffs.
        (
            self._last_variable_price_pts,
            self._last_variable_price_estimated_by_ts,
        ) = await self._build_ui_variable_price_forecast()

        # Fallback: inject a single tariff curve if we still have no PRICE data.
        # The MILP fetches prices from tariffs internally, but the cached forecasts
        # dict is used by /api/forecast for the UI — it needs prices too.
        if not forecasts.get(ForecastQuantity.PRICE):
            for fallback_id, tariff in self._tariffs.items():
                if direction_of(tariff) != IMPORT:
                    continue
                try:
                    sched = await tariff.price_schedule(self._horizon)
                    if sched and any(tp.price_eur_per_kwh > 0.001 for tp in sched):
                        ext, est_ts = await self._extend_tariff_schedule(sched, fallback_id)
                        forecasts[ForecastQuantity.PRICE] = [
                            ForecastPoint(timestamp=tp.timestamp, value=tp.price_eur_per_kwh)
                            for tp in ext
                        ]
                        self._last_price_estimated_by_ts = {
                            tp.timestamp: (tp.timestamp in est_ts) for tp in ext
                        }
                        break
                except Exception:  # noqa: BLE001
                    pass

        # Extend PV generation forecast with capped daily-repeat extrapolation.
        pv_points = forecasts.get(ForecastQuantity.PV_GENERATION, [])
        self._alerts.forecasts_seen(
            estimated_prices=self._last_price_estimated_by_ts, pv_points=len(pv_points),
            horizon=self._horizon,
        )
        pv_ext, pv_est_ts = _extend_forecast_points_with_daily_repeat(pv_points, self._forecast_span)
        if pv_ext:
            forecasts[ForecastQuantity.PV_GENERATION] = pv_ext
        self._last_pv_estimated_by_ts = {
            p.timestamp: (p.timestamp in pv_est_ts) for p in pv_ext
        }

        self._last_forecast_pts = forecasts  # cache for /api/forecast

        # Cap the effective horizon at the latest data point actually available.
        # Without this, price arrays are padded with repeated last-known values
        # (nearest-neighbour artefact), which would plan on prices nobody published.
        effective_horizon = _infer_effective_horizon(
            forecasts, self._optimizer.step_minutes, self._horizon
        )
        outlook = (
            _infer_outlook(forecasts, effective_horizon, self._outlook)
            if price_reaches_ahead and self._outlook > timedelta(0) else timedelta(0)
        )
        if outlook < timedelta(minutes=self._optimizer.outlook_step_minutes):
            outlook = timedelta(0)
        self._plan_has_outlook = outlook > timedelta(0)
        self._alerts.price_outlook_seen(
            estimate_source=(getattr(self, "_price_estimate_source", {}).get(primary_key)
                             if primary_prices else None),
            has_outlook=self._plan_has_outlook,
        )

        # Compute active EV goals from current SoC + weekly plan/overrides.
        # Disabled chargepoints are excluded from planning and control;
        # force-charging ones are excluded from planning (control bypasses
        # the plan while forced, and the next re-solve sees the raised SoC).
        await self._purge_expired_ev_overrides()
        excluded_disabled = [a for a in self._ev_assets if a.asset_id in self._disabled_chargepoints]
        excluded_force = [a for a in self._ev_assets if a.asset_id in self._ev_force_charge]
        active_assets = [
            a for a in self._ev_assets
            if a.asset_id not in self._disabled_chargepoints
            and a.asset_id not in self._ev_force_charge
        ]
        if excluded_disabled or excluded_force:
            _log.debug(
                "EV planning exclusions: disabled=%s force_charge=%s",
                [a.asset_id for a in excluded_disabled],
                [a.asset_id for a in excluded_force],
            )
        habits = getattr(self, "_habits_learners", {})
        for learner in habits.values():
            learner.schedule_refit()
        ev_goals = resolve_active_goals(
            active_assets, device_states, self._ev_weekly_plans, self._ev_day_overrides,
            overdue_dismissed=self._ev_overdue_dismissed,
            plugged_since=self._ev_plugged_since,
            feasibility_margin=self._ev_feasibility_margin,
            keep_met={vid for vid, lr in habits.items() if lr.in_use},
            car_days=self._all_car_days(),
        )
        horizon_end = datetime.now(UTC) + effective_horizon
        # Cars that are away (not plugged in) with something to charge
        # towards: an expected session, for the optimizer only.
        away = [a for a in active_assets if not a.device_id]
        await self._track_used_today(away)
        ev_goals += self._expected_sessions(
            away, device_states,
            {g.device_id for g in ev_goals}, horizon_end, plan_end=horizon_end + outlook,
        )
        ev_goals = await self._apply_learned_habits(
            ev_goals, horizon_end + outlook,
            [p.value for p in forecasts.get(ForecastQuantity.PRICE) or []],
        )
        self._last_ev_goals = ev_goals
        planned_goals = ev_goals
        ev_goals = self._hand_over_real_sessions(ev_goals, device_states, active_assets)
        if ev_goals:
            _log.info(
                "EV goals: %s",
                [
                    {
                        "asset": g.asset_id,
                        "soc": f"{g.current_soc_pct:.0f}%→{g.target_soc_pct:.0f}%",
                        "target_by": g.target_by.strftime("%Y-%m-%dT%H:%M"),
                        "phase1_kwh": round(g.phase1_required_kwh, 1),
                        "phase2_kwh": round(g.phase2_required_kwh, 1),
                        "pv_only": g.pv_only,
                        "infeasible": g.infeasible,
                        "overdue": g.overdue,
                    }
                    for g in ev_goals
                ],
            )

        self._refresh_on_power()
        self._schedule_unbound_check()
        thermal_models, ambient_forecasts = await self._thermal_inputs(effective_horizon + outlook)
        storage_constraints = self._planning_storage_constraints(refit=True)
        self._schedule_history_imports()
        for tracker in self._savings_trackers():
            tracker.set_batteries(storage_constraints)
        if self._projection is not None:
            self._projection.set_batteries(storage_constraints)
        battery_refill = await self._battery_refill(effective_horizon + outlook, storage_constraints)
        await self._apply_pending_ledger_basis()
        context = OptimizationContext(
            device_states=device_states,
            storage_constraints=storage_constraints,
            threshold_constraints=self._threshold_constraints,
            thermal_models=thermal_models,
            ambient_forecasts=ambient_forecasts,
            threshold_state_since={
                c.device_id: since
                for c in self._threshold_contributors
                if (since := c.state_since()) is not None
            },
            tariffs=self._tariffs,
            feed_in_tariff_id=self._cfg.feed_in_tariff_id,
            forecasts=forecasts,
            horizon=effective_horizon,
            outlook=outlook,
            price_low=price_low,
            price_high=price_high,
            price_estimated=dict(self._last_price_estimated_by_ts),
            battery_cost_basis=self._ledger.all_cost_bases(),
            battery_refill_kwh=battery_refill,
            ev_charging_goals=planned_goals,
            secondary_loads=secondary_loads,
            max_import_kw=self._topology.max_import_kw if self._topology else None,
            power_charges=self._power_charge_context(),
            producer_device_ids={
                d.device_id for d in self._registry.by_category(DeviceCategory.PV)
            },
            now=datetime.now(UTC),
        )
        # The tariffs of this solve record what they answer, so the plan's
        # inputs can be stored with it and the plan made again (#68).
        recorder = PlanRecorder(context)

        # Two-stage solve: when no plan is active yet (first run after
        # startup), compute a coarse fast-pass plan immediately so the UI
        # has data, then refine with the configured-precision solve below.
        # The fast plan is DISPLAY-ONLY (never published to the control loop):
        # its coarse decisions can contradict the refined plan seconds later,
        # and actuating hardware on it caused e.g. a spurious cooler start
        # that the compressor min-runtime then locked in for 30 minutes.
        active = self._control_loop.active_plan
        if active is None or not active.intents:
            try:
                fast_plan = await self._fast_optimizer.optimize(context)
                if fast_plan.intents:
                    _log.info(
                        "Fast first-pass plan: %d intents (display-only) — "
                        "refining at full precision…",
                        len(fast_plan.intents),
                    )
                    self._display_plan = fast_plan
                    self._plan_seq += 1  # notify SSE clients
            except Exception as exc:  # noqa: BLE001
                _log.warning("Fast first-pass optimizer failed: %s", exc)

        try:
            plan = await self._optimizer.optimize(recorder.context)
        except Exception as exc:  # noqa: BLE001
            _log.error("Optimizer failed: %s", exc)
            self._alerts.plan_failed(exc)
            return
        solve = plan.solve
        self._alerts.plan_made(
            hit_time_limit=solve is not None and solve.hit_time_limit,
            gap_eur=solve.gap_eur if solve is not None else None,
            gap=solve.gap if solve is not None else None,
            dropped_car_goals=plan.solve.dropped_car_goals if plan.solve is not None else (),
            money_scale=money_scale(f.import_price for f in plan.flows),
        )

        _log.info("New plan: %d intents  horizon=%s  (cap=%s)  outlook=%s (%d steps)",
                  len(plan.intents), effective_horizon, self._horizon, outlook, len(plan.outlook))
        self._take_plan(plan)

        day_ahead = self._is_day_ahead_plan(plan)
        try:
            await self._storage.save_plan_snapshot(
                plan, day_ahead=day_ahead, inputs=self._recorded_inputs(recorder))
        except Exception as exc:  # noqa: BLE001 — reporting must never block planning
            _log.warning("Could not save plan snapshot: %s", exc)
        if day_ahead:
            try:
                await self._archive_forecast(plan, price_band=self._plan_price_band())
            except Exception as exc:  # noqa: BLE001 — reporting must never block planning
                _log.warning("Could not archive the forecast: %s", exc)
        try:
            await self._update_planned_saving(plan, device_states, day_ahead)
        except Exception as exc:  # noqa: BLE001 — reporting must never block planning
            _log.warning("Could not compute the planned saving: %s", exc)

        if self._mqtt_publisher is not None:
            # override_active per asset = the staged deadline's local date has
            # a dated override (see _mqtt_enable_override).
            mqtt_overrides = {
                a.asset_id: staged
                for a in self._ev_assets
                if (staged := self._staged_overrides.get(a.asset_id)) is not None
                and self._mqtt_override_active(a.asset_id)
            }
            await self._mqtt_publisher.publish_states(
                ev_goals, device_states, mqtt_overrides, self._staged_overrides
            )
            try:
                await self._publish_price_curve()
            except Exception as exc:  # noqa: BLE001 — a dashboard must never block planning
                _log.warning("Could not publish price curve: %s", exc)

    # ------------------------------------------------------------------
    # Control loop
    # ------------------------------------------------------------------

    def _take_plan(self, plan: EnergyPlan) -> None:
        """A new plan: the control loop follows it from its next tick, the UI shows it."""
        self._control_loop.update_plan(plan)
        self._display_plan = plan
        self._plan_seq += 1

    def _recorded_inputs(self, recorder: PlanRecorder) -> bytes | None:
        """The optimizer inputs of the plan just made, compressed, with what
        a replay needs besides them (``replay/inputs.py``)."""
        try:
            opt = self._cfg.optimizer or {}
            return compress_inputs(recorder.dump(site={
                "grid_meter_id": self._grid_meter_id,
                "step_minutes": int(setting("optimizer", opt, "step_minutes")),
                "precision": float(setting("optimizer", opt, "precision")),
                "outlook_step_minutes": int(setting("optimizer", opt, "outlook_step_minutes")),
                "estimated_price_caution": _estimated_price_caution(opt),
                "pv_opportunity_price": self._pv_opportunity_price,
            }))
        except Exception as exc:  # noqa: BLE001 — a plan without inputs beats none
            _log.warning("Could not record the plan's inputs: %s", exc)
            return None

    def _planning_storage_constraints(self, refit: bool = False) -> list[StorageConstraints]:
        """Storage constraints the plan runs on: the configured ones, with the
        learned efficiency for batteries set to ``efficiency: learned`` once
        their estimate is confident.  The savings accounting runs on the
        same values (see plugins/learned/efficiency), and on what each
        battery leaves at the meter while regulating
        (plugins/learned/regulation; the plan does not use that)."""
        out = []
        for sc in self._storage_constraints:
            regulation = getattr(self, "_regulation_learners", {}).get(sc.device_id)
            if regulation is not None:
                sc = regulation.apply(sc)
            curve = getattr(self, "_power_curve_learners", {}).get(sc.device_id)
            if curve is not None:
                sc = curve.apply(sc)
            learner = self._efficiency_learners.get(sc.device_id)
            if learner is None:
                out.append(sc)
                continue
            if refit:
                learner.schedule_refit()
            out.append(learner.apply(sc))
        return out

    async def _thermal_inputs(self, horizon: timedelta) -> tuple[dict, dict]:
        """Current thermal model and ambient forecast per threshold device.

        Refits run in the background when due, so planning never waits for
        Home Assistant's history; the next plan picks up the new model.
        """
        models: dict[str, Any] = {}
        ambients: dict[str, Any] = {}
        for device_id, learner in self._thermal_learners.items():
            learner.schedule_refit()
            models[device_id] = learner.model()
            try:
                ambients[device_id] = await learner.ambient_forecast(horizon)
            except Exception as exc:  # noqa: BLE001 — planning must not fail on it
                _log.debug("thermal:%s: ambient forecast failed: %s", device_id, exc)
            # The savings' uncontrolled thermostat runs on the same model.
            points = ambients.get(device_id) or []
            for tracker in self._savings_trackers():
                tracker.set_thermal_model(
                    device_id, models[device_id], points[0].value if points else None
                )
        return models, ambients

    async def _archive_forecast(
        self, plan: EnergyPlan, replace: bool = True,
        price_band: dict[datetime, tuple[float, float]] | None = None,
    ) -> None:
        """Keep what a day-ahead plan expected of the price, the sun and the
        consumption Nornwatt does not control (``core/forecast_archive``),
        with the range of the prices the learned price forecast estimated
        (*price_band*; plan snapshots do not keep it)."""
        origin = origin_day(plan.created_at)
        threshold_ids = {tc.device_id for tc in self._threshold_constraints}
        await self._storage.save_forecast_archive(
            origin, forecast_hours(plan, origin, threshold_ids, price_band), replace=replace)

    def _plan_price_band(self) -> dict[datetime, tuple[float, float]] | None:
        """The range of the default tariff's estimated prices the active plan
        was made with, when the learned price forecast estimated them."""
        sources, bands = getattr(self, "_plan_price_estimates", None) or ({}, {})
        key = self._cfg.default_tariff_id or ""
        return bands.get(key) if sources.get(key) == "spot_forecast" else None

    async def _backfill_forecast_archive(self) -> int:
        """Archive the day-ahead plans still among the plan snapshots whose
        day is not archived yet (after an update, the days before it)."""
        now = datetime.now(UTC)
        snapshots = [s for s in await self._storage.list_plan_snapshots(now - timedelta(days=30), now)
                     if s["day_ahead"]]
        if not snapshots:
            return 0
        made = [datetime.fromisoformat(s["created_at"]) for s in snapshots]
        have = await self._storage.forecast_archive_origins(
            origin_day(made[0]), origin_day(made[-1]))
        done = 0
        for created_at in made:
            if origin_day(created_at) in have:
                continue
            plan = await self._storage.load_plan_snapshot(created_at, day_ahead_only=True)
            if plan is None:
                continue
            await self._archive_forecast(plan, replace=False)
            have.add(origin_day(created_at))
            done += 1
        return done

    def _is_day_ahead_plan(self, plan: EnergyPlan) -> bool:
        """True for the first plan made shortly before local midnight — the
        plan the coming day starts with (flagged in the plan snapshots)."""
        now = datetime.now(timezone.utc)
        lead = aligned_plan_period(self._plan_interval_s, plan.step_minutes) + timedelta(
            minutes=plan.step_minutes
        )
        coming = (day_ahead_window_end(now, lead) - timedelta(hours=12)).astimezone(site_zone()).date()
        if coming <= now.astimezone(site_zone()).date() or coming == self._day_ahead_flagged:
            return False
        self._day_ahead_flagged = coming
        return True
