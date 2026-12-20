"""HabitsLearner: learns a car's driving habits (``core/driving_habits``).

Every car is learned, so the Learning tab shows what was found before the
plan uses it.  The plan uses it once enough days are learned, unless the car
has ``use_learned_habits: false``::

    - id: banzert
      category: vehicle
      type: homeassistant_vehicle
      capabilities:
        soc_pct:       { entity: sensor.car_soc }
        odometer_km:   { entity: sensor.car_odometer }   # optional, cross-check
        plugged:       { entity: binary_sensor.car_plugged_in }
        location_home: { entity: device_tracker.car }
      params:
        capacity_kwh: 77
        use_learned_habits: true     # the default
        habits_learning:             # all optional
          history_days: 56
          min_days: 14
          lookahead_days: 7
          reserve_soc_pct: 20
          need_quantile: 80
          journey_kwh_per_100km: 20  # a journey's consumption until learned
          journey_departure: "08:00" # an all-day journey's departure

Days away or on a journey are left out, and the habits are learned per day
type as well (``core/day_types``): the server sets ``day_type_of``.  An
``exclude:`` list of older versions is turned into "away" entries of the
car once at startup (``exclude_days``) and then removed from the file.

Where the history comes from:

* **SoC per hour**: Home Assistant's long-term statistics of the car's SoC
  entity (kept for good), and for hours without them Nornwatt's own hourly
  history of the car.
* **Odometer**: the statistics of the ``odometer_km`` entity.
* **At home / plugged in**: Nornwatt's charging sessions of the car and Home
  Assistant's recorded states of the car's ``plugged`` and ``location_home``
  entities (the recorder keeps about 10 days).

The days found are kept in ``learned_models/habits_<id>.json``, so what was
seen once is not lost when the recorder's history ends.
"""

from __future__ import annotations

import asyncio
import json
import logging
import statistics
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ...core.device_model import Capability, DeviceCategory, DeviceSpec
from ...core.driving_habits import (
    EVENING_SOC_AT,
    DayRecord,
    DrivingHabits,
    HabitsFit,
    Interval,
    daily_use,
    fit_habits,
    intervals_from_states,
    merge_intervals,
    plug_in_probability,
    presence_days,
)
from ...core.journeys import recent_kwh_per_km
from .._homeassistant.bindings import _GONE, DEFAULT_ON

_log = logging.getLogger(__name__)

#: Home Assistant's recorder keeps states about this long (its default).
RECORDER_DAYS = 10
#: ``need_quantile`` values.
NEED_QUANTILES = (50, 80, 95)


def _parse_local(value: Any, tz: ZoneInfo) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).strip()).replace(tzinfo=tz)
    except ValueError:
        return None


def exclude_days(raw: Any, tz: ZoneInfo) -> list[date]:
    """Every local date an old ``exclude:`` list's periods touch (a period
    ``[from, to)``; a day counts when any part of it is inside)."""
    out: set[date] = set()
    for start, end in parse_exclude(raw, tz):
        day = start.date()
        last = (end - timedelta(microseconds=1)).date()
        while day <= last:
            out.add(day)
            day += timedelta(days=1)
    return sorted(out)


def parse_exclude(raw: Any, tz: ZoneInfo) -> list[Interval]:
    """``[{from, to}]`` in local time → intervals; bad entries are skipped."""
    out: list[Interval] = []
    for item in raw or []:
        if not isinstance(item, Mapping):
            continue
        start, end = _parse_local(item.get("from"), tz), _parse_local(item.get("to"), tz)
        if start is not None and end is not None and end > start:
            out.append((start, end))
    return out


