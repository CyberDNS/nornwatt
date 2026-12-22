"""The uncontrolled house of the savings accounting: every device on its own
logic, with a baseline behaviour per device (#170)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.composition import storage_constraints
from nornwatt.core.device_model import (
    DeviceConfigError,
    parse_devices,
    parse_time_of_day,
)
from nornwatt.core.models import StorageConstraints
from nornwatt.core.regional import site_zone
from nornwatt.core.savings import (
    CHARGER_BASELINES,
    LAST_MOMENT,
    MIN_PV,
    PLUG_IN,
    PV_CAR_FIRST,
    PV_SURPLUS,
    START_AT,
    ChargerBaseline,
    EvLive,
    LiveSample,
    SavingsSlot,
    SavingsTracker,
)
from nornwatt.loader.device_loader import validate_plugins
from nornwatt.plugins import registry as plugin_registry

T0 = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
BAT = StorageConstraints(
    device_id="bat", capacity_kwh=10.0, max_charge_kw=4.0, max_discharge_kw=4.0,
    charge_efficiency=1.0, discharge_efficiency=1.0, min_soc_pct=10.0,
)
MIN = 1.0
CAR = EvLive(plugged=True, power_kw=0.0, max_kw=11.0)


def _sample(minutes: float, site_kw: float, *, stored: float = MIN, price: float = 0.30,
            ev: EvLive | None = None, secondary: list[tuple[float, float]] | None = None,
            pv_kw: float | None = None) -> LiveSample:
    return LiveSample(
        timestamp=T0 + timedelta(minutes=minutes), site_net_kw=site_kw,
        storage_kw={"bat": 0.0}, stored_kwh={"bat": stored},
        ev={"cp": ev} if ev else {}, secondary=secondary or [],
        import_price=price, export_price=0.08, cost_basis={"bat": 0.20}, pv_kw=pv_kw,
    )


def _run(tracker: SavingsTracker, samples: list[LiveSample]) -> list[SavingsSlot]:
    slots: list[SavingsSlot] = []
    for s in samples:
        slots += tracker.tick(s)
    return slots


# ── Battery ──────────────────────────────────────────────────────────────────


def test_battery_at_the_grid_connection_also_discharges_for_the_other_tariff() -> None:
    """Heat pump 1 kW on its own tariff (0.18), nothing else: an SMA-like
    battery on its own covers it and uses up its energy there, where it only
    replaces 0.18 €/kWh; the battery behind the zone's meter keeps it."""
    hp = [(1.0, 0.18)]
    samples = [_sample(m, 1.0, stored=5.0, secondary=hp) for m in range(62)]

    sma = BAT.model_copy(update={"own_meter": "grid_connection"})
    tracker = SavingsTracker([sma], step_minutes=60)
    (slot,) = _run(tracker, samples)[:1]
    assert slot.uncontrolled_battery_kwh == pytest.approx(-1.0)
    assert slot.uncontrolled_bill == pytest.approx(0.0)
    # 1 kWh at its ledger cost (0.20) where the real one holds and buys for
    # the heat pump (0.18): the uncontrolled house paid 0.02 in advance,
    # open until the real battery uses its kWh (neutral holding).
    assert slot.real_cost == pytest.approx(0.18)
    assert slot.uncontrolled_cost == pytest.approx(0.18)
    assert slot.held["batteries"]["open_eur"] == pytest.approx(-0.02)
    assert tracker.state.unc["bat"].stored_kwh == pytest.approx(5.0 - 61 / 60, abs=1e-6)

    tracker = SavingsTracker([BAT], step_minutes=60)
    (slot,) = _run(tracker, samples)[:1]
    assert slot.uncontrolled_battery_kwh == pytest.approx(0.0)
    assert slot.uncontrolled_cost == pytest.approx(0.18)


