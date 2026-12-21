"""Battery efficiency, conversion loss and self-consumption, learned from
measurements (#158, #169).

The battery model has three loss terms (``StorageConstraints``): the
proportional conversion loss (``charge_efficiency`` / ``discharge_efficiency``),
a fixed loss while the inverter converts (``charge_loss_w`` /
``discharge_loss_w``) and a constant
self-consumption (``self_consumption_w``) drawn from the stored energy at all
times.  This module learns them from what the controller records anyway: AC
power and SoC, per 5 minutes.

SoC readings are coarse (whole percent), a BMS re-calibrates them now and
then, and some batteries' SoC does not track their energy well at all — so
a balance over a short interval is useless.  The **energy balance** uses
long windows instead:

* A *rest point* is a moment the battery has been idle (no counted power,
  see below) for a while, so the SoC reading has settled.
* A *window* runs from one rest point to the next one at least 12 h later.
  In it, the measured AC energy must explain the change of the stored
  energy::

      η·(E_in − P_active·h_in) − (E_out + P_active·h_out)/η − P_self·hours = ΔE_stored

  with ``h_in`` / ``h_out`` the hours with counted charging / discharging
  power.  A single reading's error is bounded and does not add up, while the
  losses grow with throughput and time, so a least-squares fit over many
  windows finds η (per direction, symmetric) and P_self.
* The fixed loss P_active is told apart from η only when the windows differ
  in mean power (the same energy moved in few or in many hours), and the
  hours are only known from 5-minute rows: an hourly mean does not say how
  long the inverter ran.  It is fitted from the windows with known hours
  and kept when its uncertainty is small (``_MAX_ACTIVE_LOSS_SE_W``);
  otherwise the configured values are used and only η and P_self are
  fitted.  The balance cannot tell the two directions apart: a learned
  fixed loss is one value for both.
* A battery that reports its battery-side power has its efficiency and
  fixed loss measured directly (``core/learning/battery_conversion``).  The balance
  then only fits P_self with those fixed (``fit_self_consumption``): what
  the SoC readings show as lost beyond the measured conversion.
* A window with a SoC jump inside (a change the measured power cannot
  explain: BMS re-calibration) is dropped, because one of its two readings
  was wrong — except from *full* to *full*: a BMS calibrates to 100 % at
  the end of a charge (many snap from the mid 90s to 100 % there).
* The fit is confident only when the model explains the windows (RMS within
  3 % of the capacity); a battery whose SoC reading does not track its
  energy keeps its configured values.

Charging power at or below ``standby_w`` is left out: the battery's own
standby draw (always a draw, so positive) is fixed household load for the
planner and the savings accounting.  Discharging is counted down to a small
noise floor: a battery trickling 20-50 W into the house for hours delivers
real energy.  A sample without a SoC reading keeps the previous one (the
BMS reports SoC less often than power), so it does not split the history.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

__all__ = [
    "BalanceEstimate",
    "BalanceWindow",
    "find_balance_windows",
    "find_energy_windows",
    "fit_balance",
]

_MAX_GAP = timedelta(minutes=5)
"""A longer gap between two samples ends the contiguous stretch: the energy
moved during it is unknown."""

_REST = timedelta(minutes=10)
"""Idle this long before a SoC reading counts as settled."""

_JUMP_PCT = 3.0
"""SoC change (percentage points) beyond what the measured power explains,
between two samples, that marks a BMS re-calibration."""

_DISCHARGE_NOISE_W = 10.0
"""Discharge power below this is measurement noise, not energy delivered."""

_SOC_TOL = 0.5
"""Two readings within this many percentage points count as the same SoC."""

_MAX_ACTIVE_BUCKET_S = 900.0
"""Longest bucket whose power says how long the inverter converted: an hourly
mean of 100 W can be 100 W for the hour or 1.2 kW for five minutes."""

_MAX_ACTIVE_LOSS_SE_W = 10.0
"""Largest standard error (W) of a learned fixed conversion loss."""


def _active_hours(p_in: float, p_out: float, hours: float) -> tuple[float, float]:
    """Hours of a bucket with counted power, per direction.  A bucket that
    both charged and discharged is shared by power."""
    if p_in <= 0.0 and p_out <= 0.0:
        return 0.0, 0.0
    return hours * p_in / (p_in + p_out), hours * p_out / (p_in + p_out)


@dataclass
class _Rest:
    ts: datetime
    soc: float
    e_in: float
    e_out: float
    jumps: int
    h_in: float = 0.0
    h_out: float = 0.0
    coarse: int = 0


@dataclass
class _Stretch:
    """State of one contiguous run of samples."""

    e_in: float = 0.0
    e_out: float = 0.0
    h_in: float = 0.0
    h_out: float = 0.0
    coarse: int = 0
    """Buckets with power that are too long to tell how long it flowed."""
    jumps: int = 0
    idle_since: datetime | None = None
    rest: _Rest | None = None
    rests: list[_Rest] = field(default_factory=list)

    def close_rest(self) -> None:
        if self.rest is not None:
            self.rests.append(self.rest)
            self.rest = None


Sample = tuple
"""``(timestamp, power_w, soc_pct)``, optionally followed by
``(bucket_seconds, pos_w, neg_w)``: the bucket's length (default 5 minutes)
and the means of the power's positive and negative part (so a bucket that
both charged and discharged counts both).  A bucket's values hold from its
timestamp to the next sample."""


def _stretches(
    samples: Iterable[Sample],
    capacity_kwh: float,
    standby_w: float,
) -> list[_Stretch]:
    """Contiguous runs of samples with their energy counts and rest points.

    Buckets of any length (5-minute and hourly rows) can follow each other;
    a gap longer than the previous bucket (plus a minute) ends the run."""
    stretches: list[_Stretch] = []
    cur: _Stretch | None = None
    prev: tuple[datetime, float, float, float] | None = None  # ts, in W, out W, bucket s
    last_soc: float | None = None
    reading: float | None = None   # the last real SoC reading …
    since_in = since_out = 0.0     # … and the energy moved since it

    def counted(pos: float, neg: float) -> tuple[float, float]:
        # Standby draw while charging and noise while discharging are not energy moved.
        return (pos if pos > standby_w else 0.0,
                neg if neg > min(_DISCHARGE_NOISE_W, standby_w) else 0.0)

    for sample in samples:
        ts, power, soc = sample[0], sample[1], sample[2]
        bucket_s = float(sample[3]) if len(sample) > 3 and sample[3] else _MAX_GAP.total_seconds()
        pos, neg = (sample[4], sample[5]) if len(sample) > 5 else (None, None)
        if power is None and pos is None and neg is None:
            continue
        real_soc = soc is not None
        if soc is None:
            soc = last_soc
        if soc is None:
            continue
        soc = last_soc = float(soc)
        if pos is None and neg is None:
            p = float(power)
            pos, neg = max(p, 0.0), max(-p, 0.0)
        p_in, p_out = counted(float(pos or 0.0), float(neg or 0.0))

        gap = (prev is None or ts <= prev[0]
               or (ts - prev[0]).total_seconds() > prev[3] + 60.0)
        if gap:
            if cur is not None:
                cur.close_rest()
            cur = _Stretch()
            stretches.append(cur)
            cur.idle_since = ts if p_in == p_out == 0.0 else None
            prev = (ts, p_in, p_out, bucket_s)
            reading, since_in, since_out = (soc if real_soc else None), 0.0, 0.0
            continue
        assert cur is not None
        hours = (ts - prev[0]).total_seconds() / 3600.0
        e_in, e_out = prev[1] * hours / 1000.0, prev[2] * hours / 1000.0
        cur.e_in += e_in
        cur.e_out += e_out
        h_in, h_out = _active_hours(prev[1], prev[2], hours)
        cur.h_in += h_in
        cur.h_out += h_out
        if h_in + h_out > 0.0 and prev[3] > _MAX_ACTIVE_BUCKET_S:
            cur.coarse += 1
        since_in += e_in
        since_out += e_out
        # A jump: a change of the reading well beyond what the energy moved
        # since the last reading explains (BMS re-calibration).
        if real_soc:
            if reading is not None:
                explained = abs(since_in - since_out) / capacity_kwh * 100.0
                if abs(soc - reading) > explained + _JUMP_PCT:
                    cur.jumps += 1
            reading, since_in, since_out = soc, 0.0, 0.0

        if p_in == p_out == 0.0:
            if cur.idle_since is None:
                cur.idle_since = ts
            if real_soc and ts + timedelta(seconds=bucket_s) - cur.idle_since >= _REST:
                # Settled.  Each reading seen while idle is an anchor (the
                # stored energy cannot change much without power); it
                # follows its reading to the last time it was shown.
                if cur.rest is not None and abs(cur.rest.soc - soc) <= _SOC_TOL:
                    cur.rest.ts = ts
                else:
                    cur.close_rest()
                    cur.rest = _Rest(ts, soc, cur.e_in, cur.e_out, cur.jumps,
                                     cur.h_in, cur.h_out, cur.coarse)
        else:
            cur.idle_since = None
            cur.close_rest()
        prev = (ts, p_in, p_out, bucket_s)
    if cur is not None:
        cur.close_rest()
    return stretches


_BALANCE_MIN_WINDOW = timedelta(hours=12)
"""Shortest window: the losses must be large against a reading's error."""

