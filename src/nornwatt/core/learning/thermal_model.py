"""Thermal model for temperature-driven devices — learned from history.

A threshold device (aquarium cooler, fridge, air conditioner, water heater,
dehumidifier …) keeps a measured value between two thresholds.  How that
value moves is described by a first-order model::

    d value / dt = offset + a · (ambient − value) + Σ_mode gain_mode · on_mode

* ``offset``  constant drift (value units per hour) — heat from a pump and
  lights, solar gain, or simply the drift towards a roughly constant ambient;
* ``a``       how fast the value is pulled towards the ambient (1/h,
  insulation and thermal mass).  With an ambient input ("ambient" form) it
  pulls towards the measured ambient; without one ("equilibrium" form) towards
  a learned constant ``equilibrium`` (then ``offset`` is 0)::

    d value / dt = a · (equilibrium − value) + Σ_mode gain_mode · on_mode

  A tank in a room warms faster the colder it is, so holding it at the bottom
  of its band takes in more heat than holding it at the top;
* ``gain``    what the device adds while running, per mode: negative for
  ``cool``, positive for ``heat``.  An air conditioner has both.

In the plain "constant" form the model is the familiar pair of constant
rates: drift when off (``offset``) and net change when on (``offset + gain``).
Everywhere the model is stepped, its drift is ``drift_terms`` (a constant and
a factor of the value), so no caller has to know the form.

Start-up loss: a device does not reach its running rate the moment it is
switched on (a compressor and the water around the coil have to cool down
first), and it keeps acting for a while after it is switched off.  Both are
learned per mode as times: the *dead time* after a start in which running
does nothing yet, and the *coast time* after a stop in which it still acts.
Their difference is the running time each start loses
(``ThermalModel.start_loss_h``).  The plan and the savings' thermostat count
it on every start, so short runs cost what they really cost.

The model is linear in the value, so the MILP can step it slot by slot with
an ambient forecast (see ``plugins/milp_highs``).  Everything here is pure
computation on plain Python data; fetching history is the job of
``plugins/learned/thermal``.
"""

from __future__ import annotations

import bisect
import math
import statistics
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Iterable, Mapping, Sequence

from ..models import ThresholdConstraints

COOL = "cool"
HEAT = "heat"

WINDOW = timedelta(minutes=15)
# A mode needs this many (partly) running windows, and the device this many
# fully idle windows, before a fit is trusted.
MIN_ON_WINDOWS = 8
# How far ahead the shown prediction error looks (``ThermalModel.horizon_error``):
# long enough that the sensor's steps average out, short against a plan.
ERROR_HORIZON_H = 2.0
MIN_HORIZON_RUNS = 8
MIN_OFF_WINDOWS = 16
# The ambient form is only considered when the ambient actually varies …
MIN_AMBIENT_SPREAD = 0.5
# … and only chosen when it explains clearly more than the constant form.
AMBIENT_GAIN = 0.95
# The equilibrium form (relaxation towards a learned constant) is chosen when
# its one extra parameter pays for itself (BIC) and the relaxation explains at
# least this share of the constant form's squared error: the sensor's steps
# make the per-window noise large against a drift that changes only by a
# factor of two over a band, so the bar is a share, not a ratio of errors.
EQUILIBRIUM_MIN_GAIN = 0.01
# A relaxation faster than this (1/h) is no tank's: a cooler's running window
# confused with the drift.
MAX_RELAX_RATE = 1.0
# The equilibrium must lie within this many value ranges (of at least one
# unit) of the values seen: farther out, the drift is constant within
# the band and the constant form says the same with fewer parameters.
MAX_EQUILIBRIUM_SPANS = 10.0
# Windows further than this many robust sigmas off the first fit (a water
# change, a sensor glitch) are dropped before the final fit.
OUTLIER_SIGMAS = 4.0
# Floor for the residual spread (units/h): a near-perfect fit must not turn
# ordinary sensor steps into outliers.
MIN_RESIDUAL_SIGMA = 0.05
# Start-up loss: a run shorter than this (a release blip) is no start and
# does nothing; dead and coast times are searched up to MAX_LAG in steps of
# LAG_STEP; at least MIN_STARTS starts in the history are needed.
BLIP = timedelta(minutes=1)
MAX_LAG = timedelta(minutes=30)
LAG_STEP = timedelta(minutes=1)
MIN_STARTS = 8


