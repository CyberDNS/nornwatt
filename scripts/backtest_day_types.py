"""Backtest the household's day classes in the learned consumption forecasts.

Reads the hourly history of devices as Nornwatt's API returns it
(``/api/history?device_ids=a,b&resolution=1h&start=…``, saved to a file), or
the training days of learned forecasts (``/api/learned?device_id=…``, saved
to files: the daily energy and temperature of the whole history the model
learns from, without the hours, so the shape is flat),
labels each day with the household's day class (``core/ev/day_types``) and
walks forward day by day: the model is refitted weekly on everything before
the day, once without and once with day classes, and predicts the day's
energy one day ahead (with the carry-forward of the day before).

Prints per device the daily-energy error (MAE, kWh/day) with and without day
classes, split by day class, and which classes the last fit uses.  Only
aggregate figures, no dates.

Day labels come from public holidays (``--country`` / ``--region``, one person
working Monday to Friday) and optionally from a file of one ``date,type``
per line, type one of the day types (``home_office``, ``day_off``,
``public_holiday``, ``away``, ``journey``); ``away`` and ``journey`` are taken
for the whole household.

Usage:
    python scripts/backtest_day_types.py history.json --country DE --region BY
    python scripts/backtest_day_types.py history.json --labels days.csv --temps temps.json
    python scripts/backtest_day_types.py --learned appliance_a.json appliance_b.json --country DE --region BY
"""

from __future__ import annotations

import argparse
import json
import statistics
from datetime import date, datetime
from pathlib import Path

from nornwatt.core.ev.day_types import (
    AWAY,
    DAY_TYPES,
    HOUSEHOLD,
    JOURNEY,
    DayTypeResolver,
    Person,
    person_owner,
)
from nornwatt.core.learning import learned_model
from nornwatt.core.learning.learned_model import (
    REGULAR,
    DaySample,
    LearnedModel,
    aggregate_days,
    fit,
)


def _hourly(rows: list[dict]) -> dict[datetime, float]:
    return {datetime.fromisoformat(r["t"]): float(r["power_w"]) for r in rows if r.get("power_w") is not None}


def _learned_days(item: dict) -> list[DaySample]:
    """The days a learned forecast trains on (not the excluded ones), with a
    flat hourly shape."""
    out = []
    for row in item.get("days") or []:
        if row.get("status") == "excluded" or row.get("kwh") is None:
            continue
        kwh = float(row["kwh"])
        out.append(DaySample(day=date.fromisoformat(row["date"]), kwh=kwh, temp=row.get("temp"),
                             hourly_w=(kwh * 1000.0 / 24.0,) * 24))
    return sorted(out, key=lambda d: d.day)


def _resolver(args: argparse.Namespace) -> DayTypeResolver:
    person = Person("p", country=args.country, region=args.region)
    entries: dict[str, dict[date, str]] = {person_owner("p"): {}, HOUSEHOLD: {}}
    if args.labels:
        for line in Path(args.labels).read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            raw_day, _, raw_type = line.partition(",")
            kind = raw_type.strip()
            if kind not in DAY_TYPES:
                raise SystemExit(f"unknown day type {kind!r} in {args.labels}")
            owner = HOUSEHOLD if kind in (AWAY, JOURNEY) else person_owner("p")
            entries[owner][date.fromisoformat(raw_day.strip())] = kind
    return DayTypeResolver([person], entries)


