"""Threshold devices in plan steps: start-up loss, drift, forced holds, and
the simple model a device is planned with by default."""

from __future__ import annotations

from dataclasses import dataclass

from ...core.learning.thermal_model import ThermalModel, device_mode
from ...core.models import ThresholdConstraints


@dataclass
class _SteadyDriftModel(ThermalModel):
    """A learned model with its drift held at one value: the drift rate does
    not depend on the value (``k = 0``), only on the ambient where the model
    uses one, and a start loses nothing.

    The planning model of a device on the ``"simple"`` plan model: the
    drift that depends on the value and the start-up loss each add a
    decision the solver has to prove, and together they put every plan at
    the time limit.  The drift is taken at the threshold the device drifts
    towards (``drift_edge``): a device waits there for a cheap hour, and a
    replay of recorded plans showed this planning the device closest to its
    learned model.  Lower in the band the real drift of a cooler is faster;
    the plan is made again from the measured value every few minutes, and
    the control loop switches the device at the threshold, so that error
    corrects itself.

    A device that modulates its power instead of switching it has no on/off
    decision; there the value-dependent drift is linear and probably stays
    cheap, but no such device is planned yet."""

    at_value: float = 0.0

    def drift_terms(self, ambient: float | None = None) -> tuple[float, float]:
        target = self.pull_target(ambient)
        if target is None:
            return self.offset, 0.0
        return self.offset + self.a * (target - self.at_value), 0.0


def drift_edge(tc: ThresholdConstraints) -> float:
    """The threshold *tc*'s value drifts towards while the device is off: the
    top for a device that lowers the value, the bottom for one that raises it."""
    return tc.top_threshold if tc.direction == "reduces" else tc.bottom_threshold


def planning_model(tc: ThresholdConstraints, model: ThermalModel) -> ThermalModel:
    """The model the plan uses for *tc*: *model* itself on the ``"detailed"``
    plan model, else its drift at ``drift_edge`` without a start-up loss."""
    value = drift_edge(tc)
    if tc.plan_model == "detailed":
        return model
    fields = {f: getattr(model, f) for f in ThermalModel.__dataclass_fields__}
    return _SteadyDriftModel(**{**fields, "dead_time_h": {}, "coast_h": {}}, at_value=value)


@dataclass
class ShownPath:
    """The value a device follows under the control loop (``_simulate_values``)."""

    values: list[float]
    """Per step: the value at its end."""
    switched_h: list[float]
    """Per step: hours the control loop runs the device against the plan (on
    in a planned off step, off in a planned on step) to keep it within its
    thresholds or to keep its minimum run or off time."""


# Sub-steps of the shown forecast: short against the time a device takes to
# cross its band, so the switch at a threshold lands within a minute.
_SUB_STEP_H = 1 / 60


def _simulate_values(
    tc: ThresholdConstraints,
    model: ThermalModel,
    v_init: float,
    running: bool,
    runs: list[bool],
    dur: list[float],
    ambient: list[float] | None,
    hold_h: float = 0.0,
) -> ShownPath:
    """The value *model* predicts with the device on in *runs* (the plan's
    steps) as the control loop executes them (``assets/threshold``
    ``ThresholdControlContributor``), in steps of about a minute: switched on
    at the threshold the value drifts towards and off at the other, whatever
    the plan; kept on (off) for its minimum run (off) time; a start acts only
    after ``model.start_loss_h``.  *running* and *hold_h* (what is left of
    the minimum run or off time it is in) are the device's live state; a
    device found running has paid its start."""
    mode = device_mode(tc)
    gain = model.gains.get(mode, 0.0)
    loss_h = model.start_loss_h(mode)
    reduces = tc.direction == "reduces"
    on = running
    # Hours since the last switch and since the last start.
    since = (tc.min_runtime_h if on else tc.min_offtime_h) - hold_h
    since_start = loss_h if on else 0.0
    value = v_init
    values: list[float] = []
    switched: list[float] = []
    for t, planned in enumerate(runs):
        n = max(1, round(dur[t] / _SUB_STEP_H))
        h = dur[t] / n
        c, k = _drift_terms(model, ambient, t)
        against = 0.0
        for _ in range(n):
            if value >= tc.top_threshold:
                want = reduces
            elif value <= tc.bottom_threshold:
                want = not reduces
            elif on and not planned and since < tc.min_runtime_h - 1e-9:
                want = True
            elif not on and planned and since < tc.min_offtime_h - 1e-9:
                want = False
            else:
                want = planned
            if want != on:
                on, since = want, 0.0
                if on:
                    since_start = 0.0
            acting = max(0.0, min(h, since_start + h - loss_h)) if on else 0.0
            value += h * (c - k * value) + gain * acting
            since += h
            since_start += h
            if on != planned:
                against += h
        values.append(value)
        switched.append(against)
    return ShownPath(values, switched)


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
