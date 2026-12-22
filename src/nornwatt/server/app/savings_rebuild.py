"""Rebuilding stored savings slots from recorded history.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from ...core.power_charge import POWER_COMPONENT
from ...core.regional import site_zone
from ...core.savings import (
    BASELINE_VERSION,
    PROFILE_REPAIR,
    DeviceLive,
    SavingsState,
    SavingsTracker,
    slot_start,
)
from ...core.savings import PV as PV_COMPONENT
from ...core.savings.bridge import bill_bridge
from ...core.savings.profiles import FIRST_PROFILE, resolve
from ...core.timeutil import as_utc
from ...storage.sqlite import HISTORY_5M_RETENTION
from ..savings_figures import WEAR_COMPONENT, _with_battery_wear

_log = logging.getLogger(__name__)


class SavingsRebuildMixin:
    """Rebuilding stored savings slots from recorded history."""

    async def _rebuild_savings(self, now: datetime, pid: int = FIRST_PROFILE) -> None:
        """Once after the baseline of the savings accounting changed: run
        both houses of comparison profile *pid* again over the 5-minute
        history and replace the recorded slots of that time
        (``core/savings/rebuild``), so the page shows one baseline from its
        first day on.  Older slots stay as they are.  The rebuilt accounting
        goes on live from where the history ends.

        A profile without slots (new) is filled the same way, both houses
        starting level where the history begins.  What the history does not
        hold (prices as booked, the thermostats' recorded energy, charges a
        battery did on its own) is taken from the default profile's slots:
        it is the same in every profile.

        Both houses go on from the state the accounting had at the window's
        start (``_rebuild_start``), so nothing either held there is dropped.
        Where an earlier recompute did drop what a car held ahead, that is
        booked once at its boundary (``dropped_positions``).

        Whatever happens, it is not tried again in this run or after: a
        failure leaves the recorded slots untouched."""

        from ...core.savings import DeviceLive
        from ...core.savings.bridge import PastSession, dropped_positions
        from ...core.savings.rebuild import (
            HistoryBucket,
            RebuildSession,
            charged_on_its_own,
            rebuild_slots,
            session_goals,
            state_from_slot,
        )
        from ...storage.sqlite import HISTORY_BUCKET

        old_state = self._tracker_of(pid).state
        old_state.baseline = BASELINE_VERSION
        profile = self._profile(pid)
        try:
            own_rows = await self._storage.query_savings_slots(
                datetime.min.replace(tzinfo=UTC), now, profile=pid)
            source = self._inputs_profile()
            old_rows = own_rows
            if pid != source and (inputs := await self._storage.query_savings_slots(
                    datetime.min.replace(tzinfo=UTC), now, profile=source)):
                old_rows = inputs
            if not old_rows or not self._grid_meter_id or profile is None:
                return
            by_start = {r["slot_start"]: r for r in old_rows}
            own_by_start = {r["slot_start"]: r for r in own_rows}
            step = self._savings.step_minutes
            bucket = HISTORY_BUCKET
            begin = max(old_rows[0]["slot_start"], now - HISTORY_5M_RETENTION)
            end = now - bucket   # complete buckets only

            async def series(device_id: str) -> dict[datetime, Any]:
                return {r.timestamp: r for r in await self._storage.query_history(device_id, begin, end)}

            grid = await series(self._grid_meter_id)
            # From where the history begins (it can begin after the retention).
            start_at, checkpoint, seed_row = await self._rebuild_start(
                own_rows, min(grid, default=begin), end, step, pid)

            # What earlier recomputes dropped at their start, in the slots
            # before this one's window.
            past = [
                PastSession(r["charger_id"], r["vehicle_id"],
                            as_utc(datetime.fromisoformat(r["plugged_at"] or r["started_at"])),
                            as_utc(datetime.fromisoformat(r["ended_at"])) if r["ended_at"] else None)
                for r in await self._storage.query_vehicle_sessions(old_rows[0]["slot_start"], now)
            ]
            repaired = 0.0
            for corr in dropped_positions(
                    [r for r in own_rows if r["slot_start"] < start_at], timedelta(minutes=step), past):
                if await self._storage.apply_savings_correction(corr, profile=pid):
                    repaired += corr.ev_saving
                    _log.info(
                        "Savings: %.2f kWh a car held ahead at %s were dropped by an earlier "
                        "recompute: booked there now (%+.2f €)", corr.uncontrolled_ev_kwh,
                        corr.start.astimezone(site_zone()).strftime("%Y-%m-%d %H:%M"), corr.ev_saving)

            batteries = self._savings.batteries
            chargers = list(self._fleet.contributors)
            storage = {sc.device_id: await series(sc.device_id) for sc in batteries}
            cars = {cid: await series(cid) for cid in chargers}
            pv = await series(self._pv_device_id) if self._pv_device_id else {}
            prices = await self._fetch_tariff_prices(now)
            secondary = [
                ([await series(did) for did in device_ids], prices[tariff_id])
                for tariff_id, device_ids in self._secondary_consumers().items()
                if tariff_id in prices
            ]
            basis = self._ledger.all_cost_bases()
            threshold_ids = {tc.device_id for tc in self._threshold_constraints}
            # A thermostat in allowed hours does what no other profile's does:
            # its own record where the profile has one (a rebuild), else it
            # is simulated over the history.
            timed = resolve(profile, self._profile_site()).house.device_hours
            # Charges a battery did on its own before they were recorded as such.
            own_charge = charged_on_its_own(
                [{**row, "slot_start": as_utc(datetime.fromisoformat(row["slot_start"]))}
                 for row in await self._storage.query_execution(
                     begin, end, [sc.device_id for sc in batteries])],
                {sc.device_id: sc.max_charge_kw for sc in batteries},
                timedelta(minutes=step),
            )

            buckets: list[HistoryBucket] = []
            energy: dict[str, list[tuple[datetime, float]]] = {cid: [] for cid in chargers}
            last_stored: dict[str, float] = {}
            hours = bucket.total_seconds() / 3600.0
            for start in sorted(grid):
                if start < start_at:
                    continue
                old = by_start.get(slot_start(start, step))
                rows = {b: storage[b].get(start) for b in storage}
                if (old is None or old.get("import_price") is None or grid[start].power_w is None
                        or any(r is None or r.power_w is None for r in rows.values())):
                    continue
                for b, r in rows.items():
                    sc = next(x for x in batteries if x.device_id == b)
                    if r.soc_pct is not None:
                        last_stored[b] = r.soc_pct * sc.capacity_kwh / 100.0
                if len(last_stored) < len(rows):
                    continue   # no SoC reading of a battery yet
                ev_kw = {cid: max(0.0, (cars[cid][start].power_w or 0.0) / 1000.0)
                         for cid in chargers if start in cars[cid]}
                for cid, kw in ev_kw.items():
                    energy[cid].append((start, kw * hours))
                pv_row = pv.get(start)
                devices: dict[str, tuple[DeviceLive, DeviceLive | None]] = {}
                slot_h = old.get("hours") or 0.0
                own = own_by_start.get(slot_start(start, step))
                own_devices = ((own or {}).get("detail") or {}).get("devices") or {}
                for device_id, rec in ((old.get("detail") or {}).get("devices") or {}).items():
                    if device_id not in threshold_ids or slot_h <= 0:
                        continue
                    unc_rec = own_devices.get(device_id) if device_id in timed else rec
                    unc_h = ((own or {}).get("hours") or 0.0) if device_id in timed else slot_h
                    devices[device_id] = (
                        DeviceLive((rec.get("real_kwh") or 0.0) / slot_h, rec.get("real_value")),
                        DeviceLive((unc_rec.get("unc_kwh") or 0.0) / unc_h, unc_rec.get("unc_value"))
                        if unc_rec is not None and unc_h > 0 else None,
                    )
                buckets.append(HistoryBucket(
                    start=start,
                    site_net_kw=grid[start].power_w / 1000.0,
                    storage_kw={b: r.power_w / 1000.0 for b, r in rows.items()},
                    stored_kwh=dict(last_stored),
                    ev_kw=ev_kw,
                    secondary=[
                        (sum(max(0.0, (s_[start].power_w or 0.0) / 1000.0) for s_ in group if start in s_),
                         price)
                        for group, price in secondary
                    ],
                    import_price=old["import_price"],
                    export_price=self._pv_opportunity_price,
                    pv_kw=abs(pv_row.power_w) / 1000.0 if pv_row is not None and pv_row.power_w is not None
                    else None,
                    cost_basis=basis,
                    devices=devices,
                    forced_charge=frozenset(
                        b for b, kwh in ((old.get("detail") or {}).get("forced") or {}).items()
                        if kwh and kwh > 0
                    ) | own_charge.get(slot_start(start, step), frozenset()),
                    mirrored=frozenset(
                        b for b, kwh in ((old.get("detail") or {}).get("mirrored") or {}).items()
                        if kwh and kwh > 0
                    ),
                ))
            if not buckets:
                return

            # Charging sessions of that time, each with the goal its car had.
            raw = await self._storage.query_vehicle_sessions(begin - timedelta(days=3), now)
            sessions: list[RebuildSession] = []
            deadlines: dict[int, datetime | None] = {}
            for row in raw:
                if row["charger_id"] not in energy:
                    continue
                plugged = as_utc(datetime.fromisoformat(row["plugged_at"] or row["started_at"]))
                ended = as_utc(datetime.fromisoformat(row["ended_at"])) if row["ended_at"] else None
                deadlines[len(sessions)] = self._session_deadline(
                    row["vehicle_id"], plugged, ended)
                sessions.append(RebuildSession(row["charger_id"], plugged, ended))
            sessions = session_goals(sessions, energy, deadlines)
            goals = await self._recorded_ev_goals(sessions, begin, end)

            # The state the accounting had at the window's start.
            device_values: dict[str, float] = {}
            if checkpoint is None and seed_row is not None:
                last_goal = {
                    cid: args for cid, g in goals.items()
                    for at, args in sorted(g, key=lambda x: x[0]) if at <= start_at
                }
                checkpoint, device_values = state_from_slot(
                    seed_row,
                    {s.charger_id: s for s in sessions if s.covers(start_at) and s.charger_id in energy},
                    last_goal,
                )
            tracker = self._new_tracker(profile, checkpoint, batteries, step)
            seeded = checkpoint is not None
            if seeded:
                tracker.state.baseline = BASELINE_VERSION
                tracker.resume(
                    {r["slot_start"]: r["import_price"] for r in old_rows
                     if start_at - timedelta(days=3) <= r["slot_start"] < start_at
                     and r["import_price"] is not None},
                    device_values,
                )
            checkpoints: dict[datetime, dict[str, Any]] = {}
            slots = rebuild_slots(
                tracker, buckets, sessions, bucket,
                {cid: contrib.asset.max_charge_kw for cid, contrib in self._fleet.contributors.items()},
                goals=goals, start=start_at if seeded else None,
                checkpoints=checkpoints,
            )
            before = after = 0.0
            fixed = {"batteries", PV_COMPONENT, WEAR_COMPONENT, POWER_COMPONENT, *chargers}
            for slot in slots:
                # A new profile has no row of its own: what is the same in
                # every profile comes from the default profile's.
                own = own_by_start.get(slot.start)
                old = own if own is not None else by_start.get(slot.start)
                if own is not None:
                    before += own["uncontrolled_cost"] - own["real_cost"]
                if old is not None:
                    # Threshold devices were booked again from their recorded
                    # energy; one without a record in this slot keeps what
                    # was booked for it (its energy is in the load of both
                    # houses here).
                    old_devices = (old.get("detail") or {}).get("devices") or {}
                    for key, value in (old.get("components") or {}).items():
                        if key not in fixed and key not in old_devices:
                            slot.add_component(key, value)
                            slot.uncontrolled_cost += value
                    slot.devices = {**old_devices, **slot.devices}
                after += slot.saving
                await self._storage.save_savings_slot(slot, profile=pid)
            if not slots:
                return
            # Cars unplugged before their deadline, recalculated backwards
            # (not into the slots before the window: the accounting that
            # recorded them booked that unplug already).
            for corr in tracker.pop_corrections():
                if corr.start >= start_at and await self._storage.apply_savings_correction(
                        corr, profile=pid):
                    after += corr.ev_saving

            # The rebuilt energy queues go on; the thermostat itself (its
            # value and on/off state) runs on where the live one stands (the
            # same in every profile).
            for device_id, live_sim in (old_state.devices or self._savings.state.devices).items():
                sim = tracker.state.devices.get(device_id)
                if device_id in timed and sim is not None and old_state.devices.get(device_id) is None:
                    continue   # simulated here: its own thermostat, not another profile's
                if sim is None:
                    tracker.state.devices[device_id] = live_sim
                    continue
                sim.value, sim.running, sim.since = live_sim.value, live_sim.running, live_sim.since
                sim.last_resync = live_sim.last_resync
            if old_state.power:
                tracker.state.power = old_state.power      # the month's peaks as metered live
            if not seeded:
                # What a car charged ahead: as rebuilt for the cars whose goals
                # were replayed from the plans, as live for the others.
                replayed = {args.get("vehicle_id") for g in goals.values() for _, args in g}
                tracker.state.ev_carry = {
                    **{v: q for v, q in old_state.ev_carry.items() if v not in replayed},
                    **tracker.state.ev_carry,
                }
                tracker.state.ev_unc_carry = {
                    **{v: q for v, q in old_state.ev_unc_carry.items() if v not in replayed},
                    **tracker.state.ev_unc_carry,
                }
            tracker.state.baseline = BASELINE_VERSION
            tracker.state.repaired = PROFILE_REPAIR   # recomputed over the whole window
            tracker.state.rebuilt = {
                "from": slots[0].start.isoformat(),
                "to": (slots[-1].start + timedelta(minutes=step)).isoformat(),
                "at": now.isoformat(), "slots": len(slots),
                "before": round(before, 4), "after": round(after, 4),
            }
            for device_id, (model, ambient) in self._savings.thermal_models.items():
                tracker.set_thermal_model(device_id, model, ambient)
            if pid in self.__dict__.get("_profile_trackers", {}):
                self._profile_trackers[pid] = tracker
            if pid == source:
                self._savings = tracker
            # The replayed states replace the checkpoints of the window.
            async with self._storage.batch():
                await self._storage.delete_savings_checkpoints(start_at, profile=pid)
                for at, state in checkpoints.items():
                    await self._storage.save_savings_checkpoint(at, state, profile=pid)

            rows = _with_battery_wear(
                await self._storage.query_savings_slots(
                    datetime.min.replace(tzinfo=UTC), now, profile=pid),
                batteries)
            first = next((i for i, r in enumerate(rows) if r["slot_start"] >= slots[0].start), len(rows))
            window = bill_bridge(rows[first:], rows[first - 1] if first > 0 else None)
            all_time = bill_bridge(rows)
            started_from = ("a checkpoint" if seeded and seed_row is None
                            else "the last slot before" if seeded else "both houses level")
            _log.info(
                "Savings (%s): %d slots from %s on recomputed against the baseline of each device "
                "(from the 5-minute history, starting from %s): %+.2f € before, %+.2f € now; "
                "residual of the bill bridge %+.2f € (all time: saving %+.2f €, bill difference %+.2f €, "
                "held %+.2f €, wear %+.2f €, residual %+.2f €)",
                profile.name, len(slots), slots[0].start.astimezone(site_zone()).strftime("%Y-%m-%d %H:%M"),
                started_from, before, after, window.residual,
                all_time.saving, all_time.bill_difference, all_time.held_change,
                all_time.wear_difference, all_time.residual,
            )
        except Exception as exc:  # noqa: BLE001 — reporting must never stop the control tick
            _log.warning("Savings: could not recompute the recorded slots: %s", exc, exc_info=True)
        finally:
            await self._storage.save_savings_state(self._tracker_of(pid).state.to_dict(), profile=pid)

    async def _rebuild_start(
        self, rows: list[dict], begin: datetime, end: datetime, step: int,
        pid: int = FIRST_PROFILE,
    ) -> tuple[datetime, SavingsState | None, dict | None]:
        """Where a recompute of the recorded slots (*rows*, all of them)
        starts, at *begin* (where the 5-minute history begins) or after:
        ``(start, state, row)``.

        The first checkpoint from *begin* on whose state is what the
        accounting recorded for the slot that ends there (its position: a
        checkpoint of an older format, or one that slot does not match, is
        no use), with that state; else the end of the slot *begin* falls in,
        with the recorded slot to take the state from (``state_from_slot``);
        *begin* itself with neither when no slot is recorded before it (the
        accounting started there, level)."""
        from ...core.savings.bridge import row_position

        slot = timedelta(minutes=step)
        by_start = {r["slot_start"]: r for r in rows}
        for at, data in await self._storage.query_savings_checkpoints(begin, end, profile=pid):
            state = SavingsState.from_dict(data)
            row = by_start.get(at - slot)
            if state is None or row is None or (row.get("detail") or {}).get("position") is None:
                continue
            position = SavingsTracker(self._savings.batteries, step, state=state).position()
            if abs(position - row_position(row)) <= 0.01:
                return at, state, None
        start = slot_start(begin, step)
        if start < begin:
            start += slot
        seed = next((r for r in reversed(rows) if r["slot_start"] + slot <= start), None)
        return (start, None, seed) if seed is not None else (begin, None, None)