def test_keeping_the_energy_for_the_dear_tariff_is_a_saving() -> None:
    """Hour 1: only the heat pump runs.  Hour 2: the household needs 1 kW at
    0.40.  The SMA-like battery on its own is empty by then (4 kWh usable,
    4 kW into the heat pump); the real one kept its energy and uses it now."""
    sma = BAT.model_copy(update={"own_meter": "grid_connection"})
    tracker = SavingsTracker([sma], step_minutes=60)
    samples = [_sample(m, 4.0, stored=5.0, secondary=[(4.0, 0.18)]) for m in range(61)]
    samples += [
        LiveSample(**{**_sample(m, 0.0, stored=5.0 - (m - 60) / 60, price=0.40).__dict__,
                      "storage_kw": {"bat": -1.0}})
        for m in range(61, 122)
    ]
    first, second = _run(tracker, samples)[:2]
    # Hour 1: the uncontrolled battery used 4 kWh (ledger 0.20) where the real
    # one keeps them (heat pump at 0.18): open, not booked.
    assert first.saving == pytest.approx(0.0, abs=1e-9)
    assert first.held["batteries"]["open_eur"] == pytest.approx(-4.0 * (0.20 - 0.18))
    assert second.uncontrolled_bill == pytest.approx(0.40, abs=0.01)   # empty: 1 kWh from the grid
    # Hour 2: the real battery uses 1 kWh of them (ledger 0.20 against 0.40
    # bought), and a quarter of the open money is booked with it: the pair
    # costs the uncontrolled house 0.20 + 0.40, the real one 0.18 + 0.20.
    assert second.saving == pytest.approx((0.20 + 0.40) - (0.18 + 0.20), abs=0.01)
    assert second.held["batteries"]["open_eur"] == pytest.approx(-0.06, abs=0.002)


# ── Chargers ─────────────────────────────────────────────────────────────────


