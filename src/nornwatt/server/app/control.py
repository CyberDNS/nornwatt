"""The control tick: live situation, setpoints, power charges, grid limit, execution log.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from ...core import money
from ...core.composition import threshold_constraints
from ...core.config import AppConfig
from ...core.control import LiveSituation
from ...core.control.grid_limit import GridLimit
from ...core.execution_log import DeviceTick
from ...core.models import DeviceState, StorageConstraints
from ...core.power_charge import (
    PowerChargeContext,
    PowerChargeMeter,
    PowerCharges,
    interval_start,
    month_key,
    parse_power_charges,
    peak_from_history,
)
from ...core.regional import site_zone
from ...core.tariff_resolution import IMPORT, tariff_ids

_log = logging.getLogger(__name__)


class ControlMixin:
    """The control tick: live situation, setpoints, power charges, grid limit, execution log."""

    async def _control_task(self) -> None:
        """Send setpoints on every control tick based on the active plan."""
        await self._first_poll_done.wait()  # ensure registry and plan are ready
        # Whatever a previous run left behind (a crash during a forced charge
        # or a self-test) ends here; the first control tick commands the
        # devices again.
        await self.self_tests.recover()
        await self._release_devices(keep=self._take_restart_hold())

        last = time.monotonic()
        while True:
            now_mono = time.monotonic()
            dt_hours = (now_mono - last) / 3600.0
            last = now_mono

            try:
                await self._do_control_tick(dt_hours)
                self._failsafe.tick_done()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                # A transient failure (e.g. ioBroker restarting during a
                # container update) must not kill the task: asyncio.gather in
                # run_forever would propagate it and terminate the process.
                _log.warning("Control tick failed, will retry: %s", exc)
            try:
                await self._publish_ev_live_states()
                if self._mqtt_publisher is not None:
                    await self._mqtt_publisher.publish_readings({
                        device.device_id: state
                        for device in self._registry.all()
                        if (state := self._registry.latest_state(device.device_id)) is not None
                    })
                    await self._mqtt_publisher.publish_current_price()
            except Exception as exc:  # noqa: BLE001 — reporting must never block control
                _log.warning("Could not publish EV live states: %s", exc)
            await asyncio.sleep(self._control_interval_s)

    # ------------------------------------------------------------------
    # Power-dependent charges (core/power_charge.py)
    # ------------------------------------------------------------------

    def _parse_power_charges(self, cfg: AppConfig) -> PowerCharges:
        """Power charges of the site's purchase tariff (the default meter's)."""
        tariff_id = cfg.default_tariff_id or next(iter(tariff_ids(cfg.tariffs, IMPORT)), None)
        raw = (cfg.tariffs or {}).get(tariff_id) or {} if tariff_id else {}
        charges, errors = parse_power_charges(raw.get("power_charges"))
        for err in errors:
            _log.warning("Tariff %r: %s — ignored", tariff_id, err)
        if charges:
            _log.info(
                "Power charges on tariff %r: %s", tariff_id,
                ", ".join(
                    [f"{t.excess_eur_per_kwh:.3f} {money.sign()}/kWh above {t.threshold_kw:g} kW"
                     for t in charges.thresholds]
                    + [f"{p.eur_per_kw_month:.2f} {money.sign()}/kW of the month's peak (min. "
                       f"{p.minimum_kw:g} kW)" for p in charges.peaks]
                ),
            )
        return charges

    async def _init_power_meter(self) -> None:
        """Restore the power-charge meter; without a stored peak for this
        month, take it from the grid meter's 5-minute history."""
        self._power_meter = PowerChargeMeter()
        self._power_meter_ts = None
        if not self._power_charges:
            return
        now = datetime.now(UTC)
        try:
            saved = await self._storage.load_power_charge_state()
            if saved:
                self._power_meter = PowerChargeMeter.from_dict(saved)
            if self._power_meter.month != month_key(now) and self._grid_meter_id:
                local = now.astimezone(site_zone())
                month_start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                rows = await self._storage.query_history(self._grid_meter_id, month_start, now)
                peak, at = peak_from_history([(r.timestamp, r.pos_w) for r in rows], now)
                self._power_meter.seed_peak(month_key(now), peak, at)
                _log.info("Power charges: month peak %.2f kW from the history", peak)
        except Exception as exc:  # noqa: BLE001 — must not block the start
            _log.warning("Could not restore the power-charge meter: %s", exc)
        _log.info(
            "Power charges: this month's peak %.2f kW",
            self._power_meter.month_peak_kw(now),
        )

    async def _save_power_meter(self) -> None:
        if not self._power_charges:
            return
        try:
            await self._storage.save_power_charge_state(self._power_meter.to_dict())
        except Exception as exc:  # noqa: BLE001
            _log.warning("Could not save the power-charge meter: %s", exc)

    async def _track_power_charges(self, now: datetime, device_states: dict[str, Any]) -> None:
        """Book the grid import of this tick into the running 15-minute
        interval and give the control loop the import the charges allow."""
        if not self._power_charges:
            return
        state = device_states.get(self._grid_meter_id) if self._grid_meter_id else None
        previous, self._power_meter_ts = self._power_meter_ts, now
        if state is None or state.power_w is None:
            self._power_meter_ts = None
            closed = self._power_meter.close_open(now)
        elif previous is None or not 0 < (now - previous).total_seconds() <= 120:
            closed = self._power_meter.close_open(now)
        else:
            closed = self._power_meter.add(previous, now, max(0.0, state.power_w) / 1000.0)
        for iv in closed:
            if iv.new_peak_kw > iv.old_peak_kw + 1e-6:
                _log.info(
                    "Power charges: new month peak %.2f kW (was %.2f kW) at %s",
                    iv.new_peak_kw, iv.old_peak_kw, iv.start.astimezone(site_zone()).strftime("%d.%m. %H:%M"),
                )
        if closed:
            await self._save_power_meter()
        self._control_loop.set_power_charge_limit(
            self._power_meter.allowed_import_w(
                self._power_charges, now, planned_kw=self._planned_import_kw(now),
            )
        )

    def _planned_import_kw(self, now: datetime) -> float | None:
        """Site import the active plan has for the slot *now* is in."""
        plan = self._control_loop.active_plan
        if plan is None:
            return None
        step = timedelta(minutes=plan.step_minutes)
        for flow in plan.flows:
            if flow.timestep <= now < flow.timestep + step:
                return flow.grid_import_kw
        return None

    def _power_charge_context(self) -> PowerChargeContext | None:
        if not self._power_charges:
            return None
        now = datetime.now(UTC)
        return PowerChargeContext(
            charges=self._power_charges,
            month_peak_kw=self._power_meter.month_peak_kw(now),
            interval_start=interval_start(now),
            interval_import_kwh=self._power_meter.interval_import_kwh(now),
        )

    def power_charge_status(self) -> dict[str, Any] | None:
        """For the API: the running interval vs. the threshold / month peak."""
        if not self._power_charges:
            return None
        now = datetime.now(UTC)
        out = self._power_meter.status(self._power_charges, now)
        out["allowed_import_w"] = self._power_meter.allowed_import_w(
            self._power_charges, now, planned_kw=self._planned_import_kw(now),
        )
        out["planned_import_kw"] = self._planned_import_kw(now)
        out["curtailed"] = self._control_loop.power_charge_curtailed
        return out

    def _grid_limit(self) -> GridLimit | None:
        """Grid connection limit from ``max_import_kw`` on the topology root."""
        root = self._topology
        if root is None or root.max_import_kw is None:
            return None
        limit = GridLimit(
            max_import_w=root.max_import_kw * 1000.0,
            curtail_order=tuple(root.curtail_order),
            hysteresis_w=(
                root.limit_hysteresis_kw * 1000.0
                if root.limit_hysteresis_kw is not None else None
            ),
        )
        _log.info(
            "Grid connection limit %.1f kW (release below %.1f kW), curtail order: %s",
            root.max_import_kw, limit.release_w / 1000.0,
            ", ".join(root.curtail_order) or "storage, then EVs",
        )
        return limit

    async def _do_control_tick(self, dt_hours: float) -> None:
        """Build ``LiveSituation`` and call ``ControlLoop.tick()``."""
        now = datetime.now(timezone.utc)

        # Grid power from topology root meter (positive=import, negative=export)
        grid_power_w = 0.0
        if self._grid_meter_id:
            state = self._registry.latest_state(self._grid_meter_id)
            if state is not None and state.power_w is not None:
                grid_power_w = state.power_w

        # PV production (positive = generating)
        pv_power_w = 0.0
        if self._pv_device_id:
            pv_state = self._registry.latest_state(self._pv_device_id)
            if pv_state is not None and pv_state.power_w is not None:
                pv_power_w = abs(pv_state.power_w)

        # Current import price from default tariff
        current_price = 0.0
        if self._default_tariff is not None:
            try:
                current_price = await self._default_tariff.price_at(now)
            except Exception as exc:  # noqa: BLE001
                _log.debug("Could not read current price: %s", exc)

        device_states = {
            device.device_id: state
            for device in self._registry.all()
            if (state := self._registry.latest_state(device.device_id)) is not None
        }

        await self._check_force_charge_reset(device_states)

        await self._track_power_charges(now, device_states)

        tariff_prices = await self._fetch_tariff_prices(now)

        live = LiveSituation(
            timestamp=now,
            grid_power_w=grid_power_w,
            dt_hours=dt_hours,
            device_states=device_states,
            current_price_eur_per_kwh=current_price,
            pv_opportunity_price_eur_per_kwh=self._pv_opportunity_price,
            pv_power_w=pv_power_w,
            storage_cost_bases=self._ledger.all_cost_bases(),
            default_zone_grid_power_w=self._default_zone_grid_power_w(device_states),
            secondary_price_eur_per_kwh=self._secondary_import_price(tariff_prices, device_states),
        )

        self._sync_ledger_stored_energy_from_soc()

        try:
            self._observe_regulation(now, device_states)
        except Exception as exc:  # noqa: BLE001 — learning must never block control
            if self._dry_run_log_gate.changed("regulation_error", repr(exc)):
                _log.warning("Regulation learning failed: %s", exc)
        try:
            self._observe_power_curves(now, device_states)
        except Exception as exc:  # noqa: BLE001 — learning must never block control
            if self._dry_run_log_gate.changed("power_curve_error", repr(exc)):
                _log.warning("Power curve learning failed: %s", exc)

        try:
            await self._track_savings(now, current_price, device_states)
        except Exception as exc:  # noqa: BLE001 — reporting must never block control
            # Runs every few seconds: warn once per distinct failure.
            if self._dry_run_log_gate.changed("savings_error", repr(exc)):
                _log.warning("Savings tracking failed: %s", exc)

        if self._dry_run:
            # Only log rows whose (mode, setpoint) actually changed since the
            # last tick — otherwise this fires every control_interval_s even
            # when nothing changed.
            changed_rows: list[tuple[str, int]] = []
            for device_id, setpoint_w, mode in self._control_loop.describe_setpoints(live):
                # Some hardware has no register to command charge power —
                # only discharge is ever actively written, and charge/idle
                # both collapse to the same "clear discharge limit" no-op.
                # Reflect that instead of implying a specific charge wattage
                # actually reaches the device.
                device = self._registry.get(device_id)
                controls_charge = getattr(device, "controls_charge", True)

                if setpoint_w is None:
                    key: tuple[str, int | None] = (mode, None)
                    row = f"DRY RUN  {device_id}  mode={mode:<10}  → skip (no setpoint)"
                    level = logging.INFO
                elif setpoint_w > 0 and not controls_charge:
                    key = (mode, 0)
                    row = f"DRY RUN  {device_id}  mode={mode:<10}  → no active command (charges automatically)"
                    level = logging.DEBUG
                elif setpoint_w > 0:
                    key = (mode, int(round(setpoint_w)))
                    row = f"DRY RUN  {device_id}  mode={mode:<10}  → charge   {setpoint_w:+.0f} W"
                    level = logging.INFO
                elif setpoint_w < 0:
                    key = (mode, int(round(setpoint_w)))
                    row = f"DRY RUN  {device_id}  mode={mode:<10}  → discharge {setpoint_w:+.0f} W"
                    level = logging.INFO
                else:
                    key = (mode, 0)
                    row = f"DRY RUN  {device_id}  mode={mode:<10}  → hold (0 W)"
                    level = logging.INFO if controls_charge else logging.DEBUG
                if self._dry_run_log_gate.changed(device_id, key):
                    changed_rows.append((row, level))
            if changed_rows:
                _log.debug(
                    "DRY RUN tick  grid=%.0f W  price=%.4f €/kWh  dt=%.4f h",
                    grid_power_w, current_price, dt_hours,
                )
                for row, level in changed_rows:
                    _log.log(level, row)
            await self._record_execution(now, device_states)
            # Persist the current ledger state even in dry_run so the
            # spot-price basis survives the next restart.
            for _sc in self._storage_constraints:
                _basis = self._ledger.cost_basis(_sc.device_id)
                _stored = self._ledger.stored_energy(_sc.device_id)
                if _basis is not None and _stored is not None:
                    await self._storage.save_ledger_state(
                        _sc.device_id,
                        cost_basis=_basis,
                        stored_energy_kwh=_stored,
                    )
                    await self._storage.append_ledger_history(
                        _sc.device_id,
                        cost_basis=_basis,
                        stored_energy_kwh=_stored,
                        timestamp=now,
                    )
            return

        command = await self._failsafe.check_plan(self._control_loop.active_plan, now)
        await self._control_loop.tick(
            live, self._registry, send_commands=command, observed=self._observed
        )
        await self._record_execution(now, device_states)

        # Persist updated ledger state so it survives restarts.
        for sc in self._storage_constraints:
            basis = self._ledger.cost_basis(sc.device_id)
            stored = self._ledger.stored_energy(sc.device_id)
            if basis is not None and stored is not None:
                await self._storage.save_ledger_state(
                    sc.device_id,
                    cost_basis=basis,
                    stored_energy_kwh=stored,
                )
                await self._storage.append_ledger_history(
                    sc.device_id,
                    cost_basis=basis,
                    stored_energy_kwh=stored,
                    timestamp=now,
                )

    async def _record_execution(self, now: datetime, device_states: dict[str, Any]) -> None:
        """Book this tick's intents, setpoints and measured power into the
        execution log (core/execution_log.py); persist finished slots."""
        if self._execution_log is None:
            return
        try:
            loop = self._control_loop
            ticks = {}
            for device_id, mode in loop.last_modes.items():
                intent = loop.last_intents.get(device_id)
                state = device_states.get(device_id)
                ticks[device_id] = DeviceTick(
                    mode=mode,
                    planned_w=intent.power_kw * 1000.0 if intent is not None else None,
                    setpoint_w=loop.last_setpoints.get(device_id),
                    measured_w=state.power_w if state is not None else None,
                    observed=self._dry_run or device_id in self._observed,
                )
            plan = loop.active_plan
            finished = self._execution_log.record(
                now, ticks, plan.created_at if plan is not None else None
            )
            if finished:
                await self._storage.save_execution_slots(finished)
        except Exception as exc:  # noqa: BLE001 — reporting must never block control
            if self._dry_run_log_gate.changed("execution_error", repr(exc)):
                _log.warning("Execution log failed: %s", exc)

    def _observe_battery_side(self, state: DeviceState) -> None:
        """A battery that reports its battery-side power: the reading goes to
        its learner (the inverter's efficiency and fixed loss, measured
        directly), and the device converts its setpoints with the measured
        values once they are well founded (plugins/learned/efficiency)."""
        if state.battery_power_w is None:
            return
        learner = self._efficiency_learners.get(state.device_id)
        if learner is None:
            return
        learner.observe(state.timestamp, state.power_w, state.battery_power_w)
        device = self._registry.get(state.device_id)
        setter = getattr(device, "set_battery_model", None)
        if setter is not None:
            setter(learner.command_model())

    def _regulation_of(self, sc: StorageConstraints) -> Any:
        """What *sc*'s battery leaves at the meter, as measured so far."""
        learner = getattr(self, "_regulation_learners", {}).get(sc.device_id)
        return learner.apply(sc).regulation if learner is not None else sc.regulation

    def _observe_regulation(self, now: datetime, device_states: dict[str, Any]) -> None:
        """Feed the regulation learners (plugins/learned/regulation).

        Called before this tick's control step: the control loop's last
        setpoints are those in force since the previous tick, and the meter
        reading shows what they left."""
        if not getattr(self, "_regulation_learners", None):
            return
        from ...plugins.learned.regulation import regulating_direction

        loop = self._control_loop
        zone_w = self._default_zone_grid_power_w(device_states)
        if zone_w is None and self._grid_meter_id:
            grid = device_states.get(self._grid_meter_id)
            zone_w = grid.power_w if grid is not None and grid.available else None
        setpoints = {sc.device_id: loop.last_setpoints.get(sc.device_id)
                     for sc in self._storage_constraints}
        for sc in self._storage_constraints:
            did = sc.device_id
            direction = None
            if not self._dry_run and did not in self._observed:
                intent = loop.last_intents.get(did)
                state = device_states.get(did)
                direction = regulating_direction(
                    sc, setpoints[did], loop.last_behaviours.get(did),
                    intent.power_kw * 1000.0 if intent is not None else None,
                    state.soc_pct if state is not None else None,
                    [w for other, w in setpoints.items() if other != did],
                )
            self._regulation_learners[did].observe(now, direction, zone_w)

    def _switch_power_w(self) -> dict[str, float | None]:
        """The power while on in use per measuring switch (learned once
        confident, else configured, else ``None``: not known yet)."""
        return {sid: lr.power_w() for sid, lr in getattr(self, "_on_power_learners", {}).items()}

    def _refresh_on_power(self) -> None:
        """At plan time: refit the switches' power while on when due, and
        run the thermal loads on the power now in use: the plan, the control
        loop's setpoints and running detection, the self-test, the savings
        and the projection.  A thermal load whose power was not known and now
        is joins on a config reload (once): everything built for it starts
        then, as at a start."""
        learners = getattr(self, "_on_power_learners", {})
        if not learners:
            return
        for sid, learner in learners.items():
            learner.schedule_refit()
            device = self._registry.get(sid)
            setter = getattr(device, "set_power_while_on_w", None)
            if setter is not None:
                setter(learner.power_w())
        fresh = threshold_constraints(self._cfg.devices, self._switch_power_w())
        current = {tc.device_id: tc for tc in self._threshold_constraints}
        if any(tc.device_id not in current for tc in fresh) and not self._on_power_reload:
            self._on_power_reload = True
            _log.info("The power while on of a switched thermal load is known now — "
                      "reloading the configuration to plan it")
            asyncio.create_task(self._reload_quietly())
        changed = {tc.device_id: tc for tc in fresh
                   if tc.device_id in current and tc != current[tc.device_id]}
        if not changed:
            return
        for device_id, tc in changed.items():
            _log.info("%s: power while running now %.0f W", device_id, tc.rated_power_kw * 1000.0)
        self._threshold_constraints = [changed.get(tc.device_id, tc)
                                       for tc in self._threshold_constraints]
        for contrib in self._threshold_contributors:
            if contrib.device_id in changed:
                contrib.set_constraints(changed[contrib.device_id])
        for learner in self._thermal_learners.values():
            if learner.device_id in changed:
                learner.constraints = changed[learner.device_id]
        updated = list(changed.values())
        for tracker in self._savings_trackers():
            tracker.set_devices(updated)
        if self._projection is not None:
            self._projection.set_devices(updated)
