"""Application — main orchestrator for the Nornwatt platform.

Wires all platform components together and runs three concurrent async loops
(plus the fail-safe watchdog):

Polling loop (``poll_interval_s``, default 30 s)
    Reads current state from every registered device, persists it to the
    SQLite history store, and publishes ``DeviceStateEvent`` on the bus.
    After the very first tick it initialises the ``BatteryCostLedger`` from
    live SoC readings.

Planning loop (``plan_interval_s``, default 900 s)
    Runs on the slot grid, ``plan_lead_s`` (default 30 s) before a slot
    boundary, so each slot starts with a fresh plan (core/plan_schedule.py).
    Assembles an ``OptimizationContext`` from current device states, all
    forecast providers, and the tariff schedule, then runs the MILP
    optimizer and publishes a ``PlanUpdatedEvent``.  The ``ControlLoop``
    subscribes to this event and replaces its active plan immediately.

Control loop (``control_interval_s``, default 30 s)
    Builds a ``LiveSituation`` snapshot (grid power, current spot price,
    PV opportunity price, device states, elapsed dt) and calls
    ``ControlLoop.tick()``.  Each registered ``ControlContributor`` decides
    its desired setpoint; the loop sends commands and updates the ledger.

Fail-safe (core/failsafe.py)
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
import bisect
import contextlib
import dataclasses
import json
import logging
import os
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from datetime import time as dtime
from itertools import pairwise
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..assets.ev import (
    _FEASIBILITY_MARGIN,
    EvChargerContributor,
    EvChargingAsset,
    EvChargingGoal,
    EvDayOverride,
    EvWeeklyTarget,
    build_goal_from_parts,
    compute_wall_kwh,
    default_weekly_target,
)
from ..assets.fleet import VehicleFleet
from ..assets.loader import (
    CarDays,
    asset_zoneinfo,
    at_charger,
    build_journey,
    effective_day_target,
    journey_soc_pct,
    resolve_active_goals,
    upcoming_days,
    with_day_type,
)
from ..assets.threshold import ThresholdControlContributor
from ..config.migrate import migrate_document
from ..config.store import BACKUP_DIR, ConfigDocument, DeviceConfigStore, revision_of
from ..config.yaml import YamlConfigLoader, fallback_config
from ..core import restart_hold
from ..core.appearance import appearance_state, palette_payload
from ..core.baseline import BaselineInputs, is_baseline, taken_off
from ..core.calendar_source import parse_calendars
from ..core.change_gate import ChangeGate
from ..core.composition import compose, threshold_constraints
from ..core.config import AppConfig
from ..core.config_schema import SECTION_SCHEMAS
from ..core.control import (
    ControlLoop,
    LiveSituation,
    StorageControlContributor,
    surplus_opportunity_price,
)
from ..core.day_types import (
    AWAY,
    DAY_TYPE_LABELS,
    DAY_TYPES,
    TEMPLATE_MODES,
    CalendarMatch,
    DayTypeResolver,
    DayTypeTarget,
    car_owner,
    day_type_targets,
    expand_range,
    household_owner,
    parse_people,
    person_owner,
)
from ..core.device_model import (
    ACTIVE,
    OBSERVE,
    DeviceCategory,
    DeviceConfigError,
    DeviceSpec,
    Purpose,
    controlled_devices,
    device_purpose,
    parse_time_of_day,
)
from ..core.device_model import Capability as _Capability
from ..core.energy_flows import (
    BATTERY,
    EXPORT,
    GRID_PREFIX,
    HOUSEHOLD,
    SOLAR,
    FlowBucket,
    MeasuredLoad,
    summarize,
)
from ..core.event import DeviceStateEvent, EventBus, PlanUpdatedEvent
from ..core.execution_log import DeviceTick, ExecutionLog
from ..core.failsafe import (
    FailSafe,
    default_control_stuck_after_s,
    default_plan_stale_after_s,
)
from ..core.forecast import ForecastProvider, sum_forecasts
from ..core.forecast_archive import (
    FORECAST_ARCHIVE_KEEP_DAYS,
    forecast_hours,
    origin_day,
)
from ..core.grid_limit import GridLimit
from ..core.journeys import DAYS_AHEAD as JOURNEY_DAYS_AHEAD
from ..core.journeys import (
    DEFAULT_DEPARTURE,
    DEFAULT_KWH_PER_100KM,
    LOOK_BACK_DAYS,
    Consumption,
    JourneyEntry,
    away_dates,
    away_periods,
    find_journeys,
    plan_journey,
    valid_hhmm,
)
from ..core.journeys import consumption as journey_consumption
from ..core.ledger import BatteryCostLedger
from ..core.models import (
    Behaviour,
    DeviceState,
    EnergyPlan,
    ForecastPoint,
    ForecastQuantity,
    Measurement,
    StorageConstraints,
    TariffPoint,
    ThresholdConstraints,
    ev_current_mode,
    ev_step_mode,
    intent_display_mode,
)
from ..core.optimizer import OptimizationContext, SecondaryTariffLoad
from ..core.plan_schedule import aligned_plan_period, next_plan_run
from ..core.plugin_registry import BuildContext, SharedPool
from ..core.power_charge import (
    POWER_COMPONENT,
    PowerChargeContext,
    PowerChargeMeter,
    PowerCharges,
    interval_start,
    month_key,
    parse_power_charges,
    peak_from_history,
)
from ..core.price_curve import PriceCurveHistory, build_price_slots
from ..core.price_history import TariffPriceHistory, weekly_mean_estimates
from ..core.price_model import fit_tariff_mapping
from ..core.projection import ObservedProjection
from ..core.reason_time import render_reason
from ..core.registry import DeviceRegistry
from ..core.savings import (
    BASELINE_VERSION,
    BATTERIES,
    KINDS,
    PROFILE_REPAIR,
    SAVED_WINDOWS,
    DeviceLive,
    EvLive,
    LiveSample,
    SavingsState,
    SavingsTracker,
    day_ahead_window_end,
    open_by_group,
    open_by_kind,
    open_total,
    planned_saving,
    saved_days,
    saved_figures,
    saved_series,
    slot_start,
    window_start,
)
from ..core.savings import PV as PV_COMPONENT
from ..core.savings_bridge import bill_bridge
from ..core.savings_profiles import (
    BUILTIN,
    FIRST_ENTITY,
    FIRST_PROFILE,
    MAX_USER_PROFILES,
    NEEDS_PV,
    NEEDS_PV_REASON,
    USER,
    Profile,
    Resolved,
    Site,
    applicable_builtins,
    battery_timer_text,
    check_entity_id,
    check_settings,
    device_text,
    display_name,
    from_charger_params,
    level_figures,
    options_json,
    resolve,
    same_as_user,
)
from ..core.savings_rebuild import CHECKPOINT_KEEP, is_checkpoint
from ..core.tariff import TariffModel, direction_of, feed_in_price_now, feed_in_schedule
from ..core.tariff_resolution import (
    IMPORT,
    TariffResolution,
    tariff_direction,
    tariff_ids,
)
from ..core.thermal_model import ThermalModel
from ..core.topology import TopologyNode
from ..core.vehicles import MANUAL, ChargingSession, SessionChange
from ..loader.baseline import ensure_baseline
from ..loader.device_loader import (
    build,
    build_device_forecast_map,
    build_top_level_forecasts,
    make_build_context,
    validate_plugins,
)
from ..loader.energy_dashboard import import_energy_dashboard
from ..loader.forecast_config import effective_forecast_configs
from ..plugins import registry as plugin_registry
from ..plugins._homeassistant.client import HAClient
from ..plugins._ocpp import stop_central_systems
from ..plugins.milp_highs import MilpHigsOptimizer
from ..plugins.mqtt_publisher import (
    EvMqttPublisher,
    charging_mode_from_behaviour,
    select_discovery_devices,
)
from ..replay.inputs import PlanRecorder
from ..replay.inputs import compress as compress_inputs
from ..replay.inputs import decompress as decompress_inputs
from ..storage.sqlite import HISTORY_5M_RETENTION, SqliteStorageBackend
from ..version import version_info, version_label
from .alerting import AlertService
from .backup_api import mount_backup_api
from .calendars import CalendarSync, matches_changed, mount_calendar_api
from .config_api import mount_config_api
from .forecast_accuracy import build_forecast_accuracy
from .mcp_tools import mount_mcp_server
from .remote_access import DEFAULT_TRUSTED_HOSTS, MCP_PATH, ApiAccessMiddleware
from .self_test_api import SelfTestRunner, mount_self_test_api
from .shutdown import ShutdownMiddleware
from .support_api import mount_support_api
from .timeline import (
    NoDevices,
    UnknownDevice,
    booked_slots,
    build_group_timeline,
    build_house_timeline,
    build_timeline,
    next_change,
    plan_steps,
    planned_soc_at,
)
from .timeline import expected_json as _expected_json

_log = logging.getLogger(__name__)

# How often expired history rows are purged from SQLite.
_RETENTION_INTERVAL_S = 3600.0
# What devices that connect on their first read get to establish the
# connection before the first recorded poll (see _polling_loop).
_POLL_WARM_UP_S = 3.0
# Time one device gets to go back to its own operation (fail-safe release).
_RELEASE_TIMEOUT_S = 20.0
# How long open API requests get to finish when the server stops, before
# Nornwatt ends them (grace) and before uvicorn would cancel them (timeout).
_API_GRACE_S = 2.0
_API_SHUTDOWN_TIMEOUT_S = 5.0

# Shortest interval between two SoC pushes of one vehicle to its charger system.
# What a device does in the uncontrolled house of the savings accounting, as
# the Savings page says it next to the saving ("Without Nornwatt: …").
_BATTERY_BASELINE_TEXT = {
    "zone": "stores the PV surplus and covers the load at the meter it sits behind",
    "grid_connection": "stores the PV surplus and covers the load at the grid connection, "
                       "also loads on another tariff",
}


def _regulation_text(reg: Any) -> str:
    """What a battery leaves at its meter while regulating, for its baseline line."""
    if not reg:
        return ""
    parts = []
    if reg.discharge_import_w or reg.discharge_export_w:
        parts.append(f"covering the load {reg.discharge_import_w:.0f} W bought / "
                     f"{reg.discharge_export_w:.0f} W fed in")
    if reg.charge_import_w or reg.charge_export_w:
        parts.append(f"storing surplus {reg.charge_import_w:.0f} W bought / "
                     f"{reg.charge_export_w:.0f} W fed in")
    return "; like the real one it leaves a little at the meter (" + ", ".join(parts) + ")"


_SOC_PUSH_MIN_INTERVAL_S = 60.0

# A persisted shadow-site state older than this is discarded on startup: the
# unplanned site then restarts level with the real one instead of carrying a
# battery level from before the downtime.
_SAVINGS_STATE_MAX_AGE = timedelta(hours=1)


def _problems_of(exc: Exception) -> list[str]:
    """The config problems an exception stands for (one line each)."""
    if isinstance(exc, DeviceConfigError):
        return list(exc.errors) or ["invalid configuration"]
    return [str(exc) or type(exc).__name__]


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _grid_by_tariff(flows: dict[tuple[str, str], float], hours: float) -> dict[str, float]:
    """The grid energy of one bucket's *flows* (kWh) per tariff, as kW."""
    out: dict[str, float] = defaultdict(float)
    if hours > 0:
        for (source, _sink), kwh in flows.items():
            if source.startswith(GRID_PREFIX):
                out[source[len(GRID_PREFIX):]] += kwh / hours
    return {k: round(v, 4) for k, v in out.items()}


def _as_utc(ts: datetime) -> datetime:
    """Aware UTC datetime; a naive one is read as UTC."""
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)


def _savings_totals(rows: list[dict]) -> dict[str, Any]:
    """Sum savings slots (see ``SqliteStorageBackend.query_savings_slots``)."""
    real = sum(r["real_cost"] for r in rows)
    uncontrolled = sum(r["uncontrolled_cost"] for r in rows)
    components: dict[str, float] = {}
    for r in rows:
        for key, value in (r.get("components") or {}).items():
            components[key] = components.get(key, 0.0) + value
    return {
        "real": uncontrolled - real,
        "uncontrolled_cost": uncontrolled,
        "real_cost": real,
        "uncontrolled_bill": sum(r["uncontrolled_bill"] for r in rows),
        "real_bill": sum(r["real_bill"] for r in rows),
        "ev_saving": sum(r["ev_saving"] for r in rows),
        "real_wear": sum(r.get("real_wear_eur", 0.0) for r in rows),
        "uncontrolled_wear": sum(r.get("uncontrolled_wear_eur", 0.0) for r in rows),
        "components": components,
        "hours": sum(r["hours"] for r in rows),
    }


#: Component key the battery wear had of its own in savings slots and totals,
#: before it became part of the batteries' saving.  Still in stored day-ahead
#: plans and in slots recorded then (``_fold_wear``).
WEAR_COMPONENT = "battery_wear"


def _fold_wear(components: Mapping[str, float] | None) -> dict[str, float] | None:
    """*components* with a wear component of its own added to the batteries'."""
    if components is None or WEAR_COMPONENT not in components:
        return dict(components) if components is not None else None
    out = {k: v for k, v in components.items() if k != WEAR_COMPONENT}
    out[BATTERIES] = out.get(BATTERIES, 0.0) + components[WEAR_COMPONENT]
    return out


def _with_battery_wear(rows: list[dict], batteries: list[StorageConstraints]) -> list[dict]:
    """Battery wear of both houses on every savings slot.

    Each kWh stored costs ``degradation_cost_per_kwh`` (purchase price ×
    share of capacity lost over the rated cycles ÷ (cycle life × capacity)),
    as in the planner (whose planning margin is no cost and is not here).  Slots recorded now carry it
    already (``detail["wear"]``): the wear goes into the battery's savings
    ledger with the energy and is in the cost of the slot that uses that
    energy (``core/savings``).  For those the row only says how much of its
    cost is wear (``real_wear_eur`` / ``uncontrolled_wear_eur``).

    Older slots (an older ``BASELINE_VERSION``, beyond the 5-minute history
    a recompute reaches) have no ledger to rebuild: their wear is added here,
    in the slot that charged.  Per slot and house the charged energy is the
    positive part of the measured (real) or simulated battery energy; it is
    split over the batteries whose stored energy rose in the slot (else by
    charge power) and stored with each battery's charge efficiency.  The wear
    is added to each house's cost; the difference is part of the
    ``batteries`` component of the saving (what the batteries saved, net of
    what cycling them cost).  Rows are returned as new dicts."""
    wear_of = {sc.device_id: sc for sc in batteries if sc.degradation_cost_per_kwh > 0}
    out: list[dict] = []
    prev: dict | None = None
    for row in rows:
        booked = (row.get("detail") or {}).get("wear")
        if isinstance(booked, Mapping):
            out.append({**row, "real_wear_eur": float(booked.get("real") or 0.0),
                        "uncontrolled_wear_eur": float(booked.get("uncontrolled") or 0.0)})
            prev = row
            continue
        if not wear_of:
            out.append(row)
            prev = row
            continue
        detail = row.get("stored_detail") or {}
        prev_detail = (prev or {}).get("stored_detail") or {}
        wear: dict[str, float] = {}
        for house, key in (("real", "real_battery_kwh"), ("uncontrolled", "uncontrolled_battery_kwh")):
            charged = max(0.0, float(row.get(key) or 0.0))
            if charged <= 0:
                wear[house] = 0.0
                continue
            now_kwh, before = detail.get(house) or {}, prev_detail.get(house) or {}
            rise = {b: max(0.0, now_kwh.get(b, 0.0) - before.get(b, now_kwh.get(b, 0.0)))
                    for b in now_kwh if b in wear_of}
            if sum(rise.values()) <= 1e-9:
                rise = {b: sc.max_charge_kw for b, sc in wear_of.items()}
            total = sum(rise.values()) or 1.0
            wear[house] = sum(
                charged * share / total * wear_of[b].charge_efficiency * wear_of[b].degradation_cost_per_kwh
                for b, share in rise.items()
            )
        new = dict(row)
        if wear["real"] or wear["uncontrolled"]:
            new["real_cost"] = row["real_cost"] + wear["real"]
            new["uncontrolled_cost"] = row["uncontrolled_cost"] + wear["uncontrolled"]
            if "saving" in row:
                new["saving"] = row["saving"] + wear["uncontrolled"] - wear["real"]
            components = dict(row.get("components") or {})
            components[BATTERIES] = components.get(BATTERIES, 0.0) + wear["uncontrolled"] - wear["real"]
            new["components"] = components
        new["real_wear_eur"] = wear["real"]
        new["uncontrolled_wear_eur"] = wear["uncontrolled"]
        out.append(new)
        prev = row
    return out


