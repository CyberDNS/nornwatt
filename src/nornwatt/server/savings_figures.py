"""Savings figures as the API and MQTT show them.

Pure functions over stored savings slots: totals, the battery-wear component,
per-hour and per-bucket views, and the texts of the uncontrolled battery.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from ..core.models import StorageConstraints
from ..core.regional import site_zone
from ..core.savings import BATTERIES

# Shortest interval between two SoC pushes of one vehicle to its charger system.
# What a device does in the uncontrolled house of the savings accounting, as
# the Savings page says it next to the saving ("Without Nornwatt: …").
_BATTERY_BASELINE_TEXT = {
    "zone": "stores the PV surplus and covers the load at the meter it sits behind",
    "grid_connection": "stores the PV surplus and covers the load at the grid connection, "
                       "also loads on another tariff",
}


def _regulation_text(reg: Any) -> str:
    """What a battery leaves at its meter while regulating, for its baseline line."""
    if not reg:
        return ""
    parts = []
    if reg.discharge_import_w or reg.discharge_export_w:
        parts.append(f"covering the load {reg.discharge_import_w:.0f} W bought / "
                     f"{reg.discharge_export_w:.0f} W fed in")
    if reg.charge_import_w or reg.charge_export_w:
        parts.append(f"storing surplus {reg.charge_import_w:.0f} W bought / "
                     f"{reg.charge_export_w:.0f} W fed in")
    return "; like the real one it leaves a little at the meter (" + ", ".join(parts) + ")"


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _savings_totals(rows: list[dict]) -> dict[str, Any]:
    """Sum savings slots (see ``SqliteStorageBackend.query_savings_slots``)."""
    real = sum(r["real_cost"] for r in rows)
    uncontrolled = sum(r["uncontrolled_cost"] for r in rows)
    components: dict[str, float] = {}
    for r in rows:
        for key, value in (r.get("components") or {}).items():
            components[key] = components.get(key, 0.0) + value
    return {
        "real": uncontrolled - real,
        "uncontrolled_cost": uncontrolled,
        "real_cost": real,
        "uncontrolled_bill": sum(r["uncontrolled_bill"] for r in rows),
        "real_bill": sum(r["real_bill"] for r in rows),
        "ev_saving": sum(r["ev_saving"] for r in rows),
        "real_wear": sum(r.get("real_wear_eur", 0.0) for r in rows),
        "uncontrolled_wear": sum(r.get("uncontrolled_wear_eur", 0.0) for r in rows),
        "components": components,
        "hours": sum(r["hours"] for r in rows),
    }


#: Component key the battery wear had of its own in savings slots and totals,
#: before it became part of the batteries' saving.  Still in stored day-ahead
#: plans and in slots recorded then (``_fold_wear``).
WEAR_COMPONENT = "battery_wear"


def _fold_wear(components: Mapping[str, float] | None) -> dict[str, float] | None:
    """*components* with a wear component of its own added to the batteries'."""
    if components is None or WEAR_COMPONENT not in components:
        return dict(components) if components is not None else None
    out = {k: v for k, v in components.items() if k != WEAR_COMPONENT}
    out[BATTERIES] = out.get(BATTERIES, 0.0) + components[WEAR_COMPONENT]
    return out


