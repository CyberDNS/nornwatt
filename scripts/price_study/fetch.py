"""Fetch the history for the price-forecast study (#205) into a local cache.

* ENTSO-E (token ``entso_token`` from the secrets file next to the config):
  day-ahead prices (A44), day-ahead total load forecast (A65/A01), day-ahead
  wind and solar forecast (A69/A01), per bidding zone.
* Open-Meteo previous-runs API (no key): temperature, wind speed at 100 m and
  global irradiance at a handful of points, **as forecast 1 … 7 days before**,
  so a backtest sees the weather forecast it would have had.

Usage::

    uv run --with pyyaml python scripts/price_study/fetch.py --start 2025-01-01

Everything is written as parquet/csv below ``--cache`` (default
``~/.cache/nornwatt/price-study``); months already there are not fetched again.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pandas as pd
import yaml

from nornwatt.plugins.entsoe.api import API_URL, ZONES, parse_a44

DEFAULT_CACHE = Path("~/.cache/nornwatt/price-study").expanduser()
DEFAULT_SECRETS = Path(
    os.environ.get("NORNWATT_CONFIG", "~/.devsecrets/nornwatt/config.yaml")
).expanduser().with_name("secrets.yaml")

#: Points for the weather forecast: (name, lat, lon, used for).  Wind points
#: follow the installed wind power (north, coast, offshore), solar points the
#: installed PV (south), temperature points the population.
POINTS: list[tuple[str, float, float, str]] = [
    ("north_sea_offshore", 54.3, 6.5, "wind"),
    ("baltic_offshore", 54.8, 13.8, "wind"),
    ("schleswig_holstein", 54.4, 9.2, "wind"),
    ("lower_saxony_nw", 53.3, 7.8, "wind"),
    ("lower_saxony_e", 52.7, 10.0, "wind,solar"),
    ("mecklenburg", 53.8, 12.2, "wind"),
    ("brandenburg", 52.4, 13.5, "wind,solar,temp"),
    ("saxony_anhalt", 51.9, 11.6, "wind,solar"),
    ("nrw", 51.4, 7.4, "wind,solar,temp"),
    ("hesse", 50.2, 8.7, "solar,temp"),
    ("franconia", 49.5, 10.9, "solar,temp"),
    ("bavaria", 48.5, 12.0, "solar,temp"),
    ("baden_wuerttemberg", 48.6, 9.2, "solar,temp"),
    ("hamburg", 53.55, 10.0, "temp"),
]
WEATHER_VARS = ["temperature_2m", "wind_speed_100m", "shortwave_radiation"]
WEATHER_LEADS = range(1, 8)          # previous_day1 … previous_day7


def _months(start: date, end: date) -> list[tuple[date, date]]:
    out, cur = [], start.replace(day=1)
    while cur < end:
        nxt = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
        out.append((max(cur, start), min(nxt, end)))
        cur = nxt
    return out


# ---------------------------------------------------------------------------
# ENTSO-E


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_quantities(xml: bytes) -> pd.DataFrame:
    """A ``GL_MarketDocument`` (load, generation) as rows (timestamp, psr, mw)."""
    root = ET.fromstring(xml)
    if _local(root.tag) == "Acknowledgement_MarketDocument":
        return pd.DataFrame(columns=["timestamp", "psr", "mw"])
    rows: list[tuple[datetime, str, float]] = []
    for ts in root:
        if _local(ts.tag) != "TimeSeries":
            continue
        psr = ""
        for el in ts.iter():
            if _local(el.tag) == "psrType" and el.text:
                psr = el.text.strip()
        for period in ts:
            if _local(period.tag) != "Period":
                continue
            start, step = None, None
            for el in period:
                name = _local(el.tag)
                if name == "timeInterval":
                    start = datetime.fromisoformat(
                        next(c.text for c in el if _local(c.tag) == "start")
                    ).astimezone(UTC)
                elif name == "resolution":
                    step = pd.Timedelta(el.text).to_pytimedelta()
            if start is None or step is None:
                continue
            for point in period:
                if _local(point.tag) != "Point":
                    continue
                vals = {_local(c.tag): c.text for c in point}
                rows.append((start + (int(vals["position"]) - 1) * step, psr,
                             float(vals["quantity"])))
    return pd.DataFrame(rows, columns=["timestamp", "psr", "mw"])


def fetch_entsoe(token: str, zone: str, start: date, end: date, cache: Path) -> None:
    eic = ZONES[zone][0]
    docs = {
        "price": {"documentType": "A44", "in_Domain": eic, "out_Domain": eic},
        "load_fc": {"documentType": "A65", "processType": "A01", "outBiddingZone_Domain": eic},
        "windsolar_fc": {"documentType": "A69", "processType": "A01", "in_Domain": eic},
    }
    today = datetime.now(UTC).date()
    with httpx.Client(timeout=120.0) as http:
        for name, params in docs.items():
            for a, b in _months(start, end):
                path = cache / f"entsoe_{zone}_{name}_{a:%Y%m}.parquet"
                if path.exists() and b <= today.replace(day=1):
                    continue                      # a finished month
                query = {"securityToken": token, **params,
                         "periodStart": f"{a:%Y%m%d}0000", "periodEnd": f"{b:%Y%m%d}0000"}
                for attempt in range(4):
                    try:
                        resp = http.get(API_URL, params=query)
                        if resp.status_code == 200 or "Acknowledgement" in resp.text:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(5 * (attempt + 1))
                else:
                    sys.exit(f"ENTSO-E {name} {a}: no answer")
                if name == "price":
                    points = {p.timestamp: p.price_eur_per_kwh for p in parse_a44(resp.content)}
                    # A day that only has a further price series (no sequence 1,
                    # e.g. DE-LU 2026-11-21) is dropped by the parser when other
                    # days of the answer have sequence 1: ask for it alone.
                    day = datetime(a.year, a.month, a.day, tzinfo=UTC) - timedelta(hours=1)
                    while day.date() < min(b, today):
                        if not any(day <= t < day + timedelta(days=1) for t in points):
                            alone = http.get(API_URL, params={
                                **query, "periodStart": f"{day:%Y%m%d%H%M}",
                                "periodEnd": f"{day + timedelta(days=1):%Y%m%d%H%M}"})
                            extra = [p for p in parse_a44(alone.content)
                                     if day <= p.timestamp < day + timedelta(days=1)]
                            print(f"price {day:%Y-%m-%d}: no sequence 1, "
                                  f"{len(extra)} points from the next series", flush=True)
                            points.update({p.timestamp: p.price_eur_per_kwh for p in extra})
                        day += timedelta(days=1)
                    df = pd.DataFrame(
                        [(t, "", v * 1000.0) for t, v in sorted(points.items())],
                        columns=["timestamp", "psr", "eur_mwh"],
                    )
                else:
                    df = parse_quantities(resp.content)
                df.to_parquet(path)
                print(f"{name} {a:%Y-%m}: {len(df)} rows", flush=True)


# ---------------------------------------------------------------------------
# Open-Meteo


def fetch_weather(start: date, end: date, cache: Path) -> None:
    hourly = list(WEATHER_VARS) + [
        f"{v}_previous_day{n}" for v in WEATHER_VARS for n in WEATHER_LEADS
    ]
    with httpx.Client(timeout=120.0) as http:
        for name, lat, lon, _ in POINTS:
            for a, b in _months(start, end):
                path = cache / f"weather_{name}_{a:%Y%m}.parquet"
                if path.exists() and b <= datetime.now(UTC).date().replace(day=1):
                    continue
                query = {
                    "latitude": lat, "longitude": lon, "hourly": ",".join(hourly),
                    "start_date": a.isoformat(), "end_date": (b - timedelta(days=1)).isoformat(),
                    "timezone": "UTC", "wind_speed_unit": "ms",
                }
                for attempt in range(6):
                    resp = http.get("https://previous-runs-api.open-meteo.com/v1/forecast",
                                    params=query)
                    if resp.status_code == 200:
                        break
                    time.sleep(15 * (attempt + 1))    # 429: per-minute limit
                else:
                    sys.exit(f"Open-Meteo {name} {a}: HTTP {resp.status_code} {resp.text[:200]}")
                df = pd.DataFrame(resp.json()["hourly"])
                df["time"] = pd.to_datetime(df["time"], utc=True)
                df.set_index("time").to_parquet(path)
                print(f"weather {name} {a:%Y-%m}: {len(df)} rows", flush=True)
                time.sleep(1.0)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--zone", default="DE-LU")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2025, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat,
                    default=datetime.now(UTC).date() + timedelta(days=1))
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    ap.add_argument("--secrets", type=Path, default=DEFAULT_SECRETS)
    ap.add_argument("--only", choices=["entsoe", "weather"])
    args = ap.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    if args.only != "weather":
        token = yaml.safe_load(args.secrets.read_text())["entso_token"]
        fetch_entsoe(token, args.zone, args.start, args.end, args.cache)
    if args.only != "entsoe":
        fetch_weather(args.start, args.end, args.cache)


if __name__ == "__main__":
    main()
