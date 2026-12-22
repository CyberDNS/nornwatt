"""What the planner expected, kept to set against what happened.

Per day of origin the archive holds, for that day and each day after it the
plan and its outlook reach, the hourly import price, solar production and
consumption Nornwatt does not control, as the plan in force at the start of
the day used them (the day-ahead plan, made shortly before local midnight).
The lead of an hour is how many days after its origin it lies: 0 = forecast
as the day began, 1 = a day before, before that day's prices were published.

Whatever made the forecast (a learned or an external solar forecast, a
learned or a fixed price estimate, any consumer forecast), the archive holds
what the planner worked with.  Plan snapshots are kept only ~8 days and their
outlook is coarse; this keeps a few kB per day for a long time.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from .models import EnergyPlan, PlanFlow
from .regional import site_zone
from .timeutil import local_midnight_utc


def local_midnight(day: date) -> datetime:
    """Start of the installation's local *day* (``core/regional``), in UTC."""
    return local_midnight_utc(day, site_zone())

FORECAST_ARCHIVE_KEEP_DAYS = 400
"""Days of origin kept (a full year, like the price forecast's scores)."""

METRICS = ("price", "solar", "load")
"""``price``: import price of the default tariff (€/kWh); ``solar``: solar
production (kWh per hour); ``load``: consumption Nornwatt does not control
(kWh per hour): the household, learned and fixed-profile consumers and
separately billed loads; batteries, cars and the devices it schedules
(threshold devices) left out."""

_HOUR = timedelta(hours=1)
_MIN_COVER_H = 0.5  # an hour needs at least this much of the plan to be kept


@dataclass(frozen=True)
class ForecastHour:
    """One hour of a day's forecast (values None where the plan had none)."""

    hour: datetime  # start, UTC
    price: float | None  # €/kWh
    solar_kwh: float | None
    load_kwh: float | None
    # The range 8 of 10 real prices land in, where the learned price
    # forecast estimated the price (€/kWh; None for published prices).
    price_low: float | None = None
    price_high: float | None = None


def origin_day(created_at: datetime) -> date:
    """The local day a day-ahead plan made at *created_at* was made for
    (it is made shortly before that day's midnight)."""
    return (created_at.astimezone(site_zone()) + timedelta(hours=12)).date()


def lead_of(origin: date, hour: datetime) -> int:
    """Days between the origin of a forecast and the local day of *hour*."""
    return (hour.astimezone(site_zone()).date() - origin).days


def uncontrolled_load_kw(flow: PlanFlow, threshold_ids: Collection[str]) -> float | None:
    """What a plan step expects of the loads Nornwatt does not control:
    its inflexible load (``load_kw``, planned threshold devices taken out)
    plus the separately billed loads."""
    if flow.load_kw is None:
        return None
    controlled = sum(kw for d, kw in flow.device_kw.items() if d in threshold_ids)
    return max(flow.load_kw - controlled, 0.0) + sum(flow.secondary_kw)


