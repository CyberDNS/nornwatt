"""OnPowerLearner — learns the power a switched load draws while it is on.

A switch (plug, relay) that measures its power (``capabilities.power_w``
bound) learns its *power while on* from Home Assistant's state history of
the switch and of the power sensor (full resolution).  Nothing to
configure::

    - id: cooler_plug
      category: switch
      type: homeassistant_switch
      capabilities:
        switch: { entity: switch.cooler_plug }
        power_w: { entity: sensor.cooler_plug_power }
      params: { rated_power_w: 150 }   # optional: a starting value only

The learned value is the typical draw while the load runs: the
time-weighted median of the power readings while the switch is on, leaving
out the first minutes after each switch-on (start-up current), the last
minute before each switch-off, unavailable readings and the minutes in which
the load idles behind a switched-on plug (its own thermostat is satisfied).

It replaces ``rated_power_w`` once enough on-time is measured
(``MIN_ON_HOURS`` in at least ``MIN_RUNS`` runs): in the plan, the savings
accounting, the control loop's setpoints and the self-test.  Until then the
configured value is used; without one the power is not known yet and the
load it switches is not planned.  Live readings always come from the
sensor; the value in use only fills in while the sensor has no reading.

``learning: false`` on the switch turns it off.  The result is kept in
``learned_models/on_power_<id>.json``.
"""

from __future__ import annotations

import asyncio
import bisect
import json
import logging
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ...core.device_model import (
    Capability,
    DeviceCategory,
    DeviceConfigError,
    DeviceSpec,
)

_log = logging.getLogger(__name__)

MIN_ON_HOURS = 2.0
"""Measured running time the learned value needs before it is used."""
MIN_RUNS = 3
"""Runs (switch-on to switch-off) the learned value needs before it is used."""
SETTLE = timedelta(minutes=3)
"""Left out after each switch-on: start-up current, a compressor coming up."""
TAIL = timedelta(minutes=1)
"""Left out before each switch-off (the switch's change is recorded late)."""
RUNNING_SHARE = 0.25
"""A reading below this share of the high on-power (its 90th percentile) is a
load idling behind a switched-on plug, not running."""
MIN_RUNNING_W = 5.0
"""Readings below this are never running (a plug's own standby)."""
MIN_RUN = timedelta(minutes=1)
"""A run counts once it has this much running time after the margins."""

_ON_STATES = {"on", "true", "1"}
_GAP_STATES = {"unavailable", "unknown", "none", ""}


# ---------------------------------------------------------------------------
# Estimate (pure)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OnPowerEstimate:
    """What the history says about a switched load's power while on."""

    power_w: float
    """Typical draw while running (time-weighted median, W)."""
    low_w: float
    """10th percentile of the running readings (W)."""
    high_w: float
    """90th percentile of the running readings (W)."""
    on_hours: float
    """Running time the estimate rests on (after the margins)."""
    runs: int
    fitted_at: str = ""
    history_days: float = 0.0

    @property
    def confident(self) -> bool:
        return self.on_hours >= MIN_ON_HOURS and self.runs >= MIN_RUNS

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> OnPowerEstimate:
        return cls(
            power_w=float(data["power_w"]), low_w=float(data.get("low_w", data["power_w"])),
            high_w=float(data.get("high_w", data["power_w"])),
            on_hours=float(data.get("on_hours", 0.0)), runs=int(data.get("runs", 0)),
            fitted_at=str(data.get("fitted_at", "")),
            history_days=float(data.get("history_days", 0.0)),
        )


@dataclass(frozen=True)
class Run:
    """One switch-on to switch-off, for the diagnostics."""

    start: datetime
    end: datetime
    running_h: float
    median_w: float | None


Rows = Sequence[tuple[datetime, float | None]]