def device_mode(tc: ThresholdConstraints) -> str:
    """The mode a single-direction threshold device runs in."""
    return COOL if tc.direction == "reduces" else HEAT


@dataclass
class ThermalModel:
    """Parameters of one device's thermal model (see module docstring)."""

    offset: float
    gains: dict[str, float]
    a: float = 0.0
    form: str = "constant"
    """``"constant"`` (no pull), ``"ambient"`` (pulled towards the measured
    ambient) or ``"equilibrium"`` (pulled towards ``equilibrium``)."""
    equilibrium: float | None = None
    """``"equilibrium"`` form: the value the device drifts towards while off."""
    source: str = "configured"
    """``"configured"`` (from the config's rates) or ``"learned"``."""
    fitted_at: str | None = None
    windows: int = 0
    off_windows: int = 0
    on_windows: dict[str, int] = field(default_factory=dict)
    rmse: float | None = None
    """Root-mean-square error of the fitted rate (value units per hour), per
    window.  Mostly the sensor's resolution: one 0.0625 °C step within a
    15-minute window is 0.25 °C/h.  It says how well the fit went, not how
    far a prediction is off (``horizon_error``)."""
    horizon_error: float | None = None
    """Root-mean-square error of the value predicted ``ERROR_HORIZON_H`` hours
    ahead from a measured value, with the modes as they ran (value units)."""
    horizon_h: float | None = None
    ambient_mean: float | None = None
    """Mean ambient during the fit — the reference for the displayed rates."""
    outliers: int = 0
    dead_time_h: dict[str, float] = field(default_factory=dict)
    """Per mode: hours after a start in which running does nothing yet."""
    coast_h: dict[str, float] = field(default_factory=dict)
    """Per mode: hours after a stop in which the device still acts."""
    starts: dict[str, int] = field(default_factory=dict)
    """Per mode: starts in the history the start-up loss was learned from."""
    start_loss_reason: str | None = None
    """Why no start-up loss is learned (``None`` when it is, or when the
    model is not learned at all)."""

    def start_loss_h(self, mode: str) -> float:
        """Running time (hours) a start of *mode* loses: its dead time less
        its coast time, never negative; 0 when not learned."""
        return max(0.0, self.dead_time_h.get(mode, 0.0) - self.coast_h.get(mode, 0.0))

    def pull_target(self, ambient: float | None = None) -> float | None:
        """What the value is pulled towards: the ambient (``"ambient"`` form,
        *ambient* or else the fit's mean), the learned equilibrium
        (``"equilibrium"`` form); ``None`` without a pull."""
        if self.a == 0:
            return None
        if self.form == "equilibrium":
            return self.equilibrium
        if self.form == "ambient":
            return ambient if ambient is not None else self.ambient_mean
        return None

    def drift_terms(self, ambient: float | None = None) -> tuple[float, float]:
        """The drift as ``(c, k)`` with drift rate ``c − k · value`` (units/h):
        linear in the value, so the MILP can step it.  *ambient* only counts
        for the ``"ambient"`` form (``None``: the fit's mean)."""
        target = self.pull_target(ambient)
        if target is None:
            return self.offset, 0.0
        return self.offset + self.a * target, self.a

    def rate(self, value: float, ambient: float | None = None, on: Mapping[str, float] | None = None) -> float:
        """Rate of change (units/h) at *value* with modes *on* (fraction 0–1)."""
        c, k = self.drift_terms(ambient)
        r = c - k * value
        for mode, frac in (on or {}).items():
            r += self.gains.get(mode, 0.0) * frac
        return r

    def drift_rate(self, value: float, ambient: float | None = None) -> float:
        """Rate while off (units/h)."""
        return self.rate(value, ambient)

    def running_rate(self, mode: str, value: float, ambient: float | None = None) -> float:
        """Net rate while running in *mode* (units/h)."""
        return self.rate(value, ambient, {mode: 1.0})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ThermalModel":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})

    @classmethod
    def from_constraints(cls, tc: ThresholdConstraints) -> "ThermalModel":
        """The constant-rate model the config describes."""
        if tc.direction == "reduces":
            offset = tc.drift_rate_per_h
            gain = -(tc.active_rate_per_h + tc.drift_rate_per_h)
        else:
            offset = -tc.drift_rate_per_h
            gain = tc.active_rate_per_h + tc.drift_rate_per_h
        return cls(offset=offset, gains={device_mode(tc): gain})