def _car_run(profile: str, *, site_kw: float = 0.0, stored: float = MIN, pv_kw: float | None = None,
             prices: tuple[float, float, float] = (0.40, 0.30, 0.20),
             baseline: ChargerBaseline | None = None) -> tuple[list[SavingsSlot], SavingsTracker]:
    """A car that needs 11 kWh within 3 hours; the real car charges them in
    the last hour.  *site_kw*: the household without the car."""
    tracker = SavingsTracker(
        [BAT], step_minutes=60, chargers={"cp": baseline or ChargerBaseline(profile, min_kw=2.0)})
    tracker.tick(_sample(0, site_kw, stored=stored, ev=CAR, pv_kw=pv_kw))
    tracker.set_ev_goal("cp", 11.0, T0 + timedelta(hours=3))
    samples = []
    for m in range(1, 182):
        real_kw = 11.0 if m > 120 else 0.0
        samples.append(_sample(
            m, site_kw + real_kw, stored=stored, price=prices[min(2, (m - 1) // 60)], pv_kw=pv_kw,
            ev=EvLive(plugged=True, power_kw=real_kw, max_kw=11.0)))
    return _run(tracker, samples)[:3], tracker


def test_plug_in_charges_at_once_at_full_power() -> None:
    (first, second, third), _ = _car_run(PLUG_IN)
    assert first.uncontrolled_ev_kwh == pytest.approx(11.0)
    assert second.uncontrolled_ev_kwh == pytest.approx(0.0)
    # The car pays the plug-in hour; the saving is booked when the real car has charged too.
    assert first.saving == pytest.approx(0.0, abs=1e-9)
    assert third.ev_saving == pytest.approx(11.0 * (0.40 - 0.20))


def test_last_moment_charges_in_the_last_hour_only() -> None:
    (first, second, third), _ = _car_run(LAST_MOMENT, site_kw=-2.0, stored=10.0, pv_kw=2.0)
    assert (first.uncontrolled_ev_kwh, second.uncontrolled_ev_kwh) == (0.0, 0.0)
    assert third.uncontrolled_ev_kwh == pytest.approx(11.0)


def test_pv_surplus_takes_what_the_full_battery_leaves_then_the_last_moment() -> None:
    # 2 kW surplus, battery full: the car gets it; the rest in the last hour.
    (first, second, third), _ = _car_run(PV_SURPLUS, site_kw=-2.0, stored=10.0, pv_kw=2.0)
    assert first.uncontrolled_ev_kwh == pytest.approx(2.0)
    assert second.uncontrolled_ev_kwh == pytest.approx(2.0)
    assert third.uncontrolled_ev_kwh == pytest.approx(7.0)


def test_pv_surplus_after_or_before_the_battery() -> None:
    # 2 kW surplus, battery empty (4 kW charge power): it takes all of it …
    (first, _, _), _ = _car_run(PV_SURPLUS, site_kw=-2.0, pv_kw=2.0)
    assert first.uncontrolled_ev_kwh == pytest.approx(0.0)
    assert first.uncontrolled_battery_kwh == pytest.approx(2.0)
    # … unless the car comes first.
    (first, _, _), _ = _car_run(PV_CAR_FIRST, site_kw=-2.0, pv_kw=2.0)
    assert first.uncontrolled_ev_kwh == pytest.approx(2.0)
    assert first.uncontrolled_battery_kwh == pytest.approx(0.0)


def test_min_pv_charges_with_the_lowest_power_without_surplus() -> None:
    (first, second, third), _ = _car_run(MIN_PV)
    assert first.uncontrolled_ev_kwh == pytest.approx(2.0)
    assert second.uncontrolled_ev_kwh == pytest.approx(2.0)
    assert third.uncontrolled_ev_kwh == pytest.approx(7.0)
    # With more surplus than the lowest power it follows the surplus.
    (first, _, _), _ = _car_run(MIN_PV, site_kw=-3.0, stored=10.0, pv_kw=3.0)
    assert first.uncontrolled_ev_kwh == pytest.approx(3.0)


def test_start_at_waits_for_its_time() -> None:
    local = T0.astimezone(site_zone())
    start = (local + timedelta(hours=1)).replace(second=0, microsecond=0)
    base = ChargerBaseline(START_AT, start_minute=start.hour * 60 + start.minute)
    (first, second, third), _ = _car_run(START_AT, baseline=base)
    assert first.uncontrolled_ev_kwh == pytest.approx(0.0, abs=0.2)
    assert second.uncontrolled_ev_kwh == pytest.approx(11.0, abs=0.2)
    assert first.uncontrolled_ev_kwh + second.uncontrolled_ev_kwh + third.uncontrolled_ev_kwh == pytest.approx(11.0)


@pytest.mark.parametrize("profile", CHARGER_BASELINES)
def test_every_profile_reaches_the_target_by_the_deadline(profile: str) -> None:
    slots, _ = _car_run(profile, site_kw=-1.0, pv_kw=1.0)
    assert sum(s.uncontrolled_ev_kwh for s in slots) == pytest.approx(11.0)
    assert sum(s.real_ev_kwh for s in slots) == pytest.approx(11.0)


def test_car_without_a_plan_follows_the_real_car_whatever_the_profile() -> None:
    tracker = SavingsTracker([BAT], step_minutes=60, chargers={"cp": ChargerBaseline(PLUG_IN)})
    live = EvLive(plugged=True, power_kw=3.0, max_kw=11.0)
    (slot,) = _run(tracker, [_sample(m, 3.0, ev=live) for m in range(62)])[:1]
    assert slot.uncontrolled_ev_kwh == pytest.approx(slot.real_ev_kwh)
    assert slot.ev_saving == pytest.approx(0.0, abs=1e-9)


def test_start_time_and_plug_in() -> None:
    def at(day: int, hour: int, minute: int = 0) -> datetime:
        return datetime(2026, 11, day, hour, minute, tzinfo=site_zone())

    base = ChargerBaseline(START_AT, start_minute=22 * 60)
    plugged = at(20, 18)
    assert base.started(at(20, 21), plugged) is False
    assert base.started(at(20, 22, 30), plugged) is True
    assert base.started(at(21, 1), plugged) is True          # still that night's start
    assert base.started(at(21, 15), plugged) is True         # once started, it stays
    # Plugged in during the timer's night: starts at once.
    assert base.started(at(20, 23, 5), at(20, 23)) is True
    # Plugged in the next morning: waits for the evening.
    assert base.started(at(21, 9), at(21, 8)) is False
    assert base.started(at(21, 22, 1), at(21, 8)) is True


# ── Settings ─────────────────────────────────────────────────────────────────


def test_time_of_day() -> None:
    assert parse_time_of_day("22:00") == 22 * 60
    assert parse_time_of_day("6:30") == 6 * 60 + 30
    assert parse_time_of_day(1320) == 1320          # YAML reads an unquoted 22:00 as 1320
    for bad in ("24:00", "22", "aa:bb", True, None, 5000):
        assert parse_time_of_day(bad) is None


def _devices(charger: dict, battery: dict | None = None) -> dict:
    return parse_devices({
        "wallbox": {"category": "charger", "type": "openwb_mqtt", "chargepoint_id": 1,
                    "params": charger},
        "sma": {"category": "battery", "type": "modbus", "profile": "sma_sunny_boy_storage",
                "host": "192.0.2.10",
                "params": {"capacity_kwh": 7.4, "max_charge_kw": 3.0, "max_discharge_kw": 3.0,
                           **(battery or {})}},
    })


def test_charger_baseline_settings_are_validated() -> None:
    validate_plugins(_devices({"baseline": "start_at", "baseline_start": "21:30"}))
    with pytest.raises(DeviceConfigError):
        validate_plugins(_devices({"baseline": "whenever"}))
    with pytest.raises(DeviceConfigError):
        validate_plugins(_devices({"baseline": "start_at", "baseline_start": "late"}))


def test_sma_profile_regulates_at_the_grid_connection_unless_the_entry_says_otherwise() -> None:
    (sc,) = storage_constraints(_devices({}), plugin_registry.param_defaults)
    assert sc.own_meter == "grid_connection"
    (sc,) = storage_constraints(_devices({}, {"own_meter": "zone"}), plugin_registry.param_defaults)
    assert sc.own_meter == "zone"
