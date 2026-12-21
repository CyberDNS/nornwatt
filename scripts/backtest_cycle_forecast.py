"""Backtest the short-term cycle forecast of an on/off consumer.

Learns the cycle model (``core/learning/cycle_model.py``) on the first days of a
device's 5-minute history and replays every 15-minute plan of the remaining
days: the forecast of today (the daily energy spread over the learned hourly
shape) against the same forecast with the short-term correction from the
device's on/off state.  Both get the real energy of the day, so only how it is
spread over time is compared, and both are scored on the energy per 15-minute
block ahead of the plan.

Input: the 5-minute history as the MCP tool ``get_history`` returns it
(``resolution: "5m"``) or as a list of ``[timestamp, watts]``, and the learned
model as ``get_learned_forecasts`` shows it (its ``model`` object), for the
hourly shape.

Usage:
    python scripts/backtest_cycle_forecast.py history.json model.json \\
        --device heatpump_meter --train-days 7 --tz Europe/Berlin
"""

from __future__ import annotations

import argparse
import json
import statistics
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from nornwatt.core.learning.cycle_model import (
    SLOT,
    STEP_MIN,
    fit_cycles,
    recent_rows,
    short_term,
)
from nornwatt.core.learning.learned_model import LearnedModel

_STEP = timedelta(minutes=STEP_MIN)


def _rows(path: str, device: str | None) -> list[tuple[datetime, float]]:
    with open(path) as f:
        data = json.load(f)
    if isinstance(data, dict):
        series = data["measurements"]
        items = series[device] if device else next(iter(series.values()))
        pairs = [(r["t"], r["power_w"]) for r in items]
    else:
        pairs = data
    return sorted((datetime.fromisoformat(t), float(w)) for t, w in pairs if w is not None)


def _day_kwh(rows: list[tuple[datetime, float]], tz: ZoneInfo) -> dict[date, float]:
    """Energy of every local day the rows cover completely (all 5-minute steps)."""
    by_day: dict[date, list[float]] = {}
    for ts, w in rows:
        by_day.setdefault(ts.astimezone(tz).date(), []).append(w)
    out = {}
    for day, ws in by_day.items():
        start = datetime(day.year, day.month, day.day, tzinfo=tz)
        steps = int(((start + timedelta(days=1)) - start).total_seconds() // (STEP_MIN * 60))
        if len(ws) >= steps - 2:  # a missing step or two: the mean fills them
            out[day] = statistics.fmean(ws) * 24 / 1000.0
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("history")
    ap.add_argument("model")
    ap.add_argument("--device")
    ap.add_argument("--train-days", type=float, default=7)
    ap.add_argument("--tz", default="Europe/Berlin")
    ap.add_argument("--blocks", type=int, default=16, help="15-minute blocks ahead to score")
    args = ap.parse_args()

    tz = ZoneInfo(args.tz)
    rows = _rows(args.history, args.device)
    with open(args.model) as f:
        raw = json.load(f)
    daily = LearnedModel.from_dict(raw.get("model", raw))
    by_ts = dict(rows)
    day_kwh = _day_kwh(rows, tz)
    split = rows[0][0] + timedelta(days=args.train_days)
    split = split.replace(minute=0, second=0, microsecond=0)
    train = [r for r in rows if r[0] < split]
    model, why = fit_cycles(train, {d: k for d, k in day_kwh.items()
                                    if datetime(d.year, d.month, d.day, tzinfo=tz) + timedelta(days=1) <= split},
                            now=split, tz=tz)
    if model is None:
        raise SystemExit(f"no cycle model: {why}")
    summary = model.summary(statistics.fmean(day_kwh.values()))
    print(f"trained on {train[0][0]:%Y-%m-%d %H:%M} – {split:%Y-%m-%d %H:%M} UTC: "
          f"on {summary['on_kw']} kW, off {summary['off_kw']} kW, {model.n_runs} runs, "
          f"{model.n_spikes} spikes (> {summary['spike_kw']} kW, ≤ {model.spike_max_min} min), "
          f"fade {model.fade_min} min, needs {model.min_cycles} runs")
    for item in summary["lengths"]:
        print(f"  {item['kwh']:5.1f} kWh/day: run {item['run_min']} min, pause {item['pause_min']} min")

    def base_kw(day_energy: float):
        def at(ts: datetime) -> float:
            local = ts.astimezone(tz)
            return day_energy * daily.shape(local.date())[local.hour]
        return at

    errors_cur: list[list[float]] = [[] for _ in range(args.blocks)]
    errors_new: list[list[float]] = [[] for _ in range(args.blocks)]
    plans = skipped = 0
    t = split
    end = rows[-1][0] - SLOT * args.blocks
    while t <= end:
        local_day = t.astimezone(tz).date()
        energy = day_kwh.get(local_day)
        if energy is None:
            t += SLOT
            continue
        history = recent_rows([(ts, by_ts[ts]) for ts in _range(t - timedelta(hours=12), t)
                               if ts in by_ts], t)
        base = base_kw(energy)
        result = short_term(model, history, t, energy, base)
        points = dict(result[0]) if not isinstance(result, str) else {}
        if not points:
            skipped += 1
        plans += 1
        for q in range(args.blocks):
            s = t + SLOT * q
            buckets = [by_ts.get(s + _STEP * i) for i in range(3)]
            if any(b is None for b in buckets):
                continue
            actual = sum(buckets) * STEP_MIN / 60 / 1000  # type: ignore[arg-type]
            # The day's energy of the block's own day (a block after midnight).
            block_energy = day_kwh.get(s.astimezone(tz).date(), energy)
            cur = base_kw(block_energy)(s) * 0.25
            new = points.get(s, cur / 0.25) * 0.25 if points else cur
            errors_cur[q].append(abs(cur - actual))
            errors_new[q].append(abs(new - actual))
        t += SLOT

    print(f"\n{plans} plans ({skipped} without a short-term correction); MAE of energy per 15-min block (kWh)")
    print("  ahead      current   with cycle   change")
    for q in range(args.blocks):
        if not errors_cur[q]:
            continue
        cur, new = statistics.fmean(errors_cur[q]), statistics.fmean(errors_new[q])
        print(f"  {q * 15:3d}–{q * 15 + 15:3d} min   {cur:.3f}     {new:.3f}      {100 * (new - cur) / cur:+5.0f} %")


def _range(start: datetime, end: datetime):
    ts = start
    while ts < end:
        yield ts
        ts += _STEP


if __name__ == "__main__":
    main()
