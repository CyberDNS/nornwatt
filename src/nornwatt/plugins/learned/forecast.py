"""LearnedConsumptionForecast — consumption forecast learned from HA statistics."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from ...core.learning.cycle_model import CycleModel, fit_cycles, recent_rows, short_term
from ...core.learning.learned_model import DaySample, LearnedModel, fit
from ...core.models import ForecastPoint, ForecastQuantity
from ...core.regional import site_zone
from .diagnostics import DiagnosticsMixin
from .exclude import ExcludeRange, ExcludeRule, parse_exclude, parse_exclude_when
from .history import (
    HistoryMixin,
    HistorySource,
    RecentSource,
    hourly_watts,
    residual_watts,
)
from .refit import FittedModelRefit, RefitSchedule
from .store import ModelStore

__all__ = [
    "ExcludeRange",
    "ExcludeRule",
    "HistorySource",
    "LearnedConsumptionForecast",
    "RecentSource",
    "hourly_watts",
    "parse_exclude",
    "parse_exclude_when",
    "residual_watts",
]

_log = logging.getLogger(__name__)

# After a failed refit, wait this long before trying again.
_RETRY_AFTER = timedelta(minutes=10)
# Temperature inputs (weather forecast + today's observations) are cached
# this long; the plan is re-solved far more often than they change.
_TEMP_CACHE_TTL = timedelta(minutes=30)
# A local day needs this many hourly temperatures (observed + forecast)
# before its mean is trusted.
_MIN_TEMP_HOURS = 18
# The on/off cycle is learned from this much 5-minute history (what storage
# keeps) …
_CYCLE_HISTORY = timedelta(days=15)
# … and the current state read from this much: a run or pause longer than it
# counts as this long.
_CYCLE_STATE_WINDOW = timedelta(hours=8)


class LearnedConsumptionForecast(FittedModelRefit, HistoryMixin, DiagnosticsMixin):
    """Consumption forecast fitted on Home Assistant long-term statistics.

    The model (see ``core.learning.learned_model``) is refitted periodically from the
    hourly statistics of ``history_entity``.  When ``temperature_entity`` is
    set, daily energy is regressed on outdoor temperature and the forecast
    uses ``weather_entity`` for the temperatures ahead.

    The first call fits synchronously (or loads the persisted model); later
    refits run in the background so planning never waits on Home Assistant.
    Until a model exists the optional *fallback* provider answers instead.

    Parameters
    ----------
    forecast_id:
        Used in log messages.
    ha_client:
        Object with ``get_statistics`` and ``get_weather_forecast``
        (``HAClient`` or a test fake).
    history_entity:
        Power sensor whose hourly statistics are the training target.
        ``None`` with a *history_source*.
    history_source:
        Where the hourly training target comes from instead: Nornwatt's own
        history of a device (measured and imported hours).  Until enough
        days are there and without a *fallback*, the forecast is the mean of
        what the source has so far, per hour of the day.
    history_unit:
        ``None`` (default): Home Assistant converts the statistics to watts,
        whatever unit the sensor has, and energy meters (kWh/Wh) are read
        as their hourly change.  ``"W"`` or ``"kW"`` reads the hourly mean
        as is, scaled from that unit (for sensors without a unit).
    subtract:
        Further power sensors or energy meters whose hourly values are
        subtracted from ``history_entity`` before fitting.  With them the
        model learns a *residual*, e.g. the household meter minus every
        consumer that has its own forecast, so nothing is counted twice.
    temperature_entity:
        Outdoor temperature sensor (°C) with long-term statistics.  Optional.
    weather_entity:
        ``weather.*`` entity providing an hourly temperature forecast.
        Optional; without it the most recent observed temperature is assumed
        to persist.
    history_days:
        How far back to train.
    refit_interval_h:
        How often to refit.
    exclude / exclude_when:
        Training exclusions, see ``ExcludeRange`` / ``ExcludeRule``.
    fallback:
        ``ForecastProvider`` used while no model is available.
    model_path:
        JSON file the fitted model is persisted to (optional).
    recent_source:
        The device's own 5-minute power history.  With it a device that
        switches between running and pausing learns its cycle
        (``core.learning.cycle_model``), and the first hours of the forecast follow
        its current state.
    cycle_correction:
        ``False`` keeps the forecast from the daily model alone.
    clock:
        Returns the current UTC time; injectable for tests.
    """

    def __init__(
        self,
        forecast_id: str,
        ha_client: Any,
        history_entity: str | None = None,
        *,
        history_source: HistorySource | None = None,
        history_unit: str | None = None,
        subtract: list[str] | None = None,
        temperature_entity: str | None = None,
        weather_entity: str | None = None,
        history_days: int = 730,
        refit_interval_h: float = 6.0,
        min_days: int = 14,
        exclude: list[ExcludeRange] | None = None,
        exclude_when: list[ExcludeRule] | None = None,
        fallback: Any = None,
        model_path: Path | None = None,
        recent_source: RecentSource | None = None,
        cycle_correction: bool = True,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if history_unit not in (None, "W", "kW"):
            raise ValueError(f"history_unit must be 'W' or 'kW', got {history_unit!r}")
        if (history_entity is None) == (history_source is None):
            raise ValueError("a learned forecast needs history_entity or history_source, not both")
        self._id = forecast_id
        self._ha = ha_client
        self._history_entity = history_entity
        self._history_source = history_source
        self._subtract = [e for e in dict.fromkeys(subtract or []) if e != history_entity]
        # None → let HA convert to W / Wh; else scale the raw mean ourselves.
        self._to_w = None if history_unit is None else (1000.0 if history_unit == "kW" else 1.0)
        self._temperature_entity = temperature_entity
        self._weather_entity = weather_entity
        self._history = timedelta(days=history_days)
        self._schedule = RefitSchedule(timedelta(hours=refit_interval_h), retry_after=_RETRY_AFTER)
        self._min_days = min_days
        self._exclude = list(exclude or [])
        self._exclude_when = list(exclude_when or [])
        self._fallback = fallback
        self._store = ModelStore(
            model_path, forecast_id, log=_log, indent=2,
            load_error="could not load persisted model", save_error="could not persist model",
        )
        self._clock = clock or (lambda: datetime.now(UTC))
        self._recent_source = recent_source
        self._cycle_correction = cycle_correction

        self._model: LearnedModel | None = None
        # Parsed ``model.cycle``; why there is none (diagnostics); what the
        # latest forecast did with it.
        self._cycle: CycleModel | None = None
        self._cycle_why: str | None = None
        self._short_term: dict[str, Any] | None = None
        self._loaded = False
        self._temp_cache: tuple[datetime, dict[date, float]] | None = None
        # (usable days, excluded days) of the latest history fetch — kept for
        # the diagnostics view.
        self._snapshot: tuple[list[DaySample], list[DaySample]] | None = None
        self._last_error: str | None = None
        #: The household's day class of a date (``core/ev/day_types.
        #: DayTypeResolver.household_class``), set by the server; None when
        #: nothing types a day: the model is fitted and forecasts as before.
        self.day_class_of: Callable[[date], str] | None = None
        self._refit_due = False

    # ------------------------------------------------------------------ API

    @property
    def quantity(self) -> ForecastQuantity:
        return ForecastQuantity.CONSUMPTION

    @property
    def forecast_id(self) -> str:
        return self._id

    @property
    def history_entity(self) -> str | None:
        return self._history_entity

    @property
    def subtract(self) -> list[str]:
        return list(self._subtract)

    @property
    def model(self) -> LearnedModel | None:
        """The current fitted model, if any (diagnostics / tests)."""
        return self._model

    def invalidate(self) -> None:
        """Refit at the next chance (the day types changed)."""
        self._refit_due = True
        self._schedule.succeeded()   # no pause after a failure

    def _day_class(self, day: date) -> str | None:
        """The household's day class of *day*, None without day types."""
        if self.day_class_of is None:
            return None
        try:
            return self.day_class_of(day)
        except Exception as exc:  # noqa: BLE001 — forecasting must never break planning
            _log.warning("%s: no day class for %s: %s", self._id, day, exc)
            return None

    async def get_forecast(self, horizon: timedelta) -> list[ForecastPoint]:
        """Return hourly ForecastPoints (kW) from now to now + horizon."""
        await self._ensure_model()
        model = self._model
        if model is None:
            if self._fallback is not None:
                return await self._fallback.get_forecast(horizon)
            if self._history_source is not None:
                return await self._provisional(horizon)
            return []

        points, _ = await self._predict(model, horizon)
        return points

    async def _predict(
        self, model: LearnedModel, horizon: timedelta
    ) -> tuple[list[ForecastPoint], dict[date, float]]:
        """Hourly points plus the daily temperatures they were based on."""
        now = self._clock().replace(minute=0, second=0, microsecond=0)
        # +1 for a lookahead point so the optimizer can interpolate the last step
        n_hours = max(1, int(horizon.total_seconds() / 3600)) + 1
        stamps = [now + timedelta(hours=h) for h in range(n_hours)]
        temps = await self._daily_temps(model, {ts.astimezone(site_zone()).date() for ts in stamps})
        classes = {d: self._day_class(d) for d in {ts.astimezone(site_zone()).date() for ts in stamps}}
        points = []
        for ts in stamps:
            local = ts.astimezone(site_zone())
            day = local.date()
            points.append(
                ForecastPoint(timestamp=ts, value=model.power_kw(local, temps.get(day), classes[day]))
            )
        return await self._with_short_term(model, points, temps), temps

    async def _with_short_term(
        self, model: LearnedModel, points: list[ForecastPoint], temps: dict[date, float]
    ) -> list[ForecastPoint]:
        """*points* with the first hours following the device's on/off state
        (15-minute points), when its cycle is learned; else unchanged."""
        cycle = self._cycle
        if not self._cycle_correction:
            self._short_term = {"used": False, "reason": "turned off in the settings"}
            return points
        if cycle is None or self._recent_source is None or not points:
            self._short_term = {"used": False,
                                "reason": self._cycle_why or "no on/off cycle learned"}
            return points
        now = self._clock()
        try:
            rows = recent_rows(await self._recent_source(now - _CYCLE_STATE_WINDOW, now), now)
        except Exception as exc:  # noqa: BLE001 — forecasting must never break planning
            _log.debug("%s: no recent power for the short-term forecast: %s", self._id, exc)
            rows = []
        today = now.astimezone(site_zone()).date()
        kwh = model.daily_kwh(today, temps.get(today), self._day_class(today))

        def base_kw(ts: datetime) -> float:
            local = ts.astimezone(site_zone())
            day = local.date()
            return model.power_kw(local, temps.get(day), self._day_class(day))

        result = short_term(cycle, rows, now, kwh, base_kw)
        if isinstance(result, str):
            self._short_term = {"used": False, "reason": result}
            return points
        slots, state = result
        slots = [(ts, kw) for ts, kw in slots if ts <= points[-1].timestamp]
        if not slots:
            self._short_term = {"used": False, "reason": "the forecast is too short"}
            return points
        first, last = slots[0][0], slots[-1][0]
        until = last + timedelta(minutes=15)

        def within(ts: str | None) -> str | None:
            # A time past the forecast's end is not known, not clamped.
            return ts if ts is not None and datetime.fromisoformat(ts) < until else None

        state = {**state, "end": {k: within(v) for k, v in state["end"].items()},
                 "next_start": within(state["next_start"]),
                 "slots": [s for s in state["slots"] if datetime.fromisoformat(s["t"]) < until]}
        self._short_term = {"used": True, "at": now.isoformat(), **state, "until": until.isoformat()}
        return (
            [p for p in points if p.timestamp < first]
            + [ForecastPoint(timestamp=ts, value=max(0.0, kw)) for ts, kw in slots]
            + [p for p in points if p.timestamp > last]
        )

    async def refit(self) -> LearnedModel | None:
        """Fetch history, fit, and (on success) replace and persist the model.

        Raises on backend errors; returns ``None`` when there is not enough
        usable history.  The previous model is then kept, unless it was
        fitted on more days than the device's own history has now: those were
        days that do not count any more (hours at 0 W before its first
        reading), and the model is dropped for what was measured so far.
        """
        days, excluded_days = await self._fetch_history()
        self._snapshot = (days, excluded_days)
        if self.day_class_of is None:
            model = fit(days, min_days=self._min_days)
        else:
            # Past days are labelled now, not stored with the model: a day
            # type entered later for a past date counts at the next refit.
            labels = {d.day: c for d in days if (c := self._day_class(d.day)) is not None}
            # Trying the day classes refits the model several times.
            model = await asyncio.to_thread(fit, days, min_days=self._min_days, day_classes=labels)
        if model is None:
            previous = self._model
            if self._history_source is not None and previous is not None and previous.n_days > len(days):
                _log.warning(
                    "%s: only %d usable days of history (need %d); the model fitted on %d days "
                    "is dropped, they included days that do not count",
                    self._id, len(days), self._min_days, previous.n_days,
                )
                self._model = None
                self._cycle = None
                self._temp_cache = None
                self._store.delete()
                return None
            _log.warning(
                "%s: only %d usable days of history (need %d) — model not updated",
                self._id, len(days), self._min_days,
            )
            return None
        model.fitted_at = self._clock().isoformat()
        model.cycle = await self._fit_cycle(days)
        self._model = model
        self._cycle = _parse_cycle(model)
        self._temp_cache = None
        self._save(model)
        if model.mode == "temperature":
            _log.info(
                "%s: fitted on %d days (%d outliers dropped) — %.1f kWh/day + %.2f kWh/K "
                "%s %.1f °C, R²=%.2f, MAE=%.1f kWh/day, carry-forward=%.2f",
                self._id, model.n_days, model.n_outliers, model.floor_kwh,
                model.slope_kwh_per_k, "below" if model.direction == "heating" else "above",
                model.base_temp, model.r2, model.mae_kwh, model.rho,
            )
        else:
            _log.info(
                "%s: fitted on %d days — level %s kWh/day, MAE=%.1f kWh/day, carry-forward=%.2f",
                self._id, model.n_days,
                {k: round(v, 1) for k, v in model.level_kwh.items()},
                model.mae_kwh, model.rho,
            )
        if model.class_offset_kwh:
            _log.info("%s: day classes used: %s kWh/day", self._id,
                      {k: round(v, 2) for k, v in model.class_offset_kwh.items()})
        return model

    async def _fit_cycle(self, days: list[DaySample]) -> dict[str, Any] | None:
        """The on/off cycle learned from the device's 5-minute history, with
        the record of the previous model's runs and pauses."""
        previous = self._cycle
        if self._recent_source is None:
            self._cycle_why = "no 5-minute history of the device"
            return None
        now = self._clock()
        try:
            rows = await self._recent_source(now - _CYCLE_HISTORY, now)
            cycle, self._cycle_why = fit_cycles(
                rows, {d.day: d.kwh for d in days}, previous=previous, now=now,
            )
        except Exception as exc:  # noqa: BLE001 — keep the previous cycle
            _log.warning("%s: could not learn the on/off cycle: %s", self._id, exc)
            cycle = previous
        if cycle is not None and cycle is not previous:
            _log.info(
                "%s: on/off cycle from %d runs: %.2f kW while on, run %.0f min, pause %.0f min, "
                "fade %d min", self._id, cycle.n_runs, cycle.on_w / 1000.0,
                cycle.typical_min(True, None), cycle.typical_min(False, None), cycle.fade_min,
            )
        return cycle.to_dict() if cycle is not None else None

    # ------------------------------------------------------------ internals

    _refit_log = _log

    @property
    def _model_path(self) -> Path | None:
        return self._store.path

    def _model_loaded(self) -> None:
        self._cycle = _parse_cycle(self._model)

    def _load(self) -> LearnedModel | None:
        model = self._store.load(LearnedModel.from_dict)
        if model is not None:
            _log.info("%s: loaded persisted model fitted at %s", self._id, model.fitted_at)
        return model

    def _save(self, model: LearnedModel) -> None:
        self._store.save(model.to_dict())

    async def _daily_temps(self, model: LearnedModel, days: set[date]) -> dict[date, float]:
        """Expected daily mean temperature for each local day in *days*."""
        if model.mode != "temperature" or not self._temperature_entity:
            return {}
        now = self._clock()
        if self._temp_cache is not None and now - self._temp_cache[0] < _TEMP_CACHE_TTL:
            cached = self._temp_cache[1]
            if days <= cached.keys():
                return cached

        by_hour: dict[datetime, float] = {}
        if self._weather_entity:
            try:
                for ts, value in await self._ha.get_weather_forecast(self._weather_entity):
                    by_hour[ts.replace(minute=0, second=0, microsecond=0)] = value
            except Exception as exc:  # noqa: BLE001
                _log.warning("%s: weather forecast unavailable: %s", self._id, exc)
        # Hours of today that already happened come from the sensor itself and
        # take precedence over the forecast.
        midnight = now.astimezone(site_zone()).replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            stats = await self._ha.get_statistics(
                [self._temperature_entity], start=midnight, period="hour", types=("mean",)
            )
            for row in stats.get(self._temperature_entity, []):
                if row.get("mean") is not None:
                    by_hour[row["start"]] = row["mean"]
        except Exception as exc:  # noqa: BLE001
            _log.warning("%s: observed temperature unavailable: %s", self._id, exc)

        per_day: dict[date, list[float]] = {}
        for ts, value in by_hour.items():
            per_day.setdefault(ts.astimezone(site_zone()).date(), []).append(value)

        result: dict[date, float] = {}
        # Days the forecast does not cover inherit the latest known day,
        # starting from the most recent observed temperature.
        last = model.recent_temp
        for day in sorted(days):
            values = per_day.get(day, [])
            if len(values) >= _MIN_TEMP_HOURS:
                last = sum(values) / len(values)
            if last is not None:
                result[day] = last
        self._temp_cache = (now, result)
        return result

def _parse_cycle(model: LearnedModel | None) -> CycleModel | None:
    if model is None or not model.cycle:
        return None
    try:
        return CycleModel.from_dict(model.cycle)
    except Exception as exc:  # noqa: BLE001 — a cycle of an older format is learned again
        _log.warning("could not load the learned on/off cycle: %s", exc)
        return None


