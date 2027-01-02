"""Figures over stored savings slots: open money, saved series and windows, the planned saving."""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from datetime import datetime, timedelta
from typing import Any, Mapping, Sequence

from ..models import StorageConstraints
from ..regional import site_zone
from ..timeutil import local_midnight_utc as _local_midnight
from .samples import SavingsSlot


def mean_price(prices: Sequence[tuple[float, float]]) -> float | None:
    """Mean of ``(price, hours)`` weighted by the hours; None without any."""
    hours = sum(h for _p, h in prices)
    return sum(p * h for p, h in prices) / hours if hours > 0 else None


HELD_EMPTY_KWH = 1e-3
HELD_EMPTY_EUR = 5e-3
"""Below these (kWh, and € open) a ``held`` entry holds nothing."""

def held_money(paid_eur: float, set_aside_eur: float) -> float:
    """What a house has already paid for the energy it holds beyond the
    other house (€, real minus uncontrolled): the one rule of every
    held-for-later figure.  For the batteries *paid_eur* is what the usable
    energy held beyond the other house cost to store, without wear (no money
    paid), and *set_aside_eur* the cost difference set aside while one house
    used stored energy the other still holds (the other house bought from
    the grid instead); for a car or a device everything paid is set aside
    (*paid_eur* 0)."""
    return paid_eur + set_aside_eur


def held_eur(entry: Mapping[str, Any]) -> float:
    """What is shown as held for later for a ``held`` entry (``held_money``):
    its ``held_eur``; a slot recorded before it was: the batteries' cost and
    money set aside (their wear included), a car's or device's open money or
    else its cost."""
    if entry.get("held_eur") is not None:
        return float(entry["held_eur"])
    if entry.get("kind") == "batteries":
        return held_money(float(entry.get("cost_eur") or 0.0), float(entry.get("open_eur") or 0.0))
    return float(entry.get("open_eur", entry.get("cost_eur")) or 0.0)


KINDS = ("batteries", "car", "device")
"""Kinds of ``held`` entries, one held-for-later lane each."""


def _group_of(key: str, entry: Mapping[str, Any]) -> str:
    """The savings group of a ``held`` entry: its ``group`` (a car by its
    charger, set by the server), else its key."""
    return str(entry.get("group") or key)


