"""Tests for the savings accounting (core/savings/) and its persistence.

Real house vs. a simulated uncontrolled house, ledger on both sides (#82).
Batteries here are lossless (η = 1) so the numbers can be checked by hand.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from nornwatt.assets.fleet import VehicleFleet
from nornwatt.core.device_model import DeviceCategory, DeviceSpec
from nornwatt.core.learning.thermal_model import ThermalModel
from nornwatt.core.models import (
    DeviceState,
    StorageConstraints,
    ThresholdConstraints,
)
from nornwatt.core.power_charge import MonthlyPeak, PowerCharges, PowerThreshold
from nornwatt.core.regional import site_zone
from nornwatt.core.savings import (
    PLUG_IN,
    ChargerBaseline,
    DeviceLive,
    EvLive,
    Ledger,
    LiveSample,
    SavingsSlot,
    SavingsState,
    SavingsTracker,
    SlotCorrection,
    day_ahead_window_end,
    settle,
)
from nornwatt.mqtt.savings_entities import _savings_discovery_configs
from nornwatt.storage.sqlite import SqliteStorageBackend

T0 = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)
BAT = StorageConstraints(
    device_id="bat", capacity_kwh=10.0, max_charge_kw=4.0, max_discharge_kw=4.0,
    charge_efficiency=1.0, discharge_efficiency=1.0, min_soc_pct=10.0,
)
MIN = 1.0  # BAT's minimum stored energy (kWh)


def _sample(
    minutes: float,
    site_kw: float,
    *,
    storage_kw: float = 0.0,
    stored: float = MIN,
    basis: float = 0.20,
    price: float = 0.30,
    ev: EvLive | None = None,
    secondary: list[tuple[float, float]] | None = None,
) -> LiveSample:
    return LiveSample(
        timestamp=T0 + timedelta(minutes=minutes),
        site_net_kw=site_kw,
        storage_kw={"bat": storage_kw},
        stored_kwh={"bat": stored},
        ev={"cp": ev} if ev else {},
        secondary=secondary or [],
        import_price=price,
        export_price=0.08,
        cost_basis={"bat": basis},
    )


def _run(tracker: SavingsTracker, samples: list[LiveSample]) -> list[SavingsSlot]:
    slots: list[SavingsSlot] = []
    for s in samples:
        slots += tracker.tick(s)
    return slots


class TestSettle:
    def test_import_and_export(self) -> None:
        assert settle(2.0, [], 0.30, 0.08) == pytest.approx(0.60)
        assert settle(-2.0, [], 0.30, 0.08) == pytest.approx(-0.16)

    def test_surplus_feeds_separately_billed_load_before_export(self) -> None:
        # 3 kWh surplus, heat pump needs 1 kWh at 0.18 → 2 kWh exported.
        assert settle(-3.0, [(1.0, 0.18)], 0.30, 0.08) == pytest.approx(-0.16)


class TestLedger:
    def test_average_cost_and_resize(self) -> None:
        led = Ledger(1.0, 0.20)
        led.add(4.0, 0.80)
        assert led.cost_per_kwh == pytest.approx(0.20)
        assert led.take(1.0) == pytest.approx(0.20)
        led.add(1.0, 0.40)  # 4 kWh at 0.80 + 1 kWh at 0.40
        assert led.cost_per_kwh == pytest.approx(0.24)
        led.resize(2.0)  # housekeeping keeps the average cost
        assert led.value_eur == pytest.approx(0.48)

    def test_follow_keeps_the_value_within_the_band(self) -> None:
        led = Ledger(5.0, 1.00)
        assert led.follow(4.9, band_kwh=0.2) == 0.0      # a reading step
        assert led.follow(5.1, band_kwh=0.2) == 0.0
        assert (led.stored_kwh, led.value_eur) == (5.1, 1.00)
        assert led.drift_kwh == pytest.approx(0.1)

    def test_follow_drops_what_the_model_does_not_explain_at_the_average_cost(self) -> None:
        led = Ledger(5.0, 1.00)                           # 0.20 €/kWh
        assert led.follow(4.0, band_kwh=0.2) == pytest.approx(-0.20)
        assert led.cost_per_kwh == pytest.approx(0.20)
        assert led.drift_kwh == 0.0
        assert led.follow(4.5, band_kwh=0.2) == pytest.approx(0.10)   # a SoC jump up
        assert led.cost_per_kwh == pytest.approx(0.20)

    def test_state_saved_before_the_drift_was_tracked_is_read(self) -> None:
        state = SavingsState(real={"bat": Ledger(2.0, 0.5)})
        data = json.loads(json.dumps(state.to_dict()))
        del data["real"]["bat"]["drift_kwh"]
        assert SavingsState.from_dict(data).real["bat"] == Ledger(2.0, 0.5)


class TestBatteries:
    def test_idle_house_saves_nothing(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        (slot,) = _run(tracker, [_sample(m, 1.0) for m in range(0, 62)])
        assert slot.hours == pytest.approx(1.0)
        assert slot.real_cost == pytest.approx(0.30)
        assert slot.saving == pytest.approx(0.0, abs=1e-9)

    def test_same_self_consumption_as_uncontrolled_saves_nothing(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        # The real battery covers the 1 kW load, as the uncontrolled one does.
        samples = [_sample(m, 0.0, storage_kw=-1.0, stored=5.0 - m / 60) for m in range(0, 62)]
        (slot, ) = _run(tracker, samples)[:1]
        assert slot.real_cost == pytest.approx(0.20, abs=1e-3)  # 1 kWh at its 0.20 basis
        assert slot.saving == pytest.approx(0.0, abs=1e-6)

    def test_night_charge_saves_nothing_then_the_peak_use_saves_the_spread(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        # Hour 1 at 0.20: 1 kW load, the real battery charges 4 kW from the grid.
        night = [
            _sample(m, 5.0, storage_kw=4.0, stored=MIN + 4.0 * m / 60, price=0.20)
            for m in range(0, 61)
        ]
        # Hour 2 at 0.40: the real battery covers the 1 kW load.
        peak = [
            _sample(60 + m, 0.0, storage_kw=-1.0, stored=5.0 - m / 60, price=0.40)
            for m in range(1, 62)
        ]
        first, second = _run(tracker, night + peak)[:2]
        assert first.real_bill == pytest.approx(1.0)        # 5 kWh at 0.20 …
        assert first.real_cost == pytest.approx(0.20)       # … 4 of them into the ledger
        assert first.saving == pytest.approx(0.0, abs=1e-9)
        assert second.real_cost == pytest.approx(0.20)      # 1 kWh at the 0.20 ledger cost
        assert second.uncontrolled_cost == pytest.approx(0.40)
        assert second.saving == pytest.approx(0.20)
        # What the batteries did, for the per-slot chart.
        assert first.real_battery_kwh == pytest.approx(4.0)
        assert first.uncontrolled_battery_kwh == pytest.approx(0.0)
        assert first.real_stored["bat"] == pytest.approx(5.0)
        assert first.uncontrolled_stored["bat"] == pytest.approx(MIN)
        # … and both ledgers, to value the saving still stored.
        assert first.real_stored_value["bat"] == pytest.approx(0.20 + 0.80)
        assert first.uncontrolled_stored_value["bat"] == pytest.approx(0.20)
        assert first.import_price == pytest.approx(0.20)
        assert second.real_battery_kwh == pytest.approx(-1.0)

    def test_uncontrolled_battery_stores_pv_and_uses_it_later(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        # Hour 1: 2 kW PV surplus; the real battery stays idle and the house exports.
        sunny = [_sample(m, -2.0) for m in range(0, 61)]
        # Hour 2 at 0.40: 1 kW load, the real house imports it.
        evening = [_sample(60 + m, 1.0, price=0.40) for m in range(1, 62)]
        first, second = _run(tracker, sunny + evening)[:2]
        # Storing PV costs the feed-in it gives up — no saving or loss yet.
        assert first.saving == pytest.approx(0.0, abs=1e-9)
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN + 2.0 - 1.0, abs=0.02)
        # Uncontrolled: 1 kWh from a ledger of 1 kWh at 0.20 + 2 kWh at 0.08.
        assert second.uncontrolled_cost == pytest.approx(0.36 / 3, abs=1e-6)
        assert second.saving == pytest.approx(0.12 - 0.40, abs=1e-6)

    def test_uncontrolled_battery_runs_on_the_learned_efficiency(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        assert tracker.batteries == [BAT]
        learned = BAT.model_copy(update={"charge_efficiency": 0.8, "discharge_efficiency": 0.8})
        tracker.set_batteries([learned])
        # 2 kWh PV surplus: 1.6 kWh arrive in the uncontrolled battery.
        _run(tracker, [_sample(m, -2.0) for m in range(62)])
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN + 1.6, abs=0.03)

    def test_uncontrolled_battery_loses_its_self_consumption_like_the_real_one(self) -> None:
        """No load, both batteries idle at 5 kWh; the real one's SoC falls by its 50 W
        draw.  Without the draw in the simulation the uncontrolled house would
        keep 0.05 kWh more per hour, and use it later at the import price."""
        drained = BAT.model_copy(update={"self_consumption_w": 50.0})
        tracker = SavingsTracker([drained], step_minutes=60)
        samples = [_sample(m, 0.0, stored=5.0 - 0.05 * m / 60) for m in range(61)]
        _run(tracker, samples)
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(5.0 - 0.05, abs=1e-3)
        assert tracker.state.real["bat"].stored_kwh == pytest.approx(5.0 - 0.05, abs=1e-3)
        # The value stays in both ledgers (the lost kWh's cost goes with the rest).
        assert tracker.state.unc["bat"].value_eur == pytest.approx(
            tracker.state.real["bat"].value_eur)

    def test_without_self_consumption_the_uncontrolled_battery_keeps_its_energy(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        _run(tracker, [_sample(m, 0.0, stored=5.0 - 0.05 * m / 60) for m in range(61)])
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(5.0, abs=1e-6)

    def test_battery_on_the_grid_point_meter_only_gets_surplus_left_there(self) -> None:
        """2 kWh household surplus while the heat pump draws 1.5 kWh: the
        SMA-like battery sees only 0.5 kWh, the other one the full surplus."""
        sma = BAT.model_copy(update={"own_meter": "grid_connection"})
        for bat, stored in ((sma, MIN + 0.5), (BAT, MIN + 2.0)):
            tracker = SavingsTracker([bat], step_minutes=60)
            _run(tracker, [_sample(m, -2.0 + 1.5, secondary=[(1.5, 0.18)]) for m in range(62)])
            assert tracker.state.unc["bat"].stored_kwh == pytest.approx(stored, abs=0.05)

    def test_negative_household_reading_without_pv_is_not_stored(self) -> None:
        """Grid meter and wallbox sampled at different moments can make the
        household look like it exports at night — that is no PV surplus."""
        tracker = SavingsTracker([BAT], step_minutes=60)
        samples = [
            LiveSample(**{**_sample(m, -0.5).__dict__, "pv_kw": 0.0}) for m in range(0, 62)
        ]
        _run(tracker, samples)
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN)
        # With measured PV the surplus is stored as before, up to the PV.
        tracker = SavingsTracker([BAT], step_minutes=60)
        samples = [
            LiveSample(**{**_sample(m, -0.5).__dict__, "pv_kw": 0.3}) for m in range(0, 62)
        ]
        _run(tracker, samples)
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN + 0.3 * 61 / 60)

    def test_uncontrolled_battery_does_not_cover_the_separately_billed_load(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        hp = [(1.0, 0.18)]  # heat pump 1 kW on its own tariff
        samples = [_sample(m, 1.0, stored=5.0, secondary=hp) for m in range(0, 62)]
        (slot,) = _run(tracker, samples)[:1]
        assert slot.real_cost == pytest.approx(0.18)
        assert slot.uncontrolled_cost == pytest.approx(0.18)

    def test_standby_draw_is_household_load_in_both_houses(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        samples = [_sample(m, 1.028, storage_kw=0.028) for m in range(0, 62)]
        (slot,) = _run(tracker, samples)[:1]
        assert slot.real_bill == pytest.approx(slot.uncontrolled_bill)
        assert slot.saving == pytest.approx(0.0, abs=1e-9)

    def test_forced_recharge_below_min_soc_is_mirrored(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        # Sagged to 0.8 kWh (min 1.0); the inverter recharges at 0.4 kW.
        samples = [
            _sample(m, 0.4, storage_kw=0.4, stored=0.8 + 0.4 * m / 60, price=0.37)
            for m in range(0, 31)
        ] + [_sample(30 + m, 0.0, stored=1.0, price=0.37) for m in range(1, 32)]
        (slot,) = _run(tracker, samples)[:1]
        assert slot.saving == pytest.approx(0.0, abs=1e-9)
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(1.0, abs=1e-6)


class TestLossesBeyondTheModel:
    """What the SoC readings show beyond the modelled flows is in neither
    house (live case: the Zendure of 2026-12-05 to 12-07, the SMA at 10 %)."""

    def test_a_battery_storing_less_than_modelled_keeps_its_purchase_cost(self) -> None:
        """4 kWh charged at 0.20, of which the SoC shows 3: the kWh that are
        there cost 0.20 each, not 0.25 (up to the band's 0.2 kWh stay uncorrected)."""
        tracker = SavingsTracker([BAT], step_minutes=60)
        _run(tracker, [
            _sample(m, 5.0, storage_kw=4.0, stored=MIN + 3.0 * m / 60, price=0.20, basis=0.20)
            for m in range(61)
        ])
        assert tracker.state.real["bat"].stored_kwh == pytest.approx(MIN + 3.0)
        assert tracker.state.real["bat"].cost_per_kwh == pytest.approx(0.20, abs=0.012)

    def test_readings_in_steps_of_one_percent_do_not_lose_the_purchase_cost(self) -> None:
        """Charging 4 kWh at 0.40 into 1 kWh at 0.20 with a SoC in 1 % steps:
        the average is the one of the energies, (0.2 + 1.6) / 5."""
        tracker = SavingsTracker([BAT], step_minutes=60)
        _run(tracker, [
            _sample(m, 5.0, storage_kw=4.0, stored=round(MIN + 4.0 * m / 60, 1), price=0.40)
            for m in range(61)
        ])
        assert tracker.state.real["bat"].cost_per_kwh == pytest.approx(0.36, abs=0.005)

    def test_self_consumption_at_the_minimum_does_not_pile_up_in_the_ledger(self) -> None:
        """A day at the minimum SoC, the inverter topping up what the battery's
        50 W take: both houses pay the top-ups as they happen and the ledger
        still says what a kWh cost."""
        drained = BAT.model_copy(update={"self_consumption_w": 50.0, "standby_w": 0.0})
        tracker = SavingsTracker([drained], step_minutes=60)
        below = MIN - 0.01   # the inverter recharges below the minimum (mirrored)
        slots = _run(tracker, [
            _sample(m, 1.05, storage_kw=0.05, stored=below, price=0.30, basis=0.30)
            for m in range(24 * 60 + 2)
        ])
        for house in (tracker.state.real, tracker.state.unc):
            assert house["bat"].cost_per_kwh == pytest.approx(0.30, abs=0.01)
        assert sum(s.saving for s in slots) == pytest.approx(0.0, abs=1e-6)
        # 1 kWh load + 0.05 kWh top-up per hour, paid in the hour.
        assert slots[5].real_cost == pytest.approx(1.05 * 0.30, abs=0.002)

    def test_top_of_a_calibration_charge_costs_both_houses_the_same(self) -> None:
        """Both batteries full; the real one draws 1.2 kW for an hour on its
        own and stores nothing.  The uncontrolled battery would do the same."""
        full = 10.0
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 1.0, stored=full))
        samples = [
            LiveSample(
                timestamp=T0 + timedelta(minutes=m), site_net_kw=2.2, storage_kw={"bat": 1.2},
                stored_kwh={"bat": full}, ev={}, secondary=[], import_price=0.50,
                export_price=0.08, cost_basis={"bat": 0.20}, forced_charge=frozenset({"bat"}),
            )
            for m in range(1, 62)
        ]
        (slot,) = _run(tracker, samples)[:1]
        assert slot.uncontrolled_bill == pytest.approx(slot.real_bill)
        assert slot.real_bill == pytest.approx(2.2 * 0.50, abs=0.02)
        assert slot.saving == pytest.approx(0.0, abs=1e-6)
        real, unc = tracker.state.real["bat"], tracker.state.unc["bat"]
        assert real.stored_kwh == unc.stored_kwh == pytest.approx(full)
        # The lost energy left both ledgers at their average cost.
        assert real.cost_per_kwh == pytest.approx(unc.cost_per_kwh, abs=0.005)
        assert real.cost_per_kwh < 0.25