def _with_battery_wear(rows: list[dict], batteries: list[StorageConstraints]) -> list[dict]:
    """Battery wear of both houses on every savings slot.

    Each kWh stored costs ``degradation_cost_per_kwh`` (purchase price ×
    share of capacity lost over the rated cycles ÷ (cycle life × capacity)),
    as in the planner (whose planning margin is no cost and is not here).  Slots recorded now carry it
    already (``detail["wear"]``): the wear goes into the battery's savings
    ledger with the energy and is in the cost of the slot that uses that
    energy (``core/savings``).  For those the row only says how much of its
    cost is wear (``real_wear_eur`` / ``uncontrolled_wear_eur``).

    Older slots (an older ``BASELINE_VERSION``, beyond the 5-minute history
    a recompute reaches) have no ledger to rebuild: their wear is added here,
    in the slot that charged.  Per slot and house the charged energy is the
    positive part of the measured (real) or simulated battery energy; it is
    split over the batteries whose stored energy rose in the slot (else by
    charge power) and stored with each battery's charge efficiency.  The wear
    is added to each house's cost; the difference is part of the
    ``batteries`` component of the saving (what the batteries saved, net of
    what cycling them cost).  Rows are returned as new dicts."""
    wear_of = {sc.device_id: sc for sc in batteries if sc.degradation_cost_per_kwh > 0}
    out: list[dict] = []
    prev: dict | None = None
    for row in rows:
        booked = (row.get("detail") or {}).get("wear")
        if isinstance(booked, Mapping):
            out.append({**row, "real_wear_eur": float(booked.get("real") or 0.0),
                        "uncontrolled_wear_eur": float(booked.get("uncontrolled") or 0.0)})
            prev = row
            continue
        if not wear_of:
            out.append(row)
            prev = row
            continue
        detail = row.get("stored_detail") or {}
        prev_detail = (prev or {}).get("stored_detail") or {}
        wear: dict[str, float] = {}
        for house, key in (("real", "real_battery_kwh"), ("uncontrolled", "uncontrolled_battery_kwh")):
            charged = max(0.0, float(row.get(key) or 0.0))
            if charged <= 0:
                wear[house] = 0.0
                continue
            now_kwh, before = detail.get(house) or {}, prev_detail.get(house) or {}
            rise = {b: max(0.0, now_kwh.get(b, 0.0) - before.get(b, now_kwh.get(b, 0.0)))
                    for b in now_kwh if b in wear_of}
            if sum(rise.values()) <= 1e-9:
                rise = {b: sc.max_charge_kw for b, sc in wear_of.items()}
            total = sum(rise.values()) or 1.0
            wear[house] = sum(
                charged * share / total * wear_of[b].charge_efficiency * wear_of[b].degradation_cost_per_kwh
                for b, share in rise.items()
            )
        new = dict(row)
        if wear["real"] or wear["uncontrolled"]:
            new["real_cost"] = row["real_cost"] + wear["real"]
            new["uncontrolled_cost"] = row["uncontrolled_cost"] + wear["uncontrolled"]
            if "saving" in row:
                new["saving"] = row["saving"] + wear["uncontrolled"] - wear["real"]
            components = dict(row.get("components") or {})
            components[BATTERIES] = components.get(BATTERIES, 0.0) + wear["uncontrolled"] - wear["real"]
            new["components"] = components
        new["real_wear_eur"] = wear["real"]
        new["uncontrolled_wear_eur"] = wear["uncontrolled"]
        out.append(new)
        prev = row
    return out


def _per_hour(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Timeline points (``start``, ``end``, ``saved``, ``price``, ``held``)
    taken together per local hour: the saved line and what is held at its
    end, the mean price."""
    out: list[dict[str, Any]] = []
    prices: list[float] = []
    for p in points:
        hour = _bucket_start(p["start"], "hour")
        if out and out[-1]["hour"] == hour:
            q = out[-1]
        else:
            q = {"hour": hour}
            out.append(q)
            prices = []
        if p["price"] is not None:
            prices.append(p["price"])
        q.update(start=hour, end=p["end"], saved=p["saved"], held=p["held"],
                 price=sum(prices) / len(prices) if prices else None)
    for q in out:
        del q["hour"]
    return out


_BUCKETS = ("hour", "day", "week")
_SLOT_DETAIL_MAX_HOURS = 72


def _bucket_start(ts: datetime, bucket: str) -> datetime:
    """Local start of the hour / day / week (Monday) *ts* falls into."""
    local = ts.astimezone(site_zone())
    if bucket == "hour":
        return local.replace(minute=0, second=0, microsecond=0)
    day = local.date()
    if bucket == "week":
        day -= timedelta(days=day.weekday())
    # The midnight of the site zone (ZoneInfo keeps it right across DST changes).
    return datetime(day.year, day.month, day.day, tzinfo=site_zone())
