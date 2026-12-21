"""Tariff zones of the metering tree: market prices per zone and the energy flows.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import contextlib
import dataclasses
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from ...core.control import surplus_opportunity_price
from ...core.device_model import DeviceCategory, Purpose, device_purpose
from ...core.energy_flows import (
    BATTERY,
    EXPORT,
    GRID_PREFIX,
    HOUSEHOLD,
    SOLAR,
    FlowBucket,
    MeasuredLoad,
    summarize,
)
from ...core.savings import slot_start
from ...core.tariff_resolution import (
    IMPORT,
    TariffResolution,
    tariff_direction,
)
from ...core.topology import TopologyNode
from ...plugins import registry as plugin_registry
from ...storage.sqlite import HISTORY_5M_RETENTION
from ..timeline import booked_slots


def _grid_by_tariff(flows: dict[tuple[str, str], float], hours: float) -> dict[str, float]:
    """The grid energy of one bucket's *flows* (kWh) per tariff, as kW."""
    out: dict[str, float] = defaultdict(float)
    if hours > 0:
        for (source, _sink), kwh in flows.items():
            if source.startswith(GRID_PREFIX):
                out[source[len(GRID_PREFIX):]] += kwh / hours
    return {k: round(v, 4) for k, v in out.items()}


_FLOW_NODE_LABELS = {
    SOLAR: "Solar",
    BATTERY: "Batteries",
    EXPORT: "To the grid",
    HOUSEHOLD: "Household",
    Purpose.HEATING_COOLING.value: "Heating and cooling",
    Purpose.MOBILITY.value: "Cars",
}


@dataclasses.dataclass
class _TariffZone:
    """Devices assigned to a single tariff zone for market-price computation."""

    tariff_id: str
    meter_ids: list[str] = dataclasses.field(default_factory=list)
    """``meter`` devices that measure grid import for this circuit."""
    producer_ids: list[str] = dataclasses.field(default_factory=list)
    """``pv`` devices physically on this circuit."""
    storage_ids: list[str] = dataclasses.field(default_factory=list)
    """``battery`` devices physically on this circuit."""
    diff_minuend_id: str | None = None
    """For differential zones (e.g. heatpump = Z1 − Z2): the Z1 (minuend) device."""
    diff_subtrahend_id: str | None = None
    """For differential zones: the Z2 (subtrahend) device whose zone's market price
    is used for the feedback contribution when Z2 is exporting."""