class HabitsLearner:
    """Keeps the learned driving habits of one car up to date."""

    def __init__(
        self,
        vehicle_id: str,
        *,
        capacity_kwh: float,
        tz: str = "Europe/Berlin",
        label: str = "",
        ha_client: Any = None,
        storage: Any = None,
        soc_binding: Mapping[str, Any] | None = None,
        odometer_binding: Mapping[str, Any] | None = None,
        plugged_binding: Mapping[str, Any] | None = None,
        location_binding: Mapping[str, Any] | None = None,
        use_in_plan: bool = True,
        history_days: float = 56.0,
        min_days: int = 14,
        lookahead_days: int = 7,
        reserve_soc_pct: float = 20.0,
        need_quantile: int = 80,
        plug_in_threshold_pct: float = 70.0,
        refit_interval_h: float = 6.0,
        exclude: list[Interval] | None = None,
        model_path: Path | None = None,
    ) -> None:
        self.vehicle_id = vehicle_id
        self.capacity_kwh = capacity_kwh
        self.tz = ZoneInfo(tz)
        self.label = label or vehicle_id.replace("_", " ").title()
        self._ha = ha_client
        self._storage = storage
        self._soc = dict(soc_binding or {})
        self._odometer = dict(odometer_binding or {})
        self._plugged = dict(plugged_binding or {})
        self._location = dict(location_binding or {})
        self.use_in_plan = use_in_plan
        self._history = timedelta(days=history_days)
        self.lookahead_days = lookahead_days
        self.reserve_soc_pct = reserve_soc_pct
        self.need_quantile = need_quantile if need_quantile in NEED_QUANTILES else 80
        self.plug_in_threshold = plug_in_threshold_pct / 100.0
        self._refit_interval = timedelta(hours=refit_interval_h)
        self._fit = HabitsFit(min_days=min_days, exclude=exclude or [])
        self._model_path = model_path
        self._records: dict[date, DayRecord] = {}
        self._habits: DrivingHabits | None = None
        self._last_attempt: datetime | None = None
        self._last_error: str | None = None
        self._sources: dict[str, Any] = {}
        self._task: asyncio.Task | None = None
        #: The car's day type of a date (``core/day_types.DayTypeResolver.
        #: for_car``); None: no day types, the weekday model only.
        self.day_type_of: Callable[[date], Any] | None = None
        self._load()

    @property
    def id(self) -> str:
        return f"habits:{self.vehicle_id}"

    @property
    def habits(self) -> DrivingHabits | None:
        """The model, resolving day types through ``day_type_of``."""
        if self._habits is not None:
            self._habits.day_type_of = self.day_type_of
        return self._habits

    def invalidate(self) -> None:
        """Refit at the next chance (day types changed)."""
        self._last_attempt = None

    def _label_days(self) -> None:
        for day, rec in self._records.items():
            found = self.day_type_of(day) if self.day_type_of is not None else None
            rec.day_type = found.type if found is not None else None

    @property
    def confident(self) -> bool:
        return self._habits is not None and self._habits.confident

    @property
    def in_use(self) -> bool:
        """True when the plan uses the learned habits."""
        return self.use_in_plan and self.confident

    # -- fitting -----------------------------------------------------------

    def schedule_refit(self) -> None:
        """Start a background refit when due (at most one at a time)."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.maybe_refit())

    async def maybe_refit(self, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        if self._last_attempt is not None and now - self._last_attempt < self._refit_interval:
            return
        await self.refit(now)

    async def refit(self, now: datetime | None = None) -> DrivingHabits | None:
        """Read the history, update the day records and fit the model.
        Keeps the previous model when nothing could be read."""
        now = now or datetime.now(UTC)
        self._last_attempt = now
        start = now - self._history
        today = now.astimezone(self.tz).date()
        errors: list[str] = []
        soc = await self._soc_hourly(start, now, errors)
        odometer = await self._odometer_hourly(start, now, errors)
        home, plugged, observed_from, recorder_from = await self._presence(start, now, errors)

        found = daily_use(soc, self.capacity_kwh, self.tz, today, odometer)
        if observed_from is not None:
            for day, (dep, arr, evening) in presence_days(
                home, plugged, (observed_from, now), self.tz, today,
            ).items():
                rec = found.setdefault(day, DayRecord(day=day))
                rec.departure_min, rec.arrival_min, rec.plugged_evening = dep, arr, evening
                in_recorder = recorder_from is not None and \
                    recorder_from <= datetime.combine(day, datetime.min.time(), self.tz)
                rec.presence = "recorder" if in_recorder else "sessions"
        _evening_soc(found, soc, self.tz)
        # What was found now replaces the kept day; a kept day keeps what
        # the history no longer shows (presence beyond the recorder, a day
        # whose SoC is gone).
        first_kept = (now - self._history).astimezone(self.tz).date()
        merged: dict[date, DayRecord] = {}
        for day, rec in self._records.items():
            if day >= first_kept:
                merged[day] = rec
        for day, rec in found.items():
            old = merged.get(day)
            if old is not None:
                if rec.kwh is None and old.source == "soc":
                    rec.kwh, rec.source = old.kwh, old.source
                if rec.km is None:
                    rec.km = old.km
                if rec.evening_soc_pct is None:
                    rec.evening_soc_pct = old.evening_soc_pct
                # The car's own sensors know more than the sessions alone.
                if rec.plugged_evening is None or (
                        old.presence == "recorder" and rec.presence != "recorder"):
                    rec.departure_min, rec.arrival_min = old.departure_min, old.arrival_min
                    rec.plugged_evening, rec.presence = old.plugged_evening, old.presence
            merged[day] = rec
        self._records = dict(sorted(merged.items()))
        self._label_days()
        habits = fit_habits(self._records, self.tz, now, self._fit)
        if habits is not None:
            self._habits = habits
        self._last_error = "; ".join(errors) or (None if habits else "no complete day of SoC history yet")
        if habits is not None:
            _log.info(
                "%s: %d days learned (%d outliers), weekdays %s kWh (P80), %s",
                self.id, habits.days, habits.outliers,
                "/".join(f"{habits.weekdays[d].p80_kwh:.0f}" for d in range(1, 8)),
                "confident" if habits.confident else "not yet confident",
            )
        self._save()
        return self._habits

    async def _soc_hourly(self, start: datetime, end: datetime, errors: list[str]) -> dict[datetime, float]:
        """SoC per hour: Home Assistant's statistics, Nornwatt's history for the rest."""
        out: dict[datetime, float] = {}
        entity = self._soc.get("entity")
        if self._ha is not None and entity and not self._soc.get("attribute"):
            try:
                stats = await self._ha.get_statistics([entity], start, end, period="hour", types=("mean",))
                scale = float(self._soc.get("scale") or 1.0)
                for row in stats.get(entity, []):
                    if row.get("mean") is not None:
                        out[row["start"]] = float(row["mean"]) * scale
            except Exception as exc:  # noqa: BLE001
                errors.append(f"SoC statistics: {exc}")
        self._sources["soc_statistics_hours"] = len(out)
        own = 0
        if self._storage is not None and hasattr(self._storage, "query_history"):
            try:
                for r in await self._storage.query_history(self.vehicle_id, start, end, hourly=True):
                    if r.soc_pct is not None and r.timestamp not in out:
                        out[r.timestamp] = r.soc_pct
                        own += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(f"SoC history: {exc}")
        self._sources["soc_history_hours"] = own
        return out

    async def _odometer_hourly(self, start: datetime, end: datetime, errors: list[str]) -> dict[datetime, float]:
        entity = self._odometer.get("entity")
        if self._ha is None or not entity or self._odometer.get("attribute"):
            return {}
        try:
            stats = await self._ha.get_statistics(
                [entity], start, end, period="hour", types=("state", "mean"), units={"distance": "km"},
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"odometer statistics: {exc}")
            return {}
        scale = float(self._odometer.get("scale") or 1.0)
        out = {}
        for row in stats.get(entity, []):
            value = row.get("state") if row.get("state") is not None else row.get("mean")
            if value is not None:
                # The state of an hour is its value at the end of the hour.
                out[row["start"]] = float(value) * scale
        self._sources["odometer_hours"] = len(out)
        return out

    async def _presence(
        self, start: datetime, end: datetime, errors: list[str],
    ) -> tuple[list[Interval], list[Interval], datetime | None, datetime | None]:
        """``(home, plugged, observed since, recorder since)``: the car's own
        location and plug sensors from the recorder, and its charging sessions."""
        plugged: list[Interval] = []
        observed: list[datetime] = []
        if self._storage is not None and hasattr(self._storage, "query_vehicle_sessions"):
            try:
                rows = [r for r in await self._storage.query_vehicle_sessions(start, end)
                        if r.get("vehicle_id") == self.vehicle_id]
                for row in rows:
                    s = datetime.fromisoformat(row["started_at"])
                    e = datetime.fromisoformat(row["ended_at"]) if row.get("ended_at") else end
                    plugged.append((s, e))
                if rows:
                    # Sessions are recorded from the car's first one on.
                    observed.append(max(start, min(s for s, _ in plugged)))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"sessions: {exc}")
        home: list[Interval] = []
        recorder_from: datetime | None = None
        ha_ids = [b["entity"] for b in (self._plugged, self._location) if b.get("entity")]
        if self._ha is not None and ha_ids:
            since = max(start, end - timedelta(days=RECORDER_DAYS + 1))
            try:
                hist = await self._ha.get_history(ha_ids, since, end)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"recorder history: {exc}")
                hist = {}
            for binding, target in ((self._plugged, plugged), (self._location, home)):
                rows = hist.get(binding.get("entity") or "", [])
                if rows:
                    target += intervals_from_states([(ts, _on(binding, raw)) for ts, raw in rows], end)
                    observed.append(rows[0][0])
                    recorder_from = max(recorder_from or rows[0][0], rows[0][0])
        self._sources["sessions"] = len(plugged)
        self._sources["home_from"] = "location" if self._location.get("entity") else "plugged"
        if not self._location.get("entity"):
            home = plugged
        return (merge_intervals(home), merge_intervals(plugged),
                min(observed) if observed else None, recorder_from)

    # -- planning ----------------------------------------------------------

    def recent_kwh_per_km(self, today: date) -> tuple[float, int] | None:
        """Energy per km of the car's recent days with an odometer, and how
        many days (``core/journeys.recent_kwh_per_km``); None without enough."""
        return recent_kwh_per_km(self._records.values(), today)

    def settings(self) -> dict[str, Any]:
        return {
            "lookahead_days": self.lookahead_days,
            "reserve_soc_pct": self.reserve_soc_pct,
            "need_quantile": self.need_quantile,
            "plug_in_threshold_pct": round(self.plug_in_threshold * 100.0),
        }

    # -- diagnostics -------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        h = self._habits
        return {
            "use_in_plan": self.use_in_plan,
            "in_use": self.in_use,
            "confident": self.confident,
            "days": h.days if h else 0,
            "weekdays": {str(k): {"p80_kwh": v.p80_kwh, "departure": v.departure}
                         for k, v in h.weekdays.items()} if h else None,
        }

    async def diagnostics(self, *, detail: bool = True) -> dict[str, Any]:
        """Learning-tab payload; without the days with ``detail=False``."""
        if self._last_attempt is None:
            await self.refit()
        h = self._habits
        if self.in_use:
            status = "learned"
        elif h is None:
            status = "no_model"
        elif not h.confident:
            status = "collecting"
        else:
            status = "observing"
        out = {
            "id": self.id,
            "kind": "habits",
            "device_id": self.vehicle_id,
            "label": self.label,
            "status": status,
            "use_in_plan": self.use_in_plan,
            "last_error": self._last_error,
            "fitted_at": h.fitted_at if h else None,
            "capacity_kwh": self.capacity_kwh,
            "history_days": self._history.total_seconds() / 86400.0,
            "min_days": self._fit.min_days,
            "settings": self.settings(),
            "sources": dict(self._sources),
            "model": h.to_dict() if h else None,
            # Chance of a plug-in on a workday evening by the SoC it comes home with.
            "plug_examples": [
                {"soc_pct": soc, "probability": round(statistics.fmean(
                    plug_in_probability(h, wd, soc) for wd in range(1, 6)), 2)}
                for soc in (20, 40, 60, 80)
            ] if h else [],
        }
        if not detail:
            return out
        return {**out, "days": [r.to_dict() for r in self._records.values()]}

    # -- persistence -------------------------------------------------------

    def _load(self) -> None:
        if self._model_path is None or not self._model_path.exists():
            return
        try:
            data = json.loads(self._model_path.read_text())
            self._records = {
                r.day: r for r in (DayRecord.from_dict(d) for d in data.get("days", []))
            }
            if data.get("model"):
                self._habits = DrivingHabits.from_dict(data["model"])
        except Exception as exc:  # noqa: BLE001
            _log.warning("%s: could not read %s: %s", self.id, self._model_path, exc)

    def _save(self) -> None:
        if self._model_path is None:
            return
        data = {
            "days": [r.to_dict() for r in self._records.values()],
            "model": self._habits.to_dict() if self._habits else None,
        }
        try:
            self._model_path.parent.mkdir(parents=True, exist_ok=True)
            self._model_path.write_text(json.dumps(data))
        except OSError as exc:
            _log.warning("%s: could not save %s: %s", self.id, self._model_path, exc)


def _evening_soc(records: Mapping[date, DayRecord], soc: Mapping[datetime, float], tz: ZoneInfo) -> None:
    """Each day's SoC when the car came home (the hour it arrived in), else
    at ``EVENING_SOC_AT``, from the hourly SoC."""
    by_local = {ts.astimezone(tz).replace(minute=0, second=0, microsecond=0): v for ts, v in soc.items()}
    for day, rec in records.items():
        minute = rec.arrival_min if rec.arrival_min is not None else \
            EVENING_SOC_AT.hour * 60 + EVENING_SOC_AT.minute
        hour = datetime.combine(day, time(minute // 60), tz)
        value = by_local.get(hour)
        if value is not None:
            rec.evening_soc_pct = round(value, 1)


def _on(binding: Mapping[str, Any], raw: str) -> bool | None:
    """A recorded state as true/false (None: unavailable), as the binding reads it."""
    text = str(raw).strip().lower()
    if text in _GONE:
        return None
    on = binding.get("on")
    on_states = {str(v).strip().lower() for v in on} if on else DEFAULT_ON
    return text in on_states


def _binding(spec: DeviceSpec, cap: Capability) -> dict[str, Any]:
    raw = spec.capabilities.get(cap) or {}
    return dict(raw) if isinstance(raw, Mapping) else {}


def build_habits_learners(
    devices: Mapping[str, DeviceSpec],
    ha_client: Any,
    storage: Any,
    data_dir: Path | None,
) -> dict[str, HabitsLearner]:
    """One learner per car (``category: vehicle``)."""
    out: dict[str, HabitsLearner] = {}
    for spec in devices.values():
        if spec.category is not DeviceCategory.VEHICLE:
            continue
        params = spec.params or {}
        capacity = params.get("capacity_kwh")
        if not capacity:
            continue
        opts = params.get("habits_learning") or {}
        tz = str(params.get("timezone") or "Europe/Berlin")
        out[spec.id] = HabitsLearner(
            spec.id,
            capacity_kwh=float(capacity),
            tz=tz,
            label=spec.label or "",
            ha_client=ha_client,
            storage=storage,
            soc_binding=_binding(spec, Capability.SOC_PCT),
            odometer_binding=_binding(spec, Capability.ODOMETER_KM),
            plugged_binding=_binding(spec, Capability.PLUGGED),
            location_binding=_binding(spec, Capability.LOCATION_HOME),
            use_in_plan=bool(params.get("use_learned_habits", True)),
            history_days=float(opts.get("history_days", 56)),
            min_days=int(opts.get("min_days", 14)),
            lookahead_days=int(opts.get("lookahead_days", 7)),
            reserve_soc_pct=float(opts.get("reserve_soc_pct", 20)),
            need_quantile=int(opts.get("need_quantile", 80)),
            plug_in_threshold_pct=float(opts.get("plug_in_threshold_pct", 70)),
            refit_interval_h=float(opts.get("refit_interval_h", 6)),
            model_path=(data_dir / "learned_models" / f"habits_{spec.id}.json") if data_dir else None,
        )
    return out