class TestCars:
    def _plugged(self, kw: float) -> EvLive:
        return EvLive(plugged=True, power_kw=kw, max_kw=11.0)

    def test_uncontrolled_car_charges_as_late_as_possible(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 0.0, ev=self._plugged(0.0)))
        tracker.set_ev_goal("cp", 11.0, T0 + timedelta(hours=3))

        def price(m: int) -> float:
            return 0.20 if m <= 60 else 0.30 if m <= 120 else 0.40

        # The real car charges its 11 kWh in the first, cheapest hour.
        samples = [
            _sample(m, 11.0 if m <= 60 else 0.0, price=price(m),
                    ev=self._plugged(11.0 if m <= 60 else 0.0))
            for m in range(1, 182)
        ]
        first, second, third = _run(tracker, samples)[:3]
        # Charged energy is held until the uncontrolled car charges it too.
        assert first.real_bill == pytest.approx(2.20)
        assert first.saving == pytest.approx(0.0, abs=1e-9)
        assert second.saving == pytest.approx(0.0, abs=1e-9)
        # The uncontrolled car charges in the last hour before the deadline.
        assert third.uncontrolled_bill == pytest.approx(4.40)
        assert third.saving == pytest.approx(11.0 * (0.40 - 0.20))
        assert third.ev_saving == pytest.approx(third.saving)

    def test_energy_unmatched_at_unplug_is_neutral(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 0.0, ev=self._plugged(0.0)))
        tracker.set_ev_goal("cp", 2.0, T0 + timedelta(hours=10))
        samples = [_sample(m, 2.0, ev=self._plugged(2.0)) for m in range(1, 61)]
        samples += [_sample(60 + m, 0.0, ev=EvLive(False, 0.0, 11.0)) for m in range(1, 62)]
        first, second = _run(tracker, samples)[:2]
        assert first.real_bill == pytest.approx(0.60)
        assert first.saving == pytest.approx(0.0, abs=1e-9)
        assert second.saving == pytest.approx(0.0, abs=1e-9)
        assert tracker.state.evs == {}

    def _charge_then_unplug(self, unplug_minute: int, deadline_h: float):
        """Real car charges 11 kWh in the first hour (0.20), then waits
        (0.30) and is unplugged at *unplug_minute*."""
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 0.0, ev=self._plugged(0.0)))
        tracker.set_ev_goal("cp", 11.0, T0 + timedelta(hours=deadline_h))
        samples = [
            _sample(m, 11.0 if m <= 60 else 0.0, price=0.20 if m <= 60 else 0.30,
                    ev=self._plugged(11.0 if m <= 60 else 0.0))
            for m in range(1, unplug_minute)
        ] + [
            _sample(m, 0.0, price=0.30, ev=EvLive(False, 0.0, 11.0))
            for m in range(unplug_minute, unplug_minute + 62)
        ]
        return tracker, _run(tracker, samples)

    def test_early_unplug_recalculates_the_uncontrolled_car_back_from_unplug(self) -> None:
        # Unplugged at 02:00 with the deadline at 06:00: the uncontrolled car
        # would have charged the 11 kWh in the hour before unplugging (0.30).
        tracker, slots = self._charge_then_unplug(121, deadline_h=6)
        (corr,) = tracker.pop_corrections()
        assert corr == SlotCorrection(
            start=T0 + timedelta(hours=1), uncontrolled_ev_kwh=pytest.approx(11.0),
            uncontrolled_cost=pytest.approx(3.30), real_cost=pytest.approx(2.20),
            component="cp",
        )
        assert corr.ev_saving == pytest.approx(11.0 * (0.30 - 0.20))
        assert tracker.pop_corrections() == []
        assert tracker.state.evs == {}

    def test_early_unplug_fills_the_open_slot_and_earlier_ones(self) -> None:
        # Unplugged at 01:40: 40 min (7.33 kWh) in the open slot at 0.30,
        # the remaining 3.67 kWh in 00:40–01:00 at 0.20.
        tracker, slots = self._charge_then_unplug(101, deadline_h=6)
        (corr,) = tracker.pop_corrections()
        assert corr.start == T0
        assert corr.uncontrolled_ev_kwh == pytest.approx(11.0 / 3)
        assert corr.ev_saving == pytest.approx(0.0, abs=1e-9)
        second = slots[1]
        assert second.start == T0 + timedelta(hours=1)
        assert second.uncontrolled_ev_kwh == pytest.approx(11.0 * 2 / 3)
        assert second.ev_saving == pytest.approx(11.0 * 2 / 3 * (0.30 - 0.20))

    def test_unplug_after_the_deadline_stays_neutral(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 0.0, ev=self._plugged(0.0)))
        tracker.set_ev_goal("cp", 11.0, T0 + timedelta(minutes=30))
        samples = [_sample(m, 0.0, ev=self._plugged(0.0)) for m in range(1, 60)]
        samples += [_sample(60 + m, 0.0, ev=EvLive(False, 0.0, 11.0)) for m in range(0, 3)]
        _run(tracker, samples)
        assert tracker.pop_corrections() == []

    def test_uncontrolled_battery_discharges_into_the_car(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        # No charge plan: the uncontrolled car charges like the real one.
        # The real battery holds 5 kWh; the uncontrolled one covers the car.
        samples = [
            _sample(m, 2.0, stored=5.0, price=0.40, ev=self._plugged(2.0)) for m in range(0, 62)
        ]
        (slot,) = _run(tracker, samples)[:1]
        assert slot.real_cost == pytest.approx(0.80)          # 2 kWh at 0.40
        assert slot.uncontrolled_cost == pytest.approx(0.40)  # 2 kWh at the 0.20 ledger cost
        assert slot.ev_saving == pytest.approx(-0.40)


COOLER = ThresholdConstraints(
    device_id="cooler", bottom_threshold=18.0, top_threshold=20.0, unit="°C",
    direction="reduces", rated_power_kw=1.0, active_rate_per_h=2.0, drift_rate_per_h=1.0,
)


class TestThresholdDevices:
    def _sample(self, m: int, on: bool, price: float, value: float = 19.5) -> LiveSample:
        base = _sample(m, 1.0 if on else 0.0, price=price)
        return LiveSample(**{**base.__dict__, "devices": {"cooler": DeviceLive(1.0 if on else 0.0, value)}})

    def test_planner_running_early_and_cheap_saves_against_the_thermostat(self) -> None:
        # Real: the planner runs the cooler for the first 30 min at 0.10.
        # Uncontrolled: from 19.5 °C it drifts +1 °C/h, hits 20 °C after
        # 30 min and runs (net −2 °C/h) at 0.30 until 18 °C.  The measured
        # value is held constant, so the matching is checked without neutral
        # holding's head start (see test_savings_held.py for that).
        tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER])
        tracker.neutral = False
        samples = [self._sample(m, on=m <= 30, price=0.10 if m <= 30 else 0.30) for m in range(0, 122)]
        slots = _run(tracker, samples)
        total = sum(s.saving for s in slots)
        dev = sum(s.components.get("cooler", 0.0) for s in slots)
        # 0.5 kWh matched: real paid 0.10, the thermostat 0.30.
        assert dev == pytest.approx(0.5 * (0.30 - 0.10), abs=0.01)
        assert total == pytest.approx(sum(sum(s.components.values()) for s in slots))
        first = slots[0]
        assert first.devices["cooler"]["real_kwh"] == pytest.approx(0.5, abs=0.02)
        assert first.devices["cooler"]["unc_kwh"] == pytest.approx(0.5, abs=0.02)
        assert first.devices["cooler"]["unc_value"] is not None

    def test_thermostat_respects_min_runtime(self) -> None:
        cooler = COOLER.model_copy(update={"min_runtime_h": 1.0})
        tracker = SavingsTracker([BAT], step_minutes=60, devices=[cooler])
        tracker.tick(self._sample(0, on=False, price=0.3, value=20.0))
        for m in range(1, 50):
            tracker.tick(self._sample(m, on=False, price=0.3))
        # Running since minute 0; 18 °C is reached after ~60 min at −2 °C/h,
        # but not before the 1 h minimum either way — still on at 49 min.
        assert tracker.state.devices["cooler"].running

    def test_a_start_pays_the_start_up_loss(self) -> None:
        # From 20 °C the thermostat runs until 18 °C: 2 °C at −2 °C/h net is
        # 60 minutes.  A start that loses 6 minutes of running drifts on
        # (+1 °C/h) to 20.1 °C first, then needs 63 minutes: 69 minutes of
        # running (1.15 kWh at 1 kW) for the same 2 °C.
        def run_minutes(model: ThermalModel) -> int:
            tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER])
            tracker.set_thermal_model("cooler", model)
            tracker.tick(self._sample(0, on=False, price=0.3, value=20.0))
            tracker.tick(self._sample(1, on=False, price=0.3, value=20.0))
            m = 2
            while tracker.state.devices["cooler"].running and m < 120:
                tracker.tick(self._sample(m, on=False, price=0.3))
                m += 1
            return m - 1

        plain = ThermalModel.from_constraints(COOLER)
        lossy = ThermalModel(offset=plain.offset, gains=plain.gains,
                             dead_time_h={"cool": 0.1}, coast_h={"cool": 0.0})
        assert run_minutes(plain) == pytest.approx(60, abs=1)
        assert run_minutes(lossy) == pytest.approx(69, abs=1)

    def test_the_thermostat_drifts_faster_the_colder_the_tank(self) -> None:
        # Off at 18 °C: a constant +1 °C/h reaches the 20 °C top after
        # 120 minutes.  Relaxing towards 22 °C at 0.5/h (+2 °C/h at 18 °C,
        # +1 at 20 °C) it takes ln(4/2)/0.5 h = 83 minutes.
        def minutes_to_start(model: ThermalModel) -> int:
            tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER])
            tracker.set_thermal_model("cooler", model)
            tracker.tick(self._sample(0, on=False, price=0.3, value=18.0))
            m = 1
            while not getattr(tracker.state.devices.get("cooler"), "running", False) and m < 180:
                tracker.tick(self._sample(m, on=False, price=0.3, value=18.0))
                m += 1
            return m - 1

        plain = ThermalModel.from_constraints(COOLER)
        relaxing = ThermalModel(offset=0.0, gains=plain.gains, a=0.5, form="equilibrium",
                                equilibrium=22.0)
        # (+2 minutes each: the first sample only primes, the thermostat
        # switches on the sample after the crossing.)
        assert minutes_to_start(plain) == pytest.approx(122, abs=1)
        assert minutes_to_start(relaxing) == pytest.approx(85, abs=1)

    def test_no_routine_resync(self) -> None:
        # The simulated thermostat keeps running on its own, however long
        # since the last resync: no daily jump to the measured value.
        tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER])
        for m in range(20):
            tracker.tick(self._sample(m, on=True, price=0.3))
        sim = tracker.state.devices["cooler"]
        sim.last_resync = (T0 - timedelta(days=2)).isoformat()
        simulated = sim.value
        tracker.tick(self._sample(20, on=False, price=0.3, value=18.7))
        assert sim.value != pytest.approx(18.7)
        assert sim.value == pytest.approx(simulated + 1.0 / 60, abs=1e-6)  # drifts +1 °C/h
        assert sim.real_queue  # the real house's energy is still waiting

    def test_resync_after_gap_books_the_value_difference(self) -> None:
        # The real cooler runs 20 min at 0.30 while the thermostat waits.
        # After a 2 h gap the thermostat is set to the measured 18.7 °C; it is
        # behind by (simulated − 18.7) °C, which is that many hours of running
        # (/ gain) at 1 kW for the uncontrolled house, at the price of then.
        # Plain matching: the measured values do not follow the real cooler.
        tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER])
        tracker.neutral = False
        for m in range(21):
            tracker.tick(self._sample(m, on=True, price=0.3))
        sim = tracker.state.devices["cooler"]
        real_kwh = sim.real_kwh
        simulated = sim.value
        gain = tracker._thermal["cooler"][0].gains["cool"]
        tracker.tick(self._sample(140, on=False, price=0.5, value=18.7))
        assert sim.value == pytest.approx(18.7)
        owed_kwh = (18.7 - simulated) / gain * COOLER.rated_power_kw
        assert owed_kwh > 0
        matched = min(owed_kwh, real_kwh)
        assert sim.pending_eur == pytest.approx([matched * 0.3, matched * 0.5])
        # Booked with the next slot, which is marked as resynced.
        slots = _run(tracker, [self._sample(m, on=False, price=0.5, value=18.7)
                               for m in range(141, 250)])
        assert slots[0].components["cooler"] == pytest.approx(matched * (0.5 - 0.3))
        assert slots[0].devices["cooler"]["resync"] is True
        assert len(slots) == 2 and "resync" not in slots[1].devices["cooler"]

    def test_device_energy_is_ordinary_load_before_batteries_charge(self) -> None:
        # 1 kW PV surplus while the uncontrolled cooler runs (1 kW): the
        # uncontrolled battery gets nothing.
        tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER])
        for m in range(0, 30):
            base = _sample(m, -1.0, stored=5.0)
            tracker.tick(LiveSample(**{**base.__dict__, "devices": {"cooler": DeviceLive(0.0, 20.0)}}))
        assert tracker.state.devices["cooler"].running
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(5.0, abs=1e-6)