# ---------------------------------------------------------------------------
# Windows — fixed-length slices of history
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Window:
    """One fixed-length slice of history."""

    start: datetime
    hours: float
    v0: float
    v1: float
    on: dict[str, float]
    """Fraction of the window each mode was running."""
    ambient: float | None = None

    @property
    def slope(self) -> float:
        return (self.v1 - self.v0) / self.hours

    @property
    def v_mid(self) -> float:
        return (self.v0 + self.v1) / 2.0


class StepSeries:
    """A step-held time series: each value holds until the next event.
    ``None`` values mark gaps (sensor unavailable)."""

    def __init__(self, events: Iterable[tuple[datetime, Any]]) -> None:
        pts = sorted(events, key=lambda e: e[0])
        self._ts = [t for t, _ in pts]
        self._vals = [v for _, v in pts]

    def at(self, ts: datetime) -> Any:
        i = bisect.bisect_right(self._ts, ts) - 1
        return self._vals[i] if i >= 0 else None

    def changes_between(self, lo: datetime, hi: datetime) -> list[datetime]:
        i = bisect.bisect_right(self._ts, lo)
        j = bisect.bisect_left(self._ts, hi)
        return self._ts[i:j]

    def runs(self, lo: datetime, hi: datetime) -> list[tuple[datetime | None, datetime, bool]]:
        """Periods within [lo, hi) the series is on (truthy): ``(start, end,
        ended)``.  *start* is ``None`` for a run already on at *lo*; *ended*
        is ``False`` when the run still goes on at *hi* or ends in a gap."""
        out: list[tuple[datetime | None, datetime, bool]] = []
        first = self.at(lo)
        running, start = bool(first), None
        for t in self.changes_between(lo, hi):
            v = self.at(t)
            on = bool(v) and v is not None
            if v is None and running:
                out.append((start, t, False))
                running = False
            elif on and not running:
                running, start = True, t
            elif not on and running:
                out.append((start, t, True))
                running = False
        if running:
            out.append((start, hi, False))
        return out

    def mean(self, lo: datetime, hi: datetime) -> float | None:
        """Time-weighted mean over [lo, hi); ``None`` if any part is a gap."""
        cuts = [lo, *self.changes_between(lo, hi), hi]
        total = 0.0
        for a, b in zip(cuts, cuts[1:]):
            v = self.at(a)
            if v is None:
                return None
            total += float(v) * (b - a).total_seconds()
        span = (hi - lo).total_seconds()
        return total / span if span > 0 else None


def build_windows(
    value: StepSeries,
    modes: Mapping[str, StepSeries],
    start: datetime,
    end: datetime,
    ambient: StepSeries | None = None,
    step: timedelta = WINDOW,
) -> list[Window]:
    """Cut history into windows; windows with a gap in value or mode are left out.

    *modes* map a mode to a step series of booleans (running or not).
    """
    out: list[Window] = []
    t = start
    hours = step.total_seconds() / 3600.0
    while t + step <= end:
        hi = t + step
        v0, v1 = value.at(t), value.at(hi)
        on: dict[str, float] = {}
        ok = v0 is not None and v1 is not None and not any(
            value.at(c) is None for c in value.changes_between(t, hi)
        )
        for mode, series in modes.items():
            frac = series.mean(t, hi) if ok else None
            if frac is None:
                ok = False
                break
            on[mode] = frac
        if ok:
            amb = ambient.mean(t, hi) if ambient is not None else None
            out.append(Window(t, hours, float(v0), float(v1), on, amb))
        t = hi
    return out


Run = tuple[datetime | None, datetime, bool]
"""One run of a mode: ``(start, end, ended)``, see ``StepSeries.runs``."""


def count_starts(runs: Sequence[Run]) -> int:
    """Starts among *runs*: those that start in the history and are no blip."""
    return sum(1 for s, e, ended in runs if s is not None and (not ended or e - s >= BLIP))


