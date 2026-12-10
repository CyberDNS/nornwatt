"""Compare the computed solar market value with the published one, per month.

Downloads the day-ahead prices and the solar generation of a bidding zone
from ENTSO-E (into a temporary directory), computes each past month's
Σ(spot × solar) / Σ solar exactly as the ``solar_market_value`` feed-in
tariff does, and prints it next to the published value with the error.

The published values are read from a CSV (``month,ct_per_kwh``, e.g.
``scripts/solar_market_value_de.csv``, typed in from the public monthly
table of the German transmission system operators).

    ENTSOE_TOKEN=… uv run python scripts/check_solar_market_value.py --months 12
    uv run python scripts/check_solar_market_value.py --secrets path/to/secrets.yaml \\
        --key entso_token --months 12

The token is read from ``$ENTSOE_TOKEN`` or a YAML file; it is never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import yaml

from nornwatt.plugins.entsoe.api import zone_eic
from nornwatt.plugins.entsoe.history import STEP, ZoneMarketHistory
from nornwatt.plugins.entsoe.solar_value import solar_weighted_price

HERE = Path(__file__).resolve().parent


def _token(args: argparse.Namespace) -> str:
    token = os.environ.get("ENTSOE_TOKEN", "").strip()
    if not token and args.secrets:
        data = yaml.safe_load(Path(args.secrets).read_text()) or {}
        token = str(data.get(args.key) or "").strip()
    if not token:
        sys.exit("No ENTSO-E token: set ENTSOE_TOKEN or pass --secrets/--key")
    return token


def _published(path: Path) -> dict[str, float]:
    """``YYYY-MM`` → published value in EUR/kWh."""
    with path.open() as fh:
        rows = [r for r in csv.reader(fh) if r and not r[0].startswith("#")]
    return {month.strip(): float(value) / 100.0 for month, value in rows[1:]}


def _months(today: date, n: int) -> list[date]:
    first = today.replace(day=1)
    out = []
    for _ in range(n):
        first = (first - timedelta(days=1)).replace(day=1)
        out.append(first)
    return sorted(out)


def _month_bounds(first: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    nxt = (first + timedelta(days=32)).replace(day=1)
    return (datetime(first.year, first.month, 1, tzinfo=tz).astimezone(UTC),
            datetime(nxt.year, nxt.month, 1, tzinfo=tz).astimezone(UTC))


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--zone", default="DE-LU")
    ap.add_argument("--tz", default="Europe/Berlin")
    ap.add_argument("--months", type=int, default=12)
    ap.add_argument("--published", type=Path, default=HERE / "solar_market_value_de.csv")
    ap.add_argument("--secrets", help="YAML file with the token")
    ap.add_argument("--key", default="entsoe_token", help="its key in --secrets")
    ap.add_argument("--data-dir", type=Path,
                    help="keep the downloaded history here, so a run after an error "
                         "goes on from what is there (default: a temporary directory)")
    args = ap.parse_args()

    eic = zone_eic(args.zone)
    if eic is None:
        sys.exit(f"unknown zone {args.zone}")
    tz = ZoneInfo(args.tz)
    published = _published(args.published)
    now = datetime.now(UTC)
    months = _months(now.astimezone(tz).date(), args.months)
    past_days = (now - _month_bounds(months[0], tz)[0]).days + 2

    with tempfile.TemporaryDirectory() as tmp:
        data_dir = args.data_dir or Path(tmp)
        hist = ZoneMarketHistory(_token(args), eic, args.zone, data_dir=data_dir)
        hist.require("check", past_days, 0, ("price", "solar", "solar_actual"))
        print(f"Downloading {past_days} days of {args.zone} from ENTSO-E …", file=sys.stderr)
        fetch = hist._fetch

        async def _fetch_logged(group: str, start: datetime, end: datetime) -> None:
            t0 = time.monotonic()
            await fetch(group, start, end)
            print(f"  {group:12} {start:%Y-%m-%d} … {end:%Y-%m-%d}  {time.monotonic() - t0:5.1f} s",
                  file=sys.stderr, flush=True)

        hist._fetch = _fetch_logged  # type: ignore[method-assign]
        try:
            await hist.update(now)
        finally:
            await hist.close()

        print(f"{'month':8} {'computed':>9} {'published':>9} {'error':>8} {'rel.':>7} "
              f"{'measured':>9}   (ct/kWh)")
        errors: list[float] = []
        for first in months:
            start, end = _month_bounds(first, tz)
            times = [start + i * STEP for i in range(round((end - start) / STEP))]
            price = hist.window("price", start, end)
            actual = hist.window("solar_actual", start, end)
            solar = np.where(np.isnan(actual), hist.window("solar", start, end), actual)
            measured = float(np.mean(~np.isnan(actual)))
            value = solar_weighted_price(
                {t: float(v) / 1000.0 for t, v in zip(times, price, strict=True)
                 if not np.isnan(v)},
                {t: float(v) for t, v in zip(times, solar, strict=True) if not np.isnan(v)})
            key = first.strftime("%Y-%m")
            pub = published.get(key)
            if value is None:
                print(f"{key:8} {'-':>9}")
                continue
            if pub is None:
                print(f"{key:8} {value * 100:9.3f} {'-':>9}")
                continue
            err = value - pub
            errors.append(err)
            print(f"{key:8} {value * 100:9.3f} {pub * 100:9.3f} {err * 100:+8.3f} "
                  f"{err / pub * 100:+6.1f}% {measured * 100:8.0f}%")
        if errors:
            arr = np.array(errors) * 100
            print(f"\n{len(arr)} months: mean error {arr.mean():+.3f} ct/kWh, "
                  f"mean absolute {np.abs(arr).mean():.3f}, max absolute {np.abs(arr).max():.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
