"""Device self-test: does a device follow what Nornwatt sends it? (#218)

The user starts it on the device page before handing a device over to
control.  Nornwatt sends each command the device supports, one step after the
other, watches the measured power and judges every step; afterwards the
device is released (the application does that, see ``server``).

Steps per device kind (``battery_steps`` / ``charger_steps`` /
``thermal_steps``):

========================  ==================================================
battery                   hold 0 W, charge +P, discharge −P; P = 1 kW,
                          capped by the battery's limits
charger                   start at the minimum power, a higher power, stop
                          (only with a car plugged in)
thermal load              on, off (only when the user ticks it: a machine
                          must not start by accident)
========================  ==================================================

Timing of a step (``SelfTest.observe``): the step's clock starts when the
control loop has sent its setpoint.  The device has ``SETTLE_S`` to get
within the tolerance, and passes once it stays there ``HOLD_S`` in a row; a
step lasts at most ``STEP_MAX_S``.  The reaction time is the time to the first
reading within the tolerance.

Tolerance: the right sign and |measured − setpoint| ≤ max(deviation, 20 % of
the setpoint).  A car takes what it wants up to the setpoint (full, cold, its
own limit), so a charger passes with any charging power up to the setpoint
(the same rule as ``health._power_deviation``); a thermal load passes "on"
with at least half its rated power.

A step that fails says why (``NO_REACTION``, ``WRONG_DIRECTION``,
``WRONG_SIZE`` with the factor seen, ``FELL_BACK``).  A step that cannot be
run says so and is no failure (``NOT_TESTED``: battery full or empty, too
little house load to discharge into, no car, held down by the grid limit or
the power charges).

The class holds no device or clock: the runner (``server``) passes the time,
the readings and what the control loop sent, and stores ``to_dict()``.
"""

from __future__ import annotations

import itertools
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

#: Battery test power (W), capped by the battery's limits.
BATTERY_TEST_W = 1000.0
#: Below this house load (W) a discharge step is not tested: the battery
#: would feed into the grid.
MIN_DISCHARGE_LOAD_W = 300.0
#: SoC margin (percentage points) to the battery's limits for charge / discharge.
SOC_MARGIN_PCT = 2.0

SETTLE_S = 90.0
"""Time a device has to reach the setpoint."""
HOLD_S = 30.0
"""Time it must stay within the tolerance to pass."""
STEP_MAX_S = 120.0
"""Longest a step runs."""
SEND_TIMEOUT_S = 180.0
"""Longest the test waits for the control loop to send a step's setpoint."""

# Step status
PENDING = "pending"
RUNNING = "running"
PASSED = "passed"
FAILED = "failed"
NOT_TESTED = "not_tested"

# Why a step failed
NO_REACTION = "no_reaction"
WRONG_DIRECTION = "wrong_direction"
WRONG_SIZE = "wrong_size"
FELL_BACK = "fell_back"
NO_READING = "no_reading"

# Why a step was not tested
BATTERY_FULL = "battery_full"
BATTERY_EMPTY = "battery_empty"
LOW_LOAD = "low_load"
NO_CAR = "no_car"
LIMIT = "limit"
NOT_SELECTED = "not_selected"
NOT_SENT = "not_sent"

# Test result
RESULT_PASSED = "passed"
RESULT_FAILED = "failed"
RESULT_INCOMPLETE = "incomplete"
"""Nothing failed, but not every step was tested."""
RESULT_STOPPED = "stopped"
"""Stopped by the user, by an error, the fail-safe or a restart."""

# How a step is judged
EXACT = "exact"
UP_TO = "up_to"
"""A car: any charging power up to the setpoint."""
AT_LEAST_HALF = "at_least_half"
"""A thermal load "on": at least half its rated power."""


@dataclass
class StepContext:
    """What decides whether a step can run, read just before it starts."""

    soc_pct: float | None = None
    house_load_w: float | None = None
    """Import at the grid connection plus what this battery discharges now."""
    plugged: bool | None = None


