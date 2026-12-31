"""Savings as the API shows them: timeline, levels, days, planned saving.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ...core.models import EnergyPlan
from ...core.regional import site_zone
from ...core.savings import (
    BASELINE_VERSION,
    KINDS,
    EvLive,
    LiveSample,
    SavingsTracker,
    measurement,
    open_by_group,
    open_by_kind,
    planned_saving,
    saved_days,
    saved_series,
    window_start,
)
from ...core.savings.profiles import BUILTIN, applicable_builtins, level_figures
from ..savings_figures import _fold_wear, _per_hour


class SavingsViewsMixin:
    """Savings as the API shows them: timeline, levels, days, planned saving."""

    async def _savings_timeline(
        self, days: int, groups: set[str] | None = None, pid: int | None = None,
    ) -> dict[str, Any]:
        """The savings timeline of the last *days* local days, of *groups*
        (savings group ids; None: all)::

            {"start", "now", "days", "step_minutes",       # per slot, per hour beyond 7 days
             "groups": [...],                               # as in /api/savings, those shown
             "t": [ISO end of each step], "saved": [€], "price": [€/kWh],
             "plan": {"t", "price"},                        # the active plan's prices ahead
             "lanes": [{"kind": "batteries" | "car" | "device", "open": [money],
                        "series": [{"id", "label", "unit", "open": [...], "kwh": [...],
                                    "cost": [...], "delta": [...], "since": [...]}]}],
             "figures": [...],                              # today, 3 and 7 days
             "state", "since"}                              # core/savings.measurement

        ``saved`` is the settled saving since the start of the window
        (``core/savings.saved_series``).  A lane per kind of controlled
        device, even when nothing is held: what is held for later (€, what
        one house has already paid for energy it still holds beyond the
        other, ``core/savings.held_money``; > 0 where the real house paid
        first), in total (``eur``) and per battery
        group, car and device, with the kWh it waits for (< 0 where the real
        house is behind), what they cost (real minus uncontrolled), a
        device's value difference in its own unit and since when.  Nothing
        of the open part is forecast: the plan gives only its prices.
        ``state``: whether the range's saved figure has a measurement behind
        it; until it is ``measured`` the saved line says nothing yet."""
        now = datetime.now(UTC)
        step_min = self._savings.step_minutes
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
                    out.append(0.0 if field_ in ("open", "kwh", "cost_eur") else None)
                elif field_ in ("open", "kwh", "cost_eur", "delta"):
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
                item = {**info, "open": values(kind, sid, "open"), "kwh": values(kind, sid, "kwh"),
                        "cost": values(kind, sid, "cost_eur"), "since": values(kind, sid, "since")}
                if kind == "device":
                    item["delta"] = values(kind, sid, "delta")
                lane.append(item)
            total = [round(open_by_kind(p["held"], ids)[kind], 4) for p in past]
            lanes.append({"kind": kind, "open": total, "series": lane})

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
            **measurement(rows, start, now, groups),
        }

    async def _level_figures(self, days: int) -> dict[str, Any]:
        """What each built-in level brought over the last *days* local days
        (``core/savings/profiles.level_figures``), per slot up to 7 days and
        per hour beyond, as the savings timeline.  Every built-in level that
        is recorded counts, also one the profile list hides as the same house
        as a user profile; user profiles are not part of it.  Only the slots
        from the window's start on are loaded (and the one before, for what
        was open there)."""
        now = datetime.now(UTC)
        step_min = self._savings.step_minutes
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
        figures = level_figures(site, rows, since, start, step_min, days > 7, pending, now)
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
        today = now.astimezone(site_zone()).date()
        first = today - timedelta(days=7)
        start = window_start(8, now)
        recent = [r for r in rows if r["slot_start"] >= start]
        ids = sorted({c for r in recent for c in (r.get("components") or {})}
                     | {g for r in recent for g in open_by_group(r.get("held"))})
        pid = self._primary_profile() if pid is None else pid
        settled = saved_days(rows, start, ids, self._savings.step_minutes)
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
        coming = (plan.created_at.astimezone(site_zone()) + timedelta(hours=12)).date()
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
                step = timedelta(minutes=tracker.step_minutes)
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