def forecast_hours(
    plan: EnergyPlan,
    origin: date,
    threshold_ids: Collection[str],
    price_band: Mapping[datetime, tuple[float, float]] | None = None,
) -> list[ForecastHour]:
    """The hours of *plan* (flows and outlook) from the start of *origin* on,
    each value the mean over the plan's steps in the hour (an outlook step
    of several hours counts in each of them).  *price_band*: per tariff slot
    start the range of an estimated price (``_price_estimate_band``); an
    hour has one when its whole price was estimated."""
    begin = local_midnight(origin)
    step_h = plan.step_minutes / 60.0
    cover: dict[datetime, float] = defaultdict(float)
    sums: dict[datetime, dict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    for f in [*plan.flows, *plan.outlook]:
        a = f.timestep.astimezone(UTC)
        b = a + timedelta(hours=f.hours or step_h)
        values = {"price": f.import_price, "solar": f.pv_kw, "load": uncontrolled_load_kw(f, threshold_ids)}
        h = a.replace(minute=0, second=0, microsecond=0)
        while h < b:
            overlap = (min(b, h + _HOUR) - max(a, h)) / _HOUR
            if h >= begin and overlap > 0:
                cover[h] += overlap
                for key, v in values.items():
                    if v is not None:
                        sums[h][key][0] += v * overlap
                        sums[h][key][1] += overlap
            h += _HOUR
    out = []
    for h in sorted(cover):
        if cover[h] < _MIN_COVER_H:
            continue

        def mean(key: str, h: datetime = h) -> float | None:
            total, weight = sums[h][key]
            return round(total / weight, 5) if weight >= _MIN_COVER_H else None

        low, high = _hour_band(price_band, h)
        out.append(ForecastHour(h, mean("price"), mean("solar"), mean("load"), low, high))
    return out


def _hour_band(
    band: Mapping[datetime, tuple[float, float]] | None, hour: datetime,
) -> tuple[float | None, float | None]:
    """The mean range over the tariff slots of *hour*, when they cover it."""
    if not band:
        return None, None
    slots = sorted((t.astimezone(UTC), v) for t, v in band.items()
                   if hour <= t.astimezone(UTC) < hour + _HOUR)
    if not slots:
        return None, None
    # Slots of equal length from the start of the hour: all of it, or no range.
    step = (slots[1][0] - slots[0][0]) if len(slots) > 1 else _HOUR
    if slots[0][0] != hour or step * len(slots) < _HOUR:
        return None, None
    return (round(sum(v[0] for _t, v in slots) / len(slots), 5),
            round(sum(v[1] for _t, v in slots) / len(slots), 5))


def day_hours(first: date, last: date) -> list[datetime]:
    """Every hour (UTC start) of the local days *first*..*last*."""
    out: list[datetime] = []
    h, end = local_midnight(first), local_midnight(last + timedelta(days=1))
    while h < end:
        out.append(h)
        h += _HOUR
    return out


def _r(v: float | None, digits: int = 4) -> float | None:
    return None if v is None else round(v, digits)


def compare(
    hours: Sequence[datetime],
    archived: Iterable[tuple[date, ForecastHour]],
    actual: Mapping[str, Mapping[datetime, float | None]],
) -> dict[str, Any]:
    """Forecast against what happened, per lead, on *hours*.

    *archived*: ``(origin, hour)`` of the archive; *actual*: per metric the
    real value per hour (missing = not known).  Per metric ``actual`` and per
    lead ``forecast`` aligned with *hours*, and per lead the ``deviation``:
    the price as the mean difference per hour (€/kWh), solar and load as the
    mean difference of the day's total (kWh per day) over the days that are
    complete on both sides; with the number of ``days`` it is taken over.
    The price has per lead its ``range`` where the learned price forecast
    estimated it (see ``_price_range``), else None."""
    index = {h: k for k, h in enumerate(hours)}
    by_lead: dict[int, dict[str, list[float | None]]] = {}
    for origin, fh in archived:
        k = index.get(fh.hour)
        lead = lead_of(origin, fh.hour)
        if k is None or lead < 0:
            continue
        cols = by_lead.setdefault(lead, {m: [None] * len(hours) for m in (*METRICS, "low", "high")})
        cols["price"][k] = fh.price
        cols["solar"][k] = fh.solar_kwh
        cols["load"][k] = fh.load_kwh
        cols["low"][k] = fh.price_low
        cols["high"][k] = fh.price_high
    leads = sorted(by_lead)
    days_of: dict[date, list[int]] = defaultdict(list)
    for k, h in enumerate(hours):
        days_of[h.astimezone(site_zone()).date()].append(k)
    # Only whole days have a total (today's hours so far are not one).
    whole = {d: ks for d, ks in days_of.items()
             if len(ks) == (local_midnight(d + timedelta(days=1)) - local_midnight(d)) // _HOUR}

    out: dict[str, Any] = {"leads": leads}
    for m in METRICS:
        real = [actual.get(m, {}).get(h) for h in hours]
        forecast = {str(lead): [_r(v) for v in by_lead[lead][m]] for lead in leads}
        deviation: dict[str, dict[str, Any]] = {}
        for lead in leads:
            fc = by_lead[lead][m]
            if m == "price":
                pairs = [(f, a) for f, a in zip(fc, real, strict=True) if f is not None and a is not None]
                days = {hours[k].astimezone(site_zone()).date() for k in range(len(hours))
                        if fc[k] is not None and real[k] is not None}
                value = sum(abs(f - a) for f, a in pairs) / len(pairs) if pairs else None
                deviation[str(lead)] = {"value": _r(value, 5), "days": len(days)}
            else:
                diffs = [
                    abs(sum(fc[k] for k in ks) - sum(real[k] for k in ks))  # type: ignore[misc]
                    for ks in whole.values()
                    if all(fc[k] is not None and real[k] is not None for k in ks)
                ]
                value = sum(diffs) / len(diffs) if diffs else None
                deviation[str(lead)] = {"value": _r(value, 3), "days": len(diffs)}
        out[m] = {"actual": [_r(v) for v in real], "forecast": forecast, "deviation": deviation}
    out["price"]["range"] = {str(lead): _price_range(by_lead[lead], out["price"]["actual"]) for lead in leads}
    return out


def _price_range(cols: Mapping[str, list[float | None]], real: Sequence[float | None]) -> dict[str, Any] | None:
    """Where the learned price forecast estimated: the range 8 of 10 prices
    were expected in (``low``/``high`` per hour) and the share of the hours
    the price that applied landed in it (``inside`` of ``hours``)."""
    low, high = cols["low"], cols["high"]
    if all(v is None for v in low):
        return None
    pairs = [(lo, hi, a) for lo, hi, a in zip(low, high, real, strict=True)
             if lo is not None and hi is not None and a is not None]
    inside = sum(1 for lo, hi, a in pairs if lo - 1e-9 <= a <= hi + 1e-9)
    return {"low": [_r(v) for v in low], "high": [_r(v) for v in high],
            "inside": inside, "hours": len(pairs)}
