"""The timeline of one device: what was measured, what the plan does next and
what its outlook expects, on one time axis (``/api/devices/{id}/timeline``).

Three views:

* ``short``: the last 12 hours in 5-minute steps and the plan in its own steps;
* ``mid``: the last 7 days, the plan and the outlook, per hour (the outlook in
  its own coarse steps);
* ``long``: the last 12 months, energy per local day; no plan.

Every segment comes with the import price of its time where there is one:
what was paid (savings slots), what the plan planned with (day-ahead prices,
some of them estimated) and what the outlook planned with (estimated).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ..core.device_model import DeviceCategory
from ..core.models import ControlIntent, EnergyPlan, PlanFlow, intent_display_mode

VIEWS = ("short", "mid", "long")
SHORT_BACK = timedelta(hours=12)
MID_BACK = timedelta(days=7)
LONG_DAYS = 365
_HOUR = timedelta(hours=1)
_FINE = timedelta(minutes=5)


# ── the plan's steps of one device (also /api/controllable) ─────────────────

def plan_steps(
    intents: Iterable[ControlIntent], *, capacity_kwh: float | None = None, threshold: bool = False,
) -> list[dict[str, Any]]:
    """The plan of one device, one step per intent, in order: start, mode,
    planned power and why; a battery's state of charge at the end of the step
    (with its *capacity_kwh*), a threshold device's expected value."""
    steps = []
    for i in sorted(intents, key=lambda i: i.timestep):
        step: dict[str, Any] = {
            "ts": i.timestep.isoformat(),
            "mode": intent_display_mode(i, is_threshold=threshold),
            "planned_kw": i.power_kw,
        }
        if threshold:
            step["predicted_value"] = i.stored_energy_kwh
        elif capacity_kwh is not None:
            step["soc_pct"] = (
                round(i.stored_energy_kwh / capacity_kwh * 100, 1)
                if i.stored_energy_kwh is not None and capacity_kwh > 0 else None
            )
        step["reason"] = i.reason
        steps.append(step)
    return steps


# ── time helpers ────────────────────────────────────────────────────────────