def _walk(days: list[DaySample], labels: dict[date, str], warmup: int, refit_days: int
          ) -> tuple[dict[str, dict[str, list[float]]], LearnedModel | None]:
    """Errors per variant (``without`` / ``with``) and day class."""
    errors: dict[str, dict[str, list[float]]] = {"without": {}, "with": {}}
    models: dict[str, LearnedModel | None] = {"without": None, "with": None}
    for i in range(warmup, len(days)):
        d = days[i]
        if (i - warmup) % refit_days == 0:
            train = days[:i]
            models["without"] = fit(train)
            models["with"] = fit(train, day_classes={x.day: labels[x.day] for x in train})
        prev = days[i - 1]
        if (d.day - prev.day).days != 1:
            continue
        for variant, model in models.items():
            if model is None:
                continue
            cls = labels[d.day] if variant == "with" else None
            model.observe(prev.day, prev.kwh, prev.temp, labels[prev.day] if variant == "with" else None)
            err = abs(model.daily_kwh(d.day, d.temp, cls) - d.kwh)
            errors[variant].setdefault(labels[d.day], []).append(err)
    return errors, models["with"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("history", nargs="?", help="JSON of /api/history (hourly)")
    parser.add_argument("--learned", nargs="+", default=[],
                        help="JSON files of /api/learned?device_id=… (daily training days)")
    parser.add_argument("--labels", help="file of 'date,day type' lines")
    parser.add_argument("--country", help="country of the public holidays (ISO code)")
    parser.add_argument("--region", help="region of the public holidays")
    parser.add_argument("--temps", help="JSON {hour start ISO: outdoor °C}, for temperature mode")
    parser.add_argument("--devices", help="comma-separated device ids (default: all in the file)")
    parser.add_argument("--warmup", type=int, default=60, help="days before the first forecast")
    parser.add_argument("--refit", type=int, default=7, help="refit every this many days")
    parser.add_argument("--min-days", type=int, help="try another minimum of days per class")
    parser.add_argument("--min-gain-share", type=float, help="try another minimum gain (share)")
    parser.add_argument("--min-gain-kwh", type=float, help="try another minimum gain (kWh/day)")
    args = parser.parse_args()
    for flag, name in (("min_days", "MIN_CLASS_DAYS"), ("min_gain_share", "MIN_GAIN_SHARE"),
                       ("min_gain_kwh", "MIN_GAIN_KWH")):
        if getattr(args, flag) is not None:
            setattr(learned_model, name, getattr(args, flag))

    if not args.history and not args.learned:
        parser.error("give a history file or --learned files")
    by_device: dict[str, list[DaySample]] = {}
    if args.history:
        data = json.loads(Path(args.history).read_text())
        if isinstance(data, dict):
            data = data.get("measurements", data.get("devices", data))
        temps_arg = None
        if args.temps:
            temps_arg = {datetime.fromisoformat(k): float(v)
                         for k, v in json.loads(Path(args.temps).read_text()).items()}
        for device, rows in data.items():
            if isinstance(rows, list):
                by_device[device] = aggregate_days(_hourly(rows), temps_arg)
    for path in args.learned:
        for item in json.loads(Path(path).read_text()):
            by_device[item["id"].removesuffix("_forecast")] = _learned_days(item)
    resolver = _resolver(args)
    wanted = args.devices.split(",") if args.devices else list(by_device)

    for device in wanted:
        days = by_device.get(device, [])
        if len(days) <= args.warmup:
            print(f"{device}: only {len(days)} days, skipped")
            continue
        labels = {d.day: resolver.household_class(d.day) for d in days}
        errors, last = _walk(days, labels, args.warmup, args.refit)
        print(f"\n{device}: {len(days)} days, mode {last.mode if last else '-'}")
        print(f"  {'class':<10}{'days':>6}{'MAE without':>14}{'MAE with':>12}")
        for cls in sorted(set(errors["without"]) | set(errors["with"]), key=lambda c: c != REGULAR):
            a, b = errors["without"].get(cls, []), errors["with"].get(cls, [])
            print(f"  {cls:<10}{len(a):>6}{statistics.fmean(a):>14.3f}{statistics.fmean(b):>12.3f}")
        if last is not None and last.day_classes:
            for cls, entry in last.day_classes["classes"].items():
                state = "used" if entry["used"] else entry["reason"]
                offset = last.class_offset_kwh.get(cls)
                extra = f", {offset:+.2f} kWh/day" if offset is not None else ""
                print(f"  last fit: {cls} {state} ({entry['days']} days{extra}; held-out MAE "
                      f"{entry['mae_without']} -> {entry['mae_with']})")


if __name__ == "__main__":
    main()
