"""Planned restarts: a threshold device's switch stays as it is.

At a stop (an add-on update, a stop and start) or a configuration reload,
every device is released: handed back to its own operation.  For the switch
of a threshold device (an aquarium cooler on a plug) that means switching it
to its release state, "on" by default, and the new process's first plan
often switches it off again: two starts the plan did not want, each paying
the device's start-up loss.

So on a planned stop, a threshold device's switch is left as it is when its
thermal model says the value stays within its thresholds for ``GRACE`` in
the state it is in.  The stop time and the switches left are stored in the
data directory (``FILE``).  A start within ``GRACE`` takes those switches
over with its first plan, without releasing them; a later start releases
them as before.  If the process never comes back, the switch stays as it
was, as after a crash.

A release because of a stale plan or a stuck control loop in a running
process is not a planned stop and releases as before; batteries, chargers
and every other device are released at a stop as before.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..learning.thermal_model import ThermalModel, device_mode
from ..models import ThresholdConstraints

_log = logging.getLogger(__name__)

GRACE = timedelta(minutes=15)
"""How long a restart may take for a switch to be left as it is."""
FILE = "restart_hold.json"
_STEP_H = 1.0 / 60.0


def stays_in_band(
    tc: ThresholdConstraints, model: ThermalModel, value: float, running: bool,
    hours: float = GRACE.total_seconds() / 3600.0,
) -> bool:
    """Whether the value stays within *tc*'s thresholds for *hours* with the
    device left running (or off) — on *model*, at its mean ambient."""
    if not tc.bottom_threshold <= value <= tc.top_threshold:
        return False
    on = {device_mode(tc): 1.0} if running else {}
    left = hours
    while left > 1e-9:
        step = min(_STEP_H, left)
        value += step * model.rate(value, model.ambient_mean, on)
        if not tc.bottom_threshold <= value <= tc.top_threshold:
            return False
        left -= step
    return True


def save(path: Path, stopped_at: datetime, held: dict[str, dict[str, Any]]) -> None:
    """Store the stop time and the switches left as they were (by switch id:
    the threshold device, whether it ran and since when)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"stopped_at": stopped_at.isoformat(), "held": held}))
    except OSError as exc:
        _log.warning("Could not store the planned restart in %s: %s", path, exc)


def take(path: Path, now: datetime) -> dict[str, dict[str, Any]]:
    """The switches a planned stop left as they were, if it is less than
    ``GRACE`` ago; the record is removed (it counts for one start only)."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        path.unlink(missing_ok=True)
        stopped_at = datetime.fromisoformat(data["stopped_at"])
        held = dict(data.get("held") or {})
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _log.warning("Could not read the planned restart in %s: %s", path, exc)
        path.unlink(missing_ok=True)
        return {}
    gone = now - stopped_at
    if not timedelta(0) <= gone <= GRACE:
        if held:
            _log.info("Stopped %s ago, longer than %s: releasing %s",
                      gone, GRACE, ", ".join(held))
        return {}
    return held
