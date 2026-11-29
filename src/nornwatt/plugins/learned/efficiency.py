"""EfficiencyLearner: learns a battery's efficiency, conversion loss and
self-consumption.

From the controller's own measurement history (AC power and SoC per
5 minutes), the energy balance (``core/battery_efficiency``) fits the loss
terms of the battery model: one efficiency per direction, a constant
self-consumption (``self_consumption_w``) and, when the history tells it
apart from the efficiency, the fixed loss while converting
(``charge_loss_w`` / ``discharge_loss_w``; otherwise the configured ones
stay).

A battery that reports its battery-side power (``battery_power_w``) has its
efficiency and fixed loss per direction measured directly instead
(``core/battery_conversion``).  The energy balance then only fits the
self-consumption with those as given, and the larger of that and the
battery-side power measured while idle is used: the real battery's stored
energy follows its SoC readings in the savings accounting, so the
uncontrolled house must not lose less than they show.  The measured values
also go to the device's commands (``command_model``), whatever the mode.

Configured on the storage device::

    - id: zendure
      category: battery
      params:
        charge_efficiency: 0.95      # used until the estimate is confident,
        discharge_efficiency: 0.95   # and always with efficiency: configured
        self_consumption_w: 0
        charge_loss_w: 0
        discharge_loss_w: 0
        efficiency: learned          # default: configured
        efficiency_learning:         # all optional
          history_days: 90
          refit_interval_h: 6

Every battery is learned, so the Learning tab can compare learned and
configured values before you switch one to ``learned``.  The windows are
kept in ``learned_models/efficiency_<id>.json``, so the estimate can look
back further than the measurement history is kept.

Once in use, the learned values are used by the **plan** and by the savings
accounting's uncontrolled house: the real house's losses are what the SoC
readings show, so the uncontrolled house, which would have the same battery,
must not run on the configured (usually better) values.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ...core.battery_conversion import ConversionEstimate, ConversionMeasurement
from ...core.battery_efficiency import (
    BalanceEstimate,
    BalanceWindow,
    find_balance_windows,
    find_energy_windows,
    fit_balance,
)
from ...core.device_model import DeviceSpec
from ...core.models import StorageConstraints

_log = logging.getLogger(__name__)

ENERGY_HISTORY = timedelta(days=730)
"""How far back power without SoC (imported) is used: month-long windows
need many months, and the import reaches two years back."""


class EfficiencyLearner:
    """Keeps the learned efficiency and self-consumption of one battery up to date."""

    def __init__(
        self,
        constraints: StorageConstraints,
        storage: Any,
        *,
        mode: str = "configured",
        label: str = "",
        history_days: float = 90.0,
        refit_interval_h: float = 6.0,
        model_path: Path | None = None,
    ) -> None:
        self.constraints = constraints
        self._storage = storage
        self.mode = mode if mode in ("configured", "learned") else "configured"
        self.label = label or constraints.device_id.replace("_", " ").title()
        self._history = timedelta(days=history_days)
        self._refit_interval = timedelta(hours=refit_interval_h)
        self._model_path = model_path
        self._windows: list[BalanceWindow] = []
        self._balance: BalanceEstimate | None = None
        self._soc_check: BalanceEstimate | None = None
        self._conversion = ConversionMeasurement(
            constraints.max_charge_kw * 1000.0, constraints.max_discharge_kw * 1000.0,
            constraints.standby_w,
        )
        self._measured: ConversionEstimate | None = None
        self._last_save: datetime | None = None
        self._load()
        self._last_attempt: datetime | None = None
        self._last_error: str | None = None
        self._series: list[dict[str, Any]] = []
        self._task: asyncio.Task | None = None

    @property
    def device_id(self) -> str:
        return self.constraints.device_id

    @property
    def id(self) -> str:
        return f"efficiency:{self.device_id}"

    @property
    def balance(self) -> BalanceEstimate | None:
        return self._balance

    @property
    def confident(self) -> bool:
        return self._balance is not None and self._balance.confident

    @property
    def measured(self) -> ConversionEstimate | None:
        """The inverter's efficiency and fixed loss measured from battery-side
        power, when the battery reports it."""
        return self._measured

    @property
    def measured_confident(self) -> bool:
        return self._measured is not None and self._measured.confident

    @property
    def in_use(self) -> bool:
        """True when the plan runs on the learned values."""
        return self.mode == "learned" and (self.confident or self.measured_confident)

    def observe(self, ts: datetime, ac_w: float | None, battery_w: float | None) -> None:
        """One reading of a battery that reports its battery-side power."""
        if battery_w is None:
            return
        self._conversion.observe(ts, ac_w, battery_w)
        if self._last_save is None:
            self._last_save = ts
        elif ts - self._last_save >= timedelta(minutes=15):
            self._last_save = ts
            self._measured = self._conversion.estimate()
            self._save()

    def _self_consumption_w(self, sc: StorageConstraints) -> float:
        """With measured conversion: the larger of the battery-side power
        while idle and what the SoC balance shows as lost beyond the
        measured conversion (see the module docstring)."""
        found = []
        if self._measured is not None and self._measured.self_consumption_w is not None:
            found.append(self._measured.self_consumption_w)
        if self.confident and self._balance is not None and self._balance.efficiency_given:
            found.append(self._balance.self_consumption_w)
        return max(found) if found else sc.self_consumption_w

    def apply(self, sc: StorageConstraints) -> StorageConstraints:
        """*sc* with the learned values when they are in use, else unchanged.

        Measured conversion (battery-side power) comes first: efficiency and
        fixed loss per direction as measured.  Otherwise the energy balance
        gives one efficiency per direction; a configured asymmetry is kept
        by scaling the configured pair (their ratio stays, their product
        matches the learned round trip), and a learned fixed loss is one
        value for both directions."""
        if not self.in_use:
            return sc
        if self.measured_confident:
            m = self._measured
            assert m is not None and m.charge is not None and m.discharge is not None
            return sc.model_copy(update={
                "charge_efficiency": m.charge.efficiency,
                "discharge_efficiency": m.discharge.efficiency,
                "charge_loss_w": m.charge.loss_w,
                "discharge_loss_w": m.discharge.loss_w,
                "self_consumption_w": self._self_consumption_w(sc),
            })
        if self._balance is None or not self._balance.confident or self._balance.efficiency_given:
            return sc  # fitted around a measurement that is no longer confident
        eta = self._balance.efficiency
        k = math.sqrt(sc.charge_efficiency / sc.discharge_efficiency) if sc.discharge_efficiency > 0 else 1.0
        update: dict[str, float] = {
            "charge_efficiency": round(min(1.0, eta * k), 4),
            "discharge_efficiency": round(min(1.0, eta / k), 4),
            "self_consumption_w": self._balance.self_consumption_w,
        }
        if self._balance.conversion_loss_learned:
            update["charge_loss_w"] = self._balance.charge_loss_w
            update["discharge_loss_w"] = self._balance.discharge_loss_w
        return sc.model_copy(update=update)

    def command_model(self) -> dict[str, float] | None:
        """The measured values for the device's own conversion of setpoints
        (AC ↔ battery side), whatever the mode; None while they are not
        measured well enough (the device then uses the configured ones)."""
        if not self.measured_confident:
            return None
        m = self._measured
        assert m is not None and m.charge is not None and m.discharge is not None
        model = {
            "charge_efficiency": m.charge.efficiency,
            "discharge_efficiency": m.discharge.efficiency,
            "charge_loss_w": m.charge.loss_w,
            "discharge_loss_w": m.discharge.loss_w,
        }
        if m.self_consumption_w is not None:
            model["self_consumption_w"] = m.self_consumption_w
        return model

    # -- fitting -----------------------------------------------------------

    def schedule_refit(self) -> None:
        """Start a background refit when due (at most one at a time)."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.maybe_refit())

    async def maybe_refit(self, now: datetime | None = None) -> None:
        now = now or datetime.now(timezone.utc)
        if self._last_attempt is not None and now - self._last_attempt < self._refit_interval:
            return
        await self.refit(now)

    async def refit(self, now: datetime | None = None) -> BalanceEstimate | None:
        """Find windows in the measurement history, merge them with the kept
        ones and re-fit.  Keeps the previous estimate on failure."""
        now = now or datetime.now(timezone.utc)
        self._last_attempt = now
        sc = self.constraints
        try:
            if hasattr(self._storage, "query_learning_history"):
                # Hourly rows (measured or imported from Home Assistant) up to
                # where the 5-minute rows begin, then the 5-minute rows; power
                # without SoC counts in month-long windows, so it is read
                # further back (ENERGY_HISTORY).
                samples = await self._storage.query_learning_history(
                    sc.device_id, now - max(self._history, ENERGY_HISTORY), now)
            else:
                samples = await self._storage.query_power_soc(sc.device_id, now - self._history, now)
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"history query failed: {exc}"
            _log.warning("%s: %s", self.id, self._last_error)
            return None
        recent = [s for s in samples if s[0] >= now - self._history]
        self._series = _series(recent)
        windows = find_balance_windows(
            recent, sc.capacity_kwh, standby_w=sc.standby_w, max_soc_pct=sc.max_soc_pct,
        ) + find_energy_windows(samples, standby_w=sc.standby_w)
        # Kept windows from before the history now available, plus all found now.
        first = samples[0][0] if samples else now
        cutoff = now - self._history
        self._windows = _merge_windows(self._windows, windows, first, cutoff, now - ENERGY_HISTORY)
        configured = {"charge_loss_w": sc.charge_loss_w, "discharge_loss_w": sc.discharge_loss_w}
        self._conversion.prune(now, self._history)
        self._measured = self._conversion.estimate()
        self._soc_check = None
        if self.measured_confident:
            m = self._measured
            assert m is not None and m.charge is not None and m.discharge is not None
            # Conversion as measured; the balance only finds what the SoC
            # shows as lost beyond it.  The free fit stays as a cross-check.
            self._balance = fit_balance(
                self._windows, sc.capacity_kwh, fitted_at=now,
                charge_loss_w=m.charge.loss_w, discharge_loss_w=m.discharge.loss_w,
                efficiencies=(m.charge.efficiency, m.discharge.efficiency),
            )
            self._soc_check = fit_balance(self._windows, sc.capacity_kwh, fitted_at=now, **configured)
            _log.info(
                "%s: measured at the battery: charging η %.3f − %.0f W, discharging η %.3f − %.0f W, "
                "idle %s W; planned self-consumption %.0f W",
                self.id, m.charge.efficiency, m.charge.loss_w, m.discharge.efficiency,
                m.discharge.loss_w,
                "—" if m.self_consumption_w is None else f"{m.self_consumption_w:.0f}",
                self._self_consumption_w(sc),
            )
        else:
            self._balance = fit_balance(self._windows, sc.capacity_kwh, fitted_at=now, **configured)
        if self._balance is None:
            self._last_error = "not enough rest-to-rest windows yet"
        else:
            self._last_error = None
            b = self._balance
            _log.info(
                "%s: SoC balance: η %.3f per direction%s, conversion loss %.0f / %.0f W (%s), "
                "self-consumption %.0f W from %d windows over %.1f days%s",
                self.id, b.efficiency, " (measured)" if b.efficiency_given else "",
                b.charge_loss_w, b.discharge_loss_w,
                "learned" if b.conversion_loss_learned
                else ("measured" if b.efficiency_given else "configured"),
                b.self_consumption_w, b.windows, b.days,
                "" if b.confident else " (not yet confident)",
            )
        self._save()
        return self._balance

    # -- diagnostics -------------------------------------------------------

    def diagnostics_reason(self) -> str:
        return self._last_error or "unknown"

    def summary(self) -> dict[str, Any]:
        """Configured vs. learned values, for ``/api/config``."""
        sc = self.constraints
        bal = self._balance
        return {
            "mode": self.mode,
            "in_use": self.in_use,
            "confident": self.confident,
            "learned_round_trip": round(bal.round_trip, 4) if bal else None,
            "learned_efficiency": bal.efficiency if bal else None,
            "learned_self_consumption_w": bal.self_consumption_w if bal else None,
            "learned_conversion_loss_w": (
                bal.charge_loss_w if bal and bal.conversion_loss_learned else None),
            "measured": self._measured.to_dict() if self._measured else None,
            "balance": bal.to_dict() if bal else None,
            "configured_round_trip": round(sc.charge_efficiency * sc.discharge_efficiency, 4),
            "configured_self_consumption_w": sc.self_consumption_w,
            "configured_charge_loss_w": sc.charge_loss_w,
            "configured_discharge_loss_w": sc.discharge_loss_w,
        }

    async def diagnostics(self, *, detail: bool = True) -> dict[str, Any]:
        """Learning-tab payload; without the windows and the chart series with
        ``detail=False`` (the Learning overview)."""
        if self._last_attempt is None:
            await self.refit()
        sc = self.constraints
        bal = self._balance
        if self.in_use:
            status = "learned"
        elif bal is None and not self._conversion.has_data:
            status = "no_model"
        elif not (bal and bal.confident) and not self.measured_confident:
            status = "collecting"
        else:
            status = "observing"
        planned = self.apply(sc)
        out = {
            "id": self.id,
            "kind": "efficiency",
            "device_id": sc.device_id,
            "label": self.label,
            "status": status,
            "mode": self.mode,
            "last_error": self._last_error,
            "fitted_at": bal.fitted_at if bal else None,
            "history_days": self._history.total_seconds() / 86400.0,
            "capacity_kwh": sc.capacity_kwh,
            "standby_w": sc.standby_w,
            "configured": {
                "charge_efficiency": sc.charge_efficiency,
                "discharge_efficiency": sc.discharge_efficiency,
                "round_trip": round(sc.charge_efficiency * sc.discharge_efficiency, 4),
                "self_consumption_w": sc.self_consumption_w,
                "charge_loss_w": sc.charge_loss_w,
                "discharge_loss_w": sc.discharge_loss_w,
            },
            "planned": {
                "charge_efficiency": planned.charge_efficiency,
                "discharge_efficiency": planned.discharge_efficiency,
                "self_consumption_w": planned.self_consumption_w,
                "charge_loss_w": planned.charge_loss_w,
                "discharge_loss_w": planned.discharge_loss_w,
            },
            "balance": bal.to_dict() if bal else None,
            # Battery-side power: the inverter measured directly, and what the
            # SoC balance alone would say (cross-check).
            "measured": self._measured.to_dict() if self._measured else None,
            "soc_check": self._soc_check.to_dict() if self._soc_check else None,
        }
        if not detail:
            return out
        return {
            **out,
            "windows": [w.to_dict() for w in self._windows],
            "series": self._series,
        }

    # -- persistence -------------------------------------------------------

    def _load(self) -> None:
        if self._model_path is None or not self._model_path.exists():
            return
        try:
            data = json.loads(self._model_path.read_text())
            self._windows = [BalanceWindow.from_dict(w) for w in data.get("balance_windows", [])]
            if data.get("balance"):
                self._balance = BalanceEstimate.from_dict(data["balance"])
            if data.get("conversion"):
                self._conversion.load(data["conversion"])
                self._measured = self._conversion.estimate()
        except Exception as exc:  # noqa: BLE001
            _log.warning("%s: could not read %s: %s", self.id, self._model_path, exc)

    def _save(self) -> None:
        if self._model_path is None:
            return
        data = {
            "balance_windows": [w.to_dict() for w in self._windows],
            "balance": self._balance.to_dict() if self._balance else None,
            "conversion": self._conversion.to_dict(),
        }
        try:
            self._model_path.parent.mkdir(parents=True, exist_ok=True)
            self._model_path.write_text(json.dumps(data))
        except OSError as exc:
            _log.warning("%s: could not save %s: %s", self.id, self._model_path, exc)


