"""Forecasts and tariff schedules as the planner gets them.

Pure functions: the horizon a plan can cover, forecasts and price schedules
extended beyond what is known (daily repeat, spot forecast), and the energy a
battery refill needs.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from itertools import pairwise
from typing import Any

from ..core.config_schema import SECTION_SCHEMAS
from ..core.device_model import DeviceSpec
from ..core.forecast import ForecastProvider, sum_forecasts
from ..core.learning.price_model import fit_tariff_mapping
from ..core.models import (
    ForecastPoint,
    ForecastQuantity,
    StorageConstraints,
    TariffPoint,
)
from ..plugins import registry as plugin_registry

_log = logging.getLogger(__name__)


def _infer_effective_horizon(
    forecasts: dict[ForecastQuantity, list[ForecastPoint]],
    step_minutes: int,
    cap: timedelta,
) -> timedelta:
    """Cap the planning horizon at the shortest available live data forecast.

    Only PRICE and PV_GENERATION forecasts are used as limits — CONSUMPTION
    is typically a static profile that extends indefinitely, so including it
    would not reflect actual data availability.

    The horizon is clipped to the **minimum** last-timestamp across all
    available data sources.  If Tibber only has today's prices (e.g. tomorrow's
    not yet published), the optimizer stops there rather than running into a
    zero-padded tail that makes grid electricity appear free.
    """
    now = datetime.now(timezone.utc)
    limits: list[datetime] = []
    for quantity in (ForecastQuantity.PRICE, ForecastQuantity.PV_GENERATION):
        pts = forecasts.get(quantity, [])
        if pts:
            limits.append(max(p.timestamp for p in pts))
    latest = min(limits) if limits else now + cap
    raw_delta = latest - now
    capped = min(raw_delta, cap)
    step_td = timedelta(minutes=step_minutes)
    n_steps = max(1, int(capped.total_seconds() / step_td.total_seconds()))
    return step_td * n_steps


def _infer_outlook(
    forecasts: dict[ForecastQuantity, list[ForecastPoint]],
    horizon: timedelta,
    cap: timedelta,
    now: datetime | None = None,
) -> timedelta:
    """How far the outlook after *horizon* can reach: to the last price and
    the last PV forecast point (a site without a PV forecast: the last
    price), at most *cap*.  Zero when the data ends with the horizon."""
    now = now or datetime.now(UTC)
    limits = [
        max(p.timestamp for p in pts)
        for quantity in (ForecastQuantity.PRICE, ForecastQuantity.PV_GENERATION)
        if (pts := forecasts.get(quantity))
    ]
    if not forecasts.get(ForecastQuantity.PRICE):
        return timedelta(0)
    return max(timedelta(0), min(min(limits) - now - horizon, cap))


#: Window after the planning horizon whose PV surplus counts as refill.
_REFILL_WINDOW = timedelta(hours=24)


def _step_value(points: list[ForecastPoint], ts: datetime) -> float | None:
    """Value of a step series (each point holds until the next) at *ts*."""
    value = None
    for p in points:
        if p.timestamp > ts:
            break
        value = p.value
    return value


def _battery_refill_kwh(
    pv: list[ForecastPoint],
    consumption: list[ForecastPoint],
    start: datetime,
    batteries: list[StorageConstraints],
    window: timedelta = _REFILL_WINDOW,
    step: timedelta = timedelta(minutes=15),
) -> dict[str, float]:
    """Energy (kWh stored) each battery can take in from PV surplus in
    ``[start, start + window)``: per step the surplus (PV − consumption)
    is shared by charge power, capped at each battery's charge power and
    stored with its charge efficiency.  Empty when the PV forecast does not
    reach the end of the window (unknown, not zero)."""
    pv = sorted(pv, key=lambda p: p.timestamp)
    consumption = sorted(consumption, key=lambda p: p.timestamp)
    end = start + window
    if not pv or not batteries or pv[-1].timestamp < end - timedelta(hours=1):
        return {}
    total_charge = sum(sc.max_charge_kw for sc in batteries)
    if total_charge <= 0:
        return {}
    h = step.total_seconds() / 3600.0
    refill = {sc.device_id: 0.0 for sc in batteries}
    t = start
    while t < end:
        surplus = (_step_value(pv, t) or 0.0) - (_step_value(consumption, t) or 0.0)
        if surplus > 0:
            for sc in batteries:
                share = surplus * sc.max_charge_kw / total_charge
                refill[sc.device_id] += sc.stored_from_ac_kwh(min(share, sc.max_charge_kw) * h, h)
        t += step
    return {b: round(v, 3) for b, v in refill.items()}


def _extend_forecast_points_with_daily_repeat(
    points: list[ForecastPoint],
    horizon: timedelta,
) -> tuple[list[ForecastPoint], set[datetime]]:
    """Extend a forecast by repeating its latest day profile.

    Extension is capped to the smaller of:
    - one native prediction span (derived from source data), and
    - 48 hours.
    """
    if not points:
        return [], set()

    pts = sorted(points, key=lambda p: p.timestamp)
    if len(pts) < 2:
        return pts, set()

    diffs = [
        b.timestamp - a.timestamp
        for a, b in zip(pts, pts[1:])
        if b.timestamp > a.timestamp
    ]
    if not diffs:
        return pts, set()
    step = min(diffs)
    if step.total_seconds() <= 0:
        return pts, set()

    native_span = max(step, (pts[-1].timestamp - pts[0].timestamp) + step)
    extension_cap = min(native_span, timedelta(hours=48))
    if extension_cap <= timedelta(0):
        return pts, set()

    now = datetime.now(timezone.utc)
    target_end = min(now + horizon, pts[-1].timestamp + extension_cap)
    if pts[-1].timestamp >= target_end:
        return pts, set()

    tz = pts[-1].timestamp.tzinfo or timezone.utc
    by_day: dict[date, list[ForecastPoint]] = defaultdict(list)
    for p in pts:
        by_day[p.timestamp.astimezone(tz).date()].append(p)
    template_day = max(by_day.items(), key=lambda kv: (len(kv[1]), kv[0]))[0]
    template = by_day.get(template_day, [])
    template = sorted(template, key=lambda p: p.timestamp)
    if not template:
        return pts, set()

    def _tod_seconds(ts: datetime) -> int:
        lt = ts.astimezone(tz)
        return lt.hour * 3600 + lt.minute * 60 + lt.second

    template_by_tod = sorted(
        [(_tod_seconds(p.timestamp), float(p.value)) for p in template],
        key=lambda x: x[0],
    )
    first_sec = template_by_tod[0][0]
    last_sec = template_by_tod[-1][0]

    def _pv_value_for_tod(sec_of_day: int) -> float:
        # PV should be 0 outside the observed daylight window.
        if sec_of_day < first_sec or sec_of_day > last_sec:
            return 0.0
        prev_val = 0.0
        for sec, val in template_by_tod:
            if sec > sec_of_day:
                break
            prev_val = val
        return prev_val

    out = list(pts)
    estimated_ts: set[datetime] = set()
    cursor = pts[-1].timestamp + step
    while cursor <= target_end:
        sec = _tod_seconds(cursor)
        out.append(ForecastPoint(timestamp=cursor, value=_pv_value_for_tod(sec)))
        estimated_ts.add(cursor)
        cursor += step

    return out, estimated_ts


ESTIMATED_PRICE_WEIGHT = 0.5
"""How much of the template day's price swing an estimated price keeps: an
estimate is the template day's mean plus this share of its deviation.  A
guessed peak must not make the plan hold energy for a day and a half; the
published prices replace the estimates as soon as they arrive."""


def _extend_tariff_schedule_with_daily_repeat(
    schedule: list[TariffPoint],
    horizon: timedelta,
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> tuple[list[TariffPoint], set[datetime]]:
    """Extend a tariff schedule with estimated prices beyond the published ones.

    The template is the **most recent complete local day** of the schedule
    (at least 80 % of the fullest day's points): the latest known day
    pattern, the same all evening — counting days in UTC, or picking the day
    with the most points, made the template jump at local midnight (#158).
    An estimate keeps ``ESTIMATED_PRICE_WEIGHT`` of the template day's swing
    around its mean.

    Extension is capped to the smaller of:
    - one native prediction span (derived from source data), and
    - 48 hours.
    """
    if not schedule:
        return [], set()

    pts = sorted(schedule, key=lambda p: p.timestamp)
    if len(pts) < 2:
        return pts, set()

    diffs = [
        b.timestamp - a.timestamp
        for a, b in pairwise(pts)
        if b.timestamp > a.timestamp
    ]
    if not diffs:
        return pts, set()
    step = min(diffs)
    if step.total_seconds() <= 0:
        return pts, set()

    native_span = max(step, (pts[-1].timestamp - pts[0].timestamp) + step)
    extension_cap = min(native_span, timedelta(hours=48))
    if extension_cap <= timedelta(0):
        return pts, set()

    now = now or datetime.now(UTC)
    target_end = min(now + horizon, pts[-1].timestamp + extension_cap)
    if pts[-1].timestamp >= target_end:
        return pts, set()

    local = tz or datetime.now().astimezone().tzinfo or UTC
    by_day: dict[date, list[TariffPoint]] = defaultdict(list)
    for p in pts:
        by_day[p.timestamp.astimezone(local).date()].append(p)
    fullest = max(len(v) for v in by_day.values())
    template_day = max(d for d, v in by_day.items() if len(v) >= 0.8 * fullest)
    template = sorted(by_day[template_day], key=lambda p: p.timestamp)
    mean = sum(float(p.price_eur_per_kwh) for p in template) / len(template)

    def _tod_seconds(ts: datetime) -> int:
        lt = ts.astimezone(local)
        return lt.hour * 3600 + lt.minute * 60 + lt.second

    template_by_tod = sorted(
        [(_tod_seconds(p.timestamp), float(p.price_eur_per_kwh)) for p in template],
        key=lambda x: x[0],
    )

    def _estimate_for_tod(sec_of_day: int) -> float:
        _, value = min(
            template_by_tod,
            key=lambda it: min(abs(it[0] - sec_of_day), 86400 - abs(it[0] - sec_of_day)),
        )
        return mean + ESTIMATED_PRICE_WEIGHT * (value - mean)

    out = list(pts)
    estimated_ts: set[datetime] = set()
    cursor = pts[-1].timestamp + step
    while cursor <= target_end:
        out.append(TariffPoint(timestamp=cursor, price_eur_per_kwh=_estimate_for_tod(_tod_seconds(cursor))))
        estimated_ts.add(cursor)
        cursor += step

    return out, estimated_ts


def _estimated_price_caution(opt: Mapping[str, Any]) -> float:
    """The optimizer's ``estimated_price_caution`` (its default when not set)."""
    value = opt.get("estimated_price_caution")
    if value is None:
        value = SECTION_SCHEMAS["optimizer"].fields["estimated_price_caution"].default
    return float(value)


def _extend_tariff_schedule_with_spot_forecast(
    schedule: list[TariffPoint],
    curve: Any,
    horizon: timedelta,
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
    band: dict[datetime, tuple[float, float]] | None = None,
) -> tuple[list[TariffPoint], set[datetime]] | None:
    """Extend a tariff schedule with prices estimated from a spot price forecast.

    *curve* is the ``SpotCurve`` of a ``learned_price`` forecast: the
    published spot prices of the last days and the estimates after them.  The
    relation between the tariff's published prices and the spot price
    (``core.learning.price_model.fit_tariff_mapping``: a factor and an offset per time
    of day, exact for spot + fees + VAT) is applied to the spot prices after
    the tariff's last published one.

    Returns None when the tariff does not follow this spot price or the
    forecast does not continue the schedule; the caller then repeats the last
    day (``_extend_tariff_schedule_with_daily_repeat``).

    *band*, when given, is filled with ``timestamp → (low, high)`` for the
    estimates that come with an uncertainty band (the range 80 % of the
    model's errors stayed in), as tariff prices.
    """
    pts = sorted(schedule, key=lambda p: p.timestamp)
    diffs = [b.timestamp - a.timestamp for a, b in pairwise(pts) if b.timestamp > a.timestamp]
    if not diffs:
        return None
    step = min(diffs)
    quarter = timedelta(minutes=15)
    if step < quarter or step % quarter:
        return None
    local = tz or datetime.now().astimezone().tzinfo or UTC
    spot_by_ts: dict[datetime, float] = {e.timestamp: e.price for e in curve.estimates}
    spot_by_ts.update(curve.published)       # a published spot price wins over its estimate
    band_by_ts = {e.timestamp: (e.low, e.high) for e in curve.estimates
                  if e.low is not None and e.high is not None and e.timestamp not in curve.published}

    def spot_at(ts: datetime) -> float | None:
        """Mean spot price of the tariff slot starting at *ts*."""
        values = [spot_by_ts.get(ts + i * quarter) for i in range(step // quarter)]
        return None if any(v is None for v in values) else sum(values) / len(values)  # type: ignore[arg-type]

    def tod_s(ts: datetime) -> int:
        lt = ts.astimezone(local)
        return lt.hour * 3600 + lt.minute * 60

    pairs: list[tuple[int, float, float]] = []
    for p in pts:
        spot = spot_at(p.timestamp) if p.timestamp in curve.published else None
        if spot is not None:
            pairs.append((tod_s(p.timestamp), spot, float(p.price_eur_per_kwh)))
    mapping = fit_tariff_mapping(pairs)
    if mapping is None:
        return None

    now = now or datetime.now(UTC)
    target_end = now + horizon
    out = list(pts)
    estimated_ts: set[datetime] = set()
    cursor = pts[-1].timestamp + step
    while cursor <= target_end:
        spot = spot_at(cursor)
        if spot is None:
            break
        out.append(TariffPoint(timestamp=cursor,
                               price_eur_per_kwh=mapping.apply(spot, tod_s(cursor))))
        estimated_ts.add(cursor)
        edges = [band_by_ts.get(cursor + i * quarter) for i in range(step // quarter)]
        if band is not None and all(e is not None for e in edges):
            band[cursor] = (
                mapping.apply(sum(e[0] for e in edges) / len(edges), tod_s(cursor)),  # type: ignore[index]
                mapping.apply(sum(e[1] for e in edges) / len(edges), tod_s(cursor)),  # type: ignore[index]
            )
        cursor += step
    return (out, estimated_ts) if estimated_ts else None


async def _collect_forecasts(
    providers: list[ForecastProvider],
    horizon: timedelta,
) -> dict[ForecastQuantity, list[ForecastPoint]]:
    """Call every provider and group points by quantity.

    Multiple providers for the same quantity (e.g. several consumption
    profiles for different devices) are summed (``sum_forecasts``: each
    provider holds its value until its next point, so a provider with
    15-minute points adds up with hourly ones) into one point per timestamp
    per quantity.
    """
    series: dict[ForecastQuantity, list[list[ForecastPoint]]] = {}
    for provider in providers:
        try:
            pts = await provider.get_forecast(horizon)
            series.setdefault(provider.quantity, []).append(list(pts))
        except Exception as exc:  # noqa: BLE001
            _log.warning("Forecast provider %r failed: %s", getattr(provider, "quantity", "?"), exc)

    return {q: sum_forecasts(parts) for q, parts in series.items()}


async def _virtual_forecast_power_w(spec: DeviceSpec | None, provider: Any) -> float | None:
    """Return forecast power in watts for virtual generic consumers.

    *provider* is the device's forecast provider (static profile, learned …).
    """
    if spec is None or plugin_registry.source_of(spec.type) != "virtual" or provider is None:
        return None
    try:
        pts = await provider.get_forecast(timedelta(hours=1))
        if not pts:
            return None
        # First point is the current hour bucket.
        return float(pts[0].value) * 1000.0
    except Exception as exc:  # noqa: BLE001
        _log.debug("Could not compute virtual forecast power: %s", exc)
        return None