class TestHousekeeping:
    def test_no_resync_by_the_calendar(self) -> None:
        # The real battery holds energy the uncontrolled one does not have
        # (bought cheaply at night, say).  However long ago the last resync
        # was, the uncontrolled house is not handed that energy.
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 1.0, stored=5.0))
        tracker.state.unc["bat"] = Ledger(MIN, 0.1)
        tracker.state.last_resync["bat"] = (T0 - timedelta(days=30)).isoformat()
        tracker.tick(_sample(1, 1.0, stored=5.0))
        tracker.tick(_sample(2, 1.0, stored=5.0))
        assert tracker.state.unc["bat"].stored_kwh < 5.0 - 1.0

    def test_resync_takes_over_the_real_cost(self) -> None:
        # Both idle near empty; the uncontrolled battery's remainder was
        # bought dear.  After the resync both hold their minimum at the same
        # cost, so the next refill is not valued at the remainder's price.
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 1.0, stored=MIN))
        real = tracker.state.real["bat"]
        tracker.state.unc["bat"] = Ledger(MIN + 0.1, (MIN + 0.1) * 0.60)
        tracker.tick(_sample(1, 0.0, stored=MIN + 0.05))
        unc = tracker.state.unc["bat"]
        assert unc.stored_kwh == pytest.approx(real.stored_kwh)
        assert unc.value_eur == pytest.approx(real.value_eur)
        assert unc.cost_per_kwh < 0.60

    def test_both_empty_is_a_resync_point(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 1.0, stored=MIN))
        tracker.state.unc["bat"].resize(MIN + 0.1)
        tracker.tick(_sample(1, 0.0, stored=MIN + 0.05))  # both idle near empty
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN + 0.05)

    def test_empty_resync_never_takes_the_uncontrolled_battery_below_its_minimum(
        self,
    ) -> None:
        # The real battery reads below its minimum; the uncontrolled one goes
        # to its minimum (where it rests), at the real ledger's cost per kWh.
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 1.0, stored=MIN, basis=0.25))
        tracker.state.unc["bat"] = Ledger(MIN + 0.1, (MIN + 0.1) * 0.60)
        tracker.tick(_sample(1, 0.0, stored=MIN - 0.05))
        unc, real = tracker.state.unc["bat"], tracker.state.real["bat"]
        assert unc.stored_kwh == pytest.approx(MIN)
        assert unc.cost_per_kwh == pytest.approx(real.cost_per_kwh)

    def test_real_battery_resting_inside_the_band_does_not_refill_the_uncontrolled_one(
        self,
    ) -> None:
        # The real battery rests a little above its minimum (a Zendure that
        # stops at 6 % with a 5 % minimum) while the house draws 0.5 kW all
        # night.  The uncontrolled battery uses the 0.1 kWh it has above its
        # minimum once; resyncing it to the real one each time it runs down
        # would let it cover the load for hours from a battery that never
        # empties.
        rest = MIN + 0.1
        tracker = SavingsTracker([BAT], step_minutes=60)
        slots = _run(tracker, [_sample(m, 0.5, stored=rest) for m in range(6 * 60 + 1)])
        unc_out = -sum(s.uncontrolled_battery_kwh for s in slots)
        assert unc_out == pytest.approx(0.1, abs=1e-6)
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN)
        assert sum(s.components.get("batteries", 0.0) for s in slots) > -0.1 * 0.30

    def test_empty_resync_lifts_a_drifted_battery_only_to_its_minimum(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 0.0, stored=MIN + 0.1))
        tracker.state.unc["bat"] = Ledger(MIN - 0.5, 0.0)
        tracker.tick(_sample(1, 0.0, stored=MIN + 0.1))
        unc = tracker.state.unc["bat"]
        assert unc.stored_kwh == pytest.approx(MIN)
        assert unc.cost_per_kwh == pytest.approx(tracker.state.real["bat"].cost_per_kwh)

    def test_full_resync_does_not_lower_the_uncontrolled_battery_below_full(self) -> None:
        full = BAT.capacity_kwh
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 0.0, stored=full - 0.1))
        tracker.state.unc["bat"] = Ledger(full, full * 0.10)
        tracker.tick(_sample(1, 0.0, stored=full - 0.1))
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(full)
        # ... but one below the real battery is raised to it.
        tracker.state.unc["bat"] = Ledger(full - 0.15, 0.0)
        tracker.tick(_sample(2, 0.0, stored=full - 0.1))
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(full - 0.1)

    def test_long_gap_restarts_level_with_reality_and_books_nothing(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=15)
        slots = _run(tracker, [_sample(0, -2.0, stored=5.0), _sample(1, -2.0, stored=5.0)])
        assert tracker.state.unc["bat"].stored_kwh > 5.0
        slots += _run(tracker, [_sample(180, 1.0, stored=4.0)])
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(4.0)
        assert tracker.state.unc["bat"].value_eur == pytest.approx(tracker.state.real["bat"].value_eur)
        slots += _run(tracker, [_sample(181, 1.0, stored=4.0)])
        assert sum(s.hours for s in slots) == pytest.approx(1 / 60)

    def test_state_round_trips_through_json(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=15)
        tracker.tick(_sample(0, 0.0, ev=EvLive(True, 0.0, 11.0)))
        tracker.set_ev_goal("cp", 5.0, T0 + timedelta(hours=8))
        data = json.loads(json.dumps(tracker.state.to_dict()))
        assert SavingsState.from_dict(data) == tracker.state
        assert SavingsState.from_dict({"stored_kwh": {"bat": 1.0}}) is None  # old format


RESTING = BAT.model_copy(update={"self_consumption_w": 50.0})
LOSS = 0.05  # RESTING's self-consumption per hour (kWh)


class TestRestingAtTheMinimum:
    """An uncontrolled battery rests at its minimum and buys its
    self-consumption there, as the device tops itself up."""

    def test_days_without_surplus_keep_it_at_its_minimum_and_cost_the_loss(self) -> None:
        # Three days at 1 kW load, each at its own price; the battery has
        # nothing to store.  The real battery holds its minimum (its top-ups
        # stay within the standby draw, household load in both houses).
        prices = (0.30, 0.40, 0.20)
        tracker = SavingsTracker([RESTING], step_minutes=60)
        slots = _run(tracker, [
            _sample(m, 1.0, stored=MIN, price=prices[min(2, (m - 1) // 1440)] if m else 0.30)
            for m in range(3 * 1440 + 1)
        ])
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN)
        assert min(s.uncontrolled_stored["bat"] for s in slots) >= MIN - 1e-9
        load_cost = sum(24 * 1.0 * p for p in prices)
        loss_cost = sum(24 * LOSS * p for p in prices)
        assert sum(s.uncontrolled_cost for s in slots) == pytest.approx(load_cost + loss_cost)
        assert sum(s.uncontrolled_bill for s in slots) == pytest.approx(load_cost + loss_cost)

    def test_pv_surplus_pays_the_top_up_at_the_feed_in_it_gives_up(self) -> None:
        # 50 W surplus, all the battery's self-consumption: nothing is bought.
        tracker = SavingsTracker([RESTING], step_minutes=60)
        (slot,) = _run(tracker, [_sample(m, -LOSS, stored=MIN) for m in range(62)])[:1]
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN)
        assert slot.uncontrolled_bill == pytest.approx(0.0, abs=1e-9)
        assert slot.uncontrolled_cost == pytest.approx(0.0, abs=1e-9)
        assert slot.uncontrolled_wear == 0.0
        # 30 W surplus: the rest (20 W) comes from the grid.
        tracker = SavingsTracker([RESTING], step_minutes=60)
        (slot,) = _run(tracker, [_sample(m, -0.03, stored=MIN) for m in range(62)])[:1]
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN)
        assert slot.uncontrolled_cost == pytest.approx(0.02 * 0.30)

    def test_idle_at_the_minimum_in_both_houses_saves_nothing(self) -> None:
        # 100 W self-consumption: 2.4 kWh a day, more than the 1 kWh the
        # battery holds at its minimum.  The real battery's readings fall by
        # it below the minimum, and each hour it recharges itself at 2 kW for
        # three minutes.  Both houses pay their standing loss.
        drained = BAT.model_copy(update={"self_consumption_w": 100.0})
        top = MIN - 0.001

        def real(m: int) -> LiveSample:
            k = (m - 1) % 60 + 1 if m else 0   # minutes into the hour
            if k <= 57:
                return _sample(m, 0.5, stored=top - 0.1 * k / 60, basis=0.30)
            stored = top - 0.1 * 57 / 60 + (2.0 - 0.1) * (k - 57) / 60
            return _sample(m, 2.5, storage_kw=2.0, stored=stored, basis=0.30)

        tracker = SavingsTracker([drained], step_minutes=60)
        slots = _run(tracker, [real(m) for m in range(1441)])
        assert sum(s.hours for s in slots) == pytest.approx(24.0)
        assert sum(s.components.get("batteries", 0.0) for s in slots) == pytest.approx(
            0.0, abs=1e-6)
        assert sum(s.saving for s in slots) == pytest.approx(0.0, abs=1e-6)
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN)

    @pytest.mark.parametrize(
        ("start", "out", "topup"),
        [
            (MIN + 0.1, 0.1 - LOSS, 0.0),     # above: discharges down to its minimum
            (MIN + LOSS, 0.0, 0.0),           # just covers its loss above the minimum
            (MIN, 0.0, LOSS),                 # at: buys its loss
            (MIN - 0.01, 0.0, LOSS + 0.01),   # below: raised to its minimum
        ],
    )
    def test_an_hour_near_the_minimum(self, start: float, out: float, topup: float) -> None:
        # 1 kW load for an hour, one tick.  The real battery is far above.
        tracker = SavingsTracker([RESTING], step_minutes=60)
        tracker._max_gap_s = float("inf")
        tracker.tick(_sample(0, 1.0, stored=5.0))
        tracker.state.unc["bat"] = Ledger(start, start * 0.20)
        (slot,) = _run(tracker, [_sample(60, 1.0, stored=5.0), _sample(61, 1.0, stored=5.0)])[:1]
        assert slot.uncontrolled_battery_kwh == pytest.approx(topup - out)
        assert slot.uncontrolled_bill == pytest.approx((1.0 - out + topup) * 0.30)
        assert slot.uncontrolled_stored["bat"] == pytest.approx(max(MIN, start - LOSS - out))

    def test_below_the_minimum_the_raise_is_stored_at_the_moments_price(self) -> None:
        tracker = SavingsTracker([RESTING], step_minutes=60)
        tracker._max_gap_s = float("inf")
        tracker.tick(_sample(0, 0.0, stored=5.0))
        tracker.state.unc["bat"] = Ledger(MIN - 0.5, 0.0)
        (slot,) = _run(tracker, [_sample(60, 0.0, stored=5.0, price=0.40),
                                 _sample(61, 0.0, stored=5.0, price=0.40)])[:1]
        unc = tracker.state.unc["bat"]
        assert unc.stored_kwh == pytest.approx(MIN)
        assert unc.value_eur == pytest.approx(0.5 * 0.40)           # nothing for free
        assert slot.uncontrolled_cost == pytest.approx(LOSS * 0.40)  # the loss is a cost now

    def test_real_recharge_below_the_minimum_is_not_bought_twice(self) -> None:
        # The real battery reads below its minimum and recharges at 200 W.
        # The uncontrolled one at its minimum takes only its own loss of it.
        tracker = SavingsTracker([RESTING], step_minutes=60)
        slots = _run(tracker, [
            _sample(m, 1.2, storage_kw=0.2, stored=MIN - 0.01) for m in range(122)
        ])
        assert slots[1].real_battery_kwh == pytest.approx(0.2)
        assert slots[1].uncontrolled_battery_kwh == pytest.approx(LOSS)
        assert slots[1].uncontrolled_bill == pytest.approx((1.0 + LOSS) * 0.30)
        assert tracker.state.unc["bat"].stored_kwh == pytest.approx(MIN)

    def test_resting_battery_is_still_resynced_at_the_empty_limit(self) -> None:
        tracker = SavingsTracker([RESTING], step_minutes=60)
        tracker.tick(_sample(0, 1.0, stored=MIN, basis=0.25))
        tracker.state.unc["bat"] = Ledger(MIN, MIN * 0.60)
        tracker.tick(_sample(1, 1.0, stored=MIN - 0.02, basis=0.25))
        unc = tracker.state.unc["bat"]
        assert tracker.state.last_resync["bat"] == (T0 + timedelta(minutes=1)).isoformat()
        assert unc.stored_kwh == pytest.approx(MIN)
        assert unc.cost_per_kwh == pytest.approx(tracker.state.real["bat"].cost_per_kwh)
        assert unc.cost_per_kwh < 0.30