def _effective_on(
    windows: Sequence[Window], runs: Sequence[Run], dead: timedelta, coast: timedelta,
) -> list[float]:
    """Per window, the share of it a mode acts with *dead* time after each
    start and *coast* time after each stop.  A blip does nothing; a run
    shorter than the dead time does nothing and does not coast either."""
    out = [0.0] * len(windows)
    if not windows:
        return out
    starts = [w.start for w in windows]
    spans: list[tuple[datetime, datetime]] = []
    kept = [r for r in runs if not (r[0] is not None and r[2] and r[1] - r[0] < BLIP)]
    for i, (s, e, ended) in enumerate(kept):
        lo = s + dead if s is not None else None
        if lo is not None and e <= lo:
            continue
        hi = e + coast if ended else e
        if i + 1 < len(kept) and kept[i + 1][0] is not None:
            hi = min(hi, kept[i + 1][0])
        spans.append((lo if lo is not None else windows[0].start, hi))
    for lo, hi in spans:
        j = max(0, bisect.bisect_right(starts, lo) - 1)
        while j < len(windows) and windows[j].start < hi:
            w = windows[j]
            w_end = w.start + timedelta(hours=w.hours)
            overlap = (min(hi, w_end) - max(lo, w.start)).total_seconds()
            if overlap > 0:
                out[j] += overlap / (w.hours * 3600.0)
            j += 1
    return [min(1.0, x) for x in out]


def effective_windows(
    windows: Sequence[Window],
    runs: Mapping[str, Sequence[Run]],
    model: ThermalModel,
) -> list[Window]:
    """*windows* with each mode's share replaced by the share it acts, after
    *model*'s dead and coast times (for the prediction error and the chart).
    Modes without runs keep their share."""
    ons = {
        m: _effective_on(windows, rs, timedelta(hours=model.dead_time_h.get(m, 0.0)),
                         timedelta(hours=model.coast_h.get(m, 0.0)))
        for m, rs in runs.items()
    }
    return [replace(w, on={**w.on, **{m: ons[m][i] for m in ons}}) for i, w in enumerate(windows)]


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------


def _lstsq(rows: Sequence[Sequence[float]], ys: Sequence[float]) -> list[float] | None:
    """Ordinary least squares via the normal equations (small problems only)."""
    n = len(rows[0])
    A = [[sum(r[i] * r[j] for r in rows) for j in range(n)] for i in range(n)]
    b = [sum(r[i] * y for r, y in zip(rows, ys)) for i in range(n)]
    for i in range(n):
        p = max(range(i, n), key=lambda k: abs(A[k][i]))
        if abs(A[p][i]) < 1e-12:
            return None
        A[i], A[p], b[i], b[p] = A[p], A[i], b[p], b[i]
        for k in range(i + 1, n):
            f = A[k][i] / A[i][i]
            A[k] = [x - f * y for x, y in zip(A[k], A[i])]
            b[k] -= f * b[i]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (b[i] - sum(A[i][j] * x[j] for j in range(i + 1, n))) / A[i][i]
    return x


def _design(
    w: Window, modes: Sequence[str], form: str, on: Mapping[str, float] | None = None,
) -> list[float]:
    """One row of the fit of *form*: constant, running shares, and the pull
    regressor (its coefficient is ``a``)."""
    on = w.on if on is None else on
    row = [1.0] + [on.get(m, 0.0) for m in modes]
    if form == "ambient":
        row.append((w.ambient or 0.0) - w.v_mid)
    elif form == "equilibrium":
        row.append(-w.v_mid)
    return row


def _residuals(
    coef: Sequence[float], rows: Sequence[Sequence[float]], ys: Sequence[float],
) -> list[float]:
    return [y - sum(c * x for c, x in zip(coef, row)) for row, y in zip(rows, ys)]


