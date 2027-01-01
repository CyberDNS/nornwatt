"""Building the runtime from the configuration: devices, tariffs, forecasts, learners, loops.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta

from ...assets.ev import FEASIBILITY_MARGIN
from ...assets.fleet import VehicleFleet
from ...assets.threshold import ThresholdControlContributor
from ...core.baseline import is_baseline
from ...core.composition import compose
from ...core.config import AppConfig
from ...core.config_schema import setting
from ...core.control import ControlLoop, StorageControlContributor
from ...core.control.failsafe import (
    FailSafe,
    default_control_stuck_after_s,
    default_plan_stale_after_s,
)
from ...core.control.ledger import BatteryCostLedger
from ...core.device_ids import kept_identities
from ...core.device_model import DeviceCategory
from ...core.ev.calendar_source import parse_calendars
from ...core.ev.day_types import DayTypeResolver, parse_people
from ...core.ev.vehicles import GUEST, ChargingSession
from ...core.execution_log import ExecutionLog
from ...core.plugin_registry import BuildContext, SharedPool
from ...core.price_curve import PriceCurveHistory
from ...core.savings import SavingsState, SavingsTracker
from ...core.savings.projection import ObservedProjection
from ...core.tariff import direction_of
from ...core.tariff_resolution import IMPORT
from ...loader.checks import complete_config
from ...loader.device_loader import (
    build,
    build_device_forecast_map,
    build_top_level_forecasts,
    make_build_context,
)
from ...mqtt.device_entities import select_discovery_devices
from ...mqtt.publisher import EvMqttPublisher
from ...plugins import registry as plugin_registry
from ...plugins.milp_highs import MilpHigsOptimizer
from ..plan_inputs import _estimated_price_caution

_log = logging.getLogger(__name__)


class RuntimeMixin:
    """Building the runtime from the configuration: devices, tariffs, forecasts, learners, loops."""

    async def _build_runtime(self, cfg: AppConfig, previous: BuildContext | None = None) -> None:
        """Build everything that depends on the configuration.

        Called at startup and again by ``reload_config``; *previous* is then
        the build context of the runtime being replaced, whose connections
        are reused where the configuration still asks for them.
        """
        # 1 — Config
        self._cfg = cfg
        # Until step 2 has found the PV, no comparison profile may be resolved.
        self._profile_devices_known = False
        log_level = str(os.environ.get("LOG_LEVEL") or setting("logging", self._cfg.logging, "level")).upper()
        logging.getLogger().setLevel(log_level)
        # httpx logs one INFO line per HTTP request (every device poll) —
        # that's query-noise, not app-level info, so only surface it once
        # the app itself is turned down to DEBUG.
        if log_level != "DEBUG":
            logging.getLogger("httpx").setLevel(logging.WARNING)
            # Same for the MCP endpoint: one line per stateless tool call.
            logging.getLogger("mcp").setLevel(logging.WARNING)
        opt = self._cfg.optimizer
        ctl = self._cfg.controller
        self._plan_interval_s = float(setting("controller", ctl, "plan_interval_s"))
        self._plan_lead_s = float(setting("controller", ctl, "plan_lead_s"))
        self._control_interval_s = float(setting("controller", ctl, "control_interval_s"))
        self._poll_interval_s = float(ctl.get("poll_interval_s", self._control_interval_s))
        self._dry_run = bool(setting("controller", ctl, "dry_run")) or os.environ.get("NORNWATT_DRY_RUN", "") == "1"
        self._observed = self._observed_devices()
        # Safety buffer for the EV missed-deadline feasibility check — see
        # build_goal_from_parts. 1.2 = require 20% more time than the bare
        # minimum before declaring a deadline still reachable.
        self._ev_feasibility_margin = float(ctl.get("ev_feasibility_margin", FEASIBILITY_MARGIN))
        # Measurements / ledger history older than this are purged.  The
        # history API serves at most 7 days, so keep one extra day of slack.
        self._history_retention = timedelta(
            days=float(setting("server", self._cfg.server, "history_retention_days"))
        )
        horizon_h = int(setting("optimizer", opt, "horizon_hours"))
        self._horizon = timedelta(hours=horizon_h)
        # Days after the plan that are planned along in coarse steps, as far
        # as a spot price forecast and the PV forecast reach (#110).  0 = none.
        self._outlook = timedelta(hours=max(0.0, float(setting("optimizer", opt, "outlook_hours"))))
        # How far prices and forecasts are asked for.
        self._forecast_span = self._horizon + self._outlook

        # 2 — Build devices / tariffs / topology (shared connection pool)
        SharedPool.begin_build()
        ctx = make_build_context(self._cfg, previous)
        # Plugins that keep state across restarts (fitted forecast models)
        # store it next to the database.
        ctx.data_dir = self._db_path.parent
        self._build_ctx = ctx
        # The time zone, currency, … (core/regional) before anything is built
        # from them: tariff schedules and cars' plans are local to the zone.
        await self._load_regional(self._cfg, ctx.ha_client)
        # Consumers of the HA Energy dashboard (opt-in) join the configured
        # devices before anything is built from them.
        # The household baseline is built in (loader/baseline); its forecast
        # is learned from the history kept here.
        self._baseline_id = await complete_config(
            self._cfg, ctx.ha_client, ctx.data_dir, self._dashboard_status)
        ctx.storage = self._storage
        self._registry, self._tariffs, self._topology = build(self._cfg, ctx=ctx)
        _log.info("Loaded %d devices, %d tariffs", len(self._registry), len(self._tariffs))
        # The measured PV, known from here on: comparison profiles (step 7b')
        # are resolved against it, and without it every profile would look
        # like one of an installation without PV.
        self._pv_device_id: str | None = next(
            (d.device_id for d in self._registry.by_category(DeviceCategory.PV)),
            None,
        )
        self._profile_devices_known = True

        # 3 — Forecast providers (top-level + per-device, same ctx)
        # Per-device providers are kept by device id as well, so other code
        # paths reuse the same (possibly stateful) instance.
        self._device_forecast_providers = build_device_forecast_map(self._cfg, ctx=ctx)
        self._forecast_providers = build_top_level_forecasts(self._cfg, ctx=ctx) + list(
            self._device_forecast_providers.values()
        )
        _log.info("Loaded %d forecast providers", len(self._forecast_providers))

        # 5 — Event bus

        # 6 — Storage constraints + optimizer
        # Composition: optimizer / control inputs from the device list.
        # The power while on of each measuring switch, learned from its
        # power sensor (plugins/learned/on_power): composed into the thermal
        # loads in place of the configured value once it is in use.
        from ...plugins.learned.on_power import build_on_power_learners
        self._on_power_learners = build_on_power_learners(
            self._cfg.devices, ctx.ha_client, ctx.data_dir,
        )
        if self._on_power_learners:
            _log.info("Learning the power while on of %s", ", ".join(self._on_power_learners))
        self._on_power_reload = False
        self._unbound_power_sensors, self._unbound_checked = {}, None
        composition = compose(self._cfg.devices, plugin_registry.param_defaults,
                              self._switch_power_w())
        self._storage_constraints = composition.storage_constraints
        self._threshold_constraints = composition.threshold_constraints
        outlook_settings = {
            "outlook_step_minutes": int(setting("optimizer", opt, "outlook_step_minutes")),
            "estimated_price_caution": _estimated_price_caution(opt),
        }
        self._optimizer = MilpHigsOptimizer(
            step_minutes=int(setting("optimizer", opt, "step_minutes")),
            precision=float(setting("optimizer", opt, "precision")),
            **outlook_settings,
        )
        # Coarse-but-instant optimizer for the first pass after startup:
        # publishes a plan within ~a second so the UI is never empty while
        # the configured-precision solve runs.
        self._fast_optimizer = MilpHigsOptimizer(
            step_minutes=int(setting("optimizer", opt, "step_minutes")),
            precision=0.0,
            warm_start=False,
            **outlook_settings,
        )

        # 7 — Ledger + control loop
        self._ledger = BatteryCostLedger()
        # Batteries whose new ledger could not get the current import price
        # (``_init_ledger``); the next planning run sets it.
        self._ledger_basis_pending: set[str] = set()
        self._control_loop = ControlLoop(
            ledger=self._ledger, grid_limit=self._grid_limit()
        )
        # Releases every device when the plan goes stale or the control loop
        # hangs (core/control/failsafe.py).
        self._failsafe = FailSafe(
            self._release_devices,
            plan_stale_after_s=(
                float(ctl["plan_stale_after_min"]) * 60.0
                if ctl.get("plan_stale_after_min") is not None
                else default_plan_stale_after_s(self._plan_interval_s)
            ),
            control_stuck_after_s=(
                float(ctl["control_stuck_after_min"]) * 60.0
                if ctl.get("control_stuck_after_min") is not None
                else default_control_stuck_after_s(self._control_interval_s)
            ),
        )
        for sc in self._storage_constraints:
            self._control_loop.register_contributor(StorageControlContributor(sc))
        _log.info("Registered %d storage contributors", len(self._storage_constraints))

        # 7b — Vehicles, chargers and their sessions (assets/fleet.py)
        self._fleet = VehicleFleet(self._cfg.devices)
        self._fleet.sessions.restore(
            ChargingSession(
                charger_id=row["charger_id"], vehicle_id=row["vehicle_id"],
                started_at=row["plugged_at"], source=row["source"], session_id=row["id"],
            )
            for row in await self._storage.load_open_vehicle_sessions()
        )
        for charger_id, choice in (await self._storage.load_next_vehicles()).items():
            try:
                self._fleet.sessions.set_next(charger_id, choice)
            except ValueError as exc:
                _log.info("Dropping stored next vehicle for %s: %s", charger_id, exc)
        self._fleet.sessions.guest_modes.update(await self._storage.load_guest_modes())
        self._fleet.sessions.prune_guest_modes()
        await self._observe_device_ids()
        await self._report_orphaned_data()
        self._ev_contributors = list(self._fleet.contributors.values())
        for contrib in self._ev_contributors:
            self._control_loop.register_contributor(contrib)
        # Load persisted charge plans, overrides, force-charge and disabled state
        self._ev_weekly_plans = await self._storage.load_all_ev_weekly_plans()
        self._ev_day_overrides = await self._storage.load_all_ev_day_overrides()
        await self._migrate_habit_excludes(cfg)
        self._day_types = DayTypeResolver(
            parse_people(cfg.household.get("people")), await self._storage.load_day_types(),
            cars=await self._storage.load_day_type_cars())
        await self._calendar_sync.configure(parse_calendars(cfg.calendars))
        self._wire_day_classes()
        self._ev_day_type_targets = await self._storage.load_all_ev_day_type_targets()
        self._ev_journeys = await self._storage.load_ev_journeys()
        self._ev_force_charge = await self._storage.load_all_ev_force_charge()
        self._disabled_chargepoints = await self._storage.load_all_ev_disabled()
        self._apply_sessions()
        _log.info(
            "Loaded %d vehicles, %d chargers (%d weekly plans, %d day overrides, %d forced, "
            "%d disabled, %d open sessions)",
            len(self._fleet.vehicles), len(self._fleet.chargers), len(self._ev_weekly_plans),
            sum(len(v) for v in self._ev_day_overrides.values()),
            len(self._ev_force_charge), len(self._disabled_chargepoints),
            len(self._fleet.sessions.sessions),
        )

        # 7b'' — Power-dependent charges of the default tariff
        # (core/power_charge.py); the meter is set up in step 9.
        self._power_charges = self._parse_power_charges(cfg)

        # 7b' — Savings accounting: the real house vs. simulated uncontrolled
        # houses, one per comparison profile (core/savings/,
        # core/savings/profiles.py).
        await self._setup_profiles()
        charger_baselines = self._savings.chargers
        # Projected savings: the same accounting for the house in which the
        # observed devices follow the control loop (core/savings/projection.py).
        projected_state = await self._load_projected_state()
        self._projection = ObservedProjection(
            self._storage_constraints, self._threshold_constraints,
            state=projected_state.get("projection"),
        )
        self._projected_savings = SavingsTracker(
            self._storage_constraints,
            step_minutes=self._optimizer.step_minutes,
            state=SavingsState.from_dict(projected_state["tracker"])
            if projected_state.get("tracker") else None,
            devices=self._threshold_constraints,
            power_charges=self._power_charges,
            chargers=charger_baselines,
        )
        # Plan fidelity: what the control loop did with each slot's intent.
        self._execution_log = ExecutionLog(step_minutes=self._optimizer.step_minutes)

        # 7c — Thermal loads (threshold control) + contributors
        self._threshold_contributors = [
            ThresholdControlContributor(tc) for tc in self._threshold_constraints
        ]
        for contrib in self._threshold_contributors:
            self._control_loop.register_contributor(contrib)
        _log.info("Loaded %d thermal loads", len(self._threshold_constraints))
        # The learners of the devices (plugins/learned/learners); the power
        # while on was needed to compose them and is built above.
        from ...plugins.learned.learners import build_learners  # noqa: PLC0415
        learners = build_learners(
            self._cfg.devices, self._storage_constraints, self._threshold_constraints,
            ha_client=self._build_ctx.ha_client, storage=self._storage,
            data_dir=self._build_ctx.data_dir, on_power=self._on_power_learners,
        )
        # Learned thermal model per threshold device (plugins/learned/thermal).
        self._thermal_learners = learners.thermal
        if self._thermal_learners:
            _log.info("Learning thermal models for %s", ", ".join(self._thermal_learners))
        # Learned round-trip efficiency per battery (plugins/learned/efficiency).
        self._efficiency_learners = learners.efficiency
        # Charge / discharge power by SoC per battery and car
        # (plugins/learned/power_curve, #203).
        self._power_curve_learners = learners.power_curve
        self._fleet.power_curves = self._vehicle_power_curve
        # Driving habits per car (plugins/learned/habits).
        self._habits_learners = learners.habits
        for vid, learner in self._habits_learners.items():
            learner.day_type_of = self._day_types.car_function(vid)
        # What each battery leaves at the meter while regulating
        # (plugins/learned/regulation), for the uncontrolled house.
        self._regulation_learners = learners.regulation
        for tracker in self._savings_trackers():
            tracker.set_batteries(self._planning_storage_constraints())
        # Past data from Home Assistant per device (core/history_import).
        from ...core.history_import import (  # noqa: PLC0415
            BaselineHistoryImporter,
            HistoryImporter,
            own_history_source,
        )
        self._history_importers = {
            spec.id: (
                BaselineHistoryImporter(
                    spec.id, source, self._build_ctx.ha_client, self._storage,
                    self._build_ctx.data_dir, {},  # its loads: _configure_baseline
                ) if is_baseline(spec) else HistoryImporter(
                    spec.id, spec.category.value, source, self._build_ctx.ha_client,
                    self._storage, self._build_ctx.data_dir,
                )
            )
            for spec in self._cfg.devices.values()
            if (source := spec.history or own_history_source(spec))
            and self._build_ctx.ha_client is not None and self._storage is not None
        }
        self._history_import_task: asyncio.Task | None = None
        self._history_import_at: datetime | None = None

        # 7d — Alerts: thresholds and channels of this configuration; then the
        # MQTT publisher (optional — only started when mqtt: is configured)
        self._alerts.configure()
        if self._cfg.backends.mqtt:
            self._mqtt_publisher = EvMqttPublisher(
                cfg=self._cfg.backends.mqtt,
                assets=self._ev_assets,
                on_stage=self._mqtt_stage_target,
                on_enable_override=self._mqtt_enable_override,
                on_disable_override=self._mqtt_disable_override,
                on_set_weekly=self._mqtt_set_weekly,
                # A dry run controls nothing, so it has no savings to report —
                # and a test instance must not overwrite the real totals.
                savings_kpis=not self._dry_run,
                # Every device not already fed from HA, as a sub-device.
                devices=select_discovery_devices(
                    self._cfg.devices,
                    {d.device_id for d in self._registry.all()},
                    self._id_state.identities if self._id_state else None,
                ),
                # A dry run must not remove the real instance's entities.
                remove_stale_vehicles=not self._dry_run,
                chargers=[(cid, spec.display_name) for cid, spec in self._fleet.chargers.items()],
                on_select_charger=self.select_charger,
                on_set_guest_mode=lambda mode: self.set_guest_mode(None, mode),
                # A binary sensor per alert that can be raised (#67).
                alerts=self._alerts.catalog(),
                # Entities stay the same when a device's id changed (core/device_ids).
                identities=self._id_state.identities if self._id_state else None,
                kept_identities=kept_identities(self._id_state) if self._id_state else None,
                retired_identities=self._id_state.retired if self._id_state else None,
            )
            await self._mqtt_publisher.publish_weekly_plans(self._ev_weekly_plans)
            await self._publish_savings_profiles()
            await self._mqtt_publisher.start()
            _log.info("MQTT publisher started")

        # 8 — Subscribe control loop to plan updates via event bus
        # _plan_seq lets the /api/stream SSE endpoint notify UI clients the
        # moment a new plan is published.  _display_plan is what the API
        # serves — it may briefly be the coarse startup fast-pass plan, which
        # is DISPLAY-ONLY and never reaches the control loop: a throwaway
        # plan must not actuate hardware (a spurious 'run' slot switched the
        # aquarium cooler on at startup, and the compressor min-runtime then
        # held it on for 30 min against the refined plan).
        self._display_plan = None

        # 9 — Resolve helper lookups
        self._default_tariff = (
            self._tariffs.get(self._cfg.default_tariff_id)
            if self._cfg.default_tariff_id
            else next((t for t in self._tariffs.values() if direction_of(t) == IMPORT), None)
        )
        self._grid_meter_id = self._topology.device_id if self._topology else None
        self._pv_opportunity_price = 0.0  # refreshed on first planning cycle
        if not hasattr(self, "_price_history"):
            self._price_history = PriceCurveHistory()
        self._tariff_zones = self._build_tariff_zones()
        self._configure_baseline()
        await self._init_power_meter()
        _log.info(
            "Tariff zones: %s",
            {zid: (len(z.meter_ids), len(z.producer_ids), len(z.storage_ids))
             for zid, z in self._tariff_zones.items()},
        )
        self._first_poll_done = asyncio.Event()

        if self._dry_run:
            _log.warning("DRY RUN — control commands will be logged but not sent")
        elif self._observed:
            _log.info("Observe mode (nothing is sent to them): %s", ", ".join(sorted(self._observed)))

        # 10 — Connections the new configuration no longer uses
        await SharedPool.sweep()
        if previous is not None and previous.ha_client not in (None, ctx.ha_client):
            await previous.ha_client.close()

    async def _close_devices(self) -> None:
        """Stop the background work of devices that own some (pollers)."""
        for device in self._registry.all():
            close = getattr(device, "close", None)
            if close is None:
                continue
            try:
                await close()
            except Exception as exc:  # noqa: BLE001
                _log.warning("Could not close device %r: %s", device.device_id, exc)

    def _schedule_unbound_check(self) -> None:
        """Look for switches whose Home Assistant device has a power sensor
        that is not bound (hourly, in the background): the device page and
        an alert point it out, so the measured power replaces a guess."""
        now = time.monotonic()
        if self._unbound_checked is not None and now - self._unbound_checked < 3600.0:
            return
        if self._unbound_task is not None and not self._unbound_task.done():
            return
        self._unbound_checked = now
        self._unbound_task = asyncio.create_task(self._check_unbound_power_sensors())

    async def _check_unbound_power_sensors(self) -> None:
        from ...plugins.learned.on_power import (
            find_unbound_power_sensors,
            switches_without_power_sensor,
        )
        try:
            self._unbound_power_sensors = await find_unbound_power_sensors(
                switches_without_power_sensor(self._cfg.devices), self._build_ctx.ha_client,
            )
        except Exception as exc:  # noqa: BLE001 — a hint only
            _log.debug("Looking for unbound power sensors failed: %s", exc)

    # ------------------------------------------------------------------
    # Ledger initialisation
    # ------------------------------------------------------------------

    def _label(self, device_id: str) -> str:
        """The device's display name (its label, or its id title-cased)."""
        spec = self._cfg.devices.get(device_id)
        return spec.display_name if spec is not None else device_id.replace("_", " ").title()

    async def _report_orphaned_data(self) -> None:
        """Log stored rows whose id is no configured device of the right
        category (left over from renamed or removed devices).  Nothing is
        deleted; the warning names the table and the ids."""
        stored_ids = getattr(self._storage, "stored_ids", None)
        if stored_ids is None:
            return
        try:
            stored = await stored_ids()
        except Exception as exc:  # noqa: BLE001 — a diagnostic only
            _log.debug("orphan check failed: %s", exc)
            return
        # Every configured device, and what the runtime holds besides (the
        # guest car, devices a test or an older start gave it directly).
        configured = (set(self._cfg.devices) | {sc.device_id for sc in self._storage_constraints}
                      | set(self._fleet.vehicles) | set(self._fleet.chargers) | {GUEST})
        for table, ids in sorted(stored.items()):
            if table == "alerts":
                continue  # also names calendars and tariffs
            orphans = sorted(ids - configured)
            if orphans:
                _log.warning("Stored data without a matching device: %s: %s",
                             table, ", ".join(orphans))