class TestDayAheadWindow:
    def test_day_opens_shortly_before_local_midnight(self) -> None:
        lead = timedelta(minutes=30)
        tomorrow = datetime.now().date() + timedelta(days=1)
        local_midnight = datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=site_zone())
        next_midnight = datetime.fromordinal(tomorrow.toordinal() + 1).replace(tzinfo=site_zone())
        assert day_ahead_window_end(local_midnight - timedelta(hours=5), lead) == local_midnight
        assert day_ahead_window_end(local_midnight - timedelta(minutes=10), lead) == next_midnight


class TestSavingsStorage:
    async def test_slots_round_trip_and_retention(self, tmp_path: Path) -> None:
        db = SqliteStorageBackend(tmp_path / "h.db")
        await db.start()
        try:
            now = datetime.now(timezone.utc).replace(microsecond=0)
            old = SavingsSlot(now - timedelta(days=401), 0.25, 0.1, 0.2, 0.1, 0.2, 0.0)
            new = SavingsSlot(now - timedelta(hours=1), 0.25, 0.10, 0.25, 0.30, 0.25, 0.05)
            await db.save_savings_slot(old)
            await db.save_savings_slot(new)

            assert await db.purge_savings(now) == 1
            (row,) = await db.query_savings_slots(now - timedelta(days=500), now)
            assert row["saving"] == pytest.approx(0.15)
            assert row["ev_saving"] == pytest.approx(0.05)
        finally:
            await db.stop()

    async def test_legacy_savings_tables_are_dropped(self, tmp_path: Path) -> None:
        import sqlite3

        path = tmp_path / "h.db"
        with sqlite3.connect(path) as con:  # the accounting before #82
            con.execute("CREATE TABLE savings_actual (slot_start TEXT PRIMARY KEY)")
            con.execute("CREATE TABLE savings_predicted (slot_start TEXT, kind TEXT)")
        db = SqliteStorageBackend(path)
        await db.start()
        try:
            async with db._db.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'savings_%'"
            ) as cur:
                names = {r[0] for r in await cur.fetchall()}
            assert not names & {"savings_actual", "savings_predicted"}
        finally:
            await db.stop()

    async def test_slot_detail_round_trips_and_old_table_is_migrated(self, tmp_path: Path) -> None:
        import sqlite3

        path = tmp_path / "h.db"
        with sqlite3.connect(path) as con:  # table as first released (#82)
            con.execute(
                "CREATE TABLE savings_slots (slot_start TEXT PRIMARY KEY, hours REAL NOT NULL,"
                " real_cost REAL NOT NULL, uncontrolled_cost REAL NOT NULL,"
                " real_bill REAL NOT NULL, uncontrolled_bill REAL NOT NULL,"
                " ev_saving REAL NOT NULL)"
            )
            con.execute(
                "INSERT INTO savings_slots VALUES (?, 0.25, 0.1, 0.2, 0.1, 0.2, 0)",
                (T0.isoformat(timespec="seconds"),),
            )
        db = SqliteStorageBackend(path)
        await db.start()
        try:
            slot = SavingsSlot(
                T0 + timedelta(minutes=15), 0.25, 0.1, 0.2, 0.1, 0.2, 0.0,
                real_battery_kwh=-0.2, uncontrolled_battery_kwh=0.3, real_ev_kwh=1.0,
                real_stored={"bat": 3.0, "b2": 1.0}, uncontrolled_stored={"bat": 2.0},
                price_hours=0.25 * 0.4,
            )
            await db.save_savings_slot(slot)
            old, new = await db.query_savings_slots(T0, T0 + timedelta(hours=1))
            assert old["real_stored_kwh"] is None and old["stored_detail"] is None
            assert new["real_battery_kwh"] == pytest.approx(-0.2)
            assert new["real_stored_kwh"] == pytest.approx(4.0)
            assert new["uncontrolled_stored_kwh"] == pytest.approx(2.0)
            assert new["import_price"] == pytest.approx(0.4)
            assert new["stored_detail"]["real"]["b2"] == pytest.approx(1.0)
            assert new["stored_detail"]["real_value"] == {}
        finally:
            await db.stop()

    async def test_correction_updates_a_stored_slot(self, tmp_path: Path) -> None:
        db = SqliteStorageBackend(tmp_path / "h.db")
        await db.start()
        try:
            await db.save_savings_slot(SavingsSlot(T0, 0.25, 0.1, 0.1, 0.1, 0.1, 0.0))
            corr = SlotCorrection(T0, 2.0, uncontrolled_cost=0.8, real_cost=0.6)
            assert await db.apply_savings_correction(corr)
            assert not await db.apply_savings_correction(
                SlotCorrection(T0 + timedelta(hours=5), 1.0, 0.1, 0.1)
            )
            (row,) = await db.query_savings_slots(T0, T0 + timedelta(hours=1))
            assert row["uncontrolled_ev_kwh"] == pytest.approx(2.0)
            assert row["saving"] == pytest.approx(0.2)
            assert row["ev_saving"] == pytest.approx(0.2)
            assert row["uncontrolled_bill"] == pytest.approx(0.9)
            assert row["components"] == {"ev": pytest.approx(0.2)}
            assert row["detail"]["evs"]["ev"]["unc_kwh"] == pytest.approx(2.0)
        finally:
            await db.stop()

    async def test_state_round_trip(self, tmp_path: Path) -> None:
        db = SqliteStorageBackend(tmp_path / "h.db")
        await db.start()
        try:
            assert await db.load_savings_state() is None
            await db.save_savings_state(SavingsState().to_dict())
            saved_at, state = await db.load_savings_state()
            assert SavingsState.from_dict(state) == SavingsState()
            assert datetime.now(timezone.utc) - saved_at < timedelta(minutes=1)
        finally:
            await db.stop()


