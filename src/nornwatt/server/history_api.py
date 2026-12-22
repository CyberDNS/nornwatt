"""Measured history: energy, power history, timelines, history imports and the learned models.

Routes of the HTTP API, mounted by ``Application._build_api``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder

from ..core import regional
from ..core.device_model import DeviceCategory
from ..core.timeutil import as_utc
from ..storage.sqlite import HISTORY_5M_RETENTION
from .field_names import NeutralJSONResponse
from .timeline import (
    NoDevices,
    UnknownDevice,
    build_group_timeline,
    build_house_timeline,
    build_timeline,
)

if TYPE_CHECKING:
    from . import Application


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


def _learned_device_id(item: dict[str, Any]) -> str:
    """The device a ``/api/learned`` entry belongs to (as the UI links it):
    its ``device_id``, else a consumption forecast's id without ``_forecast``."""
    return item.get("device_id") or str(item.get("id", "")).removesuffix("_forecast")


def mount_history_api(api: FastAPI, app: Application) -> None:
    """Measured history: energy, power history, timelines, history imports and the learned models."""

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
        end_ = min(as_utc(end), now) if end is not None else now
        if start is not None:
            start_ = as_utc(start)
        else:
            local = datetime.now(regional.site_zone())
            start_ = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        if end_ - start_ > timedelta(days=366):
            raise HTTPException(status_code=400, detail="window is limited to a year")
        return await app._energy_flows(start_, max(end_, start_))

    @api.get("/api/learned")
    async def get_learned(summary: bool = False, device_id: str | None = None) -> NeutralJSONResponse:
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
                item = await learner.diagnostics(app._horizon, detail=detail)
            else:
                item = await learner.diagnostics(detail=detail)
            item.setdefault("category", _learning_category(item))
            if item.get("kind") == "price":
                item["plan"] = app._spot_forecast_plan_use(item)
            if item.get("kind") == "pv" and not item.get("device_id"):
                item["device_id"] = app._pv_device_for(item.get("history_entity"))
            return item

        learners: list[tuple[Any, bool]] = [
            *((p, True) for p in app._forecast_providers if hasattr(p, "diagnostics")),
            *((t, False) for t in app._thermal_learners.values()),
            *((e, False) for e in app._efficiency_learners.values()),
            *((h, False) for h in getattr(app, "_habits_learners", {}).values()),
            *((c, False) for c in getattr(app, "_power_curve_learners", {}).values()),
            *((o, False) for o in getattr(app, "_on_power_learners", {}).values()),
        ]
        if device_id is not None:
            # Which learner belongs to the device is in its (cheap) summary.
            learners = [
                entry for entry in learners
                if _learned_device_id(await diag(entry, False)) == device_id
            ]
        out = [await diag(entry, not summary) for entry in learners]
        # Several hundred kB for all models: encode off the event loop.
        return NeutralJSONResponse(await asyncio.to_thread(jsonable_encoder, out))

    @api.post("/api/learned/{forecast_id}/refit")
    async def refit_learned(forecast_id: str) -> dict:
        """Refit one learned forecast, thermal or efficiency model now."""
        eff = next(
            (lr for lr in app._efficiency_learners.values() if lr.id == forecast_id), None
        )
        if eff is not None:
            est = await eff.refit()
            if est is None:
                raise HTTPException(409, f"No efficiency estimate: {eff.diagnostics_reason()}")
            if eff.in_use:
                asyncio.create_task(app._run_plan())
            return {"ok": True, "fitted_at": est.fitted_at}
        curve = next(
            (lr for lr in getattr(app, "_power_curve_learners", {}).values()
             if lr.id == forecast_id),
            None,
        )
        if curve is not None:
            curve.refit()
            if curve.in_use:
                asyncio.create_task(app._run_plan())
            return {"ok": True, "fitted_at": datetime.now(UTC).isoformat()}
        habits = next(
            (lr for lr in getattr(app, "_habits_learners", {}).values() if lr.id == forecast_id),
            None,
        )
        if habits is not None:
            model = await habits.refit()
            if model is None:
                raise HTTPException(409, f"No driving habits learned: {habits._last_error}")
            if habits.in_use:
                asyncio.create_task(app._run_plan())
            return {"ok": True, "fitted_at": model.fitted_at}
        on_power = next(
            (lr for lr in getattr(app, "_on_power_learners", {}).values()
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
                asyncio.create_task(app._run_plan())
            return {"ok": True, "fitted_at": est.fitted_at}
        learner = next(
            (lr for lr in app._thermal_learners.values() if lr.id == forecast_id), None
        )
        if learner is not None:
            thermal = await learner.refit()
            if thermal is None:
                raise HTTPException(
                    409, f"No thermal model fitted: {learner.diagnostics_reason()}"
                )
            asyncio.create_task(app._run_plan())
            return {"ok": True, "fitted_at": thermal.fitted_at}
        provider = next(
            (p for p in app._forecast_providers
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
        asyncio.create_task(app._run_plan())
        return {"ok": True, "fitted_at": model.fitted_at}

    @api.get("/api/history/import")
    async def get_history_imports() -> dict:
        """Status of each device's import of past data from Home Assistant."""
        return {"devices": [app._history_import_status(d)
                            for d in getattr(app, "_history_importers", {})]}

    @api.get("/api/history/import/{device_id}")
    async def get_history_import(device_id: str) -> dict:
        return app._history_import_status(device_id)

    @api.post("/api/history/import/{device_id}")
    async def run_history_import(device_id: str) -> dict:
        """Check and import now (again)."""
        importer = getattr(app, "_history_importers", {}).get(device_id)
        if importer is None:
            raise HTTPException(404, f"No history import configured for {device_id!r}")
        await app._run_history_imports([importer])
        return app._history_import_status(device_id)

    @api.delete("/api/history/import/{device_id}")
    async def delete_history_import(device_id: str) -> dict:
        """Remove the imported hours; the import runs again on the next check."""
        importer = getattr(app, "_history_importers", {}).get(device_id)
        if importer is None:
            raise HTTPException(404, f"No history import configured for {device_id!r}")
        removed = await importer.remove()
        return {**app._history_import_status(device_id), "removed_hours": removed}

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
        now = as_utc(end) if end is not None else datetime.now(UTC)
        begin = as_utc(start) if start is not None else now - timedelta(hours=max(hours, 0.0))
        fine_from = datetime.now(UTC) - HISTORY_5M_RETENTION
        if resolution == "auto":
            hourly = now - begin > timedelta(days=3) or begin < fine_from
        else:
            hourly = resolution == "1h"

        if device_ids.strip():
            ids = [d.strip() for d in device_ids.split(",") if d.strip()]
        else:
            # Default: storage + meter + PV devices
            ids = [sc.device_id for sc in app._storage_constraints]
            for device in app._registry.by_category(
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
            virtual = await app._virtual_history(did, begin, now, hourly=hourly)
            if virtual is not None:
                result[did] = virtual
                derived.append(did)
                continue
            rows = await app._storage.query_history(did, begin, now, hourly=hourly)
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
        for sc in app._storage_constraints:
            if device_ids.strip() and sc.device_id not in ids:
                continue
            ledger_hist[sc.device_id] = await app._storage.query_ledger_history(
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
            **await app._storage.history_bounds(),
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
        consumption forecast) and ``price`` (per kWh) with its
        ``price_source``: ``actual`` (paid), ``day_ahead`` or
        ``estimated``.  The price is of the device's own tariff when it
        is billed separately, else of the default tariff (``tariff``;
        ``tariff.variable``: the price changes with time)."""
        try:
            return await build_timeline(app, device_id, view, datetime.now(UTC))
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
            return await build_group_timeline(app, ids, view, datetime.now(UTC))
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
            return await build_house_timeline(app, view, datetime.now(UTC))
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
        end_ = min(as_utc(end), now) if end is not None else now
        if start is not None:
            start_ = as_utc(start)
        elif hours is not None:
            start_ = end_ - timedelta(hours=max(hours, 0.0))
        else:
            local = datetime.now(regional.site_zone())
            start_ = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        if end_ - start_ > timedelta(days=366):
            raise HTTPException(status_code=400, detail="window is limited to a year")
        return {
            "start": start_.isoformat(),
            "end": end_.isoformat(),
            "devices": await app._device_energy(start_, max(end_, start_)),
        }