def switch_intervals(
    rows: Iterable[tuple[datetime, str]], end: datetime,
) -> list[tuple[datetime, datetime]]:
    """``(on, off)`` per run of a switch's state history; a run still on
    ends at *end*.  An unavailable switch ends the run."""
    out: list[tuple[datetime, datetime]] = []
    since: datetime | None = None
    for ts, state in rows:
        on = str(state).strip().lower() in _ON_STATES
        if on and since is None:
            since = ts
        elif not on and since is not None:
            out.append((since, ts))
            since = None
    if since is not None and end > since:
        out.append((since, end))
    return out


def _segments(
    rows: Rows, start: datetime, end: datetime, times: Sequence[datetime] | None = None,
) -> list[tuple[float, float]]:
    """``(value, hours)`` of a step series (sorted by time) within
    ``[start, end]``; each reading holds until the next one, gaps (``None``)
    are left out.  *times*: the rows' timestamps, to find *start* by
    bisection; only the rows within the window are visited."""
    if times is None:
        times = [ts for ts, _ in rows]
    # The reading in force at *start*: the last one at or before it.
    i = max(0, bisect.bisect_right(times, start) - 1)
    out: list[tuple[float, float]] = []
    n = len(rows)
    while i < n:
        ts, value = rows[i]
        if ts >= end:
            break
        nxt = rows[i + 1][0] if i + 1 < n else end
        a, b = max(ts, start), min(nxt, end)
        if value is not None and b > a:
            out.append((value, (b - a).total_seconds() / 3600.0))
        i += 1
    return out


def _quantile(segments: Sequence[tuple[float, float]], q: float) -> float:
    """Time-weighted quantile *q* of ``(value, hours)`` segments."""
    ordered = sorted(segments)
    total = sum(h for _, h in ordered)
    acc = 0.0
    for value, h in ordered:
        acc += h
        if acc >= q * total:
            return value
    return ordered[-1][0]


def estimate_on_power(
    switch_rows: Iterable[tuple[datetime, str]],
    power_rows: Rows,
    end: datetime,
    *,
    fitted_at: str = "",
    history_days: float = 0.0,
) -> tuple[OnPowerEstimate | None, list[Run]]:
    """The power while running from a switch's and its power sensor's
    history (W, ``None`` for a gap); ``(None, runs)`` without running time."""
    power_rows = sorted(power_rows, key=lambda r: r[0])
    times = [ts for ts, _ in power_rows]
    per_run: list[tuple[datetime, datetime, list[tuple[float, float]]]] = []
    for on, off in switch_intervals(switch_rows, end):
        a, b = on + SETTLE, off - TAIL
        per_run.append((on, off, _segments(power_rows, a, b, times) if b > a else []))
    every = [s for _, _, segs in per_run for s in segs if s[0] >= MIN_RUNNING_W]
    runs: list[Run] = []
    if not every:
        return None, [Run(on, off, 0.0, None) for on, off, _ in per_run]
    floor = max(MIN_RUNNING_W, RUNNING_SHARE * _quantile(every, 0.9))
    running: list[tuple[float, float]] = []
    count = 0
    for on, off, segs in per_run:
        mine = [s for s in segs if s[0] >= floor]
        hours = sum(h for _, h in mine)
        runs.append(Run(on, off, hours, _quantile(mine, 0.5) if mine else None))
        if hours * 3600.0 >= MIN_RUN.total_seconds():
            count += 1
            running += mine
    if not running:
        return None, runs
    est = OnPowerEstimate(
        power_w=round(_quantile(running, 0.5), 1),
        low_w=round(_quantile(running, 0.1), 1),
        high_w=round(_quantile(running, 0.9), 1),
        on_hours=round(sum(h for _, h in running), 3),
        runs=count,
        fitted_at=fitted_at,
        history_days=history_days,
    )
    return est, runs


def _numbers(rows: Iterable[tuple[datetime, str]], factor: float) -> list[tuple[datetime, float | None]]:
    out: list[tuple[datetime, float | None]] = []
    for ts, raw in rows:
        try:
            value: float | None = float(raw) * factor
        except (TypeError, ValueError):
            value = None
        if value is not None and math.isnan(value):
            value = None
        out.append((ts, value))
    return out