def _floor(ts: datetime, step: timedelta) -> datetime:
    epoch = datetime(2000, 1, 1, tzinfo=UTC)
    return epoch + step * ((ts - epoch) // step)


def _local_midnight(day: date) -> datetime:
    """The start of local *day* in UTC (the server's time zone)."""
    return datetime(day.year, day.month, day.day).astimezone().astimezone(UTC)


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat()


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _r(v: float | None, digits: int = 4) -> float | None:
    return None if v is None else round(v, digits)


def _hourly(points: Iterable[tuple[datetime, dict[str, Any]]], reduce: dict[str, str]) -> list[dict[str, Any]]:
    """Points grouped per hour: each key reduced by ``mean``, ``last``,
    ``any`` or ``peak`` (the value of the point with the largest |kw|)."""
    groups: dict[datetime, list[dict[str, Any]]] = defaultdict(list)
    for ts, p in points:
        groups[_floor(ts, _HOUR)].append(p)
    out = []
    for hour, ps in sorted(groups.items()):
        row: dict[str, Any] = {"t": _iso(hour)}
        for key, how in reduce.items():
            vals = [p[key] for p in ps if p.get(key) is not None]
            if how == "mean":
                row[key] = _r(_mean(vals))
            elif how == "last":
                row[key] = vals[-1] if vals else None
            elif how == "any":
                row[key] = any(vals)
            elif how == "peak":
                best = max(ps, key=lambda p: abs(p.get("kw") or 0.0))
                row[key] = best.get(key) or next((v for v in vals), None)
        out.append(row)
    return out


# ── the timeline ────────────────────────────────────────────────────────────

class UnknownDevice(LookupError):
    """No device of that id."""


async def build_timeline(app: Any, device_id: str, view: str, now: datetime) -> dict[str, Any]:
    """The timeline of *device_id* in *view* (see the module), at *now*.

    *app* is the running ``Application``; what it does not have (a plan, a
    storage of savings) is left out of the answer.
    """
    if view not in VIEWS:
        raise ValueError(f"view must be one of {VIEWS}")
    registry = app._registry
    if registry.get(device_id) is None and device_id not in app._cfg.devices:
        raise UnknownDevice(device_id)

    plan: EnergyPlan | None = getattr(app, "_display_plan", None) or getattr(
        getattr(app, "_control_loop", None), "_active_plan", None
    )
    battery = next((sc for sc in getattr(app, "_storage_constraints", []) if sc.device_id == device_id), None)
    threshold = next((tc for tc in getattr(app, "_threshold_constraints", []) if tc.device_id == device_id), None)
    charger = any(a.device_id == device_id for a in getattr(app, "_ev_assets", []))
    pv_devices = registry.by_category(DeviceCategory.PV)
    is_pv = any(d.device_id == device_id for d in pv_devices)

    out: dict[str, Any] = {
        "device_id": device_id,
        "view": view,
        "now": _iso(now),
        "derived": False,
        "measured": [],
        "plan": [],
        "plan_step_minutes": plan.step_minutes if plan is not None else None,
        "outlook": [],
        "intended": [],
        "price": {"tariff_id": None, "tariff_label": None, "variable": False,
                  "measured": [], "day_ahead": [], "outlook": []},
        "value": None,
        "pv_forecast": None,
    }

    # The price is of the device's own tariff when it is billed separately.
    own = _own_tariff(app, device_id)
    tariff_id = own or app._cfg.default_tariff_id
    out["price"].update(
        tariff_id=tariff_id,
        tariff_label=_tariff_label(app, tariff_id),
        variable=_is_variable(app, own) if own else _variable_price(app),
    )

    if view == "long":
        today = now.astimezone().date()
        first = today - timedelta(days=LONG_DAYS - 1)
        begin, end = _local_midnight(first), _local_midnight(today + timedelta(days=1))
        hours, derived = await _hour_rows(app, device_id, begin, now)
        days: dict[date, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for ts, pos_kwh, neg_kwh, _kw, _soc in hours:
            day = days[ts.astimezone().date()]
            day[0] += pos_kwh
            day[1] += neg_kwh
        out.update(
            start=_iso(begin), end=_iso(end), step_minutes=24 * 60, derived=derived,
            measured=[
                {"t": _iso(_local_midnight(d)), "in_kwh": round(v[0], 3), "out_kwh": round(v[1], 3)}
                for d, v in sorted(days.items())
            ],
        )
        return out

    short = view == "short"
    begin = _floor(now - (SHORT_BACK if short else MID_BACK), _FINE if short else _HOUR)

    # ── measured ──
    if short:
        virtual = await app._virtual_history(device_id, begin, now, hourly=False)
        if virtual is not None:
            out["derived"] = True
            out["measured"] = [
                {"t": r["t"], "kw": _r(r["power_w"] / 1000.0), "soc_pct": None} for r in virtual
            ]
        else:
            out["measured"] = [
                {"t": _iso(r.timestamp), "kw": _r(None if r.power_w is None else r.power_w / 1000.0),
                 "soc_pct": r.soc_pct}
                for r in await app._storage.query_history(device_id, begin, now)
            ]
    else:
        hours, out["derived"] = await _hour_rows(app, device_id, begin, now)
        out["measured"] = [{"t": _iso(ts), "kw": _r(kw), "soc_pct": soc} for ts, _p, _n, kw, soc in hours]

    # ── the plan, from the active step on ──
    step = timedelta(minutes=plan.step_minutes) if plan is not None else _FINE
    steps: list[dict[str, Any]] = []
    if plan is not None:
        mine = [i for i in plan.intents if i.device_id == device_id]
        if charger and mine:
            # A charger's intents are only its charging steps: the others are 0.
            have = {i.timestep for i in mine}
            mine += [ControlIntent(device_id=device_id, timestep=ts, power_kw=0.0)
                     for ts in sorted({i.timestep for i in plan.intents} - have)]
        steps = [
            s for s in plan_steps(
                mine, capacity_kwh=battery.capacity_kwh if battery else None, threshold=threshold is not None,
            )
            if datetime.fromisoformat(s["ts"]) + step > now
        ]
    points = [
        (datetime.fromisoformat(s["ts"]), {
            "kw": s["planned_kw"], "soc_pct": s.get("soc_pct"), "value": s.get("predicted_value"),
            "reason": s["reason"], "mode": s["mode"],
        })
        for s in steps
    ]
    if short:
        out["plan"] = [{"t": _iso(ts), **p} for ts, p in points]
    else:
        out["plan"] = _hourly(points, {"kw": "mean", "soc_pct": "last", "value": "last",
                                       "reason": "peak", "mode": "peak"})
    plan_end = (datetime.fromisoformat(steps[-1]["ts"]) + step) if steps else None
    if plan is not None and plan.flows:
        last = plan.flows[-1]
        plan_end = max(plan_end or now, last.timestep + timedelta(hours=last.hours or step.total_seconds() / 3600))

    # ── the outlook (mid) ──
    outlook_end = None
    if not short and plan is not None:
        for f in plan.outlook:
            hours_ = f.hours or 1.0
            outlook_end = f.timestep + timedelta(hours=hours_)
            if device_id not in f.device_kw:
                continue
            soc = None
            if battery and device_id in f.stored_kwh and battery.capacity_kwh:
                soc = round(f.stored_kwh[device_id] / battery.capacity_kwh * 100, 1)
            out["outlook"].append({"t": _iso(f.timestep), "hours": hours_, "kw": f.device_kw[device_id],
                                   "soc_pct": soc})

    end = max(t for t in (now, plan_end, outlook_end) if t is not None)
    out.update(start=_iso(begin), end=_iso(end), step_minutes=5 if short else 60)

    # ── what the plan intended in the past (execution log, kept ~8 days) ──
    rows = await app._storage.query_execution(begin, now, [device_id])
    intended = [
        (datetime.fromisoformat(r["slot_start"]).astimezone(UTC), {"kw": r["planned_w"] / 1000.0})
        for r in rows if r.get("planned_w") is not None
    ]
    out["intended"] = (
        [{"t": _iso(ts), "kw": _r(p["kw"])} for ts, p in intended] if short
        else _hourly(intended, {"kw": "mean"})
    )

    # ── price: the device's own tariff when it is billed separately ──
    slots = await app._storage.query_savings_slots(begin, now)
    future_flows = [f for f in (plan.flows if plan is not None else [])
                    if f.timestep + timedelta(hours=f.hours or 0.25) > now]
    if own:
        paid, day_ahead = await _own_tariff_prices(app, own, begin, now, end)
    else:
        # What was paid (savings slots) and what the plan and outlook planned with.
        paid = [(s["slot_start"].astimezone(UTC), {"price": s["import_price"]})
                for s in slots if s.get("import_price") is not None]
        flags: dict[datetime, bool] = getattr(app, "_last_price_estimated_by_ts", {}) or {}
        day_ahead = [
            (f.timestep, {"price": f.import_price, "estimated": _estimated(flags, f.timestep)})
            for f in future_flows if f.import_price is not None
        ]
        if not short and plan is not None:
            out["price"]["outlook"] = [
                {"t": _iso(f.timestep), "hours": f.hours or 1.0, "price": f.import_price}
                for f in plan.outlook if f.import_price is not None
            ]
    out["price"]["measured"] = (
        [{"t": _iso(ts), "price": p["price"]} for ts, p in paid] if short else _hourly(paid, {"price": "mean"})
    )
    out["price"]["day_ahead"] = (
        [{"t": _iso(ts), **p} for ts, p in day_ahead] if short
        else _hourly(day_ahead, {"price": "mean", "estimated": "any"})
    )

    if threshold is not None:
        seen = [
            (s["slot_start"].astimezone(UTC), {"v": v})
            for s in slots
            if (v := ((s.get("detail") or {}).get("devices") or {}).get(device_id, {}).get("real_value")) is not None
        ]
        planned = [(ts, {"v": p["value"]}) for ts, p in points if p["value"] is not None]
        out["value"] = {
            "unit": threshold.unit,
            "bottom": threshold.bottom_threshold,
            "top": threshold.top_threshold,
            "measured": ([{"t": _iso(ts), "v": p["v"]} for ts, p in seen] if short
                         else _hourly(seen, {"v": "mean"})),
            "planned": ([{"t": _iso(ts), "v": p["v"]} for ts, p in planned] if short
                        else _hourly(planned, {"v": "last"})),
        }

    # ── a PV system's forecast: the site's, so only with a single PV system ──
    if is_pv and len(pv_devices) == 1:
        out["pv_forecast"] = await _pv_forecast(app, plan, future_flows, begin, now, short)
    return out


def _own_tariff(app: Any, device_id: str) -> str | None:
    """The tariff a consumer is billed on separately (a heat pump on its own
    tariff), ``None`` for a device on the default tariff."""
    consumers = getattr(app, "_secondary_consumers", None)
    if consumers is None:
        return None
    return next((tid for tid, ids in consumers().items() if device_id in ids), None)


def _tariff_label(app: Any, tariff_id: str | None) -> str | None:
    if not tariff_id:
        return None
    label = getattr(app, "_tariff_label", None)
    return label(tariff_id) if label is not None else tariff_id


def _is_variable(app: Any, tariff_id: str) -> bool:
    cfg = app._cfg.tariffs.get(tariff_id)
    return isinstance(cfg, dict) and str(cfg.get("type") or "").strip().lower() != "flat_rate"


async def _own_tariff_prices(
    app: Any, tariff_id: str, begin: datetime, now: datetime, end: datetime,
) -> tuple[list[tuple[datetime, dict[str, Any]]], list[tuple[datetime, dict[str, Any]]]]:
    """The prices of a separately billed consumer's tariff: the published
    ones remembered for the last days (before *now*) and its schedule ahead
    (up to *end*).  A flat rate, or a tariff without remembered prices whose
    schedule is one price, had that price before, too."""
    schedule: list[Any] = []
    tariff = getattr(app, "_tariffs", {}).get(tariff_id)
    if tariff is not None:
        try:
            schedule = sorted(await tariff.price_schedule(max(end - now, _HOUR)), key=lambda p: p.timestamp)
        except Exception:  # noqa: BLE001 — no prices ahead, the rest still shows
            schedule = []
    current = [p for p in schedule if p.timestamp <= now]
    ahead = ([current[-1]] if current else []) + [p for p in schedule if now < p.timestamp < end]
    day_ahead = [(p.timestamp.astimezone(UTC), {"price": p.price_eur_per_kwh, "estimated": False}) for p in ahead]

    store = getattr(app, "_tariff_price_history", None)
    known = store.prices(tariff_id) if store is not None else {}
    paid = [(ts, {"price": v}) for ts, v in sorted(known.items()) if begin <= ts < now]
    prices = {p.price_eur_per_kwh for p in schedule}
    if len(prices) == 1 and (not paid or not _is_variable(app, tariff_id)):
        paid = []
        flat = prices.pop()
        hour = _floor(begin, _HOUR)
        while hour < now:
            paid.append((max(hour, begin), {"price": flat}))
            hour += _HOUR
    return paid, day_ahead


def _variable_price(app: Any) -> bool:
    """The import price changes with time (a variable default tariff)."""
    pick = getattr(app, "_pick_ui_variable_tariff_id", None)
    if pick is None:
        return False
    picked = pick()
    default = app._cfg.default_tariff_id
    return picked is not None and (not default or picked == default)


def _estimated(flags: dict[datetime, bool], ts: datetime) -> bool:
    """Whether the price of the step at *ts* is estimated (flags are kept
    per price step, often per hour)."""
    if ts in flags:
        return bool(flags[ts])
    return bool(flags.get(_floor(ts, _HOUR), False))


async def _hour_rows(
    app: Any, device_id: str, begin: datetime, end: datetime,
) -> tuple[list[tuple[datetime, float, float, float | None, float | None]], bool]:
    """The device's history per hour in ``[begin, end]``: ``(hour, kWh in,
    kWh out, mean kW, last SoC)``, and whether it is derived (a consumer
    without a meter).  The 5-minute rows where they are kept (they reach up
    to now), the hourly rows before them."""
    virtual = await app._virtual_history(device_id, begin, end, hourly=True)
    if virtual is not None:
        return [
            (datetime.fromisoformat(r["t"]), (r["pos_w"] or 0.0) / 1000.0, (r["neg_w"] or 0.0) / 1000.0,
             r["power_w"] / 1000.0, None)
            for r in virtual
        ], True
    fine = await app._storage.query_history(device_id, begin, end)
    by_hour: dict[datetime, list[Any]] = defaultdict(list)
    for r in fine:
        by_hour[_floor(r.timestamp, _HOUR)].append(r)
    first_fine = min(by_hour) if by_hour else end + _HOUR
    out: list[tuple[datetime, float, float, float | None, float | None]] = [
        (r.timestamp, (r.pos_w or 0.0) / 1000.0, (r.neg_w or 0.0) / 1000.0,
         None if r.power_w is None else r.power_w / 1000.0, r.soc_pct)
        for r in await app._storage.query_history(device_id, begin, end, hourly=True)
        if r.timestamp < first_fine
    ]
    fine_h = _FINE / _HOUR
    for hour, rows in sorted(by_hour.items()):
        with_power = [r for r in rows if r.power_w is not None]
        socs = [r.soc_pct for r in rows if r.soc_pct is not None]
        out.append((
            hour,
            sum(r.pos_w or 0.0 for r in with_power) * fine_h / 1000.0,
            sum(r.neg_w or 0.0 for r in with_power) * fine_h / 1000.0,
            _mean([r.power_w / 1000.0 for r in with_power]),
            socs[-1] if socs else None,
        ))
    return out, False


async def _pv_forecast(
    app: Any, plan: EnergyPlan | None, future_flows: list[PlanFlow], begin: datetime, now: datetime,
    short: bool,
) -> dict[str, list[dict[str, Any]]]:
    """The solar forecast: what the day-ahead plan of each past day expected
    (plan snapshots, kept ~8 days), the plan's and the outlook's."""
    past: list[tuple[datetime, dict[str, Any]]] = []
    day = begin.astimezone().date()
    while _local_midnight(day) < now:
        start, stop = _local_midnight(day), _local_midnight(day + timedelta(days=1))
        snapshot = await app._storage.load_plan_snapshot(start + _HOUR, day_ahead_only=True)
        if snapshot is not None:
            past += [
                (f.timestep, {"kw": f.pv_kw}) for f in snapshot.flows
                if start <= f.timestep < stop and begin <= f.timestep < now
            ]
        day += timedelta(days=1)
    past.sort(key=lambda p: p[0])
    ahead = [(f.timestep, {"kw": f.pv_kw}) for f in future_flows]

    def series(points: list[tuple[datetime, dict[str, Any]]]) -> list[dict[str, Any]]:
        return [{"t": _iso(ts), "kw": _r(p["kw"])} for ts, p in points] if short else _hourly(points, {"kw": "mean"})

    return {
        "past": series(past),
        "plan": series(ahead),
        "outlook": [
            {"t": _iso(f.timestep), "hours": f.hours or 1.0, "kw": f.pv_kw}
            for f in (plan.outlook if plan is not None and not short else [])
        ],
    }