class TestServerWiring:
    """The Application glue: live sample → slot rows → API."""

    async def _app(self, tmp_path: Path):
        from types import SimpleNamespace

        from nornwatt.core.config import AppConfig
        from nornwatt.core.control.change_gate import ChangeGate
        from nornwatt.core.control.ledger import BatteryCostLedger
        from nornwatt.server import Application

        app = Application.__new__(Application)
        app._cfg = AppConfig(
            devices={
                "hp": DeviceSpec(id="hp", category=DeviceCategory.CONSUMER,
                                 type="differential", import_tariff="heatpump"),
                "grid": DeviceSpec(id="grid", category=DeviceCategory.METER, type="tasmota"),
                "bat": DeviceSpec(id="bat", category=DeviceCategory.BATTERY, type="zendure"),
            },
            default_tariff_id="household",
        )
        app._tariffs = {"household": object(), "heatpump": object()}
        app._registry = SimpleNamespace(
            get=lambda did: SimpleNamespace(
                category=DeviceCategory.CONSUMER if did == "hp" else DeviceCategory.METER
            )
        )
        app._grid_meter_id = "grid"
        app._pv_device_id = None
        app._threshold_constraints = []
        app._poll_interval_s = 5.0
        app._plan_interval_s = 900.0
        app._storage_constraints = [BAT]
        app._ev_assets = []
        app._fleet = VehicleFleet({})
        app._ledger = BatteryCostLedger()
        app._ledger.initialise("bat", 5.0, 0.20)
        app._pv_opportunity_price = 0.08
        app._mqtt_publisher = None
        app._dry_run_log_gate = ChangeGate()
        app._tariff_price_cache = (float("inf"), {"household": 0.30, "heatpump": 0.18})
        app._savings = SavingsTracker([BAT], step_minutes=15)
        app._planned_savings = {}
        app._plan_points = []
        app._storage = SqliteStorageBackend(tmp_path / "h.db")
        await app._storage.start()
        return app

    async def test_ledger_api_gives_what_was_paid_next_to_the_planning_value(
        self, tmp_path: Path
    ) -> None:
        """The planner's value of a stored kWh follows the price the battery
        could be refilled at; the savings charge what the energy cost."""
        import httpx

        app = await self._app(tmp_path)
        try:
            app._sync_ledger_stored_energy_from_soc = lambda: None
            transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
                (before,) = (await c.get("/api/ledger")).json()
                app._savings.state.real["bat"] = Ledger(4.0, 2.32)     # bought at 0.58
                (row,) = (await c.get("/api/ledger")).json()
            assert before["paid_per_kwh"] is None                  # nothing booked yet
            assert row["cost_basis_per_kwh"] == pytest.approx(0.20)
            assert row["paid_per_kwh"] == pytest.approx(0.58)
        finally:
            await app._storage.stop()

    async def test_ticks_become_slot_rows_and_missing_readings_are_skipped(
        self, tmp_path: Path
    ) -> None:
        app = await self._app(tmp_path)
        try:
            def states(ts: datetime, **missing) -> dict:
                out = {
                    "grid": DeviceState(device_id="grid", timestamp=ts, power_w=1500.0),
                    "bat": DeviceState(device_id="bat", timestamp=ts, power_w=0.0),
                    "hp": DeviceState(device_id="hp", timestamp=ts, power_w=500.0),
                }
                out.update(missing)
                return out

            # No battery reading → no sample at all.
            assert await app._savings_sample(
                T0, 0.30, states(T0, bat=DeviceState(device_id="bat", timestamp=T0))
            ) is None
            sample = await app._savings_sample(T0, 0.30, states(T0))
            assert sample.secondary == [(0.5, 0.18)]

            for m in range(0, 17):
                ts = T0 + timedelta(minutes=m)
                await app._track_savings(ts, 0.30, states(ts))

            (row,) = await app._storage.query_savings_slots(T0, T0 + timedelta(hours=1))
            # Real: 1 kW household at 0.30 + 0.5 kW heat pump at 0.18, for 15 min.
            # Uncontrolled: its battery covers the household (0.20 ledger cost),
            # not the heat pump.  The real battery still holds that energy: what
            # the real house paid more is set aside (open), not booked.
            assert row["uncontrolled_cost"] == pytest.approx(0.25 * (0.20 + 0.09))
            assert row["real_cost"] == pytest.approx(row["uncontrolled_cost"])
            assert row["held"]["batteries"]["open_eur"] == pytest.approx(0.25 * (0.30 - 0.20))
            saved = (await app._storage.load_savings_state())[1]
            assert saved["unc"]["bat"]["stored_kwh"] < 5.0
        finally:
            await app._storage.stop()

    async def test_api_rolling_window_and_buckets(self, tmp_path: Path) -> None:
        import httpx

        app = await self._app(tmp_path)
        try:
            now = datetime.now(timezone.utc)
            for h in (1, 2, 30):
                await app._storage.save_savings_slot(
                    SavingsSlot(now - timedelta(hours=h), 0.25, 0.10, 0.30, 0.10, 0.30, 0.0)
                )
            transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
                day = (await c.get("/api/savings", params={"hours": 24})).json()
                week = (await c.get("/api/savings", params={"hours": 168})).json()
                bad = await c.get("/api/savings", params={"bucket": "month"})
            assert day["bucket"] == "hour" and len(day["buckets"]) == 2
            assert day["totals"]["real"] == pytest.approx(0.40)
            assert week["bucket"] == "day"
            assert week["totals"]["real"] == pytest.approx(0.60)
            assert day["all_time"]["real"] == pytest.approx(0.60)
            assert "stored" not in day and "real_with_stored" not in day["totals"]
            assert day["planned"] is None      # no plan yet
            today = [d for d in day["days"] if d["realized"] is not None][-1]
            assert today["planned"] is None and today["day_ahead"] is None
            assert day["groups"] == [{
                "id": "batteries", "kind": "batteries", "label": "Batteries", "wear": False,
                "baseline": [{
                    "device_id": "bat", "label": "Bat", "setting": "present",
                    "text": "stores the PV surplus and covers the load at the meter it sits behind",
                }],
            }]
            assert len(day["slots"]) == 2 and week["slots"] is None
            assert bad.status_code == 400
        finally:
            await app._storage.stop()


    async def test_api_saved_is_settled_and_the_open_money_is_beside_it(self, tmp_path: Path) -> None:
        """``days=1`` starts at local midnight; the saved figure is the
        settled saving booked since (neutral holding), and what is open is
        shown next to it, never added.  The Home figures, the Savings totals
        and the timeline agree, and the timeline's lanes are in euros."""
        import httpx

        from nornwatt.core.savings import window_start

        app = await self._app(tmp_path)
        try:
            now = datetime.now(UTC)
            midnight = window_start(1, now)

            def held(shown: float, since: str | None = None) -> dict:
                # Held for later: 0.3 € paid for the energy (wear aside) and set aside.
                return {"batteries": {"kind": "batteries", "kwh": 2.0, "cost_eur": 0.4,
                                      "open_eur": shown - 0.3, "held_eur": shown,
                                      "since": since}}

            await app._storage.save_savings_slot(SavingsSlot(
                midnight - timedelta(minutes=15), 0.25, 0.30, 0.50, 0.30, 0.50, 0.0,
                components={"batteries": 0.20}, held=held(0.10)))
            await app._storage.save_savings_slot(SavingsSlot(
                midnight, 0.25, 0.30, 0.35, 0.30, 0.35, 0.0,
                components={"batteries": 0.05}, held=held(0.40, midnight.isoformat())))
            transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
                today = (await c.get("/api/savings", params={"days": 1})).json()
                week = (await c.get("/api/savings", params={"days": 7})).json()
                timeline = (await c.get("/api/savings/timeline", params={"days": 1})).json()
                only = (await c.get("/api/savings/timeline",
                                    params={"days": 1, "groups": "nothing"})).json()
            assert datetime.fromisoformat(today["start"]) == midnight
            # Booked today 0.05; the open money is not in it.
            assert today["totals"]["saved"] == pytest.approx(0.05)
            assert today["totals"]["saved"] == pytest.approx(today["totals"]["real"])
            assert today["totals"]["open"] == pytest.approx(0.40)
            assert today["totals"]["open_by_kind"]["batteries"] == pytest.approx(0.40)
            assert week["totals"]["saved"] == pytest.approx(0.25)
            # The window's share of what the house without Nornwatt paid, and how it added up (Home).
            assert week["window"]["cost"] == pytest.approx(0.85)
            assert week["window"]["share"] == pytest.approx(0.25 / 0.85)
            assert [d["saved"] for d in week["window"]["curve"]] == [pytest.approx(0.20), pytest.approx(0.25)]
            figures = {f["days"]: f for f in today["figures"]}
            assert list(figures) == [1, 3, 7]
            assert figures[1]["saved"] == pytest.approx(today["totals"]["saved"])
            assert figures[7]["saved"] == pytest.approx(week["totals"]["saved"])
            assert figures[1]["by_group"] == {"batteries": pytest.approx(0.05)}
            assert figures[1]["open"] == pytest.approx(0.40)
            group = figures[1]["held_by_group"]["batteries"]
            assert group["open"] == pytest.approx(0.40) and group["kwh"] == pytest.approx(2.0)
            assert group["since"] == midnight.isoformat()
            assert "expected" not in figures[1]
            assert timeline["figures"] == today["figures"]          # Home = Savings

            assert datetime.fromisoformat(timeline["start"]) == midnight
            assert timeline["saved"] == [0.0, pytest.approx(0.05)]
            assert len(timeline["t"]) == len(timeline["price"]) == 2
            assert timeline["plan"] == {"t": [], "price": []}
            (lane,) = timeline["lanes"]
            assert lane["kind"] == "batteries"
            assert lane["open"] == [0.1, 0.4]
            assert lane["series"][0]["open"] == [0.1, 0.4]
            assert lane["series"][0]["kwh"] == [2.0, 2.0]
            assert lane["series"][0]["since"] == [None, midnight.isoformat()]
            # Groups: only those asked for; no battery group, no lane.
            assert [g["id"] for g in timeline["groups"]] == ["batteries"]
            assert only["groups"] == [] and only["lanes"] == []
            assert only["saved"] == [0.0, 0.0]
        finally:
            await app._storage.stop()

    async def test_api_says_nothing_is_measured_before_the_first_slot(self, tmp_path: Path) -> None:
        """A fresh profile: every figure is null with ``not_measured`` (not
        0), the timeline says so, and the savings sensor is unknown.  The
        first slot makes it ``measuring`` with its time."""
        import httpx

        from nornwatt.core.savings import window_start

        app = await self._app(tmp_path)
        published: list[dict] = []

        class Publisher:
            async def publish_savings(self, totals, planned, entity_id) -> None:
                published.append(totals)

        try:
            transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
                empty = (await c.get("/api/savings", params={"days": 7})).json()
                line = (await c.get("/api/savings/timeline", params={"days": 7})).json()
                assert {f["state"] for f in [*empty["figures"], empty["window"]]} == {"not_measured"}
                assert [f["saved"] for f in empty["figures"]] == [None, None, None]
                assert empty["totals"]["saved"] is None and empty["since"] is None
                assert line["state"] == "not_measured" and line["since"] is None
                app._mqtt_publisher = Publisher()
                await app._publish_savings()
                assert published[-1]["real"] is None

                first = window_start(1, datetime.now(UTC))
                await app._storage.save_savings_slot(SavingsSlot(
                    first, 0.25, 0.30, 0.30, 0.30, 0.30, 0.0, components={"batteries": 0.0}))
                one = (await c.get("/api/savings", params={"days": 7})).json()
                line = (await c.get("/api/savings/timeline", params={"days": 7})).json()
            fig = one["figures"][0]
            assert fig["state"] == "measuring" and fig["since"] == first.isoformat()
            assert fig["saved"] == 0.0 and fig["group_states"]["batteries"] == "measuring"
            assert line["state"] == "measuring" and line["since"] == first.isoformat()
            await app._publish_savings()
            assert published[-1]["real"] == 0.0
        finally:
            await app._storage.stop()

    async def test_api_window_figure_per_group_follows_the_asked_days(self, tmp_path: Path) -> None:
        import httpx

        from nornwatt.core.savings import window_start

        app = await self._app(tmp_path)
        try:
            now = datetime.now(UTC)
            midnight = window_start(1, now)
            # Slots 40, 20, 5 days ago and today, two groups; 40 d is out of a 30 d window.
            for ago, bat, heat in ((40, 1.0, 0.5), (20, 0.20, 0.10), (5, 0.30, -0.05), (0, 0.05, 0.02)):
                await app._storage.save_savings_slot(SavingsSlot(
                    midnight - timedelta(days=ago), 0.25, 0.0, bat + heat, 0.0, bat + heat, 0.0,
                    components={"batteries": bat, "cooler": heat}))
            transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
                async def saved(days: int) -> dict:
                    return (await c.get("/api/savings", params={"days": days})).json()

                async def line(days: int, group: str) -> float:
                    tl = (await c.get("/api/savings/timeline", params={"days": days, "groups": group})).json()
                    return tl["saved"][-1]
                month = await saved(30)
                today = await saved(1)
                huge = await saved(365)
                rolling = (await c.get("/api/savings", params={"hours": 48})).json()
                bat30 = await line(30, "batteries")
                heat30 = await line(30, "cooler")
            win = month["window"]
            assert win["days"] == 30
            assert win["by_group"]["batteries"] == pytest.approx(0.55)
            assert win["by_group"]["cooler"] == pytest.approx(0.07)
            # Same figure as the timeline's saved line of the group, and the groups add up.
            assert win["by_group"]["batteries"] == pytest.approx(bat30)
            assert win["by_group"]["cooler"] == pytest.approx(heat30)
            assert sum(win["by_group"].values()) == pytest.approx(win["saved"])
            assert win["saved"] == pytest.approx(month["totals"]["saved"])
            # The fixed figures are unchanged by it.
            assert [f["days"] for f in month["figures"]] == [1, 3, 7]
            # Today, and a window longer than the recorded history.
            assert today["window"]["by_group"]["batteries"] == pytest.approx(0.05)
            assert today["window"]["saved"] == pytest.approx(today["figures"][0]["saved"])
            assert huge["window"]["saved"] == pytest.approx(huge["totals"]["saved"])
            assert huge["window"]["by_group"]["batteries"] == pytest.approx(1.55)
            assert rolling["window"] is None
        finally:
            await app._storage.stop()

    async def test_api_timeline_lane_even_when_nothing_is_held(self, tmp_path: Path) -> None:
        import httpx

        app = await self._app(tmp_path)
        try:
            transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
                timeline = (await c.get("/api/savings/timeline", params={"days": 3})).json()
            (lane,) = timeline["lanes"]
            assert lane["kind"] == "batteries" and lane["series"][0]["open"] == [0.0]
            assert lane["open"] == [0.0]
            assert timeline["saved"] == [0.0]
            # Nothing measured yet: no figure, not 0.
            assert [f["saved"] for f in timeline["figures"]] == [None, None, None]
            assert timeline["state"] == "not_measured"
        finally:
            await app._storage.stop()

    async def test_api_the_plan_is_a_forecast_of_its_own(self, tmp_path: Path) -> None:
        """The active plan adds its prices to the timeline and its planned
        saving to the days, nothing to the saved line or figure."""
        import httpx

        from nornwatt.core.savings import slot_start, window_start

        app = await self._app(tmp_path)
        try:
            now = datetime.now(UTC)
            midnight = window_start(1, now)
            first = slot_start(now, 15) + timedelta(minutes=15)
            tomorrow = midnight + timedelta(days=1)
            await app._storage.save_savings_slot(SavingsSlot(
                slot_start(now, 15) - timedelta(minutes=15), 0.25, 0.30, 0.35, 0.30, 0.35, 0.0,
                components={"batteries": 0.05}))
            app._plan_points = [
                {"slot_start": start, "end": start + timedelta(minutes=15), "saving": 0.5,
                 "components": {"batteries": 0.5}, "held": {}, "import_price": 0.3}
                for start in (first, tomorrow + timedelta(hours=3))]
            app._planned_savings = {1: {"created_at": now.isoformat(), "total": 0.65, "days": [
                {"date": midnight.astimezone(site_zone()).date().isoformat(), "planned": 0.25,
                 "components": {"batteries": 0.25}},
                {"date": tomorrow.astimezone(site_zone()).date().isoformat(), "planned": 0.40,
                 "components": {"batteries": 0.40}},
            ]}}
            transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
                savings = (await c.get("/api/savings", params={"days": 7})).json()
                timeline = (await c.get("/api/savings/timeline", params={"days": 7})).json()
            days = {d["date"]: d for d in savings["days"]}
            today = days[midnight.astimezone(site_zone()).date().isoformat()]
            coming = days[tomorrow.astimezone(site_zone()).date().isoformat()]
            assert today["saved"] == pytest.approx(0.05) and today["planned"] == pytest.approx(0.25)
            assert coming["saved"] is None and coming["realized"] is None
            assert coming["planned"] == pytest.approx(0.40)
            assert timeline["plan"]["price"] == [0.3, 0.3]
            assert set(timeline["plan"]) == {"t", "price"}
            assert timeline["saved"][-1] == pytest.approx(0.05)
            assert timeline["figures"] == savings["figures"]
            assert savings["figures"][0]["saved"] == pytest.approx(0.05)
        finally:
            await app._storage.stop()

    async def test_api_slots_recorded_with_an_expectation_count_what_they_booked(
        self, tmp_path: Path,
    ) -> None:
        """Slots recorded before neutral holding (an expected value, no open
        money): only their booked saving counts, no jump anywhere, and what is
        held for later is the cost they record; group
        figures add up to the total and the days to the window."""
        import httpx

        from nornwatt.core.savings import window_start

        app = await self._app(tmp_path)
        try:
            now = datetime.now(UTC)
            midnight = window_start(1, now)

            def old(value: float | None, kwh: float = 5.0) -> dict:
                return {"batteries": {"kind": "batteries", "kwh": kwh, "cost_eur": 0.5,
                                      "value_eur_per_kwh": value,
                                      "expected_eur": kwh * value - 0.5 if value is not None else 0.0}}

            for start, booked, entry in (
                (midnight - timedelta(days=1), -0.15, old(None)),
                (midnight - timedelta(minutes=15), 0.0, old(None)),
                (midnight, 0.05, old(0.25)),
                (midnight + timedelta(minutes=15), 0.0, old(0.25, 6.0)),
            ):
                await app._storage.save_savings_slot(SavingsSlot(
                    start, 0.25, 0.30, 0.31 + booked, 0.30, 0.31 + booked, 0.0,
                    components={"batteries": booked, "cp": 0.01}, held=entry))
            transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
                savings = (await c.get("/api/savings", params={"days": 7})).json()
                timeline = (await c.get("/api/savings/timeline", params={"days": 1})).json()
            figures = {f["days"]: f for f in savings["figures"]}
            assert figures[1]["saved"] == pytest.approx(0.05 + 0.02)
            assert figures[3]["saved"] == pytest.approx(-0.15 + 0.05 + 0.04)
            assert timeline["saved"] == [0.0, pytest.approx(0.06), pytest.approx(0.07)]
            # Held for later: what the batteries' energy cost (all such a slot records).
            assert figures[1]["open"] == pytest.approx(0.5)
            for f in figures.values():
                assert sum(f["by_group"].values()) == pytest.approx(f["saved"])
            days = {d["date"]: d["saved"] for d in savings["days"] if d["realized"] is not None}
            assert sum(days.values()) == pytest.approx(figures[7]["saved"])
        finally:
            await app._storage.stop()

    async def test_api_counts_battery_wear_in_both_houses(self, tmp_path: Path) -> None:
        """A slot that used stored energy carrying 0.60 € wear in the real
        house and 1.20 € in the uncontrolled one (part of their costs)."""
        import httpx

        worn = BAT.model_copy(update={"purchase_price_eur": 6000.0, "cycle_life": 1000})
        app = await self._app(tmp_path)
        app._storage_constraints = [worn]
        app._savings = SavingsTracker([worn], step_minutes=15)
        try:
            now = datetime.now(UTC)
            await app._storage.save_savings_slot(SavingsSlot(
                now - timedelta(hours=2), 0.25, 0.90, 1.50, 0.30, 0.30, 0.0,
                real_battery_kwh=1.0, uncontrolled_battery_kwh=2.0,
                real_stored={"bat": 2.0}, uncontrolled_stored={"bat": 3.0},
                components={"batteries": 0.60}, real_wear=0.60, uncontrolled_wear=1.20,
            ))
            transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
                day = (await c.get("/api/savings", params={"hours": 24})).json()
                slots = (await c.get("/api/savings/slots", params={
                    "start": (now - timedelta(hours=3)).isoformat()})).json()
            t = day["totals"]
            assert t["real_wear"] == pytest.approx(0.60)
            assert t["uncontrolled_wear"] == pytest.approx(1.20)
            # Part of what the batteries saved, not a component of its own;
            # the slot carries its wear, so none is added on top.
            assert t["components"] == {"batteries": pytest.approx(0.60)}
            assert t["real"] == pytest.approx(0.60)
            assert [g["id"] for g in day["groups"]] == ["batteries"]
            assert day["groups"][0]["wear"] is True
            (row,) = slots["slots"]
            assert row["saving"] == pytest.approx(0.60) and row["real_cost"] == pytest.approx(0.90)
        finally:
            await app._storage.stop()