def _fit_form(
    windows: Sequence[Window], modes: Sequence[str], form: str,
    ons: Sequence[Mapping[str, float]] | None = None,
) -> tuple[list[float], float, int, list[int]] | None:
    """Fit one form with one round of outlier removal; ``(coef, rmse,
    outliers, kept)`` — *kept* the indices of the windows fitted.  *ons*
    replace the windows' running shares (``None``: as measured)."""
    rows = [_design(w, modes, form, ons[i] if ons else None) for i, w in enumerate(windows)]
    ys = [w.slope for w in windows]
    coef = _lstsq(rows, ys)
    if coef is None:
        return None
    resid = _residuals(coef, rows, ys)
    mad = statistics.median(abs(r) for r in resid) * 1.4826
    limit = OUTLIER_SIGMAS * max(mad, MIN_RESIDUAL_SIGMA)
    keep = [i for i, r in enumerate(resid) if abs(r) <= limit]
    outliers = len(windows) - len(keep)
    if outliers and len(keep) >= 0.8 * len(windows):
        coef = _lstsq([rows[i] for i in keep], [ys[i] for i in keep])
        if coef is None:
            return None
    else:
        outliers, keep = 0, list(range(len(windows)))
    resid = _residuals(coef, [rows[i] for i in keep], [ys[i] for i in keep])
    rmse = math.sqrt(sum(r * r for r in resid) / len(resid))
    return coef, rmse, outliers, keep


def _search_lags(
    windows: Sequence[Window], modes: Sequence[str], form: str,
    runs: Mapping[str, Sequence[Run]], limit: float,
) -> tuple[dict[str, timedelta], dict[str, timedelta], bool]:
    """Dead and coast time per mode that explain *windows* best (``(dead,
    coast, significant)``), searched one at a time in ``LAG_STEP`` steps up to
    ``MAX_LAG``.  *significant*: they explain clearly more than none at all
    (BIC: each lag that is not 0 must pay for itself).

    A residual counts at most *limit*: a water change stays an outlier
    whatever the lags, while the windows a start falls in, which the plain
    fit takes for outliers, are exactly what the lags explain."""
    ys = [w.slope for w in windows]
    lags = [LAG_STEP * k for k in range(int(MAX_LAG / LAG_STEP) + 1)]
    dead = {m: timedelta(0) for m in runs}
    coast = {m: timedelta(0) for m in runs}
    cache: dict[tuple, float] = {}

    def rss(d: Mapping[str, timedelta], c: Mapping[str, timedelta]) -> float:
        key = tuple((m, d[m], c[m]) for m in runs)
        if key not in cache:
            eff = {m: _effective_on(windows, runs[m], d[m], c[m]) for m in runs}
            ons = [{**w.on, **{m: eff[m][i] for m in eff}} for i, w in enumerate(windows)]
            rows = [_design(w, modes, form, ons[i]) for i, w in enumerate(windows)]
            coef = _lstsq(rows, ys)
            cache[key] = math.inf if coef is None else sum(
                min(r * r, limit * limit) for r in _residuals(coef, rows, ys))
        return cache[key]

    base = rss(dead, coast)
    for _ in range(2):
        for m in runs:
            for which in (dead, coast):
                which[m] = min(lags, key=lambda lag: rss({**dead, m: lag} if which is dead else dead,
                                                          {**coast, m: lag} if which is coast else coast))
    best = rss(dead, coast)
    n = len(windows)
    free = sum(1 for m in runs for x in (dead[m], coast[m]) if x > timedelta(0))
    significant = (
        free > 0 and best > 0 and base < math.inf
        and n * math.log(base / best) > free * math.log(n)
    )
    return dead, coast, significant


def prediction_error(
    model: ThermalModel, windows: Sequence[Window], horizon_h: float,
) -> float | None:
    """RMSE of *model*'s value *horizon_h* hours after a measured one, over
    every stretch of gapless *windows* that long (modes and ambient as they
    were); ``None`` with fewer than ``MIN_HORIZON_RUNS`` such stretches."""
    errors: list[float] = []
    ws = sorted(windows, key=lambda w: w.start)
    for i, first in enumerate(ws):
        value, covered = first.v0, 0.0
        for j in range(i, len(ws)):
            w = ws[j]
            if j > i and abs((w.start - ws[j - 1].start).total_seconds() / 3600.0 - ws[j - 1].hours) > 1e-6:
                break   # a gap
            value += model.rate(value, w.ambient, w.on) * w.hours
            covered += w.hours
            if covered >= horizon_h - 1e-9:
                errors.append(w.v1 - value)
                break
    if len(errors) < MIN_HORIZON_RUNS:
        return None
    return math.sqrt(sum(e * e for e in errors) / len(errors))