_ETA_GRID = [0.70 + 0.0025 * i for i in range(121)]  # 0.70 … 1.00


_ENERGY_WINDOW = timedelta(days=30)
"""Windows without SoC readings (``find_energy_windows``): long enough that
the throughput dwarfs the unknown change of the stored energy."""

_MIN_COVERAGE = 0.95
"""Share of an energy window that must have measured power."""

_SOC_SIGMA_CAPACITIES = 0.02
"""Uncertainty of a SoC window's stored-energy change (its two readings)."""

_ENERGY_SIGMA_CAPACITIES = 0.5
"""Uncertainty of an energy window's stored-energy change: unknown, but it
cannot exceed the usable capacity."""

_MAX_NORMALIZED_RMS = 1.5
"""The windows' unexplained energy, in units of their uncertainty, must stay
below this for a confident fit."""


@dataclass(frozen=True)
class BalanceWindow:
    """One window: rest point to rest point (``soc_known``), or a stretch of
    power without SoC readings, whose stored-energy change is unknown."""

    start: datetime
    end: datetime
    energy_in_kwh: float
    energy_out_kwh: float
    delta_stored_kwh: float
    soc_known: bool = True
    charge_hours: float | None = None
    discharge_hours: float | None = None
    """Hours with counted charging / discharging power, when the samples
    were fine enough to tell (``_MAX_ACTIVE_BUCKET_S``); else None."""

    @property
    def active_known(self) -> bool:
        return self.charge_hours is not None and self.discharge_hours is not None

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600.0

    def sigma_kwh(self, capacity_kwh: float) -> float:
        return capacity_kwh * (_SOC_SIGMA_CAPACITIES if self.soc_known else _ENERGY_SIGMA_CAPACITIES)

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "energy_in_kwh": round(self.energy_in_kwh, 4),
            "energy_out_kwh": round(self.energy_out_kwh, 4),
            "delta_stored_kwh": round(self.delta_stored_kwh, 4) if self.soc_known else None,
            "soc_known": self.soc_known,
            "charge_hours": None if self.charge_hours is None else round(self.charge_hours, 3),
            "discharge_hours": None if self.discharge_hours is None else round(self.discharge_hours, 3),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> BalanceWindow:
        return cls(
            start=datetime.fromisoformat(d["start"]),
            end=datetime.fromisoformat(d["end"]),
            energy_in_kwh=float(d["energy_in_kwh"]),
            energy_out_kwh=float(d["energy_out_kwh"]),
            delta_stored_kwh=float(d.get("delta_stored_kwh") or 0.0),
            soc_known=bool(d.get("soc_known", True)),
            charge_hours=None if d.get("charge_hours") is None else float(d["charge_hours"]),
            discharge_hours=None if d.get("discharge_hours") is None else float(d["discharge_hours"]),
        )


