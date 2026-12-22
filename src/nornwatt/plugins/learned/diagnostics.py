"""What the Learning pages show of a learned consumption forecast: the model,
its training days, the forecast, the on/off cycle and the day classes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from ...core.ev.day_types import HOUSEHOLD_CLASS_LABELS
from ...core.learning.learned_model import (
    MIN_CLASS_DAYS,
    MIN_GAIN_KWH,
    MIN_GAIN_SHARE,
    REGULAR,
    DaySample,
    LearnedModel,
)
from ...core.regional import site_zone


class DiagnosticsMixin:
    """The diagnostics side of ``LearnedConsumptionForecast`` (its attributes
    and the methods used here are set there)."""

    async def diagnostics(
        self, horizon: timedelta = timedelta(hours=48), *, detail: bool = True
    ) -> dict[str, Any]:
        """Everything needed to inspect the model: parameters, the training
        days with their status, and the current forecast.

        Fetches the history on demand when no snapshot is in memory (e.g. the
        model was loaded from disk after a restart). With ``detail=False``
        only the status and model parameters, without the training days and
        the forecast (the Learning overview).
        """
        await self._ensure_model()
        model = self._model
        summary = {
            "id": self._id,
            "history_entity": self._history_entity,
            # Learned from Nornwatt's own history of the device, not from a sensor.
            "own_history": self._history_source is not None,
            "subtract": list(self._subtract),
            "temperature_entity": self._temperature_entity,
            "weather_entity": self._weather_entity,
            "status": "fitted" if model else (
                "fallback" if self._fallback else
                "provisional" if self._history_source is not None else "no_model"),
            "refitting": self._schedule.running,
            "refit_interval_h": self._schedule.interval.total_seconds() / 3600.0,
            "last_error": self._last_error,
            "model": _model_dict(model) if model else None,
            "cycle": self._cycle_view(model),
            "day_types": self._day_types_view(model),
        }
        if not detail:
            return summary
        if self._snapshot is None:
            try:
                self._snapshot = await self._fetch_history()
            except Exception as exc:  # noqa: BLE001
                self._last_error = str(exc)
        usable, excluded_days = self._snapshot or ([], [])

        outliers = set(model.outlier_days) if model else set()
        needs_temp = model is not None and model.mode == "temperature"

        def row(d: DaySample, status: str) -> dict[str, Any]:
            day_class = self._day_class(d.day)
            out = {
                "date": d.day.isoformat(),
                "kwh": round(d.kwh, 2),
                "temp": round(d.temp, 1) if d.temp is not None else None,
                "model_kwh": round(model.base_kwh(d.day, d.temp, day_class), 2)
                if model and not (needs_temp and d.temp is None) else None,
                "status": status,
            }
            if day_class is not None:
                out["day_class"] = day_class
            return out

        days = [
            row(
                d,
                "outlier" if d.day.isoformat() in outliers
                else "no_temp" if needs_temp and d.temp is None
                else "used",
            )
            for d in usable
        ] + [row(d, "excluded") for d in excluded_days]
        days.sort(key=lambda r: r["date"])

        forecast: dict[str, Any] = {"points": [], "days": []}
        if model is not None:
            points, temps = await self._predict(model, horizon)
            forecast["points"] = [
                {"t": p.timestamp.isoformat(), "kw": round(p.value, 3)} for p in points
            ]
            for day in sorted({p.timestamp.astimezone(site_zone()).date() for p in points}):
                temp = temps.get(day)
                day_class = self._day_class(day)
                entry = {
                    "date": day.isoformat(),
                    "temp": round(temp, 1) if temp is not None else None,
                    "kwh": round(model.daily_kwh(day, temp, day_class), 1),
                }
                if day_class is not None:
                    # The class the forecast was made for: a class the model
                    # does not use is forecast as a regular day.
                    entry["day_class"] = day_class if model.uses_class(day_class) else REGULAR
                    entry["day_class_label"] = HOUSEHOLD_CLASS_LABELS[entry["day_class"]]
                    entry["household_class"] = day_class
                forecast["days"].append(entry)

        # last_error may have changed while fetching the history.
        return {**summary, "last_error": self._last_error, "days": days, "forecast": forecast}

    def _day_types_view(self, model: LearnedModel | None) -> dict[str, Any]:
        """Whether the model uses the household's day classes, and if not,
        why (``core/learning/learned_model._evaluate_classes``)."""
        view: dict[str, Any] = {"labels": dict(HOUSEHOLD_CLASS_LABELS), "min_days": MIN_CLASS_DAYS,
                                "min_gain_share": MIN_GAIN_SHARE, "min_gain_kwh": MIN_GAIN_KWH}
        if self.day_class_of is None:
            return {**view, "configured": False, "evaluated": False, "used": []}
        if model is None or model.day_classes is None:
            return {**view, "configured": True, "evaluated": False, "used": []}
        offsets = model.class_offset_kwh
        return {**view, "configured": True, "evaluated": True, **model.day_classes,
                "used": sorted(offsets),
                "offset_kwh": {k: round(v, 2) for k, v in offsets.items()}}

    def _cycle_view(self, model: LearnedModel | None) -> dict[str, Any]:
        """The learned on/off cycle and whether the short-term forecast uses
        it now (and if not, why)."""
        cycle = self._cycle
        view: dict[str, Any] = {"enabled": self._cycle_correction}
        if cycle is not None and model is not None:
            today = self._clock().astimezone(site_zone()).date()
            view["model"] = cycle.summary(model.daily_kwh(today, None, self._day_class(today)))
        else:
            view["model"] = None
        current = self._short_term
        if current is None:
            current = ({"used": False, "reason": "turned off in the settings"}
                       if not self._cycle_correction else
                       {"used": False, "reason": self._cycle_why or "no on/off cycle learned"}
                       if cycle is None else
                       {"used": False, "reason": "not planned with yet"})
        view.update({k: v for k, v in current.items() if k != "slots"})
        return view

    def cycle_now(self) -> dict[str, Any] | None:
        """What the on/off cycle correction of the last forecast expects
        (state, when it likely ends, the corrected slots with their
        probabilities), ``None`` when the forecast does not use it."""
        current = self._short_term
        if not current or not current.get("used"):
            return None
        return {k: current.get(k) for k in
                ("on", "since", "minutes", "until", "end", "next_start", "run_min", "slots")}


def _model_dict(model: LearnedModel) -> dict[str, Any]:
    """The model's parameters for the diagnostics view: the cycle has a view
    of its own, without its record of every run and pause."""
    out = model.to_dict()
    out.pop("cycle", None)
    return out
