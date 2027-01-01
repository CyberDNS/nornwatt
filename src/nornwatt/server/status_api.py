"""Live state: health, version, appearance, the status snapshot and its stream, alerts, the running configuration.

Routes of the HTTP API, mounted by ``Application._build_api``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from ..core import regional
from ..core.appearance import palette_payload
from ..core.control import LiveSituation
from ..core.field_names import neutral
from ..core.online_services import online_services
from ..plugins import registry as plugin_registry
from ..version import version_info
from .plan_inputs import _virtual_forecast_power_w

if TYPE_CHECKING:
    from . import Application

_log = logging.getLogger(__name__)


def mount_status_api(api: FastAPI, app: Application) -> None:
    """Live state: health, version, appearance, the status snapshot and its stream, alerts, the running configuration."""

    @api.get("/health")
    async def health() -> dict:
        """Liveness probe endpoint used by container health checks."""
        return {"status": "ok", "configuration": app.configuration_state()["state"]}

    @api.get("/api/version")
    async def get_version() -> dict:
        """Version of the running build (shown in the UI, asked for in problem reports)."""
        return version_info()

    @api.get("/api/online-services")
    async def get_online_services() -> dict:
        """The online services the running configuration contacts: per
        service the settings that use it, what each sends (secrets only
        named), how often, and the last contact since the start."""
        cfg = app.running_config()
        return {"services": online_services(cfg, plugin_registry) if cfg is not None else []}

    @api.get("/api/appearance")
    async def get_appearance() -> dict:
        """The colour palette and groups, and the colours configured for
        the groups and devices (``core/appearance``; the UI resolves what
        is drawn).  ``/api/status`` repeats the configured part, so a
        change shows on every open display."""
        return {**palette_payload(), "configured": app.appearance_state()}

    async def _status_payload() -> dict:
        """Live snapshot: grid power, price, device states, setpoints, ledger.

        Shared by ``GET /api/status`` (poll) and ``GET /api/stream`` (SSE push).
        """
        now = datetime.now(timezone.utc)

        app._sync_ledger_stored_energy_from_soc()

        grid_power_w = 0.0
        if app._grid_meter_id:
            s = app._registry.latest_state(app._grid_meter_id)
            if s and s.power_w is not None:
                grid_power_w = s.power_w

        current_price = 0.0
        if app._default_tariff is not None:
            try:
                current_price = await app._default_tariff.price_at(now)
            except Exception:  # noqa: BLE001
                pass

        device_states_map = {
            d.device_id: st
            for d in app._registry.all()
            if (st := app._registry.latest_state(d.device_id)) is not None
        }

        tariff_prices_status = await app._fetch_tariff_prices(now)
        market_breakdown = app._compute_zone_market_breakdown(
            tariff_prices_status,
            device_states_map,
        )

        live = LiveSituation(
            timestamp=now,
            grid_power_w=grid_power_w,
            dt_hours=0.0,
            device_states=device_states_map,
            current_price_eur_per_kwh=current_price,
            pv_opportunity_price_eur_per_kwh=app._pv_opportunity_price,
            pv_power_w=(
                abs(ps.power_w)
                if app._pv_device_id
                and (ps := app._registry.latest_state(app._pv_device_id)) is not None
                and ps.power_w is not None
                else 0.0
            ),
            storage_cost_bases=app._ledger.all_cost_bases(),
            default_zone_grid_power_w=app._default_zone_grid_power_w(device_states_map),
            secondary_price_eur_per_kwh=app._secondary_import_price(
                tariff_prices_status, device_states_map,
            ),
        )

        setpoint_rows = app._control_loop.compute_setpoints(live)
        behaviours = app._control_loop.behaviours(setpoint_rows, live)

        devices_payload = []
        controls = app.control_modes()
        for s in device_states_map.values():
            spec = app._cfg.devices.get(s.device_id)
            forecast_w = await _virtual_forecast_power_w(
                spec, getattr(app, "_device_forecast_providers", {}).get(s.device_id))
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
                    "is_virtual": spec is not None
                    and plugin_registry.source_of(spec.type) == "virtual",
                    **app._device_relations(spec),
                    "control": app.effective_control(s.device_id),
                    "control_targets": app.control_targets(s.device_id),
                    "forecast_power_w": forecast_w,
                    # Only an energy meter, and its forecast is not learned
                    # yet: neither measured nor estimated.
                    "learning": forecast_w is None and spec is not None
                    and plugin_registry.source_of(spec.type) == "virtual"
                    and (spec.forecast or {}).get("type") == "learned",
                    # The baseline: calculated from these devices.
                    "calculated_from": app._baseline_parts(s.device_id),
                    # A power sensor of the switch's HA device, not bound.
                    "unbound_power_sensor": app._unbound_power_sensors.get(s.device_id),
                }
            )
        # Devices that have not answered once since the start (unreachable):
        # shown as unavailable rather than left out.
        if app._first_poll_done.is_set():
            for device in app._registry.all():
                if device.device_id in device_states_map:
                    continue
                spec = app._cfg.devices.get(device.device_id)
                devices_payload.append({
                    "device_id": device.device_id,
                    "label": app._label(device.device_id),
                    "category": device.category.value,
                    "power_w": None,
                    "soc_pct": None,
                    "available": False,
                    "timestamp": None,
                    "is_virtual": spec is not None
                    and plugin_registry.source_of(spec.type) == "virtual",
                    **app._device_relations(spec),
                    "control": app.effective_control(device.device_id),
                    "control_targets": app.control_targets(device.device_id),
                    "forecast_power_w": None,
                    "calculated_from": app._baseline_parts(device.device_id),
                    "unbound_power_sensor": app._unbound_power_sensors.get(device.device_id),
                })

        return {
            "configuration": app.configuration_state(),
            "appearance": app.appearance_state(),
            # ISO 4217 code: every amount and price of the API is in it.
            "currency": regional.current().currency,
            "timestamp": now.isoformat(),
            "planning": app._plan_active_count > 0,
            "grid_power_w": grid_power_w,
            "current_price_eur_per_kwh": current_price,
            "pv_opportunity_price_eur_per_kwh": app._pv_opportunity_price,
            "dry_run": app._dry_run,
            # Observe mode per device the control loop commands (#134).
            "control": controls,
            "failsafe": app._failsafe.to_dict(),
            # Active alerts of the health checks (#67); GET /api/alerts
            # adds the history.
            "alerts": app._alerts.summary(),
            "devices": devices_payload,
            "setpoints": [
                {
                    "device_id": did,
                    "setpoint_w": sp,
                    # Observe mode: what would be sent; nothing is.
                    "observed": did in app._observed,
                    "behaviour": b.value if (b := behaviours.get(did)) is not None else None,
                    "mode": mode,
                    "grid_allowed": intent.grid_allowed if intent is not None else None,
                    "export_allowed": intent.export_allowed if intent is not None else None,
                    "category": (
                        dev.category.value
                        if (dev := app._registry.get(did)) is not None
                        else None
                    ),
                }
                for did, sp, mode, intent in setpoint_rows
            ],
            "ledger": app._ledger_rows(),
            "market_prices": {
                tid: float(parts.get("price_eur_per_kwh", 0.0))
                for tid, parts in market_breakdown.items()
            },
            "market_price_breakdown": market_breakdown,
            "power_charges": app.power_charge_status(),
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
            last_plan_seq = app._plan_seq
            while True:
                if app._api_stopping.is_set() or await request.is_disconnected():
                    return
                try:
                    payload = await _status_payload()
                    yield f"event: status\ndata: {json.dumps(neutral(payload))}\n\n"
                except Exception:  # noqa: BLE001
                    _log.debug("SSE status payload failed", exc_info=True)
                if app._plan_seq != last_plan_seq:
                    last_plan_seq = app._plan_seq
                    yield "event: plan\ndata: {}\n\n"
                # Sleep, but end the stream at once when the server stops.
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(app._api_stopping.wait(), interval_s)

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
        return await app._alerts.payload(max(0.0, min(hours, 24.0 * 366)))

    @api.get("/api/config")
    async def get_config() -> dict:
        """Static device configuration: categories, connections + storage parameters."""
        devices = []
        for device in app._registry.all():
            spec = app._cfg.devices.get(device.device_id)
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
                **app._device_relations(spec),
            })
        return {
            # ISO 4217 code: every amount and price of the API is in it.
            "currency": regional.current().currency,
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
                        app._efficiency_learners[sc.device_id].summary()
                        if sc.device_id in app._efficiency_learners else None
                    ),
                    # Power by SoC, learned (plugins/learned/power_curve).
                    "power_curve": (
                        app._power_curve_learners[sc.device_id].summary()
                        if sc.device_id in app._power_curve_learners else None
                    ),
                    # What it leaves at the meter while regulating, as
                    # measured (plugins/learned/regulation).
                    "regulation": (
                        app._regulation_learners[sc.device_id].summary()
                        if sc.device_id in app._regulation_learners else None
                    ),
                }
                for sc in app._storage_constraints
            ],
        }