def _difference(a: Rows, b: Rows) -> list[tuple[datetime, float | None]]:
    """``a - b`` of two step series (a split import/export pair)."""
    stamps = sorted({ts for ts, _ in a} | {ts for ts, _ in b})
    out: list[tuple[datetime, float | None]] = []
    ia = ib = -1
    for ts in stamps:
        while ia + 1 < len(a) and a[ia + 1][0] <= ts:
            ia += 1
        while ib + 1 < len(b) and b[ib + 1][0] <= ts:
            ib += 1
        va = a[ia][1] if ia >= 0 else None
        vb = b[ib][1] if ib >= 0 else None
        out.append((ts, None if va is None or vb is None else va - vb))
    return out


def _power_rows(
    raw: Sequence[Iterable[tuple[datetime, str]]], factors: Sequence[float], invert: bool,
) -> list[tuple[datetime, float | None]]:
    """The power (W) of one entity's history, or of a split import/export pair."""
    series = [_numbers(rows, f) for rows, f in zip(raw, factors, strict=True)]
    rows = _difference(series[0], series[1]) if len(series) == 2 else series[0]
    if invert:
        rows = [(ts, None if v is None else -v) for ts, v in rows]
    return rows


# ---------------------------------------------------------------------------
# Learner
# ---------------------------------------------------------------------------