@dataclass
class BalanceEstimate:
    """Efficiency per direction (symmetric), fixed loss while converting
    and constant self-consumption."""

    efficiency: float
    self_consumption_w: float
    windows: int
    energy_in_kwh: float
    days: float
    rms_error_kwh: float
    """Root mean square of the windows' unexplained energy."""
    confident: bool
    fitted_at: str = ""
    basis: str = "soc"
    """Which windows the estimate rests on: ``soc`` (rest to rest), ``energy``
    (long stretches without SoC readings) or ``both``."""
    soc_windows: int = 0
    energy_windows: int = 0
    charge_loss_w: float = 0.0
    discharge_loss_w: float = 0.0
    """Fixed loss while converting the fit ran on: learned (one value for
    both directions), or the given ones."""
    conversion_loss_learned: bool = False
    """True when the fixed loss was fitted (the windows differ enough in
    mean power); False when it was given."""
    efficiency_given: bool = False
    """True when the efficiency was given too (measured directly) and only
    the self-consumption was fitted."""
    conversion_loss_se_w: float | None = None
    """Standard error of the fixed loss the windows allow (None: no window
    with known conversion hours)."""

    @property
    def round_trip(self) -> float:
        return self.efficiency ** 2

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["round_trip"] = round(self.round_trip, 4)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> BalanceEstimate:
        names = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in names})