class TariffZonesMixin:
    """Tariff zones of the metering tree: market prices per zone and the energy flows."""

    # ------------------------------------------------------------------
    # Tariff-zone helpers
    # ------------------------------------------------------------------

    def _build_tariff_zones(self) -> dict[str, _TariffZone]:
        """Build per-zone circuit maps driven by the topology tree.

        The topology is the authoritative source for zone meters: only
        ``meter`` devices that appear as *non-root* topology nodes become
        zone meters, keyed by their purchase tariff.  Their subtrees define
        which ``pv`` and ``battery`` devices belong to that zone.  A
        difference meter (``type: differential``, e.g. a heat pump circuit =
        grid meter − household meter) makes a differential zone: it knows
        its minuend and subtrahend, so ``_compute_zone_market_prices`` can
        blend its tariff's price with the household's surplus flowing in.

        Any ``pv`` or ``battery`` device that does not appear in the topology
        falls back to the purchase tariff it resolves to
        (``core/tariff_resolution``), so that devices wired outside the
        explicitly modelled tree are still attributed correctly.

        The topology root (Z1) is excluded from zone building — it is the
        site-level measurement point, not a price zone.
        """
        resolution = self._cfg.tariff_resolution()
        zones: dict[str, _TariffZone] = {}
        claimed: set[str] = set()

        if self._topology:
            # Exclude root from zone building (Z1 = site meter, not a price zone)
            claimed.add(self._topology.device_id)
            for child_node in self._topology.children:
                self._collect_zone_from_node(child_node, zones, claimed, resolution)

        # Fallback: pv / battery devices not captured by topology subtrees
        for device in self._registry.all():
            if device.device_id in claimed:
                continue
            tariff_id = resolution.import_tariff_of(device.device_id)
            if not tariff_id:
                continue
            zone = zones.setdefault(tariff_id, _TariffZone(tariff_id))
            if device.category is DeviceCategory.PV:
                zone.producer_ids.append(device.device_id)
            elif device.category is DeviceCategory.BATTERY:
                zone.storage_ids.append(device.device_id)

        return zones

    def _collect_zone_from_node(
        self,
        node: TopologyNode,
        zones: dict[str, _TariffZone],
        claimed: set[str],
        resolution: TariffResolution,
    ) -> None:
        """Recursively walk a topology sub-tree and assign devices to zones.

        A ``meter`` node defines the zone: it becomes that zone's grid
        reference (or, for a difference meter, its minuend and subtrahend)
        and owns all PRODUCER/STORAGE devices in its subtree.  A non-METER
        node (e.g. a derived consumer) is skipped but its children are still
        traversed so nested sub-circuits are found.
        """
        device = self._registry.get(node.device_id)
        if device is None:
            for child in node.children:
                self._collect_zone_from_node(child, zones, claimed, resolution)
            return

        claimed.add(node.device_id)

        if device.category is DeviceCategory.METER:
            tariff_id = resolution.import_tariff_of(device.device_id)
            if tariff_id:
                zone = zones.setdefault(tariff_id, _TariffZone(tariff_id))
                spec = self._cfg.devices.get(device.device_id)
                minuend = spec.settings.get("minuend") if spec is not None else None
                subtrahend = spec.settings.get("subtrahend") if spec is not None else None
                if (spec is not None and plugin_registry.source_of(spec.type) == "derived"
                        and minuend and subtrahend):
                    zone.diff_minuend_id = minuend
                    zone.diff_subtrahend_id = subtrahend
                else:
                    zone.meter_ids.append(device.device_id)
                for child in node.children:
                    self._collect_subtree_for_zone(child, zone, claimed)
        else:
            # Non-meter node (consumer, etc.) — recurse for nested sub-zones
            for child in node.children:
                self._collect_zone_from_node(child, zones, claimed, resolution)

    def _collect_subtree_for_zone(
        self,
        node: TopologyNode,
        zone: _TariffZone,
        claimed: set[str],
    ) -> None:
        """Add all PRODUCER/STORAGE devices in *node*'s subtree to *zone*.

        Stops recursing into nested ``meter`` nodes — those define their own zones.
        """
        device = self._registry.get(node.device_id)
        claimed.add(node.device_id)
        if device is not None:
            if device.category is DeviceCategory.PV:
                zone.producer_ids.append(device.device_id)
            elif device.category is DeviceCategory.BATTERY:
                zone.storage_ids.append(device.device_id)
            elif device.category is DeviceCategory.METER:
                # Nested meter — will be its own zone; don't claim for parent
                claimed.discard(node.device_id)
                return
        for child in node.children:
            self._collect_subtree_for_zone(child, zone, claimed)

    def _compute_zone_market_prices(
        self,
        tariff_prices: dict[str, float],
        device_states: dict[str, Any],
    ) -> dict[str, float]:
        """Compute blended market price per tariff zone (€/kWh)."""
        breakdown = self._compute_zone_market_breakdown(tariff_prices, device_states)
        return {
            tariff_id: float(parts.get("price_eur_per_kwh", 0.0))
            for tariff_id, parts in breakdown.items()
        }

    def _compute_zone_market_breakdown(
        self,
        tariff_prices: dict[str, float],
        device_states: dict[str, Any],
    ) -> dict[str, dict[str, float]]:
        """Compute per-zone market-price components for UI diagnostics.

        Returns, per tariff ID:

        - ``price_eur_per_kwh``
        - ``grid_frac`` / ``pv_frac`` / ``bat_frac``
        - ``grid_w`` / ``pv_w`` / ``bat_w``

        Fractions always sum to approximately 1.0 when total power is > 0.
        """

        def _parts(price: float, grid_w: float, pv_w: float, bat_w: float) -> dict[str, float]:
            total_w = max(0.0, grid_w) + max(0.0, pv_w) + max(0.0, bat_w)
            if total_w <= 0.0:
                return {
                    "price_eur_per_kwh": float(price),
                    "grid_frac": 1.0,
                    "pv_frac": 0.0,
                    "bat_frac": 0.0,
                    "grid_w": max(0.0, grid_w),
                    "pv_w": max(0.0, pv_w),
                    "bat_w": max(0.0, bat_w),
                }
            return {
                "price_eur_per_kwh": float(price),
                "grid_frac": max(0.0, grid_w) / total_w,
                "pv_frac": max(0.0, pv_w) / total_w,
                "bat_frac": max(0.0, bat_w) / total_w,
                "grid_w": max(0.0, grid_w),
                "pv_w": max(0.0, pv_w),
                "bat_w": max(0.0, bat_w),
            }
        result: dict[str, float] = {}
        breakdown: dict[str, dict[str, float]] = {}
        cost_bases = self._ledger.all_cost_bases()

        # ── Pass 1: direct zones ──────────────────────────────────────────────
        for tariff_id, import_price in tariff_prices.items():
            if import_price <= 0.0:
                continue
            zone = self._tariff_zones.get(tariff_id)

            # No zone object (or zone with no local renewables/storage) →
            # may be a pure differential zone, handled in pass 2.
            if zone is None:
                continue
            if zone.diff_minuend_id is not None and not zone.meter_ids:
                # Purely differential — skip to pass 2
                continue

            if not zone.producer_ids and not zone.storage_ids:
                # Direct zone but no renewables → always 100 % grid rate
                result[tariff_id] = import_price
                breakdown[tariff_id] = _parts(import_price, grid_w=1.0, pv_w=0.0, bat_w=0.0)
                continue

            # Clamped grid import for this zone's sub-meter
            grid_w = max(0.0, sum(
                (s.power_w or 0.0)
                for did in zone.meter_ids
                if (s := device_states.get(did)) is not None and s.power_w is not None
            ))

            pv_w = sum(
                abs(s.power_w)
                for did in zone.producer_ids
                if (s := device_states.get(did)) is not None and s.power_w is not None
            )

            bat_w = 0.0
            bat_cost = 0.0
            for did in zone.storage_ids:
                s = device_states.get(did)
                if s is not None and s.power_w is not None and s.power_w < 0.0:
                    dw = abs(s.power_w)
                    bat_w += dw
                    bat_cost += dw * cost_bases.get(did, 0.0)

            total_w = pv_w + grid_w + bat_w
            if total_w <= 0.0:
                result[tariff_id] = import_price
                breakdown[tariff_id] = _parts(import_price, grid_w=1.0, pv_w=0.0, bat_w=0.0)
                continue

            bat_basis = bat_cost / bat_w if bat_w > 0.0 else 0.0
            pv_price = self._zone_pv_opportunity_price(tariff_id, zone, tariff_prices, device_states)
            price = (
                (pv_w  / total_w) * pv_price
                + (grid_w / total_w) * import_price
                + (bat_w  / total_w) * bat_basis
            )
            result[tariff_id] = price
            breakdown[tariff_id] = _parts(price, grid_w=grid_w, pv_w=pv_w, bat_w=bat_w)

        # ── Pass 2: differential zones ────────────────────────────────────────
        for tariff_id, import_price in tariff_prices.items():
            if import_price <= 0.0 or tariff_id in result:
                continue
            zone = self._tariff_zones.get(tariff_id)
            if zone is None or zone.diff_minuend_id is None:
                # No zone or not a differential zone → flat rate
                result[tariff_id] = import_price
                breakdown[tariff_id] = _parts(import_price, grid_w=1.0, pv_w=0.0, bat_w=0.0)
                continue

            minuend_state = device_states.get(zone.diff_minuend_id)
            subtrahend_state = device_states.get(zone.diff_subtrahend_id) if zone.diff_subtrahend_id else None

            z1_w = (minuend_state.power_w or 0.0) if minuend_state else 0.0
            z2_w = (subtrahend_state.power_w or 0.0) if subtrahend_state else 0.0

            # Differential load (e.g. heatpump = Z1 - Z2), clamped to ≥ 0
            diff_w = max(0.0, z1_w - z2_w)
            if diff_w <= 0.0:
                result[tariff_id] = import_price
                breakdown[tariff_id] = _parts(import_price, grid_w=1.0, pv_w=0.0, bat_w=0.0)
                continue

            # Z2 exporting (negative) → that surplus can flow into this circuit,
            # but never more than the differential load itself.
            z2_feedback_w = min(diff_w, max(0.0, -z2_w))
            # Remainder is served by direct grid via Z1
            z1_grid_w = max(0.0, diff_w - z2_feedback_w)

            feedback_pv_w = z2_feedback_w
            feedback_bat_w = 0.0

            if z2_feedback_w > 0.0 and zone.diff_subtrahend_id:
                # The exported energy came from PV / batteries — NOT from the grid.
                # Compute the actual source cost of Z2's local generation, ignoring
                # the household import-tariff rate entirely.
                subtrahend_zone = next(
                    (z for z in self._tariff_zones.values()
                     if zone.diff_subtrahend_id in z.meter_ids),
                    None,
                )
                if subtrahend_zone is not None:
                    sz_pv_w = sum(
                        abs(s.power_w)
                        for did in subtrahend_zone.producer_ids
                        if (s := device_states.get(did)) is not None and s.power_w is not None
                    )
                    sz_bat_w = 0.0
                    sz_bat_cost = 0.0
                    for did in subtrahend_zone.storage_ids:
                        s = device_states.get(did)
                        if s is not None and s.power_w is not None and s.power_w < 0.0:
                            dw = abs(s.power_w)
                            sz_bat_w += dw
                            sz_bat_cost += dw * cost_bases.get(did, 0.0)
                    sz_source_w = sz_pv_w + sz_bat_w
                    if sz_source_w > 0.0:
                        sz_bat_basis = sz_bat_cost / sz_bat_w if sz_bat_w > 0.0 else 0.0
                        feedback_pv_w = z2_feedback_w * (sz_pv_w / sz_source_w)
                        feedback_bat_w = z2_feedback_w * (sz_bat_w / sz_source_w)
                        feedback_price = (
                            (sz_pv_w  / sz_source_w) * self._pv_opportunity_price
                            + (sz_bat_w / sz_source_w) * sz_bat_basis
                        )
                    else:
                        feedback_pv_w = z2_feedback_w
                        feedback_bat_w = 0.0
                        feedback_price = self._pv_opportunity_price
                else:
                    feedback_pv_w = z2_feedback_w
                    feedback_bat_w = 0.0
                    feedback_price = self._pv_opportunity_price
            else:
                feedback_price = import_price
                feedback_pv_w = 0.0
                feedback_bat_w = 0.0

            price = (
                (z1_grid_w     / diff_w) * import_price
                + (z2_feedback_w / diff_w) * feedback_price
            )
            result[tariff_id] = price
            breakdown[tariff_id] = _parts(
                price,
                grid_w=z1_grid_w,
                pv_w=feedback_pv_w,
                bat_w=feedback_bat_w,
            )

        return breakdown

    def _zone_pv_opportunity_price(
        self,
        tariff_id: str,
        zone: _TariffZone,
        tariff_prices: dict[str, float],
        device_states: dict[str, Any],
    ) -> float:
        """Opportunity price of PV used in *zone* (see ``surplus_opportunity_price``).

        Only the default zone's surplus feeds the separately billed loads;
        every other zone keeps the export price.
        """
        export_price = self._pv_opportunity_price
        if tariff_id != (self._cfg.default_tariff_id or ""):
            return export_price
        secondary_price = self._secondary_import_price(tariff_prices, device_states)
        zone_grid_w = self._default_zone_grid_power_w(device_states)
        site = device_states.get(self._grid_meter_id) if self._grid_meter_id else None
        if (
            secondary_price is None
            or zone_grid_w is None
            or site is None
            or site.power_w is None
        ):
            return export_price
        charge_w = sum(
            s.power_w
            for did in zone.storage_ids
            if (s := device_states.get(did)) is not None
            and s.power_w is not None
            and s.power_w > 0.0
        )
        return surplus_opportunity_price(
            site_grid_w=site.power_w,
            zone_grid_w=zone_grid_w,
            storage_charge_w=charge_w,
            export_price=export_price,
            secondary_price=secondary_price,
        )

    def _default_zone_grid_power_w(self, device_states: dict[str, Any]) -> float | None:
        """Return grid import power (W) for the default tariff zone's sub-meter.

        In Messkonzept 8 this is the household meter (Z2, Tibber), which
        measures only the household circuit — not the heatpump circuit.
        Returns ``None`` when the default tariff zone has no meter devices.
        """
        default_tariff = self._cfg.default_tariff_id or ""
        zone = self._tariff_zones.get(default_tariff)
        if zone is None or not zone.meter_ids:
            return None
        vals = [
            s.power_w
            for did in zone.meter_ids
            if (s := device_states.get(did)) is not None and s.power_w is not None
        ]
        return sum(vals) if vals else None

    def _tariff_label(self, tariff_id: str) -> str:
        """Display name of a tariff: its ``label``, or its id as words."""
        raw = (self._cfg.tariffs or {}).get(tariff_id) or {}
        return str(raw.get("label") or tariff_id.replace("_", " ").capitalize())

    def _flow_loads(self) -> list[tuple[str, str, str | None]]:
        """The loads the energy flows show apart from the household, as
        ``(device_id, purpose, own tariff)``: the chargers, and everything
        for heating and cooling.  A switch counts for the device it switches
        (see ``_energy_flows``); a consumer whose meter is part of another
        counted one is left out."""
        specs = self._cfg.devices
        own_tariff = {
            did: tariff_id
            for tariff_id, ids in self._secondary_consumers().items() for did in ids
        }
        shown = (Purpose.MOBILITY, Purpose.HEATING_COOLING)
        out: list[tuple[str, str, str | None]] = []
        for device in self._registry.all():
            spec = specs.get(device.device_id)
            if spec is None or device.category in (
                DeviceCategory.VEHICLE, DeviceCategory.METER, DeviceCategory.PV,
                DeviceCategory.BATTERY, DeviceCategory.SENSOR,
            ):
                continue
            purpose = device_purpose(spec, specs)
            if purpose not in shown:
                continue
            parent = specs.get(spec.included_in) if spec.included_in else None
            if parent is not None and device_purpose(parent, specs) in shown:
                continue
            out.append((device.device_id, purpose.value, own_tariff.get(device.device_id)))
        return out

    async def _energy_flows(self, start: datetime, end: datetime) -> dict[str, Any]:
        """Where the energy in ``[start, end)`` came from and where it went
        (``core/energy_flows``): consumption by purpose per bucket, grid energy
        and cost per tariff, and the flows between sources and sinks."""
        default_tariff = (
            self._cfg.default_tariff_id
            or next((t for t, c in self._cfg.tariffs.items() if tariff_direction(c) == IMPORT), "")
            or "default")
        now = datetime.now(UTC)
        hourly = end - start > timedelta(days=3) or start < now - HISTORY_5M_RETENTION
        bucket_h = 1.0 if hourly else 5.0 / 60.0

        async def series(device_id: str) -> dict[datetime, Any]:
            rows = await self._storage.query_history(device_id, start, end, hourly=hourly)
            return {r.timestamp: r for r in rows if start <= r.timestamp < end}

        def kw(rows: dict[datetime, Any], t: datetime) -> float:
            row = rows.get(t)
            return (row.power_w or 0.0) / 1000.0 if row is not None else 0.0

        grid = await series(self._grid_meter_id) if self._grid_meter_id else {}
        pv = [await series(d.device_id) for d in self._registry.by_category(DeviceCategory.PV)]
        batteries = {sc.device_id: (sc, await series(sc.device_id)) for sc in self._storage_constraints}

        # A switch and the device it switches are one load: the one with readings.
        specs = self._cfg.devices
        loads: dict[str, tuple[str, str | None, dict[datetime, Any]]] = {}
        for device_id, purpose, tariff_id in self._flow_loads():
            rows = await series(device_id)
            if any(r.power_w for r in rows.values()):
                loads[device_id] = (purpose, tariff_id, rows)
        for device_id in list(loads):
            spec = specs.get(device_id)
            if spec is not None and spec.controlled_by in loads:
                del loads[spec.controlled_by]

        # Prices: the default tariff's per accounting slot as it was booked,
        # the others from their tariff; the current price where neither knows.
        current = await self._fetch_tariff_prices(now)
        slots = await booked_slots(self, start - timedelta(hours=1), end)
        step = self._savings.step_minutes
        booked = {r["slot_start"]: r["import_price"] for r in slots if r.get("import_price")}
        hour_price: dict[tuple[str, datetime], float | None] = {}

        async def price(tariff_id: str, t: datetime) -> float | None:
            if tariff_id == default_tariff:
                return booked.get(slot_start(t, step)) or current.get(tariff_id)
            key = (tariff_id, t.replace(minute=0, second=0, microsecond=0))
            if key not in hour_price:
                value: float | None = None
                tariff = self._tariffs.get(tariff_id)
                if tariff is not None:
                    with contextlib.suppress(Exception):
                        value = await tariff.price_at(key[1])
                hour_price[key] = value if value and value > 0.0 else current.get(tariff_id)
            return hour_price[key]

        tariff_ids = list(dict.fromkeys([default_tariff, *(t for _, t, _ in loads.values() if t)]))
        capacity = sum(sc.capacity_kwh for sc, _ in batteries.values())
        buckets: list[FlowBucket] = []
        for t in sorted(grid):
            if grid[t].power_w is None:
                continue
            soc = [
                (rows[t].soc_pct, sc.capacity_kwh) for sc, rows in batteries.values()
                if t in rows and rows[t].soc_pct is not None
            ]
            buckets.append(FlowBucket(
                start=t,
                hours=bucket_h,
                grid_kw=grid[t].power_w / 1000.0,
                solar_kw=sum(abs(kw(rows, t)) for rows in pv),
                battery_kw=sum(kw(rows, t) for _, rows in batteries.values()),
                loads=[
                    MeasuredLoad(purpose, max(kw(rows, t), 0.0), tariff_id)
                    for purpose, tariff_id, rows in loads.values()
                ],
                prices={
                    tid: p for tid in tariff_ids if (p := await price(tid, t)) is not None
                },
                soc_pct=(
                    sum(s * c for s, c in soc) / sum(c for _, c in soc)
                    if soc and len(soc) == len(batteries) and capacity > 0 else None
                ),
            ))
        summary = summarize(buckets, default_tariff)

        own_tariff_loads: dict[str, list[str]] = defaultdict(list)
        for device_id, (_, tariff_id, _) in loads.items():
            if tariff_id:
                own_tariff_loads[tariff_id].append(self._label(device_id))
        several = len(summary.grid_kwh.keys() | set(tariff_ids)) > 1

        def node_label(node: str) -> str:
            if node.startswith(GRID_PREFIX):
                return f"Grid · {self._tariff_label(node[len(GRID_PREFIX):])}" if several else "Grid"
            return _FLOW_NODE_LABELS.get(node, node.replace("_", " ").capitalize())

        # Sources, then the batteries, then the sinks; a load on its own
        # tariff ends up next to its tariff's grid.
        sinks = [HOUSEHOLD, Purpose.MOBILITY.value, Purpose.HEATING_COOLING.value, EXPORT]
        ranks = [SOLAR, *(f"{GRID_PREFIX}{t}" for t in tariff_ids), BATTERY, *sinks]
        nodes = sorted(
            {n for pair in summary.flows for n in pair},
            key=lambda n: (ranks.index(n) if n in ranks else len(ranks), n),
        )
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "resolution": "1h" if hourly else "5m",
            "bucket_minutes": 60 if hourly else 5,
            "series": [
                {
                    "t": b.start.isoformat(),
                    "solar_kw": round(b.solar_kw, 4),
                    "soc_pct": None if b.soc_pct is None else round(b.soc_pct, 1),
                    "purposes_kw": {k: round(v, 4) for k, v in b.purposes_kw.items()},
                    # The batteries (+ = charging) and the grid connection.
                    "battery_kw": round(m.battery_kw, 4),
                    "import_kw": round(max(m.grid_kw, 0.0), 4),
                    "export_kw": round(max(-m.grid_kw, 0.0), 4),
                    # What came from the grid at each tariff (kW).
                    "imports_kw": _grid_by_tariff(b.flows, m.hours),
                }
                for m, b in zip(buckets, summary.series, strict=True)
            ],
            "totals": {
                "solar_kwh": round(summary.solar_kwh, 3),
                "export_kwh": round(summary.export_kwh, 3),
                "import_kwh": round(sum(summary.grid_kwh.values()), 3),
                "used_kwh": round(sum(summary.purposes_kwh.values()), 3),
                "purposes_kwh": {k: round(v, 3) for k, v in summary.purposes_kwh.items()},
            },
            "tariffs": [
                {
                    "tariff_id": tid,
                    "label": self._tariff_label(tid),
                    "default": tid == default_tariff,
                    "devices": own_tariff_loads.get(tid, []),
                    "import_kwh": round(summary.grid_kwh.get(tid, 0.0), 3),
                    "cost_eur": (
                        None if (c := summary.grid_cost.get(tid, 0.0)) is None else round(c, 4)
                    ),
                }
                for tid in tariff_ids
            ],
            "nodes": [
                {
                    "id": n, "label": node_label(n),
                    "kind": "source" if n == SOLAR or n.startswith(GRID_PREFIX)
                    else "storage" if n == BATTERY else "sink",
                }
                for n in nodes
            ],
            "flows": [
                {"source": s, "target": t, "kwh": round(v, 3)}
                for (s, t), v in sorted(summary.flows.items()) if v >= 0.0005
            ],
        }