class OnPowerLearner:
    """Keeps the learned power while on of one switch up to date."""

    def __init__(
        self,
        device_id: str,
        ha_client: Any,
        *,
        switch_entity: str,
        power_binding: Any,
        configured_w: float | None,
        label: str = "",
        controls: Sequence[str] = (),
        history_days: float = 10.0,
        refit_interval_h: float = 6.0,
        model_path: Path | None = None,
    ) -> None:
        self._device_id = device_id
        self._ha = ha_client
        self._switch_entity = switch_entity
        self._binding = power_binding
        self.configured_w = configured_w
        self.label = label
        self.controls = tuple(controls)
        """The thermal loads this switch runs (their pages show it too)."""
        self._history = timedelta(days=history_days)
        self._refit_interval = timedelta(hours=refit_interval_h)
        self._model_path = model_path
        self._estimate: OnPowerEstimate | None = self._load()
        self._runs: list[Run] = []
        self._last_attempt: datetime | None = None
        self._last_error: str | None = None
        self._task: asyncio.Task | None = None

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def id(self) -> str:
        return f"on_power:{self._device_id}"

    @property
    def estimate(self) -> OnPowerEstimate | None:
        return self._estimate

    @property
    def in_use(self) -> bool:
        """The learned value replaces the configured one."""
        return self._estimate is not None and self._estimate.confident

    def power_w(self) -> float | None:
        """The power while on in use: learned once confident, else the
        configured value, else ``None`` (not known yet)."""
        if self.in_use:
            assert self._estimate is not None
            return self._estimate.power_w
        return self.configured_w

    @property
    def source(self) -> str:
        """``learned`` / ``configured`` / ``unknown``: where ``power_w`` comes from."""
        if self.in_use:
            return "learned"
        return "configured" if self.configured_w is not None else "unknown"

    # -- refit -------------------------------------------------------------

    def schedule_refit(self) -> None:
        """Start a background refit when due, at most one at a time."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.maybe_refit())

    async def maybe_refit(self, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        if self._last_attempt is not None and now - self._last_attempt < self._refit_interval:
            return
        await self.refit(now)

    async def refit(self, now: datetime | None = None) -> OnPowerEstimate | None:
        """Fetch the history and estimate.  A new estimate that is not
        confident does not replace a confident one (a load that did not run
        within the history Home Assistant keeps)."""
        now = now or datetime.now(UTC)
        self._last_attempt = now
        try:
            switch_rows, power_rows = await self._history_rows(now)
        except Exception as exc:  # noqa: BLE001 — HA unreachable etc.
            self._last_error = f"history fetch failed: {exc}"
            _log.warning("%s: %s", self.id, self._last_error)
            return None
        # Days of full-resolution readings: off the event loop.
        est, runs = await asyncio.to_thread(
            estimate_on_power,
            switch_rows, power_rows, now, fitted_at=now.isoformat(),
            history_days=round(self._history.total_seconds() / 86400.0, 1),
        )
        self._runs = runs
        if est is None:
            self._last_error = ("the switch was not on in the history" if not runs
                                else "no power measured while the switch was on")
            _log.info("%s: no power while on learned — %s", self.id, self._last_error)
            return None
        self._last_error = None
        if est.confident or self._estimate is None or not self._estimate.confident:
            self._estimate = est
            self._save()
        _log.info("%s: power while on %.0f W (%.1f h in %d runs%s)", self.id, est.power_w,
                  est.on_hours, est.runs, "" if est.confident else ", not enough yet")
        return est

    async def _history_rows(self, now: datetime) -> tuple[list, list]:
        b = self._binding
        power_ids = list(b.entity_ids)
        hist = await self._ha.get_history([self._switch_entity, *power_ids],
                                          start=now - self._history, end=now)
        factors = [await self._factor(eid) for eid in power_ids]
        rows = await asyncio.to_thread(
            _power_rows, [hist.get(eid, []) for eid in power_ids], factors, b.invert_sign)
        return hist.get(self._switch_entity, []), rows

    async def _factor(self, entity_id: str) -> float:
        """Scale × the entity's unit to W (history rows carry no unit)."""
        from .._homeassistant.bindings import ValueKind, _convert
        unit = None
        try:
            state = await self._ha.get_entity(entity_id)
            unit = state.attributes.get("unit_of_measurement") if state is not None else None
        except Exception:  # noqa: BLE001 — read as W
            unit = None
        return _convert(1.0, ValueKind.POWER, unit) * float(self._binding.scale or 1.0)

    # -- diagnostics -------------------------------------------------------

    def diagnostics_reason(self) -> str:
        return self._last_error or "unknown"

    def summary(self) -> dict[str, Any]:
        """Learned vs. configured, and which is in use (config UI, device page)."""
        est = self._estimate
        return {
            "power_w": self.power_w(),
            "source": self.source,
            "in_use": self.in_use,
            "configured_w": self.configured_w,
            "learned_w": est.power_w if est else None,
            "low_w": est.low_w if est else None,
            "high_w": est.high_w if est else None,
            "on_hours": est.on_hours if est else 0.0,
            "runs": est.runs if est else 0,
            "fitted_at": est.fitted_at if est else None,
            "min_on_hours": MIN_ON_HOURS,
            "min_runs": MIN_RUNS,
        }

    async def diagnostics(self, *, detail: bool = True) -> dict[str, Any]:
        est = self._estimate
        if est is None:
            status = "configured" if self.configured_w is not None else "no_model"
        else:
            status = "learned" if est.confident else "collecting"
        out: dict[str, Any] = {
            "id": self.id,
            "kind": "on_power",
            # A switch that runs a thermal load is part of that load's page.
            "device_id": self.controls[0] if self.controls else self._device_id,
            "switch_id": self._device_id,
            "label": self.label or self._device_id,
            "status": status,
            "last_error": self._last_error,
            "entities": {"switch": self._switch_entity,
                         "power": list(self._binding.entity_ids)},
            "settle_min": SETTLE.total_seconds() / 60.0,
            "tail_min": TAIL.total_seconds() / 60.0,
            **self.summary(),
        }
        if detail:
            out["recent_runs"] = [
                {"start": r.start.isoformat(), "end": r.end.isoformat(),
                 "running_h": round(r.running_h, 3),
                 "median_w": round(r.median_w, 1) if r.median_w is not None else None}
                for r in self._runs[-30:]
            ]
        return out

    # -- persistence -------------------------------------------------------

    def _load(self) -> OnPowerEstimate | None:
        if self._model_path is None or not self._model_path.exists():
            return None
        try:
            return OnPowerEstimate.from_dict(json.loads(self._model_path.read_text()))
        except Exception as exc:  # noqa: BLE001
            _log.warning("%s: could not read %s: %s", self.id, self._model_path, exc)
            return None

    def _save(self) -> None:
        if self._model_path is None or self._estimate is None:
            return
        try:
            self._model_path.parent.mkdir(parents=True, exist_ok=True)
            self._model_path.write_text(json.dumps(self._estimate.to_dict()))
        except OSError as exc:
            _log.warning("%s: could not save %s: %s", self.id, self._model_path, exc)