def test_kpi_sensor_is_a_monetary_total() -> None:
    cfg, *planned = [cfg for _, cfg in _savings_discovery_configs()]
    assert cfg["unique_id"] == "nw_savings_real"
    assert cfg["device_class"] == "monetary"
    assert cfg["state_class"] == "total"
    # What the plan expects is a forecast: Home Assistant must not add it up.
    assert [c["unique_id"] for c in planned] == [
        "nw_savings_planned_today", "nw_savings_planned_tomorrow"]
    assert all("state_class" not in c for c in planned)


def test_a_wear_component_of_its_own_is_folded_into_the_batteries() -> None:
    """Day-ahead plans stored before wear became part of the batteries' saving."""
    from nornwatt.server.savings_figures import _fold_wear

    assert _fold_wear({"batteries": 0.50, "battery_wear": -0.20, "cp": 0.1}) == {
        "batteries": pytest.approx(0.30), "cp": 0.1}
    assert _fold_wear({"battery_wear": -0.20}) == {"batteries": -0.20}
    assert _fold_wear({"cp": 0.1}) == {"cp": 0.1} and _fold_wear(None) is None


class TestBatteryWear:
    SMA = StorageConstraints(device_id="sma", capacity_kwh=7.4, max_charge_kw=3.0, max_discharge_kw=3.0,
                             charge_efficiency=0.9, purchase_price_eur=3500.0, cycle_life=6000)
    ZEN = StorageConstraints(device_id="zen", capacity_kwh=7.6, max_charge_kw=1.2, max_discharge_kw=0.8,
                             charge_efficiency=0.9, purchase_price_eur=2700.0, cycle_life=6000)

    @staticmethod
    def _row(real_kwh: float, unc_kwh: float, real: dict, unc: dict) -> dict:
        return {"real_cost": 0.0, "uncontrolled_cost": 0.0, "saving": 0.0, "components": {},
                "real_battery_kwh": real_kwh, "uncontrolled_battery_kwh": unc_kwh,
                "stored_detail": {"real": real, "uncontrolled": unc}}

    def test_charge_is_split_by_which_battery_rose(self) -> None:
        from nornwatt.server.savings_figures import _with_battery_wear

        rows = [
            self._row(0.0, 0.0, {"sma": 1.0, "zen": 1.0}, {"sma": 1.0, "zen": 1.0}),
            # Real: only the SMA rose; uncontrolled: both rose equally.
            self._row(1.0, 1.0, {"sma": 1.9, "zen": 1.0}, {"sma": 1.45, "zen": 1.45}),
        ]
        out = _with_battery_wear(rows, [self.SMA, self.ZEN])
        sma, zen = self.SMA.degradation_cost_per_kwh, self.ZEN.degradation_cost_per_kwh
        assert out[1]["real_wear_eur"] == pytest.approx(0.9 * sma)
        assert out[1]["uncontrolled_wear_eur"] == pytest.approx(0.45 * sma + 0.45 * zen)
        assert out[1]["components"] == {"batteries": pytest.approx(0.45 * (zen - sma))}
        assert out[0]["real_wear_eur"] == 0.0 and "battery_wear" not in out[0]["components"]
        assert rows[1]["real_cost"] == 0.0  # input rows untouched

    def test_discharge_and_batteries_without_prices_cost_nothing(self) -> None:
        from nornwatt.server.savings_figures import _with_battery_wear

        rows = [self._row(-1.0, -1.0, {"bat": 1.0}, {"bat": 1.0})]
        assert _with_battery_wear(rows, [self.SMA])[0]["real_wear_eur"] == 0.0
        assert _with_battery_wear(rows, [BAT]) == rows

    def test_slots_carrying_their_wear_get_none_added(self) -> None:
        """Slots of the current baseline carry the wear they expensed; older
        ones still get the wear of their charge when read."""
        from nornwatt.server.savings_figures import _savings_totals, _with_battery_wear

        old = self._row(1.0, 0.0, {"sma": 1.9}, {"sma": 1.0})
        new = {**self._row(1.0, 0.0, {"sma": 2.8}, {"sma": 1.0}),
               "real_cost": 0.10, "uncontrolled_cost": 0.0, "saving": -0.10, "components": {"batteries": -0.10},
               "detail": {"wear": {"real": 0.10, "uncontrolled": 0.02}}}
        out = _with_battery_wear([old, new], [self.SMA])
        sma = self.SMA.degradation_cost_per_kwh
        assert out[0]["real_wear_eur"] == pytest.approx(0.9 * sma)
        assert out[0]["real_cost"] == pytest.approx(0.9 * sma)
        assert out[1]["real_cost"] == 0.10 and out[1]["components"] == {"batteries": -0.10}
        assert (out[1]["real_wear_eur"], out[1]["uncontrolled_wear_eur"]) == (0.10, 0.02)
        totals = _savings_totals([{**r, "real_bill": 0.0, "uncontrolled_bill": 0.0, "ev_saving": 0.0,
                                   "hours": 0.25} for r in out])
        assert totals["real_wear"] == pytest.approx(0.9 * sma + 0.10)
        assert totals["uncontrolled_wear"] == pytest.approx(0.02)