def find_balance_windows(
    samples: Iterable[Sample],
    capacity_kwh: float,
    *,
    standby_w: float = 50.0,
    max_soc_pct: float = 100.0,
    min_window: timedelta = _BALANCE_MIN_WINDOW,
) -> list[BalanceWindow]:
    """Windows from rest point to rest point, at least *min_window* long,
    chained without overlap.  A window with a SoC jump inside is dropped,
    unless both ends are at full (the BMS calibrates there)."""
    if capacity_kwh <= 0:
        return []
    full = min(max_soc_pct, 100.0) - 1.0
    out: list[BalanceWindow] = []
    for st in _stretches(samples, capacity_kwh, standby_w):
        rests = st.rests
        i = 0
        while i < len(rests):
            a = rests[i]
            j = next((k for k in range(i + 1, len(rests)) if rests[k].ts - a.ts >= min_window), None)
            if j is None:
                break
            b = rests[j]
            if b.jumps == a.jumps or (a.soc >= full and b.soc >= full):
                fine = b.coarse == a.coarse
                out.append(BalanceWindow(
                    start=a.ts, end=b.ts,
                    energy_in_kwh=b.e_in - a.e_in, energy_out_kwh=b.e_out - a.e_out,
                    delta_stored_kwh=(b.soc - a.soc) / 100.0 * capacity_kwh,
                    charge_hours=b.h_in - a.h_in if fine else None,
                    discharge_hours=b.h_out - a.h_out if fine else None,
                ))
            i = j
    return out


