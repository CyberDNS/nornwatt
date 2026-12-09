"""The optimizer's inputs of a plan, recorded so the plan can be made again (#68).

Every plan is made from an ``OptimizationContext``.  ``PlanRecorder`` wraps
the context's tariffs before the solve so it sees exactly the price schedules
the optimizer asked for, and ``dump_inputs`` turns the whole context into JSON:
device states, battery and threshold limits, forecasts, goals, cost bases,
power charges, thermal models and the moment the plan was made.  Stored with
the plan snapshot; ``load_inputs`` gives the context back, with the recorded
tariffs in place of the live ones.  Each tariff is recorded with its
direction and the price schedules asked for; the site's feed-in tariff is
``feed_in_tariff_id`` of the context.

``site`` holds what a replay needs besides the context: the grid connection's
meter and the optimizer settings the plan was made with.
"""

from __future__ import annotations

import dataclasses
import json
import zlib
from datetime import timedelta
from typing import Any

from pydantic import TypeAdapter

from ..assets.ev import EvChargingGoal
from ..core.constraint import Constraint
from ..core.models import TariffPoint
from ..core.optimizer import OptimizationContext
from ..core.power_charge import PowerChargeContext
from ..core.tariff import TariffModel, direction_of
from ..core.thermal_model import ThermalModel

__all__ = [
    "FORMAT_VERSION",
    "PlanRecorder",
    "RecordedTariff",
    "compress",
    "decompress",
    "dump_inputs",
    "load_inputs",
]

FORMAT_VERSION = 1

#: Id of the feed-in tariff read from inputs recorded before purchase and
#: feed-in tariffs were separate: ``<tariff id>`` + this.
LEGACY_FEED_IN_SUFFIX = ":feed_in"

_NAMESPACE = {
    "EvChargingGoal": EvChargingGoal,
    "Constraint": Constraint,
    "PowerChargeContext": PowerChargeContext,
    "TariffModel": TariffModel,
    "ThermalModel": ThermalModel,
}
_SKIP = {"tariffs"}


def _adapters() -> dict[str, TypeAdapter[Any]]:
    import typing

    hints = typing.get_type_hints(
        OptimizationContext,
        globalns={**vars(__import__("nornwatt.core.optimizer", fromlist=["x"])), **_NAMESPACE},
    )
    return {
        f.name: TypeAdapter(hints[f.name])
        for f in dataclasses.fields(OptimizationContext)
        if f.name not in _SKIP
    }


_ADAPTERS: dict[str, TypeAdapter[Any]] | None = None


def _get_adapters() -> dict[str, TypeAdapter[Any]]:
    global _ADAPTERS
    if _ADAPTERS is None:
        _ADAPTERS = _adapters()
    return _ADAPTERS


_POINTS = TypeAdapter(list[TariffPoint])


def _horizon_key(horizon: timedelta) -> str:
    return str(int(horizon.total_seconds()))


class RecordingTariff:
    """A live tariff that remembers every schedule the optimizer asked for."""

    def __init__(self, tariff: TariffModel) -> None:
        self._tariff = tariff
        self.direction = direction_of(tariff)
        self.calls: dict[str, list[TariffPoint]] = {}

    @property
    def tariff_id(self) -> str:
        return self._tariff.tariff_id

    async def price_at(self, dt):
        return await self._tariff.price_at(dt)

    async def price_schedule(self, horizon: timedelta) -> list[TariffPoint]:
        points = await self._tariff.price_schedule(horizon)
        self.calls[_horizon_key(horizon)] = list(points)
        return points

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tariff, name)


