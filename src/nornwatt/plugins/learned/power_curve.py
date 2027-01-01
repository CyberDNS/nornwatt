"""PowerCurveLearner: learns how much power a battery or car takes and gives
at each SoC (#203).

Fed live by the control loop: every tick, the power it asked the device for,
the measured power and the SoC (a car's estimated SoC, at its charger).  The
measurement and the fit are in ``core/learning/power_curve``.  The samples are kept in
``learned_models/power_curve_<id>.json``.

Configured on the battery or vehicle::

    - id: zendure
      category: battery
      params:
        max_charge_kw: 2.4
        power_curve: learned     # default: configured

Every battery and car is learned, so the Learning tab shows the curve before
you switch it to ``learned``.  In use:

- **battery:** the plan and the savings accounting's uncontrolled house
  charge and discharge at most the learned power at each SoC
  (``StorageConstraints.charge_limits`` / ``discharge_limits``);
- **car:** its top-off before a deadline takes as long as the learned curve
  says (``EvChargingAsset.power_curve``), and the plan charges each slot at
  most the learned power at the SoC the car has by then.  The configured
  ``charge_curve`` then no longer stands in for the taper: only its
  efficiency below the first point is used.

A car's curve is the car's, learned against its own ``max_charge_kw`` (the
reference), independent of the charger: a flat limit a little below it
(10.4 kW at 11 kW) is its real power and is used too.  At a charger, the
plan and the control loop take the lower of the charger's limit and the
curve.  A car without ``max_charge_kw`` is learned against the highest limit
of the chargers (and an alert asks for the setting).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ...core.device_model import DeviceCategory, DeviceSpec
from ...core.learning.power_curve import (
    CHARGE,
    DISCHARGE,
    MIN_LIMITED_MINUTES,
    N_BINS,
    PowerCurve,
    PowerCurveMeasurement,
    bin_centre,
)
from ...core.models import StorageConstraints
from .store import ModelStore, path_for

_log = logging.getLogger(__name__)

_SAVE_EVERY = timedelta(minutes=15)

_CAR_STOP_W = 300.0
"""A car below this has stopped charging (its own limit, or done)."""


MODES = ("configured", "learned")


class PowerCurveLearner:
    """Keeps the learned power curve of one battery or car up to date."""

    def __init__(
        self,
        device_id: str,
        *,
        kind: str,
        rated_charge_kw: float,
        rated_discharge_kw: float | None = None,
        mode: str = "configured",
        label: str = "",
        stop_w: float = 50.0,
        model_path: Path | None = None,
        reference_source: str = "configured",
    ) -> None:
        self.device_id = device_id
        self.kind = kind   # "battery" | "vehicle"
        self.rated = {CHARGE: rated_charge_kw, DISCHARGE: rated_discharge_kw}
        self.mode = mode if mode in MODES else "configured"
        self.label = label or device_id.replace("_", " ").title()
        self.reference_source = reference_source   # "configured" (battery) | "car" | "charger"
        self._store = ModelStore(model_path, f"power_curve:{device_id}", log=_log)
        self._measurement = PowerCurveMeasurement(
            stop_w=stop_w, drop_stop_minute=kind == "vehicle", soc_corrections=kind == "battery",
        )
        self._curves: dict[str, PowerCurve] = {}
        self._last_save: datetime | None = None
        self._updated_at: datetime | None = None
        self._load()
        self._refit()

    @property
    def id(self) -> str:
        return f"power_curve:{self.device_id}"

    @property
    def directions(self) -> tuple[str, ...]:
        return (CHARGE,) if self.rated[DISCHARGE] is None else (CHARGE, DISCHARGE)

    def curve(self, direction: str) -> PowerCurve:
        """The learned curve of *direction* (flat at the rated power until learned)."""
        return self._curves.get(direction) or PowerCurve(rated_kw=self.rated[direction] or 0.0)

    @property
    def _any_limit(self) -> bool:
        """A car: every learned limit below its rated power counts, a
        battery: only a taper."""
        return self.kind == "vehicle"

    @property
    def learned(self) -> bool:
        """True when some direction is shaped by what was learned (a car: any
        learned limit below its rated power; a battery: a taper)."""
        return any(self.curve(d).shaped for d in self.directions)

    @property
    def in_use(self) -> bool:
        """True when the plan runs on the learned curve."""
        return self.mode == "learned" and self.learned

    # ── observing ──────────────────────────────────────────────────────

    def observe(
        self, ts: datetime, requested_w: float | None, measured_w: float | None,
        soc_pct: float | None, *, confirmed: bool = True, full_request: bool = False,
    ) -> None:
        """One control tick (see ``PowerCurveMeasurement.observe``)."""
        self._measurement.observe(
            ts, requested_w, measured_w, soc_pct, confirmed=confirmed, full_request=full_request,
        )
        if self._last_save is None:
            self._last_save = ts
        elif ts - self._last_save >= _SAVE_EVERY:
            self._last_save = ts
            self._measurement.prune(ts)
            self._refit()
            self._updated_at = ts
            self._save()

    def _refit(self) -> None:
        self._curves = {
            d: self._measurement.fit(d, self.rated[d] or 0.0, any_limit=self._any_limit)
            for d in self.directions
        }
        if self.kind == "battery":
            # A battery far below what it normally takes at its slowest does
            # not follow: that is not learned, so a stuck battery cannot lower its curve until
            # the "does not follow" check is silent.
            self._measurement.guard = {d: c for d, c in self._curves.items() if c.shaped}

    def refit(self) -> None:
        """Fit the curve from the samples now (the Learning tab's refit)."""
        self._refit()

    # ── use ────────────────────────────────────────────────────────────

    def apply(self, sc: StorageConstraints) -> StorageConstraints:
        """*sc* with the learned limits when they are in use, else unchanged."""
        if not self.in_use:
            return sc
        charge = self._measurement.fit(CHARGE, sc.max_charge_kw)
        discharge = self._measurement.fit(DISCHARGE, sc.max_discharge_kw)
        return sc.model_copy(update={
            "charge_limits": list(charge.limits) if charge.tapers else [],
            "discharge_limits": list(discharge.limits) if discharge.tapers else [],
        })

    def vehicle_curve(self, rated_kw: float) -> PowerCurve | None:
        """A car's learned charge curve against *rated_kw* (its limit at the
        charger it is at: the lower of the charger's and the car's), or None
        when not in use.  A learned limit at or above *rated_kw* (a charger
        with a lower limit) leaves the charger's limit."""
        if not self.in_use:
            return None
        curve = self._measurement.fit(CHARGE, rated_kw, any_limit=True)
        return curve if curve.limited else None

    def learned_slowest_kw(self, direction: str, soc_pct: float | None) -> float | None:
        """The least power the device normally gives in *direction* at
        *soc_pct* when asked for more (kW, ``PowerCurve.slowest_kw``),
        whether or not the plan uses the learned curve; None when that
        direction has learned nothing or the SoC is unknown.  For the "does
        not follow" check."""
        if soc_pct is None or direction not in self.directions:
            return None
        curve = self.curve(direction)
        return curve.slowest_kw(soc_pct) if curve.shaped else None

    # ── diagnostics ────────────────────────────────────────────────────

    def summary(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "in_use": self.in_use,
            "learned": self.learned,
            **{d: self.curve(d).values() for d in self.directions},
        }

    async def diagnostics(self, *, detail: bool = True) -> dict[str, Any]:
        """Learning-tab payload: per direction, the learned limit and the
        minutes behind it per 5 % SoC bin."""
        minutes = {d: self._measurement.minutes(d) for d in self.directions}
        has_data = any(m["limited"] or m["followed"] for d in minutes for m in minutes[d])
        if self.in_use:
            status = "learned"
        elif self.learned:
            status = "observing"
        elif has_data:
            status = "collecting"
        else:
            status = "no_model"
        directions = []
        for d in self.directions:
            curve = self.curve(d)
            directions.append({
                "direction": d,
                "rated_kw": curve.rated_kw,
                # The reference line: the device's configured limit, or for
                # a car without one the highest limit of the chargers.
                "reference_kw": curve.rated_kw,
                "reference_source": self.reference_source,
                "tapers": curve.tapers,
                "learned_any": curve.limited,
                "bins": [
                    {
                        "soc_pct": bin_centre(i),
                        # None: nothing learned, the reference applies.
                        "limit_kw": None if v is None else round(min(v, curve.rated_kw), 3),
                        "learned": v is not None,
                        "limited_minutes": minutes[d][i]["limited"],
                        "followed_minutes": minutes[d][i]["followed"],
                    }
                    for i, v in enumerate(curve.limits)
                ],
            })
        return {
            "id": self.id,
            "kind": "power_curve",
            "category": "power",
            "device_id": self.device_id,
            "device_kind": self.kind,
            "label": self.label,
            "status": status,
            "mode": self.mode,
            "in_use": self.in_use,
            "fitted_at": self._updated_at.isoformat() if self._updated_at else None,
            "min_limited_minutes": MIN_LIMITED_MINUTES,
            "bin_count": N_BINS,
            "directions": directions,
        }

    # ── persistence ────────────────────────────────────────────────────

    def _load(self) -> None:
        self._store.load(self._restore)

    def _restore(self, data: Mapping[str, Any]) -> None:
        self._measurement.load(data.get("bins") or {})
        if data.get("updated_at"):
            self._updated_at = datetime.fromisoformat(data["updated_at"])

    def _save(self) -> None:
        self._store.save({
            "bins": self._measurement.to_dict(),
            "updated_at": self._updated_at.isoformat() if self._updated_at else None,
        })

    def save(self) -> None:
        self._save()


def _mode(spec: DeviceSpec) -> str:
    mode = str(spec.params.get("power_curve", "configured"))
    if mode not in MODES:
        _log.warning("%s: power_curve must be 'configured' or 'learned', not %r — using configured",
                     spec.id, mode)
        return "configured"
    return mode


def build_power_curve_learners(
    constraints: list[StorageConstraints],
    devices: Mapping[str, DeviceSpec],
    data_dir: Path | None,
) -> dict[str, PowerCurveLearner]:
    """One learner per battery and per vehicle.  A vehicle's reference is its
    own ``max_charge_kw``; without one, the highest limit of the chargers
    (none invented: without a charger there is nothing to learn against)."""
    from ...assets.loader import charger_limits
    out: dict[str, PowerCurveLearner] = {}

    def path(device_id: str) -> Path | None:
        return path_for(data_dir, "power_curve", device_id)

    for sc in constraints:
        spec = devices.get(sc.device_id)
        if spec is None:
            continue
        out[sc.device_id] = PowerCurveLearner(
            sc.device_id, kind="battery", mode=_mode(spec), label=spec.label or "",
            rated_charge_kw=sc.max_charge_kw, rated_discharge_kw=sc.max_discharge_kw,
            stop_w=max(sc.standby_w, 1.0), model_path=path(sc.device_id),
        )
    chargers = [charger_limits(s)[1] for s in devices.values()
                if s.category is DeviceCategory.CHARGER]
    for spec in devices.values():
        if spec.category is not DeviceCategory.VEHICLE:
            continue
        rated = spec.params.get("max_charge_kw")
        if rated:
            reference, source = float(rated), "car"
        elif chargers:
            reference, source = max(chargers), "charger"
        else:
            continue
        out[spec.id] = PowerCurveLearner(
            spec.id, kind="vehicle", mode=_mode(spec), label=spec.label or "",
            rated_charge_kw=reference, stop_w=_CAR_STOP_W, model_path=path(spec.id),
            reference_source=source,
        )
    return out