def _relaxes(coef: Sequence[float], windows: Sequence[Window]) -> bool:
    """Whether an equilibrium fit is physical: it relaxes (0 < a ≤
    ``MAX_RELAX_RATE``) towards an equilibrium not absurdly far from the values
    seen (``MAX_EQUILIBRIUM_SPANS``)."""
    a = coef[-1]
    if not 0.0 < a <= MAX_RELAX_RATE:
        return False
    vs = [w.v_mid for w in windows]
    lo, hi = min(vs), max(vs)
    margin = MAX_EQUILIBRIUM_SPANS * max(hi - lo, 1.0)
    return lo - margin <= coef[0] / a <= hi + margin


def _pays_off(
    eq: tuple[list[float], float, int, list[int]], const: tuple[list[float], float, int, list[int]],
) -> bool:
    """Whether the equilibrium fit explains clearly more than the constant
    one: its extra parameter pays for itself (BIC) and it removes at least
    ``EQUILIBRIUM_MIN_GAIN`` of the squared error."""
    if const[1] <= 0:
        return False
    # Mean squared errors, so differently many outliers do not decide it.
    n, ratio = len(eq[3]), (eq[1] / const[1]) ** 2
    return ratio <= 1.0 - EQUILIBRIUM_MIN_GAIN and -n * math.log(ratio) > math.log(n)


def _with_start_loss(
    best: tuple[list[float], float, int, list[int]], form: str, fit_ws: Sequence[Window],
    modes: Sequence[str], runs: Mapping[str, Sequence[Run]] | None,
) -> tuple[tuple[list[float], float, int, list[int]], dict[str, float], dict[str, float],
           dict[str, int], str | None]:
    """The start-up loss for the fit *best* of *form*: dead and coast times
    searched on its windows, then the form fitted again with what each mode
    really acted.  ``(fit, dead_h, coast_h, starts, reason)``."""
    dead: dict[str, float] = {}
    coast: dict[str, float] = {}
    starts = {m: count_starts(rs) for m, rs in (runs or {}).items() if m in modes}
    loss_reason: str | None = None
    if not starts:
        loss_reason = "no switch history"
    elif (few := [m for m, k in starts.items() if k < MIN_STARTS]):
        loss_reason = f"only {starts[few[0]]} starts of '{few[0]}' (need {MIN_STARTS})"
    else:
        mode_runs = {m: (runs or {})[m] for m in starts}
        d, c, significant = _search_lags(
            fit_ws, modes, form, mode_runs, OUTLIER_SIGMAS * max(best[1], MIN_RESIDUAL_SIGMA),
        )
        if significant:
            eff = {m: _effective_on(fit_ws, mode_runs[m], d[m], c[m]) for m in mode_runs}
            ons = [{**w.on, **{m: eff[m][i] for m in eff}} for i, w in enumerate(fit_ws)]
            refit = _fit_form(fit_ws, modes, form, ons)
            if refit is not None:
                best = refit
                dead = {m: d[m].total_seconds() / 3600.0 for m in mode_runs}
                coast = {m: c[m].total_seconds() / 3600.0 for m in mode_runs}
        if not dead:
            dead = {m: 0.0 for m in mode_runs}
            coast = {m: 0.0 for m in mode_runs}
    return best, dead, coast, starts, loss_reason