def _per_hour(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Timeline points (``start``, ``end``, ``saved``, ``price``, ``held``)
    taken together per local hour: the saved line and what is held at its
    end, the mean price."""
    out: list[dict[str, Any]] = []
    prices: list[float] = []
    for p in points:
        hour = _bucket_start(p["start"], "hour")
        if out and out[-1]["hour"] == hour:
            q = out[-1]
        else:
            q = {"hour": hour}
            out.append(q)
            prices = []
        if p["price"] is not None:
            prices.append(p["price"])
        q.update(start=hour, end=p["end"], saved=p["saved"], held=p["held"],
                 price=sum(prices) / len(prices) if prices else None)
    for q in out:
        del q["hour"]
    return out


_BUCKETS = ("hour", "day", "week")
_SLOT_DETAIL_MAX_HOURS = 72


def _bucket_start(ts: datetime, bucket: str) -> datetime:
    """Local start of the hour / day / week (Monday) *ts* falls into."""
    local = ts.astimezone()
    if bucket == "hour":
        return local.replace(minute=0, second=0, microsecond=0)
    day = local.date()
    if bucket == "week":
        day -= timedelta(days=day.weekday())
    # A naive datetime is read as local time (correct across DST changes).
    return datetime(day.year, day.month, day.day).astimezone()


_FLOW_NODE_LABELS = {
    SOLAR: "Solar",
    BATTERY: "Batteries",
    EXPORT: "To the grid",
    HOUSEHOLD: "Household",
    Purpose.HEATING_COOLING.value: "Heating and cooling",
    Purpose.MOBILITY.value: "Cars",
}


@dataclasses.dataclass
class _TariffZone:
    """Devices assigned to a single tariff zone for market-price computation."""

    tariff_id: str
    meter_ids: list[str] = dataclasses.field(default_factory=list)
    """``meter`` devices that measure grid import for this circuit."""
    producer_ids: list[str] = dataclasses.field(default_factory=list)
    """``pv`` devices physically on this circuit."""
    storage_ids: list[str] = dataclasses.field(default_factory=list)
    """``battery`` devices physically on this circuit."""
    diff_minuend_id: str | None = None
    """For differential zones (e.g. heatpump = Z1 − Z2): the Z1 (minuend) device."""
    diff_subtrahend_id: str | None = None
    """For differential zones: the Z2 (subtrahend) device whose zone's market price
    is used for the feedback contribution when Z2 is exporting."""



# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────


def _learning_category(item: dict[str, Any]) -> str:
    """Learning-tab category of one ``/api/learned`` entry, one per learning
    method: ``consumption`` (daily energy of a consumer, regressed on
    temperature and day type, times an hourly shape), ``pv`` (the PV system
    learned from its production against past weather forecasts),
    ``thermal`` (devices kept between a min and a max: aquarium, fridge, AC)
    ``storage`` (battery round-trip efficiency from closed
    charge/discharge cycles), ``habits`` (a car's daily energy use,
    departure and arrival) and ``power`` (the power a battery or car takes
    and gives at each SoC) and ``switched`` (the power a switched load draws
    while on, from its plug's power sensor)."""
    return {"thermal": "thermal", "efficiency": "storage", "pv": "pv", "habits": "habits",
            "power_curve": "power", "on_power": "switched"}.get(
        item.get("kind", ""), "consumption"
    )


def _evening_json(evening: Any) -> dict[str, Any]:
    """An evening of ``core/driving_habits.likely_arrival`` for the API."""
    return {"at": evening.at.isoformat(), "soc_pct": evening.soc_pct,
            "probability": evening.probability}


def _local_at(day: date, hhmm: str, tz: Any) -> datetime:
    """*day* at ``HH:MM`` local time."""
    hh, _, mm = hhmm.partition(":")
    return datetime.combine(day, datetime.min.time(), tz).replace(hour=int(hh), minute=int(mm))


def _learned_device_id(item: dict[str, Any]) -> str:
    """The device a ``/api/learned`` entry belongs to (as the UI links it):
    its ``device_id``, else a consumption forecast's id without ``_forecast``."""
    return item.get("device_id") or str(item.get("id", "")).removesuffix("_forecast")


def _infer_effective_horizon(
    forecasts: dict[ForecastQuantity, list[ForecastPoint]],
    step_minutes: int,
    cap: timedelta,
) -> timedelta:
    """Cap the planning horizon at the shortest available live data forecast.

    Only PRICE and PV_GENERATION forecasts are used as limits — CONSUMPTION
    is typically a static profile that extends indefinitely, so including it
    would not reflect actual data availability.

    The horizon is clipped to the **minimum** last-timestamp across all
    available data sources.  If Tibber only has today's prices (e.g. tomorrow's
    not yet published), the optimizer stops there rather than running into a
    zero-padded tail that makes grid electricity appear free.
    """
    now = datetime.now(timezone.utc)
    limits: list[datetime] = []
    for quantity in (ForecastQuantity.PRICE, ForecastQuantity.PV_GENERATION):
        pts = forecasts.get(quantity, [])
        if pts:
            limits.append(max(p.timestamp for p in pts))
    latest = min(limits) if limits else now + cap
    raw_delta = latest - now
    capped = min(raw_delta, cap)
    step_td = timedelta(minutes=step_minutes)
    n_steps = max(1, int(capped.total_seconds() / step_td.total_seconds()))
    return step_td * n_steps


def _infer_outlook(
    forecasts: dict[ForecastQuantity, list[ForecastPoint]],
    horizon: timedelta,
    cap: timedelta,
    now: datetime | None = None,
) -> timedelta:
    """How far the outlook after *horizon* can reach: to the last price and
    the last PV forecast point (a site without a PV forecast: the last
    price), at most *cap*.  Zero when the data ends with the horizon."""
    now = now or datetime.now(UTC)
    limits = [
        max(p.timestamp for p in pts)
        for quantity in (ForecastQuantity.PRICE, ForecastQuantity.PV_GENERATION)
        if (pts := forecasts.get(quantity))
    ]
    if not forecasts.get(ForecastQuantity.PRICE):
        return timedelta(0)
    return max(timedelta(0), min(min(limits) - now - horizon, cap))


#: Window after the planning horizon whose PV surplus counts as refill.
_REFILL_WINDOW = timedelta(hours=24)


def _step_value(points: list[ForecastPoint], ts: datetime) -> float | None:
    """Value of a step series (each point holds until the next) at *ts*."""
    value = None
    for p in points:
        if p.timestamp > ts:
            break
        value = p.value
    return value


def _battery_refill_kwh(
    pv: list[ForecastPoint],
    consumption: list[ForecastPoint],
    start: datetime,
    batteries: list[StorageConstraints],
    window: timedelta = _REFILL_WINDOW,
    step: timedelta = timedelta(minutes=15),
) -> dict[str, float]:
    """Energy (kWh stored) each battery can take in from PV surplus in
    ``[start, start + window)``: per step the surplus (PV − consumption)
    is shared by charge power, capped at each battery's charge power and
    stored with its charge efficiency.  Empty when the PV forecast does not
    reach the end of the window (unknown, not zero)."""
    pv = sorted(pv, key=lambda p: p.timestamp)
    consumption = sorted(consumption, key=lambda p: p.timestamp)
    end = start + window
    if not pv or not batteries or pv[-1].timestamp < end - timedelta(hours=1):
        return {}
    total_charge = sum(sc.max_charge_kw for sc in batteries)
    if total_charge <= 0:
        return {}
    h = step.total_seconds() / 3600.0
    refill = {sc.device_id: 0.0 for sc in batteries}
    t = start
    while t < end:
        surplus = (_step_value(pv, t) or 0.0) - (_step_value(consumption, t) or 0.0)
        if surplus > 0:
            for sc in batteries:
                share = surplus * sc.max_charge_kw / total_charge
                refill[sc.device_id] += sc.stored_from_ac_kwh(min(share, sc.max_charge_kw) * h, h)
        t += step
    return {b: round(v, 3) for b, v in refill.items()}


def _extend_forecast_points_with_daily_repeat(
    points: list[ForecastPoint],
    horizon: timedelta,
) -> tuple[list[ForecastPoint], set[datetime]]:
    """Extend a forecast by repeating its latest day profile.

    Extension is capped to the smaller of:
    - one native prediction span (derived from source data), and
    - 48 hours.
    """
    if not points:
        return [], set()

    pts = sorted(points, key=lambda p: p.timestamp)
    if len(pts) < 2:
        return pts, set()

    diffs = [
        b.timestamp - a.timestamp
        for a, b in zip(pts, pts[1:])
        if b.timestamp > a.timestamp
    ]
    if not diffs:
        return pts, set()
    step = min(diffs)
    if step.total_seconds() <= 0:
        return pts, set()

    native_span = max(step, (pts[-1].timestamp - pts[0].timestamp) + step)
    extension_cap = min(native_span, timedelta(hours=48))
    if extension_cap <= timedelta(0):
        return pts, set()

    now = datetime.now(timezone.utc)
    target_end = min(now + horizon, pts[-1].timestamp + extension_cap)
    if pts[-1].timestamp >= target_end:
        return pts, set()

    tz = pts[-1].timestamp.tzinfo or timezone.utc
    by_day: dict[date, list[ForecastPoint]] = defaultdict(list)
    for p in pts:
        by_day[p.timestamp.astimezone(tz).date()].append(p)
    template_day = max(by_day.items(), key=lambda kv: (len(kv[1]), kv[0]))[0]
    template = by_day.get(template_day, [])
    template = sorted(template, key=lambda p: p.timestamp)
    if not template:
        return pts, set()

    def _tod_seconds(ts: datetime) -> int:
        lt = ts.astimezone(tz)
        return lt.hour * 3600 + lt.minute * 60 + lt.second

    template_by_tod = sorted(
        [(_tod_seconds(p.timestamp), float(p.value)) for p in template],
        key=lambda x: x[0],
    )
    first_sec = template_by_tod[0][0]
    last_sec = template_by_tod[-1][0]

    def _pv_value_for_tod(sec_of_day: int) -> float:
        # PV should be 0 outside the observed daylight window.
        if sec_of_day < first_sec or sec_of_day > last_sec:
            return 0.0
        prev_val = 0.0
        for sec, val in template_by_tod:
            if sec > sec_of_day:
                break
            prev_val = val
        return prev_val

    out = list(pts)
    estimated_ts: set[datetime] = set()
    cursor = pts[-1].timestamp + step
    while cursor <= target_end:
        sec = _tod_seconds(cursor)
        out.append(ForecastPoint(timestamp=cursor, value=_pv_value_for_tod(sec)))
        estimated_ts.add(cursor)
        cursor += step

    return out, estimated_ts


ESTIMATED_PRICE_WEIGHT = 0.5
"""How much of the template day's price swing an estimated price keeps: an
estimate is the template day's mean plus this share of its deviation.  A
guessed peak must not make the plan hold energy for a day and a half; the
published prices replace the estimates as soon as they arrive."""


def _extend_tariff_schedule_with_daily_repeat(
    schedule: list[TariffPoint],
    horizon: timedelta,
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> tuple[list[TariffPoint], set[datetime]]:
    """Extend a tariff schedule with estimated prices beyond the published ones.

    The template is the **most recent complete local day** of the schedule
    (at least 80 % of the fullest day's points): the latest known day
    pattern, the same all evening — counting days in UTC, or picking the day
    with the most points, made the template jump at local midnight (#158).
    An estimate keeps ``ESTIMATED_PRICE_WEIGHT`` of the template day's swing
    around its mean.

    Extension is capped to the smaller of:
    - one native prediction span (derived from source data), and
    - 48 hours.
    """
    if not schedule:
        return [], set()

    pts = sorted(schedule, key=lambda p: p.timestamp)
    if len(pts) < 2:
        return pts, set()

    diffs = [
        b.timestamp - a.timestamp
        for a, b in pairwise(pts)
        if b.timestamp > a.timestamp
    ]
    if not diffs:
        return pts, set()
    step = min(diffs)
    if step.total_seconds() <= 0:
        return pts, set()

    native_span = max(step, (pts[-1].timestamp - pts[0].timestamp) + step)
    extension_cap = min(native_span, timedelta(hours=48))
    if extension_cap <= timedelta(0):
        return pts, set()

    now = now or datetime.now(UTC)
    target_end = min(now + horizon, pts[-1].timestamp + extension_cap)
    if pts[-1].timestamp >= target_end:
        return pts, set()

    local = tz or datetime.now().astimezone().tzinfo or UTC
    by_day: dict[date, list[TariffPoint]] = defaultdict(list)
    for p in pts:
        by_day[p.timestamp.astimezone(local).date()].append(p)
    fullest = max(len(v) for v in by_day.values())
    template_day = max(d for d, v in by_day.items() if len(v) >= 0.8 * fullest)
    template = sorted(by_day[template_day], key=lambda p: p.timestamp)
    mean = sum(float(p.price_eur_per_kwh) for p in template) / len(template)

    def _tod_seconds(ts: datetime) -> int:
        lt = ts.astimezone(local)
        return lt.hour * 3600 + lt.minute * 60 + lt.second

    template_by_tod = sorted(
        [(_tod_seconds(p.timestamp), float(p.price_eur_per_kwh)) for p in template],
        key=lambda x: x[0],
    )

    def _estimate_for_tod(sec_of_day: int) -> float:
        _, value = min(
            template_by_tod,
            key=lambda it: min(abs(it[0] - sec_of_day), 86400 - abs(it[0] - sec_of_day)),
        )
        return mean + ESTIMATED_PRICE_WEIGHT * (value - mean)

    out = list(pts)
    estimated_ts: set[datetime] = set()
    cursor = pts[-1].timestamp + step
    while cursor <= target_end:
        out.append(TariffPoint(timestamp=cursor, price_eur_per_kwh=_estimate_for_tod(_tod_seconds(cursor))))
        estimated_ts.add(cursor)
        cursor += step

    return out, estimated_ts


def _estimated_price_caution(opt: Mapping[str, Any]) -> float:
    """The optimizer's ``estimated_price_caution`` (its default when not set)."""
    value = opt.get("estimated_price_caution")
    if value is None:
        value = SECTION_SCHEMAS["optimizer"].fields["estimated_price_caution"].default
    return float(value)


def _extend_tariff_schedule_with_spot_forecast(
    schedule: list[TariffPoint],
    curve: Any,
    horizon: timedelta,
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
    band: dict[datetime, tuple[float, float]] | None = None,
) -> tuple[list[TariffPoint], set[datetime]] | None:
    """Extend a tariff schedule with prices estimated from a spot price forecast.

    *curve* is the ``SpotCurve`` of a ``learned_price`` forecast: the
    published spot prices of the last days and the estimates after them.  The
    relation between the tariff's published prices and the spot price
    (``core.price_model.fit_tariff_mapping``: a factor and an offset per time
    of day, exact for spot + fees + VAT) is applied to the spot prices after
    the tariff's last published one.

    Returns None when the tariff does not follow this spot price or the
    forecast does not continue the schedule; the caller then repeats the last
    day (``_extend_tariff_schedule_with_daily_repeat``).

    *band*, when given, is filled with ``timestamp → (low, high)`` for the
    estimates that come with an uncertainty band (the range 80 % of the
    model's errors stayed in), as tariff prices.
    """
    pts = sorted(schedule, key=lambda p: p.timestamp)
    diffs = [b.timestamp - a.timestamp for a, b in pairwise(pts) if b.timestamp > a.timestamp]
    if not diffs:
        return None
    step = min(diffs)
    quarter = timedelta(minutes=15)
    if step < quarter or step % quarter:
        return None
    local = tz or datetime.now().astimezone().tzinfo or UTC
    spot_by_ts: dict[datetime, float] = {e.timestamp: e.price for e in curve.estimates}
    spot_by_ts.update(curve.published)       # a published spot price wins over its estimate
    band_by_ts = {e.timestamp: (e.low, e.high) for e in curve.estimates
                  if e.low is not None and e.high is not None and e.timestamp not in curve.published}

    def spot_at(ts: datetime) -> float | None:
        """Mean spot price of the tariff slot starting at *ts*."""
        values = [spot_by_ts.get(ts + i * quarter) for i in range(step // quarter)]
        return None if any(v is None for v in values) else sum(values) / len(values)  # type: ignore[arg-type]

    def tod_s(ts: datetime) -> int:
        lt = ts.astimezone(local)
        return lt.hour * 3600 + lt.minute * 60

    pairs: list[tuple[int, float, float]] = []
    for p in pts:
        spot = spot_at(p.timestamp) if p.timestamp in curve.published else None
        if spot is not None:
            pairs.append((tod_s(p.timestamp), spot, float(p.price_eur_per_kwh)))
    mapping = fit_tariff_mapping(pairs)
    if mapping is None:
        return None

    now = now or datetime.now(UTC)
    target_end = now + horizon
    out = list(pts)
    estimated_ts: set[datetime] = set()
    cursor = pts[-1].timestamp + step
    while cursor <= target_end:
        spot = spot_at(cursor)
        if spot is None:
            break
        out.append(TariffPoint(timestamp=cursor,
                               price_eur_per_kwh=mapping.apply(spot, tod_s(cursor))))
        estimated_ts.add(cursor)
        edges = [band_by_ts.get(cursor + i * quarter) for i in range(step // quarter)]
        if band is not None and all(e is not None for e in edges):
            band[cursor] = (
                mapping.apply(sum(e[0] for e in edges) / len(edges), tod_s(cursor)),  # type: ignore[index]
                mapping.apply(sum(e[1] for e in edges) / len(edges), tod_s(cursor)),  # type: ignore[index]
            )
        cursor += step
    return (out, estimated_ts) if estimated_ts else None


async def _collect_forecasts(
    providers: list[ForecastProvider],
    horizon: timedelta,
) -> dict[ForecastQuantity, list[ForecastPoint]]:
    """Call every provider and group points by quantity.

    Multiple providers for the same quantity (e.g. several consumption
    profiles for different devices) are summed (``sum_forecasts``: each
    provider holds its value until its next point, so a provider with
    15-minute points adds up with hourly ones) into one point per timestamp
    per quantity.
    """
    series: dict[ForecastQuantity, list[list[ForecastPoint]]] = {}
    for provider in providers:
        try:
            pts = await provider.get_forecast(horizon)
            series.setdefault(provider.quantity, []).append(list(pts))
        except Exception as exc:  # noqa: BLE001
            _log.warning("Forecast provider %r failed: %s", getattr(provider, "quantity", "?"), exc)

    return {q: sum_forecasts(parts) for q, parts in series.items()}


async def _virtual_forecast_power_w(spec: DeviceSpec | None, provider: Any) -> float | None:
    """Return forecast power in watts for virtual generic consumers.

    *provider* is the device's forecast provider (static profile, learned …).
    """
    if spec is None or spec.type != "generic_consumer" or provider is None:
        return None
    try:
        pts = await provider.get_forecast(timedelta(hours=1))
        if not pts:
            return None
        # First point is the current hour bucket.
        return float(pts[0].value) * 1000.0
    except Exception as exc:  # noqa: BLE001
        _log.debug("Could not compute virtual forecast power: %s", exc)
        return None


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


class ProfileBody(BaseModel):
    """A new user comparison profile (core/savings_profiles)."""

    name: str = ""
    entity_id: str = ""
    settings: dict[str, Any] = {}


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


class Application:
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
        self._bus: EventBus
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
        # Comparison profiles (core/savings_profiles): those recorded, in the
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
        self._threshold_contributors: list[ThresholdControlContributor] = []
        self._ev_weekly_plans: dict[str, dict[int, EvWeeklyTarget]] = {}
        self._ev_day_overrides: dict[str, dict[date, EvDayOverride]] = {}
        # Day types (core/day_types): people of the config, entries by hand,
        # and each car's charge-target template per day type.
        self._day_types = DayTypeResolver()
        # Day types from Home Assistant calendars (server/calendars.py).
        self._calendar_sync = CalendarSync(self)
        self._ev_day_type_targets: dict[str, dict[str, DayTypeTarget]] = {}
        # What the user entered for each car's journeys (core/journeys).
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
        self._api_shutdown: ShutdownMiddleware | None = None
        # Config reload at runtime (reload_config).
        self._config_text = ""
        self._reload_lock = asyncio.Lock()
        self._reloading = False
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
        await self._alerts.restore()

        try:
            await self._build_runtime(cfg)
        except Exception as exc:  # a config problem must not stop the process
            if self._config_problems:
                raise  # the fallback itself failed: a bug, not a config mistake
            _log.exception("Could not build the configuration")
            await self._enter_config_needed(_problems_of(exc))

        # API + loops.  The API and the history maintenance run for the whole
        # process lifetime; the other loops belong to the runtime and are
        # restarted by reload_config().
        self._api = self._build_api()
        port = int(os.environ.get("NORNWATT_PORT", "") or self._cfg.server.get("port", 8088))
        _log.info("API listening on http://0.0.0.0:%d", port)
        _log.info("Web UI available at http://localhost:%d", port)
        self._service_tasks = [
            asyncio.create_task(self._api_task(port), name="api"),
            asyncio.create_task(self._retention_loop(), name="retention"),
            asyncio.create_task(self._alerts.loop(), name="alerts"),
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
            cfg = YamlConfigLoader(self._config_path).load_text(text)
            validate_plugins(cfg.devices, cfg.tariffs)
        except Exception as exc:  # noqa: BLE001 — never stop on a config mistake
            self._set_config_problems(_problems_of(exc))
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
            _log.warning("config.yaml uses the old tariff form and could not be rewritten "
                         "(it is read as the new form anyway): %s", exc)
            return
        _log.warning(
            "config.yaml was migrated to separate purchase and feed-in tariffs (the previous "
            "file is in %s/):\n  - %s", BACKUP_DIR, "\n  - ".join(notes))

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
            "homeassistant": (
                None if ha is None else
                {"source": "supervisor", "label": "Home Assistant (this installation)"}
                if ha.supervisor else {"source": "config", "label": ha.url}
            ),
        }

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
        log_level = str(os.environ.get("LOG_LEVEL") or self._cfg.logging.get("level", "INFO")).upper()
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
        self._plan_interval_s = float(ctl.get("plan_interval_s", 900))
        self._plan_lead_s = float(ctl.get("plan_lead_s", 30))
        self._control_interval_s = float(ctl.get("control_interval_s", 30))
        self._poll_interval_s = float(ctl.get("poll_interval_s", self._control_interval_s))
        self._dry_run = bool(ctl.get("dry_run", False)) or os.environ.get("NORNWATT_DRY_RUN", "") == "1"
        self._observed = self._observed_devices()
        # Safety buffer for the EV missed-deadline feasibility check — see
        # build_goal_from_parts. 1.2 = require 20% more time than the bare
        # minimum before declaring a deadline still reachable.
        self._ev_feasibility_margin = float(ctl.get("ev_feasibility_margin", _FEASIBILITY_MARGIN))
        # Measurements / ledger history older than this are purged.  The
        # history API serves at most 7 days, so keep one extra day of slack.
        self._history_retention = timedelta(
            days=float(self._cfg.server.get("history_retention_days", 8))
        )
        horizon_h = int(opt.get("horizon_hours", 24))
        self._horizon = timedelta(hours=horizon_h)
        # Days after the plan that are planned along in coarse steps, as far
        # as a spot price forecast and the PV forecast reach (#110).  0 = none.
        self._outlook = timedelta(hours=max(0.0, float(opt.get("outlook_hours", 120))))
        # How far prices and forecasts are asked for.
        self._forecast_span = self._horizon + self._outlook

        # 2 — Build devices / tariffs / topology (shared connection pool)
        SharedPool.begin_build()
        ctx = make_build_context(self._cfg, previous)
        if ctx.modbus_pool is not None:
            ctx.modbus_pool.begin_build()
        # Plugins that keep state across restarts (fitted forecast models)
        # store it next to the database.
        ctx.data_dir = self._db_path.parent
        self._build_ctx = ctx
        # Consumers of the HA Energy dashboard (opt-in) join the configured
        # devices before anything is built from them.
        await import_energy_dashboard(self._cfg, ctx.ha_client, ctx.data_dir)
        # The household baseline is built in (loader/baseline); its forecast
        # is learned from the history kept here.
        self._baseline_id = ensure_baseline(self._cfg)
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
        self._bus = EventBus()

        # 6 — Storage constraints + optimizer
        # Composition: optimizer / control inputs from the device list.
        # The power while on of each measuring switch, learned from its
        # power sensor (plugins/learned/on_power): composed into the thermal
        # loads in place of the configured value once it is in use.
        from ..plugins.learned.on_power import build_on_power_learners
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
            "outlook_step_minutes": int(opt.get("outlook_step_minutes", 60)),
            "estimated_price_caution": _estimated_price_caution(opt),
        }
        self._optimizer = MilpHigsOptimizer(
            step_minutes=int(opt.get("step_minutes", 60)),
            precision=float(opt.get("precision", 0.5)),
            **outlook_settings,
        )
        # Coarse-but-instant optimizer for the first pass after startup:
        # publishes a plan within ~a second so the UI is never empty while
        # the configured-precision solve runs.
        self._fast_optimizer = MilpHigsOptimizer(
            step_minutes=int(opt.get("step_minutes", 60)),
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
        # hangs (core/failsafe.py).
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
        # houses, one per comparison profile (core/savings.py,
        # core/savings_profiles.py).
        await self._setup_profiles()
        charger_baselines = self._savings._chargers
        # Projected savings: the same accounting for the house in which the
        # observed devices follow the control loop (core/projection.py).
        projected_state = await self._load_projected_state()
        self._projection = ObservedProjection(
            self._storage_constraints, self._threshold_constraints,
            state=projected_state.get("projection"),
        )
        self._projected_savings = SavingsTracker(
            self._storage_constraints,
            step_minutes=self._optimizer._step_min,
            state=SavingsState.from_dict(projected_state["tracker"])
            if projected_state.get("tracker") else None,
            devices=self._threshold_constraints,
            power_charges=self._power_charges,
            chargers=charger_baselines,
        )
        # Plan fidelity: what the control loop did with each slot's intent.
        self._execution_log = ExecutionLog(step_minutes=self._optimizer._step_min)

        # 7c — Thermal loads (threshold control) + contributors
        self._threshold_contributors = [
            ThresholdControlContributor(tc) for tc in self._threshold_constraints
        ]
        for contrib in self._threshold_contributors:
            self._control_loop.register_contributor(contrib)
        _log.info("Loaded %d thermal loads", len(self._threshold_constraints))
        # Learned thermal model per threshold device (plugins/learned/thermal).
        from ..plugins.learned.thermal import build_thermal_learners  # noqa: PLC0415
        self._thermal_learners = build_thermal_learners(
            self._threshold_constraints, self._cfg.devices,
            self._build_ctx.ha_client, self._build_ctx.data_dir,
        )
        if self._thermal_learners:
            _log.info("Learning thermal models for %s", ", ".join(self._thermal_learners))
        # Learned round-trip efficiency per battery (plugins/learned/efficiency).
        from ..plugins.learned.efficiency import build_efficiency_learners  # noqa: PLC0415
        self._efficiency_learners = build_efficiency_learners(
            self._storage_constraints, self._cfg.devices, self._storage,
            self._build_ctx.data_dir,
        )
        # Charge / discharge power by SoC per battery and car
        # (plugins/learned/power_curve, #203).
        from ..plugins.learned.power_curve import build_power_curve_learners
        self._power_curve_learners = build_power_curve_learners(
            self._storage_constraints, self._cfg.devices, self._build_ctx.data_dir,
        )
        self._fleet.power_curves = self._vehicle_power_curve
        # Driving habits per car (plugins/learned/habits).
        from ..plugins.learned.habits import build_habits_learners
        self._habits_learners = build_habits_learners(
            self._cfg.devices, self._build_ctx.ha_client, self._storage,
            self._build_ctx.data_dir,
        )
        for vid, learner in self._habits_learners.items():
            learner.day_type_of = self._day_types.car_function(vid)
        # What each battery leaves at the meter while regulating
        # (plugins/learned/regulation), for the uncontrolled house.
        from ..plugins.learned.regulation import build_regulation_learners
        self._regulation_learners = build_regulation_learners(
            self._storage_constraints, self._build_ctx.data_dir,
        )
        for tracker in self._savings_trackers():
            tracker.set_batteries(self._planning_storage_constraints())
        # Past data from Home Assistant per device (core/history_import).
        from ..core.history_import import BaselineHistoryImporter, HistoryImporter  # noqa: PLC0415
        self._history_importers = {
            spec.id: (
                BaselineHistoryImporter(
                    spec.id, spec.history, self._build_ctx.ha_client, self._storage,
                    self._build_ctx.data_dir, {},  # its loads: _configure_baseline
                ) if is_baseline(spec) else HistoryImporter(
                    spec.id, spec.category.value, spec.history, self._build_ctx.ha_client,
                    self._storage, self._build_ctx.data_dir,
                )
            )
            for spec in self._cfg.devices.values()
            if spec.history and self._build_ctx.ha_client is not None and self._storage is not None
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
                ),
                # A dry run must not remove the real instance's entities.
                remove_stale_vehicles=not self._dry_run,
                chargers=[(cid, spec.display_name) for cid, spec in self._fleet.chargers.items()],
                on_select_charger=self.select_charger,
                on_set_guest_mode=lambda mode: self.set_guest_mode(None, mode),
                # A binary sensor per alert that can be raised (#67).
                alerts=self._alerts.catalog(),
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

        async def _on_plan_updated(event: PlanUpdatedEvent) -> None:
            self._control_loop.update_plan(event.plan)
            self._display_plan = event.plan
            self._plan_seq += 1

        self._bus.subscribe(PlanUpdatedEvent, _on_plan_updated)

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
        if ctx.modbus_pool is not None:
            await ctx.modbus_pool.sweep()
        if previous is not None and previous.ha_client not in (None, ctx.ha_client):
            await previous.ha_client.close()

    async def stop(self) -> None:
        """Cancel all running tasks and close the storage backend."""
        api_task = next((t for t in self.tasks if t.get_name() == "api"), None)
        loops = [t for t in self.tasks if t is not api_task]
        await self.self_tests.cancel()
        for task in loops:
            task.cancel()
        if loops:
            await asyncio.gather(*loops, return_exceptions=True)
        self.tasks = []
        await self._release_devices(keep=await self._hold_for_restart())
        if api_task is not None:
            await self._stop_api(api_task)
        if self._mqtt_publisher is not None:
            await self._mqtt_publisher.stop()
        await stop_central_systems()  # the OCPP server: frees its port
        if hasattr(self, "_storage"):
            await self._storage.stop()
        ha_client = getattr(getattr(self, "_build_ctx", None), "ha_client", None)
        if ha_client is not None:
            await ha_client.close()
        _log.info("Nornwatt stopped")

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
        await self.start()
        try:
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

    def running_devices(self) -> dict[str, DeviceSpec]:
        """The device specs of the running configuration (incl. imported ones)."""
        return self._cfg.devices

    def ha_client(self) -> HAClient | None:
        return self._build_ctx.ha_client

    async def check_config_text(self, text: str) -> AppConfig:
        """Parse and fully validate *text* as config file content, exactly as
        a start with it would.  Raises ``DeviceConfigError`` (or another
        exception for problems outside ``devices:``); changes nothing."""
        cfg = YamlConfigLoader(self._config_path).load_text(text)
        await import_energy_dashboard(cfg, self._build_ctx.ha_client, self._build_ctx.data_dir)
        ensure_baseline(cfg)
        validate_plugins(cfg.devices, cfg.tariffs)
        return cfg

    async def reload_config(self) -> None:
        """Apply the config file without restarting the process.

        The file is validated first; an invalid file changes nothing.  Then
        the polling, planning and control loops are stopped, every component
        built from the configuration is rebuilt (connections that are still
        needed stay open) and the loops start again — the same sequence as a
        restart, in a few seconds, with the API and the database staying up.
        Stored data (plans, sessions, learned models, savings) is keyed by
        device id and is picked up again.

        Not applied by a reload: ``server.port``, ``server.api_token`` /
        ``trusted_hosts`` — they need a restart.
        """
        async with self._reload_lock:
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
                    self._set_config_problems(_problems_of(exc))
                raise
            previous_text, previous_ctx = self._config_text, self._build_ctx
            self._reloading = True
            try:
                await self._stop_runtime()
                try:
                    self._config_problems = []
                    await self._build_runtime(cfg, previous_ctx)
                    self._config_text = text
                except Exception as exc:
                    _log.exception("Config reload failed — going back to the previous configuration")
                    await self._close_devices()
                    if was_broken:
                        self._config_text = text
                        await self._enter_config_needed(_problems_of(exc))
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
        for task in self._runtime_tasks:
            task.cancel()
        await asyncio.gather(*self._runtime_tasks, return_exceptions=True)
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

    async def _release_devices(self, keep: set[str] | frozenset[str] = frozenset()) -> None:
        """Hand every controlled device back to its own operation (each
        device's ``release()``) — at start, reload and stop, and when the
        fail-safe sees a stale plan or a stuck control loop, so a forced
        charge, a stopped wallbox or a switched-off cooler never outlives the
        control that commanded it.  Each device gets ``_RELEASE_TIMEOUT_S``;
        one that hangs or fails does not keep the others from being
        released.  Not in dry-run.  Devices in observe mode are left alone:
        they run on their own logic, which a release could change (e.g. a
        charge mode the user set) — they are released once, when switched
        to observe (``set_device_control``).  *keep*: the switches of
        threshold devices a planned restart leaves as they are
        (``core/restart_hold``)."""
        if getattr(self, "_dry_run", True) or not hasattr(self, "_registry"):
            return
        hands_off = self._hands_off_devices() | set(keep)
        await asyncio.gather(*(
            self._release_device(d) for d in self._registry.all() if d.device_id not in hands_off
        ))

    def _restart_hold_path(self) -> Path | None:
        data_dir = getattr(getattr(self, "_build_ctx", None), "data_dir", None)
        return Path(data_dir) / restart_hold.FILE if data_dir else None

    async def _hold_for_restart(self) -> set[str]:
        """At a planned stop (stop, reload): the switches of threshold devices
        to leave as they are, because the value stays within the thresholds
        for ``restart_hold.GRACE`` in the state the device is in.  They are
        stored with the stop time for the next start (``_take_restart_hold``).
        Not in dry-run."""
        if getattr(self, "_dry_run", True) or not hasattr(self, "_registry"):
            return set()
        held: dict[str, dict[str, Any]] = {}
        learners = getattr(self, "_thermal_learners", {}) or {}
        for contrib in getattr(self, "_threshold_contributors", []) or []:
            tc = contrib.constraints
            device = self._registry.get(tc.device_id)
            switch_id = getattr(device, "switch_id", None)
            switch = self._registry.get(switch_id) if switch_id else None
            if switch is None or getattr(switch, "category", None) != DeviceCategory.SWITCH:
                continue
            try:
                state = await asyncio.wait_for(device.get_state(), _RELEASE_TIMEOUT_S)
            except Exception as exc:  # noqa: BLE001 — then it is released as before
                _log.info("%s: no state at the stop (%s) — released", tc.device_id, exc)
                continue
            value = state.extra.get("measured_value") if state.available else None
            if value is None or state.power_w is None:
                continue
            running = state.power_w > tc.rated_power_kw * 500.0
            learner = learners.get(tc.device_id)
            model = learner.model() if learner is not None else ThermalModel.from_constraints(tc)
            if not restart_hold.stays_in_band(tc, model, float(value), running):
                continue
            since = contrib.state_since()
            held[str(switch_id)] = {
                "device_id": tc.device_id,
                "running": running,
                "since": since[1].isoformat() if since is not None and since[0] == running else None,
            }
        now = datetime.now(UTC)
        self._restart_hold = (now, held)
        if (path := self._restart_hold_path()) is not None:
            restart_hold.save(path, now, held)
        if held:
            _log.info("Planned restart: %s left as %s for up to %s", ", ".join(held),
                      "/".join("on" if h["running"] else "off" for h in held.values()),
                      restart_hold.GRACE)
        return set(held)

    def _take_restart_hold(self) -> set[str]:
        """At the start of control: the switches a planned stop less than
        ``restart_hold.GRACE`` ago left as they were — not released, taken
        over by the first plan.  Their minimum run and off time counts on
        from the stopped process's switch."""
        now = datetime.now(UTC)
        path = self._restart_hold_path()
        if path is not None:
            held = restart_hold.take(path, now)
        else:
            stopped_at, held = getattr(self, "_restart_hold", (None, {}))
            if stopped_at is None or not timedelta(0) <= now - stopped_at <= restart_hold.GRACE:
                held = {}
        self._restart_hold = (None, {})
        contributors = {c.device_id: c for c in getattr(self, "_threshold_contributors", []) or []}
        for entry in held.values():
            contrib = contributors.get(entry.get("device_id"))
            if contrib is not None and entry.get("since"):
                contrib.seed(bool(entry.get("running")), datetime.fromisoformat(entry["since"]))
        if held:
            _log.info("Planned restart: taking over %s without releasing", ", ".join(held))
        return set(held)

    @staticmethod
    async def _release_device(device: Any) -> None:
        """``release()`` one device (if it has one), within ``_RELEASE_TIMEOUT_S``;
        a failure is logged."""
        release = getattr(device, "release", None)
        if release is None:
            return
        try:
            await asyncio.wait_for(release(), _RELEASE_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            _log.warning("Could not release device %r: no answer within %.0f s",
                         device.device_id, _RELEASE_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001
            _log.warning("Could not release device %r: %s", device.device_id, exc)

    # ------------------------------------------------------------------
    # Observe mode (control: observe, issue #134)
    # ------------------------------------------------------------------

    def _observed_devices(self) -> frozenset[str]:
        """Ids of the devices in observe mode (``DeviceSpec.observed``)."""
        return frozenset(d for d, spec in self._cfg.devices.items() if spec.observed)

    def _hands_off_devices(self) -> set[str]:
        """The observed devices and the devices they act through (the switch
        of an observed thermal load): nothing is sent to these."""
        observed = getattr(self, "_observed", frozenset())
        cfg = getattr(self, "_cfg", None)
        if not observed or cfg is None:
            return set()
        out = set(observed)
        for device_id in observed:
            spec = cfg.devices.get(device_id)
            if spec is not None and spec.controlled_by:
                out.add(spec.controlled_by)
        # A switch shared with a device that is controlled stays controlled.
        for device_id, spec in cfg.devices.items():
            if device_id not in observed and spec.controlled and spec.controlled_by:
                out.discard(spec.controlled_by)
        return out

    def control_modes(self) -> dict[str, str]:
        """``observe`` / ``active`` per device the control loop commands."""
        return {
            d: (OBSERVE if spec.observed else ACTIVE)
            for d, spec in self._cfg.devices.items() if spec.controlled
        }

    def control_targets(self, device_id: str) -> list[str]:
        """The controlled devices whose control acts on *device_id*, so its
        page can show their observe/active switch: the device itself when the
        control loop commands it; for a switch, the thermal loads it switches
        (``controlled_by``); for a car, the charger it is at, else the
        chargers it is the default vehicle of, else every charger."""
        spec = self._cfg.devices.get(device_id)
        if spec is None:
            return []
        if spec.controlled:
            return [device_id]
        out = [d for d, s in self._cfg.devices.items()
               if s.controlled and s.controlled_by == device_id]
        fleet = getattr(self, "_fleet", None)
        if spec.category is DeviceCategory.VEHICLE and fleet is not None:
            at = fleet.sessions.charger_of(device_id)
            chargers = [at] if at else [
                cid for cid, c in fleet.chargers.items()
                if c.params.get("default_vehicle") == device_id
            ] or list(fleet.chargers)
            out += [c for c in chargers if c not in out]
        return out

    def effective_control(self, device_id: str) -> str | None:
        """``observe`` when every control target of *device_id* is observed,
        ``active`` when one is controlled, ``None`` without targets."""
        modes = self.control_modes()
        targets = [modes[t] for t in self.control_targets(device_id) if t in modes]
        if not targets:
            return None
        return OBSERVE if all(m == OBSERVE for m in targets) else ACTIVE

    async def set_device_control(self, device_id: str, mode: str, config_text: str) -> None:
        """Switch one device between observe and active without a reload.

        *config_text* is config.yaml as just written with the new ``control:``
        (``config_api``); it becomes the running configuration's text.
        Active takes effect at the next control tick.  Observe releases the
        device (and the switch it acts through) at once, so it goes back to
        its own logic."""
        spec = self._cfg.devices.get(device_id)
        if spec is None or not spec.controlled:
            raise ValueError(f"{device_id!r} is not a device Nornwatt controls")
        before = self._hands_off_devices()
        self._cfg.devices[device_id] = dataclasses.replace(spec, control=mode)
        self._observed = self._observed_devices()
        self._config_text = config_text
        _log.info("Device %s: control %s", device_id,
                  "switched to observe — released to its own logic" if mode == OBSERVE
                  else "switched on — Nornwatt controls it from the next tick")
        if mode == OBSERVE and not self._dry_run:
            for did in sorted(self._hands_off_devices() - before):
                device = self._registry.get(did)
                if device is not None:
                    await self._release_device(device)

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

    # ------------------------------------------------------------------
    # EV charge-plan helpers
    # ------------------------------------------------------------------

    def _ev_asset(self, asset_id: str) -> EvChargingAsset | None:
        return next((a for a in self._ev_assets if a.asset_id == asset_id), None)

    async def _save_ev_weekly_plan(self, asset_id: str, entries: list[EvWeeklyTarget]) -> None:
        """Persist the weekly plan, mirror it to MQTT and trigger a re-plan."""
        await self._storage.set_ev_weekly_plan(asset_id, entries)
        self._ev_weekly_plans[asset_id] = {e.weekday: e for e in entries}
        _log.info("EV weekly plan saved: %r (%d enabled days)",
                  asset_id, sum(e.enabled for e in entries))
        if self._mqtt_publisher is not None:
            await self._mqtt_publisher.publish_weekly_plans(self._ev_weekly_plans)
        asyncio.create_task(self._run_plan())

    async def _set_ev_day_override(self, asset_id: str, override: EvDayOverride) -> None:
        await self._storage.set_ev_day_override(asset_id, override)
        self._ev_day_overrides.setdefault(asset_id, {})[override.date] = override

    async def _clear_ev_day_override(self, asset_id: str, day: date) -> None:
        await self._storage.clear_ev_day_override(asset_id, day)
        self._ev_day_overrides.get(asset_id, {}).pop(day, None)

    # -- day types (core/day_types) -------------------------------------

    def _car_days(self, asset_id: str, now: datetime | None = None) -> CarDays | None:
        """The car's day types and their target templates, its journeys and
        the periods it is away (``core/journeys``); None when nothing types
        its days (no people, no entries): it plans as before."""
        resolver = getattr(self, "_day_types", None)
        fn = resolver.car_function(asset_id) if resolver is not None else None
        if fn is None:
            return None
        cache: dict[date, Any] = {}

        def typed(day: date) -> Any:
            if day not in cache:
                cache[day] = fn(day)
            return cache[day]

        templates = day_type_targets(getattr(self, "_ev_day_type_targets", {}).get(asset_id))
        asset = next((a for a in getattr(self, "_ev_assets", []) if a.asset_id == asset_id), None)
        if asset is None:
            return CarDays(typed, templates)
        tz = asset_zoneinfo(asset)
        today = (now or datetime.now(UTC)).astimezone(tz).date()
        last = today + timedelta(days=JOURNEY_DAYS_AHEAD)
        usual_departure, usual_arrival = self._journey_times(asset_id)
        # A journey under way (departed before today) still makes the car
        # away until it is back; only the coming ones set a target.
        spans = find_journeys(typed, today, last, tz, under_way=True)
        if not spans and not any(
                (found := typed(today + timedelta(days=k))) is not None and found.type == AWAY
                for k in range(-LOOK_BACK_DAYS, JOURNEY_DAYS_AHEAD + LOOK_BACK_DAYS)):
            return CarDays(typed, templates)
        planned = {
            span.first: plan_journey(
                span, getattr(self, "_ev_journeys", {}).get(asset_id, {}).get(span.first),
                tz=tz, capacity_kwh=asset.capacity_kwh,
                reserve_soc_pct=self._reserve_soc_pct(asset_id),
                charge_limit_soc_pct=asset.charge_limit_soc_pct,
                consumption=self._journey_consumption(asset_id, today),
                usual_departure=usual_departure, usual_arrival=usual_arrival,
            )
            for span in spans
        }
        journeys = {day: j for day, j in planned.items() if day >= today}
        periods = away_periods(typed, planned.values(), today, last, tz,
                               usual_departure=usual_departure, usual_arrival=usual_arrival)
        return CarDays(typed, templates, journeys=journeys, away=periods,
                       away_days=frozenset(away_dates(periods, journeys)))

    def _journeys_json(
        self, asset: EvChargingAsset, soc_pct: float | None, now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """The car's journeys that have not departed yet, for the car page:
        the numbers of each target, which source decides the day (a day
        override comes first) and whether the target can be reached by the
        departure at the car's charging power from its SoC now."""
        now = now or datetime.now(UTC)
        days = self._car_days(asset.asset_id, now)
        if days is None:
            return []
        weekly = self._ev_weekly_plans.get(asset.asset_id, {})
        overrides = self._ev_day_overrides.get(asset.asset_id, {})
        out = []
        for day, journey in sorted(days.journeys.items()):
            if journey.departure <= now:
                continue
            item = journey.to_dict()
            found = effective_day_target(weekly, overrides, day, days)
            item["day_source"] = ("skip" if overrides.get(day) is not None and overrides[day].skip
                                  else found[2] if found is not None else "none")
            item["day_target_soc_pct"] = found[0] if found is not None else None
            target = journey.target_soc_pct
            if target is not None and soc_pct is not None and asset.capacity_kwh > 0:
                kwh = max(0.0, target - soc_pct) / 100.0 * asset.capacity_kwh
                hours = kwh / max(asset.max_charge_kw, 0.1)
                left = (journey.departure - now).total_seconds() / 3600.0
                item["reach"] = {"soc_pct": soc_pct, "kwh": round(kwh, 1),
                                 "hours_needed": round(hours, 1), "hours_left": round(left, 1),
                                 "max_charge_kw": asset.max_charge_kw,
                                 "reachable": hours <= left}
            else:
                item["reach"] = None
            out.append(item)
        return out

    def _reserve_soc_pct(self, asset_id: str) -> float:
        learner = getattr(self, "_habits_learners", {}).get(asset_id)
        return float(learner.reserve_soc_pct) if learner is not None else 20.0

    def _journey_settings(self, asset_id: str) -> dict[str, Any]:
        spec = self._fleet.vehicles.get(asset_id) if hasattr(self, "_fleet") else None
        return dict(((spec.params if spec is not None else None) or {}).get("habits_learning") or {})

    def _journey_consumption(self, asset_id: str, today: date) -> Consumption:
        """The consumption a journey of the car uses: its recent days, else
        all its learned days, else its setting."""
        learner = getattr(self, "_habits_learners", {}).get(asset_id)
        habits = learner.habits if learner is not None else None
        setting = float(self._journey_settings(asset_id).get("journey_kwh_per_100km")
                        or DEFAULT_KWH_PER_100KM)
        return journey_consumption(
            learner.recent_kwh_per_km(today) if learner is not None else None,
            habits.kwh_per_km if habits is not None else None, setting)

    def _journey_times(self, asset_id: str) -> tuple[Any, Any]:
        """A day's departure without an event time (the weekly target's
        time, else the learned departure, else the setting) and its learned
        arrival, for the car's journeys and away days."""
        weekly = getattr(self, "_ev_weekly_plans", {}).get(asset_id, {})
        learner = getattr(self, "_habits_learners", {}).get(asset_id)
        habits = learner.habits if learner is not None else None
        raw = self._journey_settings(asset_id).get("journey_departure")
        minute = parse_time_of_day(raw) if raw is not None else None
        setting = (f"{minute // 60:02d}:{minute % 60:02d}" if minute is not None
                   else DEFAULT_DEPARTURE)

        def departure(day: date) -> tuple[str, str]:
            wt = weekly.get(day.isoweekday())
            if wt is not None and wt.enabled:
                return wt.target_by, "weekly"
            habit = habits.weekdays.get(day.isoweekday()) if habits is not None else None
            if habit is not None and habit.departure:
                return habit.departure, "learned"
            return setting, "setting"

        def arrival(day: date) -> dtime | None:
            habit = habits.weekdays.get(day.isoweekday()) if habits is not None else None
            if habit is None or not habit.arrival:
                return None
            h, _, m = habit.arrival.partition(":")
            return dtime(int(h), int(m or 0))

        return departure, arrival

    async def _set_ev_journey(self, asset_id: str, day: date, entry: JourneyEntry | None) -> None:
        await self._storage.set_ev_journey(asset_id, day, entry)
        if entry is None or entry == JourneyEntry():
            self._ev_journeys.get(asset_id, {}).pop(day, None)
        else:
            self._ev_journeys.setdefault(asset_id, {})[day] = entry
        asyncio.create_task(self._run_plan())

    def _wire_day_classes(self) -> list[Any]:
        """Give every learned consumption forecast the household's day class
        (None without people or entries: it forecasts as before); returns
        those forecasts."""
        fn = self._day_types.household_class_function()
        providers = [p for p in getattr(self, "_forecast_providers", []) if hasattr(p, "day_class_of")]
        for provider in providers:
            provider.day_class_of = fn
        return providers

    def _all_car_days(self) -> dict[str, CarDays | None]:
        return {a.asset_id: self._car_days(a.asset_id) for a in self._ev_assets}

    async def _set_day_types(self, owner: str, days: dict[date, str | None]) -> None:
        """Set or remove day types of *owner*, refit the habits and re-plan."""
        await self._storage.set_day_types(owner, days)
        entries = self._day_types.entries.setdefault(owner, {})
        for day, day_type in days.items():
            if day_type:
                entries[day] = day_type
            else:
                entries.pop(day, None)
        for vid, learner in getattr(self, "_habits_learners", {}).items():
            learner.day_type_of = self._day_types.car_function(vid)
            learner.invalidate()
        for provider in self._wire_day_classes():
            provider.invalidate()
        _log.info("Day types of %s: %d days set or removed", owner, len(days))
        asyncio.create_task(self._run_plan())

    def _refit_day_types(self) -> None:
        """After a change of day types: the habits learn from the new ones."""
        for vid, learner in getattr(self, "_habits_learners", {}).items():
            learner.day_type_of = self._day_types.car_function(vid)
            learner.invalidate()

    def _apply_calendar_matches(self, matches: list[CalendarMatch], *, replan: bool) -> bool:
        """Use *matches* (all stored calendar matches) for the day types;
        True when they changed.  *replan*: refit the habits and plan again
        when they did."""
        before = [m for days in self._day_types.calendar.values() for found in days.values()
                  for m in found]
        self._day_types.set_calendar(matches)
        after = [m for days in self._day_types.calendar.values() for found in days.values()
                 for m in found]
        changed = matches_changed(before, after)
        if changed and replan:
            _log.info("Day types from the calendars changed (%d matched days)", len(after))
            self._refit_day_types()
            asyncio.create_task(self._run_plan())
        return changed

    async def _set_day_car(self, owner: str, day: date, car: str | None) -> None:
        """Pick the car *owner*'s day applies to (None: the calendar's)."""
        await self._storage.set_day_type_car(owner, day, car)
        if car:
            self._day_types.cars.setdefault(owner, {})[day] = car
        else:
            self._day_types.cars.get(owner, {}).pop(day, None)
        self._refit_day_types()
        asyncio.create_task(self._run_plan())

    def _house_tz(self) -> tzinfo:
        """The time zone dates of the calendars are local to: the first car's,
        else the system's."""
        cars = [a for a in getattr(self, "_ev_assets", []) if not a.asset_id.startswith("guest@")]
        if cars:
            return asset_zoneinfo(cars[0])
        return datetime.now().astimezone().tzinfo or UTC

    async def _save_ev_day_type_targets(self, asset_id: str, targets: list[DayTypeTarget]) -> None:
        await self._storage.set_ev_day_type_targets(asset_id, targets)
        self._ev_day_type_targets[asset_id] = {t.day_type: t for t in targets}
        asyncio.create_task(self._run_plan())

    async def _migrate_habit_excludes(self, cfg: AppConfig) -> None:
        """Turn the ``habits_learning.exclude`` lists of older versions into
        "away" day types of their car (every day a period touches; a day
        that already has an entry keeps it) and remove them from the file.
        A file that cannot be rewritten keeps the list, which is ignored."""
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        from ..plugins.learned.habits import exclude_days

        if not cfg.habit_excludes:
            return
        existing = await self._storage.load_day_types()
        store = DeviceConfigStore(self._config_path)
        for car_id, raw in cfg.habit_excludes.items():
            spec = cfg.devices.get(car_id)
            try:
                tz = ZoneInfo(str((spec.params if spec else {}).get("timezone") or "Europe/Berlin"))
            except (ZoneInfoNotFoundError, ValueError):
                tz = ZoneInfo("UTC")
            owner = car_owner(car_id)
            days = [d for d in exclude_days(raw, tz) if d not in existing.get(owner, {})]
            if days:
                await self._storage.set_day_types(owner, dict.fromkeys(days, AWAY))
            try:
                text = store.text()
                doc = ConfigDocument(text)
                entry = doc.entry("devices", car_id)
                opts = ((entry or {}).get("params") or {}).get("habits_learning")
                if isinstance(opts, dict) and "exclude" in opts:
                    opts.pop("exclude")
                    store.write(doc.with_entry("devices", car_id, entry),
                                expected_revision=revision_of(text))
                note = "removed from config.yaml"
            except Exception as exc:  # noqa: BLE001 — the list is ignored then
                note = f"config.yaml could not be rewritten ({exc}); the list is ignored"
            _log.warning(
                "Car %r: its excluded periods of the habits learning are now %d days typed "
                "'away' in the calendar; %s", car_id, len(days), note)

    async def _purge_expired_ev_overrides(self) -> None:
        """Drop overrides whose local calendar day has passed (asset timezone),
        and what was entered for journeys that departed long ago."""
        now = datetime.now(timezone.utc)
        keep_from = now.date() - timedelta(days=LOOK_BACK_DAYS + 1)
        if any(d < keep_from for days in self._ev_journeys.values() for d in days):
            await self._storage.purge_ev_journeys_before(keep_from)
            for days in self._ev_journeys.values():
                for d in [d for d in days if d < keep_from]:
                    days.pop(d)
        for asset in self._ev_assets:
            today_local = now.astimezone(asset_zoneinfo(asset)).date()
            overrides = self._ev_day_overrides.get(asset.asset_id)
            if not overrides:
                continue
            expired = [d for d in overrides if d < today_local]
            if expired:
                await self._storage.purge_ev_day_overrides_before(asset.asset_id, today_local)
                for d in expired:
                    overrides.pop(d, None)
                _log.info("EV overrides expired for %r: %s", asset.asset_id, expired)

    async def _apply_force_charge(self, asset_id: str, target_soc_pct: float) -> None:
        await self._storage.set_ev_force_charge(asset_id, target_soc_pct)
        self._ev_force_charge[asset_id] = target_soc_pct
        asset = self._ev_asset(asset_id)
        self._fleet.apply(self._disabled_chargepoints, self._ev_force_charge)
        # Write the chosen target as the instant-charging SoC limit so the
        # wallbox itself stops at the target between our control ticks.
        if asset is not None:
            device = self._registry.get(asset.device_id)
            if device is not None and hasattr(device, "update_target_soc"):
                device.update_target_soc(target_soc_pct)
        _log.info("EV force charge ON: %r → %.0f%%", asset_id, target_soc_pct)
        asyncio.create_task(self._run_plan())

    async def _clear_force_charge(self, asset_id: str, reason: str) -> None:
        await self._storage.clear_ev_force_charge(asset_id)
        self._ev_force_charge.pop(asset_id, None)
        self._fleet.apply(self._disabled_chargepoints, self._ev_force_charge)
        _log.info("EV force charge OFF: %r (%s)", asset_id, reason)
        asyncio.create_task(self._run_plan())

    # ------------------------------------------------------------------
    # MQTT callbacks (called by EvMqttPublisher on incoming commands)
    # ------------------------------------------------------------------
    # The HA entities stage a (soc, deadline) pair; the override switch maps
    # it onto a dated override for the deadline's local calendar date.

    def _staged_override_parts(self, asset_id: str) -> tuple[float, date, str] | None:
        staged = self._staged_overrides.get(asset_id)
        asset = self._ev_asset(asset_id)
        if staged is None or asset is None:
            return None
        soc, deadline_utc = staged
        local = deadline_utc.astimezone(asset_zoneinfo(asset))
        return soc, local.date(), local.strftime("%H:%M")

    def _mqtt_override_active(self, asset_id: str) -> bool:
        parts = self._staged_override_parts(asset_id)
        if parts is None:
            return False
        _soc, day, _hhmm = parts
        ov = self._ev_day_overrides.get(asset_id, {}).get(day)
        return ov is not None and not ov.skip

    async def _mqtt_stage_target(self, asset_id: str, soc: float, deadline: datetime) -> None:
        was_active = self._mqtt_override_active(asset_id)
        self._staged_overrides[asset_id] = (soc, deadline)
        _log.info("MQTT staged: %r → %.0f%% by %s", asset_id, soc, deadline)
        # If the override switch is ON, apply the updated staged values immediately
        if was_active:
            await self._mqtt_enable_override(asset_id)

    async def _mqtt_enable_override(self, asset_id: str) -> None:
        parts = self._staged_override_parts(asset_id)
        if parts is None:
            _log.warning("MQTT enable_override: no staged values for %r", asset_id)
            return
        soc, day, hhmm = parts
        await self._set_ev_day_override(
            asset_id, EvDayOverride(date=day, skip=False, target_soc_pct=soc, target_by=hhmm)
        )
        _log.info("MQTT override enabled: %r → %.0f%% on %s at %s", asset_id, soc, day, hhmm)
        asyncio.create_task(self._run_plan())

    async def _mqtt_set_weekly(self, asset_id: str, weekday: int, changes: dict[str, Any]) -> None:
        """Change one field of one weekday's target (HA weekly-plan entities)."""
        asset = self._ev_asset(asset_id)
        if asset is None:
            return
        rows = dict(self._ev_weekly_plans.get(asset_id, {}))
        rows[weekday] = dataclasses.replace(default_weekly_target(asset, rows, weekday), **changes)
        await self._save_ev_weekly_plan(asset_id, [rows[wd] for wd in sorted(rows)])

    async def _mqtt_disable_override(self, asset_id: str) -> None:
        parts = self._staged_override_parts(asset_id)
        if parts is None:
            return
        _soc, day, _hhmm = parts
        if day in self._ev_day_overrides.get(asset_id, {}):
            await self._clear_ev_day_override(asset_id, day)
            _log.info("MQTT override disabled: %r for %s (staged values kept)", asset_id, day)
            asyncio.create_task(self._run_plan())

    # ------------------------------------------------------------------
    # History retention
    # ------------------------------------------------------------------

    async def _purge_history(self) -> None:
        """Delete ledger history and diagnostics older than the retention,
        roll the device history up and drop its expired 5-minute rows."""
        cutoff = datetime.now(timezone.utc) - self._history_retention
        deleted = await self._storage.purge_before(cutoff)
        deleted += await self._storage.purge_savings(datetime.now(timezone.utc))
        deleted += await self._storage.purge_savings_checkpoints(
            datetime.now(UTC) - CHECKPOINT_KEEP)
        deleted += await self._storage.purge_forecast_archive(
            datetime.now().astimezone().date() - timedelta(days=FORECAST_ARCHIVE_KEEP_DAYS))
        deleted += await self._storage.maintain_history()
        if deleted:
            _log.info("Purged %d history rows older than %s", deleted, cutoff.isoformat())

    async def _retention_loop(self) -> None:
        """Purge expired history now and then once per hour.

        Runs in the background rather than in start(): on a large legacy DB
        the first purge takes minutes, and blocking startup that long got the
        add-on killed (and the work rolled back) before it ever finished.
        The first pass also performs the one-time migration — dropping the
        redundant index and the VACUUM — once the purge has shrunk the data,
        so both are quick.
        """
        first = True
        while True:
            try:
                await self._purge_history()
                if first:
                    # Databases from before the 5-minute / hourly history:
                    # every reading was stored; roll them up and drop them.
                    migrated = await self._storage.migrate_raw_measurements()
                    if migrated:
                        _log.info("Rolled %d raw measurements up into the compact history", migrated)
                    await self._storage.drop_redundant_index()
                    if backfilled := await self._backfill_forecast_archive():
                        _log.info("Archived the forecasts of %d days from the plan snapshots", backfilled)
                    if await self._storage.enable_incremental_vacuum():
                        _log.info("Compacted history DB (one-time VACUUM)")
                    first = False
            except Exception as exc:  # noqa: BLE001
                _log.warning("History maintenance failed: %s", exc)
            await asyncio.sleep(_RETENTION_INTERVAL_S)

    # ------------------------------------------------------------------
    # Polling loop
    # ------------------------------------------------------------------

    async def _polling_loop(self) -> None:
        """Read every device, persist to SQLite, publish DeviceStateEvents."""
        # Warm-up: some devices connect lazily on their first get_state()
        # (e.g. the openWB MQTT bridge).  Poll everything once and give those
        # connections a moment to establish, so the *first* recorded poll —
        # which gates the first plan — already sees EVs as connected.
        # Without this the first plan always ran without EV goals.
        for device in self._registry.all():
            try:
                await device.get_state()
            except Exception:  # noqa: BLE001
                pass
        await asyncio.sleep(_POLL_WARM_UP_S)

        first_tick = True
        while True:
            states = {}
            for device in self._registry.all():
                try:
                    states[device.device_id] = await device.get_state()
                except Exception as exc:  # noqa: BLE001
                    _log.warning("Polling failed for device %r: %s",
                                 device.device_id, exc)

            # Sessions + vehicle SoC: lays each vehicle's SoC over its charger.
            now = datetime.now(UTC)
            changes = self._fleet.compose(states, now)
            await self._restore_soc_estimates(states, now)

            for state in states.values():
                try:
                    self._registry.update_state(state)
                    await self._bus.publish(DeviceStateEvent(state=state))
                    self._observe_battery_side(state)
                    await self._storage.write(
                        Measurement(
                            device_id=state.device_id,
                            timestamp=state.timestamp,
                            power_w=state.power_w,
                            energy_kwh=state.energy_kwh,
                            soc_pct=state.soc_pct,
                            # extra is never read back from history — storing
                            # its JSON on every poll only bloated the DB.
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    _log.warning("Recording failed for device %r: %s", state.device_id, exc)

            await self._bus.flush()

            if changes:
                # On the first poll the planning loop's first run picks them up.
                await self._on_session_changes(changes, replan=not first_tick, now=now)
            if first_tick:
                await self._init_ledger(states)
                first_tick = False
                self._first_poll_done.set()  # unblock planning and control loops
            await self._sync_vehicles(states)

            await asyncio.sleep(self._poll_interval_s)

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
        from ..core.vehicles import charged_kwh
        from ..storage.sqlite import HISTORY_BUCKET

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
        period = aligned_plan_period(self._plan_interval_s, self._optimizer._step_min)
        if period.total_seconds() != self._plan_interval_s:
            _log.warning(
                "plan_interval_s=%g is not aligned with %d-min slots — planning every %d s instead",
                self._plan_interval_s, self._optimizer._step_min, period.total_seconds(),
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
            forecasts, self._optimizer._step_min, self._horizon
        )
        outlook = (
            _infer_outlook(forecasts, effective_horizon, self._outlook)
            if price_reaches_ahead and self._outlook > timedelta(0) else timedelta(0)
        )
        if outlook < timedelta(minutes=self._optimizer._outlook_step_min):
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
        ev_goals += self._expected_sessions(
            [a for a in active_assets if not a.device_id], device_states,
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
        active = self._control_loop._active_plan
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
        self._alerts.plan_made(
            hit_time_limit=plan.solve is not None and plan.solve.hit_time_limit,
            dropped_car_goals=plan.solve.dropped_car_goals if plan.solve is not None else (),
        )

        _log.info("New plan: %d intents  horizon=%s  (cap=%s)  outlook=%s (%d steps)",
                  len(plan.intents), effective_horizon, self._horizon, outlook, len(plan.outlook))
        await self._bus.publish(PlanUpdatedEvent(plan=plan))
        await self._bus.flush()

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

    def _recorded_inputs(self, recorder: PlanRecorder) -> bytes | None:
        """The optimizer inputs of the plan just made, compressed, with what
        a replay needs besides them (``replay/inputs.py``)."""
        try:
            opt = self._cfg.optimizer or {}
            return compress_inputs(recorder.dump(site={
                "grid_meter_id": self._grid_meter_id,
                "step_minutes": int(opt.get("step_minutes", 60)),
                "precision": float(opt.get("precision", 0.5)),
                "outlook_step_minutes": int(opt.get("outlook_step_minutes", 60)),
                "estimated_price_caution": _estimated_price_caution(opt),
                "pv_opportunity_price": self._pv_opportunity_price,
            }))
        except Exception as exc:  # noqa: BLE001 — a plan without inputs beats none
            _log.warning("Could not record the plan's inputs: %s", exc)
            return None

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

    async def _publish_ev_live_states(self) -> None:
        """Push each EV's charging state (UI mode) and commanded openWB mode
        to MQTT.  Runs every control tick; the publisher dedups."""
        if self._mqtt_publisher is None:
            return
        now = datetime.now(timezone.utc)
        plan = self._display_plan or self._control_loop._active_plan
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

    async def _check_force_charge_reset(
        self, device_states: dict[str, Any], now: datetime | None = None,
    ) -> None:
        """Clear a force charge once its target SoC is reached.

        Plug-in and unplug are handled by the charging sessions
        (``_on_session_changes``): they set when each car was plugged in and
        clear a force charge when the car leaves.  The car's SoC at the
        charger is the vehicle's (estimated) SoC laid over the charger state.
        """
        for asset in self._ev_assets:
            target = self._ev_force_charge.get(asset.asset_id)
            if target is None or not asset.device_id:
                continue
            state = device_states.get(asset.device_id)
            if state is not None and state.soc_pct is not None and state.soc_pct >= target:
                await self._clear_force_charge(asset.asset_id, f"target {target:.0f}% reached")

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
                    [f"{t.excess_eur_per_kwh:.3f} €/kWh above {t.threshold_kw:g} kW"
                     for t in charges.thresholds]
                    + [f"{p.eur_per_kw_month:.2f} €/kW of the month's peak (min. "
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
                local = now.astimezone()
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
                    iv.new_peak_kw, iv.old_peak_kw, iv.start.astimezone().strftime("%d.%m. %H:%M"),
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
        plan = self._control_loop._active_plan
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

        command = await self._failsafe.check_plan(self._control_loop._active_plan, now)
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
            plan = loop._active_plan
            finished = self._execution_log.record(
                now, ticks, plan.created_at if plan is not None else None
            )
            if finished:
                await self._storage.save_execution_slots(finished)
        except Exception as exc:  # noqa: BLE001 — reporting must never block control
            if self._dry_run_log_gate.changed("execution_error", repr(exc)):
                _log.warning("Execution log failed: %s", exc)

    # ------------------------------------------------------------------
    # Savings accounting
    # ------------------------------------------------------------------

    async def _load_savings_state(self, pid: int = FIRST_PROFILE) -> SavingsState | None:
        """Restore the savings state of profile *pid*, unless it is stale or
        of an older format."""
        saved = await self._storage.load_savings_state(profile=pid)
        if saved is None:
            return None
        saved_at, data = saved
        if datetime.now(timezone.utc) - saved_at > _SAVINGS_STATE_MAX_AGE:
            _log.info("Savings: state from %s is stale — starting fresh", saved_at)
            return None
        state = SavingsState.from_dict(data)
        if state is None:
            _log.info("Savings: saved state has an older format — starting fresh")
        return state

    def _pv_device_for(self, entity: str | None) -> str | None:
        """The PV device a learned PV forecast belongs to: the one whose
        configuration reads *entity*, else the only PV device."""
        pv_ids = [d.device_id for d in self._registry.by_category(DeviceCategory.PV)]
        if entity:
            for device_id in pv_ids:
                spec = self._cfg.devices.get(device_id)
                if spec is not None and entity in repr(spec):
                    return device_id
        return pv_ids[0] if len(pv_ids) == 1 else None

    def _secondary_consumers(self) -> dict[str, list[str]]:
        """Measured consumers billed on a tariff other than the default one,
        keyed by tariff id (e.g. the heat pump on its own tariff)."""
        primary_id = self._cfg.default_tariff_id
        resolution = self._cfg.tariff_resolution()
        out: dict[str, list[str]] = defaultdict(list)
        for device_id in self._cfg.devices:
            device = self._registry.get(device_id)
            if device is None or device.category is not DeviceCategory.CONSUMER:
                continue
            tariff_id = resolution.import_tariff_of(device_id)
            if tariff_id != primary_id and tariff_id in self._tariffs:
                out[tariff_id].append(device_id)
        return out

    def _secondary_import_price(
        self, tariff_prices: dict[str, float], device_states: dict[str, Any]
    ) -> float | None:
        """Current import price (€/kWh) of the separately billed loads.

        Weighted by their measured power; the plain mean of their tariffs
        when none is drawing.  ``None`` when the site has no such loads.
        """
        weighted = 0.0
        total_w = 0.0
        prices: list[float] = []
        for tariff_id, device_ids in self._secondary_consumers().items():
            price = tariff_prices.get(tariff_id)
            if price is None:
                continue
            prices.append(price)
            for did in device_ids:
                st = device_states.get(did)
                w = max(0.0, st.power_w) if st is not None and st.power_w is not None else 0.0
                weighted += w * price
                total_w += w
        if not prices:
            return None
        return weighted / total_w if total_w > 0.0 else sum(prices) / len(prices)

    async def _savings_sample(
        self, now: datetime, import_price: float, device_states: dict[str, Any]
    ) -> LiveSample | None:
        """Snapshot of the real site, or ``None`` if a reading is missing."""
        max_age = timedelta(seconds=max(60.0, 10 * self._poll_interval_s))

        def power_kw(device_id: str) -> float | None:
            st = device_states.get(device_id)
            if st is None or st.power_w is None or now - st.timestamp > max_age:
                return None
            return st.power_w / 1000.0

        if not self._grid_meter_id or import_price <= 0.0:
            return None
        site_kw = power_kw(self._grid_meter_id)
        if site_kw is None or not device_states[self._grid_meter_id].available:
            return None

        storage_kw: dict[str, float] = {}
        stored_kwh: dict[str, float] = {}
        for sc in self._storage_constraints:
            kw = power_kw(sc.device_id)
            stored = self._ledger.stored_energy(sc.device_id)
            if kw is None or stored is None:
                return None
            storage_kw[sc.device_id] = kw
            stored_kwh[sc.device_id] = stored

        # Per charger: whichever car (or guest) is plugged in there.
        ev: dict[str, EvLive] = {}
        for cid, contrib in self._fleet.contributors.items():
            st = device_states.get(cid)
            plugged = st.extra.get("plugged") if st is not None else None
            ev[cid] = EvLive(
                plugged=plugged if isinstance(plugged, bool) else None,
                power_kw=max(0.0, (st.power_w or 0.0) / 1000.0) if st is not None else 0.0,
                max_kw=contrib.asset.max_charge_kw,
            )

        tariff_prices = await self._fetch_tariff_prices(now)
        secondary: list[tuple[float, float]] = []
        for tariff_id, device_ids in self._secondary_consumers().items():
            price = tariff_prices.get(tariff_id)
            if price is None:
                continue  # no price → billed with the rest at the default price
            kws = [power_kw(did) for did in device_ids]
            if any(kw is None for kw in kws):
                return None
            secondary.append((sum(max(0.0, kw) for kw in kws), price))

        return LiveSample(
            timestamp=now,
            site_net_kw=site_kw,
            storage_kw=storage_kw,
            stored_kwh=stored_kwh,
            ev=ev,
            secondary=secondary,
            import_price=import_price,
            export_price=self._pv_opportunity_price,
            cost_basis=self._ledger.all_cost_bases(),
            pv_kw=abs(pv) if self._pv_device_id and (pv := power_kw(self._pv_device_id)) is not None
            else None,
            forced_charge=frozenset(
                sc.device_id for sc in self._storage_constraints
                if (st := device_states.get(sc.device_id)) is not None
                and st.forced_charge_w is not None
            ),
            # A battery under a self-test: the uncontrolled one does the same.
            mirrored=frozenset(
                sc.device_id for sc in self._storage_constraints
                if sc.device_id in self._under_test()
            ),
            devices={
                tc.device_id: DeviceLive(
                    power_kw=power_kw(tc.device_id),
                    value=_float_or_none(
                        (device_states.get(tc.device_id).extra or {}).get("measured_value")
                        if device_states.get(tc.device_id) is not None else None
                    ),
                )
                for tc in self._threshold_constraints
            },
        )

    async def _track_savings(
        self, now: datetime, import_price: float, device_states: dict[str, Any]
    ) -> None:
        """Book this control tick into the savings accounting."""
        sample = await self._savings_sample(now, import_price, device_states)
        if sample is None:
            return
        # A profile recorded with an older baseline, or new: recomputed (or
        # filled) from the history first, one profile per tick.
        pending = [pid for pid, t in self._trackers().items()
                   if t.state.baseline < BASELINE_VERSION]
        if pending:
            await self._rebuild_savings(now, pending[0])
        await self._track_projected_savings(sample)
        primary = self._primary_profile()
        started = time.perf_counter()
        booked = False
        async with self._storage.batch():
            for pid, tracker in list(self._trackers().items()):
                if tracker.state.baseline < BASELINE_VERSION:
                    continue   # waits for its recompute
                finished = tracker.tick(sample)
                for slot in finished:
                    booked = True
                    await self._storage.save_savings_slot(slot, profile=pid)
                    # A recompute goes on from the state the accounting had
                    # then (the state is that of the last slot finished).
                    end = slot.start + timedelta(minutes=tracker._step_minutes)
                    if slot is finished[-1] and is_checkpoint(end):
                        await self._storage.save_savings_checkpoint(
                            end, tracker.state.to_dict(), profile=pid)
                    if pid == primary:
                        _log.info(
                            "Savings %s: %+.3f € (uncontrolled %.3f €, real %.3f €, of which cars "
                            "%+.3f €)", slot.start.astimezone().strftime("%H:%M"), slot.saving,
                            slot.uncontrolled_cost, slot.real_cost, slot.ev_saving,
                        )
                if finished:
                    await self._storage.save_savings_state(tracker.state.to_dict(), profile=pid)
                corrections = tracker.pop_corrections()
                for corr in corrections:
                    if not await self._storage.apply_savings_correction(corr, profile=pid):
                        _log.info("Savings: no stored slot %s for a car correction",
                                  corr.start.isoformat())
                if corrections:
                    booked = True
                    if pid == primary:
                        _log.info(
                            "Savings: car unplugged before its deadline — uncontrolled car "
                            "recalculated back from unplug: %.2f kWh in %d earlier slot(s), %+.3f €",
                            sum(c.uncontrolled_ev_kwh for c in corrections), len(corrections),
                            sum(c.ev_saving for c in corrections),
                        )
        if booked:
            _log.info("Savings: %d comparison profiles booked in %.0f ms",
                      len(self._trackers()), (time.perf_counter() - started) * 1000.0)
            await self._publish_savings()

    async def _track_projected_savings(self, sample: LiveSample) -> None:
        """Book *sample* into the projected savings: the house in which the
        observed devices follow the control loop (core/projection.py).  Runs
        only while a device is observed (not in a dry run).

        Called before this tick's control step, so the control loop's last
        setpoints are those in force since the previous sample."""
        if (not getattr(self, "_observed", None) or self._dry_run
                or self._projection is None or self._projected_savings is None):
            return
        projected = self._projection.project(
            sample, self._observed, self._control_loop.last_setpoints
        )
        tracker = self._projected_savings
        finished = tracker.tick(projected)
        for slot in finished:
            await self._storage.save_savings_slot(slot, projected=True)
        for corr in tracker.pop_corrections():
            await self._storage.apply_savings_correction(corr, projected=True)
        if finished:
            await self._save_projected_state()
            _log.info(
                "Projected savings %s (observed devices controlled): %+.3f €",
                finished[-1].start.astimezone().strftime("%H:%M"),
                sum(slot.saving for slot in finished),
            )

    async def _save_projected_state(self) -> None:
        if self._projection is None or self._projected_savings is None:
            return
        await self._storage.save_savings_state(
            {"tracker": self._projected_savings.state.to_dict(),
             "projection": self._projection.to_dict()},
            projected=True,
        )

    async def _load_projected_state(self) -> dict[str, Any]:
        """The saved projected-savings state ({} when stale or missing)."""
        saved = await self._storage.load_savings_state(projected=True)
        if saved is None:
            return {}
        saved_at, data = saved
        if datetime.now(UTC) - saved_at > _SAVINGS_STATE_MAX_AGE:
            return {}
        return data if isinstance(data, dict) else {}

    async def _projected_savings_summary(self, start: datetime) -> dict[str, Any] | None:
        """Projected savings (observe mode): what control of the observed
        devices would have saved — in the window from *start* and since the
        first projected slot, totalled and per component (``batteries``, a
        charger id, a thermal-load id).  ``None`` before any projected slot."""
        rows = await self._storage.query_savings_slots(
            datetime.min.replace(tzinfo=UTC), datetime.now(UTC), projected=True
        )
        if not rows:
            return None
        rows = _with_battery_wear(rows, self._savings.batteries)
        window = [r for r in rows if r["slot_start"] >= start]
        return {
            "observed": sorted(self._observed),
            "since": rows[0]["slot_start"].isoformat(),
            "totals": _savings_totals(window),
            "all_time": _savings_totals(rows),
        }

    def _schedule_history_imports(self, force: bool = False) -> None:
        """Run the pending history imports in the background — at most once an
        hour while one is waiting for Nornwatt's own data to compare with."""
        importers = getattr(self, "_history_importers", {})
        pending = [i for i in importers.values() if not i.done]
        if not pending or (self._history_import_task and not self._history_import_task.done()):
            return
        now = datetime.now(UTC)
        if not force and self._history_import_at and now - self._history_import_at < timedelta(hours=1):
            return
        self._history_import_at = now
        self._history_import_task = asyncio.create_task(self._run_history_imports(pending))

    async def _run_history_imports(self, importers: list[Any]) -> None:
        for importer in importers:
            status = await importer.run()
            learner = self._efficiency_learners.get(importer.device_id)
            if status.state == "imported" and learner is not None:
                await learner.refit()  # learn from the imported hours now
            # A consumption forecast learned from the device's own history (the baseline).
            provider = getattr(self, "_device_forecast_providers", {}).get(importer.device_id)
            if status.state == "imported" and hasattr(provider, "refit"):
                try:
                    await provider.refit()
                except Exception as exc:  # noqa: BLE001
                    _log.warning("Refit of %s after its history import failed: %s", importer.device_id, exc)

    def _history_import_status(self, device_id: str) -> dict:
        importer = getattr(self, "_history_importers", {}).get(device_id)
        if importer is None:
            return {"device_id": device_id, "configured": False}
        st = importer.status
        return {"device_id": device_id, "configured": True, "power": importer.power,
                "soc": importer.soc, **(st.to_dict() if st else {"state": "pending",
                "message": "Not imported yet: runs in the background shortly."})}

    def _car_group(self, vehicle_id: str | None, charger_id: str | None) -> str | None:
        """The savings group (a charger id) of a car's held energy: the
        charger it is plugged in at, else the one it is the default car of."""
        chargers = getattr(getattr(self, "_fleet", None), "chargers", {}) or {}
        if charger_id is not None:
            return charger_id
        for cid, spec in chargers.items():
            if vehicle_id is not None and spec.params.get("default_vehicle") == vehicle_id:
                return cid
        return next(iter(chargers), None)

    def _with_held_groups(self, rows: list[dict]) -> list[dict]:
        """*rows* with each ``held`` entry named after its savings group
        (``group``): batteries and devices by their key, a car by charger."""
        cache: dict[tuple[str | None, str | None], str | None] = {}
        out = []
        for row in rows:
            held = row.get("held")
            if held:
                new: dict[str, dict] = {}
                for key, e in held.items():
                    if e.get("kind") == "car":
                        ck = (e.get("vehicle_id"), e.get("charger_id"))
                        if ck not in cache:
                            cache[ck] = self._car_group(*ck)
                        e = {**e, "group": cache[ck] or key}
                    new[key] = e
                row = {**row, "held": new}
            out.append(row)
        return out

    async def _saved_rows(
        self, end: datetime, pid: int | None = None, start: datetime | None = None,
    ) -> list[dict]:
        """The savings slots of profile *pid* (None: the default one) before
        *end* (from *start* on; None: all), with battery wear and the groups
        of their held energy: what ``saved_series`` runs on."""
        pid = self._primary_profile() if pid is None else pid
        rows = await self._storage.query_savings_slots(
            start or datetime.min.replace(tzinfo=UTC), end, profile=pid)
        return self._with_held_groups(_with_battery_wear(rows, self._savings.batteries))

    def _saved_figures(
        self, rows: list[dict], now: datetime, groups: set[str] | None = None,
        pid: int | None = None, windows: Sequence[int] = SAVED_WINDOWS,
    ) -> list[dict[str, Any]]:
        """The saved figures of the windows (``core/savings.saved_figures``),
        with ``by_group`` for every savings group shown."""
        ids = [g["id"] for g in self._savings_groups(pid)] if groups is None else sorted(groups)
        return saved_figures(rows, now, ids, self._savings._step_minutes, groups, windows)

    async def _savings_timeline(
        self, days: int, groups: set[str] | None = None, pid: int | None = None,
    ) -> dict[str, Any]:
        """The savings timeline of the last *days* local days, of *groups*
        (savings group ids; None: all)::

            {"start", "now", "days", "step_minutes",       # per slot, per hour beyond 7 days
             "groups": [...],                               # as in /api/savings, those shown
             "t": [ISO end of each step], "saved": [€], "price": [€/kWh],
             "plan": {"t", "price"},                        # the active plan's prices ahead
             "lanes": [{"kind": "batteries" | "car" | "device", "eur": [€],
                        "series": [{"id", "label", "unit", "eur": [...], "kwh": [...],
                                    "cost": [...], "delta": [...], "since": [...]}]}],
             "figures": [...]}                              # today, 3 and 7 days

        ``saved`` is the settled saving since the start of the window
        (``core/savings.saved_series``).  A lane per kind of controlled
        device, even when nothing is open: its open money (€, > 0 where the
        real house paid in advance), in total (``eur``) and per battery
        group, car and device, with the kWh it waits for (< 0 where the real
        house is behind), what they cost (real minus uncontrolled), a
        device's value difference in its own unit and since when.  Nothing
        of the open part is forecast: the plan gives only its prices."""
        now = datetime.now(UTC)
        step_min = self._savings._step_minutes
        step = timedelta(minutes=step_min)
        start = window_start(days, now)
        pid = self._primary_profile() if pid is None else pid
        rows = await self._saved_rows(now, pid)
        shown = [g for g in self._savings_groups(pid) if groups is None or g["id"] in groups]
        series = saved_series(rows, start, step_min, groups)
        prev = next((r for r in reversed(rows) if r["slot_start"] < start), None)
        by_start = {r["slot_start"]: r for r in rows if r["slot_start"] >= start}

        past = [{"start": start - step, "end": start, "saved": 0.0, "price": None,
                 "held": (prev or {}).get("held")}]
        for pt in series["points"]:
            row = by_start[pt["start"]]
            past.append({"start": pt["start"], "end": pt["end"], "saved": pt["saved"],
                         "price": row.get("import_price"), "held": row.get("held")})
        last_end = past[-1]["end"]
        plan = [{"start": p["slot_start"], "end": p["end"], "price": p["import_price"],
                 "saved": None, "held": None}
                for p in self._plan_points if p["slot_start"] >= last_end]

        hourly = days > 7
        if hourly:
            past, plan = _per_hour(past), _per_hour(plan)

        # The lanes: one per kind of controlled device shown, one series per
        # battery group, car and device.
        vehicles = getattr(getattr(self, "_fleet", None), "vehicles", {}) or {}
        chargers = getattr(getattr(self, "_fleet", None), "chargers", {}) or {}
        series_of: dict[str, dict[str, dict[str, Any]]] = {kind: {} for kind in KINDS}
        for g in shown:
            if g["kind"] == "batteries":
                series_of["batteries"]["batteries"] = {"id": "batteries", "label": g["label"]}
            elif g["kind"] == "car":
                sid = g.get("vehicle_id") or g["id"]
                series_of["car"][sid] = {"id": sid, "label": g["label"]}
            elif g["kind"] == "device":
                series_of["device"][g["id"]] = {"id": g["id"], "label": g["label"], "unit": g.get("unit")}
        ids = {g["id"] for g in shown}
        opened = [open_by_group(p["held"], ids) for p in past]
        for by_group in opened:
            for g in by_group.values():
                if g["kind"] != "car":
                    continue
                for key in g["entries"]:
                    if key not in series_of["car"]:
                        label = (vehicles[key].display_name if key in vehicles
                                 else chargers[key].display_name if key in chargers else key)
                        series_of["car"][key] = {"id": key, "label": label}

        def values(kind: str, sid: str, field_: str) -> list[Any]:
            out: list[Any] = []
            for by_group in opened:
                e = next((g["entries"][sid] for g in by_group.values()
                          if sid in g["entries"] and g["entries"][sid]["kind"] == kind), None)
                if e is None:
                    out.append(0.0 if field_ in ("eur", "kwh", "cost_eur") else None)
                elif field_ in ("eur", "kwh", "cost_eur", "delta"):
                    out.append(round(float(e[field_]), 4) if e[field_] is not None else None)
                else:
                    out.append(e[field_])
            return out

        lanes = []
        for kind in KINDS:
            if not series_of[kind]:
                continue
            lane = []
            for sid, info in series_of[kind].items():
                item = {**info, "eur": values(kind, sid, "eur"), "kwh": values(kind, sid, "kwh"),
                        "cost": values(kind, sid, "cost_eur"), "since": values(kind, sid, "since")}
                if kind == "device":
                    item["delta"] = values(kind, sid, "delta")
                lane.append(item)
            total = [round(open_by_kind(p["held"], ids)[kind], 4) for p in past]
            lanes.append({"kind": kind, "eur": total, "series": lane})

        def iso(points: list[dict[str, Any]]) -> list[str]:
            return [p["end"].isoformat() for p in points]

        return {
            "start": start.isoformat(), "now": now.isoformat(), "days": days,
            "step_minutes": 60 if hourly else step_min,
            "groups": shown,
            "t": iso(past), "saved": [round(p["saved"], 4) for p in past],
            "price": [p["price"] for p in past],
            "plan": {"t": iso(plan), "price": [p["price"] for p in plan]},
            "lanes": lanes,
            "figures": self._saved_figures(rows, now, groups, pid),
            "profile": pid,
            "since": rows[0]["slot_start"].isoformat() if rows else None,
        }

    async def _level_figures(self, days: int) -> dict[str, Any]:
        """What each built-in level brought over the last *days* local days
        (``core/savings_profiles.level_figures``), per slot up to 7 days and
        per hour beyond, as the savings timeline.  Every built-in level that
        is recorded counts, also one the profile list hides as the same house
        as a user profile; user profiles are not part of it.  Only the slots
        from the window's start on are loaded (and the one before, for what
        was open there)."""
        now = datetime.now(UTC)
        step_min = self._savings._step_minutes
        start = window_start(days, now)
        site = self._profile_site()
        ids = {p.key: pid for pid, p in self._profiles.items() if p.kind == BUILTIN and p.key}
        rows: dict[str, list[dict]] = {}
        since: dict[str, datetime | None] = {}
        pending: list[str] = []
        for spec in applicable_builtins(site):
            pid = ids.get(spec.key)
            if pid is None:
                since[spec.key] = None
                continue
            since[spec.key] = await self._since(pid)
            rows[spec.key] = await self._saved_rows(now, pid, start - timedelta(minutes=step_min))
            if self._tracker_of(pid).state.baseline < BASELINE_VERSION:
                pending.append(spec.key)
        figures = level_figures(site, rows, since, start, step_min, days > 7, pending)
        return {**figures, "now": now.isoformat(), "days": days}

    async def _savings_days(
        self, rows: list[dict], now: datetime, pid: int | None = None,
    ) -> list[dict[str, Any]]:
        """Settled and planned saving per local day, for today, the days the
        active plan reaches and the last week::

            {"date", "realized", "saved", "open", "planned", "day_ahead",
             "components": {id: {"realized", "saved", "open", "planned", "day_ahead"}}}

        ``realized`` / ``saved``: the settled saving booked that day (the
        same figure; None for a day to come).  ``open``: what was open at
        the day's end (€, None for a day to come), never part of it.
        ``planned``: what the active plan expects of the rest of that day
        (None for a past day).  ``day_ahead``: what the plan made as the day
        began expected of the whole day (None when it was not recorded) -- to
        hold against ``saved`` once the day is over.  ``components``: the
        same per component (batteries, each car and device, battery wear,
        power charges); a figure the day has none of is None, and the
        day-ahead one also where it was kept before components were recorded.
        A past day without any record is left out.  ``planned`` and
        ``day_ahead`` are forecasts: never added to a total."""
        today = now.astimezone().date()
        first = today - timedelta(days=7)
        start = window_start(8, now)
        recent = [r for r in rows if r["slot_start"] >= start]
        ids = sorted({c for r in recent for c in (r.get("components") or {})}
                     | {g for r in recent for g in open_by_group(r.get("held"))})
        pid = self._primary_profile() if pid is None else pid
        settled = saved_days(rows, start, ids, self._savings._step_minutes)
        plan_days = {d["date"]: d for d in (self._planned_of(pid) or {}).get("days", [])}
        last = max([today.isoformat(), *plan_days])
        day_ahead = await self._storage.query_planned_savings(
            first, date.fromisoformat(last), profile=pid)
        out = []
        day = first
        while day.isoformat() <= last:
            key = day.isoformat()
            if day < today and key not in settled and key not in day_ahead:
                day += timedelta(days=1)
                continue  # nothing was recorded that day
            past = day <= today
            got = settled.get(key) or {"saved": 0.0, "open": None, "components": {}}
            plan = (plan_days.get(key) or {}).get("components") if day >= today else None
            ahead = _fold_wear((day_ahead.get(key) or {}).get("components"))
            ids_day = sorted({*(got["components"] if past else {}), *(plan or {}), *(ahead or {})})
            out.append({
                "date": key,
                "realized": got["saved"] if past else None,
                "saved": got["saved"] if past else None,
                "open": got["open"] if past else None,
                "planned": plan_days[key]["planned"] if day >= today and key in plan_days else None,
                "day_ahead": day_ahead[key]["planned"] if key in day_ahead else None,
                "components": {
                    cid: {
                        "realized": got["components"].get(cid, {}).get("saved", 0.0) if past else None,
                        "saved": got["components"].get(cid, {}).get("saved", 0.0) if past else None,
                        "open": got["components"].get(cid, {}).get("open") if past else None,
                        "planned": plan.get(cid, 0.0) if plan is not None else None,
                        "day_ahead": ahead.get(cid, 0.0) if ahead is not None else None,
                    } for cid in ids_day
                },
            })
            day += timedelta(days=1)
        return out

    async def _update_planned_saving(
        self, plan: EnergyPlan, device_states: dict[str, Any], day_ahead: bool,
    ) -> None:
        """The saving *plan* is expected to make (``core/savings``: planned
        saving): both houses run over its steps, the real one as planned.
        Kept for the API; the day-ahead plan's figure for the coming day is
        stored, to hold against what that day realises."""
        self._planned_savings = self._planned_saving_of(plan, device_states)
        await self._publish_savings()
        if not day_ahead:
            return
        coming = (plan.created_at.astimezone() + timedelta(hours=12)).date()
        async with self._storage.batch():
            for pid, planned in self._planned_savings.items():
                for day in (planned or {}).get("days", []):
                    if day["date"] == coming.isoformat():
                        await self._storage.save_planned_saving(
                            coming, plan.created_at, day["planned"], day["components"], profile=pid)

    def _planned_saving_of(
        self, plan: EnergyPlan, device_states: dict[str, Any],
    ) -> dict[int, dict[str, Any] | None]:
        """``planned_saving`` of *plan* per comparison profile, None when it
        carries no economics (or the profile waits for its recompute).  A
        forecast of its own: nothing of it enters the saved figure."""
        flows = [f for f in plan.flows if f.load_kw is not None and f.hours and f.hours > 0
                 and f.import_price is not None]
        if not flows:
            return {pid: None for pid in self._trackers()}
        battery_ids = {sc.device_id for sc in self._storage_constraints}
        value: dict[str, float] = {}
        for intent in plan.intents:
            if intent.device_id in battery_ids and intent.energy_value_eur_per_kwh is not None:
                value[intent.device_id] = intent.energy_value_eur_per_kwh  # the last one stays
        plugged: dict[str, bool | None] = {}
        for cid in self._fleet.contributors:
            st = device_states.get(cid)
            flag = st.extra.get("plugged") if st is not None else None
            plugged[cid] = flag if isinstance(flag, bool) else None
        _start, steps = self._plan_steps(plan, plugged)
        # A stored kWh without a value from the plan: the mean import price it
        # would replace, after the discharge loss.
        mean_price = sum(f.import_price * f.hours for f in flows) / sum(f.hours for f in flows)
        for sc in self._storage_constraints:
            value.setdefault(sc.device_id, mean_price * sc.discharge_efficiency)
        # Energy a car got beyond the uncontrolled one (charged ahead with its
        # learned driving habits) is worth what charging it later costs.
        ev_values = {g.asset_id: g.learned_value_eur_per_kwh for g in getattr(self, "_last_ev_goals", [])
                     if g.learned_value_eur_per_kwh > 0}
        out: dict[int, dict[str, Any] | None] = {}
        primary = self._primary_profile()
        for pid, tracker in self._trackers().items():
            if pid != primary and tracker.state.baseline < BASELINE_VERSION:
                out[pid] = None     # waits for its recompute
                continue
            slots = tracker.forecast(flows[0].timestep, steps)
            if pid == primary:
                step = timedelta(minutes=tracker._step_minutes)
                self._plan_points = [
                    {"slot_start": slot.start, "end": slot.start + step, "saving": slot.saving,
                     "components": dict(slot.components), "held": slot.held,
                     "import_price": slot.import_price}
                    for slot in slots
                ]
            out[pid] = {"created_at": plan.created_at.isoformat(),
                        **planned_saving(slots, tracker.batteries, value,
                                         ev_ahead=tracker.forecast_ev_ahead, ev_values=ev_values)}
        return out

    def _plan_steps(
        self, plan: EnergyPlan, plugged: Mapping[str, bool | None],
    ) -> tuple[datetime | None, list[LiveSample]]:
        """``(start, steps)`` of *plan* for ``SavingsTracker.forecast``: one
        sample per step with economics, stamped with its end, the real house
        as planned (*plugged*: each charger's plug state, kept over all
        steps); no start without such steps."""
        flows = [f for f in plan.flows if f.load_kw is not None and f.hours and f.hours > 0
                 and f.import_price is not None]
        battery_ids = {sc.device_id for sc in self._storage_constraints}
        power: dict[datetime, dict[str, float]] = defaultdict(dict)
        forced: dict[datetime, set[str]] = defaultdict(set)
        for intent in plan.intents:
            if intent.device_id in battery_ids:
                power[intent.timestep][intent.device_id] = intent.power_kw
                if intent.device_forced:
                    forced[intent.timestep].add(intent.device_id)
        steps: list[LiveSample] = []
        for f in flows:
            steps.append(LiveSample(
                timestamp=f.timestep + timedelta(hours=f.hours),
                site_net_kw=f.grid_import_kw - f.grid_export_kw,
                storage_kw={b: power.get(f.timestep, {}).get(b, 0.0) for b in battery_ids},
                stored_kwh=dict(f.stored_kwh),
                ev={
                    cid: EvLive(plugged=plugged.get(cid), power_kw=max(0.0, f.ev_kw.get(cid, 0.0)),
                                max_kw=contrib.asset.max_charge_kw)
                    for cid, contrib in self._fleet.contributors.items()
                },
                secondary=list(zip(f.secondary_kw, f.secondary_prices, strict=False)),
                import_price=f.import_price,
                export_price=f.export_price or 0.0,
                pv_kw=f.pv_kw,
                forced_charge=frozenset(forced.get(f.timestep, ())),
            ))
        return (flows[0].timestep if flows else None), steps

    def _savings_trackers(self) -> list[SavingsTracker]:
        """The savings accounting of every comparison profile and the
        projected one (observe mode): all run on the same batteries, car
        plans and thermal models."""
        out = list(getattr(self, "_profile_trackers", {}).values()) or [self._savings]
        if getattr(self, "_projected_savings", None) is not None:
            out.append(self._projected_savings)
        return out

    async def _rebuild_savings(self, now: datetime, pid: int = FIRST_PROFILE) -> None:
        """Once after the baseline of the savings accounting changed: run
        both houses of comparison profile *pid* again over the 5-minute
        history and replace the recorded slots of that time
        (``core/savings_rebuild``), so the page shows one baseline from its
        first day on.  Older slots stay as they are.  The rebuilt accounting
        goes on live from where the history ends.

        A profile without slots (new) is filled the same way, both houses
        starting level where the history begins.  What the history does not
        hold (prices as booked, the thermostats' recorded energy, charges a
        battery did on its own) is taken from the default profile's slots:
        it is the same in every profile.

        Both houses go on from the state the accounting had at the window's
        start (``_rebuild_start``), so nothing either held there is dropped.
        Where an earlier recompute did drop what a car held ahead, that is
        booked once at its boundary (``dropped_positions``).

        Whatever happens, it is not tried again in this run or after: a
        failure leaves the recorded slots untouched."""
        from zoneinfo import ZoneInfo

        from ..core.savings import DeviceLive
        from ..core.savings_bridge import PastSession, dropped_positions
        from ..core.savings_rebuild import (
            HistoryBucket,
            RebuildSession,
            charged_on_its_own,
            rebuild_slots,
            session_goals,
            state_from_slot,
        )
        from ..storage.sqlite import HISTORY_5M_RETENTION, HISTORY_BUCKET

        old_state = self._tracker_of(pid).state
        old_state.baseline = BASELINE_VERSION
        profile = self._profile(pid)
        try:
            own_rows = await self._storage.query_savings_slots(
                datetime.min.replace(tzinfo=UTC), now, profile=pid)
            source = self._inputs_profile()
            old_rows = own_rows
            if pid != source and (inputs := await self._storage.query_savings_slots(
                    datetime.min.replace(tzinfo=UTC), now, profile=source)):
                old_rows = inputs
            if not old_rows or not self._grid_meter_id or profile is None:
                return
            by_start = {r["slot_start"]: r for r in old_rows}
            own_by_start = {r["slot_start"]: r for r in own_rows}
            step = self._savings._step_minutes
            bucket = HISTORY_BUCKET
            begin = max(old_rows[0]["slot_start"], now - HISTORY_5M_RETENTION)
            end = now - bucket   # complete buckets only

            async def series(device_id: str) -> dict[datetime, Any]:
                return {r.timestamp: r for r in await self._storage.query_history(device_id, begin, end)}

            grid = await series(self._grid_meter_id)
            # From where the history begins (it can begin after the retention).
            start_at, checkpoint, seed_row = await self._rebuild_start(
                own_rows, min(grid, default=begin), end, step, pid)

            # What earlier recomputes dropped at their start, in the slots
            # before this one's window.
            past = [
                PastSession(r["charger_id"], r["vehicle_id"],
                            _as_utc(datetime.fromisoformat(r["plugged_at"] or r["started_at"])),
                            _as_utc(datetime.fromisoformat(r["ended_at"])) if r["ended_at"] else None)
                for r in await self._storage.query_vehicle_sessions(old_rows[0]["slot_start"], now)
            ]
            repaired = 0.0
            for corr in dropped_positions(
                    [r for r in own_rows if r["slot_start"] < start_at], timedelta(minutes=step), past):
                if await self._storage.apply_savings_correction(corr, profile=pid):
                    repaired += corr.ev_saving
                    _log.info(
                        "Savings: %.2f kWh a car held ahead at %s were dropped by an earlier "
                        "recompute: booked there now (%+.2f €)", corr.uncontrolled_ev_kwh,
                        corr.start.astimezone().strftime("%Y-%m-%d %H:%M"), corr.ev_saving)

            batteries = self._savings.batteries
            chargers = list(self._fleet.contributors)
            storage = {sc.device_id: await series(sc.device_id) for sc in batteries}
            cars = {cid: await series(cid) for cid in chargers}
            pv = await series(self._pv_device_id) if self._pv_device_id else {}
            prices = await self._fetch_tariff_prices(now)
            secondary = [
                ([await series(did) for did in device_ids], prices[tariff_id])
                for tariff_id, device_ids in self._secondary_consumers().items()
                if tariff_id in prices
            ]
            basis = self._ledger.all_cost_bases()
            threshold_ids = {tc.device_id for tc in self._threshold_constraints}
            # A thermostat in allowed hours does what no other profile's does:
            # its own record where the profile has one (a rebuild), else it
            # is simulated over the history.
            timed = resolve(profile, self._profile_site()).house.device_hours
            # Charges a battery did on its own before they were recorded as such.
            own_charge = charged_on_its_own(
                [{**row, "slot_start": _as_utc(datetime.fromisoformat(row["slot_start"]))}
                 for row in await self._storage.query_execution(
                     begin, end, [sc.device_id for sc in batteries])],
                {sc.device_id: sc.max_charge_kw for sc in batteries},
                timedelta(minutes=step),
            )

            buckets: list[HistoryBucket] = []
            energy: dict[str, list[tuple[datetime, float]]] = {cid: [] for cid in chargers}
            last_stored: dict[str, float] = {}
            hours = bucket.total_seconds() / 3600.0
            for start in sorted(grid):
                if start < start_at:
                    continue
                old = by_start.get(slot_start(start, step))
                rows = {b: storage[b].get(start) for b in storage}
                if (old is None or old.get("import_price") is None or grid[start].power_w is None
                        or any(r is None or r.power_w is None for r in rows.values())):
                    continue
                for b, r in rows.items():
                    sc = next(x for x in batteries if x.device_id == b)
                    if r.soc_pct is not None:
                        last_stored[b] = r.soc_pct * sc.capacity_kwh / 100.0
                if len(last_stored) < len(rows):
                    continue   # no SoC reading of a battery yet
                ev_kw = {cid: max(0.0, (cars[cid][start].power_w or 0.0) / 1000.0)
                         for cid in chargers if start in cars[cid]}
                for cid, kw in ev_kw.items():
                    energy[cid].append((start, kw * hours))
                pv_row = pv.get(start)
                devices: dict[str, tuple[DeviceLive, DeviceLive | None]] = {}
                slot_h = old.get("hours") or 0.0
                own = own_by_start.get(slot_start(start, step))
                own_devices = ((own or {}).get("detail") or {}).get("devices") or {}
                for device_id, rec in ((old.get("detail") or {}).get("devices") or {}).items():
                    if device_id not in threshold_ids or slot_h <= 0:
                        continue
                    unc_rec = own_devices.get(device_id) if device_id in timed else rec
                    unc_h = ((own or {}).get("hours") or 0.0) if device_id in timed else slot_h
                    devices[device_id] = (
                        DeviceLive((rec.get("real_kwh") or 0.0) / slot_h, rec.get("real_value")),
                        DeviceLive((unc_rec.get("unc_kwh") or 0.0) / unc_h, unc_rec.get("unc_value"))
                        if unc_rec is not None and unc_h > 0 else None,
                    )
                buckets.append(HistoryBucket(
                    start=start,
                    site_net_kw=grid[start].power_w / 1000.0,
                    storage_kw={b: r.power_w / 1000.0 for b, r in rows.items()},
                    stored_kwh=dict(last_stored),
                    ev_kw=ev_kw,
                    secondary=[
                        (sum(max(0.0, (s_[start].power_w or 0.0) / 1000.0) for s_ in group if start in s_),
                         price)
                        for group, price in secondary
                    ],
                    import_price=old["import_price"],
                    export_price=self._pv_opportunity_price,
                    pv_kw=abs(pv_row.power_w) / 1000.0 if pv_row is not None and pv_row.power_w is not None
                    else None,
                    cost_basis=basis,
                    devices=devices,
                    forced_charge=frozenset(
                        b for b, kwh in ((old.get("detail") or {}).get("forced") or {}).items()
                        if kwh and kwh > 0
                    ) | own_charge.get(slot_start(start, step), frozenset()),
                    mirrored=frozenset(
                        b for b, kwh in ((old.get("detail") or {}).get("mirrored") or {}).items()
                        if kwh and kwh > 0
                    ),
                ))
            if not buckets:
                return

            # Charging sessions of that time, each with the goal its car had.
            raw = await self._storage.query_vehicle_sessions(begin - timedelta(days=3), now)
            sessions: list[RebuildSession] = []
            deadlines: dict[int, datetime | None] = {}
            for row in raw:
                if row["charger_id"] not in energy:
                    continue
                plugged = _as_utc(datetime.fromisoformat(row["plugged_at"] or row["started_at"]))
                ended = _as_utc(datetime.fromisoformat(row["ended_at"])) if row["ended_at"] else None
                deadlines[len(sessions)] = self._session_deadline(
                    row["vehicle_id"], plugged, ended, ZoneInfo)
                sessions.append(RebuildSession(row["charger_id"], plugged, ended))
            sessions = session_goals(sessions, energy, deadlines)
            goals = await self._recorded_ev_goals(sessions, begin, end)

            # The state the accounting had at the window's start.
            device_values: dict[str, float] = {}
            if checkpoint is None and seed_row is not None:
                last_goal = {
                    cid: args for cid, g in goals.items()
                    for at, args in sorted(g, key=lambda x: x[0]) if at <= start_at
                }
                checkpoint, device_values = state_from_slot(
                    seed_row,
                    {s.charger_id: s for s in sessions if s.covers(start_at) and s.charger_id in energy},
                    last_goal,
                )
            tracker = self._new_tracker(profile, checkpoint, batteries, step)
            seeded = checkpoint is not None
            if seeded:
                tracker.state.baseline = BASELINE_VERSION
                tracker.resume(
                    {r["slot_start"]: r["import_price"] for r in old_rows
                     if start_at - timedelta(days=3) <= r["slot_start"] < start_at
                     and r["import_price"] is not None},
                    device_values,
                )
            checkpoints: dict[datetime, dict[str, Any]] = {}
            slots = rebuild_slots(
                tracker, buckets, sessions, bucket,
                {cid: contrib.asset.max_charge_kw for cid, contrib in self._fleet.contributors.items()},
                goals=goals, start=start_at if seeded else None,
                checkpoints=checkpoints,
            )
            before = after = 0.0
            fixed = {"batteries", PV_COMPONENT, WEAR_COMPONENT, POWER_COMPONENT, *chargers}
            for slot in slots:
                # A new profile has no row of its own: what is the same in
                # every profile comes from the default profile's.
                own = own_by_start.get(slot.start)
                old = own if own is not None else by_start.get(slot.start)
                if own is not None:
                    before += own["uncontrolled_cost"] - own["real_cost"]
                if old is not None:
                    # Threshold devices were booked again from their recorded
                    # energy; one without a record in this slot keeps what
                    # was booked for it (its energy is in the load of both
                    # houses here).
                    old_devices = (old.get("detail") or {}).get("devices") or {}
                    for key, value in (old.get("components") or {}).items():
                        if key not in fixed and key not in old_devices:
                            slot.add_component(key, value)
                            slot.uncontrolled_cost += value
                    slot.devices = {**old_devices, **slot.devices}
                after += slot.saving
                await self._storage.save_savings_slot(slot, profile=pid)
            if not slots:
                return
            # Cars unplugged before their deadline, recalculated backwards
            # (not into the slots before the window: the accounting that
            # recorded them booked that unplug already).
            for corr in tracker.pop_corrections():
                if corr.start >= start_at and await self._storage.apply_savings_correction(
                        corr, profile=pid):
                    after += corr.ev_saving

            # The rebuilt energy queues go on; the thermostat itself (its
            # value and on/off state) runs on where the live one stands (the
            # same in every profile).
            for device_id, live_sim in (old_state.devices or self._savings.state.devices).items():
                sim = tracker.state.devices.get(device_id)
                if device_id in timed and sim is not None and old_state.devices.get(device_id) is None:
                    continue   # simulated here: its own thermostat, not another profile's
                if sim is None:
                    tracker.state.devices[device_id] = live_sim
                    continue
                sim.value, sim.running, sim.since = live_sim.value, live_sim.running, live_sim.since
                sim.last_resync = live_sim.last_resync
            if old_state.power:
                tracker.state.power = old_state.power      # the month's peaks as metered live
            if not seeded:
                # What a car charged ahead: as rebuilt for the cars whose goals
                # were replayed from the plans, as live for the others.
                replayed = {args.get("vehicle_id") for g in goals.values() for _, args in g}
                tracker.state.ev_carry = {
                    **{v: q for v, q in old_state.ev_carry.items() if v not in replayed},
                    **tracker.state.ev_carry,
                }
                tracker.state.ev_unc_carry = {
                    **{v: q for v, q in old_state.ev_unc_carry.items() if v not in replayed},
                    **tracker.state.ev_unc_carry,
                }
            tracker.state.baseline = BASELINE_VERSION
            tracker.state.repaired = PROFILE_REPAIR   # recomputed over the whole window
            tracker.state.rebuilt = {
                "from": slots[0].start.isoformat(),
                "to": (slots[-1].start + timedelta(minutes=step)).isoformat(),
                "at": now.isoformat(), "slots": len(slots),
                "before": round(before, 4), "after": round(after, 4),
            }
            for device_id, (model, ambient) in self._savings._thermal.items():
                tracker.set_thermal_model(device_id, model, ambient)
            if pid in self.__dict__.get("_profile_trackers", {}):
                self._profile_trackers[pid] = tracker
            if pid == source:
                self._savings = tracker
            # The replayed states replace the checkpoints of the window.
            async with self._storage.batch():
                await self._storage.delete_savings_checkpoints(start_at, profile=pid)
                for at, state in checkpoints.items():
                    await self._storage.save_savings_checkpoint(at, state, profile=pid)

            rows = _with_battery_wear(
                await self._storage.query_savings_slots(
                    datetime.min.replace(tzinfo=UTC), now, profile=pid),
                batteries)
            first = next((i for i, r in enumerate(rows) if r["slot_start"] >= slots[0].start), len(rows))
            window = bill_bridge(rows[first:], rows[first - 1] if first > 0 else None)
            all_time = bill_bridge(rows)
            started_from = ("a checkpoint" if seeded and seed_row is None
                            else "the last slot before" if seeded else "both houses level")
            _log.info(
                "Savings (%s): %d slots from %s on recomputed against the baseline of each device "
                "(from the 5-minute history, starting from %s): %+.2f € before, %+.2f € now; "
                "residual of the bill bridge %+.2f € (all time: saving %+.2f €, bill difference %+.2f €, "
                "held %+.2f €, wear %+.2f €, residual %+.2f €)",
                profile.name, len(slots), slots[0].start.astimezone().strftime("%Y-%m-%d %H:%M"),
                started_from, before, after, window.residual,
                all_time.saving, all_time.bill_difference, all_time.held_change,
                all_time.wear_difference, all_time.residual,
            )
        except Exception as exc:  # noqa: BLE001 — reporting must never stop the control tick
            _log.warning("Savings: could not recompute the recorded slots: %s", exc, exc_info=True)
        finally:
            await self._storage.save_savings_state(self._tracker_of(pid).state.to_dict(), profile=pid)

    async def _rebuild_start(
        self, rows: list[dict], begin: datetime, end: datetime, step: int,
        pid: int = FIRST_PROFILE,
    ) -> tuple[datetime, SavingsState | None, dict | None]:
        """Where a recompute of the recorded slots (*rows*, all of them)
        starts, at *begin* (where the 5-minute history begins) or after:
        ``(start, state, row)``.

        The first checkpoint from *begin* on whose state is what the
        accounting recorded for the slot that ends there (its position: a
        checkpoint of an older format, or one that slot does not match, is
        no use), with that state; else the end of the slot *begin* falls in,
        with the recorded slot to take the state from (``state_from_slot``);
        *begin* itself with neither when no slot is recorded before it (the
        accounting started there, level)."""
        from ..core.savings_bridge import row_position

        slot = timedelta(minutes=step)
        by_start = {r["slot_start"]: r for r in rows}
        for at, data in await self._storage.query_savings_checkpoints(begin, end, profile=pid):
            state = SavingsState.from_dict(data)
            row = by_start.get(at - slot)
            if state is None or row is None or (row.get("detail") or {}).get("position") is None:
                continue
            position = SavingsTracker(self._savings.batteries, step, state=state).position()
            if abs(position - row_position(row)) <= 0.01:
                return at, state, None
        start = slot_start(begin, step)
        if start < begin:
            start += slot
        seed = next((r for r in reversed(rows) if r["slot_start"] + slot <= start), None)
        return (start, None, seed) if seed is not None else (begin, None, None)

    async def _recorded_ev_goals(
        self, sessions: list[Any], begin: datetime, end: datetime,
    ) -> dict[str, list[tuple[datetime, dict[str, Any]]]]:
        """Per charger the goals the recorded plans of ``[begin, end)`` gave
        its car while it was plugged in (``rebuild_slots``' *goals*): the
        time each plan was made and the arguments of ``set_ev_goal``, as
        live.  Plans without recorded inputs (older ones) give none."""
        from ..replay.inputs import load_inputs

        out: dict[str, list[tuple[datetime, dict[str, Any]]]] = {}
        for snap in await self._storage.list_plan_snapshots(begin, end):
            if not snap["inputs"]:
                continue
            created = _as_utc(datetime.fromisoformat(snap["created_at"]))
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
        self, vehicle_id: str | None, plugged: datetime, ended: datetime | None, zone: Any,
    ) -> datetime | None:
        """The planned time a past session was charged for: the first enabled
        target of the car's weekly plan after the plug-in — or the unplug,
        when the car left before it.  None: no plan (a guest, no day enabled)."""
        plan = self._ev_weekly_plans.get(vehicle_id or "", {})
        spec = self._fleet.vehicles.get(vehicle_id or "")
        if not plan or spec is None:
            return None
        tz = zone(str(spec.params.get("timezone", "Europe/Berlin")))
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

    async def _publish_price_curve(self) -> None:
        """Push import, feed-in and effective price per slot to Home Assistant.

        Uses the same aligned series as ``/api/forecast``; already-passed
        slots of the day are kept by ``PriceCurveHistory`` so a dashboard can
        show the whole day (see ``core/price_curve.py``).
        """
        if self._mqtt_publisher is None:
            return
        fc = await self._aligned_forecast()
        timestamps = [datetime.fromisoformat(t) for t in fc["timestamps"]]
        if not timestamps:
            return
        prices = fc.get("variable_prices") or fc["prices"]
        estimated = fc.get("variable_price_is_estimated") or fc.get("price_is_estimated") or []
        slots = build_price_slots(
            timestamps,
            prices,
            fc["export_prices"],
            fc["pv_kw"],
            fc["consumption_kw"],
            [bool(e) for e in estimated] or [False] * len(timestamps),
        )
        past = [
            (p.timestamp, float(p.value))
            for p in (self._last_variable_price_pts or self._last_forecast_pts.get(ForecastQuantity.PRICE, []))
        ]
        curve = self._price_history.update(slots, datetime.now(timezone.utc), past)
        await self._mqtt_publisher.publish_price_curve(curve, int(fc["step_minutes"]))

    async def _publish_savings_profiles(self) -> None:
        """Tell Home Assistant which profiles there are (their entities)."""
        if self._mqtt_publisher is None:
            return
        await self._mqtt_publisher.set_savings_profiles(
            [(p.entity_id, p.name) for p in self._profiles.values()])
        await self._publish_savings()

    async def _publish_savings(self) -> None:
        """Push each profile's all-time savings totals and planned saving to
        Home Assistant, whatever the UI shows."""
        if self._mqtt_publisher is None:
            return
        today = datetime.now(UTC).astimezone().date()
        profiles = self.__dict__.get("_profiles") or {FIRST_PROFILE: self._profile(FIRST_PROFILE)}
        for pid, profile in profiles.items():
            if pid == FIRST_PROFILE:
                # Slots from before wear was booked with them get it here.
                rows = await self._storage.query_savings_slots(
                    datetime.min.replace(tzinfo=timezone.utc),
                    datetime.max.replace(tzinfo=timezone.utc))
                totals = _savings_totals(_with_battery_wear(rows, self._savings.batteries))
            else:
                totals = {"real": await self._storage.savings_total(pid)}
            planned = self._planned_of(pid)
            by_day = {d["date"]: d["planned"] for d in (planned or {}).get("days", [])}
            await self._mqtt_publisher.publish_savings(totals, {
                "planned_today": by_day.get(today.isoformat()),
                "planned_tomorrow": by_day.get((today + timedelta(days=1)).isoformat()),
            }, entity_id=profile.entity_id)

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
          (``core/driving_habits.likely_arrival``: evening by evening, the SoC
          carried down by each day's use, an evening below the car's
          ``plug_in_threshold_pct`` skipped; the evening before a day
          override's deadline counts as likely), with the SoC expected then,
          towards the next weekly target or override after it, else the
          learned need of the next day by its usual departure.
        - Without: assumed plugged in from the next step on with its current
          SoC, towards the next weekly target or override.

        Two cars expecting the same charger: the earlier target gets it.  Why
        a car has no session is kept in ``_expected_why`` (for the API)."""
        from ..core.driving_habits import likely_arrival

        now = now or datetime.now(UTC)
        plan_end = max(plan_end or horizon_end, horizon_end)
        step = timedelta(minutes=self._optimizer._step_min)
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
            # back at their end with its reserve (core/journeys).
            car_days = self._car_days(vid, now)
            gone = [(p.leave.astimezone(UTC), p.back.astimezone(UTC))
                    for p in (car_days.away if car_days is not None else [])]
            if use_habits:
                used = None
                left = self._ev_left_soc.get(vid)
                tz = learner.tz
                if left is not None and left[1].astimezone(tz).date() == now.astimezone(tz).date():
                    used = max(0.0, (left[0] - state.soc_pct) / 100.0 * template.capacity_kwh)
                walk = likely_arrival(
                    habits, now, tz, state.soc_pct, template.capacity_kwh,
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
        from ..core.driving_habits import next_departure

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
        charging it later is expected to cost (``core/driving_habits``).

        Not for a PV-only, overdue or unreachable goal: it stays as it is."""
        from ..core.driving_habits import later_charging_price, quantile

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

    async def _virtual_history(
        self, device_id: str, begin: datetime, end: datetime, *, hourly: bool,
    ) -> list[dict[str, Any]] | None:
        """History rows of a consumer without a meter (``generic_consumer``)
        from its learned forecast's source: the measured total minus the
        consumers that have their own meter, per hour.  ``None`` for every
        other device, and when that source cannot be read."""
        spec = self._cfg.devices.get(device_id)
        provider = getattr(self, "_device_forecast_providers", {}).get(device_id)
        if spec is None or spec.type != "generic_consumer" or not hasattr(provider, "hourly_history"):
            return None
        try:
            watts: dict[datetime, float] = await provider.hourly_history(begin, end)
        except Exception as exc:  # noqa: BLE001
            _log.debug("No derived history for %s: %s", device_id, exc)
            return None
        step = timedelta(hours=1) if hourly else timedelta(minutes=5)
        rows: list[dict[str, Any]] = []
        for hour in sorted(watts):
            value = round(watts[hour], 1)
            t = hour
            while t < hour + timedelta(hours=1):
                if begin <= t < end:
                    rows.append({"t": t.isoformat(), "power_w": value, "soc_pct": None,
                                 "pos_w": max(value, 0.0), "neg_w": 0.0})
                t += step
        return rows

    async def _device_energy(self, start: datetime, end: datetime) -> dict[str, dict[str, float]]:
        """Energy per device in ``[start, end)``: what it took (``in_kwh``),
        what it gave (``out_kwh``) and its highest mean power of a bucket
        (``peak_w``).  A consumer without a meter gets its derived history."""
        hourly = end - start > timedelta(days=3) or start < datetime.now(UTC) - HISTORY_5M_RETENTION
        bucket_h = 1.0 if hourly else 5.0 / 60.0
        out: dict[str, dict[str, float]] = {}
        for device in self._registry.all():
            did = device.device_id
            virtual = await self._virtual_history(did, start, end, hourly=hourly)
            if virtual is not None:
                samples = [(r["pos_w"] or 0.0, r["neg_w"] or 0.0) for r in virtual]
            else:
                rows = await self._storage.query_history(did, start, end, hourly=hourly)
                samples = [
                    (r.pos_w or 0.0, r.neg_w or 0.0)
                    for r in rows if start <= r.timestamp < end and r.power_w is not None
                ]
            if not samples:
                continue
            out[did] = {
                "in_kwh": round(sum(p for p, _ in samples) * bucket_h / 1000.0, 3),
                "out_kwh": round(sum(n for _, n in samples) * bucket_h / 1000.0, 3),
                "peak_w": round(max(max(p, n) for p, n in samples), 1),
            }
        return out

    def _baseline_inputs(self) -> BaselineInputs | None:
        """The devices the household baseline is computed from
        (``core/baseline``): the meter of the default tariff with the solar
        systems and batteries behind it, else the grid connection with all
        of them; and the loads that are forecast or planned on their own."""
        default_tariff = self._cfg.default_tariff_id or ""
        zone = self._tariff_zones.get(default_tariff)
        if zone is not None and zone.meter_ids:
            meters, producers, storages = zone.meter_ids, zone.producer_ids, zone.storage_ids
            whole_site = False
        elif self._grid_meter_id:
            meters = [self._grid_meter_id]
            producers = [d.device_id for d in self._registry.by_category(DeviceCategory.PV)]
            storages = [d.device_id for d in self._registry.by_category(DeviceCategory.BATTERY)]
            whole_site = True
        else:
            return None
        loads = taken_off(
            self._cfg.devices, getattr(self, "_device_forecast_providers", {}),
            default_tariff or None, whole_site=whole_site,
            tariff_of=self._cfg.tariff_resolution().import_tariff_of,
        )
        return BaselineInputs(
            meter_ids=tuple(meters), producer_ids=tuple(producers), storage_ids=tuple(storages),
            load_ids=tuple(d for d in loads if self._registry.get(d) is not None),
        )

    def _configure_baseline(self) -> None:
        device = self._registry.get(self._baseline_id) if self._baseline_id else None
        if device is None or not hasattr(device, "configure"):
            return
        inputs = self._baseline_inputs()
        if inputs is None:
            _log.warning("Baseline %r: no meter to compute it from", self._baseline_id)
            return
        device.configure(inputs)
        importer = getattr(self, "_history_importers", {}).get(self._baseline_id)
        if importer is not None and hasattr(importer, "loads"):
            importer.loads = self._baseline_load_entities()
        _log.info(
            "Baseline %r: %s + solar %s − batteries %s − %s", self._baseline_id,
            list(inputs.meter_ids), list(inputs.producer_ids), list(inputs.storage_ids),
            list(inputs.load_ids),
        )

    def _baseline_parts(self, device_id: str) -> dict[str, list[str]] | None:
        """For the baseline device: what it is calculated from, for the UI."""
        if device_id != getattr(self, "_baseline_id", None):
            return None
        device = self._registry.get(device_id)
        inputs = getattr(device, "inputs", None)
        if inputs is None:
            return None
        return {"meters": list(inputs.meter_ids), "solar": list(inputs.producer_ids),
                "batteries": list(inputs.storage_ids), "taken_off": list(inputs.load_ids)}

    def _baseline_load_entities(self) -> dict[str, str | None]:
        """Per load the baseline does not contain: the Home Assistant entity
        with its past power (its own ``history:``, else the sensor it reads),
        for the import of the baseline's past data."""
        inputs = self._baseline_inputs()
        out: dict[str, str | None] = {}
        for load_id in inputs.load_ids if inputs else ():
            spec = self._cfg.devices.get(load_id)
            source = (spec.history or {}).get("power") if spec is not None else None
            if isinstance(source, dict):
                source = source.get("entity")
            out[load_id] = (source if isinstance(source, str) and source
                            else spec.bound_entity(_Capability.POWER_W) if spec is not None else None)
        return out

    def _device_relations(self, spec: DeviceSpec | None) -> dict[str, Any]:
        """What a device is for and how it hangs together with others, for
        the UI: ``purpose`` groups the devices; ``controlled_by`` / ``controls``
        say which switch executes which device's plan (shown as one device)."""
        if spec is None:
            return {"purpose": None, "controlled_by": None, "controls": []}
        specs = self._cfg.devices
        return {
            "purpose": device_purpose(spec, specs).value,
            "controlled_by": spec.controlled_by if spec.controlled_by in specs else None,
            "controls": controlled_devices(spec.id, specs),
        }

    # -- comparison profiles (core/savings_profiles) -------------------------

    def _profile_site(self) -> Site:
        """The devices comparison profiles are resolved against.

        Raises RuntimeError while a start-up has not found the PV yet: an
        unknown PV must not read as "this installation has no PV" (it would
        drop the levels that need PV and give the house without PV a PV)."""
        if self.__dict__.get("_profile_devices_known") is False:
            raise RuntimeError("comparison profiles resolved before the devices are known")
        specs = getattr(getattr(self, "_cfg", None), "devices", {}) or {}
        thresholds = getattr(self, "_threshold_constraints", []) or []
        chargers = getattr(getattr(self, "_fleet", None), "chargers", {}) or {}
        labels = {i: spec.display_name for i, spec in specs.items()}
        labels.update({tc.device_id: tc.label or tc.device_id for tc in thresholds})
        return Site(
            pv=getattr(self, "_pv_device_id", None),
            batteries=[sc.device_id for sc in getattr(self, "_storage_constraints", []) or []],
            chargers={cid: float(spec.params.get("min_power_kw", 1.38))
                      for cid, spec in chargers.items()},
            devices=[tc.device_id for tc in thresholds],
            labels=labels,
        )

    def _trackers(self) -> dict[int, SavingsTracker]:
        """The tracker of every comparison profile recorded."""
        return self.__dict__.get("_profile_trackers") or {FIRST_PROFILE: self._savings}

    def _planned_of(self, pid: int) -> dict[str, Any] | None:
        """The active plan's planned saving in profile *pid*."""
        return (self.__dict__.get("_planned_savings") or {}).get(pid)

    def _profile(self, pid: int) -> Profile | None:
        """Stored profile *pid*; user profile 1 as the chargers' settings
        make it while none is stored yet."""
        profile = (self.__dict__.get("_profiles") or {}).get(pid)
        if profile is None and pid == FIRST_PROFILE and not self.__dict__.get("_profiles"):
            fleet = getattr(self, "_fleet", None)
            chargers = getattr(fleet, "chargers", {}) or {}
            profile = Profile(
                FIRST_PROFILE, "Without Nornwatt", USER, FIRST_ENTITY, datetime.now(UTC),
                settings=from_charger_params(
                    self._profile_site(), {cid: spec.params for cid, spec in chargers.items()}))
        return profile

    def _resolved(self, pid: int) -> Resolved:
        profile = self._profile(pid)
        if profile is None:
            raise KeyError(pid)
        return resolve(profile, self._profile_site())

    def _primary_profile(self) -> int:
        """The profile shown and asked for by default: the first user
        profile, else the first profile."""
        profiles = self.__dict__.get("_profiles") or {}
        users = [pid for pid, p in profiles.items() if p.kind == USER]
        if users:
            return min(users)
        return next(iter(profiles), FIRST_PROFILE)

    def _inputs_profile(self) -> int:
        """The profile whose slots carry what every profile shares (the
        import price as booked, the energy): the default one, unless it is
        still being filled while another one is complete."""
        primary = self._primary_profile()
        trackers = self.__dict__.get("_profile_trackers") or {}
        if primary in trackers and trackers[primary].state.baseline < BASELINE_VERSION:
            ready = [pid for pid, t in trackers.items() if t.state.baseline >= BASELINE_VERSION]
            if ready:
                return ready[0]
        return primary

    def _profile_id(self, profile: int | None) -> int:
        """*profile* as asked for by the API (None: the default one)."""
        if profile is None:
            return self._primary_profile()
        if profile not in self._trackers():
            raise HTTPException(status_code=404, detail=f"no comparison profile {profile}")
        return profile

    def _tracker_of(self, pid: int) -> SavingsTracker:
        return self._trackers().get(pid) or self._savings

    def _new_tracker(
        self, profile: Profile, state: SavingsState | None,
        batteries: Sequence[StorageConstraints] | None = None, step: int | None = None,
    ) -> SavingsTracker:
        """The accounting of *profile*'s uncontrolled house."""
        resolved = resolve(profile, self._profile_site())
        current = getattr(self, "_savings", None)
        tracker = SavingsTracker(
            batteries if batteries is not None
            else current.batteries if current is not None else self._storage_constraints,
            step_minutes=step or (current._step_minutes if current is not None
                                  else self._optimizer._step_min),
            state=state,
            devices=self._threshold_constraints,
            power_charges=self._power_charges,
            chargers=resolved.chargers,
            house=resolved.house,
        )
        if current is not None:
            for device_id, (model, ambient) in current._thermal.items():
                tracker.set_thermal_model(device_id, model, ambient)
        return tracker

    async def _setup_profiles(self) -> None:
        """Load the comparison profiles and build a tracker for each.

        On the first start with profiles, the uncontrolled house of before
        (the chargers' ``baseline`` / ``baseline_start`` settings, which are
        read only here) becomes user profile 1 with everything recorded for
        it.  The built-ins that apply to the devices and are missing are
        added; one that no longer applies is kept but not recorded."""
        site = self._profile_site()
        rows = await self._storage.load_savings_profiles()
        now = datetime.now(UTC)
        if not rows:
            first = await self._storage.query_savings_slots(
                datetime.min.replace(tzinfo=UTC), now, limit=1)
            settings = from_charger_params(
                site, {cid: spec.params for cid, spec in self._fleet.chargers.items()})
            await self._storage.add_savings_profile(
                "Without Nornwatt", USER, FIRST_ENTITY, settings,
                first[0]["slot_start"] if first else now, profile_id=FIRST_PROFILE)
            _log.info("Savings: the uncontrolled house of the device settings is now user "
                      "profile 1 (%s)", ", ".join(
                          f"{cid}: {c['baseline']}" for cid, c in settings["chargers"].items()) or "-")
        have = {r["key"] for r in rows if r["kind"] == BUILTIN}
        applicable = applicable_builtins(site)
        for spec in applicable:
            if spec.key not in have:
                await self._storage.add_savings_profile(
                    display_name(spec, site), BUILTIN, spec.entity_id, {}, now, key=spec.key)
                _log.info("Savings: built-in comparison profile %r added", display_name(spec, site))
        rows = await self._storage.load_savings_profiles()
        order = {spec.key: i for i, spec in enumerate(applicable)}
        specs = {spec.key: spec for spec in applicable}
        # The name comes from the code by key, so a rename reaches stored rows too.
        builtins = sorted((Profile(**{**r, "name": display_name(specs[r["key"]], site)})
                           for r in rows if r["kind"] == BUILTIN and r["key"] in order),
                          key=lambda p: order[p.key or ""])
        for r in rows:
            if r["kind"] == BUILTIN and r["key"] not in order:
                _log.warning(
                    "Savings: built-in comparison profile %r (id %d) is stored but not recorded: "
                    "on these devices it is the same house as a level before it",
                    r["name"], r["id"])
        users = [Profile(**r) for r in rows if r["kind"] == USER]
        self._profiles = {p.id: p for p in [*users, *builtins]}
        self._profile_trackers = {}
        self._savings = None  # type: ignore[assignment]
        repair = []
        for profile in self._profiles.values():
            state = await self._load_savings_state(profile.id)
            tracker = self._new_tracker(profile, state)
            if tracker.state.repaired < PROFILE_REPAIR:
                # Recomputed once from the history, with the next ticks (a
                # tracker without a state is filled from it anyway).
                tracker.state.baseline = 0
                tracker.state.repaired = PROFILE_REPAIR
                if state is not None:
                    repair.append(profile.name)
            self._profile_trackers[profile.id] = tracker
        if repair:
            _log.info("Savings: the recorded slots of %s are recomputed once from the history",
                      ", ".join(repr(n) for n in repair))
        self._savings = self._profile_trackers[self._primary_profile()]
        self._check_profile_houses()

    def _check_profile_houses(self) -> None:
        """Log a warning for every profile whose tracker runs another house
        than the one the listing resolves for it."""
        site = self._profile_site()
        for pid, tracker in self._trackers().items():
            profile = self._profile(pid)
            if profile is None:
                continue
            resolved = resolve(profile, site)
            if tracker.house != resolved.house or tracker._chargers != resolved.chargers:
                _log.warning(
                    "Savings: comparison profile %r is recorded with another house than it "
                    "is listed with (recorded: %s, %s; listed: %s, %s)",
                    profile.name, tracker.house, tracker._chargers,
                    resolved.house, resolved.chargers)

    async def _since(self, pid: int) -> datetime | None:
        """Start of the first slot recorded for profile *pid*."""
        first = await self._storage.query_savings_slots(
            datetime.min.replace(tzinfo=UTC), datetime.now(UTC), profile=pid, limit=1)
        return first[0]["slot_start"] if first else None

    async def _profiles_json(self) -> dict[str, Any]:
        """Every comparison profile with what each device does in it and
        since when it has data (``/api/savings/profiles``)."""
        site = self._profile_site()
        # A built-in that is the same house as a user profile is recorded
        # but not listed: it would show the same figures twice.
        duplicates = same_as_user(self._profiles.values(), site)
        out = []
        for pid, profile in self._profiles.items():
            if pid in duplicates:
                continue
            resolved = resolve(profile, site)
            since = await self._since(pid)
            out.append({
                "id": pid, "name": profile.name, "kind": profile.kind,
                "key": profile.key, "entity_id": profile.entity_id,
                "entities": self._profile_entities(profile.entity_id),
                "created_at": profile.created_at.isoformat(),
                "since": since.isoformat() if since else None,
                "pending": self._tracker_of(pid).state.baseline < BASELINE_VERSION,
                "devices": [{**d, "text": self._device_profile_text(d)} for d in resolved.devices],
                "settings": profile.settings,
            })
        return {
            "default": self._primary_profile(),
            "max_user_profiles": MAX_USER_PROFILES,
            "profiles": out,
            # What a new user profile can choose per device: the option
            # fields of its kind (the config UI's specs), the default values,
            # and the choices that need PV.
            "devices": [
                {"device_id": d["device_id"], "kind": d["kind"], "label": d["label"],
                 "fields": options_json(d["kind"]), "default": d["options"],
                 **({"needs_pv": {"choices": sorted(NEEDS_PV), "reason": NEEDS_PV_REASON}}
                    if d["kind"] == "charger" else {})}
                for d in resolve(Profile(0, "", USER, "", datetime.now(UTC)), site).devices
            ],
        }

    @staticmethod
    def _profile_entities(entity_id: str) -> list[dict[str, str | None]]:
        """The Home Assistant entities a profile publishes."""
        from ..plugins.mqtt_publisher import savings_entities
        return savings_entities(entity_id)

    def _device_profile_text(self, entry: Mapping[str, Any]) -> str:
        """What a device does in a profile, for the page: a present battery
        with its meter and what it leaves there."""
        if entry["kind"] == "battery" and entry["setting"] != "absent":
            sc = next((x for x in self._storage_constraints if x.device_id == entry["device_id"]), None)
            if sc is not None:
                text = (_BATTERY_BASELINE_TEXT.get(sc.own_meter, _BATTERY_BASELINE_TEXT["zone"])
                        + _regulation_text(self._regulation_of(sc)) + battery_timer_text(entry))
                return text + (" (added after the profile was made: its default)"
                               if entry.get("added") else "")
        return device_text(entry)

    async def create_profile(self, name: Any, entity_id: Any, settings: Any) -> dict[str, Any]:
        """Save a new user profile; it is recorded from now on and filled
        from the history still there with the next control tick.  Raises
        ValueError with what is wrong."""
        name = str(name or "").strip()
        problems: list[str] = []
        if not name or len(name) > 60:
            problems.append("name: 1 to 60 characters")
        users = [p for p in self._profiles.values() if p.kind == USER]
        if len(users) >= MAX_USER_PROFILES:
            problems.append(f"at most {MAX_USER_PROFILES} user profiles: delete one first")
        stored = await self._storage.load_savings_profiles()
        if (problem := check_entity_id(entity_id, [r["entity_id"] for r in stored])) is not None:
            problems.append(problem)
        clean, setting_problems = check_settings(self._profile_site(), settings)
        problems += setting_problems
        if problems:
            raise ValueError("; ".join(problems))
        now = datetime.now(UTC)
        pid = await self._storage.add_savings_profile(name, USER, str(entity_id), clean, now)
        profile = Profile(pid, name, USER, str(entity_id), now, settings=clean)
        self._profiles[pid] = profile
        # Its state starts at baseline 0: the next tick fills it from the
        # history (``_rebuild_savings``).
        tracker = self._new_tracker(profile, None)
        tracker.state.repaired = PROFILE_REPAIR   # made after the repairs: none to do
        self._profile_trackers[pid] = tracker
        self._savings = self._profile_trackers[self._primary_profile()]
        _log.info("Savings: user profile %d %r created", pid, name)
        self._check_profile_houses()
        await self._publish_savings_profiles()
        return next(p for p in (await self._profiles_json())["profiles"] if p["id"] == pid)

    async def delete_profile(self, pid: int) -> None:
        """Delete a user profile with its slots, state and entities."""
        profile = self._profiles.get(pid)
        if profile is None:
            raise KeyError(pid)
        if profile.kind != USER:
            raise ValueError("built-in profiles cannot be deleted")
        await self._storage.delete_savings_profile(pid)
        del self._profiles[pid]
        self._profile_trackers.pop(pid, None)
        self._planned_savings.pop(pid, None)
        self._savings = self._profile_trackers[self._primary_profile()]
        _log.info("Savings: user profile %d %r deleted", pid, profile.name)
        if self._mqtt_publisher is not None:
            await self._mqtt_publisher.remove_savings_profile(profile.entity_id)
        await self._publish_savings_profiles()

    def _ledger_rows(self) -> list[dict[str, Any]]:
        """Per battery: stored energy, the planner's value of a stored kWh and
        what the energy in it cost to store, its wear included (see
        ``/api/ledger``)."""
        paid = self._savings.state.real
        return [
            {
                "device_id": sc.device_id,
                "cost_basis_eur_per_kwh": self._ledger.cost_basis(sc.device_id),
                "paid_eur_per_kwh": (
                    paid[sc.device_id].cost_per_kwh
                    if sc.device_id in paid and paid[sc.device_id].stored_kwh > 1e-9 else None
                ),
                "stored_energy_kwh": self._ledger.stored_energy(sc.device_id),
                "capacity_kwh": sc.capacity_kwh,
                "wear_eur_per_kwh": sc.degradation_cost_per_kwh,
                # A setting of the plan, not a cost: booked nowhere.
                "trade_margin_eur_per_kwh": sc.planning_margin_per_kwh,
            }
            for sc in self._storage_constraints
        ]

    def _savings_groups(self, pid: int | None = None) -> list[dict[str, Any]]:
        """Controlled device groups the Savings tab shows one panel each for,
        in comparison profile *pid* (None: the default one): PV where the
        profile has none, the batteries together, each car, each threshold
        device.  ``id`` is the key in a slot's ``components`` / ``detail``;
        ``baseline`` says what the device does in the profile's uncontrolled
        house (one line per device)."""
        pid = self._primary_profile() if pid is None else pid
        devices = ({d["device_id"]: d for d in self._resolved(pid).devices}
                   if self._profile(pid) is not None else {})
        specs = self._cfg.devices

        def line(device_id: str, label: str, fallback: str) -> dict[str, Any]:
            entry = devices.get(device_id)
            return {"device_id": device_id, "label": label,
                    "setting": entry["setting"] if entry else None,
                    "text": self._device_profile_text(entry) if entry else fallback}

        groups: list[dict[str, Any]] = []
        pv = devices.get(getattr(self, "_pv_device_id", None) or "")
        if pv is not None and pv["setting"] == "absent":
            groups.append({
                "id": PV_COMPONENT, "kind": "pv", "label": "PV",
                "baseline": [line(pv["device_id"], pv["label"], "")],
            })
        if self._storage_constraints:
            groups.append({
                "id": "batteries", "kind": "batteries", "label": "Batteries",
                # Their saving is net of wear; the totals say how much that is.
                "wear": any(sc.degradation_cost_per_kwh > 0 for sc in self._storage_constraints),
                "baseline": [
                    line(sc.device_id,
                         specs[sc.device_id].display_name if sc.device_id in specs else sc.device_id,
                         _BATTERY_BASELINE_TEXT.get(sc.own_meter, _BATTERY_BASELINE_TEXT["zone"])
                         + _regulation_text(self._regulation_of(sc)))
                    for sc in self._storage_constraints
                ],
            })
        if self._power_charges:
            groups.append({"id": POWER_COMPONENT, "kind": "power", "label": "Power charges"})
        # Savings are kept per charger (whichever car charged there), named
        # after the charger's default vehicle.
        for cid, spec in self._fleet.chargers.items():
            default = spec.params.get("default_vehicle")
            label = (self._fleet.vehicles[default].display_name if default else spec.display_name)
            # ``vehicle_id``: the car whose page shows this group (none for a
            # charger without a default car: the charger's own page).
            groups.append({"id": cid, "kind": "car", "label": label, "vehicle_id": default,
                           "charger_id": cid,
                           "baseline": [line(cid, spec.display_name, "")]})
        for tc in self._threshold_constraints:
            groups.append({
                "id": tc.device_id, "kind": "device", "label": tc.label or tc.device_id,
                "unit": tc.unit, "bottom_threshold": tc.bottom_threshold,
                "top_threshold": tc.top_threshold,
                "baseline": [line(tc.device_id, tc.label or tc.device_id,
                                  "a plain thermostat: on at one threshold, off at the other")],
            })
        return groups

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
        (core/power_curve); at a charger with a lower limit the car follows
        the charger, which says nothing about the car."""
        from ..assets.loader import charger_limits
        from ..core.power_curve import CHARGE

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
        from ..plugins.learned.regulation import regulating_direction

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
        from ..plugins.learned.on_power import (
            find_unbound_power_sensors,
            switches_without_power_sensor,
        )
        try:
            self._unbound_power_sensors = await find_unbound_power_sensors(
                switches_without_power_sensor(self._cfg.devices), self._build_ctx.ha_client,
            )
        except Exception as exc:  # noqa: BLE001 — a hint only
            _log.debug("Looking for unbound power sensors failed: %s", exc)

    async def _reload_quietly(self) -> None:
        try:
            await self.reload_config()
        except Exception as exc:  # noqa: BLE001 — the next start picks it up
            _log.warning("Reload for a newly known power while on failed: %s", exc)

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
        coming = (day_ahead_window_end(now, lead) - timedelta(hours=12)).astimezone().date()
        if coming <= now.astimezone().date() or coming == self._day_ahead_flagged:
            return False
        self._day_ahead_flagged = coming
        return True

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

        api = FastAPI(title="Nornwatt", version=version_label(), lifespan=lifespan)

        @api.get("/health")
        async def health() -> dict:
            """Liveness probe endpoint used by container health checks."""
            return {"status": "ok", "configuration": self.configuration_state()["state"]}

        @api.get("/api/version")
        async def get_version() -> dict:
            """Version of the running build (shown in the UI, asked for in problem reports)."""
            return version_info()

        @api.get("/api/appearance")
        async def get_appearance() -> dict:
            """The colour palette and groups, and the colours configured for
            the groups and devices (``core/appearance``; the UI resolves what
            is drawn).  ``/api/status`` repeats the configured part, so a
            change shows on every open display."""
            return {**palette_payload(), "configured": self.appearance_state()}

        async def _status_payload() -> dict:
            """Live snapshot: grid power, price, device states, setpoints, ledger.

            Shared by ``GET /api/status`` (poll) and ``GET /api/stream`` (SSE push).
            """
            now = datetime.now(timezone.utc)

            self._sync_ledger_stored_energy_from_soc()

            grid_power_w = 0.0
            if self._grid_meter_id:
                s = self._registry.latest_state(self._grid_meter_id)
                if s and s.power_w is not None:
                    grid_power_w = s.power_w

            current_price = 0.0
            if self._default_tariff is not None:
                try:
                    current_price = await self._default_tariff.price_at(now)
                except Exception:  # noqa: BLE001
                    pass

            device_states_map = {
                d.device_id: st
                for d in self._registry.all()
                if (st := self._registry.latest_state(d.device_id)) is not None
            }

            tariff_prices_status = await self._fetch_tariff_prices(now)
            market_breakdown = self._compute_zone_market_breakdown(
                tariff_prices_status,
                device_states_map,
            )

            live = LiveSituation(
                timestamp=now,
                grid_power_w=grid_power_w,
                dt_hours=0.0,
                device_states=device_states_map,
                current_price_eur_per_kwh=current_price,
                pv_opportunity_price_eur_per_kwh=self._pv_opportunity_price,
                pv_power_w=(
                    abs(ps.power_w)
                    if self._pv_device_id
                    and (ps := self._registry.latest_state(self._pv_device_id)) is not None
                    and ps.power_w is not None
                    else 0.0
                ),
                storage_cost_bases=self._ledger.all_cost_bases(),
                default_zone_grid_power_w=self._default_zone_grid_power_w(device_states_map),
                secondary_price_eur_per_kwh=self._secondary_import_price(
                    tariff_prices_status, device_states_map,
                ),
            )

            setpoint_rows = self._control_loop._compute_setpoints(live)
            behaviours = self._control_loop.behaviours(setpoint_rows, live)

            devices_payload = []
            controls = self.control_modes()
            for s in device_states_map.values():
                spec = self._cfg.devices.get(s.device_id)
                devices_payload.append(
                    {
                        "device_id": s.device_id,
                        "label": (
                            spec.display_name if spec is not None
                            else s.device_id.replace("_", " ").title()
                        ),
                        "category": spec.category.value if spec is not None else None,
                        "power_w": s.power_w,
                        "soc_pct": s.soc_pct,
                        # A battery charging on its own whatever it is sent
                        # (it calibrates its state of charge): with this power.
                        "forced_charge_w": s.forced_charge_w,
                        "available": s.available,
                        "timestamp": s.timestamp.isoformat(),
                        "is_virtual": spec is not None and spec.type == "generic_consumer",
                        **self._device_relations(spec),
                        "control": self.effective_control(s.device_id),
                        "control_targets": self.control_targets(s.device_id),
                        "forecast_power_w": await _virtual_forecast_power_w(
                            spec, getattr(self, "_device_forecast_providers", {}).get(s.device_id)
                        ),
                        # The baseline: calculated from these devices.
                        "calculated_from": self._baseline_parts(s.device_id),
                        # A power sensor of the switch's HA device, not bound.
                        "unbound_power_sensor": self._unbound_power_sensors.get(s.device_id),
                    }
                )
            # Devices that have not answered once since the start (unreachable):
            # shown as unavailable rather than left out.
            if self._first_poll_done.is_set():
                for device in self._registry.all():
                    if device.device_id in device_states_map:
                        continue
                    spec = self._cfg.devices.get(device.device_id)
                    devices_payload.append({
                        "device_id": device.device_id,
                        "label": self._label(device.device_id),
                        "category": device.category.value,
                        "power_w": None,
                        "soc_pct": None,
                        "available": False,
                        "timestamp": None,
                        "is_virtual": spec is not None and spec.type == "generic_consumer",
                        **self._device_relations(spec),
                        "control": self.effective_control(device.device_id),
                        "control_targets": self.control_targets(device.device_id),
                        "forecast_power_w": None,
                        "calculated_from": self._baseline_parts(device.device_id),
                        "unbound_power_sensor": self._unbound_power_sensors.get(device.device_id),
                    })

            return {
                "configuration": self.configuration_state(),
                "appearance": self.appearance_state(),
                "timestamp": now.isoformat(),
                "planning": self._plan_active_count > 0,
                "grid_power_w": grid_power_w,
                "current_price_eur_per_kwh": current_price,
                "pv_opportunity_price_eur_per_kwh": self._pv_opportunity_price,
                "dry_run": self._dry_run,
                # Observe mode per device the control loop commands (#134).
                "control": controls,
                "failsafe": self._failsafe.to_dict(),
                # Active alerts of the health checks (#67); GET /api/alerts
                # adds the history.
                "alerts": self._alerts.summary(),
                "devices": devices_payload,
                "setpoints": [
                    {
                        "device_id": did,
                        "setpoint_w": sp,
                        # Observe mode: what would be sent; nothing is.
                        "observed": did in self._observed,
                        "behaviour": b.value if (b := behaviours.get(did)) is not None else None,
                        "mode": mode,
                        "grid_allowed": intent.grid_allowed if intent is not None else None,
                        "export_allowed": intent.export_allowed if intent is not None else None,
                        "category": (
                            dev.category.value
                            if (dev := self._registry.get(did)) is not None
                            else None
                        ),
                    }
                    for did, sp, mode, intent in setpoint_rows
                ],
                "ledger": self._ledger_rows(),
                "market_prices": {
                    tid: float(parts.get("price_eur_per_kwh", 0.0))
                    for tid, parts in market_breakdown.items()
                },
                "market_price_breakdown": market_breakdown,
                "power_charges": self.power_charge_status(),
            }

        @api.get("/api/status")
        async def get_status() -> dict:
            """Live snapshot (poll variant of /api/stream)."""
            return await _status_payload()

        @api.get("/api/stream")
        async def stream(request: Request) -> StreamingResponse:
            """Server-Sent Events: pushes a ``status`` event every few seconds
            and a ``plan`` event whenever a new plan is published, so the UI
            updates without polling."""
            interval_s = 3.0

            async def gen():
                last_plan_seq = self._plan_seq
                while True:
                    if self._api_stopping.is_set() or await request.is_disconnected():
                        return
                    try:
                        payload = await _status_payload()
                        yield f"event: status\ndata: {json.dumps(payload)}\n\n"
                    except Exception:  # noqa: BLE001
                        _log.debug("SSE status payload failed", exc_info=True)
                    if self._plan_seq != last_plan_seq:
                        last_plan_seq = self._plan_seq
                        yield "event: plan\ndata: {}\n\n"
                    # Sleep, but end the stream at once when the server stops.
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self._api_stopping.wait(), interval_s)

            return StreamingResponse(
                gen(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-store",
                    "Connection": "keep-alive",
                    # Disable proxy buffering (nginx / HASS ingress) so events
                    # arrive immediately.
                    "X-Accel-Buffering": "no",
                },
            )

        @api.get("/api/alerts")
        async def get_alerts(hours: float = 168.0) -> dict:
            """Health checks: the active alerts (most severe first), the alerts
            cleared in the last *hours*, every alert that can be raised with
            this configuration (``catalog``) and where alerts are sent
            (``channels``)."""
            return await self._alerts.payload(max(0.0, min(hours, 24.0 * 366)))

        @api.get("/api/plan")
        async def get_plan(detail: bool = False) -> dict:
            """Active EnergyPlan: all intents with planned power and mode.

            ``detail=true`` returns every field of each flow (load, storage
            and EV power, stored energy per battery, prices — the plan's
            economics) instead of the slim set the UI needs.
            """
            plan = self._display_plan or self._control_loop._active_plan
            if plan is None:
                return {"created_at": None, "step_minutes": self._optimizer._step_min, "intents": []}
            return _plan_payload(plan, detail)

        def _plan_payload(
            plan: EnergyPlan,
            detail: bool,
            start: datetime | None = None,
            end: datetime | None = None,
        ) -> dict:
            """JSON view of *plan*; flows/intents limited to ``[start, end)``."""
            def keep(ts: datetime) -> bool:
                ts = _as_utc(ts)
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
            start = _as_utc(start)
            end = _as_utc(end) if end is not None else datetime.now(timezone.utc)
            return {"snapshots": await self._storage.list_plan_snapshots(start, end)}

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
                plan = await self._storage.load_plan_snapshot(midnight, day_ahead_only=True)
            else:
                plan = await self._storage.load_plan_snapshot(_as_utc(at))
            if plan is None:
                raise HTTPException(status_code=404, detail="no stored plan")
            return _plan_payload(
                plan, detail,
                _as_utc(start) if start is not None else None,
                _as_utc(end) if end is not None else None,
            )

        @api.get("/api/plan/snapshot/inputs")
        async def get_plan_snapshot_inputs(at: datetime) -> JSONResponse:
            """The optimizer's inputs of the plan made at exactly *at* (its
            ``created_at``): the context it was solved from, to make it again
            (``replay``, #68).  404 for plans from before inputs were recorded."""
            blob = await self._storage.load_plan_inputs(_as_utc(at))
            if blob is None:
                raise HTTPException(status_code=404, detail="no recorded inputs for this plan")
            return JSONResponse(decompress_inputs(blob))

        @api.get("/api/execution")
        async def get_execution(
            start: datetime, end: datetime | None = None, device_ids: str = ""
        ) -> dict:
            """Control execution log in ``[start, end)``: per slot and device
            the dominant intent mode, time-averaged planned power, setpoint
            sent and measured power (W, + = charge/consume).  ``observed``:
            the device was in observe mode, ``setpoint_w`` is what would have
            been sent."""
            start = _as_utc(start)
            end = _as_utc(end) if end is not None else datetime.now(timezone.utc)
            if end - start > timedelta(days=8):
                raise HTTPException(status_code=400, detail="window is limited to 8 days")
            ids = [d.strip() for d in device_ids.split(",") if d.strip()]
            return {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "slots": await self._storage.query_execution(start, end, ids or None),
            }

        @api.get("/api/savings")
        async def get_savings(
            hours: float = 24.0 * 30, bucket: str | None = None, days: int | None = None,
            profile: int | None = None,
        ) -> dict:
            """Savings against the simulated uncontrolled house of comparison
            profile *profile* (default: the first user profile) over the
            last *days* local calendar days (today included), or else the
            rolling window of the last *hours*, totalled and per *bucket*
            (``hour`` / ``day`` / ``week``, local time; default by window
            length).  Also the energy still stored in both houses and the
            all-time totals.  All values in €.

            ``totals.saved``: the settled saving (``real``: neutral holding,
            completed comparisons only); ``totals.open`` / ``open_by_kind``:
            what one house paid ahead of the other and is not booked yet, at
            the end (never part of the saved figure).  ``figures``: the
            saved figure of today, the last 3 and 7 days;
            ``window``: that figure (with ``by_group``) for *days*."""
            end = datetime.now(timezone.utc)
            if days is not None:
                days = max(1, min(days, 3660))
                start = window_start(days, end)
                hours = (end - start).total_seconds() / 3600.0
            else:
                start = end - timedelta(hours=max(0.25, hours))
            if bucket is None:
                bucket = "hour" if hours <= 72 else "day" if hours <= 24 * 31 else "week"
            if bucket not in _BUCKETS:
                raise HTTPException(status_code=400, detail=f"bucket must be one of {_BUCKETS}")
            pid = self._profile_id(profile)
            all_rows = await self._saved_rows(end, pid)
            first = next(
                (i for i, r in enumerate(all_rows) if r["slot_start"] >= start), len(all_rows)
            )
            rows = all_rows[first:]
            by_bucket: dict[datetime, list[int]] = defaultdict(list)
            for i, row in enumerate(rows, start=first):
                by_bucket[_bucket_start(row["slot_start"], bucket)].append(i)
            window = saved_series(all_rows, start, self._savings._step_minutes)
            held_now = rows[-1].get("held") if rows else None
            return {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "bucket": bucket,
                "totals": {**_savings_totals(rows), "saved": window["saved"],
                           "open": open_total(held_now),
                           "open_by_kind": open_by_kind(held_now)},
                "figures": self._saved_figures(all_rows, end, pid=pid),
                # The same figure for the requested *days* (None: a rolling
                # window of hours has none): what the Savings page's table shows.
                "window": (self._saved_figures(all_rows, end, pid=pid, windows=(days,))[0]
                           if days is not None else None),
                "buckets": [
                    {"start": b.isoformat(), **_savings_totals([all_rows[i] for i in idx])}
                    for b, idx in sorted(by_bucket.items())
                ],
                "all_time": _savings_totals(all_rows),
                # Realized and planned, per local day: today and the days the
                # plan reaches.  A planned saving is a forecast and in no total.
                "days": await self._savings_days(all_rows, end, pid),
                # Slots recomputed after a change of the baseline (None: none).
                "recomputed": self._tracker_of(pid).state.rebuilt,
                "planned": self._planned_of(pid),
                "groups": self._savings_groups(pid),
                # The comparison profile these figures are of, and since when
                # it has slots (before that: no data for it).
                "profile": pid,
                "since": all_rows[0]["slot_start"].isoformat() if all_rows else None,
                # Observe mode: of the first user profile only.
                "projected": (await self._projected_savings_summary(start)
                              if pid == self._primary_profile() else None),
                # Per-slot detail (what batteries and cars did in both
                # houses) for windows short enough to chart it.
                "slots": [
                    {**row, "slot_start": row["slot_start"].isoformat()} for row in rows
                ] if hours <= _SLOT_DETAIL_MAX_HOURS else None,
            }

        @api.get("/api/savings/timeline")
        async def get_savings_timeline(
            days: int = 7, groups: str | None = None, profile: int | None = None,
        ) -> dict:
            """The savings timeline of the last *days* local days (today
            included) and the active plan: see ``_savings_timeline``.
            *groups*: comma-separated savings group ids (default: all);
            *profile*: the comparison profile (default: the first user one)."""
            ids = {g.strip() for g in (groups or "").split(",") if g.strip()} or None
            return await self._savings_timeline(
                max(1, min(days, 366)), ids, self._profile_id(profile))

        @api.get("/api/savings/levels")
        async def get_savings_levels(days: int = 7) -> dict:
            """What each built-in level brought over the last *days* local
            days (today included): per step between neighbouring levels its
            settled saving since the start, adding up to the saving against
            "No PV/battery"; see ``_level_figures``.  Independent of the
            profile shown."""
            return await self._level_figures(max(1, min(days, 366)))

        @api.get("/api/savings/profiles")
        async def get_savings_profiles() -> dict:
            """Every comparison profile: its name, kind (``builtin`` /
            ``user``), Home Assistant entities, what each device does in it
            and since when it has data; ``default``: the one shown unless
            another is chosen.  Also what a new user profile can choose."""
            return await self._profiles_json()

        @api.post("/api/savings/profiles")
        async def post_savings_profile(body: ProfileBody) -> dict:
            """Save a new user profile (``name``, ``entity_id``,
            ``settings``).  Profiles cannot be edited: a changed profile is
            saved as a new one, the old one stays until it is deleted."""
            try:
                return await self.create_profile(body.name, body.entity_id, body.settings)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        @api.delete("/api/savings/profiles/{profile_id}")
        async def delete_savings_profile(profile_id: int) -> dict:
            """Delete a user profile with its recorded slots and entities."""
            try:
                await self.delete_profile(profile_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=f"no profile {profile_id}") from exc
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"deleted": profile_id}

        @api.get("/api/savings/slots")
        async def get_savings_slots(
            start: datetime, end: datetime | None = None, profile: int | None = None,
        ) -> dict:
            """Every savings slot of comparison profile *profile* (default:
            the first user profile) in ``[start, end)``: ledger-based cost of
            the real and the uncontrolled house, both grid bills and the car
            part (€).  Naive times are read as UTC; *end* defaults to now."""
            start = _as_utc(start)
            end = _as_utc(end) if end is not None else datetime.now(timezone.utc)
            if end - start > timedelta(days=31):
                raise HTTPException(status_code=400, detail="window is limited to 31 days")
            pid = self._profile_id(profile)
            all_rows = await self._storage.query_savings_slots(
                datetime.min.replace(tzinfo=UTC), end, profile=pid
            )
            all_rows = _with_battery_wear(all_rows, self._savings.batteries)
            rows = [r for r in all_rows if r["slot_start"] >= start]
            return {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "profile": pid,
                "totals": _savings_totals(rows),
                "slots": [{**r, "slot_start": r["slot_start"].isoformat()} for r in rows],
            }

        @api.get("/api/savings/bridge")
        async def get_savings_bridge(
            start: datetime | None = None, end: datetime | None = None, profile: int | None = None,
        ) -> dict:
            """How the saving and the two grid bills fit together
            (``core/savings_bridge``), for support: all time and, given
            *start*, for ``[start, end)``.  The last recompute of the
            recorded slots as ``recomputed``."""
            end = _as_utc(end) if end is not None else datetime.now(UTC)
            pid = self._profile_id(profile)
            rows = _with_battery_wear(
                await self._storage.query_savings_slots(
                    datetime.min.replace(tzinfo=UTC), end, profile=pid),
                self._savings.batteries,
            )
            out: dict[str, Any] = {"all_time": bill_bridge(rows).to_dict()}
            if start is not None:
                start = _as_utc(start)
                first = next((i for i, r in enumerate(rows) if r["slot_start"] >= start), len(rows))
                out["window"] = {
                    "start": start.isoformat(), "end": end.isoformat(),
                    **bill_bridge(rows[first:], rows[first - 1] if first > 0 else None).to_dict(),
                }
            out["recomputed"] = self._tracker_of(pid).state.rebuilt
            return out

        @api.post("/api/plan/refresh")
        async def trigger_plan_refresh() -> dict:
            """Trigger an immediate plan recomputation outside the normal interval."""
            await self._run_plan()
            plan = self._display_plan or self._control_loop._active_plan
            return {"ok": True, "created_at": plan.created_at.isoformat() if plan else None}

        @api.get("/api/debug/plan_inputs")
        async def debug_plan_inputs() -> dict:
            """Debug: show what the optimizer would receive on the next plan run."""
            device_states = {
                did: state
                for device in self._registry.all()
                if (state := self._registry.latest_state(device.device_id)) is not None
                for did in (device.device_id,)
            }
            forecasts = await _collect_forecasts(self._forecast_providers, self._horizon)
            effective_horizon = _infer_effective_horizon(
                forecasts, self._optimizer._step_min, self._horizon
            )
            return {
                "storage_constraints": [s.device_id for s in self._storage_constraints],
                "device_states": {did: {"soc_pct": s.soc_pct, "available": s.available} for did, s in device_states.items()},
                "forecast_quantities": {str(k): len(v) for k, v in forecasts.items()},
                "effective_horizon_h": effective_horizon.total_seconds() / 3600,
                "n_steps": int(effective_horizon.total_seconds() / (self._optimizer._step_min * 60)),
            }

        @api.get("/api/ledger")
        async def get_ledger() -> list:
            """Stored energy per battery and its two prices: the planner's
            value of a stored kWh (``cost_basis_eur_per_kwh``: starts from
            what was paid and follows the cheapest price the battery could be
            refilled at, ``core/ledger``) and what the energy in it really
            cost to store (``paid_eur_per_kwh``: the savings accounting's
            ledger, which is what a used kWh is charged with there, battery
            wear included).  ``wear_eur_per_kwh`` is the battery's wear per
            stored kWh (the share of capacity lost over the rated cycles);
            ``trade_margin_eur_per_kwh`` what a grid trade must gain per
            stored kWh beyond losses and wear before it is planned, a hurdle
            of the plan and no cost."""
            self._sync_ledger_stored_energy_from_soc()
            return self._ledger_rows()

        @api.post("/api/ledger/set_basis")
        async def set_ledger_basis(
            device_id: str,
            cost_basis_eur_per_kwh: float,
        ) -> dict:
            """Override battery ledger basis from the UI and persist it."""
            if cost_basis_eur_per_kwh < 0.0:
                raise HTTPException(status_code=400, detail="cost_basis_eur_per_kwh must be >= 0")

            sc = next((x for x in self._storage_constraints if x.device_id == device_id), None)
            if sc is None:
                raise HTTPException(status_code=404, detail=f"unknown storage device: {device_id}")

            # Keep stored energy aligned with live SoC before overriding basis.
            self._sync_ledger_stored_energy_from_soc()
            stored = float(self._ledger.stored_energy(device_id) or 0.0)
            self._ledger.initialise(
                device_id,
                stored_energy_kwh=stored,
                cost_basis_eur_per_kwh=float(cost_basis_eur_per_kwh),
            )

            now = datetime.now(timezone.utc)
            await self._storage.save_ledger_state(
                device_id,
                cost_basis=float(cost_basis_eur_per_kwh),
                stored_energy_kwh=stored,
            )
            await self._storage.append_ledger_history(
                device_id,
                cost_basis=float(cost_basis_eur_per_kwh),
                stored_energy_kwh=stored,
                timestamp=now,
            )

            return {
                "device_id": device_id,
                "cost_basis_eur_per_kwh": float(cost_basis_eur_per_kwh),
                "stored_energy_kwh": stored,
                "updated_at": now.isoformat(),
            }

        @api.get("/api/forecast")
        async def get_forecast() -> dict:
            """Last forecast snapshot aligned to the active plan timesteps."""
            return await self._aligned_forecast()

        @api.get("/api/forecast/accuracy")
        async def get_forecast_accuracy(days: int = 7) -> dict:
            """How well the forecasts the planner used worked, over the last
            *days* local days (today so far included), per hour (``t``):
            ``price`` (import price of the default tariff, €/kWh), ``solar``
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
                return await build_forecast_accuracy(self, days, datetime.now(UTC))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None

        @api.get("/api/energy")
        async def get_energy(start: datetime | None = None, end: datetime | None = None) -> dict:
            """Where the energy of a period came from and where it went.

            ``series``: per bucket the solar production, the consumption by
            purpose (``household``, ``heating_cooling``, ``mobility``) and the
            batteries' state of charge.  ``tariffs``: grid energy and its cost
            per tariff.  ``nodes`` / ``flows``: energy from each source (solar,
            the grid per tariff, the batteries) to each sink, in kWh.

            *start* defaults to the last local midnight, *end* to now (naive
            = UTC).  5-minute buckets for up to 3 days that tier still covers,
            hourly buckets beyond.
            """
            now = datetime.now(UTC)
            end_ = min(_as_utc(end), now) if end is not None else now
            if start is not None:
                start_ = _as_utc(start)
            else:
                local = datetime.now().astimezone()
                start_ = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
            if end_ - start_ > timedelta(days=366):
                raise HTTPException(status_code=400, detail="window is limited to a year")
            return await self._energy_flows(start_, max(end_, start_))

        @api.get("/api/learned")
        async def get_learned(summary: bool = False, device_id: str | None = None) -> JSONResponse:
            """Diagnostics of every learned model: consumption forecasts (model,
            training days, forecast) and thermal models of threshold devices
            (``kind: "thermal"``: parameters, fit quality, measured vs. model).

            ``summary=true`` leaves out the charts' data (training days,
            forecast, series, cycles) and the work to compute it — status and
            model parameters only, for the Learning overview. ``device_id``
            keeps only the models of that device (its page)."""
            async def diag(entry: tuple[Any, bool], detail: bool) -> dict[str, Any]:
                learner, is_forecast = entry
                if is_forecast:
                    item = await learner.diagnostics(self._horizon, detail=detail)
                else:
                    item = await learner.diagnostics(detail=detail)
                item.setdefault("category", _learning_category(item))
                if item.get("kind") == "price":
                    item["plan"] = self._spot_forecast_plan_use(item)
                if item.get("kind") == "pv" and not item.get("device_id"):
                    item["device_id"] = self._pv_device_for(item.get("history_entity"))
                return item

            learners: list[tuple[Any, bool]] = [
                *((p, True) for p in self._forecast_providers if hasattr(p, "diagnostics")),
                *((t, False) for t in self._thermal_learners.values()),
                *((e, False) for e in self._efficiency_learners.values()),
                *((h, False) for h in getattr(self, "_habits_learners", {}).values()),
                *((c, False) for c in getattr(self, "_power_curve_learners", {}).values()),
                *((o, False) for o in getattr(self, "_on_power_learners", {}).values()),
            ]
            if device_id is not None:
                # Which learner belongs to the device is in its (cheap) summary.
                learners = [
                    entry for entry in learners
                    if _learned_device_id(await diag(entry, False)) == device_id
                ]
            out = [await diag(entry, not summary) for entry in learners]
            # Several hundred kB for all models: encode off the event loop.
            return JSONResponse(await asyncio.to_thread(jsonable_encoder, out))

        @api.post("/api/learned/{forecast_id}/refit")
        async def refit_learned(forecast_id: str) -> dict:
            """Refit one learned forecast, thermal or efficiency model now."""
            eff = next(
                (lr for lr in self._efficiency_learners.values() if lr.id == forecast_id), None
            )
            if eff is not None:
                est = await eff.refit()
                if est is None:
                    raise HTTPException(409, f"No efficiency estimate: {eff.diagnostics_reason()}")
                if eff.in_use:
                    asyncio.create_task(self._run_plan())
                return {"ok": True, "fitted_at": est.fitted_at}
            curve = next(
                (lr for lr in getattr(self, "_power_curve_learners", {}).values()
                 if lr.id == forecast_id),
                None,
            )
            if curve is not None:
                curve.refit()
                if curve.in_use:
                    asyncio.create_task(self._run_plan())
                return {"ok": True, "fitted_at": datetime.now(UTC).isoformat()}
            habits = next(
                (lr for lr in getattr(self, "_habits_learners", {}).values() if lr.id == forecast_id),
                None,
            )
            if habits is not None:
                model = await habits.refit()
                if model is None:
                    raise HTTPException(409, f"No driving habits learned: {habits._last_error}")
                if habits.in_use:
                    asyncio.create_task(self._run_plan())
                return {"ok": True, "fitted_at": model.fitted_at}
            on_power = next(
                (lr for lr in getattr(self, "_on_power_learners", {}).values()
                 if lr.id == forecast_id),
                None,
            )
            if on_power is not None:
                was = on_power.power_w()
                est = await on_power.refit()
                if est is None:
                    raise HTTPException(
                        409, f"No power while on learned: {on_power.diagnostics_reason()}"
                    )
                if on_power.power_w() != was:
                    asyncio.create_task(self._run_plan())
                return {"ok": True, "fitted_at": est.fitted_at}
            learner = next(
                (lr for lr in self._thermal_learners.values() if lr.id == forecast_id), None
            )
            if learner is not None:
                thermal = await learner.refit()
                if thermal is None:
                    raise HTTPException(
                        409, f"No thermal model fitted: {learner.diagnostics_reason()}"
                    )
                asyncio.create_task(self._run_plan())
                return {"ok": True, "fitted_at": thermal.fitted_at}
            provider = next(
                (p for p in self._forecast_providers
                 if hasattr(p, "diagnostics") and p.forecast_id == forecast_id),
                None,
            )
            if provider is None:
                raise HTTPException(404, f"Unknown learned forecast: {forecast_id!r}")
            try:
                model = await provider.refit()
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(502, f"Refit failed: {exc}") from exc
            if model is None:
                raise HTTPException(409, "Not enough usable history to fit a model")
            asyncio.create_task(self._run_plan())
            return {"ok": True, "fitted_at": model.fitted_at}

        @api.get("/api/history/import")
        async def get_history_imports() -> dict:
            """Status of each device's import of past data from Home Assistant."""
            return {"devices": [self._history_import_status(d)
                                for d in getattr(self, "_history_importers", {})]}

        @api.get("/api/history/import/{device_id}")
        async def get_history_import(device_id: str) -> dict:
            return self._history_import_status(device_id)

        @api.post("/api/history/import/{device_id}")
        async def run_history_import(device_id: str) -> dict:
            """Check and import now (again)."""
            importer = getattr(self, "_history_importers", {}).get(device_id)
            if importer is None:
                raise HTTPException(404, f"No history import configured for {device_id!r}")
            await self._run_history_imports([importer])
            return self._history_import_status(device_id)

        @api.delete("/api/history/import/{device_id}")
        async def delete_history_import(device_id: str) -> dict:
            """Remove the imported hours; the import runs again on the next check."""
            importer = getattr(self, "_history_importers", {}).get(device_id)
            if importer is None:
                raise HTTPException(404, f"No history import configured for {device_id!r}")
            removed = await importer.remove()
            return {**self._history_import_status(device_id), "removed_hours": removed}

        @api.get("/api/history")
        async def get_history(
            hours: float = 24.0,
            device_ids: str = "",
            start: datetime | None = None,
            end: datetime | None = None,
            resolution: str = "auto",
        ) -> dict:
            """Device history: mean power and state of charge per bucket.

            Query parameters
            ----------------
            hours:       look-back window (default 24).
            device_ids:  comma-separated device IDs.  Defaults to all storage
                         devices + the meters + PV producers.
            start, end:  explicit window instead of *hours* (naive = UTC; *end*
                         defaults to now).
            resolution:  ``5m``, ``1h`` or ``auto`` (default): 5-minute buckets
                         for windows up to 3 days that the 5-minute tier still
                         covers, hourly buckets beyond.

            Each row is ``{t, power_w, soc_pct, pos_w, neg_w}`` with ``t`` the
            start of the bucket; ``pos_w`` / ``neg_w`` are the means of the
            positive and the negative part of the power (energy in each
            direction = mean x bucket length).
            """
            now = _as_utc(end) if end is not None else datetime.now(UTC)
            begin = _as_utc(start) if start is not None else now - timedelta(hours=max(hours, 0.0))
            fine_from = datetime.now(UTC) - HISTORY_5M_RETENTION
            if resolution == "auto":
                hourly = now - begin > timedelta(days=3) or begin < fine_from
            else:
                hourly = resolution == "1h"

            if device_ids.strip():
                ids = [d.strip() for d in device_ids.split(",") if d.strip()]
            else:
                # Default: storage + meter + PV devices
                ids = [sc.device_id for sc in self._storage_constraints]
                for device in self._registry.by_category(
                    DeviceCategory.METER, DeviceCategory.PV
                ):
                    ids.append(device.device_id)
                ids = list(dict.fromkeys(ids))  # deduplicate preserving order

            def _round(v: float | None) -> float | None:
                return None if v is None else round(v, 1)

            result: dict[str, list] = {}
            derived: list[str] = []
            for did in ids:
                # A consumer without a meter of its own has no measurements:
                # show what its learned forecast takes as its consumption.
                virtual = await self._virtual_history(did, begin, now, hourly=hourly)
                if virtual is not None:
                    result[did] = virtual
                    derived.append(did)
                    continue
                rows = await self._storage.query_history(did, begin, now, hourly=hourly)
                result[did] = [
                    {
                        "t": r.timestamp.isoformat(),
                        "power_w": _round(r.power_w),
                        "soc_pct": r.soc_pct,
                        "pos_w": _round(r.pos_w),
                        "neg_w": _round(r.neg_w),
                    }
                    for r in rows
                ]

            # Include ledger history for storage devices
            ledger_hist: dict[str, list] = {}
            for sc in self._storage_constraints:
                if device_ids.strip() and sc.device_id not in ids:
                    continue
                ledger_hist[sc.device_id] = await self._storage.query_ledger_history(
                    sc.device_id, begin, now
                )

            return {
                "resolution": "1h" if hourly else "5m",
                "bucket_minutes": 60 if hourly else 5,
                "measurements": result,
                # Devices whose rows are derived (hourly values from Home
                # Assistant), not measured by Nornwatt.
                "derived": derived,
                "ledger": ledger_hist,
                **await self._storage.history_bounds(),
            }

        @api.get("/api/devices/{device_id}/timeline")
        async def get_device_timeline(device_id: str, view: str = "short") -> dict:
            """One device on one time axis, in ``segments``: ``past`` (what
            was measured), ``plan`` (what the plan does next) and, in the
            ``mid`` view, ``outlook`` (what its outlook expects).  Every value
            of a row sits on its segment's steps: ``short`` = the last 12
            hours in 5-minute steps and the plan in its own steps; ``mid`` =
            the last 7 days and the plan per hour, the outlook in its own
            coarse steps (``hours`` per row); ``long`` = the last 12 months,
            ``in_kwh`` / ``out_kwh`` per local day, no plan.  Older than the
            5-minute history (~2 weeks) the hourly history is used.

            ``now``, ``plan_end`` and ``outlook_end`` mark the segments;
            ``columns`` names the values the rows carry: ``kw`` (+ =
            consumes/charges), ``soc_pct`` (battery), ``car_soc_pct`` (the
            car at a charger, or the car itself; ``car_targets`` the
            targets of its charge plan, ``car_charge_limit_pct`` its limit), ``value`` (a threshold device's temperature, ``band``
            its thresholds), ``intended_kw`` (what the plan wanted in the
            past, execution log), ``pv_forecast_kw`` (a PV system's, when it
            is the only one), ``forecast_kw`` (a consumer's learned
            consumption forecast) and ``price`` (€/kWh) with its
            ``price_source``: ``actual`` (paid), ``day_ahead`` or
            ``estimated``.  The price is of the device's own tariff when it
            is billed separately, else of the default tariff (``tariff``;
            ``tariff.variable``: the price changes with time)."""
            try:
                return await build_timeline(self, device_id, view, datetime.now(UTC))
            except UnknownDevice:
                raise HTTPException(status_code=404, detail=f"Unknown device: {device_id!r}") from None
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None

        @api.get("/api/timeline/group")
        async def get_group_timeline(devices: str = "", view: str = "short") -> dict:
            """Several devices on one time axis (a group page): ``devices``
            (comma-separated ids) each as ``/api/devices/{id}/timeline``
            answers it, without the price, and ``group``: the same segments
            with, per step, the summed ``kw`` and each device's part
            (``parts``; ahead, a device that is only measured with its
            expected consumption), the batteries' combined ``soc_pct``
            (stored / capacity), in the long view the summed ``in_kwh`` /
            ``out_kwh`` (``parts`` / ``parts_out``), and the ``price`` once:
            of the default tariff, unless every device is billed on the same
            tariff of its own."""
            ids = [d.strip() for d in devices.split(",") if d.strip()]
            try:
                return await build_group_timeline(self, ids, view, datetime.now(UTC))
            except UnknownDevice as exc:
                raise HTTPException(status_code=404, detail=f"Unknown device: {exc.args[0]!r}") from None
            except (NoDevices, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None

        @api.get("/api/timeline/house")
        async def get_house_timeline(view: str = "short") -> dict:
            """The whole house on one time axis (the Home page), in the
            segments of ``/api/devices/{id}/timeline``: per step the solar
            production (``solar_kw``), the consumption by what it is for
            (``household_kw``, ``heating_cooling_kw``, ``mobility_kw``), the
            batteries together (``battery_kw``, + = charging; ``soc_pct``),
            the grid (``import_kw``, ``export_kw``) and the default tariff's
            ``price`` with its ``price_source``; a tariff a load is billed on
            apart from the house adds its price per row (``prices``, named in
            ``tariffs``).  The long view is energy per local day (``*_kwh``,
            the batteries as ``charge_kwh`` / ``discharge_kwh``)."""
            try:
                return await build_house_timeline(self, view, datetime.now(UTC))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None

        @api.get("/api/devices/energy")
        async def get_device_energy(
            hours: float | None = None,
            start: datetime | None = None,
            end: datetime | None = None,
        ) -> dict:
            """Energy of every device in a period, for the device lists.

            Per device ``{in_kwh, out_kwh, peak_w}``: ``in_kwh`` is what it
            took (consumed, charged, imported), ``out_kwh`` what it gave
            (produced, discharged, exported), ``peak_w`` the highest mean
            power of a bucket.  Devices with nothing recorded are left out.

            *start* defaults to the last local midnight (or *hours* back),
            *end* to now (naive = UTC).
            """
            now = datetime.now(UTC)
            end_ = min(_as_utc(end), now) if end is not None else now
            if start is not None:
                start_ = _as_utc(start)
            elif hours is not None:
                start_ = end_ - timedelta(hours=max(hours, 0.0))
            else:
                local = datetime.now().astimezone()
                start_ = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
            if end_ - start_ > timedelta(days=366):
                raise HTTPException(status_code=400, detail="window is limited to a year")
            return {
                "start": start_.isoformat(),
                "end": end_.isoformat(),
                "devices": await self._device_energy(start_, max(end_, start_)),
            }

        @api.get("/api/config")
        async def get_config() -> dict:
            """Static device configuration: categories, connections + storage parameters."""
            devices = []
            for device in self._registry.all():
                spec = self._cfg.devices.get(device.device_id)
                devices.append({
                    "device_id": device.device_id,
                    "category": device.category.value,
                    "type": spec.type if spec is not None else None,
                    "label": spec.display_name if spec is not None else device.device_id,
                    "capabilities": (
                        sorted(c.value for c in spec.capabilities) if spec is not None else []
                    ),
                    "metered_by": spec.metered_by if spec is not None else None,
                    "controlled_by": spec.controlled_by if spec is not None else None,
                    "included_in": spec.included_in if spec is not None else None,
                    **self._device_relations(spec),
                })
            return {
                "devices": devices,
                "storage_constraints": [
                    {
                        "device_id":            sc.device_id,
                        "capacity_kwh":         sc.capacity_kwh,
                        "min_soc_pct":          sc.min_soc_pct,
                        "max_soc_pct":          sc.max_soc_pct,
                        "charge_efficiency":    sc.charge_efficiency,
                        "discharge_efficiency": sc.discharge_efficiency,
                        "max_charge_kw":        sc.max_charge_kw,
                        "max_discharge_kw":     sc.max_discharge_kw,
                        "self_consumption_w":   sc.self_consumption_w,
                        "charge_loss_w":        sc.charge_loss_w,
                        "discharge_loss_w":     sc.discharge_loss_w,
                        # Configured vs. learned round trip, and whether the
                        # plan uses the learned one (plugins/learned/efficiency).
                        "efficiency": (
                            self._efficiency_learners[sc.device_id].summary()
                            if sc.device_id in self._efficiency_learners else None
                        ),
                        # Power by SoC, learned (plugins/learned/power_curve).
                        "power_curve": (
                            self._power_curve_learners[sc.device_id].summary()
                            if sc.device_id in self._power_curve_learners else None
                        ),
                        # What it leaves at the meter while regulating, as
                        # measured (plugins/learned/regulation).
                        "regulation": (
                            self._regulation_learners[sc.device_id].summary()
                            if sc.device_id in self._regulation_learners else None
                        ),
                    }
                    for sc in self._storage_constraints
                ],
            }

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

        # ── EV charging targets ────────────────────────────────────────

        @api.get("/api/vehicles")
        async def get_vehicles() -> list[dict]:
            """Every vehicle: where it is, its SoC, charging goal and plans."""
            device_states = {
                did: state
                for device in self._registry.all()
                if (state := self._registry.latest_state(device.device_id)) is not None
                for did in (device.device_id,)
            }
            # Compute fresh goals so target always reflects the current plan/overrides,
            # not the (potentially stale) last plan run.
            fresh_goals = resolve_active_goals(
                self._ev_assets, device_states,
                self._ev_weekly_plans, self._ev_day_overrides,
                overdue_dismissed=self._ev_overdue_dismissed,
                plugged_since=self._ev_plugged_since,
                feasibility_margin=self._ev_feasibility_margin,
                keep_met={vid for vid, lr in getattr(self, "_habits_learners", {}).items()
                          if lr.in_use},
                # The day types, as for the plan and the day list: a day whose
                # target its day type removed is no deadline.
                car_days=self._all_car_days(),
            )
            loop = getattr(self, "_control_loop", None)
            vehicles_plan = self._display_plan or (loop._active_plan if loop is not None else None)
            result = []
            for asset in self._ev_assets:
                # At a charger: the charger's state with the vehicle's SoC;
                # away: the vehicle's own state.
                charger_state = (
                    self._registry.latest_state(asset.device_id) if asset.device_id else None
                )
                vehicle_state = self._registry.latest_state(asset.asset_id)
                state = charger_state or vehicle_state
                vx = vehicle_state.extra if vehicle_state is not None else {}
                charger_spec = self._fleet.chargers.get(asset.device_id)
                goal = next((g for g in fresh_goals if g.asset_id == asset.asset_id), None)
                # phase1/phase2 kWh come from the last optimizer run (more accurate energy split)
                planned = next((g for g in self._last_ev_goals if g.asset_id == asset.asset_id), None)
                force = self._ev_force_charge.get(asset.asset_id)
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
                    "charger_status": self._charger_status(
                        self._fleet.sessions.status(asset.asset_id)),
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
                    "habits": self._vehicle_habits(asset.asset_id, planned),
                    # Away: the session the plan expects (also without learned
                    # habits), else why there is none.
                    "expected": (_expected_json(planned)
                                 if planned is not None and planned.predicted else None),
                    "not_expected": (None if asset.device_id or (planned is not None and planned.predicted)
                                     else self._expected_why.get(asset.asset_id)),
                    "next_days": upcoming_days(
                        asset,
                        self._ev_weekly_plans.get(asset.asset_id, {}),
                        self._ev_day_overrides.get(asset.asset_id, {}),
                        car_days=self._car_days(asset.asset_id),
                    ),
                    # Its coming journeys and the target each sets (core/journeys).
                    "journeys": self._journeys_json(asset, state.soc_pct if state else None),
                    "disabled": asset.asset_id in self._disabled_chargepoints,
                })
            return result

        # ── Controllable devices (EV chargers + storage + threshold loads) ──

        @api.get("/api/controllable")
        async def get_controllable() -> dict:
            """Plan data for all controllable devices."""
            plan = self._display_plan or self._control_loop._active_plan
            now = datetime.now(timezone.utc)
            step_min: int = self._optimizer._step_min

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
            for asset in self._ev_assets:
                state = (
                    self._registry.latest_state(asset.device_id) if asset.device_id
                    else self._registry.latest_state(asset.asset_id)
                )
                soc_pct = state.soc_pct if state is not None else None
                power_w = state.power_w if state is not None and asset.device_id else None
                connected = state.available if state is not None and asset.device_id else False

                # EV intents are sparse (only charging steps); build a lookup
                # and walk every plan timestamp to reconstruct the SoC trajectory.
                ev_goal = next((g for g in self._last_ev_goals if g.asset_id == asset.asset_id), None)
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
                steps = []
                for ts in all_plan_ts:
                    intent = intent_by_ts.get(ts)
                    mode = ev_step_mode(intent, ts, phase2_start)
                    planned_kw = intent.power_kw if intent else 0.0
                    if planned_kw > 0:
                        energy_kwh = min(cap_limit, energy_kwh + planned_kw * step_h)
                    steps.append({
                        "ts": ts.isoformat(),
                        "mode": mode,
                        "planned_kw": planned_kw,
                        "soc_pct": round(energy_kwh / asset.capacity_kwh * 100, 1),
                        "reason": render_reason(intent.reason, now) if intent else None,
                        "price": price_by_ts.get(ts),
                    })

                active, from_active = _split_active(steps)
                # Same helper as the HA ``charging_state`` sensor.
                current_mode = ev_current_mode(
                    plan, asset.device_id, phase2_start, now,
                    force_charge=asset.asset_id in self._ev_force_charge,
                    disabled=asset.asset_id in self._disabled_chargepoints,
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
                                     else self._expected_why.get(asset.asset_id)),
                })

            # ── Storage devices ─────────────────────────────────────────
            for sc in self._storage_constraints:
                state = self._registry.latest_state(sc.device_id)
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
                    "label": self._label(sc.device_id),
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
            for tc in self._threshold_constraints:
                state = self._registry.latest_state(tc.device_id)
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
                    "label": tc.label or self._label(tc.device_id),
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

        def _parse_ev_asset(asset_id: str) -> EvChargingAsset:
            asset = next((a for a in self._ev_assets if a.asset_id == asset_id), None)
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
            weekly = self._ev_weekly_plans.get(vehicle_id, {})
            overrides = self._ev_day_overrides.get(vehicle_id, {})
            return {
                "vehicle_id": vehicle_id,
                "timezone": asset.timezone,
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
                                      car_days=self._car_days(vehicle_id)),
                "day_type_targets": [
                    t.to_dict() for t in day_type_targets(
                        self._ev_day_type_targets.get(vehicle_id)).values()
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
            await self._save_ev_weekly_plan(vehicle_id, entries)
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
            await self._set_ev_day_override(vehicle_id, override)
            _log.info("EV day override: %r %s → %s", vehicle_id, day,
                      "skip" if override.skip else f"{override.target_soc_pct:.0f}% by {override.target_by}")
            asyncio.create_task(self._run_plan())
            return {"status": "ok", "vehicle_id": vehicle_id, "date": day}

        @api.delete("/api/vehicles/{vehicle_id}/plan/{day}")
        async def delete_ev_day_override(vehicle_id: str, day: str) -> dict:
            """Revert one date to the weekly plan."""
            _parse_ev_asset(vehicle_id)
            d = _parse_date(day)
            if d not in self._ev_day_overrides.get(vehicle_id, {}):
                raise HTTPException(404, f"No override for {vehicle_id!r} on {day}")
            await self._clear_ev_day_override(vehicle_id, d)
            _log.info("EV day override cleared: %r %s", vehicle_id, day)
            asyncio.create_task(self._run_plan())
            return {"status": "ok", "vehicle_id": vehicle_id, "date": day}

        # ── Journeys (core/journeys): what the user enters on the car page ──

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
            await self._set_ev_journey(vehicle_id, d, entry)
            _log.info("Journey of %r on %s: %s", vehicle_id, day, entry)
            return {"status": "ok", "vehicle_id": vehicle_id, "date": day}

        @api.delete("/api/vehicles/{vehicle_id}/journeys/{day}")
        async def delete_ev_journey(vehicle_id: str, day: str) -> dict:
            """Forget what was entered for the journey: back to the event's."""
            _parse_ev_asset(vehicle_id)
            await self._set_ev_journey(vehicle_id, _parse_date(day), None)
            return {"status": "ok", "vehicle_id": vehicle_id, "date": day}

        # ── Day types (core/day_types): the calendar ──

        def _calendar_owners() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = [
                {"owner": person_owner(p.id), "kind": "person", "id": p.id, "label": p.display,
                 "working_weekdays": sorted(p.working_weekdays), "holiday_country": p.country,
                 "holiday_region": p.region, "cars": list(p.cars)}
                for p in self._day_types.people
            ]
            out.append({"owner": household_owner(), "kind": "household", "id": "household",
                        "label": "Household"})
            for a in self._ev_assets:
                if a.asset_id.startswith("guest@"):
                    continue
                out.append({"owner": car_owner(a.asset_id), "kind": "car", "id": a.asset_id,
                            "label": a.label,
                            "people": [p.display for p in self._day_types.people_of(a.asset_id)]})
            return out

        def _calendar_day(owner: dict[str, Any], day: date) -> dict[str, Any]:
            kind = owner["kind"]
            holiday: str | None = None
            if kind == "person":
                person = self._day_types.person(owner["id"])
                found = self._day_types.for_person(person, day) if person else None
                holiday = self._day_types.holiday_of(person, day) if person else None
            elif kind == "household":
                found = self._day_types.for_household(day)
            else:
                found = self._day_types.for_car(owner["id"], day)
            return {"date": day.isoformat(),
                    **(found.to_dict() if found else {"type": None, "label": None, "source": None,
                                                      "detail": None}),
                    "manual": self._day_types.manual(owner["owner"], day),
                    "holiday": holiday,
                    **({"car": self._day_types.car_of(owner["owner"], day),
                        "car_picked": self._day_types.cars.get(owner["owner"], {}).get(day)}
                       if kind != "car" else {})}

        @api.get("/api/calendar")
        async def get_calendar(start: str | None = None, end: str | None = None) -> dict:
            """Day types of every person, the household and every car from
            *start* to *end* (dates, both included; default: two weeks back,
            five weeks ahead), with where each came from."""
            cars = [a for a in self._ev_assets if not a.asset_id.startswith("guest@")]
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
                "calendars": {e: s.name or e for e, s in self._calendar_sync.status.items()},
                "cars": [{"id": cid, "label": name}
                         for cid, name in self._calendar_sync.cars().items()],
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
            await self._set_day_types(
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
            await self._save_ev_day_type_targets(vehicle_id, targets)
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
            if asset.asset_id in self._disabled_chargepoints:
                raise HTTPException(409, f"Chargepoint {vehicle_id!r} is disabled")
            state = self._registry.latest_state(asset.device_id)
            if state is None or not state.available:
                raise HTTPException(409, f"No vehicle connected at {vehicle_id!r}")
            await self._apply_force_charge(vehicle_id, target_soc_pct)
            return {"status": "ok", "vehicle_id": vehicle_id, "target_soc_pct": target_soc_pct}

        @api.delete("/api/vehicles/{vehicle_id}/force_charge")
        async def cancel_force_charge(vehicle_id: str) -> dict:
            """Cancel an active force charge (control returns to the plan)."""
            _parse_ev_asset(vehicle_id)
            if vehicle_id not in self._ev_force_charge:
                raise HTTPException(404, f"No active force charge for {vehicle_id!r}")
            await self._clear_force_charge(vehicle_id, "cancelled via API")
            return {"status": "ok", "vehicle_id": vehicle_id}

        @api.post("/api/vehicles/{vehicle_id}/disable")
        async def disable_chargepoint(vehicle_id: str) -> dict:
            """Exclude this chargepoint from optimizer and control."""
            if not any(a.asset_id == vehicle_id for a in self._ev_assets):
                raise HTTPException(404, f"Unknown EV asset: {vehicle_id!r}")
            await self._storage.set_ev_disabled(vehicle_id)
            self._disabled_chargepoints.add(vehicle_id)
            self._fleet.apply(self._disabled_chargepoints, self._ev_force_charge)
            _log.info("Chargepoint disabled: %r", vehicle_id)
            asyncio.create_task(self._run_plan())
            return {"status": "ok", "vehicle_id": vehicle_id, "disabled": True}

        @api.delete("/api/vehicles/{vehicle_id}/disable")
        async def enable_chargepoint(vehicle_id: str) -> dict:
            """Re-include this chargepoint in optimizer and control."""
            if not any(a.asset_id == vehicle_id for a in self._ev_assets):
                raise HTTPException(404, f"Unknown EV asset: {vehicle_id!r}")
            await self._storage.clear_ev_disabled(vehicle_id)
            self._disabled_chargepoints.discard(vehicle_id)
            self._fleet.apply(self._disabled_chargepoints, self._ev_force_charge)
            _log.info("Chargepoint enabled: %r", vehicle_id)
            asyncio.create_task(self._run_plan())
            return {"status": "ok", "vehicle_id": vehicle_id, "disabled": False}

        # ── Chargers and charging sessions ──────────────────────────────

        @api.get("/api/chargers")
        async def get_chargers() -> list[dict]:
            """Every charger with the car at it (vehicle, guest or none) and the
            vehicles it can be assigned to."""
            out = []
            for cid, spec in self._fleet.chargers.items():
                session = self._fleet.session(cid)
                state = self._registry.latest_state(cid)
                out.append({
                    "charger_id": cid,
                    "label": spec.display_name,
                    "plugged": bool(state.extra.get("plugged")) if state else False,
                    "power_w": state.power_w if state else None,
                    "default_vehicle": spec.params.get("default_vehicle"),
                    # Pre-selected for the next plug-in: a vehicle id, "guest",
                    # or None (the default applies).
                    "next_vehicle": self._fleet.sessions.next_vehicle.get(cid),
                    # How a guest car charges here: chosen for this guest, else configured.
                    "guest_mode": self._fleet.guest_mode(cid),
                    "session": {
                        "vehicle_id": session.vehicle_id,
                        "guest": session.is_guest,
                        "since": session.started_at.isoformat(),
                        "source": session.source,
                    } if session is not None else None,
                    "vehicles": [
                        {"vehicle_id": vid, "label": v.display_name}
                        for vid, v in self._fleet.vehicles.items()
                    ],
                })
            return out

        @api.put("/api/guest/mode")
        async def put_guest_mode(mode: str, charger_id: str | None = None) -> dict:
            """How the guest car charges: ``pv_only`` (PV surplus) or ``instant``
            (full power now).  At *charger_id*, or wherever the guest is.
            Back to the charger's configured mode when the guest leaves."""
            try:
                await self.set_guest_mode(charger_id, mode)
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
                await self.select_charger(
                    None if vehicle_id == "guest" else vehicle_id,
                    None if charger_id == "none" else charger_id,
                )
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            return {"status": "ok", "vehicle_id": vehicle_id, "charger_id": charger_id}

        @api.get("/api/sessions")
        async def get_sessions(start: datetime, end: datetime | None = None) -> dict:
            """Charging sessions overlapping ``[start, end)`` (default end: now)."""
            end_ = _as_utc(end) if end is not None else datetime.now(UTC)
            return {"sessions": await self._storage.query_vehicle_sessions(_as_utc(start), end_)}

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
        batteries = {sc.device_id for sc in self._storage_constraints}
        vehicles, chargers = set(self._fleet.vehicles), set(self._fleet.chargers)
        expected = {
            "ledger_state": batteries,
            "ev_weekly_plan": vehicles, "ev_day_overrides": vehicles,
            "ev_force_charge": vehicles, "ev_disabled": vehicles,
            "vehicle_sessions": chargers, "charger_next_vehicle": chargers,
            "charger_guest_mode": chargers,
        }
        for table, ids in sorted(stored.items()):
            orphans = sorted(ids - expected.get(table, ids))
            if orphans:
                _log.warning("Stored data without a matching device: %s: %s",
                             table, ", ".join(orphans))

    async def _init_ledger(self, states: dict[str, Any]) -> None:
        """Initialise the ledger from persisted state or live SoC readings.

        Lookup order per device
        -----------------------
        1. ``ledger_state`` table in SQLite — the saved basis and stored energy
           from the previous run.  This is the normal case after the first start.
        2. First start (no persisted row): use live SoC for ``stored_energy_kwh``
           and the current spot price for ``cost_basis``.  Using the current
           spot price is the most conservative sensible assumption — we don't
           know what the stored energy actually cost, so we assume it cost what
           it costs to buy right now.  The ledger will converge to real prices
           as soon as the battery cycles through its first charge event.

        If the current price cannot be fetched, a new ledger starts at 0 and
        the device is remembered in ``_ledger_basis_pending``: the first
        planning run with a current import price sets it then
        (``_apply_pending_ledger_basis``).
        """
        # Fetch current spot price once for first-start basis initialisation.
        now = datetime.now(timezone.utc)
        spot_price = 0.0
        price_known = False
        if self._default_tariff is not None:
            try:
                spot_price = await self._default_tariff.price_at(now)
                price_known = True
            except Exception as exc:  # noqa: BLE001
                _log.warning("_init_ledger: could not fetch spot price: %s", exc)

        for sc in self._storage_constraints:
            persisted = await self._storage.load_ledger_state(sc.device_id)

            if persisted is not None:
                cost_basis, stored_kwh = persisted
                if cost_basis < 0.001:
                    # Basis below 0.1 ct/kWh is effectively zero — leftover
                    # from a run before the first-start fix.  Reinitialise.
                    _log.info(
                        "Ledger persisted basis=0 for %r — reinitialising from spot price",
                        sc.device_id,
                    )
                    state = states.get(sc.device_id)
                    soc_pct = (state.soc_pct if state and state.soc_pct is not None else 0.0)
                    stored_kwh = sc.capacity_kwh * soc_pct / 100.0
                    cost_basis = spot_price
                    _log.info(
                        "Ledger init (zero-basis reset)  %r  soc=%.1f%%  stored=%.2f kWh  basis=%.4f \u20ac/kWh  (spot price)",
                        sc.device_id, soc_pct, stored_kwh, cost_basis,
                    )
                else:
                    _log.info(
                        "Ledger restored  %r  stored=%.2f kWh  basis=%.4f \u20ac/kWh",
                        sc.device_id, stored_kwh, cost_basis,
                    )
            else:
                # First start — no history.  Use live SoC and current spot price.
                state = states.get(sc.device_id)
                soc_pct = (state.soc_pct if state and state.soc_pct is not None else 0.0)
                stored_kwh = sc.capacity_kwh * soc_pct / 100.0
                cost_basis = spot_price
                _log.info(
                    "Ledger init (first start)  %r  soc=%.1f%%  stored=%.2f kWh  basis=%.4f \u20ac/kWh  (spot price)",
                    sc.device_id, soc_pct, stored_kwh, cost_basis,
                )

            self._ledger.initialise(
                sc.device_id,
                stored_energy_kwh=stored_kwh,
                cost_basis_eur_per_kwh=cost_basis,
            )
            if not price_known and cost_basis < 0.001:
                self._ledger_basis_pending.add(sc.device_id)

    async def _apply_pending_ledger_basis(self) -> None:
        """Start the ledgers ``_init_ledger`` left at 0 (no price then) at
        the current import price, once one is available.  A ledger that has
        taken in a charge since keeps its basis."""
        if not self._ledger_basis_pending or self._default_tariff is None:
            return
        try:
            price = await self._default_tariff.price_at(datetime.now(UTC))
        except Exception as exc:  # noqa: BLE001
            _log.debug("Ledger basis still pending, no current price: %s", exc)
            return
        for device_id in sorted(self._ledger_basis_pending):
            if (self._ledger.cost_basis(device_id) or 0.0) < 0.001:
                stored = float(self._ledger.stored_energy(device_id) or 0.0)
                self._ledger.initialise(
                    device_id,
                    stored_energy_kwh=stored,
                    cost_basis_eur_per_kwh=price,
                )
                _log.info(
                    "Ledger init (price now known)  %r  stored=%.2f kWh  basis=%.4f \u20ac/kWh",
                    device_id, stored, price,
                )
        self._ledger_basis_pending.clear()

    def _sync_ledger_stored_energy_from_soc(self) -> None:
        """Keep ledger stored energy anchored to live SoC readings."""
        for sc in self._storage_constraints:
            state = self._registry.latest_state(sc.device_id)
            if state is None or state.soc_pct is None:
                continue
            stored_kwh = sc.capacity_kwh * float(state.soc_pct) / 100.0
            self._ledger.set_stored_energy(sc.device_id, stored_kwh)

    # ------------------------------------------------------------------
    # Tariff-zone helpers
    # ------------------------------------------------------------------

    def _build_tariff_zones(self) -> dict[str, _TariffZone]:
        """Build per-zone circuit maps driven by the topology tree.

        The topology is the authoritative source for zone meters: only
        ``meter`` devices that appear as *non-root* topology nodes become
        zone meters, keyed by their purchase tariff.  Their subtrees define
        which ``pv`` and ``battery`` devices belong to that zone.  A
        difference meter (``type: differential``, e.g. a heat pump circuit =
        grid meter − household meter) makes a differential zone: it knows
        its minuend and subtrahend, so ``_compute_zone_market_prices`` can
        blend its tariff's price with the household's surplus flowing in.

        Any ``pv`` or ``battery`` device that does not appear in the topology
        falls back to the purchase tariff it resolves to
        (``core/tariff_resolution``), so that devices wired outside the
        explicitly modelled tree are still attributed correctly.

        The topology root (Z1) is excluded from zone building — it is the
        site-level measurement point, not a price zone.
        """
        resolution = self._cfg.tariff_resolution()
        zones: dict[str, _TariffZone] = {}
        claimed: set[str] = set()

        if self._topology:
            # Exclude root from zone building (Z1 = site meter, not a price zone)
            claimed.add(self._topology.device_id)
            for child_node in self._topology.children:
                self._collect_zone_from_node(child_node, zones, claimed, resolution)

        # Fallback: pv / battery devices not captured by topology subtrees
        for device in self._registry.all():
            if device.device_id in claimed:
                continue
            tariff_id = resolution.import_tariff_of(device.device_id)
            if not tariff_id:
                continue
            zone = zones.setdefault(tariff_id, _TariffZone(tariff_id))
            if device.category is DeviceCategory.PV:
                zone.producer_ids.append(device.device_id)
            elif device.category is DeviceCategory.BATTERY:
                zone.storage_ids.append(device.device_id)

        return zones

    def _collect_zone_from_node(
        self,
        node: TopologyNode,
        zones: dict[str, _TariffZone],
        claimed: set[str],
        resolution: TariffResolution,
    ) -> None:
        """Recursively walk a topology sub-tree and assign devices to zones.

        A ``meter`` node defines the zone: it becomes that zone's grid
        reference (or, for a difference meter, its minuend and subtrahend)
        and owns all PRODUCER/STORAGE devices in its subtree.  A non-METER
        node (e.g. a derived consumer) is skipped but its children are still
        traversed so nested sub-circuits are found.
        """
        device = self._registry.get(node.device_id)
        if device is None:
            for child in node.children:
                self._collect_zone_from_node(child, zones, claimed, resolution)
            return

        claimed.add(node.device_id)

        if device.category is DeviceCategory.METER:
            tariff_id = resolution.import_tariff_of(device.device_id)
            if tariff_id:
                zone = zones.setdefault(tariff_id, _TariffZone(tariff_id))
                spec = self._cfg.devices.get(device.device_id)
                minuend = spec.settings.get("minuend") if spec is not None else None
                subtrahend = spec.settings.get("subtrahend") if spec is not None else None
                if spec is not None and spec.type == "differential" and minuend and subtrahend:
                    zone.diff_minuend_id = minuend
                    zone.diff_subtrahend_id = subtrahend
                else:
                    zone.meter_ids.append(device.device_id)
                for child in node.children:
                    self._collect_subtree_for_zone(child, zone, claimed)
        else:
            # Non-meter node (consumer, etc.) — recurse for nested sub-zones
            for child in node.children:
                self._collect_zone_from_node(child, zones, claimed, resolution)

    def _collect_subtree_for_zone(
        self,
        node: TopologyNode,
        zone: _TariffZone,
        claimed: set[str],
    ) -> None:
        """Add all PRODUCER/STORAGE devices in *node*'s subtree to *zone*.

        Stops recursing into nested ``meter`` nodes — those define their own zones.
        """
        device = self._registry.get(node.device_id)
        claimed.add(node.device_id)
        if device is not None:
            if device.category is DeviceCategory.PV:
                zone.producer_ids.append(device.device_id)
            elif device.category is DeviceCategory.BATTERY:
                zone.storage_ids.append(device.device_id)
            elif device.category is DeviceCategory.METER:
                # Nested meter — will be its own zone; don't claim for parent
                claimed.discard(node.device_id)
                return
        for child in node.children:
            self._collect_subtree_for_zone(child, zone, claimed)

    def _compute_zone_market_prices(
        self,
        tariff_prices: dict[str, float],
        device_states: dict[str, Any],
    ) -> dict[str, float]:
        """Compute blended market price per tariff zone (€/kWh)."""
        breakdown = self._compute_zone_market_breakdown(tariff_prices, device_states)
        return {
            tariff_id: float(parts.get("price_eur_per_kwh", 0.0))
            for tariff_id, parts in breakdown.items()
        }

    def _compute_zone_market_breakdown(
        self,
        tariff_prices: dict[str, float],
        device_states: dict[str, Any],
    ) -> dict[str, dict[str, float]]:
        """Compute per-zone market-price components for UI diagnostics.

        Returns, per tariff ID:

        - ``price_eur_per_kwh``
        - ``grid_frac`` / ``pv_frac`` / ``bat_frac``
        - ``grid_w`` / ``pv_w`` / ``bat_w``

        Fractions always sum to approximately 1.0 when total power is > 0.
        """

        def _parts(price: float, grid_w: float, pv_w: float, bat_w: float) -> dict[str, float]:
            total_w = max(0.0, grid_w) + max(0.0, pv_w) + max(0.0, bat_w)
            if total_w <= 0.0:
                return {
                    "price_eur_per_kwh": float(price),
                    "grid_frac": 1.0,
                    "pv_frac": 0.0,
                    "bat_frac": 0.0,
                    "grid_w": max(0.0, grid_w),
                    "pv_w": max(0.0, pv_w),
                    "bat_w": max(0.0, bat_w),
                }
            return {
                "price_eur_per_kwh": float(price),
                "grid_frac": max(0.0, grid_w) / total_w,
                "pv_frac": max(0.0, pv_w) / total_w,
                "bat_frac": max(0.0, bat_w) / total_w,
                "grid_w": max(0.0, grid_w),
                "pv_w": max(0.0, pv_w),
                "bat_w": max(0.0, bat_w),
            }
        result: dict[str, float] = {}
        breakdown: dict[str, dict[str, float]] = {}
        cost_bases = self._ledger.all_cost_bases()

        # ── Pass 1: direct zones ──────────────────────────────────────────────
        for tariff_id, import_price in tariff_prices.items():
            if import_price <= 0.0:
                continue
            zone = self._tariff_zones.get(tariff_id)

            # No zone object (or zone with no local renewables/storage) →
            # may be a pure differential zone, handled in pass 2.
            if zone is None:
                continue
            if zone.diff_minuend_id is not None and not zone.meter_ids:
                # Purely differential — skip to pass 2
                continue

            if not zone.producer_ids and not zone.storage_ids:
                # Direct zone but no renewables → always 100 % grid rate
                result[tariff_id] = import_price
                breakdown[tariff_id] = _parts(import_price, grid_w=1.0, pv_w=0.0, bat_w=0.0)
                continue

            # Clamped grid import for this zone's sub-meter
            grid_w = max(0.0, sum(
                (s.power_w or 0.0)
                for did in zone.meter_ids
                if (s := device_states.get(did)) is not None and s.power_w is not None
            ))

            pv_w = sum(
                abs(s.power_w)
                for did in zone.producer_ids
                if (s := device_states.get(did)) is not None and s.power_w is not None
            )

            bat_w = 0.0
            bat_cost = 0.0
            for did in zone.storage_ids:
                s = device_states.get(did)
                if s is not None and s.power_w is not None and s.power_w < 0.0:
                    dw = abs(s.power_w)
                    bat_w += dw
                    bat_cost += dw * cost_bases.get(did, 0.0)

            total_w = pv_w + grid_w + bat_w
            if total_w <= 0.0:
                result[tariff_id] = import_price
                breakdown[tariff_id] = _parts(import_price, grid_w=1.0, pv_w=0.0, bat_w=0.0)
                continue

            bat_basis = bat_cost / bat_w if bat_w > 0.0 else 0.0
            pv_price = self._zone_pv_opportunity_price(tariff_id, zone, tariff_prices, device_states)
            price = (
                (pv_w  / total_w) * pv_price
                + (grid_w / total_w) * import_price
                + (bat_w  / total_w) * bat_basis
            )
            result[tariff_id] = price
            breakdown[tariff_id] = _parts(price, grid_w=grid_w, pv_w=pv_w, bat_w=bat_w)

        # ── Pass 2: differential zones ────────────────────────────────────────
        for tariff_id, import_price in tariff_prices.items():
            if import_price <= 0.0 or tariff_id in result:
                continue
            zone = self._tariff_zones.get(tariff_id)
            if zone is None or zone.diff_minuend_id is None:
                # No zone or not a differential zone → flat rate
                result[tariff_id] = import_price
                breakdown[tariff_id] = _parts(import_price, grid_w=1.0, pv_w=0.0, bat_w=0.0)
                continue

            minuend_state = device_states.get(zone.diff_minuend_id)
            subtrahend_state = device_states.get(zone.diff_subtrahend_id) if zone.diff_subtrahend_id else None

            z1_w = (minuend_state.power_w or 0.0) if minuend_state else 0.0
            z2_w = (subtrahend_state.power_w or 0.0) if subtrahend_state else 0.0

            # Differential load (e.g. heatpump = Z1 - Z2), clamped to ≥ 0
            diff_w = max(0.0, z1_w - z2_w)
            if diff_w <= 0.0:
                result[tariff_id] = import_price
                breakdown[tariff_id] = _parts(import_price, grid_w=1.0, pv_w=0.0, bat_w=0.0)
                continue

            # Z2 exporting (negative) → that surplus can flow into this circuit,
            # but never more than the differential load itself.
            z2_feedback_w = min(diff_w, max(0.0, -z2_w))
            # Remainder is served by direct grid via Z1
            z1_grid_w = max(0.0, diff_w - z2_feedback_w)

            feedback_pv_w = z2_feedback_w
            feedback_bat_w = 0.0

            if z2_feedback_w > 0.0 and zone.diff_subtrahend_id:
                # The exported energy came from PV / batteries — NOT from the grid.
                # Compute the actual source cost of Z2's local generation, ignoring
                # the household import-tariff rate entirely.
                subtrahend_zone = next(
                    (z for z in self._tariff_zones.values()
                     if zone.diff_subtrahend_id in z.meter_ids),
                    None,
                )
                if subtrahend_zone is not None:
                    sz_pv_w = sum(
                        abs(s.power_w)
                        for did in subtrahend_zone.producer_ids
                        if (s := device_states.get(did)) is not None and s.power_w is not None
                    )
                    sz_bat_w = 0.0
                    sz_bat_cost = 0.0
                    for did in subtrahend_zone.storage_ids:
                        s = device_states.get(did)
                        if s is not None and s.power_w is not None and s.power_w < 0.0:
                            dw = abs(s.power_w)
                            sz_bat_w += dw
                            sz_bat_cost += dw * cost_bases.get(did, 0.0)
                    sz_source_w = sz_pv_w + sz_bat_w
                    if sz_source_w > 0.0:
                        sz_bat_basis = sz_bat_cost / sz_bat_w if sz_bat_w > 0.0 else 0.0
                        feedback_pv_w = z2_feedback_w * (sz_pv_w / sz_source_w)
                        feedback_bat_w = z2_feedback_w * (sz_bat_w / sz_source_w)
                        feedback_price = (
                            (sz_pv_w  / sz_source_w) * self._pv_opportunity_price
                            + (sz_bat_w / sz_source_w) * sz_bat_basis
                        )
                    else:
                        feedback_pv_w = z2_feedback_w
                        feedback_bat_w = 0.0
                        feedback_price = self._pv_opportunity_price
                else:
                    feedback_pv_w = z2_feedback_w
                    feedback_bat_w = 0.0
                    feedback_price = self._pv_opportunity_price
            else:
                feedback_price = import_price
                feedback_pv_w = 0.0
                feedback_bat_w = 0.0

            price = (
                (z1_grid_w     / diff_w) * import_price
                + (z2_feedback_w / diff_w) * feedback_price
            )
            result[tariff_id] = price
            breakdown[tariff_id] = _parts(
                price,
                grid_w=z1_grid_w,
                pv_w=feedback_pv_w,
                bat_w=feedback_bat_w,
            )

        return breakdown

    def _zone_pv_opportunity_price(
        self,
        tariff_id: str,
        zone: _TariffZone,
        tariff_prices: dict[str, float],
        device_states: dict[str, Any],
    ) -> float:
        """Opportunity price of PV used in *zone* (see ``surplus_opportunity_price``).

        Only the default zone's surplus feeds the separately billed loads;
        every other zone keeps the export price.
        """
        export_price = self._pv_opportunity_price
        if tariff_id != (self._cfg.default_tariff_id or ""):
            return export_price
        secondary_price = self._secondary_import_price(tariff_prices, device_states)
        zone_grid_w = self._default_zone_grid_power_w(device_states)
        site = device_states.get(self._grid_meter_id) if self._grid_meter_id else None
        if (
            secondary_price is None
            or zone_grid_w is None
            or site is None
            or site.power_w is None
        ):
            return export_price
        charge_w = sum(
            s.power_w
            for did in zone.storage_ids
            if (s := device_states.get(did)) is not None
            and s.power_w is not None
            and s.power_w > 0.0
        )
        return surplus_opportunity_price(
            site_grid_w=site.power_w,
            zone_grid_w=zone_grid_w,
            storage_charge_w=charge_w,
            export_price=export_price,
            secondary_price=secondary_price,
        )

    def _default_zone_grid_power_w(self, device_states: dict[str, Any]) -> float | None:
        """Return grid import power (W) for the default tariff zone's sub-meter.

        In Messkonzept 8 this is the household meter (Z2, Tibber), which
        measures only the household circuit — not the heatpump circuit.
        Returns ``None`` when the default tariff zone has no meter devices.
        """
        default_tariff = self._cfg.default_tariff_id or ""
        zone = self._tariff_zones.get(default_tariff)
        if zone is None or not zone.meter_ids:
            return None
        vals = [
            s.power_w
            for did in zone.meter_ids
            if (s := device_states.get(did)) is not None and s.power_w is not None
        ]
        return sum(vals) if vals else None

    def _tariff_label(self, tariff_id: str) -> str:
        """Display name of a tariff: its ``label``, or its id as words."""
        raw = (self._cfg.tariffs or {}).get(tariff_id) or {}
        return str(raw.get("label") or tariff_id.replace("_", " ").capitalize())

    def _flow_loads(self) -> list[tuple[str, str, str | None]]:
        """The loads the energy flows show apart from the household, as
        ``(device_id, purpose, own tariff)``: the chargers, and everything
        for heating and cooling.  A switch counts for the device it switches
        (see ``_energy_flows``); a consumer whose meter is part of another
        counted one is left out."""
        specs = self._cfg.devices
        own_tariff = {
            did: tariff_id
            for tariff_id, ids in self._secondary_consumers().items() for did in ids
        }
        shown = (Purpose.MOBILITY, Purpose.HEATING_COOLING)
        out: list[tuple[str, str, str | None]] = []
        for device in self._registry.all():
            spec = specs.get(device.device_id)
            if spec is None or device.category in (
                DeviceCategory.VEHICLE, DeviceCategory.METER, DeviceCategory.PV,
                DeviceCategory.BATTERY, DeviceCategory.SENSOR,
            ):
                continue
            purpose = device_purpose(spec, specs)
            if purpose not in shown:
                continue
            parent = specs.get(spec.included_in) if spec.included_in else None
            if parent is not None and device_purpose(parent, specs) in shown:
                continue
            out.append((device.device_id, purpose.value, own_tariff.get(device.device_id)))
        return out

    async def _energy_flows(self, start: datetime, end: datetime) -> dict[str, Any]:
        """Where the energy in ``[start, end)`` came from and where it went
        (``core/energy_flows``): consumption by purpose per bucket, grid energy
        and cost per tariff, and the flows between sources and sinks."""
        default_tariff = (
            self._cfg.default_tariff_id
            or next((t for t, c in self._cfg.tariffs.items() if tariff_direction(c) == IMPORT), "")
            or "default")
        now = datetime.now(UTC)
        hourly = end - start > timedelta(days=3) or start < now - HISTORY_5M_RETENTION
        bucket_h = 1.0 if hourly else 5.0 / 60.0

        async def series(device_id: str) -> dict[datetime, Any]:
            rows = await self._storage.query_history(device_id, start, end, hourly=hourly)
            return {r.timestamp: r for r in rows if start <= r.timestamp < end}

        def kw(rows: dict[datetime, Any], t: datetime) -> float:
            row = rows.get(t)
            return (row.power_w or 0.0) / 1000.0 if row is not None else 0.0

        grid = await series(self._grid_meter_id) if self._grid_meter_id else {}
        pv = [await series(d.device_id) for d in self._registry.by_category(DeviceCategory.PV)]
        batteries = {sc.device_id: (sc, await series(sc.device_id)) for sc in self._storage_constraints}

        # A switch and the device it switches are one load: the one with readings.
        specs = self._cfg.devices
        loads: dict[str, tuple[str, str | None, dict[datetime, Any]]] = {}
        for device_id, purpose, tariff_id in self._flow_loads():
            rows = await series(device_id)
            if any(r.power_w for r in rows.values()):
                loads[device_id] = (purpose, tariff_id, rows)
        for device_id in list(loads):
            spec = specs.get(device_id)
            if spec is not None and spec.controlled_by in loads:
                del loads[spec.controlled_by]

        # Prices: the default tariff's per accounting slot as it was booked,
        # the others from their tariff; the current price where neither knows.
        current = await self._fetch_tariff_prices(now)
        slots = await booked_slots(self, start - timedelta(hours=1), end)
        step = self._savings._step_minutes
        booked = {r["slot_start"]: r["import_price"] for r in slots if r.get("import_price")}
        hour_price: dict[tuple[str, datetime], float | None] = {}

        async def price(tariff_id: str, t: datetime) -> float | None:
            if tariff_id == default_tariff:
                return booked.get(slot_start(t, step)) or current.get(tariff_id)
            key = (tariff_id, t.replace(minute=0, second=0, microsecond=0))
            if key not in hour_price:
                value: float | None = None
                tariff = self._tariffs.get(tariff_id)
                if tariff is not None:
                    with contextlib.suppress(Exception):
                        value = await tariff.price_at(key[1])
                hour_price[key] = value if value and value > 0.0 else current.get(tariff_id)
            return hour_price[key]

        tariff_ids = list(dict.fromkeys([default_tariff, *(t for _, t, _ in loads.values() if t)]))
        capacity = sum(sc.capacity_kwh for sc, _ in batteries.values())
        buckets: list[FlowBucket] = []
        for t in sorted(grid):
            if grid[t].power_w is None:
                continue
            soc = [
                (rows[t].soc_pct, sc.capacity_kwh) for sc, rows in batteries.values()
                if t in rows and rows[t].soc_pct is not None
            ]
            buckets.append(FlowBucket(
                start=t,
                hours=bucket_h,
                grid_kw=grid[t].power_w / 1000.0,
                solar_kw=sum(abs(kw(rows, t)) for rows in pv),
                battery_kw=sum(kw(rows, t) for _, rows in batteries.values()),
                loads=[
                    MeasuredLoad(purpose, max(kw(rows, t), 0.0), tariff_id)
                    for purpose, tariff_id, rows in loads.values()
                ],
                prices={
                    tid: p for tid in tariff_ids if (p := await price(tid, t)) is not None
                },
                soc_pct=(
                    sum(s * c for s, c in soc) / sum(c for _, c in soc)
                    if soc and len(soc) == len(batteries) and capacity > 0 else None
                ),
            ))
        summary = summarize(buckets, default_tariff)

        own_tariff_loads: dict[str, list[str]] = defaultdict(list)
        for device_id, (_, tariff_id, _) in loads.items():
            if tariff_id:
                own_tariff_loads[tariff_id].append(self._label(device_id))
        several = len(summary.grid_kwh.keys() | set(tariff_ids)) > 1

        def node_label(node: str) -> str:
            if node.startswith(GRID_PREFIX):
                return f"Grid · {self._tariff_label(node[len(GRID_PREFIX):])}" if several else "Grid"
            return _FLOW_NODE_LABELS.get(node, node.replace("_", " ").capitalize())

        # Sources, then the batteries, then the sinks; a load on its own
        # tariff ends up next to its tariff's grid.
        sinks = [HOUSEHOLD, Purpose.MOBILITY.value, Purpose.HEATING_COOLING.value, EXPORT]
        ranks = [SOLAR, *(f"{GRID_PREFIX}{t}" for t in tariff_ids), BATTERY, *sinks]
        nodes = sorted(
            {n for pair in summary.flows for n in pair},
            key=lambda n: (ranks.index(n) if n in ranks else len(ranks), n),
        )
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "resolution": "1h" if hourly else "5m",
            "bucket_minutes": 60 if hourly else 5,
            "series": [
                {
                    "t": b.start.isoformat(),
                    "solar_kw": round(b.solar_kw, 4),
                    "soc_pct": None if b.soc_pct is None else round(b.soc_pct, 1),
                    "purposes_kw": {k: round(v, 4) for k, v in b.purposes_kw.items()},
                    # The batteries (+ = charging) and the grid connection.
                    "battery_kw": round(m.battery_kw, 4),
                    "import_kw": round(max(m.grid_kw, 0.0), 4),
                    "export_kw": round(max(-m.grid_kw, 0.0), 4),
                    # What came from the grid at each tariff (kW).
                    "imports_kw": _grid_by_tariff(b.flows, m.hours),
                }
                for m, b in zip(buckets, summary.series, strict=True)
            ],
            "totals": {
                "solar_kwh": round(summary.solar_kwh, 3),
                "export_kwh": round(summary.export_kwh, 3),
                "import_kwh": round(sum(summary.grid_kwh.values()), 3),
                "used_kwh": round(sum(summary.purposes_kwh.values()), 3),
                "purposes_kwh": {k: round(v, 3) for k, v in summary.purposes_kwh.items()},
            },
            "tariffs": [
                {
                    "tariff_id": tid,
                    "label": self._tariff_label(tid),
                    "default": tid == default_tariff,
                    "devices": own_tariff_loads.get(tid, []),
                    "import_kwh": round(summary.grid_kwh.get(tid, 0.0), 3),
                    "cost_eur": (
                        None if (c := summary.grid_cost.get(tid, 0.0)) is None else round(c, 4)
                    ),
                }
                for tid in tariff_ids
            ],
            "nodes": [
                {
                    "id": n, "label": node_label(n),
                    "kind": "source" if n == SOLAR or n.startswith(GRID_PREFIX)
                    else "storage" if n == BATTERY else "sink",
                }
                for n in nodes
            ],
            "flows": [
                {"source": s, "target": t, "kwh": round(v, 3)}
                for (s, t), v in sorted(summary.flows.items()) if v >= 0.0005
            ],
        }

    async def _other_tariff_prices(self, timestamps: list[datetime]) -> list[dict[str, Any]]:
        """Import prices of the tariffs next to the default one that a load
        is billed on, aligned to *timestamps* (for "Prices ahead")."""
        out: list[dict[str, Any]] = []
        for tariff_id, device_ids in self._secondary_consumers().items():
            tariff = self._tariffs.get(tariff_id)
            if tariff is None:
                continue
            try:
                pts = sorted(await tariff.price_schedule(self._horizon), key=lambda p: p.timestamp)
            except Exception as exc:  # noqa: BLE001
                _log.debug("No price schedule of tariff %s: %s", tariff_id, exc)
                continue
            if not pts:
                continue

            def at(ts: datetime, pts: list[TariffPoint] = pts) -> float:
                prev = pts[0]
                for p in pts:
                    if p.timestamp > ts:
                        break
                    prev = p
                return float(prev.price_eur_per_kwh)

            prices = [round(at(t), 5) for t in timestamps]
            if not any(p > 0.0 for p in prices):
                continue
            out.append({
                "tariff_id": tariff_id,
                "label": self._tariff_label(tariff_id),
                "devices": [self._label(d) for d in device_ids],
                "prices": prices,
                # A price that never changes is a figure, not a curve.
                "fixed": max(prices) - min(prices) < 1e-6,
            })
        return out

    async def _aligned_forecast(self) -> dict:
        """Last forecast snapshot aligned to the active plan timesteps.

        Served by ``/api/forecast`` and used for the MQTT price curve.
        """
        plan = self._display_plan or self._control_loop._active_plan
        if plan is None or not plan.intents:
            return {"timestamps": [], "prices": [], "export_prices": [],
                    "pv_kw": [], "consumption_kw": [], "step_minutes": self._optimizer._step_min,
                    "storage_capacity": {}, "tariff_prices": []}

        # Deduplicate and sort plan timestamps
        timestamps = sorted({i.timestep for i in plan.intents})
        pts_price = sorted(self._last_forecast_pts.get(ForecastQuantity.PRICE, []),
                           key=lambda p: p.timestamp)
        pts_var_price = sorted(self._last_variable_price_pts, key=lambda p: p.timestamp)
        pts_pv    = sorted(self._last_forecast_pts.get(ForecastQuantity.PV_GENERATION, []),
                           key=lambda p: p.timestamp)
        pts_cons_raw = self._last_forecast_pts.get(ForecastQuantity.CONSUMPTION, [])

        def nn_value(pts: list[ForecastPoint], ts: datetime) -> float:
            if not pts:
                return 0.0
            best = min(pts, key=lambda p: abs((p.timestamp - ts).total_seconds()))
            return float(best.value)

        def ff_value(pts: list[ForecastPoint], ts: datetime) -> float:
            """Forward-fill value at *ts* (piecewise-constant, left-hold).

            For PV this avoids nearest-neighbour artefacts around night gaps
            (e.g. midnight accidentally snapping to sunrise values).
            """
            if not pts:
                return 0.0
            if ts < pts[0].timestamp:
                return 0.0
            prev = pts[0]
            for p in pts:
                if p.timestamp > ts:
                    break
                prev = p
            return float(prev.value)

        def nn_flag(flags_by_ts: dict[datetime, bool], ts: datetime) -> bool:
            """Nearest-timestamp mapping for estimated flags.

            Plan timestamps are often 15-min while source schedules may be
            hourly, so exact dict lookup can miss flags and hide dashed lines.
            """
            if not flags_by_ts:
                return False
            nearest_ts = min(flags_by_ts.keys(), key=lambda t: abs((t - ts).total_seconds()))
            return bool(flags_by_ts.get(nearest_ts, False))

        # Consumption: multiple providers produce duplicate timestamps — sum them.
        # Strategy: group all raw points by their original timestamp, sum across
        # providers, then nearest-neighbour interpolate onto plan timestamps.
        # This is correct regardless of whether the plan step < provider step (e.g.
        # 15-min plan steps with hourly consumption profiles) because NN fills every
        # plan step from the closest available summed value.
        from collections import defaultdict
        cons_by_ts: dict[datetime, float] = defaultdict(float)
        for pt in pts_cons_raw:
            cons_by_ts[pt.timestamp] += float(pt.value)
        cons_pts_summed = sorted(
            [ForecastPoint(timestamp=ts, value=v) for ts, v in cons_by_ts.items()],
            key=lambda p: p.timestamp,
        )

        # The feed-in prices of the site's feed-in tariff (a flat scalar is
        # inaccurate when they follow the spot price).
        ep_pts = [
            ForecastPoint(timestamp=tp.timestamp, value=tp.price_eur_per_kwh)
            for tp in await feed_in_schedule(
                self._tariffs, self._cfg.feed_in_tariff_id, self._horizon)
        ]

        def ep_value(ts: datetime) -> float:
            if ep_pts:
                return nn_value(ep_pts, ts)
            return float(self._pv_opportunity_price)

        # The consumption forecast per consumer, for the breakdown in the UI.
        by_device: list[dict[str, Any]] = []
        for device_id, provider in getattr(self, "_device_forecast_providers", {}).items():
            if provider.quantity != ForecastQuantity.CONSUMPTION:
                continue
            try:
                pts = sorted(await provider.get_forecast(self._horizon), key=lambda p: p.timestamp)
            except Exception as exc:  # noqa: BLE001
                _log.debug("No forecast of %s for the breakdown: %s", device_id, exc)
                continue
            if not pts:
                continue
            spec = self._cfg.devices.get(device_id)
            by_device.append({
                "device_id": device_id,
                "label": self._label(device_id),
                "purpose": self._device_relations(spec)["purpose"],
                "kw": [round(nn_value(pts, t), 4) for t in timestamps],
            })

        price_estimated = [nn_flag(self._last_price_estimated_by_ts, t) for t in timestamps]
        variable_estimated = [
            nn_flag(self._last_variable_price_estimated_by_ts, t) for t in timestamps
        ]
        sources = getattr(self, "_price_estimate_source", {})
        variable_id = self._pick_ui_variable_tariff_id()
        price_band = self._price_band_series(self._cfg.default_tariff_id, timestamps, price_estimated)
        variable_band = self._price_band_series(variable_id, timestamps, variable_estimated)

        return {
            "consumption_by_device": by_device,
            "default_tariff": {
                "tariff_id": self._cfg.default_tariff_id,
                "label": self._tariff_label(self._cfg.default_tariff_id or ""),
            },
            "tariff_prices": await self._other_tariff_prices(timestamps),
            "timestamps":    [t.isoformat() for t in timestamps],
            "prices":        [nn_value(pts_price, t) for t in timestamps],
            "price_is_estimated": price_estimated,
            "variable_prices": [nn_value(pts_var_price, t) for t in timestamps],
            "variable_price_is_estimated": variable_estimated,
            # How the estimated prices were made (spot_forecast, spot_weekly_mean, weekly_mean,
            # daily_repeat) and, for a spot forecast, the range 80 % of its errors stayed in.
            "price_estimate_source": sources.get(self._cfg.default_tariff_id or ""),
            "price_low": price_band[0], "price_high": price_band[1],
            "variable_price_estimate_source": sources.get(variable_id or ""),
            "variable_price_low": variable_band[0], "variable_price_high": variable_band[1],
            "export_prices": [ep_value(t) for t in timestamps],
            "pv_kw":         [ff_value(pts_pv, t) for t in timestamps],
            "pv_is_estimated": [nn_flag(self._last_pv_estimated_by_ts, t) for t in timestamps],
            "consumption_kw": [nn_value(cons_pts_summed, t) for t in timestamps],
            "step_minutes":  self._optimizer._step_min,
            "storage_capacity": {
                sc.device_id: {
                    "capacity_kwh":         sc.capacity_kwh,
                    "min_soc_pct":          sc.min_soc_pct,
                    "max_soc_pct":          sc.max_soc_pct,
                    "charge_efficiency":    sc.charge_efficiency,
                    "discharge_efficiency": sc.discharge_efficiency,
                    "charge_loss_w":        sc.charge_loss_w,
                    "discharge_loss_w":     sc.discharge_loss_w,
                }
                for sc in self._planning_storage_constraints()
            },
        }

    async def _fetch_tariff_prices(self, now: datetime) -> dict[str, float]:
        """Return the current price of every purchase tariff that has one (> 0 €/kWh).

        Feed-in tariffs are left out, so the market-price cards only show
        metering zones with a purchase price.

        Cached for 30 s: prices change hourly, but this is called for every
        /api/status request AND every ~3 s per SSE stream client, and each
        tariff lookup may be a remote ioBroker read.
        """
        cached = getattr(self, "_tariff_price_cache", None)
        if cached is not None and (time.monotonic() - cached[0]) < 30.0:
            return cached[1]

        prices: dict[str, float] = {}
        for tariff_id, tariff in self._tariffs.items():
            if direction_of(tariff) != IMPORT:
                continue
            try:
                p = await tariff.price_at(now)
                if p > 0.0:
                    prices[tariff_id] = p
            except Exception:  # noqa: BLE001
                pass
        self._tariff_price_cache = (time.monotonic(), prices)
        return prices

    def _spot_forecast_plan_use(self, diag: dict[str, Any]) -> dict[str, Any]:
        """Whether the last plan used the estimates of a spot price forecast
        (*diag*: its diagnostics), for the Learning page: ``state`` ``used`` (the
        model's or the earlier auction's), ``weekly_mean`` (only its mean of the
        last week), ``not_used`` or ``no_plan``; with the reason when not used."""
        sources = getattr(self, "_plan_price_estimates", None)
        source = sources[0].get(self._cfg.default_tariff_id or "") if sources else None
        outlook = bool(getattr(self, "_plan_has_outlook", False))
        problem = diag.get("estimate_problem")
        if source is None:
            return {"state": "no_plan", "source": None, "outlook": False,
                    "reason": "No plan with estimated prices has been made yet."}
        if source == "spot_forecast":
            return {"state": "used", "source": source, "outlook": outlook, "reason": None}
        if source == "spot_weekly_mean":
            reason = problem or (
                "This zone has no weather model; the mean of the last week is its estimate."
                if not diag.get("has_weather_model") else
                "The model has no estimate for these days yet.")
            return {"state": "weekly_mean", "source": source, "outlook": outlook,
                    "reason": reason}
        reason = problem or ("The default tariff does not follow this spot price, or the "
                             "forecast had nothing for the days the plan estimates.")
        return {"state": "not_used", "source": source, "outlook": outlook, "reason": reason}

    async def _extend_tariff_schedule(
        self, schedule: list[TariffPoint], tariff_id: str | None = None,
        horizon: timedelta | None = None,
    ) -> tuple[list[TariffPoint], set[datetime]]:
        """A tariff schedule extended with estimated prices beyond the published ones.

        In this order: from a spot price forecast (``type: learned_price``)
        when one is configured and the tariff follows that spot price; the
        mean of the last week's prices of the tariff per time of day, once
        four days of them have been seen; the last day repeated at half its
        swing.  *horizon*: how far (default: the planning horizon).
        """
        horizon = horizon or self._horizon
        history: dict[datetime, float] = {}
        sources: dict[str, str] = self.__dict__.setdefault("_price_estimate_source", {})
        bands: dict[str, dict[datetime, tuple[float, float]]] = self.__dict__.setdefault(
            "_price_estimate_band", {})
        key = tariff_id or ""
        bands.pop(key, None)
        if tariff_id is not None:
            store = getattr(self, "_tariff_price_history", None)
            if store is None:
                data_dir = getattr(getattr(self, "_build_ctx", None), "data_dir", None)
                store = self._tariff_price_history = TariffPriceHistory(
                    data_dir / "tariff_price_history.json" if data_dir is not None else None)
            store.record(tariff_id, schedule)
            history = store.prices(tariff_id)
        for provider in getattr(self, "_forecast_providers", []):
            if getattr(provider, "quantity", None) is not ForecastQuantity.SPOT_PRICE:
                continue
            band: dict[datetime, tuple[float, float]] = {}
            try:
                curve = await provider.spot_curve()
                ext = _extend_tariff_schedule_with_spot_forecast(
                    schedule, curve, horizon, band=band) if curve is not None else None
            except Exception as exc:  # noqa: BLE001 — estimating must never break planning
                _log.warning("Spot price forecast %r failed: %s",
                             getattr(provider, "forecast_id", "?"), exc)
                ext = None
            if ext is not None:
                sources[key] = "spot_forecast" if curve.source == "model" else "spot_weekly_mean"
                if band:
                    bands[key] = band
                return ext
        repeat = _extend_tariff_schedule_with_daily_repeat(schedule, horizon)
        sources[key] = "daily_repeat"
        if repeat[1] and history:
            # The same slots as the repeat would fill, from the week instead of one day.
            weekly = weekly_mean_estimates(
                schedule, history, max(repeat[1]),
                datetime.now().astimezone().tzinfo or UTC)
            if weekly is not None:
                sources[key] = "weekly_mean"
                return weekly
        return repeat

    def _price_band_series(
        self, tariff_id: str | None, timestamps: list[datetime], estimated: list[bool],
    ) -> tuple[list[float | None], list[float | None]]:
        """The band of a tariff's estimated prices on the plan's *timestamps* (None without)."""
        band = getattr(self, "_price_estimate_band", {}).get(tariff_id or "", {})
        low: list[float | None] = []
        high: list[float | None] = []
        starts = sorted(band)
        for ts, est in zip(timestamps, estimated):
            i = bisect.bisect_right(starts, ts) - 1
            # The slot of the tariff the plan step lies in (tariffs step by an hour at most).
            edges = band[starts[i]] if est and i >= 0 and ts - starts[i] < timedelta(hours=1) else None
            low.append(round(edges[0], 5) if edges else None)
            high.append(round(edges[1], 5) if edges else None)
        return low, high

    async def _build_tariff_zone_inputs(
        self, horizon: timedelta | None = None,
    ) -> tuple[list[ForecastPoint], dict[datetime, bool], list[SecondaryTariffLoad]]:
        """Return the optimizer's price inputs, split by metering zone.

        * the default tariff's import price (with its estimated-source flags),
          which is what every flexible device — batteries, EV chargers — pays
          for an extra kWh, and
        * one ``SecondaryTariffLoad`` per other tariff that has consumers with
          a forecast (e.g. a heat pump on a flat heat-pump tariff).

        Earlier versions blended all tariffs into a single price weighted by
        forecast load.  That made cheap flat-rate load drag the price down in
        exactly the hours it was largest, so flexible devices were scheduled
        against a price they never pay.

        Returns ``([], {}, [])`` when the default tariff has no usable price
        schedule; the caller then falls back to any tariff with prices.

        *horizon*: how far prices and loads are asked for and estimated
        (default: the planning horizon).
        """
        horizon = horizon or self._horizon
        primary_id = self._cfg.default_tariff_id
        primary = self._tariffs.get(primary_id) if primary_id else None
        if primary is None:
            return [], {}, []
        try:
            sched = await primary.price_schedule(horizon)
        except Exception as exc:  # noqa: BLE001
            _log.debug("Default tariff %r has no price schedule: %s", primary_id, exc)
            return [], {}, []
        if not sched or not any(tp.price_eur_per_kwh > 0.001 for tp in sched):
            return [], {}, []
        ext, est_ts = await self._extend_tariff_schedule(sched, primary_id, horizon)
        primary_prices = [
            ForecastPoint(timestamp=tp.timestamp, value=tp.price_eur_per_kwh) for tp in ext
        ]
        estimated_by_ts = {tp.timestamp: (tp.timestamp in est_ts) for tp in ext}

        # Forecast load of consumers billed on any other tariff, per tariff.
        load_by_tariff: dict[str, dict[datetime, float]] = defaultdict(dict)
        series_by_tariff: dict[str, list[list[ForecastPoint]]] = {}
        forecast_cfgs = effective_forecast_configs(self._cfg)
        resolution = self._cfg.tariff_resolution()
        for device_id in self._cfg.devices:
            device = self._registry.get(device_id)
            if device is None or device.category is not DeviceCategory.CONSUMER:
                continue
            fc_cfg = forecast_cfgs.get(device_id)
            if fc_cfg is None:
                continue
            tariff_id = resolution.import_tariff_of(device_id)
            if tariff_id == primary_id or tariff_id not in self._tariffs:
                continue

            try:
                # Reuse the provider planning already uses; building a fresh
                # one per plan would refit stateful (learned) forecasts.
                provider = getattr(self, "_device_forecast_providers", {}).get(device_id)
                if provider is None:
                    provider = plugin_registry.build_forecast(
                        f"{device_id}_forecast", fc_cfg, self._build_ctx
                    )
                if provider is None or provider.quantity != ForecastQuantity.CONSUMPTION:
                    continue
                pts = await provider.get_forecast(horizon)
            except Exception as exc:  # noqa: BLE001
                _log.debug("Could not build forecast for %s: %s", device_id, exc)
                continue

            # Summed with the tariff's other loads once all are known.
            series_by_tariff.setdefault(tariff_id, []).append(list(pts))

        for tariff_id, parts in series_by_tariff.items():
            load_by_tariff[tariff_id] = {p.timestamp: p.value for p in sum_forecasts(parts)}

        secondary: list[SecondaryTariffLoad] = []
        for tariff_id, loads in load_by_tariff.items():
            if not loads:
                continue
            try:
                t_sched = await self._tariffs[tariff_id].price_schedule(horizon)
            except Exception:  # noqa: BLE001
                t_sched = None
            if not t_sched:
                # No price for this tariff: its load stays in the total
                # consumption and is billed at the default price.
                continue
            t_ext, _ = await self._extend_tariff_schedule(t_sched, tariff_id, horizon)
            secondary.append(
                SecondaryTariffLoad(
                    tariff_id=tariff_id,
                    load=[
                        ForecastPoint(timestamp=ts, value=kw)
                        for ts, kw in sorted(loads.items())
                    ],
                    prices=[
                        ForecastPoint(timestamp=tp.timestamp, value=tp.price_eur_per_kwh)
                        for tp in t_ext
                    ],
                )
            )
        return primary_prices, estimated_by_ts, secondary

    def _pick_ui_variable_tariff_id(self) -> str | None:
        """Select a tariff ID suitable for variable-price charting.

        Prefer the configured default tariff if it is variable, otherwise the
        first configured variable tariff. Flat-rate tariffs are excluded.
        """

        def is_variable(tariff_cfg: dict[str, Any] | None) -> bool:
            if not isinstance(tariff_cfg, dict) or tariff_direction(tariff_cfg) != IMPORT:
                return False
            return str(tariff_cfg.get("type") or "").strip().lower() != "flat_rate"

        default_id = self._cfg.default_tariff_id
        if default_id and is_variable(self._cfg.tariffs.get(default_id)):
            return default_id

        for tariff_id, tariff_cfg in self._cfg.tariffs.items():
            if is_variable(tariff_cfg):
                return tariff_id

        return None

    async def _build_ui_variable_price_forecast(self) -> tuple[list[ForecastPoint], dict[datetime, bool]]:
        """Return a variable-only import-price series for UI rendering.

        This keeps the plan chart aligned with user expectations (spot/variable
        tariff only) while the optimizer can still use a blended effective price.
        """
        tariff_id = self._pick_ui_variable_tariff_id()
        if not tariff_id:
            return [], {}

        tariff = self._tariffs.get(tariff_id)
        if tariff is None:
            return [], {}

        try:
            sched = await tariff.price_schedule(self._horizon)
            if not sched:
                return [], {}
            ext, est_ts = await self._extend_tariff_schedule(sched, tariff_id)
            pts = [
                ForecastPoint(timestamp=tp.timestamp, value=tp.price_eur_per_kwh)
                for tp in ext
            ]
            return pts, {tp.timestamp: (tp.timestamp in est_ts) for tp in ext}
        except Exception:  # noqa: BLE001
            return [], {}
