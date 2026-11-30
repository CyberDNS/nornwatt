"""Learned regulation error per battery — what it leaves at the meter.

Measured on the real house while the battery regulates (``core/regulation``),
kept in ``learned_models/regulation_<device>.json`` and applied to the
storage constraints the savings accounting runs on, so its uncontrolled
battery regulates as well as the real one, not perfectly.  Nothing to
configure: the values are in use as soon as a direction has
``MIN_HOURS`` of regulating time, and follow the last ``KEEP_DAYS`` days.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ...core.models import Behaviour, StorageConstraints
from ...core.realtime_slice_optimizer import DISCHARGE_FOLLOW_HEADROOM
from ...core.regulation import (
    CHARGE,
    DISCHARGE,
    MIN_HOURS,
    RegulationError,
    RegulationMeasurement,
)

_log = logging.getLogger(__name__)

_SAVE_EVERY = timedelta(minutes=15)

_ACTIVE_W = 1.0
"""A setpoint beyond this is a battery at work."""

_AT_LIMIT = 0.98
"""A setpoint from this share of a limit on is held by the limit: what the
meter shows then is load the battery could not cover, not regulation."""

def regulating_direction(
    sc: StorageConstraints,
    setpoint_w: float | None,
    behaviour: Behaviour | None,
    planned_w: float | None,
    soc_pct: float | None,
    others_w: list[float | None],
) -> str | None:
    """``DISCHARGE`` / ``CHARGE`` when this battery alone is regulating on
    the meter and is at no limit, else ``None``.

    *setpoint_w* / *behaviour*: what the control loop sent it; *planned_w*:
    the plan's power for it (a load-following discharge is capped at a
    multiple of it); *others_w*: the other batteries' setpoints.
    """
    if setpoint_w is None or behaviour is None or abs(setpoint_w) <= _ACTIVE_W:
        return None
    if any(w is None or abs(w) > _ACTIVE_W for w in others_w):
        return None  # two batteries share the meter: whose remainder is it?
    if setpoint_w < 0:
        if behaviour is not Behaviour.SELF_CONSUMPTION:
            return None
        if soc_pct is not None and soc_pct <= sc.min_soc_pct:
            return None
        power = -setpoint_w
        if power >= _AT_LIMIT * sc.max_discharge_kw * 1000.0:
            return None
        if planned_w is not None and planned_w < 0:
            cap = -planned_w * DISCHARGE_FOLLOW_HEADROOM
            if _AT_LIMIT * cap <= power <= cap / _AT_LIMIT:
                return None
        return DISCHARGE
    if behaviour not in (Behaviour.ABSORB_SURPLUS, Behaviour.SELF_CONSUMPTION):
        return None
    if soc_pct is not None and soc_pct >= sc.max_soc_pct:
        return None
    if setpoint_w >= _AT_LIMIT * sc.max_charge_kw * 1000.0:
        return None
    return CHARGE


class RegulationLearner:
    """Keeps the measured regulation error of one battery."""

    def __init__(self, constraints: StorageConstraints, model_path: Path | None = None) -> None:
        self.constraints = constraints
        self._model_path = model_path
        self._measurement = RegulationMeasurement()
        self._last_save: datetime | None = None
        self._load()

    @property
    def device_id(self) -> str:
        return self.constraints.device_id

    @property
    def estimate(self) -> RegulationError | None:
        return self._measurement.estimate()

    def observe(self, ts: datetime, direction: str | None, meter_w: float | None) -> None:
        """One control tick: see ``RegulationMeasurement.observe``."""
        self._measurement.observe(ts, direction, meter_w)
        if self._last_save is None:
            self._last_save = ts
        elif ts - self._last_save >= _SAVE_EVERY:
            self._last_save = ts
            self._save()

    def apply(self, sc: StorageConstraints) -> StorageConstraints:
        """*sc* with the measured error once there is one."""
        est = self.estimate
        return sc if est is None else sc.model_copy(update={"regulation": est})

    def summary(self) -> dict[str, Any]:
        est = self.estimate
        return {
            "in_use": est is not None,
            "min_hours": MIN_HOURS,
            "discharge_hours": round(self._measurement.hours(DISCHARGE), 2),
            "charge_hours": round(self._measurement.hours(CHARGE), 2),
            **(est.to_dict() if est is not None else {}),
        }

    def _load(self) -> None:
        if self._model_path is None or not self._model_path.exists():
            return
        try:
            self._measurement.load(json.loads(self._model_path.read_text()))
        except Exception as exc:  # noqa: BLE001
            _log.warning("regulation:%s: could not read %s: %s", self.device_id, self._model_path, exc)

    def _save(self) -> None:
        if self._model_path is None:
            return
        try:
            self._model_path.parent.mkdir(parents=True, exist_ok=True)
            self._model_path.write_text(json.dumps(self._measurement.to_dict()))
        except OSError as exc:
            _log.warning("regulation:%s: could not save %s: %s", self.device_id, self._model_path, exc)


def build_regulation_learners(
    constraints: list[StorageConstraints], data_dir: Path | None,
) -> dict[str, RegulationLearner]:
    """One learner per battery."""
    return {
        sc.device_id: RegulationLearner(
            sc,
            model_path=(data_dir / "learned_models" / f"regulation_{sc.device_id}.json")
            if data_dir else None,
        )
        for sc in constraints
    }