def fit(
    windows: Sequence[Window],
    modes: Sequence[str],
    fitted_at: datetime | None = None,
    runs: Mapping[str, Sequence[Run]] | None = None,
) -> tuple[ThermalModel | None, str]:
    """Fit a thermal model; returns ``(model, reason)`` — model ``None`` when
    the data cannot support one (*reason* says why).

    *runs*: each mode's runs over the history (``StepSeries.runs``).  With
    them, the start-up loss is learned too; without (or when the history
    shows none) it is 0 and the rates are those of the plain fit."""
    if not windows:
        return None, "no usable history"
    off = [w for w in windows if all(w.on.get(m, 0.0) <= 0.0 for m in modes)]
    on_counts = {m: sum(1 for w in windows if w.on.get(m, 0.0) > 0.0) for m in modes}
    if len(off) < MIN_OFF_WINDOWS:
        return None, f"only {len(off)} idle windows (need {MIN_OFF_WINDOWS})"
    for m, n in on_counts.items():
        if n < MIN_ON_WINDOWS:
            return None, f"only {n} windows with '{m}' running (need {MIN_ON_WINDOWS})"

    const = _fit_form(windows, modes, "constant")
    if const is None:
        return None, "the running and idle periods cannot be told apart"
    # Candidate forms, preferred first; the constant form is the fallback.
    candidates: list[tuple[str, tuple[list[float], float, int, list[int]], list[Window]]] = [
        ("constant", const, list(windows))]

    ambients = [w.ambient for w in windows if w.ambient is not None]
    amb_chosen = False
    if len(ambients) >= 0.9 * len(windows) and len(ambients) >= 2:
        spread = max(ambients) - min(ambients)
        amb_ws = [w for w in windows if w.ambient is not None]
        amb = _fit_form(amb_ws, modes, "ambient") if spread >= MIN_AMBIENT_SPREAD else None
        if amb is not None and amb[0][-1] > 0 and amb[1] < AMBIENT_GAIN * const[1]:
            candidates.insert(0, ("ambient", amb, amb_ws))
            amb_chosen = True
    if not amb_chosen:
        eq = _fit_form(windows, modes, "equilibrium")
        if eq is not None and _relaxes(eq[0], windows) and _pays_off(eq, const):
            candidates.insert(0, ("equilibrium", eq, list(windows)))

    for form, best, fit_ws in candidates:
        best, dead, coast, starts, loss_reason = _with_start_loss(best, form, fit_ws, modes, runs)
        if form != "equilibrium" or _relaxes(best[0], windows):
            break

    coef, rmse, outliers, _kept = best
    gains = {m: coef[1 + i] for i, m in enumerate(modes)}
    a = coef[-1] if form in ("ambient", "equilibrium") else 0.0
    offset, equilibrium = coef[0], None
    if form == "equilibrium":
        offset, equilibrium = 0.0, coef[0] / a
    model = ThermalModel(
        offset=offset, gains=gains, a=a, form=form, equilibrium=equilibrium, source="learned",
        fitted_at=fitted_at.isoformat() if fitted_at else None,
        windows=len(windows), off_windows=len(off), on_windows=on_counts,
        rmse=rmse, outliers=outliers,
        ambient_mean=statistics.fmean(ambients) if ambients else None,
        dead_time_h=dead, coast_h=coast, starts=starts, start_loss_reason=loss_reason,
    )
    acting = effective_windows(windows, {m: (runs or {})[m] for m in dead}, model) if dead else windows
    model.horizon_error = prediction_error(model, acting, ERROR_HORIZON_H)
    model.horizon_h = ERROR_HORIZON_H if model.horizon_error is not None else None
    # Physical sanity: a cooling mode must cool, a heating mode must heat.
    ref = statistics.fmean(w.v_mid for w in windows)
    for m in modes:
        net = model.running_rate(m, ref)
        if m == COOL and (gains[m] >= 0 or net >= 0):
            return None, f"fitted '{m}' does not cool (net {net:+.3f}/h)"
        if m == HEAT and (gains[m] <= 0 or net <= 0):
            return None, f"fitted '{m}' does not heat (net {net:+.3f}/h)"
    return model, "ok"


def simulate(
    model: ThermalModel,
    windows: Sequence[Window],
    reset_every: timedelta = timedelta(hours=6),
) -> list[float]:
    """Open-loop value at the end of each window, restarted from the measured
    value every *reset_every* (and after gaps) — for the Learning chart."""
    out: list[float] = []
    v: float | None = None
    anchor: datetime | None = None
    prev_end: datetime | None = None
    for w in windows:
        gap = prev_end is not None and w.start != prev_end
        if v is None or gap or anchor is None or w.start - anchor >= reset_every:
            v, anchor = w.v0, w.start
        v = v + w.hours * model.rate(v, w.ambient, w.on)
        out.append(v)
        prev_end = w.start + timedelta(hours=w.hours)
    return out
