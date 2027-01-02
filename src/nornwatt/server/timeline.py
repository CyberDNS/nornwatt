"""The timeline of one device: what was measured, what the plan does next and
what its outlook expects, on one time axis (``/api/devices/{id}/timeline``).

The answer comes in segments, ``past`` / ``plan`` / ``outlook``, each with
rows on its own time steps; every value of a row (power, state of charge,
temperature, forecasts, what the plan intended, the price) is put on those
steps here, so a chart only draws them.

Three views:

* ``short``: the last 12 hours in 5-minute steps and the plan in its own
  steps; when a plan reason points beyond the plan (``reasons_until``, the
  latest moment a reason ahead names), the outlook's price only, up to the
  end of that local day;
* ``mid``: the last 7 days and the plan per hour, the outlook in its own
  coarse steps (``hours`` per row);
* ``long``: the last 12 months, energy per local day; no plan.

The import price of a row is marked by where it comes from: ``actual`` (what
was paid), ``day_ahead`` (the published price the plan used) or
``estimated`` (an estimate, as in the outlook).  Where the learned price
forecast made the estimate, the row also carries the range 8 of 10 real
prices landed in (``price_low``, ``price_high``); ``tariff.estimate`` names
how the estimated prices were made.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ..core.device_model import DeviceCategory
from ..core.house_cover import Cover, cover_shares, house_cover, meter_cover
from ..core.models import (
    ControlIntent,
    EnergyPlan,
    ForecastQuantity,
    intent_display_mode,
)
from ..core.reason_time import moments, render_reason
from ..core.regional import site_zone
from ..core.timeutil import local_midnight_utc as _local_midnight

VIEWS = ("short", "mid", "long")
SHORT_BACK = timedelta(hours=12)
MID_BACK = timedelta(days=7)
LONG_DAYS = 365
_HOUR = timedelta(hours=1)
_FINE = timedelta(minutes=5)

# The values a row can carry, in this order in ``columns``.
COLUMNS = (
    "kw", "in_kwh", "out_kwh", "soc_pct", "car_soc_pct", "value", "intended_kw",
    "pv_forecast_kw", "forecast_kw", "cycle_hold", "cycle_on", "price",
)

# A span of time with a value: ``(start, end, value)``.
Span = tuple[datetime, datetime, Any]


async def booked_slots(app: Any, begin: datetime, end: datetime) -> list[dict]:
    """The savings slots in ``[begin, end)`` for what is the same in every
    comparison profile (the import price as booked, the energy): those of
    the default profile (``_inputs_profile``), not of user profile 1, which
    can be deleted."""
    pick = getattr(app, "_inputs_profile", None)
    if not callable(pick):
        return await app._storage.query_savings_slots(begin, end)
    return await app._storage.query_savings_slots(begin, end, profile=pick())


# ── the plan's steps of one device (also /api/controllable) ─────────────────

def plan_steps(
    intents: Iterable[ControlIntent], *, capacity_kwh: float | None = None, threshold: bool = False,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """The plan of one device, one step per intent, in order: start, mode,
    planned power and why (its moments named for the reader at *now*); a
    battery's state of charge at the end of the step (with its
    *capacity_kwh*), a threshold device's expected value."""
    now = now or datetime.now(UTC)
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
        step["reason"] = render_reason(i.reason, now)
        steps.append(step)
    return steps


# ── time helpers ────────────────────────────────────────────────────────────

