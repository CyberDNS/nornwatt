"""The household baseline as a built-in device (issue #186): computed from
Nornwatt's own readings, stored like every device, learned from its own
history, with past data from a total-consumption entity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nornwatt.core.baseline import (
    BaselineInputs,
    Smoother,
    consumption_w,
    residual_w,
    taken_off,
)
from nornwatt.core.config import AppConfig
from nornwatt.core.device_model import parse_devices
from nornwatt.core.history_import import BaselineHistoryImporter
from nornwatt.core.models import DeviceState
from nornwatt.core.registry import DeviceRegistry
from nornwatt.loader.baseline import ensure_baseline
from nornwatt.loader.forecast_config import effective_forecast_configs
from nornwatt.plugins.baseline.device import BaselineDevice
from nornwatt.plugins.learned import device_history_source
from nornwatt.plugins.learned.forecast import LearnedConsumptionForecast
from nornwatt.storage.sqlite import SqliteStorageBackend

HOUSE = "sensor.power_consumption_household"
RACK = "sensor.rack_power"


def _state(device_id: str, power_w: float | None, available: bool = True) -> DeviceState:
    return DeviceState(device_id=device_id, power_w=power_w, available=available)


# -- what it is ------------------------------------------------------------------------

INPUTS = BaselineInputs(
    meter_ids=("meter",), producer_ids=("pv",), storage_ids=("bat",), load_ids=("rack", "wallbox"),
)


def test_consumption_is_meter_plus_solar_minus_battery_power() -> None:
    states = {"meter": _state("meter", 373.0), "pv": _state("pv", -279.0), "bat": _state("bat", 0.0)}
    assert consumption_w(states, INPUTS) == 652.0
    # A charging battery is not household consumption, a discharging one feeds it.
    assert consumption_w({**states, "bat": _state("bat", 200.0)}, INPUTS) == 452.0
    assert consumption_w({**states, "bat": _state("bat", -200.0)}, INPUTS) == 852.0
    # Exporting: the meter is negative, the house still consumes.
    assert consumption_w({"meter": _state("meter", -1000.0), "pv": _state("pv", -1500.0)}, INPUTS) == 500.0


def test_the_loads_with_their_own_meter_are_taken_off() -> None:
    states = {
        "meter": _state("meter", 4000.0), "rack": _state("rack", 160.0),
        "wallbox": _state("wallbox", 3600.0),
    }
    assert residual_w(states, INPUTS) == 240.0
    # A load that answers nothing draws nothing; an inverter that is off produces nothing.
    assert residual_w({**states, "wallbox": _state("wallbox", None)}, INPUTS) == 3840.0


def test_without_the_meter_nothing_is_known() -> None:
    assert residual_w({"rack": _state("rack", 160.0)}, INPUTS) is None
    assert residual_w({"meter": _state("meter", 400.0, available=False)}, INPUTS) is None


def test_short_negative_values_take_energy_away_instead_of_being_cut_off() -> None:
    clock = iter(range(0, 1000, 5))
    smoother = Smoother(window_s=60.0, clock=lambda: float(next(clock)))
    # Readings taken at different moments: +300, −100, +300, −100 … is 100 W, not 150 W.
    values = [smoother.add(v) for v in (300.0, -100.0) * 6]
    assert values[-1] == pytest.approx(100.0)
    # Never negative.
    assert Smoother(clock=lambda: 0.0).add(-50.0) == 0.0


SPECS = {
    "grid": {"category": "meter", "type": "tasmota"},
    "household_meter": {"category": "meter", "type": "tibber_local", "metered_by": "grid", "import_tariff": "household"},
    "rack": {"category": "consumer", "type": "homeassistant_sensor",
             "capabilities": {"power_w": {"entity": RACK}}},
    "lamp": {"category": "consumer", "type": "homeassistant_sensor", "learning": False,
             "capabilities": {"power_w": {"entity": "sensor.lamp_power"}}},
    "heatpump": {"category": "consumer", "type": "differential", "import_tariff": "heatpump",
                 "minuend": "grid", "subtrahend": "household_meter",
                 "forecast": {"type": "static_profile", "profile": {"weekdays": [{"hour": 0, "consumed_kwh": 8}]}}},
    "freezer": {"category": "consumer", "type": "generic_consumer",
                "forecast": {"type": "learned", "history_entity": "sensor.freezer_energy"}},
    "wallbox": {"category": "charger", "type": "openwb_mqtt", "chargepoint_id": 5,
                "params": {"min_power_kw": 4.14, "max_power_kw": 11}},
    "cooler_plug": {"category": "switch", "type": "homeassistant_switch",
                    "params": {"rated_power_w": 150}, "capabilities": {"switch": {"entity": "switch.cooler"}}},
    "cooler": {"category": "thermal_load", "type": "homeassistant_thermal", "controlled_by": "cooler_plug",
               "params": {"bottom_threshold": 18, "top_threshold": 20.5, "active_rate_per_h": 0.4,
                          "drift_rate_per_h": 0.1}},
}


def _app(extra: dict | None = None) -> AppConfig:
    raw = {k: dict(v) for k, v in {**SPECS, **(extra or {})}.items()}
    return AppConfig(default_tariff_id="household", devices=parse_devices(raw))


def test_what_is_forecast_or_planned_on_its_own_is_taken_off() -> None:
    app = _app()
    ensure_baseline(app)
    forecasts = effective_forecast_configs(app)
    # Behind the household meter: the consumer with a forecast, the charger and the
    # load Nornwatt runs (not its plug).  Left in: the lamp without a forecast, the
    # freezer without a meter, the heat pump on its own tariff.
    assert taken_off(app.devices, forecasts, "household", whole_site=False) == ["rack", "wallbox", "cooler"]
    # At the grid connection the heat pump is behind the meter too.
    assert taken_off(app.devices, forecasts, "household", whole_site=True) == [
        "rack", "heatpump", "wallbox", "cooler"]


# -- a device like the others ----------------------------------------------------------


async def test_the_device_reports_what_the_others_leave() -> None:
    registry = DeviceRegistry()
    for state in (_state("meter", 373.0), _state("pv", -279.0), _state("bat", 0.0),
                  _state("rack", 160.0), _state("wallbox", 0.0)):
        registry.update_state(state)
    device = BaselineDevice("baseline", registry)
    assert (await device.get_state()).available is False        # not told yet what counts
    device.configure(INPUTS)
    state = await device.get_state()
    assert state.power_w == 492.0 and state.available
    assert state.extra == {"consumption_w": 652.0, "taken_off_w": 160.0}


# -- built in --------------------------------------------------------------------------


def test_a_house_with_a_meter_has_a_baseline_without_configuring_one() -> None:
    app = _app()
    assert ensure_baseline(app) == "baseline"
    spec = app.devices["baseline"]
    assert spec.type == "baseline" and spec.label == "Baseline"
    assert ensure_baseline(app) == "baseline" and len([s for s in app.devices.values() if s.type == "baseline"]) == 1
    # Learned from Nornwatt's own history; the consumer without a meter is taken off while learning.
    assert effective_forecast_configs(app)["baseline"] == {
        "type": "learned", "history_device": "baseline", "subtract": ["sensor.freezer_energy"]}


def test_without_a_meter_there_is_nothing_to_compute_it_from() -> None:
    app = AppConfig(default_tariff_id="household", devices=parse_devices({"rack": dict(SPECS["rack"])}))
    assert ensure_baseline(app) is None and "baseline" not in app.devices


def test_the_earlier_baseline_becomes_the_built_in_one_under_its_id() -> None:
    fallback = {"type": "static_profile", "profile": {"weekdays": [{"hour": 0, "consumed_kwh": 10}]}}
    app = _app({"house_rest": {
        "category": "consumer", "type": "generic_consumer", "label": "Rest", "import_tariff": "household",
        "forecast": {"type": "learned", "history_entity": HOUSE, "subtract": ["auto", "sensor.cooler_power"],
                     "temperature_entity": "sensor.outdoor",
                     "exclude_when": [{"entity": "sensor.tibber", "condition": "frozen"}],
                     "fallback": fallback},
    }})
    assert ensure_baseline(app) == "house_rest"
    spec = app.devices["house_rest"]
    assert spec.type == "baseline" and spec.label == "Rest"
    assert spec.history == {"power": {"entity": HOUSE}}
    assert effective_forecast_configs(app)["house_rest"] == {
        "type": "learned", "history_device": "house_rest", "subtract": ["sensor.freezer_energy"],
        "temperature_entity": "sensor.outdoor",
        "exclude_when": [{"entity": "sensor.tibber", "condition": "frozen"}],
        "fallback": fallback,
    }


# -- learning from Nornwatt's own history -----------------------------------------------

NOW = datetime(2026, 11, 28, 12, 30, tzinfo=UTC)
T0 = NOW.replace(minute=0) - timedelta(days=40)


@pytest.fixture
async def storage(tmp_path: Path):
    backend = SqliteStorageBackend(tmp_path / "h.db")
    await backend.start()
    yield backend
    await backend.stop()


async def _measure(storage: SqliteStorageBackend, device_id: str, hours: dict[datetime, float]) -> None:
    """Hourly rows as if Nornwatt had measured them."""
    await storage._db.executemany(
        "INSERT INTO history_1h (device_id, timestamp, pos_w, neg_w, soc_pct, samples) VALUES (?, ?, ?, 0, NULL, 12)",
        [(device_id, ts.isoformat(), w) for ts, w in hours.items()],
    )
    await storage._db.commit()


def _hours(days: int, watts: float, start: datetime = T0) -> dict[datetime, float]:
    return {start + timedelta(hours=h): watts for h in range(days * 24)}


async def test_the_forecast_is_learned_from_the_devices_own_history(storage) -> None:
    await _measure(storage, "baseline", _hours(40, 250.0))
    provider = LearnedConsumptionForecast(
        "baseline_forecast", None, history_source=device_history_source(storage, "baseline"), clock=lambda: NOW)
    points = await provider.get_forecast(timedelta(hours=24))
    assert provider.model is not None and provider.model.n_days >= 14
    assert [round(p.value, 2) for p in points[:3]] == [0.25, 0.25, 0.25]
    assert (await provider.diagnostics(detail=False))["own_history"] is True


async def test_hours_at_zero_before_the_first_reading_are_not_days_without_consumption(storage) -> None:
    """Live, 2026-12-07: the baseline was recorded at 0 W for two weeks before
    it was computed, then at 300–500 W.  The model learned 2.3 kWh a day."""
    first = NOW.replace(minute=0) - timedelta(days=20, hours=6)    # a partial first day in any time zone
    await _measure(storage, "baseline", _hours(19, 0.0))
    await _measure(storage, "baseline", {first + timedelta(hours=h): 300.0 for h in range(20 * 24 + 6)})
    source = device_history_source(storage, "baseline")
    hours = await source(T0, NOW)
    assert min(hours) == first and set(hours.values()) == {300.0}
    provider = LearnedConsumptionForecast("baseline_forecast", None, history_source=source, clock=lambda: NOW)
    points = await provider.get_forecast(timedelta(hours=3))
    # Whole local days only, none of the 19 at zero (19 or 20 by the time zone).
    assert provider.model is not None and provider.model.n_days in (19, 20)
    assert points[0].value == pytest.approx(0.30, abs=0.005)
    # A device that never read anything is always off, not without history.
    await _measure(storage, "off", _hours(40, 0.0))
    assert len(await device_history_source(storage, "off")(T0, NOW)) == 40 * 24


async def test_a_model_fitted_on_days_that_no_longer_count_is_dropped(storage, tmp_path: Path) -> None:
    """The live baseline had a model from 14 days at 0 W and 7 real ones.  With
    the zeros gone there are 7 days, too few to fit: the old model must not
    stay for another week."""
    first = NOW.replace(minute=0) - timedelta(days=7, hours=11)
    await _measure(storage, "baseline", _hours(30, 0.0))
    await _measure(storage, "baseline", {first + timedelta(hours=h): 300.0 for h in range(7 * 24 + 11)})

    async def with_zeros(start, end):
        rows = await storage.query_history("baseline", start, end, hourly=True)
        return {r.timestamp: r.power_w for r in rows}

    path = tmp_path / "baseline_forecast.json"
    old = LearnedConsumptionForecast(
        "baseline_forecast", None, history_source=with_zeros, clock=lambda: NOW, model_path=path)
    assert (await old.refit()).n_days > 14 and path.exists()

    provider = LearnedConsumptionForecast(
        "baseline_forecast", None, history_source=device_history_source(storage, "baseline"),
        clock=lambda: NOW, model_path=path)
    await provider._ensure_model()
    assert provider.model is not None           # loaded, not yet due for a refit
    assert await provider.refit() is None
    assert provider.model is None and not path.exists()
    points = await provider.get_forecast(timedelta(hours=3))
    assert points[0].value == pytest.approx(0.30, abs=0.005)     # what was measured so far
    assert (await provider.diagnostics(detail=False))["status"] == "provisional"


async def test_before_enough_days_the_forecast_is_what_was_measured_so_far(storage) -> None:
    start = NOW.replace(minute=0) - timedelta(hours=30)
    await _measure(storage, "baseline", {start + timedelta(hours=h): 200.0 + 10 * ((start.hour + h) % 24)
                                         for h in range(30)})
    provider = LearnedConsumptionForecast(
        "baseline_forecast", None, history_source=device_history_source(storage, "baseline"), clock=lambda: NOW)
    points = await provider.get_forecast(timedelta(hours=3))
    assert provider.model is None
    # Per hour of the day: 12:00 UTC was measured at 320 W.
    assert points[0].timestamp == NOW.replace(minute=0)
    assert points[0].value == pytest.approx((200.0 + 10 * NOW.astimezone(UTC).hour) / 1000.0)
    assert (await provider.diagnostics(detail=False))["status"] == "provisional"
    # Nothing measured yet: no forecast, not a guess.
    empty = LearnedConsumptionForecast(
        "f", None, history_source=device_history_source(storage, "nothing"), clock=lambda: NOW)
    assert await empty.get_forecast(timedelta(hours=3)) == []


# -- past data --------------------------------------------------------------------------


class _HA:
    def __init__(self, stats: dict[str, dict[datetime, float]]) -> None:
        self.stats = stats

    async def get_statistics(self, ids, start, end=None, period="hour", types=(), units=None):
        return {i: [{"start": ts, "mean": w, "min": w, "max": w}
                    for ts, w in sorted(self.stats.get(i, {}).items()) if start <= ts < end] for i in ids}


async def test_the_import_takes_off_what_the_other_loads_consumed(storage, tmp_path) -> None:
    """The entity is the whole consumption (700 W).  The rack (300 W) has
    Home Assistant statistics for the whole time and Nornwatt's own hours for
    the last 5 days; the wallbox only exists in Nornwatt, for the last 5 days."""
    recent = NOW.replace(minute=0) - timedelta(days=5)
    total = _hours(40, 700.0)
    for ts in total:
        if ts >= recent:
            total[ts] = 700.0 + 2000.0 + 50.0 * (ts.hour % 5)   # the car charged; the rest varies
    await _measure(storage, "rack", _hours(5, 300.0, recent))
    await _measure(storage, "wallbox", _hours(5, 2000.0, recent))
    await _measure(storage, "baseline", {ts: w - 2300.0 for ts, w in total.items() if ts >= recent})
    ha = _HA({HOUSE: total, RACK: _hours(40, 300.0)})

    importer = BaselineHistoryImporter(
        "baseline", {"power": HOUSE}, ha, storage, tmp_path, {"rack": RACK, "wallbox": None})
    status = await importer.run(NOW)
    assert status.state == "imported", status.message
    assert status.hours == 35 * 24
    rows = await storage.query_history("baseline", T0, NOW, hourly=True)
    imported = [r for r in rows if r.imported]
    # Before Nornwatt measured: the total minus the rack's Home Assistant hours.
    assert {r.pos_w for r in imported} == {400.0}
    # Nornwatt's own hours are kept.
    assert len(rows) == 40 * 24 and not rows[-1].imported


async def test_an_entity_that_is_not_the_consumption_is_refused(storage, tmp_path) -> None:
    recent = NOW.replace(minute=0) - timedelta(days=5)
    await _measure(storage, "baseline", {ts: 300.0 + 40.0 * (ts.hour % 6) for ts in _hours(5, 0.0, recent)})
    ha = _HA({HOUSE: {ts: 900.0 - 100.0 * (ts.hour % 4) for ts in _hours(40, 0.0)}})
    importer = BaselineHistoryImporter("baseline", {"power": HOUSE}, ha, storage, tmp_path, {})
    status = await importer.run(NOW)
    assert status.state == "refused"
    assert not [r for r in await storage.query_history("baseline", T0, NOW, hourly=True) if r.imported]


def test_the_baselines_learning_keys_are_options_of_the_learned_forecast() -> None:
    from nornwatt.loader.baseline import BASELINE_LEARNING_KEYS
    from nornwatt.plugins.learned import LEARNING_OPTIONS

    assert set(BASELINE_LEARNING_KEYS) <= set(LEARNING_OPTIONS)