@dataclass
class Step:
    key: str
    """``hold`` / ``charge`` / ``discharge`` / ``start`` / ``raise`` / ``stop`` /
    ``on`` / ``off``."""
    label: str
    behaviour: str
    """``core.models.Behaviour`` value sent with the setpoint."""
    target_w: float
    """Setpoint planned for the step (W, + = charge / consume)."""
    judge: str = EXACT
    status: str = PENDING
    reason: str | None = None
    message: str = ""
    setpoint_w: float | None = None
    """What was sent (a discharge capped to the house load)."""
    measured_w: float | None = None
    reaction_s: float | None = None
    factor: float | None = None
    started_at: str | None = None
    """When its setpoint was first sent (ISO)."""
    finished_at: str | None = None
    # Judging state
    baseline_w: float | None = None
    streak_since: str | None = None
    streak: list[float] = field(default_factory=list)
    streak_from_start: bool = False
    """The streak began with the step's first reading (maybe still the
    previous step's): breaking it is no reaction that fell back."""
    samples: list[tuple[float, float]] = field(default_factory=list)
    """(seconds since start, measured W), the last ``STEP_MAX_S``."""

    def public(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("baseline_w", "streak_since", "streak", "streak_from_start", "samples", "judge"):
            d.pop(k)
        # The newest reading, to follow a running step.
        d["latest_w"] = self.samples[-1][1] if self.samples else None
        return d


@dataclass
class Command:
    """What the control loop sends while the step runs."""

    token: int
    setpoint_w: float
    behaviour: str


_token = itertools.count(1)


def battery_steps(max_charge_kw: float, max_discharge_kw: float) -> list[Step]:
    charge_w = min(BATTERY_TEST_W, max_charge_kw * 1000.0)
    discharge_w = min(BATTERY_TEST_W, max_discharge_kw * 1000.0)
    return [
        Step("hold", "Hold (0 W)", "hold", 0.0),
        Step("charge", "Charge", "charge", charge_w),
        Step("discharge", "Discharge", "discharge", -discharge_w),
    ]


def charger_steps(min_charge_kw: float, max_charge_kw: float) -> list[Step]:
    low = min_charge_kw * 1000.0
    high = min(max_charge_kw * 1000.0, low * 1.5)
    steps = [Step("start", "Start at the minimum", "charge", low, judge=UP_TO)]
    if high > low + 100.0:
        steps.append(Step("raise", "Higher current", "charge", high, judge=UP_TO))
    steps.append(Step("stop", "Stop", "stop", 0.0))
    return steps


def thermal_steps(rated_power_kw: float) -> list[Step]:
    return [
        Step("on", "Switch on", "charge", rated_power_kw * 1000.0, judge=AT_LEAST_HALF),
        Step("off", "Switch off", "stop", 0.0),
    ]


class SelfTest:
    """One device's self-test (see the module docstring).

    The runner calls ``tick`` every few seconds; it returns the command to
    send, or ``None`` once the test is over (``finished``).
    """

    def __init__(
        self,
        device_id: str,
        kind: str,
        steps: list[Step],
        *,
        started_at: datetime,
        deviation_w: float = 300.0,
        min_soc_pct: float = 0.0,
        max_soc_pct: float = 100.0,
    ) -> None:
        self.device_id = device_id
        self.kind = kind
        """``battery`` / ``charger`` / ``thermal_load``."""
        self.steps = steps
        self.started_at = started_at
        self.finished_at: datetime | None = None
        self.result: str | None = None
        self.message = ""
        self.deviation_w = deviation_w
        self.min_soc_pct = min_soc_pct
        self.max_soc_pct = max_soc_pct
        self.index = 0
        self._token: int | None = None
        self._asked_at: datetime | None = None
        self.last_w: float | None = None
        """The newest reading: the baseline of the next step."""

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    @property
    def finished(self) -> bool:
        return self.finished_at is not None

    @property
    def current(self) -> Step | None:
        return self.steps[self.index] if self.index < len(self.steps) else None

    @property
    def token(self) -> int | None:
        """Identifies the current step's command (see ``ControlLoop.override_sent``)."""
        return self._token

    def stop(self, now: datetime, message: str) -> None:
        """End the test early (user, error, fail-safe, restart)."""
        if self.finished:
            return
        step = self.current
        if step is not None and step.status == RUNNING:
            step.status, step.reason = NOT_TESTED, None
            step.message = "Not finished: the test was stopped."
            step.finished_at = now.isoformat()
        self.finished_at = now
        self.result = RESULT_STOPPED
        self.message = message

    # ------------------------------------------------------------------
    # Running
    # ------------------------------------------------------------------

    def tick(
        self,
        now: datetime,
        ctx: StepContext,
        *,
        measured_w: float | None = None,
        measured_at: datetime | None = None,
        sent: tuple[int, float | None, datetime] | None = None,
    ) -> Command | None:
        """Advance the test.

        *measured_w* / *measured_at*: the device's newest reading.  *sent*:
        ``(token, setpoint W, when)`` the control loop last sent for the
        test (``None``: nothing yet).  *ctx* decides whether the next step
        can run.  Returns the command for the current step or ``None`` when
        the test is over.
        """
        while not self.finished:
            if measured_w is not None:
                self.last_w = measured_w
            step = self.current
            if step is None:
                self._finish(now)
                return None
            if step.status == PENDING:
                if not self._start_step(step, now, ctx):
                    self.index += 1
                    continue
                return self._command(step)
            # RUNNING
            if step.started_at is None:
                if sent is not None and sent[0] == self._token:
                    sp, at = sent[1], sent[2]
                    if sp is None or abs(sp - (step.setpoint_w or 0.0)) > 1.0:
                        self._skip(step, now, LIMIT, _limit_text(step, sp))
                        self.index += 1
                        continue
                    step.started_at = at.isoformat()
                elif self._asked_at is not None and (now - self._asked_at).total_seconds() > SEND_TIMEOUT_S:
                    self._skip(step, now, NOT_SENT,
                               "Not tested: the control loop did not send the setpoint.")
                    self.index += 1
                    continue
                else:
                    return self._command(step)
            elif sent is not None and sent[0] == self._token and (
                sent[1] is None or abs(sent[1] - (step.setpoint_w or 0.0)) > 1.0
            ):
                # Held down by a limit after it started.
                self._skip(step, now, LIMIT, _limit_text(step, sent[1]))
                self.index += 1
                continue
            started = datetime.fromisoformat(step.started_at)
            if measured_w is not None and measured_at is not None and measured_at >= started:
                self._observe(step, measured_at, measured_w)
            if step.status == RUNNING and (now - started).total_seconds() >= self._deadline(step):
                self._fail(step, now)
            if step.status != RUNNING:
                self.index += 1
                continue
            return self._command(step)
        return None

    def _command(self, step: Step) -> Command:
        assert self._token is not None and step.setpoint_w is not None
        return Command(self._token, step.setpoint_w, step.behaviour)

    def _start_step(self, step: Step, now: datetime, ctx: StepContext) -> bool:
        """Begin *step*, or mark it not tested (False)."""
        setpoint = step.target_w
        if step.key == "charge" and ctx.soc_pct is not None \
                and ctx.soc_pct >= self.max_soc_pct - SOC_MARGIN_PCT:
            self._skip(step, now, BATTERY_FULL,
                       f"Not tested: the battery is full ({ctx.soc_pct:.0f} %).")
            return False
        if step.key == "discharge":
            if ctx.soc_pct is not None and ctx.soc_pct <= self.min_soc_pct + SOC_MARGIN_PCT:
                self._skip(step, now, BATTERY_EMPTY,
                           f"Not tested: the battery is at its minimum ({ctx.soc_pct:.0f} %).")
                return False
            load = ctx.house_load_w
            if load is None or load < MIN_DISCHARGE_LOAD_W:
                self._skip(step, now, LOW_LOAD,
                           "Not tested: the house uses too little right now "
                           f"({load or 0:.0f} W); the battery would feed into the grid.")
                return False
            setpoint = -min(-setpoint, load)
        if self.kind == "charger" and step.key != "stop" and ctx.plugged is False:
            self._skip(step, now, NO_CAR, "Not tested: no car is plugged in.")
            return False
        step.status = RUNNING
        step.setpoint_w = round(setpoint, 1)
        step.baseline_w = self.last_w
        self._token = next(_token)
        self._asked_at = now
        return True

    def _deadline(self, step: Step) -> float:
        """Seconds after its start at which a running step fails: at the
        end of the settling time without any reading within the tolerance,
        else at ``STEP_MAX_S``."""
        return STEP_MAX_S if step.reaction_s is not None else SETTLE_S

    # ------------------------------------------------------------------
    # Judging
    # ------------------------------------------------------------------

    def _tolerance(self, sp: float) -> float:
        return max(self.deviation_w, 0.2 * abs(sp))

    def _reacted_w(self, sp: float) -> float:
        """Power that counts as a reaction to *sp* at all."""
        return min(self.deviation_w, 0.25 * abs(sp)) if sp else self.deviation_w

    def _within(self, step: Step, m: float) -> bool:
        sp = step.setpoint_w or 0.0
        if sp == 0.0:
            return abs(m) <= self.deviation_w
        if step.judge == UP_TO:
            return self._reacted_w(sp) <= m <= sp + self._tolerance(sp)
        if step.judge == AT_LEAST_HALF:
            return m >= 0.5 * sp
        return (m > 0) == (sp > 0) and abs(m - sp) <= self._tolerance(sp)

    def _observe(self, step: Step, at: datetime, m: float) -> None:
        started = datetime.fromisoformat(step.started_at or at.isoformat())
        t = (at - started).total_seconds()
        if step.samples and t <= step.samples[-1][0]:
            return  # the same reading again
        if step.baseline_w is None:
            step.baseline_w = m
        step.samples.append((round(t, 1), round(m, 1)))
        step.samples = [s for s in step.samples if s[0] >= t - STEP_MAX_S]
        if self._within(step, m):
            if step.reaction_s is None:
                step.reaction_s = round(t, 1)
            if step.streak_since is None:
                step.streak_since = at.isoformat()
                step.streak = []
                step.streak_from_start = len(step.samples) == 1
            step.streak.append(m)
            if (at - datetime.fromisoformat(step.streak_since)).total_seconds() >= HOLD_S:
                step.status = PASSED
                step.measured_w = round(sum(step.streak) / len(step.streak), 1)
                step.factor = _factor(step.measured_w, step.setpoint_w)
                step.message = _pass_text(step)
                step.finished_at = at.isoformat()
        else:
            if step.streak_from_start:
                # What looked like a reaction was the state before the step.
                step.reaction_s = None
                step.streak_from_start = False
            step.streak_since = None
            step.streak = []

    def _fail(self, step: Step, now: datetime) -> None:
        step.status = FAILED
        step.finished_at = now.isoformat()
        if not step.samples:
            step.reason = NO_READING
            step.message = "The device sent no reading during the step."
            return
        t_end = step.samples[-1][0]
        recent = [m for t, m in step.samples if t >= t_end - HOLD_S]
        m = sum(recent) / len(recent)
        step.measured_w = round(m, 1)
        sp = step.setpoint_w or 0.0
        step.factor = _factor(m, sp)
        told = f"Nornwatt sent {sp:+.0f} W, the device measured {m:+.0f} W."
        if step.reaction_s is not None:
            step.reason = FELL_BACK
            step.message = (f"It reacted after {step.reaction_s:.0f} s, then fell back. {told}")
            return
        if sp == 0.0:
            step.reason = NO_REACTION
            step.message = f"It did not stop. {told}"
            return
        base = step.baseline_w if step.baseline_w is not None else 0.0
        reacted = self._reacted_w(sp)
        unchanged = abs(base) >= reacted and abs(m - base) < reacted
        if abs(m) < reacted or unchanged:
            step.reason = NO_REACTION
            step.message = f"No reaction. {told}"
        elif step.judge == EXACT and (m > 0) != (sp > 0):
            step.reason = WRONG_DIRECTION
            step.message = (f"Wrong direction: it {'charged' if m > 0 else 'discharged'} "
                            f"when told to {'charge' if sp > 0 else 'discharge'}. {told}")
        else:
            step.reason = WRONG_SIZE
            hint = _scale_hint(step.factor)
            step.message = (f"Wrong size: {abs(step.factor or 0):.3g} × the setpoint. {told}"
                            + (f" {hint}" if hint else ""))

    def _skip(self, step: Step, now: datetime, reason: str, message: str) -> None:
        step.status, step.reason, step.message = NOT_TESTED, reason, message
        step.finished_at = now.isoformat()

    def _finish(self, now: datetime) -> None:
        self.finished_at = now
        statuses = [s.status for s in self.steps]
        if FAILED in statuses:
            self.result = RESULT_FAILED
            failed = [s.label for s in self.steps if s.status == FAILED]
            self.message = "Failed: " + ", ".join(failed) + "."
        elif all(s == PASSED for s in statuses):
            self.result = RESULT_PASSED
            self.message = "The device follows every command."
        elif PASSED in statuses:
            self.result = RESULT_INCOMPLETE
            self.message = "Nothing failed, but not every step could be tested."
        else:
            self.result = RESULT_INCOMPLETE
            self.message = "No step could be tested."

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "kind": self.kind,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "result": self.result,
            "message": self.message,
            "deviation_w": self.deviation_w,
            "min_soc_pct": self.min_soc_pct,
            "max_soc_pct": self.max_soc_pct,
            "index": self.index,
            "last_w": self.last_w,
            "steps": [asdict(s) for s in self.steps],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SelfTest:
        steps = []
        for s in d.get("steps", []):
            s = dict(s)
            s["samples"] = [tuple(x) for x in s.get("samples", [])]
            steps.append(Step(**s))
        test = cls(
            d["device_id"], d["kind"], steps,
            started_at=datetime.fromisoformat(d["started_at"]),
            deviation_w=d.get("deviation_w", 300.0),
            min_soc_pct=d.get("min_soc_pct", 0.0),
            max_soc_pct=d.get("max_soc_pct", 100.0),
        )
        test.index = d.get("index", 0)
        test.last_w = d.get("last_w")
        test.result = d.get("result")
        test.message = d.get("message", "")
        if d.get("finished_at"):
            test.finished_at = datetime.fromisoformat(d["finished_at"])
        return test

    def public(self) -> dict[str, Any]:
        """For the API and the support bundle (no judging state)."""
        out = self.to_dict()
        out["steps"] = [s.public() for s in self.steps]
        out["running"] = not self.finished
        out["step"] = self.current.key if self.current is not None and not self.finished else None
        for k in ("index", "min_soc_pct", "max_soc_pct", "last_w"):
            out.pop(k)
        return out


def _factor(m: float | None, sp: float | None) -> float | None:
    if m is None or not sp:
        return None
    return round(m / sp, 4)


def _pass_text(step: Step) -> str:
    sp, m = step.setpoint_w or 0.0, step.measured_w or 0.0
    when = f" after {step.reaction_s:.0f} s" if step.reaction_s else ""
    if step.judge == UP_TO and m < sp - max(300.0, 0.2 * sp):
        return f"Charging{when} at {m:+.0f} W (the car took less than {sp:+.0f} W)."
    return f"Followed{when}: {m:+.0f} W for {sp:+.0f} W."


def _limit_text(step: Step, sent: float | None) -> str:
    what = "nothing" if sent is None else f"{sent:+.0f} W"
    return (f"Not tested: the grid connection limit or the power charges held the step "
            f"down to {what} (of {step.setpoint_w or 0:+.0f} W).")


def _scale_hint(factor: float | None) -> str:
    """A hint at a unit mistake for a factor near a power of ten."""
    if factor is None or factor <= 0:
        return ""
    for value, text in (
        (0.001, "That looks like W sent where kW is expected."),
        (1000.0, "That looks like kW sent where W is expected."),
        (0.01, "That looks like a percentage where watts are expected."),
        (100.0, "That looks like watts where a percentage is expected."),
    ):
        if value / 2 <= factor <= value * 2:
            return text
    return "Check the scale of the setpoint and of the power reading."
