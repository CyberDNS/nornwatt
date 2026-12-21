"""Charge plans of the cars: weekly plans, day overrides, journeys, day types, force charge.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from datetime import time as dtime
from typing import Any

from ...assets.ev import (
    EvChargingAsset,
    EvDayOverride,
    EvWeeklyTarget,
    default_weekly_target,
)
from ...assets.loader import CarDays, asset_zoneinfo, effective_day_target
from ...config.store import ConfigDocument, DeviceConfigStore, revision_of
from ...core.config import AppConfig
from ...core.device_model import parse_time_of_day
from ...core.ev.day_types import (
    AWAY,
    CalendarMatch,
    DayTypeTarget,
    car_owner,
    day_type_targets,
)
from ...core.ev.journeys import DAYS_AHEAD as JOURNEY_DAYS_AHEAD
from ...core.ev.journeys import (
    DEFAULT_DEPARTURE,
    DEFAULT_KWH_PER_100KM,
    LOOK_BACK_DAYS,
    Consumption,
    JourneyEntry,
    away_dates,
    away_periods,
    find_journeys,
    plan_journey,
)
from ...core.ev.journeys import consumption as journey_consumption
from ..calendars import matches_changed

_log = logging.getLogger(__name__)


class EvPlansMixin:
    """Charge plans of the cars: weekly plans, day overrides, journeys, day types, force charge."""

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

    # -- day types (core/ev/day_types) -------------------------------------

    def _car_days(self, asset_id: str, now: datetime | None = None) -> CarDays | None:
        """The car's day types and their target templates, its journeys and
        the periods it is away (``core/ev/journeys``); None when nothing types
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

        from ...plugins.learned.habits import exclude_days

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
