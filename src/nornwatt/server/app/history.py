"""The polling loop, history retention and the history imports.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from ...core.forecast_archive import FORECAST_ARCHIVE_KEEP_DAYS
from ...core.models import Measurement
from ...core.regional import site_zone
from ...core.savings.rebuild import CHECKPOINT_KEEP
from ...plugins import registry as plugin_registry
from ...storage.sqlite import HISTORY_5M_RETENTION

_log = logging.getLogger(__name__)

# How often expired history rows are purged from SQLite.
_RETENTION_INTERVAL_S = 3600.0
# What devices that connect on their first read get to establish the
# connection before the first recorded poll (see _polling_loop).
_POLL_WARM_UP_S = 3.0


class HistoryMixin:
    """The polling loop, history retention and the history imports."""

    # ------------------------------------------------------------------
    # History retention
    # ------------------------------------------------------------------

    async def _purge_history(self) -> None:
        """Delete ledger history and diagnostics older than the retention,
        roll the device history up and drop its expired 5-minute rows."""
        cutoff = datetime.now(timezone.utc) - self._history_retention
        deleted = await self._storage.purge_before(cutoff)
        deleted += await self._storage.purge_savings(datetime.now(timezone.utc))
        deleted += await self._storage.purge_savings_checkpoints(
            datetime.now(UTC) - CHECKPOINT_KEEP)
        deleted += await self._storage.purge_forecast_archive(
            datetime.now(site_zone()).date() - timedelta(days=FORECAST_ARCHIVE_KEEP_DAYS))
        deleted += await self._storage.maintain_history()
        if deleted:
            _log.info("Purged %d history rows older than %s", deleted, cutoff.isoformat())

    async def _retention_loop(self) -> None:
        """Purge expired history now and then once per hour.

        Runs in the background rather than in start(): on a large legacy DB
        the first purge takes minutes, and blocking startup that long got the
        add-on killed (and the work rolled back) before it ever finished.
        The first pass also performs the one-time migration — dropping the
        redundant index and the VACUUM — once the purge has shrunk the data,
        so both are quick.
        """
        first = True
        while True:
            try:
                await self._purge_history()
                if first:
                    # Databases from before the 5-minute / hourly history:
                    # every reading was stored; roll them up and drop them.
                    migrated = await self._storage.upgrade_history()
                    if migrated:
                        _log.info("Rolled %d raw measurements up into the compact history", migrated)
                    if backfilled := await self._backfill_forecast_archive():
                        _log.info("Archived the forecasts of %d days from the plan snapshots", backfilled)
                    if await self._storage.enable_incremental_vacuum():
                        _log.info("Compacted history DB (one-time VACUUM)")
                    first = False
            except Exception as exc:  # noqa: BLE001
                _log.warning("History maintenance failed: %s", exc)
            await asyncio.sleep(_RETENTION_INTERVAL_S)

    # ------------------------------------------------------------------
    # Polling loop
    # ------------------------------------------------------------------

    async def _polling_loop(self) -> None:
        """Read every device and persist its state to SQLite."""
        # Warm-up: some devices connect lazily on their first get_state()
        # (e.g. the openWB MQTT bridge).  Poll everything once and give those
        # connections a moment to establish, so the *first* recorded poll —
        # which gates the first plan — already sees EVs as connected.
        # Without this the first plan always ran without EV goals.
        for device in self._registry.all():
            try:
                await device.get_state()
            except Exception:  # noqa: BLE001
                pass
        await asyncio.sleep(_POLL_WARM_UP_S)

        first_tick = True
        while True:
            states = {}
            for device in self._registry.all():
                try:
                    states[device.device_id] = await device.get_state()
                except Exception as exc:  # noqa: BLE001
                    _log.warning("Polling failed for device %r: %s",
                                 device.device_id, exc)

            # Sessions + vehicle SoC: lays each vehicle's SoC over its charger.
            now = datetime.now(UTC)
            changes = self._fleet.compose(states, now)
            await self._restore_soc_estimates(states, now)

            for state in states.values():
                try:
                    self._registry.update_state(state)
                    self._observe_battery_side(state)
                    await self._storage.write(
                        Measurement(
                            device_id=state.device_id,
                            timestamp=state.timestamp,
                            power_w=state.power_w,
                            energy_kwh=state.energy_kwh,
                            soc_pct=state.soc_pct,
                            # extra is never read back from history — storing
                            # its JSON on every poll only bloated the DB.
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    _log.warning("Recording failed for device %r: %s", state.device_id, exc)

            if changes:
                # On the first poll the planning loop's first run picks them up.
                await self._on_session_changes(changes, replan=not first_tick, now=now)
            if first_tick:
                await self._init_ledger(states)
                first_tick = False
                self._first_poll_done.set()  # unblock planning and control loops
            await self._sync_vehicles(states)

            await asyncio.sleep(self._poll_interval_s)

    def _schedule_history_imports(self, force: bool = False) -> None:
        """Run the pending history imports in the background — at most once an
        hour while one is waiting for Nornwatt's own data to compare with."""
        importers = getattr(self, "_history_importers", {})
        pending = [i for i in importers.values() if not i.done]
        if not pending or (self._history_import_task and not self._history_import_task.done()):
            return
        now = datetime.now(UTC)
        if not force and self._history_import_at and now - self._history_import_at < timedelta(hours=1):
            return
        self._history_import_at = now
        self._history_import_task = asyncio.create_task(self._run_history_imports(pending))

    async def _run_history_imports(self, importers: list[Any]) -> None:
        for importer in importers:
            status = await importer.run()
            learner = self._efficiency_learners.get(importer.device_id)
            if status.state == "imported" and learner is not None:
                await learner.refit()  # learn from the imported hours now
            # A consumption forecast learned from the device's own history (the baseline).
            provider = getattr(self, "_device_forecast_providers", {}).get(importer.device_id)
            if status.state == "imported" and hasattr(provider, "refit"):
                try:
                    await provider.refit()
                except Exception as exc:  # noqa: BLE001
                    _log.warning("Refit of %s after its history import failed: %s", importer.device_id, exc)

    def _history_import_status(self, device_id: str) -> dict:
        importer = getattr(self, "_history_importers", {}).get(device_id)
        if importer is None:
            return {"device_id": device_id, "configured": False}
        st = importer.status
        return {"device_id": device_id, "configured": True, "power": importer.power,
                "soc": importer.soc, **(st.to_dict() if st else {"state": "pending",
                "message": "Not imported yet: runs in the background shortly."})}

    async def _virtual_history(
        self, device_id: str, begin: datetime, end: datetime, *, hourly: bool,
    ) -> list[dict[str, Any]] | None:
        """History rows of a consumer without a meter (``generic_consumer``)
        from its learned forecast's source: the measured total minus the
        consumers that have their own meter, per hour.  ``None`` for every
        other device, and when that source cannot be read."""
        spec = self._cfg.devices.get(device_id)
        provider = getattr(self, "_device_forecast_providers", {}).get(device_id)
        if (spec is None or plugin_registry.source_of(spec.type) != "virtual"
                or not hasattr(provider, "hourly_history")):
            return None
        try:
            watts: dict[datetime, float] = await provider.hourly_history(begin, end)
        except Exception as exc:  # noqa: BLE001
            _log.debug("No derived history for %s: %s", device_id, exc)
            return None
        step = timedelta(hours=1) if hourly else timedelta(minutes=5)
        rows: list[dict[str, Any]] = []
        for hour in sorted(watts):
            value = round(watts[hour], 1)
            t = hour
            while t < hour + timedelta(hours=1):
                if begin <= t < end:
                    rows.append({"t": t.isoformat(), "power_w": value, "soc_pct": None,
                                 "pos_w": max(value, 0.0), "neg_w": 0.0})
                t += step
        return rows

    async def _device_energy(self, start: datetime, end: datetime) -> dict[str, dict[str, float]]:
        """Energy per device in ``[start, end)``: what it took (``in_kwh``),
        what it gave (``out_kwh``) and its highest mean power of a bucket
        (``peak_w``).  A consumer without a meter gets its derived history."""
        hourly = end - start > timedelta(days=3) or start < datetime.now(UTC) - HISTORY_5M_RETENTION
        bucket_h = 1.0 if hourly else 5.0 / 60.0
        out: dict[str, dict[str, float]] = {}
        for device in self._registry.all():
            did = device.device_id
            virtual = await self._virtual_history(did, start, end, hourly=hourly)
            if virtual is not None:
                samples = [(r["pos_w"] or 0.0, r["neg_w"] or 0.0) for r in virtual]
            else:
                rows = await self._storage.query_history(did, start, end, hourly=hourly)
                samples = [
                    (r.pos_w or 0.0, r.neg_w or 0.0)
                    for r in rows if start <= r.timestamp < end and r.power_w is not None
                ]
            if not samples:
                continue
            out[did] = {
                "in_kwh": round(sum(p for p, _ in samples) * bucket_h / 1000.0, 3),
                "out_kwh": round(sum(n for _, n in samples) * bucket_h / 1000.0, 3),
                "peak_w": round(max(max(p, n) for p, n in samples), 1),
            }
        return out