def _merge_windows(
    kept: list[BalanceWindow],
    found: list[BalanceWindow],
    first: datetime,
    soc_cutoff: datetime,
    energy_cutoff: datetime,
) -> list[BalanceWindow]:
    """The windows to fit: those *found* in the history now available and
    the *kept* ones the history no longer shows.

    The hours a window spent converting are only known while its 5-minute
    rows exist; found again later in the hourly rows, a window has lost
    them.  A kept window that knows them therefore replaces the windows
    found without them in the same time (windows of one kind never overlap).
    """
    def in_range(w: BalanceWindow) -> bool:
        return w.start >= (soc_cutoff if w.soc_known else energy_cutoff)

    def overlaps(w: BalanceWindow, others: list[BalanceWindow]) -> bool:
        return any(o.soc_known == w.soc_known and o.start < w.end and w.start < o.end
                   for o in others)

    kept = [w for w in kept if in_range(w)]
    chosen = [w for w in found if w.active_known]
    chosen += [w for w in kept if w.active_known and not overlaps(w, chosen)]
    chosen += [w for w in found if not w.active_known and not overlaps(w, chosen)]
    chosen += [w for w in kept if w.end < first and not overlaps(w, chosen)]
    return sorted(chosen, key=lambda w: w.start)


def _series(samples: list[tuple]) -> list[dict[str, Any]]:
    """SoC (last reading) and mean power per 15 minutes, for the chart."""
    out: list[dict[str, Any]] = []
    bucket: datetime | None = None
    soc: float | None = None
    p_sum = 0.0
    n = 0

    def flush() -> None:
        if bucket is not None and n:
            out.append({"t": bucket.isoformat(), "soc_pct": soc, "power_w": round(p_sum / n)})

    for ts, power, s, *_ in samples:
        b = ts.replace(minute=ts.minute - ts.minute % 15, second=0, microsecond=0)
        if b != bucket:
            flush()
            bucket, soc, p_sum, n = b, None, 0.0, 0
        if s is not None:
            soc = s
        if power is not None:
            p_sum += power
            n += 1
    flush()
    return out


def build_efficiency_learners(
    constraints: list[StorageConstraints],
    devices: Mapping[str, DeviceSpec],
    storage: Any,
    data_dir: Path | None,
) -> dict[str, EfficiencyLearner]:
    """One learner per battery (``category: battery``)."""
    out: dict[str, EfficiencyLearner] = {}
    if storage is None or not hasattr(storage, "query_power_soc"):
        return out
    for sc in constraints:
        spec = devices.get(sc.device_id)
        params = spec.params if spec is not None else {}
        opts = params.get("efficiency_learning") or {}
        mode = str(params.get("efficiency", "configured"))
        if mode not in ("configured", "learned"):
            _log.warning(
                "%s: efficiency must be 'configured' or 'learned', not %r — using configured",
                sc.device_id, mode,
            )
            mode = "configured"
        out[sc.device_id] = EfficiencyLearner(
            sc, storage,
            mode=mode,
            label=(spec.label or "") if spec is not None else "",
            history_days=float(opts.get("history_days", 90)),
            refit_interval_h=float(opts.get("refit_interval_h", 6)),
            model_path=(data_dir / "learned_models" / f"efficiency_{sc.device_id}.json")
            if data_dir else None,
        )
    return out
