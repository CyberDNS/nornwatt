"""Threshold devices in plan steps: start-up loss, drift, forced holds."""

from __future__ import annotations

from ...core.learning.thermal_model import ThermalModel, device_mode
from ...core.models import ThresholdConstraints


def _start_loss_shares(loss_h: float, dur: list[float], t: int) -> list[tuple[int, float]]:
    """``(step, hours)``: the running time a start at step *t* loses, taken
    from step *t* on, each step at most its length (a dead time longer than
    a step reaches into the next)."""
    out: list[tuple[int, float]] = []
    left, k = loss_h, t
    while left > 1e-9 and k < len(dur):
        share = min(left, dur[k])
        out.append((k, share))
        left -= share
        k += 1
    return out


def _ambient_at(ambient: list[float] | None, k: int) -> float | None:
    """The ambient forecast at step *k* (``None`` without one: the model then
    uses its fit's mean)."""
    return ambient[k] if ambient else None


def _drift_terms(model: ThermalModel, ambient: list[float] | None, k: int) -> tuple[float, float]:
    """``(c, k)`` of the drift ``c − k · value`` at step *k*."""
    return model.drift_terms(_ambient_at(ambient, k))


def _starts_without_loss(
    tc: ThresholdConstraints,
    model: ThermalModel,
    v_init: float,
    loss_h: float,
    dur: list[float],
    ambient: list[float] | None,
) -> int:
    """Steps from 0 on whose start carries no start-up loss in this plan.

    A device that is off at its threshold must start at once; with the loss
    its value would pass the threshold before it acts, and the plan would be
    infeasible.  The emergency override switches such a device whatever the
    plan says, so its first start is planned without the loss: 0 steps when
    a start at step 0 keeps the value within the band, else the steps the
    loss of that start reaches."""
    shares = dict(_start_loss_shares(loss_h, dur, 0))
    gain = model.gains.get(device_mode(tc), 0.0)
    value = v_init
    for k in range(len(shares)):
        value += dur[k] * model.drift_rate(value, _ambient_at(ambient, k)) + gain * (dur[k] - shares[k])
        if not tc.bottom_threshold - 1e-9 <= value <= tc.top_threshold + 1e-9:
            return len(shares)
    return 0


def _forced_hold_steps(
    tc: ThresholdConstraints,
    model: ThermalModel,
    v_init: float,
    running: bool,
    hold_h: float,
    dur: list[float],
    ambient: list[float] | None,
) -> int:
    """Steps from 0 on that a device must stay *running* (or off) for the
    *hold_h* hours left of its minimum run (or off) time.

    The value follows the same dynamics as in the model.  The hold ends
    early at the step where the value would pass a threshold: the
    contributor's emergency override switches the device there whatever the
    hold, and forcing the step would make the plan infeasible.
    """
    gain = model.gains.get(device_mode(tc), 0.0) if running else 0.0
    value = v_init
    elapsed = 0.0
    n = 0
    while n < len(dur) and elapsed < hold_h - 1e-6:
        value += dur[n] * (model.drift_rate(value, _ambient_at(ambient, n)) + gain)
        if not tc.bottom_threshold - 1e-9 <= value <= tc.top_threshold + 1e-9:
            break
        elapsed += dur[n]
        n += 1
    return n