class RecordedTariff:
    """A tariff that answers with the schedules recorded at the time."""

    def __init__(self, tariff_id: str, calls: dict[str, list[TariffPoint]],
                 direction: str = "import") -> None:
        self._id = tariff_id
        self.calls = calls
        self.direction = direction

    @property
    def tariff_id(self) -> str:
        return self._id

    def _schedule(self, horizon: timedelta) -> list[TariffPoint]:
        recorded = self.calls
        if _horizon_key(horizon) in recorded:
            return list(recorded[_horizon_key(horizon)])
        # Another horizon (an alternative config): the longest one recorded,
        # cut to the horizon asked for.
        if not recorded:
            return []
        points = max(recorded.values(), key=len)
        if not points:
            return []
        end = points[0].timestamp + horizon
        return [p for p in points if p.timestamp < end]

    async def price_at(self, dt):
        points = self._schedule(max(
            (timedelta(seconds=int(k)) for k in self.calls), default=timedelta(hours=48)))
        before = [p for p in points if p.timestamp <= dt]
        return before[-1].price_eur_per_kwh if before else (points[0].price_eur_per_kwh if points else 0.0)

    async def price_schedule(self, horizon: timedelta) -> list[TariffPoint]:
        return self._schedule(horizon)


class PlanRecorder:
    """Wraps a context's tariffs for one solve; ``dump`` records it afterwards."""

    def __init__(self, context: OptimizationContext) -> None:
        self.tariffs = {tid: RecordingTariff(t) for tid, t in context.tariffs.items()}
        self.context = dataclasses.replace(context, tariffs=dict(self.tariffs))

    def dump(self, site: dict[str, Any] | None = None) -> dict[str, Any]:
        return dump_inputs(self.context, site)


def dump_inputs(context: OptimizationContext, site: dict[str, Any] | None = None) -> dict[str, Any]:
    """*context* as JSON-ready data.  Tariffs are recorded only when they are
    ``RecordingTariff`` / ``RecordedTariff`` (see ``PlanRecorder``)."""
    adapters = _get_adapters()
    out: dict[str, Any] = {
        name: adapters[name].dump_python(getattr(context, name), mode="json")
        for name in adapters
    }
    out["tariffs"] = {
        tid: {"direction": t.direction,
              "price": {h: _POINTS.dump_python(pts, mode="json") for h, pts in t.calls.items()}}
        for tid, t in context.tariffs.items()
        if isinstance(t, (RecordingTariff, RecordedTariff))
    }
    return {"format_version": FORMAT_VERSION, "context": out, "site": site or {}}


def load_inputs(data: dict[str, Any]) -> tuple[OptimizationContext, dict[str, Any]]:
    """The context and the site of recorded inputs (see ``dump_inputs``)."""
    version = data.get("format_version")
    if version != FORMAT_VERSION:
        raise ValueError(f"recorded inputs of format {version}; this version reads {FORMAT_VERSION}")
    raw = data["context"]
    adapters = _get_adapters()
    values = {
        name: adapter.validate_python(raw[name])
        for name, adapter in adapters.items()
        if name in raw
    }
    tariffs: dict[str, TariffModel] = {}
    legacy_feed_in: str | None = None
    for tid, rec in raw.get("tariffs", {}).items():
        if "price" in rec:
            calls = {h: _POINTS.validate_python(pts) for h, pts in rec["price"].items()}
            tariffs[tid] = RecordedTariff(tid, calls, str(rec.get("direction") or "import"))
            continue
        # Recorded before purchase and feed-in tariffs were separate: every
        # tariff had both, and the first with a feed-in price paid the feed-in.
        tariffs[tid] = RecordedTariff(
            tid, {h: _POINTS.validate_python(pts) for h, pts in rec.get("import", {}).items()})
        export = {h: _POINTS.validate_python(pts) for h, pts in rec.get("export", {}).items()}
        if legacy_feed_in is None and any(
                p.price_eur_per_kwh > 0.001 for pts in export.values() for p in pts):
            legacy_feed_in = f"{tid}{LEGACY_FEED_IN_SUFFIX}"
            tariffs[legacy_feed_in] = RecordedTariff(legacy_feed_in, export, "export")
    values["tariffs"] = tariffs
    if legacy_feed_in is not None and "feed_in_tariff_id" not in raw:
        values["feed_in_tariff_id"] = legacy_feed_in
    return OptimizationContext(**values), dict(data.get("site") or {})


def compress(data: dict[str, Any]) -> bytes:
    return zlib.compress(json.dumps(data, separators=(",", ":")).encode(), 6)


def decompress(blob: bytes) -> dict[str, Any]:
    return json.loads(zlib.decompress(blob))
