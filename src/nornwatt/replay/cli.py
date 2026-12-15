"""``nornwatt replay``: make past plans again with this code or another config.

    nornwatt replay plans    SOURCE --from 2026-11-28 --to 2026-11-30 [--config alt.yaml]
    nornwatt replay simulate SOURCE --from 2026-11-28 --to 2026-11-30 [--config alt.yaml]

SOURCE is a copy of Nornwatt's database (the add-on's ``/data/nornwatt.db``;
opened read-only) or a support bundle (``-i`` with the identity file for an
encrypted one).  Times are local unless they carry a zone; a date alone is
local midnight.  ``--config``: an alternative config.yaml whose optimizer
settings and battery / threshold-device limits replace the recorded ones
(devices matched by id).  ``--gap-abs``: the solver's absolute gap floor (€)
to try.  ``--summary``: p50 / p95 of the solve time and the time-limit hits
by horizon length, instead of the table per plan.  ``--json FILE`` writes the
full result.

To compare code, run the same command from another checkout (git worktree).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from .run import (
    Overrides,
    PlanComparison,
    load_overrides,
    replay_plans,
    simulate,
)
from .source import open_source


def _when(text: str) -> datetime:
    try:
        d = date.fromisoformat(text)
        return datetime.combine(d, time()).astimezone()
    except ValueError:
        t = datetime.fromisoformat(text)
        return t if t.tzinfo else t.astimezone()


def _fmt(v: float | None, digits: int = 2) -> str:
    return "–" if v is None else f"{v:+.{digits}f}" if digits else str(v)


def _solve_cols(r: PlanComparison) -> str:
    """Binaries, gap (%) and a time-limit mark of the replayed plan."""
    s = r.solve or {}
    gap = s.get("gap")
    return (f"{s.get('binaries', 0):>5} {'–' if gap is None else f'{gap * 100:.3f}':>6} "
            f"{'limit' if s.get('hit_time_limit') else '':>5}")


def _pct(values: list[float], q: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, max(0, math.ceil(q * len(values)) - 1))]


def _summary(results: list[PlanComparison]) -> str:
    """Solve times and time-limit hits by horizon length, and the net Δ."""
    def steps(r: PlanComparison) -> int:
        s = r.solve or {}
        return int(s.get("steps") or 0)

    ok = [r for r in results if r.solve_s is not None]
    lines = [(f"{'steps':<9} {'plans':>5} {'p50 s':>7} {'p95 s':>7} {'max s':>7} {'limit hits':>10} "
              f"{'binaries':>8}")]
    groups: dict[str, list[PlanComparison]] = {}
    for r in ok:
        n = steps(r)
        lo = n // 32 * 32
        groups.setdefault(f"{lo}–{lo + 31}" if n else "?", []).append(r)
    for name, rs in [*sorted(groups.items(), key=lambda kv: steps(kv[1][0])), ("all", ok)]:
        if not rs:
            continue
        solves = [r.solve_s or 0.0 for r in rs]
        hits = sum(1 for r in rs if (r.solve or {}).get("hit_time_limit"))
        bins = [(r.solve or {}).get("binaries", 0) for r in rs]
        lines.append(f"{name:<9} {len(rs):>5} {_pct(solves, 0.5):>7.2f} {_pct(solves, 0.95):>7.2f} "
                     f"{max(solves):>7.2f} {hits:>10} {sum(bins) / len(bins):>8.0f}")
    deltas = [r.cost_delta for r in results if r.cost_delta is not None]
    errors = sum(1 for r in results if r.error)
    lines.append("")
    lines.append(f"{len(results)} plans, {errors} failed. Net Δ (now − then): "
                 + (f"Σ {sum(deltas):+.3f} €, mean {sum(deltas) / len(deltas):+.4f}, "
                    f"min {min(deltas):+.3f}, max {max(deltas):+.3f}" if deltas else "–"))
    return "\n".join(lines)


def _plans_table(results: list[PlanComparison]) -> str:
    lines = [(f"{'plan made':<17} {'cost then €':>11} {'cost now €':>11} "
              f"{'end kWh then→now':>17} {'net Δ €':>8} {'solve s':>8} {'bin':>5} {'gap %':>6} "
              f"{'':>5}  largest change (first 4 h)")]
    for r in results:
        when = r.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
        if r.replayed is None:
            lines.append(f"{when:<17} {'':>11} {'':>11} {'':>8} {'':>17} {'':>8}  ERROR {r.error}")
            continue
        biggest = max(r.devices.items(), key=lambda kv: kv[1]["max_diff_kw"], default=None)
        change = (f"{biggest[0]} {biggest[1]['max_diff_kw']:.2f} kW"
                  if biggest and biggest[1]["max_diff_kw"] >= 0.05 else "—")
        rec, rep = r.recorded, r.replayed
        lines.append(
            f"{when:<17} {_fmt(rec['grid_cost']):>11} {_fmt(rep['grid_cost']):>11} "
            f"{rec['end_stored_kwh']:>7}→{rep['end_stored_kwh']:<9} {_fmt(r.cost_delta, 3):>8} "
            f"{r.solve_s:>8.2f} {_solve_cols(r)}  {'≈ ' if r.same else ''}{change}"
        )
    deltas = [r.cost_delta for r in results if r.cost_delta is not None]
    solves = [r.solve_s for r in results if r.solve_s is not None]
    errors = sum(1 for r in results if r.error)
    same = sum(1 for r in results if r.same)
    lines.append("")
    lines.append("net Δ: grid cost minus the value of the energy left in the batteries at the "
                 "end (at their cost basis), now − then.")
    lines.append(f"≈: as good as the plan made then within the solver's tolerance ({same} of "
                 f"{len(results)}); the devices may still differ, between equally good plans.")
    lines.append(
        f"{len(results)} plans, {errors} failed. Net Δ: "
        f"mean {sum(deltas) / len(deltas):+.3f} €, min {min(deltas):+.3f}, max {max(deltas):+.3f}; "
        f"solve mean {sum(solves) / len(solves):.2f} s, max {max(solves):.2f} s, "
        f"{sum(1 for r in results if (r.solve or {}).get('hit_time_limit'))} at the time limit"
        if deltas and solves else f"{len(results)} plans, {errors} failed."
    )
    return "\n".join(lines)


def _sim_table(result: Any) -> str:
    r, s = result.real, result.simulated

    def row(name: str, a: float, b: float, unit: str, digits: int = 2) -> str:
        return f"{name:<28} {a:>10.{digits}f} {b:>10.{digits}f} {b - a:>+10.{digits}f} {unit}"

    lines = [
        (f"Window {result.start.astimezone():%Y-%m-%d %H:%M} – {result.end.astimezone():%Y-%m-%d %H:%M}"
        f"  ({result.buckets} × 5 min, {result.plans} plans made again, grid meter {result.grid_meter_id})"),
        f"{'':<28} {'real':>10} {'simulated':>10} {'Δ':>10}",
        row("Grid import", r.import_kwh, s.import_kwh, "kWh"),
        row("Grid export", r.export_kwh, s.export_kwh, "kWh"),
        row("Grid cost", r.grid_cost, s.grid_cost, "€", 3),
    ]
    for b in result.batteries:
        lines.append(row(f"Stored at the end: {b}", r.stored_end_kwh.get(b, 0.0),
                         s.stored_end_kwh.get(b, 0.0), "kWh"))
    lines += [
        row("Saving (savings accounting)", r.savings["saving"], s.savings["saving"], "€", 3),
        "",
        f"Saving with this code/config − real: {result.saving_delta:+.3f} €",
    ]
    if result.skipped:
        lines.append(f"{len(result.skipped)} plans could not be made (the previous one stayed):")
        lines += [f"  {x}" for x in result.skipped[:10]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nornwatt replay", description=__doc__.split("\n\n")[0])
    parser.add_argument("mode", choices=("plans", "simulate"))
    parser.add_argument("source", help="database copy (.db) or support bundle (.zip)")
    parser.add_argument("--from", dest="start", required=True)
    parser.add_argument("--to", dest="end", required=True)
    parser.add_argument("--config", help="alternative config.yaml")
    parser.add_argument("--outlook-hours", type=float,
                        help="plan with at most this much of the recorded outlook after the "
                             "horizon (0 = without it)")
    parser.add_argument("--estimated-price-caution", type=float,
                        help="count a battery's grid trade at this share (0 … 1) of the "
                             "estimated prices' range instead of the recorded setting")
    parser.add_argument("--precision", type=float,
                        help="plan with this precision setting instead of the recorded one")
    parser.add_argument("--gap-abs", type=float,
                        help="the solver's absolute gap floor (€) to plan with")
    parser.add_argument("--summary", action="store_true",
                        help="solve times by horizon length instead of the table per plan")
    parser.add_argument("-i", "--identity", help="identity file for an encrypted bundle")
    parser.add_argument("--json", help="write the full result to this file")
    parser.add_argument("-q", "--quiet", action="store_true", help="no progress")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    start, end = _when(args.start), _when(args.end)
    source = open_source(args.source, args.identity)
    overrides = load_overrides(args.config) if args.config else Overrides()
    if args.outlook_hours is not None:
        overrides.outlook = timedelta(hours=args.outlook_hours)
    if args.estimated_price_caution is not None:
        overrides.estimated_price_caution = args.estimated_price_caution
    if args.gap_abs is not None:
        overrides.gap_abs_eur = args.gap_abs
    if args.precision is not None:
        overrides.precision = args.precision

    def tick(*_: Any) -> None:
        if not args.quiet:
            print(".", end="", file=sys.stderr, flush=True)

    if args.mode == "plans":
        results = asyncio.run(replay_plans(source, start, end, overrides, progress=tick))
        if not args.quiet:
            print(file=sys.stderr)
        if not results:
            print("No plan with recorded inputs in the window (plans are recorded since #68).")
            return 1
        print(_summary(results) if args.summary else _plans_table(results))
        payload: Any = {"mode": "plans", "source": source.name, "config": overrides.source,
                        "plans": [r.to_dict() for r in results]}
    else:
        result = asyncio.run(simulate(source, start, end, overrides, progress=tick))
        if not args.quiet:
            print(file=sys.stderr)
        print(_sim_table(result))
        payload = {"mode": "simulate", "source": source.name, "config": overrides.source,
                   **result.to_dict()}
    if args.json:
        Path(args.json).write_text(json.dumps(payload, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
