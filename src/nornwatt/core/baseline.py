"""The household baseline: what the house consumes apart from the devices
that are forecast or planned on their own.

It is not measured.  Nornwatt computes it from what it measures at the meter
of the default tariff (the household meter, or the grid connection when the
house has no meter below it)::

    consumption behind the meter = meter + solar production − battery power
    baseline = consumption − every load behind that meter that is forecast
               or planned on its own

Battery power counts with its sign (charging positive): a charging battery
is not household consumption, a discharging one feeds it.

Which loads are taken off (``taken_off``):

* a consumer with a meter and a forecast of its own;
* a charger;
* a load Nornwatt runs (a plug and the device behind it count once: the
  device, not the plug that switches it);
* a switch on its own that has a forecast.

Left in the baseline: a consumer without a forecast (nothing else would
forecast its consumption), a consumer without a meter, a consumer whose
meter is inside another one (``included_in``), and — when the meter is the
household meter, not the grid connection — a load on a tariff of its own.

The readings are taken at slightly different moments, so the difference
jumps while a load switches or a battery regulates.  ``Smoother`` averages
it over a minute before it is clamped at zero: a short negative value then
takes energy away again instead of being cut off, which would add energy
that was never consumed.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .device_model import DeviceCategory, DeviceSpec, controlled_devices
from .tariff_resolution import TariffResolution

BASELINE_TYPE = "baseline"
"""Plugin type of the built-in device."""

VIRTUAL_TYPE = "generic_consumer"
"""A consumer without a meter: nothing to take off live."""

SMOOTHING_S = 60.0


@dataclass(frozen=True)
class BaselineInputs:
    """The devices the baseline is computed from."""

    meter_ids: tuple[str, ...] = ()
    """The meter(s) of the default tariff, or the grid connection."""
    producer_ids: tuple[str, ...] = ()
    storage_ids: tuple[str, ...] = ()
    load_ids: tuple[str, ...] = ()
    """The loads taken off (``taken_off``)."""


def is_baseline(spec: DeviceSpec | None) -> bool:
    return spec is not None and spec.type == BASELINE_TYPE


def taken_off(
    specs: Mapping[str, DeviceSpec],
    forecast_ids: Iterable[str],
    default_tariff: str | None,
    *,
    whole_site: bool,
    tariff_of: Callable[[str], str | None] | None = None,
) -> list[str]:
    """The loads the baseline does not contain, in config order.

    *forecast_ids*: the devices with a consumption forecast of their own.
    *whole_site*: the meter is the grid connection, so loads on a tariff of
    their own are behind it too.  *tariff_of*: the purchase tariff of a
    device (default: as the meters give it, ``core/tariff_resolution``).
    """
    if tariff_of is None:
        tariff_of = TariffResolution(specs, {}, site_import=default_tariff).import_tariff_of
    forecast = set(forecast_ids)
    out: list[str] = []
    for spec in specs.values():
        if is_baseline(spec) or spec.included_in:
            continue
        if not whole_site and tariff_of(spec.id) != default_tariff:
            continue
        category = spec.category
        if category is DeviceCategory.CHARGER or category is DeviceCategory.THERMAL_LOAD:
            out.append(spec.id)
        elif category is DeviceCategory.SWITCH:
            # A plug that switches another device is that device.
            if not controlled_devices(spec.id, specs) and spec.id in forecast:
                out.append(spec.id)
        elif category is DeviceCategory.CONSUMER and spec.type != VIRTUAL_TYPE and spec.id in forecast:
            out.append(spec.id)
    return out


def _power(states: Mapping[str, Any], device_id: str) -> float | None:
    state = states.get(device_id)
    if state is None or getattr(state, "available", True) is False:
        return None
    return state.power_w


def consumption_w(states: Mapping[str, Any], inputs: BaselineInputs) -> float | None:
    """What is consumed behind the meter (W), from the latest readings.

    ``None`` when a meter has no reading: nothing can be said then.  Solar
    and batteries without a reading count as zero (a PV inverter that is
    off at night answers nothing).
    """
    meters = [_power(states, m) for m in inputs.meter_ids]
    if not meters or any(m is None for m in meters):
        return None
    solar = sum(abs(_power(states, p) or 0.0) for p in inputs.producer_ids)
    battery = sum(_power(states, s) or 0.0 for s in inputs.storage_ids)
    return sum(meters) + solar - battery  # type: ignore[arg-type]


def loads_w(states: Mapping[str, Any], inputs: BaselineInputs) -> float:
    """What the loads that are taken off draw (W); a load without a reading draws nothing."""
    return sum(max(_power(states, d) or 0.0, 0.0) for d in inputs.load_ids)


def residual_w(states: Mapping[str, Any], inputs: BaselineInputs) -> float | None:
    """The baseline before smoothing (W); may be negative for a moment."""
    total = consumption_w(states, inputs)
    return None if total is None else total - loads_w(states, inputs)


class Smoother:
    """Mean of the values of the last *window_s* seconds, never below zero."""

    def __init__(self, window_s: float = SMOOTHING_S, clock: Callable[[], float] = time.monotonic) -> None:
        self._window = window_s
        self._clock = clock
        self._values: deque[tuple[float, float]] = deque()

    def add(self, value: float) -> float:
        now = self._clock()
        self._values.append((now, value))
        while self._values and now - self._values[0][0] > self._window:
            self._values.popleft()
        return max(sum(v for _, v in self._values) / len(self._values), 0.0)

    def reset(self) -> None:
        self._values.clear()