class TestWearInTheLedger:
    """Battery wear goes into the savings ledger with the stored energy and
    is a cost of the slot that uses it, in both houses."""

    # 500 € / (1000 cycles × 10 kWh) = 0.05 € per kWh stored (no capacity left
    # after the rated cycles: the whole price is wear); empty at 0 %.
    WORN = BAT.model_copy(update={"purchase_price_eur": 500.0, "cycle_life": 1000, "min_soc_pct": 0.0,
    "capacity_left_pct": 0.0})

    @staticmethod
    def _charge_then_use() -> list[LiveSample]:
        # Day 1 at 0.20: 1 kW load, the real battery charges 4 kWh from the grid.
        night = [_sample(m, 5.0, storage_kw=4.0, stored=4.0 * m / 60, price=0.20) for m in range(61)]
        # Day 2 at 0.40: the real battery covers the 1 kW load for 4 hours.
        day = [_sample(60 + m, 0.0, storage_kw=-1.0, stored=4.0 - m / 60, price=0.40)
               for m in range(1, 242)]
        return night + day

    def test_wear_is_booked_when_the_stored_energy_is_used(self) -> None:
        worn = _run(SavingsTracker([self.WORN], step_minutes=60), self._charge_then_use())
        unworn = _run(SavingsTracker([self.WORN.model_copy(update={"purchase_price_eur": None})],
                                     step_minutes=60), self._charge_then_use())
        rate = self.WORN.degradation_cost_per_kwh
        assert rate == pytest.approx(0.05)
        first, *later = worn
        # Day 1: the charge moves its cost and wear into the ledger, nothing is booked.
        assert first.real_wear == 0.0 and first.uncontrolled_wear == 0.0
        assert first.saving == pytest.approx(0.0, abs=1e-9)
        assert first.components.get("batteries", 0.0) == pytest.approx(0.0, abs=1e-9)
        assert first.real_stored_value["bat"] == pytest.approx(0.80 + 4.0 * rate)
        # Day 2: each used kWh carries its wear.
        assert sum(s.real_wear for s in later) == pytest.approx(4.0 * rate)
        assert sum(s.saving for s in worn) == pytest.approx(
            sum(s.saving for s in unworn) - 4.0 * rate)
        # The same total as the wear added when the slots are read, in the charging slot.
        from nornwatt.server.savings_figures import _with_battery_wear

        rows = [{"real_cost": s.real_cost, "uncontrolled_cost": s.uncontrolled_cost, "saving": s.saving,
                 "components": dict(s.components), "real_battery_kwh": s.real_battery_kwh,
                 "uncontrolled_battery_kwh": s.uncontrolled_battery_kwh,
                 "stored_detail": {"real": s.real_stored, "uncontrolled": s.uncontrolled_stored}}
                for s in unworn]
        read_time = _with_battery_wear(rows, [self.WORN])
        assert read_time[0]["real_wear_eur"] == pytest.approx(4.0 * rate)   # on the charging day
        assert sum(r["saving"] for r in read_time) == pytest.approx(sum(s.saving for s in worn))

    def test_wear_is_the_capacity_lost_and_the_planning_margin_is_no_cost(self) -> None:
        # The default 70 % left after the rated cycles: 30 % of the whole
        # price is wear.  The planning margin, however high, is in no figure.
        default = self.WORN.model_copy(update={"capacity_left_pct": 70.0})
        margin = default.model_copy(update={"trade_margin_eur_per_kwh": 0.50})
        assert default.degradation_cost_per_kwh == pytest.approx(0.3 * 0.05)
        plain = _run(SavingsTracker([default], step_minutes=60), self._charge_then_use())
        hurdled = _run(SavingsTracker([margin], step_minutes=60), self._charge_then_use())
        assert sum(s.real_wear for s in plain) == pytest.approx(4.0 * 0.3 * 0.05)
        assert hurdled == plain

    def test_battery_energy_used_by_a_car_leaves_its_wear_with_the_batteries(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        car = EvLive(plugged=True, power_kw=2.0, max_kw=11.0)
        samples = [_sample(m, 2.0, stored=5.0, price=0.40, ev=car) for m in range(62)]
        tracker.tick(samples[0])
        # Both ledgers: 5 kWh at 0.20 plus 0.05 €/kWh wear.
        for house in (tracker.state.real, tracker.state.unc):
            house["bat"] = Ledger(5.0, 1.25, wear_eur=0.25)
        (slot,) = _run(tracker, samples[1:])[:1]
        # The uncontrolled battery covers the car: the car pays the energy cost …
        assert slot.ev_saving == pytest.approx(-0.40)
        # … and the wear of those 2 kWh stays with the batteries.
        assert slot.uncontrolled_wear == pytest.approx(0.10)
        # The real battery rests and still holds those 2 kWh: the wear the
        # uncontrolled house paid for them first is open, not booked.
        assert slot.components["batteries"] == pytest.approx(0.0, abs=1e-9)
        assert slot.held["batteries"]["open_eur"] == pytest.approx(-0.10)
        assert tracker.state.unc["bat"].wear_eur == pytest.approx(0.15, abs=0.005)  # + the next minute

    def test_self_consumption_takes_its_share_of_wear(self) -> None:
        drained = BAT.model_copy(update={"self_consumption_w": 50.0})
        tracker = SavingsTracker([drained], step_minutes=60)
        samples = [_sample(m, 0.0, stored=5.0 - 0.05 * m / 60) for m in range(62)]
        tracker.tick(samples[0])
        for house in (tracker.state.real, tracker.state.unc):
            house["bat"] = Ledger(5.0, 1.25, wear_eur=0.25)
        (slot,) = _run(tracker, samples[1:])[:1]
        # 0.05 kWh of 5 at 0.05 €/kWh wear, in both houses.
        assert slot.real_wear == pytest.approx(0.0025, rel=0.05)
        assert slot.uncontrolled_wear == pytest.approx(slot.real_wear)

    def test_wear_follows_the_ledger(self) -> None:
        led = Ledger(5.0, 1.25, wear_eur=0.25)
        assert led.take_split(1.0) == (pytest.approx(0.25), pytest.approx(0.05))
        assert led.follow(3.0, band_kwh=0.2) == pytest.approx(-0.25)   # a drift correction
        assert led.wear_eur == pytest.approx(0.15)                     # same average wear
        led.resize(6.0)
        assert led.wear_eur == pytest.approx(0.30)
        other = Ledger()
        other.match(led, stored_kwh=2.0)
        assert other.wear_eur == pytest.approx(0.10)
        other.match(led)
        assert other.wear_eur == pytest.approx(0.30)

    def test_state_saved_before_wear_was_in_the_ledger_is_read(self) -> None:
        data = json.loads(json.dumps(SavingsState(real={"bat": Ledger(2.0, 0.5)}).to_dict()))
        del data["real"]["bat"]["wear_eur"]
        assert SavingsState.from_dict(data).real["bat"] == Ledger(2.0, 0.5)


class TestPowerCharges:
    """Power-dependent charges (#105) are booked in both houses."""

    CHARGES = PowerCharges((PowerThreshold(7.0, 0.10),), (MonthlyPeak(4.0, 2.5),))

    def test_grid_charging_above_the_threshold_costs_power_charges(self) -> None:
        # 5 kW house; the real battery charges 4 kW from the grid (9 kW at the
        # connection), the uncontrolled one (empty, no PV) does nothing.
        tracker = SavingsTracker([BAT], step_minutes=60, power_charges=self.CHARGES)
        (slot,) = _run(tracker, [_sample(m, 9.0, storage_kw=4.0) for m in range(62)])
        # Threshold: 4 intervals × (9 − 7) kW × 0.25 h × 0.10 €/kWh = 0.20 €.
        # Peak: real 9 kW, uncontrolled 5 kW above the 2.5 kW minimum, 4 €/kW.
        real_power = 0.20 + (9.0 - 2.5) * 4.0
        unc_power = (5.0 - 2.5) * 4.0
        assert slot.components["power_charges"] == pytest.approx(unc_power - real_power)
        assert slot.real_bill == pytest.approx(9.0 * 0.30 + real_power)
        assert slot.uncontrolled_bill == pytest.approx(5.0 * 0.30 + unc_power)
        # The peak is only charged once per month.
        (slot2,) = _run(tracker, [_sample(m, 9.0, storage_kw=4.0) for m in range(62, 122)])
        assert slot2.components["power_charges"] == pytest.approx(-0.20)

    def test_no_component_without_power_charges(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        (slot,) = _run(tracker, [_sample(m, 9.0, storage_kw=4.0) for m in range(62)])
        assert "power_charges" not in slot.components

    def test_meters_survive_the_state_round_trip(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60, power_charges=self.CHARGES)
        _run(tracker, [_sample(m, 9.0, storage_kw=4.0) for m in range(20)])
        state = SavingsState.from_dict(json.loads(json.dumps(tracker.state.to_dict())))
        assert state is not None
        assert state.power == tracker.state.power
        assert state.power["real"].month_peak_kw(T0) == pytest.approx(9.0)


class TestChargingAhead:
    """Energy the real car charges beyond its target (learned driving habits)
    is not copied by the uncontrolled car, outlives the session and is booked
    when the uncontrolled car charges it later."""

    @staticmethod
    def _ev(kw: float, plugged: bool = True) -> EvLive:
        return EvLive(plugged=plugged, power_kw=kw, max_kw=11.0)

    def _session_one(self) -> tuple[SavingsTracker, list[SavingsSlot]]:
        # Target needs 5 kWh by 03:00; the real car charges 11 kWh at 0.20 in
        # the first hour (6 kWh ahead), the last hour costs 0.40.
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 0.0, ev=self._ev(0.0)))
        deadline = T0 + timedelta(hours=3)
        tracker.set_ev_goal("cp", 5.0, deadline, vehicle_id="ev1")

        def price(m: int) -> float:
            return 0.20 if m <= 60 else 0.30 if m <= 120 else 0.40

        slots = []
        for m in range(1, 182):
            if m == 61:
                # The replan after the hour: 6 kWh above the target.
                tracker.set_ev_goal("cp", -6.0, deadline, vehicle_id="ev1")
            kw = 11.0 if m <= 60 else 0.0
            slots += tracker.tick(_sample(m, kw, price=price(m), ev=self._ev(kw)))
        slots += _run(tracker, [_sample(181 + m, 0.0, ev=self._ev(0.0, plugged=False)) for m in range(1, 61)])
        return tracker, slots

    def test_the_uncontrolled_car_charges_only_up_to_the_target(self) -> None:
        tracker, slots = self._session_one()
        assert sum(s.uncontrolled_ev_kwh for s in slots) == pytest.approx(5.0)
        assert sum(s.saving for s in slots) == pytest.approx(5.0 * (0.40 - 0.20))
        # The 6 kWh ahead stay with the car, at what they cost.
        assert tracker.state.evs == {}
        (carry,) = tracker.state.ev_carry["ev1"]
        assert carry == pytest.approx([6.0, 1.20])

    def test_energy_charged_ahead_is_booked_in_the_next_session(self) -> None:
        tracker, _ = self._session_one()
        start = 300
        tracker.tick(_sample(start, 0.0, ev=self._ev(0.0)))
        # Next night: the real car needs 4 kWh for its target, the
        # uncontrolled car 4 + the 6 it never got.
        tracker.set_ev_goal("cp", 4.0, T0 + timedelta(minutes=start + 180), vehicle_id="ev1")
        assert "ev1" not in tracker.state.ev_carry

        def price(m: int) -> float:
            return 0.20 if m <= 60 else 0.30 if m <= 120 else 0.40

        samples = [
            _sample(start + m, 4.0 if m <= 60 else 0.0, price=price(m),
                    ev=self._ev(4.0 if m <= 60 else 0.0))
            for m in range(1, 182)
        ]
        slots = _run(tracker, samples)
        assert sum(s.uncontrolled_ev_kwh for s in slots) == pytest.approx(10.0)
        # 10 kWh at 0.40 against 6 kWh (earlier, 0.20) + 4 kWh (0.20).
        assert sum(s.ev_saving for s in slots) == pytest.approx(10.0 * 0.40 - 2.00)

    def test_a_car_above_its_target_next_time_keeps_what_is_left(self) -> None:
        tracker, _ = self._session_one()
        start = 300
        tracker.tick(_sample(start, 0.0, ev=self._ev(0.0)))
        # 2 kWh above the next target: the uncontrolled car (6 kWh lower)
        # needs 4 kWh; 2 kWh stay ahead.
        tracker.set_ev_goal("cp", -2.0, T0 + timedelta(minutes=start + 60), vehicle_id="ev1")
        slots = _run(tracker, [_sample(start + m, 0.0, ev=self._ev(0.0)) for m in range(1, 62)])
        slots += _run(tracker, [_sample(start + 61 + m, 0.0, ev=self._ev(0.0, plugged=False))
                                for m in range(1, 5)])
        assert sum(s.uncontrolled_ev_kwh for s in slots) == pytest.approx(4.0)
        (carry,) = tracker.state.ev_carry["ev1"]
        assert carry[0] == pytest.approx(2.0)

    def _past_the_deadline(
        self, tracker: SavingsTracker, last: int = 195
    ) -> list[SavingsSlot]:
        """Target needs 5 kWh by 03:00, the real car charges 11 in the first
        hour, stays plugged past the deadline and the next target (8 kWh more,
        a day later) takes over at 03:10."""
        tracker.tick(_sample(0, 0.0, ev=self._ev(0.0)))
        deadline = T0 + timedelta(hours=3)
        tracker.set_ev_goal("cp", 5.0, deadline, vehicle_id="ev1")
        slots = []
        for m in range(1, last + 1):
            if m == 61:
                tracker.set_ev_goal("cp", -6.0, deadline, vehicle_id="ev1")   # 6 kWh above the target
            if m == 190:
                tracker.set_ev_goal("cp", 8.0, deadline + timedelta(hours=24), vehicle_id="ev1")
            kw = 11.0 if m <= 60 else 0.0
            slots += tracker.tick(_sample(m, kw, ev=self._ev(kw)))
        return slots

    def test_leaving_after_the_deadline_keeps_what_was_charged_ahead(self) -> None:
        """The car stays plugged past its deadline, the next day's target takes
        over (the plan made just after the deadline), and the car leaves on
        time, long before that next deadline.  What the real car charged ahead
        is not what the uncontrolled car would have charged that night: it
        charged its 5 kWh for the target and nothing else."""
        tracker = SavingsTracker([BAT], step_minutes=60)
        slots = self._past_the_deadline(tracker)
        slots += _run(tracker, [_sample(195 + m, 0.0, ev=self._ev(0.0, plugged=False)) for m in range(1, 61)])
        corrected = sum(c.uncontrolled_ev_kwh for c in tracker.pop_corrections())
        assert sum(s.uncontrolled_ev_kwh for s in slots) + corrected == pytest.approx(5.0)
        (carry,) = tracker.state.ev_carry["ev1"]
        assert carry[0] == pytest.approx(6.0)

    def test_the_deadline_is_marked_by_the_samples_too(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        self._past_the_deadline(tracker, last=185)   # past 03:00, no new goal yet
        assert tracker.state.evs["cp"].deadline_passed

    def test_after_the_deadline_a_charger_that_charges_at_once_matches_the_rest(self) -> None:
        """``plug_in``: after the deadline the uncontrolled car charges for the
        next target at once; that energy is matched against what the real car
        charged ahead, which shrinks by it."""
        tracker = SavingsTracker([BAT], step_minutes=60,
                                 chargers={"cp": ChargerBaseline(PLUG_IN)})
        slots = self._past_the_deadline(tracker, last=191)
        slots += _run(tracker, [_sample(191 + m, 0.0, ev=self._ev(0.0)) for m in range(1, 5)])
        slots += _run(tracker, [_sample(195 + m, 0.0, ev=self._ev(0.0, plugged=False)) for m in range(1, 61)])
        assert tracker.pop_corrections() == []
        unc = sum(s.uncontrolled_ev_kwh for s in slots)
        assert 5.0 < unc < 5.0 + 6.0
        (carry,) = tracker.state.ev_carry["ev1"]
        assert carry[0] == pytest.approx(11.0 - unc)

    def test_leaving_before_the_deadline_is_still_recalculated(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.tick(_sample(0, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", 5.0, T0 + timedelta(hours=3), vehicle_id="ev1")
        slots = _run(tracker, [_sample(m, 11.0, ev=self._ev(11.0)) for m in range(1, 31)])
        slots += _run(tracker, [_sample(30 + m, 0.0, ev=self._ev(0.0, plugged=False)) for m in range(1, 62)])
        corrected = sum(c.uncontrolled_ev_kwh for c in tracker.pop_corrections())
        # 5.5 kWh charged, 5 for the target: matched at the unplug.
        assert sum(s.uncontrolled_ev_kwh for s in slots) + corrected == pytest.approx(5.0)
        (carry,) = tracker.state.ev_carry["ev1"]
        assert carry[0] == pytest.approx(0.5)

    def test_the_passed_deadline_survives_a_restart(self) -> None:
        tracker = SavingsTracker([BAT], step_minutes=60)
        self._past_the_deadline(tracker)
        state = SavingsState.from_dict(json.loads(json.dumps(tracker.state.to_dict())))
        assert state is not None and state.evs["cp"].deadline_passed
        # A state saved before the flag existed still loads.
        data = tracker.state.to_dict()
        del data["evs"]["cp"]["deadline_passed"]
        old = SavingsState.from_dict(json.loads(json.dumps(data)))
        assert old is not None and not old.evs["cp"].deadline_passed

    def test_held_ahead_is_never_more_than_the_battery_holds(self) -> None:
        """30 kWh carried over, but the car holds only 10: the uncontrolled
        car owes at most 10 + what the target needs; the oldest energy goes,
        its cost pro rata."""
        tracker = SavingsTracker([BAT], step_minutes=60)
        tracker.state.ev_carry["ev1"] = [[20.0, 2.0], [10.0, 3.0]]
        tracker.tick(_sample(0, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", 4.0, T0 + timedelta(hours=3), vehicle_id="ev1", held_kwh=10.0)
        ev = tracker.state.evs["cp"]
        assert ev.need_kwh == pytest.approx(14.0)
        assert ev.real_kwh == pytest.approx(10.0) and ev.carry_kwh == pytest.approx(10.0)
        assert ev.real_queue == [[pytest.approx(10.0), pytest.approx(3.0)]]
        # Within the bound nothing changes.
        tracker.set_ev_goal("cp", 4.0, T0 + timedelta(hours=3), vehicle_id="ev1", held_kwh=12.0)
        assert ev.need_kwh == pytest.approx(14.0)

    def test_a_session_without_a_plan_leaves_the_carry_alone(self) -> None:
        tracker, _ = self._session_one()
        tracker.tick(_sample(300, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", None, None)
        _run(tracker, [_sample(300 + m, 2.0, ev=self._ev(2.0)) for m in range(1, 62)])
        assert tracker.state.ev_carry["ev1"][0] == pytest.approx([6.0, 1.20])

    def test_the_carry_survives_a_restart(self) -> None:
        tracker, _ = self._session_one()
        state = SavingsState.from_dict(json.loads(json.dumps(tracker.state.to_dict())))
        assert state is not None and state.ev_carry == {"ev1": [[pytest.approx(6.0), pytest.approx(1.2)]]}

    def test_the_planned_saving_values_energy_charged_ahead(self) -> None:
        from nornwatt.core.savings import planned_saving
        out = planned_saving([], [BAT], {}, ev_ahead={"ev1": (6.0, 1.20), "ev2": (3.0, 0.9)},
                                     ev_values={"ev1": 0.35})
        assert out["stored_at_end"] == pytest.approx(6.0 * 0.35 - 1.20)


class TestUncontrolledCarAhead:
    """Energy the uncontrolled car charged beyond the real one (a charger that
    charges at the plug-in, a goal that drops afterwards) stays with the car
    like the real car's head start, until the real car buys it."""

    @staticmethod
    def _ev(kw: float, plugged: bool = True) -> EvLive:
        return EvLive(plugged=plugged, power_kw=kw, max_kw=11.0)

    def _tracker(self) -> SavingsTracker:
        return SavingsTracker([BAT], step_minutes=60, chargers={"cp": ChargerBaseline(PLUG_IN)})

    def _dropped_goal(self, tracker: SavingsTracker) -> list[SavingsSlot]:
        """The goal asks 10 kWh by 03:00; the uncontrolled car charges them at
        once at 0.30, then the goal is dropped and the car leaves at 01:30
        without the real car having charged."""
        tracker.tick(_sample(0, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", 10.0, T0 + timedelta(hours=3), vehicle_id="ev1")
        slots = _run(tracker, [_sample(m, 0.0, ev=self._ev(0.0)) for m in range(1, 61)])
        tracker.set_ev_goal("cp", None, None)
        slots += _run(tracker, [_sample(m, 0.0, ev=self._ev(0.0)) for m in range(61, 91)])
        slots += _run(tracker, [_sample(m, 0.0, ev=self._ev(0.0, plugged=False)) for m in range(91, 125)])
        return slots

    def test_nothing_is_booked_at_unplug(self) -> None:
        tracker = self._tracker()
        slots = self._dropped_goal(tracker)
        assert sum(s.uncontrolled_ev_kwh for s in slots) == pytest.approx(10.0)
        assert sum(s.ev_saving for s in slots) == pytest.approx(0.0)
        assert tracker.pop_corrections() == []
        assert tracker.state.evs == {}
        (carry,) = tracker.state.ev_unc_carry["ev1"]
        assert carry == pytest.approx([10.0, 3.0])
        # Shown below zero on the car's entry: the uncontrolled house paid ahead.
        held = tracker.held()["ev1"]
        assert held["kwh"] == pytest.approx(-10.0) and held["open_eur"] == pytest.approx(-3.0)
        assert held["charger_id"] is None
        assert tracker.position() == pytest.approx(-3.0)

    def test_the_next_session_charges_that_much_less_and_books_when_matched(self) -> None:
        tracker = self._tracker()
        self._dropped_goal(tracker)
        start = 300
        deadline = T0 + timedelta(minutes=start + 180)
        tracker.tick(_sample(start, 0.0, ev=self._ev(0.0)))
        # The real car needs 12 kWh: the uncontrolled car, 10 kWh ahead, only 2.
        tracker.set_ev_goal("cp", 12.0, deadline, vehicle_id="ev1")
        assert "ev1" not in tracker.state.ev_unc_carry
        ev = tracker.state.evs["cp"]
        assert ev.unc_kwh == pytest.approx(10.0) and ev.unc_carry_kwh == pytest.approx(10.0)
        samples = []
        for m in range(1, 182):
            kw = 12.0 if m <= 60 else 0.0
            samples.append(_sample(start + m, kw, price=0.20, ev=self._ev(kw)))
            if m == 60:
                slots = _run(tracker, samples)
                samples = []
                tracker.set_ev_goal("cp", 0.0, deadline, vehicle_id="ev1")
        slots += _run(tracker, samples)
        assert sum(s.uncontrolled_ev_kwh for s in slots) == pytest.approx(2.0)
        # 10 kWh paid 0.30 earlier against 0.20 now, and 2 kWh at the same price.
        assert sum(s.ev_saving for s in slots) == pytest.approx(10.0 * (0.30 - 0.20))
        assert "ev1" not in tracker.held()

    def test_fewer_kwh_than_estimated_stay_open_for_the_next_target(self) -> None:
        """The plan estimated 10 kWh, the real car reached the target with 6;
        the car stays plugged past the deadline and the next target (8 kWh
        more) takes over: the uncontrolled car's 4 kWh extra count for it."""
        tracker = self._tracker()
        deadline = T0 + timedelta(hours=3)
        tracker.tick(_sample(0, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", 10.0, deadline, vehicle_id="ev1")
        slots = []
        for m in range(1, 196):
            if m == 61:
                tracker.set_ev_goal("cp", 0.0, deadline, vehicle_id="ev1")   # target reached
            if m == 190:
                tracker.set_ev_goal("cp", 8.0, deadline + timedelta(hours=24), vehicle_id="ev1")
            kw = 6.0 if m <= 60 else 0.0
            slots += tracker.tick(_sample(m, kw, ev=self._ev(kw)))
            if m == 189:
                assert sum(s.uncontrolled_ev_kwh for s in slots) == pytest.approx(10.0)
                assert tracker.held()["ev1"]["kwh"] == pytest.approx(-4.0)
                booked = sum(s.ev_saving for s in slots)
        slots += _run(tracker, [_sample(195 + m, 0.0, ev=self._ev(0.0)) for m in range(1, 66)])
        # Next target: 6 + 8 = 14 kWh; the uncontrolled car had 10, buys 4.
        assert sum(s.uncontrolled_ev_kwh for s in slots) == pytest.approx(14.0)
        assert booked == pytest.approx(0.0)

    @pytest.mark.parametrize("room, booked", [(9.0, 0.30), (10.0, 0.0), (11.0, 0.0)])
    def test_the_head_start_is_cut_to_what_the_car_can_take(self, room: float, booked: float) -> None:
        """10 kWh carried; the car can take *room* above the real car's
        level: beyond that the oldest kWh are booked, what the uncontrolled
        car paid for nothing."""
        tracker = self._tracker()
        tracker.state.ev_unc_carry["ev1"] = [[6.0, 1.8], [4.0, 1.6]]
        tracker.tick(_sample(0, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", 4.0, T0 + timedelta(hours=3), vehicle_id="ev1",
                            held_kwh=20.0, room_kwh=room)
        ev = tracker.state.evs["cp"]
        kept = min(room, 10.0)
        assert ev.unc_kwh == pytest.approx(kept) and ev.unc_carry_kwh == pytest.approx(kept)
        assert sum(q[0] for q in ev.unc_queue) == pytest.approx(kept)
        pending = tracker.state.pending.get("cp", [0.0, 0.0, 0.0])
        assert pending[0] == pytest.approx(0.0) and pending[1] == pytest.approx(booked)

    def test_a_guest_books_its_head_start_at_unplug(self) -> None:
        tracker = self._tracker()
        tracker.tick(_sample(0, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", 10.0, T0 + timedelta(hours=3))
        slots = _run(tracker, [_sample(m, 0.0, ev=self._ev(0.0)) for m in range(1, 61)])
        tracker.set_ev_goal("cp", None, None)
        slots += _run(tracker, [_sample(m, 0.0, ev=self._ev(0.0, plugged=False)) for m in range(61, 125)])
        assert tracker.state.ev_unc_carry == {}
        assert sum(s.ev_saving for s in slots) == pytest.approx(3.0)

    def test_a_session_without_a_plan_leaves_the_head_start_alone(self) -> None:
        tracker = self._tracker()
        self._dropped_goal(tracker)
        tracker.tick(_sample(300, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", None, None)
        slots = _run(tracker, [_sample(300 + m, 2.0, ev=self._ev(2.0)) for m in range(1, 62)])
        # It charges like the real car, and the head start waits.
        assert sum(s.uncontrolled_ev_kwh for s in slots) == pytest.approx(2.0, abs=0.05)
        _run(tracker, [_sample(361 + m, 0.0, ev=self._ev(0.0, plugged=False)) for m in range(1, 3)])
        assert tracker.state.ev_unc_carry["ev1"] == [pytest.approx([10.0, 3.0])]

    def test_carries_in_both_directions_are_matched(self) -> None:
        """The real car charges 5 kWh (PV-only goal: the uncontrolled car gets
        no PV) while the uncontrolled car carries 3: at unplug the pair is
        booked, 2 kWh stay ahead for the real car."""
        tracker = self._tracker()
        tracker.state.ev_unc_carry["ev1"] = [[3.0, 0.9]]
        tracker.tick(_sample(0, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", None, None, pv_only=True, vehicle_id="ev1")
        slots = _run(tracker, [_sample(m, 5.0, price=0.20, ev=self._ev(5.0)) for m in range(1, 61)])
        slots += _run(tracker, [_sample(m, 0.0, ev=self._ev(0.0, plugged=False)) for m in range(61, 125)])
        assert "ev1" not in tracker.state.ev_unc_carry
        assert tracker.state.ev_carry["ev1"][0] == pytest.approx([2.0, 0.4])
        assert sum(s.ev_saving for s in slots) == pytest.approx(0.9 - 3.0 * 0.20)

    def test_a_gap_books_the_head_start_in_the_session(self) -> None:
        tracker = self._tracker()
        self._dropped_goal(tracker)
        tracker.tick(_sample(300, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", 2.0, T0 + timedelta(minutes=600), vehicle_id="ev1")
        slots = tracker.tick(_sample(301, 0.0, ev=self._ev(0.0)))
        slots += tracker.tick(_sample(400, 0.0, ev=self._ev(0.0)))     # a gap: restart level
        slots += _run(tracker, [_sample(400 + m, 0.0, ev=self._ev(0.0)) for m in range(1, 62)])
        # Restarted level with the real car: it charges the 2 kWh for the target again.
        ev = tracker.state.evs["cp"]
        assert ev.unc_carry_kwh == 0.0 and ev.unc_kwh == pytest.approx(2.0)
        assert sum(q[0] for q in ev.unc_queue) == pytest.approx(2.0)
        assert sum(s.ev_saving for s in slots) == pytest.approx(3.0)

    def test_an_old_state_without_the_head_start_loads(self) -> None:
        tracker = self._tracker()
        self._dropped_goal(tracker)
        tracker.tick(_sample(300, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", 12.0, T0 + timedelta(minutes=480), vehicle_id="ev1")
        data = json.loads(json.dumps(tracker.state.to_dict()))
        state = SavingsState.from_dict(data)
        assert state is not None and state.evs["cp"].unc_carry_kwh == pytest.approx(10.0)
        del data["ev_unc_carry"]
        del data["evs"]["cp"]["unc_carry_kwh"]
        old = SavingsState.from_dict(data)
        assert old is not None and old.ev_unc_carry == {} and old.evs["cp"].unc_carry_kwh == 0.0

    def test_the_planned_saving_starts_from_the_head_start(self) -> None:
        tracker = self._tracker()
        self._dropped_goal(tracker)
        tracker.tick(_sample(300, 0.0, ev=self._ev(0.0)))
        tracker.set_ev_goal("cp", 12.0, T0 + timedelta(minutes=480), vehicle_id="ev1")
        steps = [_sample(360, 10.0, ev=self._ev(10.0)), _sample(420, 0.0, ev=self._ev(0.0))]
        slots = tracker.forecast(T0 + timedelta(minutes=300), steps)
        # 12 kWh for the target, 10 of them already in the uncontrolled car.
        assert sum(s.uncontrolled_ev_kwh for s in slots) == pytest.approx(2.0)
        assert tracker.forecast_ev_ahead == {}