def find_energy_windows(
    samples: Iterable[Sample],
    *,
    standby_w: float = 50.0,
    span: timedelta = _ENERGY_WINDOW,
) -> list[BalanceWindow]:
    """Windows of *span* over the samples **without** a SoC reading (power
    history imported without state of charge).  The change of the stored
    energy is unknown, but bounded by the capacity — small against a
    month's throughput.  A window needs measured power for
    ``_MIN_COVERAGE`` of its time."""
    out: list[BalanceWindow] = []
    start: datetime | None = None
    e_in = e_out = covered = h_in = h_out = 0.0
    coarse = False

    def close() -> None:
        if start is not None and covered >= _MIN_COVERAGE * span.total_seconds():
            out.append(BalanceWindow(
                start, start + span, e_in, e_out, 0.0, soc_known=False,
                charge_hours=None if coarse else h_in,
                discharge_hours=None if coarse else h_out,
            ))

    for sample in samples:
        ts, power, soc = sample[0], sample[1], sample[2]
        if soc is not None:
            continue
        bucket_s = float(sample[3]) if len(sample) > 3 and sample[3] else _MAX_GAP.total_seconds()
        pos, neg = (sample[4], sample[5]) if len(sample) > 5 else (None, None)
        if pos is None and neg is None:
            if power is None:
                continue
            pos, neg = max(float(power), 0.0), max(-float(power), 0.0)
        pos, neg = float(pos or 0.0), float(neg or 0.0)
        if start is None or ts >= start + span:
            close()
            start, e_in, e_out, covered = ts, 0.0, 0.0, 0.0
            h_in, h_out, coarse = 0.0, 0.0, False
        hours = bucket_s / 3600.0
        p_in = pos if pos > standby_w else 0.0
        p_out = neg if neg > min(_DISCHARGE_NOISE_W, standby_w) else 0.0
        e_in += p_in * hours / 1000.0
        e_out += p_out * hours / 1000.0
        a_in, a_out = _active_hours(p_in, p_out, hours)
        h_in += a_in
        h_out += a_out
        coarse = coarse or (a_in + a_out > 0.0 and bucket_s > _MAX_ACTIVE_BUCKET_S)
        covered += bucket_s
    close()
    return out


def _active(w: BalanceWindow, eta_c: float, eta_d: float,
            loss_c: float = 1.0, loss_d: float = 1.0) -> float:
    """Stored energy (kWh) the fixed conversion loss costs in *w*, for
    *loss_c* / *loss_d* kW while charging / discharging."""
    return eta_c * loss_c * (w.charge_hours or 0.0) + loss_d * (w.discharge_hours or 0.0) / eta_d


def _solve_nonneg(
    r: list[float], a: list[float], h: list[float], wts: list[float],
) -> tuple[float, float]:
    """Weighted least squares of ``r ≈ L·a + P·h`` with L, P ≥ 0."""
    saa = sum(wt * x * x for wt, x in zip(wts, a, strict=True))
    shh = sum(wt * x * x for wt, x in zip(wts, h, strict=True))
    sah = sum(wt * x * y for wt, x, y in zip(wts, a, h, strict=True))
    sar = sum(wt * x * y for wt, x, y in zip(wts, a, r, strict=True))
    shr = sum(wt * x * y for wt, x, y in zip(wts, h, r, strict=True))
    det = saa * shh - sah * sah
    if det > 1e-12 * max(saa * shh, 1e-30):
        loss, p = (sar * shh - shr * sah) / det, (shr * saa - sar * sah) / det
        if loss >= 0.0 and p >= 0.0:
            return loss, p
    only_loss = max(0.0, sar / saa) if saa > 0 else 0.0
    only_p = max(0.0, shr / shh) if shh > 0 else 0.0

    def sse(loss: float, p: float) -> float:
        return sum(wt * (ri - loss * ai - p * hi) ** 2
                   for wt, ri, ai, hi in zip(wts, r, a, h, strict=True))

    return min(((only_loss, 0.0), (0.0, only_p)), key=lambda x: sse(*x))


