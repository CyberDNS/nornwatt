"""Open-Meteo for a bidding zone: wind, irradiance and temperature at its points.

Two endpoints of https://open-meteo.com (free for non-commercial use, no key),
each asked for all points at once:

* ``api.open-meteo.com/v1/forecast`` — the current forecast;
* ``previous-runs-api.open-meteo.com/v1/forecast`` — what the forecast said
  *n* days before (``<variable>_previous_day<n>``), so the model is trained
  on forecasts as old as the ones it will get.

Open-Meteo limits the requests per minute, counted by their size: the two
years of past forecasts are some 25 large requests.  They are therefore
spaced out (``pause_s``), and a request that is refused for the limit waits a
minute and is made again.

Both return the model's features per hour (UTC): the share of rated power at
each wind point, the irradiance at each solar point and the mean temperature
of the temperature points.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, date, datetime
from typing import Any

import httpx
import numpy as np

from ...core.learning.price_model import wind_power_share
from ...core.online_services import OPEN_METEO, ServiceClient
from .zones import ZoneSpec

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
PREVIOUS_RUNS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"

_LIMIT_RETRIES = 3
_LIMIT_WAIT_S = 65.0

_VARS = ("wind_speed_100m", "shortwave_radiation", "temperature_2m")


class ZoneWeatherError(RuntimeError):
    """The Open-Meteo request failed or returned an error."""


def _column(hourly: dict[str, Any], name: str, n: int) -> np.ndarray:
    values = hourly.get(name) or [None] * n
    return np.array([np.nan if v is None else float(v) for v in values], dtype=float)


def features(spec: ZoneSpec, bodies: list[dict[str, Any]], suffix: str = "") -> np.ndarray:
    """``[hours, n_wind + n_solar + 1]`` from one answer per point."""
    n = len(bodies[0]["hourly"]["time"])
    wind = [wind_power_share(_column(bodies[i]["hourly"], _VARS[0] + suffix, n))
            for i in spec.wind_points]
    solar = [_column(bodies[i]["hourly"], _VARS[1] + suffix, n) for i in spec.solar_points]
    temp = np.column_stack([_column(bodies[i]["hourly"], _VARS[2] + suffix, n)
                            for i in spec.temp_points]).mean(axis=1)
    return np.column_stack([*wind, *solar, temp])


class ZoneWeather:
    """Fetches the weather features of one bidding zone."""

    def __init__(
        self, spec: ZoneSpec, *, forecast_url: str | None = None,
        previous_runs_url: str | None = None, http: httpx.AsyncClient | None = None,
        pause_s: float = 6.0, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._pause_s = pause_s
        self._sleep = sleep
        self._spec = spec
        self._forecast_url = forecast_url or FORECAST_URL
        self._previous_runs_url = previous_runs_url or PREVIOUS_RUNS_URL
        self._http = http or ServiceClient(OPEN_METEO, timeout=120.0)

    async def forecast(self, days: int, past_days: int) -> tuple[datetime, np.ndarray]:
        """The current forecast: ``(first hour, features per hour)``."""
        bodies = await self._get(self._forecast_url, {
            "hourly": ",".join(_VARS), "forecast_days": days, "past_days": past_days})
        return _first_hour(bodies), features(self._spec, bodies)

    async def previous_runs(
        self, start: date, end: date, leads: Iterable[int],
    ) -> tuple[datetime, dict[int, np.ndarray]]:
        """For the UTC days *start* … *end*: per lead, what the forecast said that many days before."""
        leads = list(leads)
        hourly = [f"{v}_previous_day{n}" for v in _VARS for n in leads]
        bodies = await self._get(self._previous_runs_url, {
            "hourly": ",".join(hourly), "start_date": start.isoformat(),
            "end_date": end.isoformat()})
        if self._pause_s > 0:
            await self._sleep(self._pause_s)       # stay below the limit per minute
        return _first_hour(bodies), {
            n: features(self._spec, bodies, f"_previous_day{n}") for n in leads}

    async def _get(self, url: str, extra: dict[str, Any]) -> list[dict[str, Any]]:
        points = self._spec.points
        params = {
            "latitude": ",".join(str(p.latitude) for p in points),
            "longitude": ",".join(str(p.longitude) for p in points),
            "timezone": "UTC", "wind_speed_unit": "ms", **extra,
        }
        for attempt in range(_LIMIT_RETRIES + 1):
            try:
                resp = await self._http.get(url, params=params)
            except httpx.HTTPError as exc:
                raise ZoneWeatherError(f"request failed: {exc}") from exc
            if resp.status_code != 429 or attempt == _LIMIT_RETRIES:
                break
            await self._sleep(_LIMIT_WAIT_S)        # "try again in one minute"
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code != 200 or (isinstance(body, dict) and body.get("error")):
            reason = body.get("reason") if isinstance(body, dict) else None
            raise ZoneWeatherError(f"HTTP {resp.status_code}: {reason or resp.text[:200]}")
        bodies = body if isinstance(body, list) else [body]
        if len(bodies) != len(points) or not bodies[0].get("hourly", {}).get("time"):
            raise ZoneWeatherError("answer does not cover every point")
        return bodies

    async def aclose(self) -> None:
        await self._http.aclose()


def _first_hour(bodies: list[dict[str, Any]]) -> datetime:
    return datetime.fromisoformat(bodies[0]["hourly"]["time"][0]).replace(tzinfo=UTC)
