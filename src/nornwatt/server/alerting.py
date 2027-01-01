"""Alerts of the running application (#67): collects what the health checks
need, runs them and hands the result to the channels.

``AlertService`` belongs to the process, not to one configuration: the
registry of active alerts, the notifications already sent and the alert
history survive a config reload.  Every ``_INTERVAL_S`` (and independent of
the polling, planning and control loops, which it watches) ``tick()``

1. builds a ``HealthSnapshot`` from the application's state,
2. runs the checks (``core/health.py``) and applies their findings to the
   registry (``core/alerts.py``: raise and clear with hysteresis),
3. stores what changed (table ``alerts``),
4. syncs the Home Assistant notifications and the push
   (``server/alert_channels.py``) and publishes the MQTT entities.

The web UI reads the active alerts from the status payload and the history
from ``GET /api/alerts``.

A dry run reports its alerts in its own UI and API only: its notifications
and MQTT entities would be those of the real instance next to it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..core import regional
from ..core.alerts import AlertDef, AlertRegistry, alert_key
from ..core.baseline import is_baseline
from ..core.device_model import DeviceCategory
from ..core.ev.public_holidays import problem as holiday_problem
from ..core.forecast import ForecastQuantity
from ..core.health import (
    CONFIGURATION_NEEDED,
    DEVICE_ID_CHANGED,
    CalendarHealth,
    CarChargeHealth,
    ConnectionHealth,
    ControlHealth,
    DeviceHealth,
    HealthChecks,
    HealthSettings,
    HealthSnapshot,
    PlanningHealth,
    catalog,
    prices_missing_for,
    time_limit_counts,
)
from ..core.learning.power_curve import CHARGE, DISCHARGE
from ..plugins import registry as plugin_registry
from .alert_channels import AlertNotifier, NotifierSettings

if TYPE_CHECKING:
    from ..core.models import SolveStats
    from . import Application

_log = logging.getLogger(__name__)

_INTERVAL_S = 30.0
# After a (re)start the devices get this long to answer for the first time
# before the checks look at them.
_STARTUP_GRACE_S = 60.0
# After a (re)start an active alert is kept this long without being seen:
# the first read of the devices and the first plan come first.
_WARM_UP_S = 180.0

#: Devices planning and control depend on: a lasting outage is critical.
_CORE_CATEGORIES = frozenset({
    DeviceCategory.METER, DeviceCategory.PV, DeviceCategory.BATTERY,
    DeviceCategory.THERMAL_LOAD, DeviceCategory.SWITCH,
})
#: Devices Nornwatt sends to.
_CONTROLLED_CATEGORIES = frozenset({
    DeviceCategory.BATTERY, DeviceCategory.CHARGER, DeviceCategory.THERMAL_LOAD,
    DeviceCategory.SWITCH,
})


class AlertService:
    """Health checks, alert registry and channels of one ``Application``."""

    def __init__(self, app: Application) -> None:
        self._app = app
        self.registry = AlertRegistry()
        self.notifier = AlertNotifier()
        self._checks = HealthChecks()
        self._started = time.monotonic()
        # Planning health, fed by the planning loop.
        self._failed_runs = 0
        self._last_error = ""
        self._time_limit_runs = 0
        self._time_limit_gap: tuple[float | None, float | None] = (None, None)
        self._dropped_car_goals: tuple[str, ...] = ()
        self._timed_out_car_goals: tuple[str, ...] = ()
        self._prices_missing_for: str | None = None
        self._pv_forecast_missing = False
        self._price_outlook_missing: str | None = None
        # Refreshes of the spot price forecasts when the outlook went missing: it is
        # reported once one more has been tried (not on the first plan after a start).
        self._outlook_missing_since: int | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def restore(self) -> None:
        """Take over the alerts that were active when the process stopped."""
        try:
            alerts = await self._app._storage.load_active_alerts()
        except Exception as exc:  # noqa: BLE001 — alerts must never stop the start
            _log.warning("Could not load the stored alerts: %s", exc)
            return
        self.registry.restore(alerts)
        self.notifier.restore(alerts)

    def configure(self) -> None:
        """Apply the configuration of a (re)built runtime."""
        app = self._app
        cfg = app._cfg.alerts
        self._checks.settings = HealthSettings.from_config(cfg)
        client = None if app._dry_run else app.ha_client()
        self.notifier.configure(NotifierSettings.from_config(cfg), client)
        self._started = time.monotonic()
        # What the new runtime cannot see yet stays until it can.
        # The question about a changed id is known from the stored state at once.
        self.registry.hold(datetime.now(UTC), _WARM_UP_S, except_kinds=(CONFIGURATION_NEEDED, DEVICE_ID_CHANGED))
        self._failed_runs = self._time_limit_runs = 0
        self._last_error = ""
        self._dropped_car_goals = self._timed_out_car_goals = ()
        self._prices_missing_for, self._pv_forecast_missing = None, False
        self._price_outlook_missing, self._outlook_missing_since = None, None

    async def id_question_answered(self, *device_ids: str) -> None:
        """The question whether a device had another id was answered: its
        alert ends now, not after the next checks and their delays."""
        now = datetime.now(UTC)
        cleared = [a for d in device_ids if (a := self.registry.clear(alert_key(DEVICE_ID_CHANGED, d), now))]
        if not cleared:
            return
        for alert in cleared:
            _log.info("Alert cleared: %s", alert.title)
        try:
            await self._app._storage.save_alerts(cleared)
        except Exception as exc:  # noqa: BLE001 — the history must never stop the answer
            _log.warning("Could not store alerts: %s", exc)
        publisher = self._app._mqtt_publisher
        if publisher is not None:
            try:
                await publisher.publish_alerts(self.registry.summary())
            except Exception as exc:  # noqa: BLE001
                _log.debug("Could not publish the alerts: %s", exc)

    def catalog(self) -> list[AlertDef] | None:
        """The alerts that can be raised, for the MQTT entities (None in a
        dry run: nothing is published)."""
        if self._app._dry_run:
            return None
        return catalog(self._snapshot(static=True), self._checks.settings)

    # ------------------------------------------------------------------
    # Planning health (called by the planning loop)
    # ------------------------------------------------------------------

    def plan_failed(self, exc: BaseException | str) -> None:
        self._failed_runs += 1
        self._last_error = str(exc)[:300]

    def plan_made(
        self, *, hit_time_limit: bool, gap_eur: float | None = None, gap: float | None = None,
        dropped_car_goals: Iterable[str] = (), timed_out_car_goals: Iterable[str] = (),
        money_scale: float = 1.0,
    ) -> None:
        """A plan was made; *gap_eur* / *gap*: what it left unproven (in the
        installation's currency, share of its cost); *dropped_car_goals*: the
        cars (asset ids) whose charging goal it had to leave out to be
        solvable; *timed_out_car_goals*: those it left out because no plan
        with them was found in time; *money_scale*: its factor on euro amounts
        (``core/money_scale``)."""
        self._failed_runs, self._last_error = 0, ""
        if hit_time_limit and time_limit_counts(gap_eur, gap, money_scale):
            self._time_limit_runs += 1
            self._time_limit_gap = (gap_eur, gap)
        else:
            self._time_limit_runs = 0
        self._dropped_car_goals = tuple(dropped_car_goals)
        self._timed_out_car_goals = tuple(timed_out_car_goals)

    def plan_solved(self, solve: SolveStats | None, money_scale: float = 1.0) -> None:
        """A plan was made, solved as *solve* says (see :meth:`plan_made`)."""
        if solve is None:
            self.plan_made(hit_time_limit=False, money_scale=money_scale)
            return
        reasons = solve.dropped_car_goal_reasons
        # A first solve that found no plan by its time limit left all of its
        # cost unproven: it counts towards the time-limit alert as such.
        no_plan_in_time = solve.no_plan_by_time_limit
        self.plan_made(
            hit_time_limit=solve.hit_time_limit or no_plan_in_time,
            gap_eur=None if no_plan_in_time else solve.gap_eur,
            gap=None if no_plan_in_time else solve.gap,
            dropped_car_goals=[c for c in solve.dropped_car_goals if reasons.get(c) != "time_limit"],
            timed_out_car_goals=[c for c in solve.dropped_car_goals if reasons.get(c) == "time_limit"],
            money_scale=money_scale,
        )

    def forecasts_seen(
        self, *, estimated_prices: dict[datetime, bool], pv_points: int, horizon: timedelta,
    ) -> None:
        """What a planning run got: the price curve (timestamp → estimated?)
        and the number of points of the PV forecast before it was extended."""
        app = self._app
        now = datetime.now(regional.site_zone())
        self._prices_missing_for = prices_missing_for(estimated_prices, now, now + horizon)
        has_pv_forecast = any(
            getattr(p, "quantity", None) is ForecastQuantity.PV_GENERATION
            for p in app._forecast_providers
        )
        self._pv_forecast_missing = has_pv_forecast and pv_points == 0

    def price_outlook_seen(self, *, estimate_source: str | None, has_outlook: bool) -> None:
        """What a planning run got for the days after its horizon: how its estimated
        prices were made (``spot_forecast``, ``spot_weekly_mean``, …; None without
        prices) and whether it has an outlook."""
        app = self._app
        spot = [p for p in app._forecast_providers
                if getattr(p, "quantity", None) is ForecastQuantity.SPOT_PRICE
                and getattr(p, "has_weather_model", False)]
        cause = None
        if (spot and getattr(app, "_outlook", timedelta(0)) > timedelta(0) and not has_outlook
                and estimate_source is not None and estimate_source != "spot_forecast"):
            cause = next((c for p in spot if (c := p.estimate_problem()) is not None), None)
        if cause is None:
            self._price_outlook_missing = self._outlook_missing_since = None
            return
        attempts = sum(int(getattr(p, "refresh_attempts", 0)) for p in spot)
        if self._outlook_missing_since is None:
            self._outlook_missing_since = attempts
        self._price_outlook_missing = cause if attempts > self._outlook_missing_since else None

    # ------------------------------------------------------------------
    # Snapshot
    # ------------------------------------------------------------------

    def _snapshot(self, static: bool = False) -> HealthSnapshot:
        """The application's state for the checks.  *static*: only what the
        configuration says (the catalog), no live values."""
        app = self._app
        now = datetime.now(UTC)
        uptime_s = time.monotonic() - self._started
        problems = tuple(app.config_problems)
        if problems:
            return HealthSnapshot(now=now, uptime_s=uptime_s, configuration_problems=problems)
        released = False if static else app._failsafe.released
        return HealthSnapshot(
            now=now,
            uptime_s=uptime_s,
            dry_run=app._dry_run,
            commanding=not app._dry_run and not released,
            stale_after_s=max(300.0, 10 * app._poll_interval_s),
            devices=tuple(self._devices(now, static)),
            controls=() if static else tuple(self._controls()),
            connections=tuple(self.connections()),
            cars=tuple(self._cars(static)),
            failsafe=None if static else app._failsafe.to_dict(),
            planning=None if static else self._planning(now),
            under_test=frozenset() if static else frozenset(app._under_test()),
            calendars=tuple(
                CalendarHealth(c.entity, c.name or c.entity, None if static else c.error)
                for c in getattr(getattr(app, "_calendar_sync", None), "status", {}).values()
            ),
            holiday_problems=tuple(
                (p.display, why) for p in getattr(getattr(app, "_day_types", None), "people", ())
                if (why := holiday_problem(p.country, p.region))
            ),
            tariff_problems=tuple(
                (tariff_id, why)
                for tariff_id, tariff in sorted(getattr(app, "_tariffs", {}).items())
                if isinstance(why := getattr(tariff, "price_problem", None), str) and why
            ),
            id_changes=tuple(
                (q["device_id"], q["label"], tuple(
                    # Only the id changed: the name alone would not tell them apart.
                    c["label"] if c["label"] != q["label"] else f"{c['label']} with the ID {c['id']}"
                    for c in q["candidates"]))
                for q in (app.id_questions() if hasattr(app, "id_questions") else ())
            ),
            unbound_power_sensors=tuple(
                (sid, app._label(sid), entity)
                for sid, entity in sorted(getattr(app, "_unbound_power_sensors", {}).items())
            ),
        )

    def _devices(self, now: datetime, static: bool) -> list[DeviceHealth]:
        app = self._app
        polled = not static and app._first_poll_done.is_set()
        out = []
        for device in app._registry.all():
            did = device.device_id
            spec = app._cfg.devices.get(did)
            baseline = is_baseline(spec)
            depends_on: tuple[str, ...] = ()
            if spec is not None and plugin_registry.source_of(spec.type) == "derived" and not baseline:
                depends_on = tuple(
                    str(v) for v in (spec.settings.get("minuend"), spec.settings.get("subtrahend")) if v
                )
            elif baseline and not static:
                parts = app._baseline_parts(did) or {}
                depends_on = tuple(parts.get("meters") or ())
            state = None if static else app._registry.latest_state(did)
            extra = state.extra if state is not None else {}
            actuators = extra.get("actuators") or ([extra["actuator"]] if extra.get("actuator") else [])
            out.append(DeviceHealth(
                device_id=did,
                label=app._label(did),
                category=device.category.value,
                available=state.available if state is not None else (None if polled else True),
                age_s=(now - state.timestamp).total_seconds() if state is not None else None,
                power_w=state.power_w if state is not None else None,
                soc_pct=state.soc_pct if state is not None else None,
                depends_on=depends_on,
                derived=baseline or bool(depends_on),
                controlled=device.category in _CONTROLLED_CATEGORIES,
                actuators=tuple(a for a in actuators if isinstance(a, dict)),
                core=device.category in _CORE_CATEGORIES,
            ))
        return out

    def _controls(self) -> list[ControlHealth]:
        app = self._app
        loop = app._control_loop
        limits = {sc.device_id: sc for sc in app._storage_constraints}
        grid = app._registry.latest_state(app._grid_meter_id) if app._grid_meter_id else None
        curves = getattr(app, "_power_curve_learners", None) or {}
        out = []
        for did, setpoint_w in loop.last_setpoints.items():
            device = app._registry.get(did)
            if device is None or did in app._observed:
                continue
            state = app._registry.latest_state(did)
            behaviour = loop.last_behaviours.get(did)
            sc = limits.get(did)
            soc = state.soc_pct if state is not None else None
            learner = curves.get(did) if sc is not None else None
            # The least it normally takes or gives at its SoC now, from its
            # learned power curve, also when the plan runs on the configured power.
            learned_w = {
                d: None if learner is None or (kw := learner.learned_slowest_kw(d, soc)) is None
                else kw * 1000.0
                for d in (CHARGE, DISCHARGE)
            }
            out.append(ControlHealth(
                device_id=did,
                label=app._label(did),
                category=device.category.value,
                setpoint_w=setpoint_w,
                behaviour=behaviour.value if behaviour is not None else None,
                measured_w=state.power_w if state is not None and state.available else None,
                soc_pct=state.soc_pct if state is not None else None,
                min_soc_pct=sc.min_soc_pct if sc is not None else 0.0,
                max_soc_pct=sc.max_soc_pct if sc is not None else 100.0,
                controls_charge=bool(getattr(device, "controls_charge", True)),
                forced_charge=state is not None and state.forced_charge_w is not None,
                grid_power_w=grid.power_w if grid is not None and grid.available else None,
                curve_charge_w=learned_w[CHARGE],
                curve_discharge_w=learned_w[DISCHARGE],
            ))
        return out

    def _cars(self, static: bool) -> list[CarChargeHealth]:
        """Each configured car with its goal and its charger's setpoint and
        power.  A guest car has no goal and is not listed."""
        app = self._app
        assets = list(getattr(app, "_ev_assets", ()))
        fleet = getattr(app, "_fleet", None)
        vehicles = fleet.vehicles if fleet is not None else {}

        def has_max(vid: str) -> bool:
            spec = vehicles.get(vid)
            return spec is None or bool(spec.params.get("max_charge_kw"))

        if static:
            return [CarChargeHealth(vehicle_id=a.asset_id, label=a.label,
                                    max_charge_kw_set=has_max(a.asset_id)) for a in assets]
        loop = app._control_loop
        goals = {g.asset_id: g for g in getattr(app, "_last_ev_goals", ()) if g.connected}
        force = getattr(app, "_ev_force_charge", {})
        out = []
        for asset in assets:
            charger_id = asset.device_id or None  # set while it has a session
            if charger_id is None or charger_id in app._observed:
                out.append(CarChargeHealth(vehicle_id=asset.asset_id, label=asset.label,
                                           max_charge_kw_set=has_max(asset.asset_id)))
                continue
            state = app._registry.latest_state(charger_id)
            available = state is not None and state.available
            goal = goals.get(asset.asset_id)
            target: float | None = None
            target_by: datetime | None = None
            if asset.asset_id in force:
                target = force[asset.asset_id]
            elif goal is not None:
                target = goal.target_soc_pct
                target_by = goal.target_by.astimezone(regional.site_zone())
            behaviour = loop.last_behaviours.get(charger_id)
            out.append(CarChargeHealth(
                vehicle_id=asset.asset_id,
                label=asset.label,
                charger_id=charger_id,
                charger_label=app._label(charger_id),
                plugged=available,
                soc_pct=state.soc_pct if state is not None else None,
                target_soc_pct=target,
                target_by=target_by,
                setpoint_w=loop.last_setpoints.get(charger_id),
                behaviour=behaviour.value if behaviour is not None else None,
                measured_w=state.power_w if available else None,
                max_charge_kw_set=has_max(asset.asset_id),
            ))
        return out

    def connections(self) -> list[ConnectionHealth]:
        """The connections in use and whether each is up."""
        app = self._app
        out = []
        client = app.ha_client()
        if client is not None:
            connected = client.connected
            out.append(ConnectionHealth(
                "homeassistant", "Home Assistant",
                connected=True if connected is None else connected,
                # Critical when devices are read or controlled through it.
                core=any(plugin_registry.source_of(spec.type) == "homeassistant"
                         for spec in app._cfg.devices.values()),
            ))
        if app._cfg.backends.mqtt:
            publisher = app._mqtt_publisher
            out.append(ConnectionHealth(
                "mqtt", "The MQTT broker",
                connected=publisher is None or publisher.connected,
            ))
        return out

    def _planning(self, now: datetime) -> PlanningHealth:
        app = self._app
        plan = app._control_loop.active_plan
        labels = {a.asset_id: a.label for a in getattr(app, "_ev_assets", ())}
        return PlanningHealth(
            plan_interval_s=app._plan_interval_s,
            plan_age_s=(now - plan.created_at).total_seconds() if plan is not None else None,
            failed_runs=self._failed_runs,
            last_error=self._last_error,
            time_limit_runs=self._time_limit_runs,
            time_limit_gap_eur=self._time_limit_gap[0],
            time_limit_gap=self._time_limit_gap[1],
            dropped_car_goals=tuple(
                labels.get(car, car) for car in self._dropped_car_goals
            ),
            timed_out_car_goals=tuple(
                labels.get(car, car) for car in self._timed_out_car_goals
            ),
            prices_missing_for=self._prices_missing_for,
            pv_forecast_missing=self._pv_forecast_missing,
            price_outlook_missing=self._price_outlook_missing,
        )

    # ------------------------------------------------------------------
    # Tick
    # ------------------------------------------------------------------

    async def tick(self) -> None:
        """Run the checks once and bring every channel up to date."""
        app = self._app
        if app._reloading:
            return
        snapshot = self._snapshot()
        if (not snapshot.configuration_problems
                and snapshot.uptime_s < _STARTUP_GRACE_S and not app._first_poll_done.is_set()):
            return  # the devices have not been read yet
        changes = self.registry.evaluate(self._checks.run(snapshot), snapshot.now)
        for alert in changes.raised:
            _log.warning("Alert raised (%s): %s", alert.severity.value, alert.title)
        for alert in changes.escalated:
            _log.warning("Alert now %s: %s", alert.severity.value, alert.title)
        for alert in changes.cleared:
            _log.info("Alert cleared: %s", alert.title)
        active = self.registry.active
        pushed = await self.notifier.sync(active)
        changed = [*changes.raised, *changes.escalated, *changes.updated, *changes.cleared]
        changed += [a for a in pushed if a not in changed]
        if changed:
            try:
                await app._storage.save_alerts(changed)
            except Exception as exc:  # noqa: BLE001 — the history must never stop the checks
                _log.warning("Could not store alerts: %s", exc)
        publisher = app._mqtt_publisher
        if publisher is not None:
            await publisher.publish_alerts(self.registry.summary())

    async def loop(self) -> None:
        """Run ``tick()`` for the lifetime of the process.  Never returns."""
        while True:
            await asyncio.sleep(_INTERVAL_S)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — the checks must keep running
                _log.exception("Health checks failed")

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        return self.registry.summary()

    async def payload(self, hours: float) -> dict[str, Any]:
        """``GET /api/alerts``: the active alerts, those cleared in the last
        *hours* and what can be raised at all."""
        start = datetime.now(UTC) - timedelta(hours=hours)
        history = await self._app._storage.query_alert_history(start)
        defs = catalog(self._snapshot(static=True), self._checks.settings)
        channels = self.notifier.settings
        return {
            **self.registry.summary(),
            "history": [a.to_dict() for a in history],
            "catalog": [d.to_dict() for d in defs],
            "channels": {
                "homeassistant": (
                    channels.bell and self.notifier._client is not None
                    and {"min_severity": channels.bell_min.value}
                ) or None,
                "push": (
                    bool(channels.push_target) and self.notifier._client is not None
                    and {"target": channels.push_target, "min_severity": channels.push_min.value}
                ) or None,
                "mqtt": self._app._mqtt_publisher is not None and not self._app._dry_run,
            },
        }
