"""Application — main orchestrator for the Nornwatt platform.

Wires all platform components together and runs three concurrent async loops
(plus the fail-safe watchdog):

Polling loop (``poll_interval_s``, default 30 s)
    Reads current state from every registered device, persists it to the
    SQLite history store.
    After the very first tick it initialises the ``BatteryCostLedger`` from
    live SoC readings.

Planning loop (``plan_interval_s``, default 900 s)
    Runs on the slot grid, ``plan_lead_s`` (default 30 s) before a slot
    boundary, so each slot starts with a fresh plan (core/plan_schedule.py).
    Assembles an ``OptimizationContext`` from current device states, all
    forecast providers, and the tariff schedule, then runs the MILP
    optimizer and hands the plan to the ``ControlLoop``, which follows it
    from its next tick.

Control loop (``control_interval_s``, default 30 s)
    Builds a ``LiveSituation`` snapshot (grid power, current spot price,
    PV opportunity price, device states, elapsed dt) and calls
    ``ControlLoop.tick()``.  Each registered ``ControlContributor`` decides
    its desired setpoint; the loop sends commands and updates the ledger.

Fail-safe (core/control/failsafe.py)
    Every device is released to its own operation (``release()``) at start,
    reload and stop, while the plan is stale, and when a watchdog task sees
    no control tick for a while.

Usage (CLI)::

    python -m nornwatt               # uses ./config.yaml
    python -m nornwatt path/to/config.yaml

Usage (programmatic)::

    app = Application("config.yaml")
    await app.run_forever()          # blocks until SIGINT / SIGTERM
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Coroutine
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from ..assets.ev import (
    EvChargerContributor,
    EvChargingAsset,
    EvChargingGoal,
    EvDayOverride,
    EvWeeklyTarget,
)
from ..assets.fleet import VehicleFleet
from ..assets.threshold import ThresholdControlContributor
from ..config.migrate import migrate_document
from ..config.store import BACKUP_DIR, DeviceConfigStore, revision_of
from ..config.yaml import YamlConfigLoader, fallback_config
from ..core.appearance import appearance_state
from ..core.config import AppConfig
from ..core.config_schema import setting
from ..core.control import ControlLoop
from ..core.control.change_gate import ChangeGate
from ..core.control.ledger import BatteryCostLedger
from ..core.device_model import (
    DeviceSpec,
    device_purpose,
)
from ..core.ev.day_types import (
    DayTypeResolver,
    DayTypeTarget,
)
from ..core.ev.journeys import JourneyEntry
from ..core.execution_log import ExecutionLog
from ..core.forecast import ForecastProvider
from ..core.models import (
    EnergyPlan,
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    ThresholdConstraints,
)
from ..core.plugin_registry import BuildContext, SharedPool
from ..core.power_charge import PowerChargeMeter, PowerCharges
from ..core.registry import DeviceRegistry
from ..core.savings import (
    SavingsTracker,
)
from ..core.savings.profiles import Profile
from ..core.savings.projection import ObservedProjection
from ..core.setup_checklist import missing_setup
from ..core.tariff import TariffModel
from ..core.topology import TopologyNode
from ..loader.checks import check_config_text, load_checked, problems_of
from ..loader.energy_dashboard import DashboardStatus
from ..mqtt.publisher import EvMqttPublisher
from ..plugins._homeassistant.client import HAClient
from ..plugins.milp_highs import MilpHigsOptimizer
from ..storage.sqlite import SqliteStorageBackend
from ..version import version_label
from .alerting import AlertService
from .app.control import ControlMixin
from .app.control_modes import ControlModesMixin
from .app.dashboard_watch import DashboardWatchMixin
from .app.device_ids import DeviceIdsMixin
from .app.ev_plans import EvPlansMixin
from .app.ev_sessions import EvSessionsMixin
from .app.history import HistoryMixin
from .app.planning import PlanningMixin
from .app.prices import PricesMixin
from .app.profiles import ProfilesMixin
from .app.regional import RegionalMixin
from .app.runtime import RuntimeMixin
from .app.savings import SavingsMixin
from .app.savings_rebuild import SavingsRebuildMixin
from .app.savings_views import SavingsViewsMixin
from .app.tariff_zones import TariffZonesMixin
from .backup_api import mount_backup_api
from .calendars import CalendarSync, mount_calendar_api
from .config_api import mount_config_api
from .field_names import NeutralJSONResponse
from .history_api import mount_history_api
from .mcp_tools import mount_mcp_server
from .plan_api import mount_plan_api
from .remote_access import DEFAULT_TRUSTED_HOSTS, MCP_PATH, ApiAccessMiddleware
from .savings_api import mount_savings_api
from .self_test_api import SelfTestRunner, mount_self_test_api
from .shutdown import ShutdownMiddleware, cancel_and_wait
from .status_api import mount_status_api
from .support_api import mount_support_api
from .vehicles_api import mount_vehicles_api

_log = logging.getLogger(__name__)
# How long open API requests get to finish when the server stops, before
# Nornwatt ends them (grace) and before uvicorn would cancel them (timeout).
_API_GRACE_S = 2.0
_API_SHUTDOWN_TIMEOUT_S = 5.0
# A step of stop() that takes longer than this logs a warning naming it.
_STOP_STEP_WARN_S = 5.0


class Application(
    ControlMixin,
    ControlModesMixin,
    DashboardWatchMixin,
    DeviceIdsMixin,
    EvPlansMixin,
    EvSessionsMixin,
    HistoryMixin,
    PlanningMixin,
    PricesMixin,
    ProfilesMixin,
    RegionalMixin,
    RuntimeMixin,
    SavingsMixin,
    SavingsRebuildMixin,
    SavingsViewsMixin,
    TariffZonesMixin,
):
    """Main orchestrator — wires and runs all platform loops.

    Typical usage via ``run_forever()``::

        app = Application("config.yaml")
        asyncio.run(app.run_forever())

    Or manage the lifecycle yourself::

        await app.start()
        try:
            await asyncio.gather(*app.tasks)
        finally:
            await app.stop()
    """

    # Power-dependent charges of the default tariff (core/power_charge.py);
    # set per runtime.  None configured until then (immutable default).
    _power_charges: PowerCharges = PowerCharges()

    def __init__(
        self,
        config_path: Path | str = "config.yaml",
        db_path: Path | str = "data/history.db",
    ) -> None:
        self._config_path = Path(config_path)
        self._db_path = Path(db_path)
        self.tasks: list[asyncio.Task[None]] = []
        # request_restart(): run_forever() ends and the process starts again
        # (__main__), e.g. to apply an imported backup.
        self._restart_requested = False
        self._main_task: asyncio.Task | None = None

        # Set by start()
        self._cfg: AppConfig
        self._build_ctx: BuildContext
        self._registry: DeviceRegistry
        self._tariffs: dict[str, TariffModel]
        self._topology: TopologyNode | None
        self._storage: SqliteStorageBackend
        self._ledger: BatteryCostLedger
        self._control_loop: ControlLoop
        self._optimizer: MilpHigsOptimizer
        self._forecast_providers: list[ForecastProvider]
        self._storage_constraints: list[StorageConstraints]
        self._default_tariff: TariffModel | None
        self._grid_meter_id: str | None
        self._power_meter = PowerChargeMeter()
        self._power_meter_ts: datetime | None = None
        self._pv_opportunity_price: float
        self._horizon: timedelta
        self._last_forecast_pts: dict[ForecastQuantity, list[ForecastPoint]] = {}
        self._last_price_estimated_by_ts: dict[datetime, bool] = {}
        self._last_variable_price_pts: list[ForecastPoint] = []
        self._last_variable_price_estimated_by_ts: dict[datetime, bool] = {}
        self._last_pv_estimated_by_ts: dict[datetime, bool] = {}
        self._plan_interval_s: float
        self._plan_lead_s: float
        self._poll_interval_s: float
        self._control_interval_s: float
        self._history_retention: timedelta
        self._execution_log: ExecutionLog | None = None
        self._day_ahead_flagged: date | None = None
        # Planned saving of the active plan per comparison profile (see
        # _update_planned_saving).
        self._planned_savings: dict[int, dict[str, Any] | None] = {}
        # Comparison profiles (core/savings/profiles): those recorded, in the
        # order they are listed, and the tracker of each.
        self._profiles: dict[int, Profile] = {}
        self._profile_trackers: dict[int, SavingsTracker] = {}
        # The slots of that forecast (booked saving with wear, held energy,
        # price), for the plan part of the savings timeline.
        self._plan_points: list[dict[str, Any]] = []
        self._dry_run: bool
        self._dry_run_log_gate = ChangeGate()
        # Devices in observe mode (control: observe, issue #134): planned,
        # never commanded — see _observed_devices.
        self._observed: frozenset[str] = frozenset()
        self._projection: ObservedProjection | None = None
        self._projected_savings: SavingsTracker | None = None
        self._first_poll_done: asyncio.Event
        self._api: FastAPI
        # One asset per vehicle, kept in place (other components hold the
        # list); device_id = the charger it is at, "" when away.
        self._ev_assets: list[EvChargingAsset] = []
        self._ev_contributors: list[EvChargerContributor] = []
        self._fleet: VehicleFleet
        # Last SoC pushed to a charger system per vehicle, and when.
        self._soc_pushed: dict[str, tuple[float, Any, float]] = {}
        # Last refresh-button press per vehicle (monotonic seconds).
        self._refresh_pressed: dict[str, float] = {}
        self._threshold_constraints: list[ThresholdConstraints] = []
        self._thermal_learners: dict[str, Any] = {}
        self._on_power_learners: dict[str, Any] = {}
        self._on_power_reload = False
        # Switch id → a power sensor of its HA device that is not bound.
        self._unbound_power_sensors: dict[str, str] = {}
        self._unbound_checked: float | None = None
        self._unbound_task: asyncio.Task | None = None
        self._efficiency_learners: dict[str, Any] = {}
        self._power_curve_learners: dict[str, Any] = {}
        self._regulation_learners: dict[str, Any] = {}
        self._habits_learners: dict[str, Any] = {}
        # vehicle id → (SoC, when) as it left its charger: what it has used
        # since tells how much it still uses before coming home.
        self._ev_left_soc: dict[str, tuple[float, datetime]] = {}
        # vehicle id → what it has used today, from its recorded SoC
        # (``_track_used_today``): read from the history once a day (also
        # after a restart), then reading by reading.
        self._ev_used_today: dict[str, Any] = {}
        self._threshold_contributors: list[ThresholdControlContributor] = []
        self._ev_weekly_plans: dict[str, dict[int, EvWeeklyTarget]] = {}
        self._ev_day_overrides: dict[str, dict[date, EvDayOverride]] = {}
        # Day types (core/ev/day_types): people of the config, entries by hand,
        # and each car's charge-target template per day type.
        self._day_types = DayTypeResolver()
        # Day types from Home Assistant calendars (server/calendars.py).
        self._calendar_sync = CalendarSync(self)
        self._ev_day_type_targets: dict[str, dict[str, DayTypeTarget]] = {}
        # What the user entered for each car's journeys (core/ev/journeys).
        self._ev_journeys: dict[str, dict[date, JourneyEntry]] = {}
        self._ev_force_charge: dict[str, float] = {}
        # When each car was plugged in (None = unplugged or not yet seen).
        # A missed deadline is only caught up at full power if the car was
        # plugged in when it passed and has stayed plugged in since — see
        # resolve_active_goals. Set on the first plugged observation (so a
        # restart counts as a fresh plug-in) and cleared on unplug.
        self._ev_plugged_since: dict[str, datetime | None] = {}
        # Local date per asset whose target was already met today — written
        # by resolve_active_goals so SoC dropping afterwards (the car being
        # driven) doesn't resurrect that deadline as overdue.
        self._ev_overdue_dismissed: dict[str, date] = {}
        # In-memory staging for the HA/MQTT date+time+soc picker entities.
        self._staged_overrides: dict[str, tuple[float, datetime]] = {}
        self._disabled_chargepoints: set[str] = set()
        self._last_ev_goals: list[EvChargingGoal] = []
        # Why a car that is away has no expected session (``_expected_sessions``).
        self._expected_why: dict[str, dict[str, Any]] = {}
        self._mqtt_publisher: EvMqttPublisher | None = None
        # >0 while _run_plan() is executing — surfaced in the status payload
        # so the UI can show "recalculating" after plan-affecting edits.
        self._plan_active_count = 0
        # Bumped whenever a new plan is published (SSE clients watch it).
        self._plan_seq = 0
        self._display_plan: EnergyPlan | None = None
        # The uvicorn server behind the API task, and the signal that ends the
        # open /api/stream responses when it shuts down (see _stop_api).
        self._api_server: uvicorn.Server | None = None
        self._api_stopping = asyncio.Event()
        self.stopping_step: str | None = None
        """The step of ``stop()`` under way (None: not stopping)."""
        self._api_shutdown: ShutdownMiddleware | None = None
        # Config reload at runtime (reload_config).
        self._config_text = ""
        self._reload_lock = asyncio.Lock()
        self._reloading = False
        # Which copy of the Energy dashboard runs (server/app/dashboard_watch).
        self._dashboard_status = DashboardStatus()
        self._dashboard_lock = asyncio.Lock()
        self._dashboard_empty_reads = 0
        self._runtime_tasks: list[asyncio.Task[None]] = []
        self._service_tasks: list[asyncio.Task[None]] = []
        # Problems of the config file.  While there are any, the app runs in
        # "configuration needed" state: the UI, the config API and the Home
        # Assistant connection run on a fallback configuration
        # (config/yaml.fallback_config), nothing is planned or controlled.
        self._config_problems: list[str] = []
        # Health checks and alerts (server/alerting.py): for the whole
        # process, across config reloads.
        self._alerts = AlertService(self)
        # Device self-test (server/self_test_api.py): one at a time, across
        # config reloads.
        self._self_tests = SelfTestRunner(self)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Build all components and launch the async loops."""
        _log.info("Nornwatt starting  config=%s  db=%s",
                  self._config_path, self._db_path)
        cfg = self._load_config()

        # Persistent storage — stays open across config reloads.
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._storage = SqliteStorageBackend(self._db_path)
        await self._storage.start()
        await self._recover_id_move()
        await self._alerts.restore()

        try:
            await self._build_runtime(cfg)
        except Exception as exc:  # a config problem must not stop the process
            if self._config_problems:
                raise  # the fallback itself failed: a bug, not a config mistake
            _log.exception("Could not build the configuration")
            await self._enter_config_needed(problems_of(exc))

        # API + loops.  The API and the history maintenance run for the whole
        # process lifetime; the other loops belong to the runtime and are
        # restarted by reload_config().
        self._api = self._build_api()
        port = int(os.environ.get("NORNWATT_PORT", "") or setting("server", self._cfg.server, "port"))
        _log.info("API listening on http://0.0.0.0:%d", port)
        _log.info("Web UI available at http://localhost:%d", port)
        self._service_tasks = [
            asyncio.create_task(self._api_task(port), name="api"),
            asyncio.create_task(self._retention_loop(), name="retention"),
            asyncio.create_task(self._alerts.loop(), name="alerts"),
            asyncio.create_task(self._dashboard_watch(), name="energy-dashboard"),
        ]
        self._start_loops()
        _log.info("All loops started")

    def appearance_state(self) -> dict[str, Any]:
        """The configured colours of the groups and devices (``core/appearance``)."""
        specs = self._cfg.devices
        return appearance_state(
            self._cfg.appearance,
            [(spec.id, device_purpose(spec, specs).value, spec.category.value, spec.color)
             for spec in specs.values()])

    def _load_config(self) -> AppConfig:
        """Read and parse the config file; remembers its text (``_config_text``).

        A file with problems gives the fallback configuration and puts the
        app in "configuration needed" state (``config_problems``)."""
        if not getattr(self, "_config_migrated", False):
            self._config_migrated = True
            self._migrate_config_file()
        text = self._config_path.read_text() if self._config_path.exists() else ""
        self._config_text = text
        try:
            cfg = load_checked(self._config_path, text)
        except Exception as exc:  # noqa: BLE001 — never stop on a config mistake
            self._set_config_problems(problems_of(exc))
            return fallback_config(text)
        self._config_problems = []
        return cfg

    def _migrate_config_file(self) -> None:
        """Rewrite a config file of the old form once (``config/migrate``): the
        loader reads the old form anyway, this makes the file say what runs.
        A copy of the old file is kept in ``config_backups/``."""
        store = DeviceConfigStore(self._config_path)
        try:
            text = store.text()
            new_text, notes = migrate_document(text)
            if not notes:
                return
            store.write(new_text, expected_revision=revision_of(text))
        except Exception as exc:  # noqa: BLE001 — the loader migrates in memory anyway
            _log.warning("config.yaml uses an older form and could not be rewritten "
                         "(it is read as the new form anyway): %s", exc)
            return
        _log.warning(
            "config.yaml was migrated to the current form (the previous file is in %s/):"
            "\n  - %s", BACKUP_DIR, "\n  - ".join(notes))

    def _set_config_problems(self, problems: list[str]) -> None:
        if problems != self._config_problems:
            _log.error(
                "Configuration needed — nothing is planned or controlled until "
                "config.yaml is fixed (in the web UI under Settings):\n  - %s",
                "\n  - ".join(problems),
            )
        self._config_problems = problems

    async def _enter_config_needed(self, problems: list[str]) -> None:
        """Run the fallback configuration (after building the real one failed)."""
        self._set_config_problems(problems)
        await self._close_devices_quietly()
        await self._build_runtime(fallback_config(self._config_text),
                                  getattr(self, "_build_ctx", None))

    async def _close_devices_quietly(self) -> None:
        if hasattr(self, "_registry"):
            await self._close_devices()

    @property
    def config_problems(self) -> list[str]:
        """Problems of the config file; empty when it is running."""
        return list(self._config_problems)

    def configuration_state(self) -> dict[str, Any]:
        """``running`` or ``configuration_needed``, with the problems, and
        which Home Assistant the app is connected to (for the UI)."""
        ha = self._cfg.backends.homeassistant if hasattr(self, "_cfg") else None
        return {
            "state": "configuration_needed" if self._config_problems else "running",
            "problems": list(self._config_problems),
            "devices": len(self._cfg.devices) if hasattr(self, "_cfg") else 0,
            "missing": [] if self._config_problems or not hasattr(self, "_cfg") else missing_setup(self._cfg),
            "homeassistant": (
                None if ha is None else
                {"source": "supervisor", "label": "Home Assistant (this installation)"}
                if ha.supervisor else {"source": "config", "label": ha.url}
            ),
        }

    def active_plan(self) -> EnergyPlan | None:
        """The plan in force; ``None`` before the first one."""
        loop = getattr(self, "_control_loop", None)
        return loop.active_plan if loop is not None else None

    def connection_states(self) -> dict[str, bool]:
        """Per connection in use whether it is up; empty while the app waits
        for a configuration."""
        if self._config_problems:
            return {}
        return {c.connection_id: c.connected for c in self._alerts.connections()}

    def _under_test(self) -> dict[str, Any]:
        """Devices the control loop sends a self-test's setpoint to."""
        loop = getattr(self, "_control_loop", None)
        return loop.overrides if loop is not None else {}

    @property
    def self_tests(self) -> SelfTestRunner:
        """The device self-test runner (``server/self_test_api.py``)."""
        runner = getattr(self, "_self_tests", None)
        if runner is None:
            runner = self._self_tests = SelfTestRunner(self)
        return runner

    def _start_loops(self) -> None:
        if self._config_problems:
            # Configuration needed: nothing is planned or controlled.
            self._runtime_tasks = []
            self.tasks = list(self._service_tasks)
            return
        self._runtime_tasks = [
            asyncio.create_task(self._polling_loop(), name="polling"),
            asyncio.create_task(self._planning_loop(), name="planning"),
            asyncio.create_task(self._control_task(), name="control"),
            asyncio.create_task(self._failsafe.watch(), name="failsafe"),
        ]
        if self._calendar_sync.cfg.active:
            self._runtime_tasks.append(asyncio.create_task(self._calendar_sync.run(), name="calendars"))
        self.tasks = [*self._runtime_tasks, *self._service_tasks]

    async def stop(self) -> None:
        """Cancel all running tasks and close the storage backend.

        Each step logs how long it took (debug); one that takes longer than
        ``_STOP_STEP_WARN_S`` logs a warning naming it, and ``stopping_step``
        names the step under way, so a stop that hangs says where.
        """
        api_task = next((t for t in self.tasks if t.get_name() == "api"), None)
        loops = [t for t in self.tasks if t is not api_task]
        started = time.monotonic()
        # A stop during the start finds parts missing: the tasks of the start
        # that were created are stopped, whatever was not built is skipped.
        loops += [t for t in getattr(self, "_service_tasks", []) if t is not api_task and t not in loops]
        await self._stop_step("self-tests", self.self_tests.cancel())
        await self._stop_step("cancel loops", cancel_and_wait(loops))
        self.tasks = []
        await self._stop_step("release devices", self._release_on_stop())
        if api_task is not None:
            await self._stop_step("stop API", self._stop_api(api_task))
        if self._mqtt_publisher is not None:
            await self._stop_step("stop MQTT", self._mqtt_publisher.stop())
        # shared connections; the OCPP server frees its port
        await self._stop_step("shared connections", SharedPool.stop_all())
        if hasattr(self, "_storage"):
            await self._stop_step("storage", self._storage.stop())
        ha_client = getattr(getattr(self, "_build_ctx", None), "ha_client", None)
        if ha_client is not None:
            await self._stop_step("Home Assistant client", ha_client.close())
        self.stopping_step = None
        _log.info("Nornwatt stopped (%.1f s)", time.monotonic() - started)

    async def _release_on_stop(self) -> None:
        await self._release_devices(keep=await self._hold_for_restart())

    async def _stop_step(self, name: str, step: Coroutine[Any, Any, Any]) -> None:
        """Run one step of ``stop()`` and log how long it took."""
        self.stopping_step = name
        started = time.monotonic()
        try:
            await step
        finally:
            took = time.monotonic() - started
            if took > _STOP_STEP_WARN_S:
                _log.warning("Stopping: %s took %.1f s", name, took)
            else:
                _log.debug("Stopping: %s took %.2f s", name, took)

    async def _stop_api(self, task: asyncio.Task[None]) -> None:
        """Shut the API server down in order.

        Cancelling the task would leave uvicorn's lifespan task and the open
        requests (the UI's event streams) behind; the event loop then cancels
        them when it closes and uvicorn logs each one as an error.
        """
        server = self._api_server
        if server is None or task.done():
            task.cancel()
        else:
            self._api_stopping.set()  # ends the open event streams
            server.should_exit = True
            await self._api_shutdown.end_open_requests(_API_GRACE_S, streams=(MCP_PATH,))
        try:
            # On a timeout the task is cancelled, as before.
            await asyncio.wait_for(task, timeout=_API_SHUTDOWN_TIMEOUT_S + 5.0)
        except TimeoutError:
            _log.warning("API server did not shut down in time")
        except asyncio.CancelledError:
            if not task.cancelled():
                raise  # stop() itself was cancelled
        except Exception:  # noqa: BLE001 — shutting down anyway
            _log.debug("API server ended with an error", exc_info=True)
        self._api_server = None

    @property
    def restart_requested(self) -> bool:
        return self._restart_requested

    @property
    def db_path(self) -> Path:
        return self._db_path

    def request_restart(self, delay_s: float = 0.5) -> None:
        """End ``run_forever`` normally (devices released, data stored) so
        that ``__main__`` starts the process again.  After *delay_s*: the
        response of the request that asked for it goes out first."""
        self._restart_requested = True
        _log.info("Restart requested")
        task = self._main_task
        if task is not None and not task.done():
            asyncio.get_running_loop().call_later(delay_s, task.cancel)

    async def run_forever(self) -> None:
        """Start and block until a task ends (e.g. cancelled by SIGINT)."""
        self._main_task = asyncio.current_task()
        try:
            # A stop signal while starting ends in ``stop()`` as well: devices
            # already taken over are released and collected data is stored.
            await self.start()
            while True:
                tasks = list(self.tasks)
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if self._reloading or tasks != self.tasks:
                    # reload_config() replaced the runtime loops.
                    async with self._reload_lock:
                        continue
                for task in tasks:
                    if task.done():
                        task.result()  # a loop must never end: raise what ended it
                break
        except asyncio.CancelledError:
            pass
        finally:
            await self.stop()

    # ------------------------------------------------------------------
    # Config reload at runtime
    # ------------------------------------------------------------------

    @property
    def config_path(self) -> Path:
        return self._config_path

    @property
    def loaded_config_text(self) -> str:
        """The config file content the running configuration was built from."""
        return self._config_text

    def running_config(self) -> AppConfig | None:
        """The configuration that is running (None before the first one)."""
        return getattr(self, "_cfg", None)

    def running_devices(self) -> dict[str, DeviceSpec]:
        """The device specs of the running configuration (incl. imported ones)."""
        return self._cfg.devices

    def ha_client(self) -> HAClient | None:
        return self._build_ctx.ha_client

    async def check_config_text(self, text: str) -> AppConfig:
        """Parse and fully validate *text* as config file content, exactly as
        a start with it would.  Raises ``DeviceConfigError`` (or another
        exception for problems outside ``devices:``); changes nothing."""
        return await check_config_text(
            self._config_path, text, self._build_ctx.ha_client, self._build_ctx.data_dir)

    async def reload_config(self, *, running: bool = False,
                            move: tuple[str, str] | None = None) -> None:
        """Apply the config file without restarting the process.

        *running*: apply the running configuration again instead of the file
        (the Energy dashboard changed; an edit of the file that is not applied
        yet stays so).

        The file is validated first; an invalid file changes nothing.  Then
        the polling, planning and control loops are stopped, every component
        built from the configuration is rebuilt (connections that are still
        needed stay open) and the loops start again — the same sequence as a
        restart, in a few seconds, with the API and the database staying up.
        Stored data (plans, sessions, learned models, savings) is keyed by
        device id and is picked up again.

        *move*: ``(old, new)`` — the data of device *old* moves to *new* while
        nothing runs (``server/app/device_ids``); when the move fails the
        previous configuration runs again and the error is raised.

        Not applied by a reload: ``server.port``, ``server.api_token`` /
        ``trusted_hosts`` — they need a restart.
        """
        async with self._reload_lock:
            if running:
                text = self._config_text
            else:
                text = self._config_path.read_text() if self._config_path.exists() else ""
            was_broken = bool(self._config_problems)
            try:
                await self.check_config_text(text)
                cfg = YamlConfigLoader(self._config_path).load_text(text)
            except Exception as exc:
                if was_broken:
                    # Nothing runs that the file could break: just show the
                    # problems of the file as it is now.
                    self._config_text = text
                    self._set_config_problems(problems_of(exc))
                raise
            previous_text, previous_ctx = self._config_text, self._build_ctx
            self._reloading = True
            try:
                await self._stop_runtime()
                try:
                    if move is not None:
                        await self._move_device_data(*move)
                    self._config_problems = []
                    await self._build_runtime(cfg, previous_ctx)
                    self._config_text = text
                except Exception as exc:
                    _log.exception("Config reload failed — going back to the previous configuration")
                    await self._close_devices()
                    if was_broken:
                        self._config_text = text
                        await self._enter_config_needed(problems_of(exc))
                    else:
                        await self._build_runtime(
                            YamlConfigLoader(self._config_path).load_text(previous_text), previous_ctx
                        )
                    raise
                finally:
                    self._start_loops()
            finally:
                self._reloading = False
            if was_broken:
                _log.info("Configuration fixed — planning and control start")
            _log.info("Configuration reloaded: %d devices", len(self._registry))

    async def _stop_runtime(self) -> None:
        """Stop the loops and everything built from the configuration."""
        await self.self_tests.cancel()
        await cancel_and_wait(self._runtime_tasks)
        # Let a plan run that is in flight finish on the old runtime.
        deadline = time.monotonic() + 120.0
        while self._plan_active_count and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        # The fallback configuration (configuration needed) tracks nothing,
        # so it must not overwrite the stored savings state.
        if not self._config_problems:
            try:
                async with self._storage.batch():
                    for pid, tracker in self._trackers().items():
                        await self._storage.save_savings_state(tracker.state.to_dict(), profile=pid)
                await self._save_projected_state()
            except Exception as exc:  # noqa: BLE001
                _log.warning("Could not save the savings state before the reload: %s", exc)
            await self._save_power_meter()
        if self._mqtt_publisher is not None:
            await self._mqtt_publisher.stop()
            self._mqtt_publisher = None
        await self._release_devices(keep=await self._hold_for_restart())
        await self._close_devices()

    async def _reload_quietly(self) -> None:
        try:
            await self.reload_config()
        except Exception as exc:  # noqa: BLE001 — the next start picks it up
            _log.warning("Reload for a newly known power while on failed: %s", exc)

    # ------------------------------------------------------------------
    # REST API
    # ------------------------------------------------------------------

    def _build_api(self) -> FastAPI:
        """Build the FastAPI application exposing live server state."""
        mcp_holder: list = []

        @contextlib.asynccontextmanager
        async def lifespan(_app: FastAPI):
            # The MCP endpoint's session manager must run for the app's lifetime.
            async with contextlib.AsyncExitStack() as stack:
                for mcp in mcp_holder:
                    await stack.enter_async_context(mcp.session_manager.run())
                yield

        api = FastAPI(title="Nornwatt", version=version_label(), lifespan=lifespan,
                      default_response_class=NeutralJSONResponse)
        mount_status_api(api, self)
        mount_plan_api(api, self)
        mount_savings_api(api, self)
        mount_history_api(api, self)

        # ── Configuration editor (server/config_api.py) ────────────────
        mount_config_api(api, self)
        # ── Calendar sources of day types (server/calendars.py) ─────────
        mount_calendar_api(api, self)

        # ── Support bundles (server/support_api.py) ─────────────────────
        mount_support_api(api, self)
        # ── Export / import of the whole installation (server/backup_api.py)
        mount_backup_api(api, self)

        # ── Device self-test (server/self_test_api.py) ──────────────────
        mount_self_test_api(api, self)
        mount_vehicles_api(api, self)

        # ── Static frontend (registered last so API routes take priority) ──────
        # The web UI is built with Vite (``npm run build`` in ``frontend/``) into
        # ``nornwatt/frontend/`` inside this package, which is where both
        # a dev checkout and an installed wheel find it.  index.html is served at
        # ``/`` and refers to everything else by relative URL, so the UI works
        # unchanged behind Home Assistant ingress.
        _fe = Path(__file__).resolve().parent.parent / "frontend"
        if (_fe / "index.html").exists():
            from fastapi.responses import FileResponse
            from starlette.middleware.base import BaseHTTPMiddleware

            class _UiCacheMiddleware(BaseHTTPMiddleware):
                async def dispatch(self, request, call_next):
                    response = await call_next(request)
                    if request.url.path.startswith("/assets/"):
                        # Built files carry a content hash in their name.
                        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
                    return response

            api.add_middleware(_UiCacheMiddleware)
            api.mount("/assets", StaticFiles(directory=str(_fe / "assets")), name="assets")

            @api.get("/")
            async def serve_ui() -> FileResponse:
                # Never cached: it names the current build's files.
                return FileResponse(str(_fe / "index.html"), headers={"Cache-Control": "no-store"})

            @api.get("/favicon.svg", include_in_schema=False)
            async def serve_favicon() -> FileResponse:
                return FileResponse(str(_fe / "favicon.svg"))
        else:
            @api.get("/", response_class=HTMLResponse)
            async def serve_ui_missing() -> str:
                return (
                    "<h1>The web UI is not built.</h1>"
                    "<p>Run <code>npm ci &amp;&amp; npm run build</code> in <code>frontend/</code> "
                    "and restart Nornwatt. The API works without it.</p>"
                )

        # Read-only MCP endpoint (POST /mcp) for debugging tools.
        mcp_holder.append(mount_mcp_server(api))

        # Large JSON (plan, learned models, history) compresses ~10x. Server-sent
        # events (text/event-stream) are never compressed by this middleware.
        api.add_middleware(GZipMiddleware, minimum_size=2048)

        # Outermost: guards everything not coming through HA ingress.
        token = os.environ.get("NORNWATT_API_TOKEN") or self._cfg.server.get("api_token")
        api.add_middleware(
            ApiAccessMiddleware,
            token=str(token) if token else None,
            trusted_hosts=self._cfg.server.get("trusted_hosts") or DEFAULT_TRUSTED_HOSTS,
        )
        if token:
            _log.info("API: remote access needs the bearer token (read-only)")

        # Around everything: ends the open requests when the server stops.
        # (add_middleware builds its own instance, so wrap the built stack.)
        api.middleware_stack = self._api_shutdown = ShutdownMiddleware(api.build_middleware_stack())

        return api

    async def _api_task(self, port: int) -> None:
        """Run the FastAPI app under uvicorn, sharing the existing event loop."""
        config = uvicorn.Config(
            self._api, host="0.0.0.0", port=port, log_level="warning",
            # Requests still open after this are cancelled (see _stop_api).
            timeout_graceful_shutdown=_API_SHUTDOWN_TIMEOUT_S,
        )
        server = self._api_server = uvicorn.Server(config)
        # Keep uvicorn away from SIGINT/SIGTERM: __main__.py handles them, and
        # stop() shuts this server down.  Left alone, uvicorn takes the signal
        # too and raises it a second time when it has shut down, which would
        # cancel stop() half way.
        server.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]
        await server.serve()