def _floor(ts: datetime, step: timedelta) -> datetime:
    epoch = datetime(2000, 1, 1, tzinfo=UTC)
    return epoch + step * ((ts - epoch) // step)


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat()


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _r(v: float | None, digits: int = 4) -> float | None:
    return None if v is None else round(v, digits)


def _grid(begin: datetime, end: datetime, step: timedelta) -> list[datetime]:
    """Steps of *step* from *begin* while before *end*."""
    out = []
    t = begin
    while t < end:
        out.append(t)
        t += step
    return out


def _by_gaps(points: Sequence[tuple[datetime, Any]], longest: timedelta = _HOUR) -> list[Span]:
    """Points that each hold until the next one (the last one as long as the
    one before it), at most *longest*."""
    pts = sorted(points, key=lambda p: p[0])
    out: list[Span] = []
    for k, (ts, v) in enumerate(pts):
        if k + 1 < len(pts):
            span = pts[k + 1][0] - ts
        else:
            span = ts - pts[k - 1][0] if k > 0 else longest
        out.append((ts, ts + min(span, longest), v))
    return out


def _align(grid: Sequence[datetime], end: datetime, points: Iterable[Span], how: str) -> list[Any]:
    """*points* (spans of time with a value) on the steps of *grid* (the last
    step ending at *end*): per step the values of the points that overlap it,
    reduced by ``mean``, ``last``, ``any`` or ``peak`` (of ``(kw, …)`` tuples,
    the one of largest |kw|).  So finer points are reduced, and a coarser
    point holds over every step it spans (a 15-minute price on 5-minute
    steps).  ``None`` for a step no point overlaps."""
    pts = sorted((p for p in points if p[2] is not None), key=lambda p: p[0])
    starts = [p[0] for p in pts]
    longest = max((p[1] - p[0] for p in pts), default=timedelta(0))
    out: list[Any] = []
    for k, c0 in enumerate(grid):
        c1 = grid[k + 1] if k + 1 < len(grid) else end
        hits = [p[2] for p in pts[bisect_left(starts, c0 - longest):bisect_left(starts, c1)] if p[1] > c0]
        if not hits:
            out.append(None)
        elif how == "mean":
            out.append(_r(_mean(hits)))
        elif how == "last":
            out.append(hits[-1])
        elif how == "any":
            out.append(any(hits))
        elif how == "peak":
            out.append(max(hits, key=lambda v: abs(v[0] or 0.0)))
        else:
            raise ValueError(how)
    return out


def _rows(grid: Sequence[datetime], **columns: list[Any]) -> list[dict[str, Any]]:
    return [{"t": _iso(ts), **{k: v[i] for k, v in columns.items()}} for i, ts in enumerate(grid)]


def _with_price(rows: list[dict[str, Any]], prices: list[Any], source: str | Sequence[str]) -> None:
    for k, (row, price) in enumerate(zip(rows, prices, strict=True)):
        row["price"] = price
        row["price_source"] = (source if isinstance(source, str) else source[k]) if price is not None else None


# ── the timeline ────────────────────────────────────────────────────────────

class UnknownDevice(LookupError):
    """No device of that id."""


async def build_timeline(
    app: Any, device_id: str, view: str, now: datetime, *, default_price: bool = False,
    price_until: datetime | None = None,
) -> dict[str, Any]:
    """The timeline of *device_id* in *view* (see the module), at *now*.

    *app* is the running ``Application``; what it does not have (a plan, a
    storage of savings) is left out of the answer.  *default_price*: the
    price of the default tariff, also for a device billed separately.
    *price_until*: a moment the short view's price reaches at least, as if
    a reason of the device pointed to it (a group's: its devices' latest).
    """
    if view not in VIEWS:
        raise ValueError(f"view must be one of {VIEWS}")
    registry = app._registry
    device = registry.get(device_id)
    if device is None and device_id not in app._cfg.devices:
        raise UnknownDevice(device_id)
    category = getattr(device, "category", None)

    plan: EnergyPlan | None = getattr(app, "_display_plan", None) or getattr(
        getattr(app, "_control_loop", None), "_active_plan", None
    )
    battery = next((sc for sc in getattr(app, "_storage_constraints", []) if sc.device_id == device_id), None)
    threshold = next((tc for tc in getattr(app, "_threshold_constraints", []) if tc.device_id == device_id), None)
    ev_assets = list(getattr(app, "_ev_assets", []))
    charger = category == DeviceCategory.CHARGER or any(a.device_id == device_id for a in ev_assets)
    vehicle = category == DeviceCategory.VEHICLE or any(a.asset_id == device_id for a in ev_assets)
    pv_devices = registry.by_category(DeviceCategory.PV)
    is_pv = any(d.device_id == device_id for d in pv_devices)
    # The chargepoint whose planned car SoC this timeline shows: its own, or
    # the one its car is at.
    expected = _expected_goal(app, device_id) if vehicle else None
    ev_key = device_id if charger else next(
        (a.device_id for a in ev_assets if a.asset_id == device_id and a.device_id),
        expected.device_id if expected is not None else None)
    soc_col = "car_soc_pct" if charger or vehicle else "soc_pct"
    # Whose power, plan and energy it is: a car's are of the charger it is at,
    # else of the charger it is the default car of; its charge level and
    # target stay its own.
    power_id = ((expected.device_id if expected is not None else None)
                or _vehicle_charger(app, device_id, ev_assets) or device_id) if vehicle else device_id

    own = None if default_price else _own_tariff(app, device_id)
    tariff_id = own or app._cfg.default_tariff_id
    out: dict[str, Any] = {
        "device_id": device_id,
        "view": view,
        "now": _iso(now),
        "start": None,
        "end": None,
        "plan_end": None,
        "outlook_end": None,
        "derived": False,
        # The price is of the device's own tariff when it is billed separately.
        "tariff": {
            "id": tariff_id,
            "label": _tariff_label(app, tariff_id),
            "variable": _is_variable(app, own) if own else _variable_price(app),
        },
        "band": ({"unit": threshold.unit, "bottom": threshold.bottom_threshold, "top": threshold.top_threshold}
                 if threshold is not None else None),
        **(_car_targets(app, device_id, ev_assets, now) if charger or vehicle
           else {"car_targets": [], "car_charge_limit_pct": None}),
        # A car that is away: when the plan expects it plugged in (its
        # expected session), else None.
        "expected": expected_json(expected) if expected is not None else None,
        # … else, for a car that is not plugged in, why it has none.
        "not_expected": (_not_expected(app, device_id, ev_assets)
                         if vehicle and expected is None else None),
        "reasons_until": None,
        # A cycling device whose forecast follows its on/off state now: that
        # state and when it likely ends (``cycle_now`` of its forecast).
        "cycle": None,
        "columns": [],
        "segments": [],
    }

    if view == "long":
        today = now.astimezone(site_zone()).date()
        first = today - timedelta(days=LONG_DAYS - 1)
        begin, end = _local_midnight(first), _local_midnight(today + timedelta(days=1))
        hours, derived = await _hour_rows(app, power_id, begin, now)
        days: dict[date, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for ts, pos_kwh, neg_kwh, _kw, _soc in hours:
            day = days[ts.astimezone(site_zone()).date()]
            day[0] += pos_kwh
            day[1] += neg_kwh
        rows = []
        for k in range(LONG_DAYS):
            d = first + timedelta(days=k)
            v = days.get(d)
            rows.append({"t": _iso(_local_midnight(d)),
                         "in_kwh": round(v[0], 3) if v else None, "out_kwh": round(v[1], 3) if v else None})
        out.update(start=_iso(begin), end=_iso(end), derived=derived)
        out["segments"] = [{"kind": "past", "start": _iso(begin), "end": _iso(now), "step_minutes": 24 * 60,
                            "rows": rows}]
        return _finish(out)

    short = view == "short"
    fine = _FINE if short else _HOUR
    begin = _floor(now - (SHORT_BACK if short else MID_BACK), fine)
    plan_step = timedelta(minutes=plan.step_minutes) if plan is not None else timedelta(minutes=15)

    # ── the time steps of the plan and the outlook ──
    flows = [f for f in (plan.flows if plan is not None else [])
             if f.timestep + timedelta(hours=f.hours or plan_step / _HOUR) > now]
    mine = [i for i in (plan.intents if plan is not None else []) if i.device_id == power_id]
    if (charger or power_id != device_id) and mine:
        # A charger's intents are only its charging steps: the others are 0.
        have = {i.timestep for i in mine}
        mine += [ControlIntent(device_id=power_id, timestep=ts, power_kw=0.0)
                 for ts in sorted({i.timestep for i in plan.intents} - have)]  # type: ignore[union-attr]
    steps = [s for s in plan_steps(mine, capacity_kwh=battery.capacity_kwh if battery else None,
                                   threshold=threshold is not None, now=now)
             if datetime.fromisoformat(s["ts"]) + plan_step > now]
    plan_starts = sorted({f.timestep for f in flows} | {datetime.fromisoformat(s["ts"]) for s in steps})
    plan_end: datetime | None = None
    if plan_starts:
        plan_end = plan_starts[-1] + plan_step
        if flows:
            last = flows[-1]
            plan_end = max(plan_end, last.timestep + timedelta(hours=last.hours or plan_step / _HOUR))
    # The latest moment a reason ahead points to (core/reason_time.py).
    pointed = [m for i in mine if i.timestep + plan_step > now for m in moments(i.reason)]
    reasons_until = max(pointed) if pointed else None
    outlook = list(plan.outlook) if plan is not None and plan_end is not None else []
    reach = max((t for t in (reasons_until, price_until) if t is not None), default=None)
    if short:
        # The short view shows the outlook's price only, and only when a
        # reason points beyond the plan: up to the end of that day, so the
        # price the reason quotes is on the page.
        stop = (_local_midnight(reach.astimezone(site_zone()).date() + timedelta(days=1))
                if reach is not None and plan_end is not None and reach >= plan_end else None)
        outlook = [f for f in outlook if stop is not None and f.timestep < stop]
    outlook_end = (outlook[-1].timestep + timedelta(hours=outlook[-1].hours or 1.0)) if outlook else None
    end = max(t for t in (now, plan_end, outlook_end) if t is not None)
    out.update(start=_iso(begin), end=_iso(end), plan_end=_iso(plan_end) if plan_end else None,
               outlook_end=_iso(outlook_end) if outlook_end else None,
               reasons_until=_iso(reasons_until) if reasons_until else None)

    # ── past ──
    past_grid = _grid(begin, now, fine)
    measured: list[Span] = []
    socs: list[Span] = []
    if short:
        virtual = await app._virtual_history(power_id, begin, now, hourly=False)
        if virtual is not None:
            out["derived"] = True
            measured = [(t := datetime.fromisoformat(r["t"]), t + _FINE, r["power_w"] / 1000.0) for r in virtual]
        else:
            for r in await app._storage.query_history(power_id, begin, now):
                measured.append((r.timestamp, r.timestamp + _FINE, None if r.power_w is None else r.power_w / 1000.0))
                socs.append((r.timestamp, r.timestamp + _FINE, r.soc_pct))
        if power_id != device_id:
            socs = [(r.timestamp, r.timestamp + _FINE, r.soc_pct)
                    for r in await app._storage.query_history(device_id, begin, now)]
    else:
        hours, out["derived"] = await _hour_rows(app, power_id, begin, now)
        measured = [(ts, ts + _HOUR, kw) for ts, _p, _n, kw, _s in hours]
        socs = [(ts, ts + _HOUR, soc) for ts, _p, _n, _kw, soc in hours]
        if power_id != device_id:
            own_hours, _ = await _hour_rows(app, device_id, begin, now)
            socs = [(ts, ts + _HOUR, soc) for ts, _p, _n, _kw, soc in own_hours]
    past = _rows(past_grid, kw=_align(past_grid, now, measured, "mean"))
    for row, soc in zip(past, _align(past_grid, now, socs, "last"), strict=True):
        row[soc_col] = soc

    # What the plan intended (execution log, kept ~8 days), held over its slot.
    executed = await app._storage.query_execution(begin, now, [power_id])
    intended = [
        (t := datetime.fromisoformat(r["slot_start"]).astimezone(UTC), t + plan_step, r["planned_w"] / 1000.0)
        for r in executed if r.get("planned_w") is not None
    ]
    for row, v in zip(past, _align(past_grid, now, intended, "mean"), strict=True):
        row["intended_kw"] = v

    slots = await booked_slots(app, begin, now)
    if threshold is not None:
        seen = [
            (s["slot_start"].astimezone(UTC), s["slot_start"].astimezone(UTC) + _slot(s, plan_step), v)
            for s in slots
            if (v := ((s.get("detail") or {}).get("devices") or {}).get(device_id, {}).get("real_value")) is not None
        ]
        for row, v in zip(past, _align(past_grid, now, seen, "mean"), strict=True):
            row["value"] = v

    # The price: what was paid; of the device's own tariff when it is billed separately.
    schedule: list[Span] = []
    if own:
        paid, schedule = await _own_tariff_prices(app, own, begin, now, end)
    else:
        paid = [(t := s["slot_start"].astimezone(UTC), t + _slot(s, plan_step), s["import_price"])
                for s in slots if s.get("import_price") is not None]
    _with_price(past, _align(past_grid, now, paid, "mean"), "actual")

    # A PV system's forecast: the site's, so only with a single PV system.
    pv_forecast = is_pv and len(pv_devices) == 1
    if pv_forecast:
        expected = await _pv_forecast_then(app, begin, now)
        for row, v in zip(past, _align(past_grid, now, expected, "mean"), strict=True):
            row["pv_forecast_kw"] = v
    out["segments"].append({"kind": "past", "start": _iso(begin), "end": _iso(now),
                            "step_minutes": int(fine / timedelta(minutes=1)), "rows": past})

    if plan_end is None:
        return _finish(out)

    # A consumer's learned forecast, ahead.
    forecast = await _consumer_forecast(app, device_id, end - now)
    # … and what its on/off cycle expects, from the same calculation.
    cycle = _cycle_now(app, device_id) if forecast is not None else None
    cycle_slots = (cycle.pop("slots", None) or []) if cycle is not None else []
    out["cycle"] = cycle

    # ── plan ──
    flow_spans = [(f.timestep, f.timestep + timedelta(hours=f.hours or plan_step / _HOUR), f) for f in flows]
    if short:
        plan_grid = plan_starts
        plan_from = plan_starts[0]
    else:
        plan_from = _floor(plan_starts[0], _HOUR)
        plan_grid = _grid(plan_from, plan_end, _HOUR)
    step_spans = [(t := datetime.fromisoformat(s["ts"]), t + plan_step, s) for s in steps]

    def on_plan(spans: list[Span], how: str) -> list[Any]:
        return _align(plan_grid, plan_end, spans, how)  # type: ignore[arg-type]

    rows = _rows(plan_grid, kw=on_plan([(a, b, s["planned_kw"]) for a, b, s in step_spans], "mean"))
    if battery is not None:
        for row, v in zip(rows, on_plan([(a, b, s.get("soc_pct")) for a, b, s in step_spans], "last"), strict=True):
            row["soc_pct"] = v
    if threshold is not None:
        for row, v in zip(rows, on_plan([(a, b, s.get("predicted_value")) for a, b, s in step_spans], "last"),
                          strict=True):
            row["value"] = v
    why = on_plan([(a, b, (s["planned_kw"], s["reason"], s["mode"])) for a, b, s in step_spans], "peak")
    for row, w in zip(rows, why, strict=True):
        row["reason"], row["mode"] = (w[1], w[2]) if w is not None else (None, None)
    if ev_key is not None:
        # The plan's level, none while the car is away (its trips, or before
        # its expected arrival).
        away = car_away_spans(_car_goal(app, device_id, ev_key, charger))
        ends = plan_grid[1:] + [plan_end]
        for row, end, v in zip(rows, ends, on_plan([(a, b, f.ev_soc_pct.get(ev_key)) for a, b, f in flow_spans],
                                                   "last"), strict=True):
            row["car_soc_pct"] = None if level_is_away(away, end) else v
    if pv_forecast:
        for row, v in zip(rows, on_plan([(a, b, f.pv_kw) for a, b, f in flow_spans], "mean"), strict=True):
            row["pv_forecast_kw"] = v
    if forecast is not None:
        for row, v in zip(rows, on_plan(forecast, "mean"), strict=True):
            row["forecast_kw"] = v
    if cycle_slots:
        # The slots the on/off cycle corrects: the probability that the state
        # still holds and that the device is on.
        quarter = timedelta(minutes=15)
        spans = [(t := datetime.fromisoformat(c["t"]).astimezone(UTC), t + quarter, c) for c in cycle_slots]
        for key, col in (("hold", "cycle_hold"), ("on", "cycle_on")):
            for row, v in zip(rows, on_plan([(a, b, c[key]) for a, b, c in spans], "mean"), strict=True):
                row[col] = _r(v, 3)
    if own:
        _with_price(rows, on_plan(schedule, "mean"), "day_ahead")
    else:
        flags: dict[datetime, bool] = getattr(app, "_last_price_estimated_by_ts", {}) or {}
        estimated = on_plan([(a, b, _estimated(flags, a)) for a, b, f in flow_spans], "any")
        _with_price(rows, on_plan([(a, b, f.import_price) for a, b, f in flow_spans], "mean"),
                    ["estimated" if e else "day_ahead" for e in estimated])
    out["segments"].append({"kind": "plan", "start": _iso(plan_from), "end": _iso(plan_end),
                            "step_minutes": int(plan_step / timedelta(minutes=1)) if short else 60,
                            "rows": rows})

    # ── outlook: in its own steps (short: the price only) ──
    if outlook:
        rows = []
        car_away = car_away_spans(_car_goal(app, device_id, ev_key, charger)) if ev_key is not None else []
        for f in outlook:
            hours_ = f.hours or 1.0
            stop = f.timestep + timedelta(hours=hours_)
            row: dict[str, Any] = {"t": _iso(f.timestep), "hours": hours_}
            if short:
                _with_price([row], [_align([f.timestep], stop, schedule, "mean")[0] if own else f.import_price],
                            "estimated")
                rows.append(row)
                continue
            row["kw"] = f.device_kw.get(power_id)
            if battery is not None:
                row["soc_pct"] = (round(f.stored_kwh[device_id] / battery.capacity_kwh * 100, 1)
                                  if device_id in f.stored_kwh and battery.capacity_kwh else None)
            if ev_key is not None:
                row["car_soc_pct"] = (None if level_is_away(car_away, stop)
                                      else f.ev_soc_pct.get(ev_key))
            if pv_forecast:
                row["pv_forecast_kw"] = f.pv_kw
            if forecast is not None:
                row["forecast_kw"] = _align([f.timestep], stop, forecast, "mean")[0]
            price = (_align([f.timestep], stop, schedule, "mean")[0] if own else f.import_price)
            _with_price([row], [price], "estimated")
            rows.append(row)
        out["segments"].append({"kind": "outlook", "start": _iso(outlook[0].timestep),
                                "end": _iso(outlook_end), "step_minutes": None,
                                "rows": rows})
    _with_price_band(app, out)
    return _finish(out)


# ── several devices on one time axis (a group page) ─────────────────────────

class NoDevices(ValueError):
    """A group of no devices."""


async def build_group_timeline(app: Any, device_ids: Sequence[str], view: str, now: datetime) -> dict[str, Any]:
    """The timelines of *device_ids* in *view*, each as ``build_timeline``
    answers it but without the price (``devices``), and the group's
    (``group``): per step the summed power ``kw`` with each device's part
    (``parts``), the batteries' combined state of charge (stored /
    capacity, ``soc_pct``), in the long view the summed energy, and the price
    once.  The price is of the default tariff, unless every device is billed
    on the same tariff of its own.  Ahead, a device that is only measured
    counts with its expected consumption (``forecast_kw``).  The devices'
    steps are the same (one plan, one past), so their rows are merged by
    time."""
    ids = list(dict.fromkeys(i for i in device_ids if i))
    if not ids:
        raise NoDevices("no devices")
    if view not in VIEWS:
        raise ValueError(f"view must be one of {VIEWS}")
    devices = [await build_timeline(app, i, view, now) for i in ids]

    owns = {_own_tariff(app, i) for i in ids}
    shared_own = len(owns) == 1 and None not in owns
    # The price reaches the latest moment any device's reason points to
    # (the short view's outlook price), not only the priced device's.
    until = [datetime.fromisoformat(t["reasons_until"]) for t in devices if t["reasons_until"]]
    price_until = max(until) if until else None
    at = next((k for k, i in enumerate(ids) if shared_own or _own_tariff(app, i) is None), None)
    priced = devices[at] if at is not None else None
    if priced is None or (view == "short" and price_until is not None
                          and (priced["reasons_until"] is None
                               or datetime.fromisoformat(priced["reasons_until"]) < price_until)):
        priced = await build_timeline(app, ids[at] if at is not None else ids[0], view, now,
                                      default_price=at is None, price_until=price_until)
    prices = {(s["kind"], r["t"]): (r.get("price"), r.get("price_source"), r.get("price_low"), r.get("price_high"))
              for s in priced["segments"] for r in s["rows"]}

    capacity = {sc.device_id: sc.capacity_kwh for sc in getattr(app, "_storage_constraints", [])
                if sc.device_id in ids and sc.capacity_kwh}

    def latest(key: str) -> str | None:
        values = [t[key] for t in devices if t[key] is not None]
        return max(values, key=datetime.fromisoformat) if values else None

    group: dict[str, Any] = {
        "device_id": None,
        "view": view,
        "now": _iso(now),
        "start": min((t["start"] for t in devices), key=datetime.fromisoformat),
        "end": latest("end"),
        "plan_end": latest("plan_end"),
        "outlook_end": latest("outlook_end"),
        "reasons_until": latest("reasons_until"),
        "derived": any(t["derived"] for t in devices),
        "tariff": priced["tariff"],
        "band": None,
        "car_targets": [],
        "car_charge_limit_pct": None,
        "columns": [],
        "segments": [],
    }
    for kind in ("past", "plan", "outlook"):
        parts = [(i, next((s for s in t["segments"] if s["kind"] == kind), None)) for i, t in zip(ids, devices,
                                                                                                strict=True)]
        parts = [(i, s) for i, s in parts if s is not None]
        if not parts:
            continue
        by_t: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        hours: dict[str, float] = {}
        for i, s in parts:
            for r in s["rows"]:
                by_t[r["t"]][i] = r
                if r.get("hours") is not None:
                    hours[r["t"]] = r["hours"]
        rows = []
        for t in sorted(by_t, key=datetime.fromisoformat):
            mine = by_t[t]
            row: dict[str, Any] = {"t": t}
            if t in hours:
                row["hours"] = hours[t]
            if view == "long":
                ins = {i: r.get("in_kwh") for i, r in mine.items() if r.get("in_kwh") is not None}
                outs = {i: r.get("out_kwh") for i, r in mine.items() if r.get("out_kwh") is not None}
                row["in_kwh"] = round(sum(ins.values()), 3) if ins else None
                row["out_kwh"] = round(sum(outs.values()), 3) if outs else None
                row["parts"] = ins
                row["parts_out"] = outs
            else:
                kws: dict[str, float] = {}
                for i, r in mine.items():
                    kw = r.get("kw")
                    if kw is None and kind != "past":
                        kw = r.get("forecast_kw")
                    if kw is not None:
                        kws[i] = kw
                row["kw"] = _r(sum(kws.values())) if kws else None
                row["parts"] = kws
                if capacity:
                    socs = {i: mine[i].get("soc_pct") for i in capacity if i in mine}
                    if len(socs) == len(capacity) and all(v is not None for v in socs.values()):
                        total = sum(capacity.values())
                        row["soc_pct"] = round(sum(socs[i] * capacity[i] for i in capacity) / total, 1)
                    else:
                        row["soc_pct"] = None
            price, source, low, high = prices.get((kind, t), (None, None, None, None))
            row["price"], row["price_source"] = price, source if price is not None else None
            if low is not None and high is not None:
                row["price_low"], row["price_high"] = low, high
            rows.append(row)
        group["segments"].append({
            "kind": kind,
            "start": min((s["start"] for _i, s in parts), key=datetime.fromisoformat),
            "end": max((s["end"] for _i, s in parts), key=datetime.fromisoformat),
            "step_minutes": parts[0][1]["step_minutes"],
            "rows": rows,
        })
    _finish(group)

    for t in devices:
        t["columns"] = [c for c in t["columns"] if c != "price"]
        for s in t["segments"]:
            for r in s["rows"]:
                for k in ("price", *_PRICE_META):
                    r.pop(k, None)
        t["tariff"] = {**t["tariff"], "estimate": None}
    return {"group": group, "devices": devices}


def _finish(out: dict[str, Any]) -> dict[str, Any]:
    """Name the columns that have a value somewhere and leave the others out
    of the rows."""
    rows = [r for s in out["segments"] for r in s["rows"]]
    columns = [c for c in COLUMNS if any(r.get(c) is not None for r in rows)]
    out["columns"] = columns
    meta = {"t", "hours", "reason", "mode", "parts", "parts_out", *_PRICE_META}
    for row in rows:
        for key in list(row):
            if key not in meta and key not in columns:
                del row[key]
        if "price" not in columns:
            for key in _PRICE_META:
                row.pop(key, None)
    return out


# What a row says about its price besides the price itself.
_PRICE_META = ("price_source", "price_low", "price_high")


def _with_price_band(app: Any, out: dict[str, Any]) -> None:
    """How the estimated prices of *out* were made (``tariff.estimate``:
    ``spot_forecast``, ``spot_weekly_mean``, ``weekly_mean``,
    ``daily_repeat``), and on each row whose price the learned price
    forecast estimated, the range 8 of 10 real prices landed in
    (``price_low`` / ``price_high``, the mean over the tariff's slots the
    row spans).  The estimates are those the active plan was made with."""
    tariff = out["tariff"]
    tariff["estimate"] = None
    estimated = [(s, r) for s in out["segments"] if s["kind"] != "past"
                 for r in s["rows"] if r.get("price_source") == "estimated"]
    if not estimated:
        return
    sources, bands = getattr(app, "_plan_price_estimates", None) or ({}, {})
    key = tariff.get("id") or ""
    tariff["estimate"] = sources.get(key)
    band: dict[datetime, tuple[float, float]] = bands.get(key) or {}
    if tariff["estimate"] != "spot_forecast" or not band:
        return
    spans = _by_gaps(sorted(band.items()))
    for s, r in estimated:
        start = datetime.fromisoformat(r["t"])
        stop = start + (timedelta(hours=r["hours"]) if r.get("hours") is not None
                        else timedelta(minutes=s["step_minutes"] or 60))
        low = _align([start], stop, [(a, b, v[0]) for a, b, v in spans], "mean")[0]
        high = _align([start], stop, [(a, b, v[1]) for a, b, v in spans], "mean")[0]
        if low is not None and high is not None:
            r["price_low"], r["price_high"] = low, high


def _slot(s: dict[str, Any], default: timedelta) -> timedelta:
    hours = s.get("hours")
    return timedelta(hours=hours) if hours else default


def expected_json(goal: Any) -> dict[str, Any]:
    """An expected session (a car that is away) as the API shows it:
    ``basis`` ``habits`` (its first likely evening), ``override`` (an
    unlikely evening before a day override) or ``assumed`` (no learned
    habits: plugged in from now on); ``skipped`` the unlikely evenings
    before it."""
    return {
        "charger_id": goal.device_id,
        "from": goal.available_from.isoformat() if goal.available_from else None,
        "soc_pct": round(goal.current_soc_pct, 1),
        "probability": goal.plug_in_probability,
        "target_soc_pct": goal.target_soc_pct,
        "target_by": goal.target_by.isoformat(),
        "basis": goal.expected_basis,
        "target_source": goal.expected_target_source,
        "skipped": [{"at": at.isoformat(), "soc_pct": soc, "probability": p}
                    for at, soc, p in goal.expected_skipped],
    }


def _not_expected(app: Any, vehicle_id: str, ev_assets: list[Any]) -> dict[str, Any] | None:
    """Why a car that is not plugged in has no expected session (server
    ``_expected_sessions``); None while it is plugged in."""
    if any(a.asset_id == vehicle_id and a.device_id for a in ev_assets):
        return None
    return getattr(app, "_expected_why", {}).get(vehicle_id)


def _expected_cars(app: Any) -> list[dict[str, Any]]:
    """Every car that is not plugged in, with its expected session or why it
    has none (the Home page's timeline)."""
    out = []
    for asset in getattr(app, "_ev_assets", []):
        if asset.device_id:
            continue
        goal = _expected_goal(app, asset.asset_id)
        why = None if goal is not None else getattr(app, "_expected_why", {}).get(asset.asset_id)
        if goal is None and why is None:
            continue
        out.append({"vehicle_id": asset.asset_id, "label": asset.label,
                    "expected": expected_json(goal) if goal is not None else None, "not_expected": why})
    return out


def _expected_goal(app: Any, vehicle_id: str) -> Any:
    """The expected session of a car that is away (the plan's charging once
    it is plugged in), or None."""
    return next((g for g in getattr(app, "_last_ev_goals", ())
                 if g.asset_id == vehicle_id and getattr(g, "predicted", False)), None)


def _car_goal(app: Any, device_id: str, ev_key: str | None, charger: bool) -> Any:
    """The charging goal whose planned levels a timeline shows: the car's own
    (plugged in, or its expected session), or that of the car at a charger."""
    goals = list(getattr(app, "_last_ev_goals", ()))
    if charger:
        return next((g for g in goals if g.device_id == device_id and not getattr(g, "predicted", False)), None)
    return next((g for g in goals if g.asset_id == device_id), None)


def car_away_spans(goal: Any) -> list[tuple[datetime | None, datetime | None]]:
    """When the plan expects the car not to be there (a start or an end
    ``None``: unbounded): before the arrival of an expected session, and
    on each trip of its journey (after the last departure a car that is not
    plugged in again: for the rest of the plan)."""
    if goal is None:
        return []
    out: list[tuple[datetime | None, datetime | None]] = []
    if getattr(goal, "predicted", False) and goal.available_from is not None:
        out.append((None, goal.available_from))
    journey = getattr(goal, "journey", None)
    if journey is not None:
        out.extend(journey.away())
    return out


def level_is_away(spans: Sequence[tuple[datetime | None, datetime | None]], end: datetime) -> bool:
    """Whether the car's level at *end* (the end of a plan step) is one it
    has while away: strictly inside an interval.  The step the car arrives in
    carries the level it has at its end, so does the one that ends when it
    leaves."""
    return any((lo is None or lo < end) and (hi is None or end < hi) for lo, hi in spans)


def _vehicle_charger(app: Any, vehicle_id: str, ev_assets: list[Any]) -> str | None:
    """The charger whose power is the car's: the one it is at, else the one
    it is the default car of (as the car's page names it), unless another
    car is at that one."""
    at = next((a.device_id for a in ev_assets if a.asset_id == vehicle_id and a.device_id), None)
    if at:
        return at
    taken = {a.device_id for a in ev_assets if a.device_id}
    return next((cid for cid, spec in app._cfg.devices.items()
                 if spec.category is DeviceCategory.CHARGER and cid not in taken
                 and (spec.params or {}).get("default_vehicle") == vehicle_id), None)


def _car_targets(app: Any, device_id: str, ev_assets: list[Any], now: datetime) -> dict[str, Any]:
    """The charge plan of the car at charger *device_id* (or of the car
    *device_id*): ``car_targets``, each target still ahead as ``{soc_pct, by,
    source}`` (source "weekly", "day_type", "journey" or "override"), and ``car_charge_limit_pct``,
    the car's charge limit (a target above it is topped off just before it
    is due)."""
    asset = next((a for a in ev_assets if a.asset_id == device_id), None) or next(
        (a for a in ev_assets if a.device_id == device_id), None)
    if asset is None:
        return {"car_targets": [], "car_charge_limit_pct": None}
    from ..assets.loader import upcoming_days

    days = upcoming_days(
        asset,
        getattr(app, "_ev_weekly_plans", {}).get(asset.asset_id, {}),
        getattr(app, "_ev_day_overrides", {}).get(asset.asset_id, {}),
        now,
        days=8,
        car_days=app._car_days(asset.asset_id) if hasattr(app, "_car_days") else None,
    )
    return {
        "car_targets": [
            {"soc_pct": d["target_soc_pct"], "by": d["deadline_utc"], "source": d["source"]}
            for d in days
            if not d["passed"] and d["target_soc_pct"] is not None and d["deadline_utc"]
        ],
        "car_charge_limit_pct": (float(limit) if (limit := getattr(asset, "charge_limit_soc_pct", None))
                                 is not None else None),
    }


async def _consumer_forecast(app: Any, device_id: str, horizon: timedelta) -> list[Span] | None:
    """A consumer's learned (or configured) consumption forecast in kW,
    ``None`` without one."""
    provider = getattr(app, "_device_forecast_providers", {}).get(device_id)
    if provider is None or getattr(provider, "quantity", None) != ForecastQuantity.CONSUMPTION:
        return None
    try:
        points = await provider.get_forecast(max(horizon, _HOUR))
    except Exception:  # noqa: BLE001 — no forecast, the rest still shows
        return None
    return _by_gaps([(p.timestamp.astimezone(UTC), float(p.value)) for p in points])


def _cycle_now(app: Any, device_id: str) -> dict[str, Any] | None:
    """What a consumer's on/off cycle correction expects now (see the learned
    forecast's ``cycle_now``), ``None`` when its forecast does not use one."""
    provider = getattr(app, "_device_forecast_providers", {}).get(device_id)
    cycle_now = getattr(provider, "cycle_now", None)
    if not callable(cycle_now):
        return None
    try:
        current = cycle_now()
    except Exception:  # noqa: BLE001 — no cycle, the rest still shows
        return None
    return dict(current) if isinstance(current, dict) else None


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
) -> tuple[list[Span], list[Span]]:
    """The prices of a separately billed consumer's tariff: the published
    ones remembered for the last days (before *now*) and its schedule ahead
    (up to *end*).  A flat rate, or a tariff without remembered prices whose
    schedule is one price, had that price before, too."""
    schedule: list[Any] = []
    tariff = getattr(app, "_tariffs", {}).get(tariff_id)
    if tariff is not None:
        try:
            # One hour more: an hourly schedule starts at the hour now is in.
            schedule = sorted(await tariff.price_schedule(max(end - now, _HOUR) + _HOUR),
                              key=lambda p: p.timestamp)
        except Exception:  # noqa: BLE001 — no prices ahead, the rest still shows
            schedule = []
    ahead = _by_gaps([(p.timestamp.astimezone(UTC), p.price_eur_per_kwh) for p in schedule])

    store = getattr(app, "_tariff_price_history", None)
    known = store.prices(tariff_id) if store is not None else {}
    paid = _by_gaps([(ts, v) for ts, v in sorted(known.items()) if begin <= ts < now])
    prices = {p.price_eur_per_kwh for p in schedule}
    if len(prices) == 1 and (not paid or not _is_variable(app, tariff_id)):
        paid = [(begin, now, prices.pop())]
    return paid, ahead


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


async def _pv_forecast_then(app: Any, begin: datetime, now: datetime) -> list[Span]:
    """What the day-ahead plan of each past day expected of the sun (plan
    snapshots, kept ~8 days)."""
    past: list[Span] = []
    day = begin.astimezone(site_zone()).date()
    while _local_midnight(day) < now:
        start, stop = _local_midnight(day), _local_midnight(day + timedelta(days=1))
        snapshot = await app._storage.load_plan_snapshot(start + _HOUR, day_ahead_only=True)
        if snapshot is not None:
            step = timedelta(minutes=snapshot.step_minutes)
            past += [
                (f.timestep, f.timestep + (timedelta(hours=f.hours) if f.hours else step), f.pv_kw)
                for f in snapshot.flows
                if start <= f.timestep < stop and begin <= f.timestep < now
            ]
        day += timedelta(days=1)
    return past


# ── the whole house (the Home page) ─────────────────────────────────────────

# The values of a row of the house timeline: power (kW), and in the long view
# energy per local day (kWh).
HOUSE_COLUMNS = (
    "solar_kw", "household_kw", "heating_cooling_kw", "mobility_kw", "battery_kw", "soc_pct",
    "import_kw", "export_kw", "price",
    # Ahead: the house's consumption (without the cars) by what covers it,
    # and the solar it does not need (core/house_cover).
    "cover_solar_kw", "cover_battery_kw", "cover_grid_kw", "solar_left_kw",
    # With a power charge: everything through the meter (cars and charging
    # batteries too) by what covers it (core/house_cover.meter_cover).
    "meter_solar_kw", "meter_battery_kw", "meter_grid_kw", "meter_left_kw",
)
#: The window ahead the shares of ``cover`` are of (Home: the next 24 hours).
COVER_HOURS = 24
HOUSE_DAY_COLUMNS = (
    "solar_kwh", "household_kwh", "heating_cooling_kwh", "mobility_kwh", "charge_kwh", "discharge_kwh",
    "import_kwh", "export_kwh",
)
_PURPOSES = ("household", "heating_cooling", "mobility")
_RECENT = timedelta(days=2)


async def build_house_timeline(app: Any, view: str, now: datetime) -> dict[str, Any]:
    """The whole house in *view* (see the module), at *now*, in the segments
    of ``build_timeline``: per step the solar production (``solar_kw``), the
    consumption by what it is for (``household_kw``, ``heating_cooling_kw``,
    ``mobility_kw``), the batteries together (``battery_kw``, + = charging;
    ``soc_pct``, stored / capacity), the grid (``import_kw``, ``export_kw``)
    and the price of the default tariff (``price``, ``price_source``).
    Ahead, the house without the cars by what covers it (``cover_*``,
    shares in ``cover``) and, with a power charge, everything through the
    meter by what covers it (``meter_*``, shares in ``meter``).  A
    tariff a load is billed on apart from the house adds its price per row
    (``prices``, by tariff id; ``tariffs`` names them).

    The past is what ``/api/energy`` splits from the meters, the plan its
    flows and intents (the consumption from the forecast), the outlook the
    plan's outlook.  The long view is energy per local day: ``*_kwh``, the
    batteries as ``charge_kwh`` / ``discharge_kwh``; no plan."""
    if view not in VIEWS:
        raise ValueError(f"view must be one of {VIEWS}")
    plan: EnergyPlan | None = getattr(app, "_display_plan", None) or getattr(
        getattr(app, "_control_loop", None), "_active_plan", None
    )
    default_id = app._cfg.default_tariff_id
    own = _own_tariffs(app)
    # A power charge: Home draws everything through the meter, the grid at the bottom.
    meter = bool(getattr(app, "_power_charges", None))
    out: dict[str, Any] = {
        "device_id": None,
        "view": view,
        "now": _iso(now),
        "start": None,
        "end": None,
        "plan_end": None,
        "outlook_end": None,
        "derived": False,
        "tariff": {"id": default_id, "label": _tariff_label(app, default_id), "variable": _variable_price(app)},
        "tariffs": [
            {"id": default_id, "label": _tariff_label(app, default_id), "default": True,
             "variable": _variable_price(app), "devices": []},
            *({"id": tid, "label": _tariff_label(app, tid), "default": False, "variable": _is_variable(app, tid),
               "devices": [_device_label(app, d) for d in ids]} for tid, ids in own.items()),
        ],
        "band": None,
        "car_targets": [],
        "car_charge_limit_pct": None,
        # The cars that are not plugged in: when each is expected, or why not.
        "expected_cars": _expected_cars(app),
        "columns": [],
        "segments": [],
    }

    if view == "long":
        today = now.astimezone(site_zone()).date()
        first = today - timedelta(days=LONG_DAYS - 1)
        begin, end = _local_midnight(first), _local_midnight(today + timedelta(days=1))
        days: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for b, hours in await _measured(app, begin, now, _floor(now - _RECENT, _HOUR)):
            day = days[datetime.fromisoformat(b["t"]).astimezone(site_zone()).date()]
            day["solar_kwh"] += b["solar_kw"] * hours
            for p in _PURPOSES:
                day[f"{p}_kwh"] += b["purposes_kw"].get(p, 0.0) * hours
            day["charge_kwh"] += max(b.get("battery_kw") or 0.0, 0.0) * hours
            day["discharge_kwh"] += max(-(b.get("battery_kw") or 0.0), 0.0) * hours
            day["import_kwh"] += (b.get("import_kw") or 0.0) * hours
            day["export_kwh"] += (b.get("export_kw") or 0.0) * hours
        rows = []
        for k in range(LONG_DAYS):
            d = first + timedelta(days=k)
            v = days.get(d)
            rows.append({"t": _iso(_local_midnight(d)),
                         **{c: (round(v[c], 3) if v is not None else None) for c in HOUSE_DAY_COLUMNS}})
        out.update(start=_iso(begin), end=_iso(end))
        out["segments"] = [{"kind": "past", "start": _iso(begin), "end": _iso(now), "step_minutes": 24 * 60,
                            "rows": rows}]
        return _finish_house(out, HOUSE_DAY_COLUMNS)

    short = view == "short"
    fine = _FINE if short else _HOUR
    begin = _floor(now - (SHORT_BACK if short else MID_BACK), fine)
    plan_step = timedelta(minutes=plan.step_minutes) if plan is not None else timedelta(minutes=15)
    flows_ahead = [f for f in (plan.flows if plan is not None else [])
                   if f.timestep + timedelta(hours=f.hours or plan_step / _HOUR) > now]
    plan_end: datetime | None = None
    if flows_ahead:
        last = flows_ahead[-1]
        plan_end = last.timestep + timedelta(hours=last.hours or plan_step / _HOUR)
    outlook = list(plan.outlook) if plan is not None and not short and plan_end is not None else []
    outlook_end = (outlook[-1].timestep + timedelta(hours=outlook[-1].hours or 1.0)) if outlook else None
    end = max(t for t in (now, plan_end, outlook_end) if t is not None)
    out.update(start=_iso(begin), end=_iso(end), plan_end=_iso(plan_end) if plan_end else None,
               outlook_end=_iso(outlook_end) if outlook_end else None)

    # ── past: the meters, split by /api/energy ──
    series = [(datetime.fromisoformat(r["t"]).astimezone(UTC), timedelta(hours=h), r)
              for r, h in await _measured(app, begin, now, begin if short else _floor(now - _RECENT, _HOUR))]

    def spans(value: Any) -> list[Span]:
        return [(t, t + bucket, value(r)) for t, bucket, r in series]

    past_grid = _grid(begin, now, fine)

    def on_past(points: list[Span], how: str = "mean") -> list[Any]:
        return _align(past_grid, now, points, how)

    past = _rows(
        past_grid,
        solar_kw=on_past(spans(lambda b: b["solar_kw"])),
        **{f"{p}_kw": on_past(spans(lambda b, p=p: b["purposes_kw"].get(p, 0.0))) for p in _PURPOSES},
        battery_kw=on_past(spans(lambda b: b.get("battery_kw"))),
        soc_pct=on_past(spans(lambda b: b.get("soc_pct")), "last"),
        import_kw=on_past(spans(lambda b: b.get("import_kw"))),
        export_kw=on_past(spans(lambda b: b.get("export_kw"))),
    )
    slots = await booked_slots(app, begin, now)
    paid = [(t := s["slot_start"].astimezone(UTC), t + _slot(s, plan_step), s["import_price"])
            for s in slots if s.get("import_price") is not None]
    _with_price(past, on_past(paid), "actual")
    own_prices = {tid: await _own_tariff_prices(app, tid, begin, now, end) for tid in own}
    _with_prices(past, {tid: on_past(p[0]) for tid, p in own_prices.items()})
    out["segments"].append({"kind": "past", "start": _iso(begin), "end": _iso(now),
                            "step_minutes": int(fine / timedelta(minutes=1)), "rows": past})

    if plan_end is None or plan is None:
        return _finish_house(out, HOUSE_COLUMNS)

    # ── plan: its flows and intents, the consumption from the forecast ──
    category = {d.device_id: d.category for d in app._registry.all()}
    capacity = {sc.device_id: sc.capacity_kwh for sc in getattr(app, "_storage_constraints", [])
                if sc.capacity_kwh}
    batteries = set(capacity) | {sc.device_id for sc in getattr(app, "_storage_constraints", [])}
    chargers = {i for i, c in category.items() if c == DeviceCategory.CHARGER}
    thermal = {i for i, c in category.items() if c == DeviceCategory.THERMAL_LOAD}
    consumption, heating = await _house_forecast(app, end - now)

    flow_spans = [(f.timestep, f.timestep + timedelta(hours=f.hours or plan_step / _HOUR), f) for f in flows_ahead]
    plan_starts = [f.timestep for f in flows_ahead]
    if short:
        plan_grid, plan_from = plan_starts, plan_starts[0]
    else:
        plan_from = _floor(plan_starts[0], _HOUR)
        plan_grid = _grid(plan_from, plan_end, _HOUR)

    def on_plan(points: Iterable[Span], how: str = "mean") -> list[Any]:
        return _align(plan_grid, plan_end, list(points), how)  # type: ignore[arg-type]

    by_step: dict[datetime, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    stored: dict[datetime, dict[str, float]] = defaultdict(dict)
    for i in plan.intents:
        if i.device_id in batteries:
            by_step[i.timestep]["battery"] += i.power_kw
            if i.stored_energy_kwh is not None:
                stored[i.timestep][i.device_id] = i.stored_energy_kwh
        elif i.device_id in chargers:
            by_step[i.timestep]["mobility"] += max(i.power_kw, 0.0)
        elif i.device_id in thermal:
            by_step[i.timestep]["thermal"] += max(i.power_kw, 0.0)
    total_capacity = sum(capacity.values())

    def soc_of(levels: dict[str, float]) -> float | None:
        if not total_capacity or set(capacity) - set(levels):
            return None
        return round(sum(levels[d] for d in capacity) / total_capacity * 100, 1)

    def step(key: str) -> list[Span]:
        return [(a, b, by_step.get(a, {}).get(key, 0.0)) for a, b, _f in flow_spans]

    total = on_plan(consumption) if consumption else [None] * len(plan_grid)
    heat_fc = on_plan(heating) if heating else [0.0] * len(plan_grid)
    load = on_plan([(a, b, f.load_kw) for a, b, f in flow_spans])
    thermal_kw = on_plan(step("thermal"))
    household, heating_kw = _split_consumption(total, heat_fc, load, thermal_kw)
    rows = _rows(
        plan_grid,
        solar_kw=on_plan([(a, b, f.pv_kw) for a, b, f in flow_spans]),
        household_kw=household,
        heating_cooling_kw=heating_kw,
        mobility_kw=on_plan(step("mobility")),
        battery_kw=on_plan(step("battery")),
        soc_pct=on_plan([(a, b, soc_of(stored[a])) for a, b, _f in flow_spans if a in stored], "last"),
        import_kw=on_plan([(a, b, f.grid_import_kw) for a, b, f in flow_spans]),
        export_kw=on_plan([(a, b, f.grid_export_kw) for a, b, f in flow_spans]),
    )
    flags: dict[datetime, bool] = getattr(app, "_last_price_estimated_by_ts", {}) or {}
    estimated = on_plan([(a, b, _estimated(flags, a)) for a, b, _f in flow_spans], "any")
    _with_price(rows, on_plan([(a, b, f.import_price) for a, b, f in flow_spans]),
                ["estimated" if e else "day_ahead" for e in estimated])
    _with_prices(rows, {tid: on_plan(p[1]) for tid, p in own_prices.items()})
    _with_cover(rows, meter)
    out["segments"].append({"kind": "plan", "start": _iso(plan_from), "end": _iso(plan_end),
                            "step_minutes": int(plan_step / timedelta(minutes=1)) if short else 60, "rows": rows})

    # ── outlook (mid): in its own steps ──
    if outlook:
        rows = []
        for f in outlook:
            hours_ = f.hours or 1.0
            stop = f.timestep + timedelta(hours=hours_)

            def at(points: list[Span], how: str = "mean", f: Any = f, stop: datetime = stop) -> Any:
                return _align([f.timestep], stop, points, how)[0]

            thermal_now = sum(max(kw, 0.0) for d, kw in f.device_kw.items() if d in thermal)
            hh, hc = _split_consumption([at(consumption) if consumption else None],
                                        [at(heating) if heating else 0.0], [f.load_kw], [thermal_now])
            battery_kw = (sum(kw for d, kw in f.device_kw.items() if d in batteries)
                          if any(d in batteries for d in f.device_kw) else f.storage_kw)
            mobility = (sum(max(kw, 0.0) for d, kw in f.device_kw.items() if d in chargers)
                        if any(d in chargers for d in f.device_kw) else sum(f.ev_kw.values()))
            row: dict[str, Any] = {
                "t": _iso(f.timestep), "hours": hours_, "solar_kw": f.pv_kw, "household_kw": hh[0],
                "heating_cooling_kw": hc[0], "mobility_kw": _r(mobility), "battery_kw": _r(battery_kw),
                "soc_pct": soc_of(f.stored_kwh), "import_kw": f.grid_import_kw, "export_kw": f.grid_export_kw,
            }
            _with_price([row], [f.import_price], "estimated")
            _with_prices([row], {tid: [at(p[1])] for tid, p in own_prices.items()})
            rows.append(row)
        _with_cover(rows, meter)
        out["segments"].append({"kind": "outlook", "start": _iso(outlook[0].timestep), "end": _iso(outlook_end),
                                "step_minutes": None, "rows": rows})
    _with_price_band(app, out)
    out["cover"] = _cover_ahead(out, now, plan_end, _cover_of)
    if meter:
        out["meter"] = _cover_ahead(out, now, plan_end, _meter_of)
    return _finish_house(out, HOUSE_COLUMNS)


def _cover_of(row: dict[str, Any]) -> Cover | None:
    return house_cover(row.get("solar_kw"), row.get("household_kw"),
                       row.get("heating_cooling_kw"), row.get("battery_kw"))


def _meter_of(row: dict[str, Any]) -> Cover | None:
    return meter_cover(row.get("solar_kw"), row.get("household_kw"), row.get("heating_cooling_kw"),
                       row.get("mobility_kw"), row.get("battery_kw"))


def _with_cover(rows: list[dict[str, Any]], meter: bool = False) -> None:
    """Each row ahead with the house's consumption by what covers it and,
    with a power charge (*meter*), everything through the meter by what
    covers it."""
    for row in rows:
        c = _cover_of(row)
        row.update(cover_solar_kw=_r(c.solar_kw) if c else None, cover_battery_kw=_r(c.battery_kw) if c else None,
                   cover_grid_kw=_r(c.grid_kw) if c else None, solar_left_kw=_r(c.solar_left_kw) if c else None)
        if meter:
            m = _meter_of(row)
            row.update(meter_solar_kw=_r(m.solar_kw) if m else None, meter_battery_kw=_r(m.battery_kw) if m else None,
                       meter_grid_kw=_r(m.grid_kw) if m else None, meter_left_kw=_r(m.solar_left_kw) if m else None)


def _cover_ahead(
    out: dict[str, Any], now: datetime, plan_end: datetime,
    cover_of: Callable[[dict[str, Any]], Cover | None],
) -> dict[str, Any]:
    """The shares solar, batteries and grid cover of the house's energy in
    the next ``COVER_HOURS`` (``core/house_cover.cover_shares``), over the
    rows of the plan and the outlook, with the window they are of."""
    end = now + timedelta(hours=COVER_HOURS)
    steps: list[tuple[datetime, datetime, Cover | None]] = []
    for seg in out["segments"]:
        if seg["kind"] == "past":
            continue
        rows = seg["rows"]
        for i, row in enumerate(rows):
            a = datetime.fromisoformat(row["t"])
            if row.get("hours"):
                b = a + timedelta(hours=row["hours"])
            elif i + 1 < len(rows):
                b = datetime.fromisoformat(rows[i + 1]["t"])
            else:
                b = datetime.fromisoformat(seg["end"]) if seg.get("end") else plan_end
            steps.append((a, b, cover_of(row)))
    return {"start": _iso(now), "end": _iso(end), **cover_shares(steps, now, end)}


async def _measured(app: Any, begin: datetime, now: datetime, cut: datetime) -> list[tuple[dict[str, Any], float]]:
    """The buckets of ``/api/energy`` in ``[begin, now)``, each with its
    length in hours: before *cut* as that answers them (hourly over long
    windows), from *cut* on in 5-minute buckets, since an hour is rolled up
    only when it is over."""
    cut = min(max(cut, begin), now)
    out: list[tuple[dict[str, Any], float]] = []
    for a, b in ((begin, cut), (cut, now)):
        if b > a:
            flows = await app._energy_flows(a, b)
            hours = (flows.get("bucket_minutes") or 5) / 60.0
            out += [(r, hours) for r in flows.get("series", [])]
    return out


def _split_consumption(
    total: Sequence[float | None], heating_forecast: Sequence[float | None],
    load: Sequence[float | None], thermal: Sequence[float | None],
) -> tuple[list[float | None], list[float | None]]:
    """The household and the heating and cooling ahead, per step: of the
    expected consumption (*total*; the plan's inflexible *load* less its
    planned *thermal* devices where there is no forecast) the part the
    heating consumers are expected to draw is heating, the rest household;
    the *thermal* devices the plan runs add to the heating."""
    household: list[float | None] = []
    heating: list[float | None] = []
    for tot, fc, ld, th in zip(total, heating_forecast, load, thermal, strict=True):
        planned = th or 0.0
        if tot is None:
            tot = None if ld is None else max(ld - planned, 0.0)
        if tot is None:
            household.append(None)
            heating.append(_r(planned) if planned else None)
            continue
        part = min(fc or 0.0, tot)
        household.append(_r(tot - part))
        heating.append(_r(part + planned))
    return household, heating


async def _house_forecast(app: Any, horizon: timedelta) -> tuple[list[Span], list[Span]]:
    """The expected consumption of the house (all consumption forecasts
    summed) and the part of it the heating and cooling consumers are
    expected to draw, as spans in kW."""
    summed: dict[datetime, float] = defaultdict(float)
    for p in (getattr(app, "_last_forecast_pts", None) or {}).get(ForecastQuantity.CONSUMPTION, []):
        summed[p.timestamp.astimezone(UTC)] += float(p.value)
    total = _by_gaps(list(summed.items()))
    heating: list[Span] = []
    specs = app._cfg.devices
    relations = getattr(app, "_device_relations", None)
    for device_id, provider in getattr(app, "_device_forecast_providers", {}).items():
        if getattr(provider, "quantity", None) != ForecastQuantity.CONSUMPTION or relations is None:
            continue
        if relations(specs.get(device_id)).get("purpose") != "heating_cooling":
            continue
        points = await _consumer_forecast(app, device_id, horizon)
        heating += points or []
    if not heating:
        return total, []
    # Several heating consumers: their sum per step of the total.
    stamps = sorted({a for a, _b, _v in heating} | {a for a, _b, _v in total})
    if not stamps:
        return total, []
    last = max(b for _a, b, _v in heating)
    grid = [t for t in stamps if t < last]
    summed_heating: list[Span] = []
    for k, t in enumerate(grid):
        stop = grid[k + 1] if k + 1 < len(grid) else last
        kw = sum(v for a, b, v in heating if a < stop and b > t and v is not None)
        summed_heating.append((t, stop, kw))
    return total, summed_heating


def _own_tariffs(app: Any) -> dict[str, list[str]]:
    """The tariffs loads are billed on apart from the house, with their devices."""
    consumers = getattr(app, "_secondary_consumers", None)
    return dict(consumers()) if consumers is not None else {}


def _device_label(app: Any, device_id: str) -> str:
    label = getattr(app, "_label", None)
    return label(device_id) if label is not None else device_id


def _with_prices(rows: list[dict[str, Any]], prices: dict[str, list[Any]]) -> None:
    """The price of each tariff of its own, per row (``prices``)."""
    if not prices:
        return
    for k, row in enumerate(rows):
        row["prices"] = {tid: v[k] for tid, v in prices.items() if v[k] is not None}


def _finish_house(out: dict[str, Any], columns: Sequence[str]) -> dict[str, Any]:
    """Name the columns of the house timeline that have a value somewhere."""
    rows = [r for s in out["segments"] for r in s["rows"]]
    out["columns"] = [c for c in columns if any(r.get(c) is not None for r in rows)]
    if "price" not in out["columns"]:
        for row in rows:
            row.pop("price", None)
            for key in _PRICE_META:
                row.pop(key, None)
    return out


_ACTIVITY = {
    "charge_from_grid": "charging",
    "charge_from_pv": "charging",
    "charge_phase2": "charging",
    "force_charging": "charging",
    "discharge": "giving",
    "grid_feed_in": "giving",
    "run": "running",
}


def display_activity(mode: str) -> str:
    """What a device does in a display mode: ``charging``, ``giving``
    (discharging or feeding in), ``running`` or ``off`` (idle, standby, no plan,
    disabled)."""
    return _ACTIVITY.get(mode, "off")


def next_change(steps_from_active: Sequence[Any], now: datetime) -> dict[str, Any] | None:
    """First upcoming step in which the device does something else than in the
    ACTIVE slot; a change of mode within one activity (grid to top-off, solar
    to grid) is not a change.

    ``steps_from_active[0]`` must be the currently active slot (greatest
    timestamp <= now), so the comparison is anchored to what the device does
    right now. Works with ControlIntent objects and plain step dicts (``mode``,
    ``ts``). Returns the mode of that step and the minutes until it starts.
    """
    if not steps_from_active:
        return None

    def mode(s: Any) -> str:
        return s["mode"] if isinstance(s, dict) else s.mode

    def ts(s: Any) -> datetime:
        return datetime.fromisoformat(s["ts"]) if isinstance(s, dict) else s.timestep

    current = display_activity(mode(steps_from_active[0]))
    for step in steps_from_active[1:]:
        if display_activity(mode(step)) != current:
            delta_min = int((ts(step) - now).total_seconds() / 60)
            return {"mode": mode(step), "in_minutes": max(0, delta_min)}
    return None


def planned_soc_at(plan: EnergyPlan | None, device_id: str | None, at: datetime) -> float | None:
    """The car's planned state of charge (%) at *at*: its level at the end of
    the plan slot that contains *at* (a deadline off the slot grid, 08:35 in
    quarter-hour slots, takes the level of the slot ending 08:45: the top-off
    stops at the deadline, so that is the level it reaches). ``None`` without a
    plan, a car or car levels, or when the plan ends before *at*."""
    if plan is None or not device_id:
        return None
    step = timedelta(minutes=plan.step_minutes)
    for f in plan.flows:
        end = f.timestep + (timedelta(hours=f.hours) if f.hours else step)
        if f.timestep < at <= end:
            level = f.ev_soc_pct.get(device_id)
            return None if level is None else round(level, 1)
    return None