def _fit(
    ws: list[BalanceWindow], capacity_kwh: float,
    losses_kw: tuple[float, float] | None = (0.0, 0.0),
    etas: tuple[float, float] | None = None,
) -> tuple[float, float, float, list[float]]:
    """Weighted least squares over the η grid: (η, P_active kW, P_self kW,
    residuals).  *losses_kw*: the fixed conversion loss while charging and
    discharging, or None to fit one value for both (every window must then
    have its conversion hours).  *etas*: the efficiency per direction when
    it is given too; only P_self is fitted then (η returned is their
    geometric mean)."""
    best: tuple[float, float, float, float, list[float]] | None = None
    wts = [1.0 / w.sigma_kwh(capacity_kwh) ** 2 for w in ws]
    hours = [w.hours for w in ws]
    hh = sum(wt * h * h for wt, h in zip(wts, hours, strict=True))
    for eta_c, eta_d in ([etas] if etas else [(eta, eta) for eta in _ETA_GRID]):
        r = [eta_c * w.energy_in_kwh - w.energy_out_kwh / eta_d - w.delta_stored_kwh for w in ws]
        if losses_kw is None:
            act = [_active(w, eta_c, eta_d) for w in ws]
            loss, p_kw = _solve_nonneg(r, act, hours, wts)
        else:
            loss = max(losses_kw)
            r = [ri - _active(w, eta_c, eta_d, *losses_kw) for ri, w in zip(r, ws, strict=True)]
            p_kw = max(0.0, sum(wt * ri * h for wt, ri, h in zip(wts, r, hours, strict=True)) / hh)
            act = [0.0] * len(ws)
        res = [ri - loss * ai - p_kw * h for ri, ai, h in zip(r, act, hours, strict=True)]
        sse = sum(wt * x * x for wt, x in zip(wts, res, strict=True))
        if best is None or sse < best[0]:
            best = (sse, math.sqrt(eta_c * eta_d), loss, p_kw, res)
    assert best is not None
    return best[1], best[2], best[3], best[4]


def _active_loss_se_w(ws: list[BalanceWindow], capacity_kwh: float, eta: float) -> float | None:
    """Standard error (W) of the fixed conversion loss the windows allow,
    with η and P_self fitted next to it: small only when the windows differ
    in mean power, so the loss per hour converting can be told from the
    loss per kWh.  None when it cannot be told at all."""
    rows = [
        (w.energy_in_kwh + w.energy_out_kwh / eta ** 2, _active(w, eta, eta), w.hours,
         1.0 / w.sigma_kwh(capacity_kwh) ** 2)
        for w in ws
    ]
    m = [[sum(wt * row[i] * row[j] for *row, wt in rows) for j in range(3)] for i in range(3)]
    det = (
        m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
        - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
        + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
    )
    scale = m[0][0] * m[1][1] * m[2][2]
    if scale <= 0 or det <= 1e-9 * scale:
        return None
    variance = (m[0][0] * m[2][2] - m[0][2] * m[2][0]) / det
    return math.sqrt(variance) * 1000.0 if variance > 0 else None