def open_by_group(
    held: Mapping[str, Mapping[str, Any]] | None, groups: AbstractSet[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """What waits at the end of a slot, per savings group (of *groups* when
    given) from its ``held``::

        {group: {"kind", "open": held for later (€, ``held_eur``), "kwh",
                 "cost_eur", "set_aside": the part of the cost difference not
                 booked yet (``open_eur``), "delta": device unit or None,
                 "since": ISO or None,
                 "entries": {key: same, for one car or device}}}

    ``open`` is the figure every view shows as held for later: what one
    house has already paid for the energy it holds beyond the other
    (``held_money``).  A slot without ``held`` holds nothing."""
    out: dict[str, dict[str, Any]] = {}
    for key, e in (held or {}).items():
        gid = _group_of(key, e)
        if groups is not None and gid not in groups:
            continue
        one = {"kind": e.get("kind"), "open": held_eur(e),
               "kwh": float(e.get("kwh") or 0.0), "cost_eur": float(e.get("cost_eur") or 0.0),
               "set_aside": float(e.get("open_eur") or 0.0),
               "delta": e.get("delta"), "since": e.get("since")}
        g = out.setdefault(gid, {**one, "open": 0.0, "kwh": 0.0, "cost_eur": 0.0,
                                 "set_aside": 0.0, "delta": None, "since": None, "entries": {}})
        g["entries"][key] = one
        for field_ in ("open", "kwh", "cost_eur", "set_aside"):
            g[field_] += one[field_]
        if one["delta"] is not None:
            g["delta"] = (g["delta"] or 0.0) + float(one["delta"])
        if one["since"] and (g["since"] is None or one["since"] < g["since"]):
            g["since"] = one["since"]
    return out


def open_by_kind(
    held: Mapping[str, Mapping[str, Any]] | None, groups: AbstractSet[str] | None = None,
) -> dict[str, float]:
    """Held for later (€, ``open_by_group``) per kind (``KINDS``) at the end
    of a slot."""
    out = dict.fromkeys(KINDS, 0.0)
    for g in open_by_group(held, groups).values():
        if g["kind"] in out:
            out[g["kind"]] += g["open"]
    return out


def open_total(
    held: Mapping[str, Mapping[str, Any]] | None, groups: AbstractSet[str] | None = None,
) -> float:
    """All held for later (€, ``open_by_group``) at the end of a slot, of
    *groups* when given."""
    return sum(g["open"] for g in open_by_group(held, groups).values())


def _booked(row: Mapping[str, Any], groups: AbstractSet[str] | None) -> float:
    """The settled saving of a slot row, of *groups* when given."""
    if groups is None:
        return float(row.get("saving", row["uncontrolled_cost"] - row["real_cost"]))
    return sum(v for k, v in (row.get("components") or {}).items() if k in groups)


def window_start(days: int, now: datetime) -> datetime:
    """Start of the window of *days* local calendar days, today included."""
    return _local_midnight(now.astimezone(site_zone()).date() - timedelta(days=max(1, days) - 1))


def saved_series(
    rows: Sequence[Mapping[str, Any]],
    start: datetime,
    step_minutes: int = 15,
    groups: AbstractSet[str] | None = None,
) -> dict[str, Any]:
    """The **saved** figure of the window from *start* on, slot by slot:
    the settled saving booked in each slot (neutral holding: completed pairs
    only, see the module docstring), and what is open at its end.

    *rows*: savings slots oldest first (``query_savings_slots``, wear added),
    each with ``slot_start``, ``saving``, ``components`` and ``held``.
    *groups*: only these groups (component keys, ``held`` entries by their
    ``group``)::

        {"saved": €, "open_start": €, "open_end": €,
         "points": [{"start", "end", "booked", "saved", "open"}],
         "days": [{"date", "saved", "open_end"}]}          # local days
    """
    step = timedelta(minutes=step_minutes)
    open_start = 0.0
    points: list[dict[str, Any]] = []
    saved = 0.0
    for row in rows:
        if row["slot_start"] < start:
            open_start = open_total(row.get("held"), groups)
            continue
        booked = _booked(row, groups)
        saved += booked
        points.append({"start": row["slot_start"], "end": row["slot_start"] + step,
                       "booked": booked, "saved": saved,
                       "open": open_total(row.get("held"), groups)})
    days: dict[str, dict[str, Any]] = {}
    for p in points:
        key = p["start"].astimezone(site_zone()).date().isoformat()
        day = days.setdefault(key, {"date": key, "saved": 0.0, "open_end": 0.0})
        day["saved"] += p["booked"]
        day["open_end"] = p["open"]
    return {
        "saved": saved,
        "open_start": open_start,
        "open_end": points[-1]["open"] if points else open_start,
        "points": points,
        "days": list(days.values()),
    }


NOT_MEASURED, MEASURING, MEASURED = "not_measured", "measuring", "measured"
"""Whether a saved figure has a measurement behind it (``measurement``)."""

MEASURING_FOR = timedelta(days=1)
"""How long a profile's figures read "measuring" after its first slot: less
than one whole day of it says too little to stand as a result."""


def _groups_in(row: Mapping[str, Any]) -> set[str]:
    """The savings groups a slot row has a record of: what it booked, what is
    held at its end, and the cars and devices it measured."""
    detail = row.get("detail") or {}
    return ({*(row.get("components") or {})}
            | {_group_of(k, e) for k, e in (row.get("held") or {}).items()}
            | {*(detail.get("evs") or {})} | {*(detail.get("devices") or {})})


def measurement(
    rows: Sequence[Mapping[str, Any]],
    start: datetime,
    now: datetime,
    groups: AbstractSet[str] | None = None,
    since: datetime | None = None,
) -> dict[str, Any]:
    """Whether the saved figure of the window from *start* to *now* (of
    *groups* when given) has a measurement behind it::

        {"state": NOT_MEASURED | MEASURING | MEASURED, "since": ISO or None}

    *rows*: the profile's savings slots oldest first, from its first one
    (else *since* gives that first slot).  ``not_measured``: the window has
    no slot of the profile, or the groups have no record up to its end (a
    device added later, a car that never charged): the figure has no
    amount.  ``measuring``: the profile's first slot is less than
    ``MEASURING_FOR`` before *now*.  ``since``: the profile's first slot."""
    first = since if since is not None else (rows[0]["slot_start"] if rows else None)
    out = {"state": NOT_MEASURED, "since": first.isoformat() if first is not None else None}
    if not any(start <= r["slot_start"] < now for r in rows):
        return out
    if groups is not None and not any(
            _groups_in(r) & groups for r in rows if r["slot_start"] < now):
        return out
    out["state"] = MEASURING if first is not None and now - first < MEASURING_FOR else MEASURED
    return out


SAVED_WINDOWS = (1, 3, 7)
"""The windows of local days the saved figure is given for (today, 3, 7)."""


def saved_figures(
    rows: Sequence[Mapping[str, Any]],
    now: datetime,
    ids: Sequence[str],
    step_minutes: int = 15,
    groups: AbstractSet[str] | None = None,
    windows: Sequence[int] = SAVED_WINDOWS,
) -> list[dict[str, Any]]:
    """The saved figure of each window of local days (*windows*: today, the
    last 3, the last 7), for all groups or *groups*; *ids*: the groups to
    give ``by_group`` for (with ``power_charges`` and any component the
    window books).  The one place the figures are summed::

        {"days", "start", "saved": settled € or None,
         "state", "since",                       # measurement()
         "open": € open now, "open_by_kind": {kind: €},
         "held_by_group": {group: open_by_group entry},
         "by_group": {group: settled € or None},
         "group_states": {group: measurement() state}}

    ``saved`` is the sum of ``by_group``; the open money is not part of it
    (shown next to it, never added).  A figure without a measurement behind
    it (``NOT_MEASURED``) is None, not 0."""
    held = rows[-1].get("held") if rows else None
    held_now = open_by_group(held, groups)
    out = []
    for days in windows:
        start = window_start(days, now)
        seen = {k for r in rows if r["slot_start"] >= start for k in (r.get("components") or {})}
        names = sorted(set(ids) | (seen if groups is None else seen & set(groups)))
        states = {gid: measurement(rows, start, now, {gid})["state"] for gid in names}
        by_group = {gid: (saved_series(rows, start, step_minutes, {gid})["saved"]
                          if states[gid] != NOT_MEASURED else None) for gid in names}
        state = measurement(rows, start, now, groups)
        out.append({
            "days": days, "start": start.isoformat(), **state,
            "saved": (saved_series(rows, start, step_minutes, groups)["saved"]
                      if state["state"] != NOT_MEASURED else None),
            "open": sum(g["open"] for g in held_now.values()),
            "open_by_kind": open_by_kind(held, groups),
            "held_by_group": {gid: {k: v for k, v in g.items() if k != "entries"}
                              for gid, g in held_now.items()},
            "by_group": by_group,
            "group_states": states,
        })
    return out


def saved_share(
    rows: Sequence[Mapping[str, Any]], start: datetime, saved: float | None,
) -> dict[str, Any]:
    """What the window from *start* on cost the uncontrolled house (its
    ledger-based cost, wear included: what the real house would have paid
    without Nornwatt) and the settled saving *saved* as a share of it::

        {"cost": € or None, "share": 0..1 or None}

    No share without a saved figure or while that cost is zero or below
    (a house that earns more than it pays has no cost to take a share of)."""
    inside = [r for r in rows if r["slot_start"] >= start]
    cost = sum(float(r["uncontrolled_cost"]) for r in inside) if inside else None
    share = saved / cost if saved is not None and cost is not None and cost > 0 else None
    return {"cost": cost, "share": share}


def saved_curve(
    rows: Sequence[Mapping[str, Any]], start: datetime, step_minutes: int = 15,
    groups: AbstractSet[str] | None = None,
) -> list[dict[str, Any]]:
    """How the saved figure of the window from *start* on added up: per
    local day with a record, the settled saving from *start* to the day's
    end (``saved_series``)::

        [{"date": ISO date, "saved": €}]

    Its last value is the window's saved figure."""
    out: list[dict[str, Any]] = []
    total = 0.0
    for day in saved_series(rows, start, step_minutes, groups)["days"]:
        total += day["saved"]
        out.append({"date": day["date"], "saved": round(total, 4)})
    return out


def saved_days(
    rows: Sequence[Mapping[str, Any]],
    start: datetime,
    ids: Sequence[str],
    step_minutes: int = 15,
) -> dict[str, dict[str, Any]]:
    """Per local day (ISO date) from *start* on: the settled saving and the
    open money at its end, in total and per group of *ids*::

        {date: {"saved", "open", "components": {group: {"saved", "open"}}}}
    """
    out: dict[str, dict[str, Any]] = {}
    for d in saved_series(rows, start, step_minutes)["days"]:
        out[d["date"]] = {"saved": d["saved"], "open": d["open_end"], "components": {}}
    for gid in ids:
        for d in saved_series(rows, start, step_minutes, {gid})["days"]:
            out[d["date"]]["components"][gid] = {"saved": d["saved"], "open": d["open_end"]}
    return out


def planned_saving(
    slots: Sequence[SavingsSlot],
    batteries: Sequence[StorageConstraints],
    stored_values: Mapping[str, float],
    ev_ahead: Mapping[str, tuple[float, float]] | None = None,
    ev_values: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Sum the slots of ``SavingsTracker.forecast`` to the planned saving.

    *stored_values*: what the plan holds a stored kWh of each battery to be
    worth at its end (€/kWh stored).  Returns::

        {"start", "end",                  # ISO, of the slots
         "days": [{"date", "planned", "hours", "components", "wear"}],   # local days
         "stored_at_end": €,              # energy the real house still holds
                                          # beyond the uncontrolled one then
         "total": €}                      # the days and stored_at_end

    Battery wear (each kWh stored costs ``degradation_cost_per_kwh``) is a
    cost in both houses, booked as in the realized saving when the stored
    energy is used: part of the ``batteries`` component, and ``wear`` says
    how much of it (uncontrolled minus real).  ``stored_at_end`` counts
    usable energy (above the minimum SoC) at its value minus what it cost to
    store (its ledger share, wear included), real minus uncontrolled.  A car with a value in *ev_values* (€/kWh at the
    wall: what charging later is expected to cost, ``core/ev/driving_habits``)
    adds the energy it got beyond the uncontrolled car, *ev_ahead*
    ``(kWh, €)`` from ``SavingsTracker.forecast``, at that value minus its cost.
    """
    by_id = {sc.device_id: sc for sc in batteries}
    days: dict[str, dict[str, Any]] = {}
    for slot in slots:
        day = days.setdefault(
            slot.start.astimezone(site_zone()).date().isoformat(),
            {"planned": 0.0, "hours": 0.0, "components": {}, "wear": 0.0},
        )
        day["wear"] += slot.uncontrolled_wear - slot.real_wear
        day["planned"] += slot.saving
        day["hours"] += slot.hours
        for key, value in slot.components.items():
            day["components"][key] = day["components"].get(key, 0.0) + value

    stored_at_end = 0.0
    if slots:
        last = slots[-1]
        for kwh_by, value_by, sign in (
            (last.real_stored, last.real_stored_value, 1.0),
            (last.uncontrolled_stored, last.uncontrolled_stored_value, -1.0),
        ):
            for device_id, kwh in kwh_by.items():
                sc = by_id.get(device_id)
                if sc is None or kwh <= 1e-9 or device_id not in stored_values:
                    continue
                usable = max(0.0, kwh - sc.capacity_kwh * sc.min_soc_pct / 100.0)
                avg_cost = value_by.get(device_id, 0.0) / kwh
                stored_at_end += sign * usable * (stored_values[device_id] - avg_cost)
    for vehicle_id, (kwh, cost) in (ev_ahead or {}).items():
        value = (ev_values or {}).get(vehicle_id)
        if value is not None and kwh > 0:
            stored_at_end += kwh * value - cost
    rows = [{"date": date, **values} for date, values in sorted(days.items())]
    return {
        "start": slots[0].start.isoformat() if slots else None,
        "end": (slots[-1].start + timedelta(hours=slots[-1].hours)).isoformat() if slots else None,
        "days": rows,
        "stored_at_end": stored_at_end,
        "total": sum(r["planned"] for r in rows) + stored_at_end,
    }


def day_ahead_window_end(now: datetime, lead: timedelta) -> datetime:
    """End (exclusive) of the local day a plan made at *now* plans ahead for.

    Within *lead* before local midnight this is the end of the coming day;
    otherwise the end of the current day.
    """
    day = (now + lead).astimezone(site_zone()).date() + timedelta(days=1)
    return _local_midnight(day)
