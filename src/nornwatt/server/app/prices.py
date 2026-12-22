"""Tariff schedules and forecasts on the planning grid, extended beyond the known prices.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import bisect
import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from ...core.device_model import DeviceCategory
from ...core.forecast import sum_forecasts
from ...core.models import ForecastPoint, ForecastQuantity, TariffPoint
from ...core.optimizer import SecondaryTariffLoad
from ...core.price_history import TariffPriceHistory, weekly_mean_estimates
from ...core.regional import site_zone
from ...core.tariff import direction_of, feed_in_schedule
from ...core.tariff_resolution import IMPORT, tariff_direction
from ...loader.forecast_config import effective_forecast_configs
from ...plugins import registry as plugin_registry
from ..plan_inputs import (
    _extend_tariff_schedule_with_daily_repeat,
    _extend_tariff_schedule_with_spot_forecast,
)

_log = logging.getLogger(__name__)


class PricesMixin:
    """Tariff schedules and forecasts on the planning grid, extended beyond the known prices."""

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
        plan = self._display_plan or self._control_loop.active_plan
        if plan is None or not plan.intents:
            return {"timestamps": [], "prices": [], "export_prices": [],
                    "pv_kw": [], "consumption_kw": [], "step_minutes": self._optimizer.step_minutes,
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
            "step_minutes":  self._optimizer.step_minutes,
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
                site_zone())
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
