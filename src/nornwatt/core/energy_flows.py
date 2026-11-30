"""Where the energy of a period came from and where it went.

Per history bucket the measured powers are split into flows from the sources
(solar, the grid per tariff, the batteries) to the sinks (the household, the
measured loads by purpose, the batteries, the grid), and summed over the
period.  The result feeds the Home page: the consumption by purpose over the
day, the grid energy and its cost per tariff, and the energy-flow diagram.

A bucket is one node: what flows in flows out within it.  The sinks are served
in the order the wiring serves them, each from the cheapest source first:

1. the loads on the default tariff (the household and the measured loads
   behind the same meter): solar, then the batteries, then the grid;
2. charging the batteries: solar that is left, then the grid;
3. the loads on a tariff of their own behind the grid meter (a heat pump):
   what the rest of the house has left over (solar, then the batteries), then
   the grid at *their* tariff;
4. the grid: solar that is left, then the batteries.

The household is what the measured loads leave of the total consumption, so a
consumer without a meter of its own counts as household.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

SOLAR = "solar"
BATTERY = "battery"
EXPORT = "export"
HOUSEHOLD = "household"
GRID_PREFIX = "grid:"

_EPS = 1e-9


def grid_node(tariff_id: str) -> str:
    """Node id of the grid as a source at *tariff_id*."""
    return f"{GRID_PREFIX}{tariff_id}"


@dataclass(frozen=True)
class MeasuredLoad:
    """A load with a meter of its own, in one bucket."""

    purpose: str
    kw: float
    tariff_id: str | None = None
    """Its own tariff when it is billed apart from the house; ``None``: the default."""


@dataclass(frozen=True)
class FlowBucket:
    """The measured means of one history bucket (kW, load convention)."""

    start: datetime
    hours: float
    grid_kw: float
    """At the grid connection: import positive, export negative."""
    solar_kw: float
    battery_kw: float
    """All batteries together: charging positive, discharging negative."""
    loads: Sequence[MeasuredLoad] = ()
    prices: Mapping[str, float] = field(default_factory=dict)
    """Import price per tariff id in this bucket (€/kWh), where known."""
    soc_pct: float | None = None


@dataclass
class BucketResult:
    """One bucket's consumption by purpose (kW) and its flows (kWh)."""

    start: datetime
    solar_kw: float
    purposes_kw: dict[str, float]
    soc_pct: float | None
    flows: dict[tuple[str, str], float]


def split_bucket(bucket: FlowBucket, default_tariff: str) -> BucketResult:
    """Flows of one bucket; see the module docstring for the order."""
    imp = max(bucket.grid_kw, 0.0)
    exp = max(-bucket.grid_kw, 0.0)
    solar = max(bucket.solar_kw, 0.0)
    charge = max(bucket.battery_kw, 0.0)
    discharge = max(-bucket.battery_kw, 0.0)

    # Everything that is neither stored nor exported is consumed.
    consumed = max(imp + solar + discharge - exp - charge, 0.0)
    loads = [ld for ld in bucket.loads if ld.kw > _EPS]
    measured = sum(ld.kw for ld in loads)
    # Meters that disagree: the loads cannot take more than was consumed.
    scale = consumed / measured if measured > consumed and measured > _EPS else 1.0

    primary: dict[str, float] = defaultdict(float)
    secondary: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for ld in loads:
        if ld.tariff_id and ld.tariff_id != default_tariff:
            secondary[ld.tariff_id][ld.purpose] += ld.kw * scale
        else:
            primary[ld.purpose] += ld.kw * scale
    primary[HOUSEHOLD] += max(consumed - measured * scale, 0.0)

    left = {SOLAR: solar, BATTERY: discharge}
    flows: dict[tuple[str, str], float] = defaultdict(float)

    def serve(sinks: Mapping[str, float], sources: Sequence[str], grid: str | None) -> None:
        """Fill *sinks* from *sources* in order, all sinks alike; the rest from *grid*."""
        need = sum(sinks.values())
        if need <= _EPS:
            return
        for source in (*sources, grid):
            if source is None:
                break
            take = need if source == grid else min(left[source], need)
            if take <= _EPS:
                continue
            if source != grid:
                left[source] -= take
            total = sum(sinks.values())
            for sink, kw in sinks.items():
                flows[source, sink] += take * kw / total
            need -= take
            if need <= _EPS:
                break

    serve(primary, (SOLAR, BATTERY), grid_node(default_tariff))
    serve({BATTERY: charge}, (SOLAR,), grid_node(default_tariff))
    for tariff_id, by_purpose in secondary.items():
        serve(by_purpose, (SOLAR, BATTERY), grid_node(tariff_id))
    serve({EXPORT: exp}, (SOLAR, BATTERY), None)

    purposes: dict[str, float] = defaultdict(float)
    for group in (primary, *secondary.values()):
        for purpose, kw in group.items():
            purposes[purpose] += kw
    return BucketResult(
        start=bucket.start,
        solar_kw=solar,
        purposes_kw=dict(purposes),
        soc_pct=bucket.soc_pct,
        flows={k: v * bucket.hours for k, v in flows.items() if v > _EPS},
    )


@dataclass
class FlowSummary:
    """The flows of a period, summed."""

    series: list[BucketResult]
    flows: dict[tuple[str, str], float]
    """kWh per (source, sink)."""
    grid_kwh: dict[str, float]
    """Grid energy per tariff id."""
    grid_cost: dict[str, float | None]
    """What that energy cost per tariff id (€); ``None`` when a price is missing."""
    purposes_kwh: dict[str, float]
    solar_kwh: float
    export_kwh: float


def summarize(buckets: Iterable[FlowBucket], default_tariff: str) -> FlowSummary:
    """Split every bucket and sum the flows, the grid energy and its cost."""
    series: list[BucketResult] = []
    flows: dict[tuple[str, str], float] = defaultdict(float)
    grid_kwh: dict[str, float] = defaultdict(float)
    grid_cost: dict[str, float | None] = {}
    purposes: dict[str, float] = defaultdict(float)
    solar = export = 0.0
    for bucket in buckets:
        result = split_bucket(bucket, default_tariff)
        series.append(result)
        solar += result.solar_kw * bucket.hours
        for purpose, kw in result.purposes_kw.items():
            purposes[purpose] += kw * bucket.hours
        for (source, sink), kwh in result.flows.items():
            flows[source, sink] += kwh
            if sink == EXPORT:
                export += kwh
            if source.startswith(GRID_PREFIX):
                tariff_id = source[len(GRID_PREFIX):]
                grid_kwh[tariff_id] += kwh
                price = bucket.prices.get(tariff_id)
                if price is None:
                    grid_cost[tariff_id] = None
                elif grid_cost.get(tariff_id, 0.0) is not None:
                    grid_cost[tariff_id] = (grid_cost.get(tariff_id) or 0.0) + kwh * price
    return FlowSummary(
        series=series,
        flows=dict(flows),
        grid_kwh=dict(grid_kwh),
        grid_cost=grid_cost,
        purposes_kwh=dict(purposes),
        solar_kwh=solar,
        export_kwh=export,
    )
