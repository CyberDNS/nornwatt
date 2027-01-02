"""Savings and the battery ledger.

Routes of the HTTP API, mounted by ``Application._build_api``.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ..core.savings import (
    NOT_MEASURED,
    open_by_kind,
    open_total,
    saved_curve,
    saved_series,
    saved_share,
    window_start,
)
from ..core.savings.bridge import bill_bridge
from ..core.timeutil import as_utc
from .savings_figures import (
    _BUCKETS,
    _SLOT_DETAIL_MAX_HOURS,
    _bucket_start,
    _savings_totals,
    _with_battery_wear,
)

if TYPE_CHECKING:
    from . import Application


class ProfileBody(BaseModel):
    """A new user comparison profile (core/savings/profiles)."""

    name: str = ""
    entity_id: str = ""
    settings: dict[str, Any] = {}


def mount_savings_api(api: FastAPI, app: Application) -> None:
    """Savings and the battery ledger."""

    @api.get("/api/savings")
    async def get_savings(
        hours: float = 24.0 * 30, bucket: str | None = None, days: int | None = None,
        profile: int | None = None,
    ) -> dict:
        """Savings against the simulated uncontrolled house of comparison
        profile *profile* (default: the first user profile) over the
        last *days* local calendar days (today included), or else the
        rolling window of the last *hours*, totalled and per *bucket*
        (``hour`` / ``day`` / ``week``, local time; default by window
        length).  Also the energy still stored in both houses and the
        all-time totals.  All values in the installation's currency.

        ``totals.saved``: the settled saving (``real``: neutral holding,
        completed comparisons only); ``totals.open`` / ``open_by_kind``:
        held for later at the end: what one house has already paid for
        energy it still holds beyond the other house, not booked yet
        (``core.savings.held_money``, never part of the saved figure).  ``figures``: the
        saved figure of today, the last 3 and 7 days;
        ``window``: that figure (with ``by_group``) for *days*, with what
        the window cost the uncontrolled house (``cost``), the saving's
        ``share`` of it (None while that cost is zero or below) and the
        ``curve`` of how it added up (``[{date, saved}]``, the settled
        saving from the window's start to the end of each local day)."""
        end = datetime.now(timezone.utc)
        if days is not None:
            days = max(1, min(days, 3660))
            start = window_start(days, end)
            hours = (end - start).total_seconds() / 3600.0
        else:
            start = end - timedelta(hours=max(0.25, hours))
        if bucket is None:
            bucket = "hour" if hours <= 72 else "day" if hours <= 24 * 31 else "week"
        if bucket not in _BUCKETS:
            raise HTTPException(status_code=400, detail=f"bucket must be one of {_BUCKETS}")
        pid = app._profile_id(profile)
        all_rows = await app._saved_rows(end, pid)
        first = next(
            (i for i, r in enumerate(all_rows) if r["slot_start"] >= start), len(all_rows)
        )
        rows = all_rows[first:]
        by_bucket: dict[datetime, list[int]] = defaultdict(list)
        for i, row in enumerate(rows, start=first):
            by_bucket[_bucket_start(row["slot_start"], bucket)].append(i)
        window = saved_series(all_rows, start, app._savings.step_minutes)
        held_now = rows[-1].get("held") if rows else None
        figures = app._saved_figures(all_rows, end, pid=pid)
        shown = (app._saved_figures(all_rows, end, pid=pid, windows=(days,))[0]
                 if days is not None else None)
        if shown is not None:
            # What the window cost the house without Nornwatt, the saving's
            # share of it and how the saving added up day by day (Home).
            shown = {**shown, **saved_share(all_rows, start, shown["saved"]),
                     "curve": (saved_curve(all_rows, start, app._savings.step_minutes)
                               if shown["saved"] is not None else [])}
        measured = (shown or {}).get("state") != NOT_MEASURED if days is not None else bool(rows)
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "bucket": bucket,
            "totals": {**_savings_totals(rows), "saved": window["saved"] if measured else None,
                       "open": open_total(held_now),
                       "open_by_kind": open_by_kind(held_now)},
            # Each with its measurement state (core/savings.measurement):
            # a figure nothing was measured for is None.
            "figures": figures,
            # The same figure for the requested *days* (None: a rolling
            # window of hours has none): what the Savings page's table shows.
            "window": shown,
            "buckets": [
                {"start": b.isoformat(), **_savings_totals([all_rows[i] for i in idx])}
                for b, idx in sorted(by_bucket.items())
            ],
            "all_time": _savings_totals(all_rows),
            # Realized and planned, per local day: today and the days the
            # plan reaches.  A planned saving is a forecast and in no total.
            "days": await app._savings_days(all_rows, end, pid),
            # Slots recomputed after a change of the baseline (None: none).
            "recomputed": app._tracker_of(pid).state.rebuilt,
            "planned": app._planned_of(pid),
            "groups": app._savings_groups(pid),
            # The comparison profile these figures are of, and since when
            # it has slots (before that: no data for it).
            "profile": pid,
            "since": all_rows[0]["slot_start"].isoformat() if all_rows else None,
            # Observe mode: of the first user profile only.
            "projected": (await app._projected_savings_summary(start)
                          if pid == app._primary_profile() else None),
            # Per-slot detail (what batteries and cars did in both
            # houses) for windows short enough to chart it.
            "slots": [
                {**row, "slot_start": row["slot_start"].isoformat()} for row in rows
            ] if hours <= _SLOT_DETAIL_MAX_HOURS else None,
        }

    @api.get("/api/savings/timeline")
    async def get_savings_timeline(
        days: int = 7, groups: str | None = None, profile: int | None = None,
    ) -> dict:
        """The savings timeline of the last *days* local days (today
        included) and the active plan: see ``_savings_timeline``.
        *groups*: comma-separated savings group ids (default: all);
        *profile*: the comparison profile (default: the first user one)."""
        ids = {g.strip() for g in (groups or "").split(",") if g.strip()} or None
        return await app._savings_timeline(
            max(1, min(days, 366)), ids, app._profile_id(profile))

    @api.get("/api/savings/levels")
    async def get_savings_levels(days: int = 7) -> dict:
        """What each built-in level brought over the last *days* local
        days (today included): per step between neighbouring levels its
        settled saving since the start, adding up to the saving against
        "No PV/battery"; see ``_level_figures``.  Independent of the
        profile shown."""
        return await app._level_figures(max(1, min(days, 366)))

    @api.get("/api/savings/profiles")
    async def get_savings_profiles() -> dict:
        """Every comparison profile: its name, kind (``builtin`` /
        ``user``), Home Assistant entities, what each device does in it
        and since when it has data; ``default``: the one shown unless
        another is chosen.  Also what a new user profile can choose."""
        return await app._profiles_json()

    @api.post("/api/savings/profiles")
    async def post_savings_profile(body: ProfileBody) -> dict:
        """Save a new user profile (``name``, ``entity_id``,
        ``settings``).  Profiles cannot be edited: a changed profile is
        saved as a new one, the old one stays until it is deleted."""
        try:
            return await app.create_profile(body.name, body.entity_id, body.settings)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @api.delete("/api/savings/profiles/{profile_id}")
    async def delete_savings_profile(profile_id: int) -> dict:
        """Delete a user profile with its recorded slots and entities."""
        try:
            await app.delete_profile(profile_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"no profile {profile_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"deleted": profile_id}

    @api.get("/api/savings/slots")
    async def get_savings_slots(
        start: datetime, end: datetime | None = None, profile: int | None = None,
    ) -> dict:
        """Every savings slot of comparison profile *profile* (default:
        the first user profile) in ``[start, end)``: ledger-based cost of
        the real and the uncontrolled house, both grid bills and the car
        part (in the installation's currency).  Naive times are read as UTC; *end* defaults to now."""
        start = as_utc(start)
        end = as_utc(end) if end is not None else datetime.now(timezone.utc)
        if end - start > timedelta(days=31):
            raise HTTPException(status_code=400, detail="window is limited to 31 days")
        pid = app._profile_id(profile)
        all_rows = await app._storage.query_savings_slots(
            datetime.min.replace(tzinfo=UTC), end, profile=pid
        )
        all_rows = _with_battery_wear(all_rows, app._savings.batteries)
        rows = [r for r in all_rows if r["slot_start"] >= start]
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "profile": pid,
            "totals": _savings_totals(rows),
            "slots": [{**r, "slot_start": r["slot_start"].isoformat()} for r in rows],
        }

    @api.get("/api/savings/bridge")
    async def get_savings_bridge(
        start: datetime | None = None, end: datetime | None = None, profile: int | None = None,
    ) -> dict:
        """How the saving and the two grid bills fit together
        (``core/savings/bridge``), for support: all time and, given
        *start*, for ``[start, end)``.  The last recompute of the
        recorded slots as ``recomputed``."""
        end = as_utc(end) if end is not None else datetime.now(UTC)
        pid = app._profile_id(profile)
        rows = _with_battery_wear(
            await app._storage.query_savings_slots(
                datetime.min.replace(tzinfo=UTC), end, profile=pid),
            app._savings.batteries,
        )
        out: dict[str, Any] = {"all_time": bill_bridge(rows).to_dict()}
        if start is not None:
            start = as_utc(start)
            first = next((i for i, r in enumerate(rows) if r["slot_start"] >= start), len(rows))
            out["window"] = {
                "start": start.isoformat(), "end": end.isoformat(),
                **bill_bridge(rows[first:], rows[first - 1] if first > 0 else None).to_dict(),
            }
        out["recomputed"] = app._tracker_of(pid).state.rebuilt
        return out

    @api.get("/api/ledger")
    async def get_ledger() -> list:
        """Stored energy per battery and its two prices: the planner's
        value of a stored kWh (``cost_basis_eur_per_kwh``: starts from
        what was paid and follows the cheapest price the battery could be
        refilled at, ``core/control/ledger``) and what the energy in it really
        cost to store (``paid_eur_per_kwh``: the savings accounting's
        ledger, which is what a used kWh is charged with there, battery
        wear included).  ``wear_eur_per_kwh`` is the battery's wear per
        stored kWh (the share of capacity lost over the rated cycles);
        ``trade_margin_eur_per_kwh`` what a grid trade must gain per
        stored kWh beyond losses and wear before it is planned, a hurdle
        of the plan and no cost."""
        app._sync_ledger_stored_energy_from_soc()
        return app._ledger_rows()

    @api.post("/api/ledger/set_basis")
    async def set_ledger_basis(
        device_id: str,
        cost_basis_per_kwh: float,
    ) -> dict:
        """Override battery ledger basis from the UI and persist it (in the
        installation's currency per kWh)."""
        cost_basis_eur_per_kwh = cost_basis_per_kwh
        if cost_basis_eur_per_kwh < 0.0:
            raise HTTPException(status_code=400, detail="cost_basis_per_kwh must be >= 0")

        sc = next((x for x in app._storage_constraints if x.device_id == device_id), None)
        if sc is None:
            raise HTTPException(status_code=404, detail=f"unknown storage device: {device_id}")

        # Keep stored energy aligned with live SoC before overriding basis.
        app._sync_ledger_stored_energy_from_soc()
        stored = float(app._ledger.stored_energy(device_id) or 0.0)
        app._ledger.initialise(
            device_id,
            stored_energy_kwh=stored,
            cost_basis_eur_per_kwh=float(cost_basis_eur_per_kwh),
        )

        now = datetime.now(timezone.utc)
        await app._storage.save_ledger_state(
            device_id,
            cost_basis=float(cost_basis_eur_per_kwh),
            stored_energy_kwh=stored,
        )
        await app._storage.append_ledger_history(
            device_id,
            cost_basis=float(cost_basis_eur_per_kwh),
            stored_energy_kwh=stored,
            timestamp=now,
        )

        return {
            "device_id": device_id,
            "cost_basis_eur_per_kwh": float(cost_basis_eur_per_kwh),
            "stored_energy_kwh": stored,
            "updated_at": now.isoformat(),
        }