def fit_balance(
    windows: Iterable[BalanceWindow],
    capacity_kwh: float,
    *,
    min_windows: int = 6,
    min_days: float = 4.0,
    min_throughput_capacities: float = 1.5,
    max_rms_capacities: float = 0.03,
    fitted_at: datetime | None = None,
    charge_loss_w: float = 0.0,
    discharge_loss_w: float = 0.0,
    efficiencies: tuple[float, float] | None = None,
) -> BalanceEstimate | None:
    """Weighted least-squares fit of η (per direction, symmetric), P_self ≥ 0
    and, where the windows allow it, the fixed conversion loss.

    *charge_loss_w* / *discharge_loss_w*: the configured fixed loss.  The
    fit learns its own (one value for both directions) from the windows
    with known conversion hours when those alone give a confident estimate
    and tell the fixed loss from η (``_MAX_ACTIVE_LOSS_SE_W``); otherwise it
    runs on the configured ones.

    *efficiencies*: ``(charge, discharge)`` when efficiency and fixed loss
    were measured directly (``core/learning/battery_conversion``).  Then they are all
    taken as given and only P_self is fitted: what the SoC readings show as
    lost beyond the measured conversion.

    Each window counts by its uncertainty: a SoC window's stored-energy
    change is known to a few percent of the capacity, an energy window's
    only to ± half of it.  Tried on all windows, then on the SoC windows
    alone, then on the energy windows alone; the first confident one is the
    estimate — so a battery whose SoC does not track its energy (its SoC
    windows do not fit) is still learned from its power history.

    Confident with at least *min_windows* windows over *min_days* that
    together charged *min_throughput_capacities* × the capacity, when the
    model explains them within their uncertainty, and the SoC windows'
    unexplained energy (RMS) stays below *max_rms_capacities* × the capacity.
    """
    ws = [w for w in windows if w.hours > 0]
    if len(ws) < 2:
        return None
    soc = [w for w in ws if w.soc_known]
    energy = [w for w in ws if not w.soc_known]

    def estimate(
        sel: list[BalanceWindow], basis: str, learn_loss: bool = False,
    ) -> BalanceEstimate | None:
        if len(sel) < 2:
            return None
        known = [w for w in sel if w.active_known]
        se_w = None
        given = (charge_loss_w / 1000.0, discharge_loss_w / 1000.0)
        if efficiencies is not None:
            # The fixed loss needs the hours of converting: with enough
            # such windows the others are left out.
            if max(given) > 0 and len(known) >= min_windows:
                sel = known
            eta, _, p_kw, res = _fit(sel, capacity_kwh, given, efficiencies)
            losses = given
        elif learn_loss:
            sel = known
            if len(sel) < 3:
                return None
            eta, loss_kw, p_kw, res = _fit(sel, capacity_kwh, None)
            losses = (loss_kw, loss_kw)
            se_w = _active_loss_se_w(sel, capacity_kwh, eta)
            if se_w is None or se_w > _MAX_ACTIVE_LOSS_SE_W:
                return None
        else:
            losses = given
            eta, _, p_kw, res = _fit(sel, capacity_kwh, given)
            if len(known) >= 3:
                se_w = _active_loss_se_w(known, capacity_kwh, eta)
        norm = math.sqrt(sum((x / w.sigma_kwh(capacity_kwh)) ** 2 for x, w in zip(res, sel, strict=True))
                         / len(sel))
        soc_res = [x for x, w in zip(res, sel, strict=True) if w.soc_known]
        rms = math.sqrt(sum(x * x for x in (soc_res or res)) / len(soc_res or res))
        e_in = sum(w.energy_in_kwh for w in sel)
        days = (max(w.end for w in sel) - min(w.start for w in sel)).total_seconds() / 86400.0
        confident = (
            len(sel) >= min_windows and days >= min_days
            and e_in >= min_throughput_capacities * capacity_kwh
            # not stuck at the edge of the search
            and (efficiencies is not None or _ETA_GRID[0] < eta < _ETA_GRID[-1])
            and norm <= _MAX_NORMALIZED_RMS
            and (not soc_res or rms <= max_rms_capacities * capacity_kwh)
        )
        return BalanceEstimate(
            efficiency=round(eta, 4),
            self_consumption_w=round(p_kw * 1000.0, 1),
            windows=len(sel),
            energy_in_kwh=round(e_in, 3),
            days=round(days, 2),
            rms_error_kwh=round(rms, 4),
            confident=confident,
            fitted_at=fitted_at.isoformat() if fitted_at else "",
            basis=basis,
            soc_windows=sum(1 for w in sel if w.soc_known),
            energy_windows=sum(1 for w in sel if not w.soc_known),
            charge_loss_w=round(losses[0] * 1000.0, 1),
            discharge_loss_w=round(losses[1] * 1000.0, 1),
            conversion_loss_learned=learn_loss and efficiencies is None,
            efficiency_given=efficiencies is not None,
            conversion_loss_se_w=None if se_w is None else round(se_w, 1),
        )

    sets = [(ws, "both" if soc and energy else ("soc" if soc else "energy"))]
    if soc and energy:
        sets += [(soc, "soc"), (energy, "energy")]
    # With the fixed loss learned first; only a confident one counts.
    learned = (
        [estimate(sel, basis, learn_loss=True) for sel, basis in sets] if efficiencies is None else []
    )
    candidates = [estimate(sel, basis) for sel, basis in sets]
    found = [c for c in candidates if c is not None]
    return next(
        (c for c in [*learned, *found] if c is not None and c.confident),
        found[0] if found else None,
    )