def build_on_power_learners(
    devices: Mapping[str, DeviceSpec], ha_client: Any, data_dir: Path | None,
) -> dict[str, OnPowerLearner]:
    """One learner per switch with a bound power sensor, unless it has
    ``learning: false``.  The power binding must read entity states (no
    attribute): the history has no attributes."""
    from .._homeassistant.bindings import parse_bindings

    out: dict[str, OnPowerLearner] = {}
    if ha_client is None:
        return out
    for spec in devices.values():
        if spec.category is not DeviceCategory.SWITCH or spec.learning is False:
            continue
        switch_entity = (spec.capabilities.get(Capability.SWITCH) or {}).get("entity")
        if Capability.POWER_W not in spec.capabilities or not switch_entity:
            continue
        try:
            binding = parse_bindings(spec.id, spec.type, spec.plugin_config(),
                                     {Capability.POWER_W}).get(Capability.POWER_W)
        except DeviceConfigError:
            continue
        if binding is None or binding.attribute or binding.entities:
            _log.info("on_power:%s: the power binding reads an attribute — not learned", spec.id)
            continue
        rated = spec.params.get("rated_power_w")
        out[spec.id] = OnPowerLearner(
            spec.id, ha_client,
            switch_entity=str(switch_entity),
            power_binding=binding,
            configured_w=float(rated) if rated is not None else None,
            label=spec.display_name,
            controls=[d.id for d in devices.values()
                      if d.category is DeviceCategory.THERMAL_LOAD and d.controlled_by == spec.id],
            model_path=(data_dir / "learned_models" / f"on_power_{spec.id}.json")
            if data_dir else None,
        )
    return out


# ---------------------------------------------------------------------------
# A power sensor that is there but not bound
# ---------------------------------------------------------------------------


async def find_unbound_power_sensors(
    switches: Mapping[str, str], ha_client: Any,
) -> dict[str, str]:
    """Switch id → a power sensor of the same Home Assistant device that is
    not bound, for the switches (*switches*: id → switch entity) without a
    power sensor.  Empty when the registry cannot be read."""
    if not switches or ha_client is None:
        return {}
    devices = await ha_client.entity_devices()
    if not devices:
        return {}
    siblings: dict[str, list[str]] = {}
    for entity_id, ha_device in devices.items():
        siblings.setdefault(ha_device, []).append(entity_id)
    out: dict[str, str] = {}
    for switch_id, switch_entity in switches.items():
        ha_device = devices.get(switch_entity)
        if ha_device is None:
            continue
        for entity_id in sorted(siblings.get(ha_device, [])):
            if entity_id == switch_entity or not entity_id.startswith("sensor."):
                continue
            try:
                state = await ha_client.get_entity(entity_id)
            except Exception as exc:  # noqa: BLE001 — a hint only
                _log.debug("Reading %s failed: %s", entity_id, exc)
                continue
            if state is not None and state.attributes.get("device_class") == "power":
                out[switch_id] = entity_id
                break
    return out


def switches_without_power_sensor(devices: Mapping[str, DeviceSpec]) -> dict[str, str]:
    """Switch id → its switch entity, of the switches without ``power_w``."""
    out: dict[str, str] = {}
    for spec in devices.values():
        if spec.category is not DeviceCategory.SWITCH or Capability.POWER_W in spec.capabilities:
            continue
        entity = (spec.capabilities.get(Capability.SWITCH) or {}).get("entity")
        if isinstance(entity, str) and entity:
            out[spec.id] = entity
    return out
