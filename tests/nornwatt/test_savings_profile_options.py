"""User profile options per device type: a battery on a night timer or
discharging in peak hours, a charger in a time window, a thermostat in
allowed hours (core/savings/profiles, core/savings UncontrolledHouse)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.models import StorageConstraints, ThresholdConstraints
from nornwatt.core.regional import site_zone
from nornwatt.core.savings import (
    PLUG_IN,
    WINDOW,
    ChargerBaseline,
    DeviceLive,
    EvLive,
    LiveSample,
    SavingsSlot,
    SavingsTracker,
    UncontrolledHouse,
    Window,
)
from nornwatt.core.savings.profiles import (
    ALLOWED_HOURS,
    NIGHT_CHARGE,
    PEAK_DISCHARGE,
    USER,
    Profile,
    Site,
    check_settings,
    device_text,
    options_json,
    resolve,
)
from nornwatt.core.savings.rebuild import HistoryBucket, RebuildSession, rebuild_slots

T0 = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
BAT = StorageConstraints(
    device_id="bat", capacity_kwh=10.0, max_charge_kw=4.0, max_discharge_kw=4.0,
    charge_efficiency=1.0, discharge_efficiency=1.0, min_soc_pct=0.0,
)
BAT2 = BAT.model_copy(update={"device_id": "bat2"})
COOLER = ThresholdConstraints(
    device_id="cooler", bottom_threshold=18.0, top_threshold=20.0, unit="°C",
    direction="reduces", rated_power_kw=1.0, active_rate_per_h=2.0, drift_rate_per_h=1.0,
)


def _minute(at: datetime) -> int:
    """Minute of the local day (the windows are local time)."""
    local = at.astimezone(site_zone())
    return local.hour * 60 + local.minute


def _window(start_min: int, end_min: int) -> Window:
    """Window from T0 + *start_min* to T0 + *end_min* minutes."""
    return Window(_minute(T0 + timedelta(minutes=start_min)), _minute(T0 + timedelta(minutes=end_min)))


def _sample(minute: int, site_kw: float, *, price: float, stored: dict[str, float] | None = None,
            pv_kw: float | None = None, ev: EvLive | None = None,
            devices: dict[str, DeviceLive] | None = None) -> LiveSample:
    stored = stored if stored is not None else {"bat": 0.0}
    return LiveSample(
        timestamp=T0 + timedelta(minutes=minute), site_net_kw=site_kw,
        storage_kw={b: 0.0 for b in stored}, stored_kwh=dict(stored),
        ev={"cp": ev} if ev else {}, secondary=[], import_price=price, export_price=0.08,
        cost_basis={b: 0.20 for b in stored}, pv_kw=pv_kw, devices=devices or {},
    )


def _run(tracker: SavingsTracker, samples: list[LiveSample]) -> list[SavingsSlot]:
    slots: list[SavingsSlot] = []
    for s in samples:
        slots += tracker.tick(s)
    return slots


# ── Windows ──────────────────────────────────────────────────────────────────

def _local(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 11, 20, hour, minute, second, tzinfo=site_zone())


def test_a_window_across_midnight() -> None:
    night = Window(22 * 60, 6 * 60)
    assert not night.contains(_local(21, 59, 59))
    assert night.contains(_local(22, 0))
    assert night.contains(_local(0, 0))
    assert night.contains(_local(5, 59, 59))
    assert not night.contains(_local(6, 0))


def test_a_window_within_the_day() -> None:
    peak = Window(17 * 60, 21 * 60)
    assert not peak.contains(_local(16, 59, 59))
    assert peak.contains(_local(17, 0))
    assert peak.contains(_local(20, 59, 59))
    assert not peak.contains(_local(21, 0))
    assert not peak.contains(_local(3, 0))


def test_an_interval_counts_by_its_middle() -> None:
    """An hourly plan step that ends at 06:00 is in a window to 06:00, the
    one ending at 07:00 is not; the same for 5-minute buckets."""
    night = Window(0, 6 * 60)
    assert night.during(_local(6, 0), 1.0)
    assert not night.during(_local(7, 0), 1.0)
    assert night.during(_local(0, 5), 5 / 60)
    assert not night.during(_local(0, 0), 5 / 60)


# ── Battery: night charge ────────────────────────────────────────────────────

def test_night_charge_buys_in_the_window_and_covers_the_load_after() -> None:
    """Load 1 kW.  Hour 1 (0.10 €/kWh) is the window: the battery charges
    from the grid at 4 kW up to 20 % (2 kWh) and does not discharge, also
    after reaching the level.  Hour 2 (0.40): it covers the load from what it
    bought at 0.10."""
    house = UncontrolledHouse(grid_charge={"bat": (_window(0, 60), 20.0)})
    tracker = SavingsTracker([BAT], step_minutes=60, house=house)
    samples = [_sample(m, 1.0, price=0.10 if m <= 60 else 0.40) for m in range(122)]
    first, second = _run(tracker, samples)[:2]
    assert first.uncontrolled_battery_kwh == pytest.approx(2.0)
    assert first.uncontrolled_bill == pytest.approx((1.0 + 2.0) * 0.10)
    # The charge goes into the ledger: the hour costs the load.
    assert first.uncontrolled_cost == pytest.approx(1.0 * 0.10)
    assert second.uncontrolled_battery_kwh == pytest.approx(-1.0)
    assert second.uncontrolled_bill == pytest.approx(0.0, abs=1e-9)
    assert second.uncontrolled_cost == pytest.approx(1.0 * 0.10)
    assert second.real_cost == pytest.approx(1.0 * 0.40)
    assert tracker.state.unc["bat"].stored_kwh == pytest.approx(2.0 - 61 / 60)


def test_night_charge_stops_at_the_window_end_and_starts_at_its_start() -> None:
    """Window from minute 10 to 20: ten minutes at 4 kW, no more."""
    house = UncontrolledHouse(grid_charge={"bat": (_window(10, 20), 100.0)})
    tracker = SavingsTracker([BAT], step_minutes=60, house=house)
    for m in range(10):
        tracker.tick(_sample(m, 0.0, price=0.10))
    assert tracker.state.unc["bat"].stored_kwh == pytest.approx(0.0)
    for m in range(10, 21):
        tracker.tick(_sample(m, 0.0, price=0.10))
    assert tracker.state.unc["bat"].stored_kwh == pytest.approx(4.0 * 10 / 60)
    tracker.tick(_sample(21, 0.0, price=0.10))
    assert tracker.state.unc["bat"].stored_kwh == pytest.approx(4.0 * 10 / 60)


def test_night_charge_is_capped_at_the_highest_charge_level() -> None:
    capped = BAT.model_copy(update={"max_soc_pct": 30.0})
    house = UncontrolledHouse(grid_charge={"bat": (_window(0, 60), 100.0)})
    tracker = SavingsTracker([capped], step_minutes=60, house=house)
    _run(tracker, [_sample(m, 0.0, price=0.10) for m in range(62)])
    assert tracker.state.unc["bat"].stored_kwh == pytest.approx(3.0)


def test_other_batteries_do_not_discharge_for_the_night_charge() -> None:
    """Load 1 kW; bat charges 2 kWh from the grid in the first hour, bat2
    (5 kWh, self-consumption) covers the load only.  After the window bat
    covers the load (it comes first)."""
    house = UncontrolledHouse(grid_charge={"bat": (_window(0, 60), 20.0)})
    tracker = SavingsTracker([BAT, BAT2], step_minutes=60, house=house)
    stored = {"bat": 0.0, "bat2": 5.0}
    (first,) = _run(tracker, [_sample(m, 1.0, price=0.10, stored=stored) for m in range(62)])[:1]
    assert tracker.state.unc["bat"].stored_kwh == pytest.approx(2.0 - 1 / 60)
    assert tracker.state.unc["bat2"].stored_kwh == pytest.approx(4.0)
    assert first.uncontrolled_bill == pytest.approx(2.0 * 0.10)


# ── Battery: peak hours ──────────────────────────────────────────────────────

def test_peak_discharge_stores_surplus_any_time_and_covers_the_load_in_its_hours() -> None:
    """Hour 1: 1 kW PV surplus, stored.  Hour 2 (outside the window): 1 kW
    load from the grid.  Hour 3 (the window): the battery covers it."""
    house = UncontrolledHouse(discharge_window={"bat": _window(120, 180)})
    tracker = SavingsTracker([BAT], step_minutes=60, house=house)
    stored = {"bat": 2.0}
    samples = [_sample(m, -1.0 if m <= 60 else 1.0, price=0.30, stored=stored,
                       pv_kw=2.0 if m <= 60 else 0.0) for m in range(182)]
    first, second, third = _run(tracker, samples)[:3]
    assert first.uncontrolled_battery_kwh == pytest.approx(1.0)
    assert second.uncontrolled_battery_kwh == pytest.approx(0.0, abs=1e-9)
    assert second.uncontrolled_bill == pytest.approx(1.0 * 0.30)
    assert third.uncontrolled_battery_kwh == pytest.approx(-1.0)
    assert third.uncontrolled_bill == pytest.approx(0.0, abs=1e-9)


# ── Charger: time window ─────────────────────────────────────────────────────

def _car(window: Window) -> list[SavingsSlot]:
    """A car that needs 11 kWh within 3 hours (11 kW charger); the real car
    charges them in the last hour."""
    base = ChargerBaseline(WINDOW, start_minute=window.start_minute, end_minute=window.end_minute)
    tracker = SavingsTracker([BAT], step_minutes=60, chargers={"cp": base})
    car = EvLive(plugged=True, power_kw=0.0, max_kw=11.0)
    tracker.tick(_sample(0, 0.0, price=0.30, ev=car))
    tracker.set_ev_goal("cp", 11.0, T0 + timedelta(hours=3))
    samples = []
    for m in range(1, 182):
        real_kw = 11.0 if m > 120 else 0.0
        samples.append(_sample(m, real_kw, price=0.30,
                               ev=EvLive(plugged=True, power_kw=real_kw, max_kw=11.0)))
    return _run(tracker, samples)[:3]


def test_a_charger_window_charges_in_the_window_only() -> None:
    first, second, third = _car(_window(60, 120))
    assert first.uncontrolled_ev_kwh == pytest.approx(0.0, abs=1e-9)
    assert second.uncontrolled_ev_kwh == pytest.approx(11.0)
    assert third.uncontrolled_ev_kwh == pytest.approx(0.0, abs=1e-9)


def test_a_car_plugged_in_during_the_window_starts_at_once_the_rest_at_the_last_moment() -> None:
    """The window ends after 30 minutes: 5.5 kWh then, the 5.5 kWh still
    missing in the last half hour before the deadline."""
    first, second, third = _car(_window(-60, 30))
    assert first.uncontrolled_ev_kwh == pytest.approx(5.5, abs=0.2)
    assert second.uncontrolled_ev_kwh == pytest.approx(0.0, abs=1e-9)
    assert third.uncontrolled_ev_kwh == pytest.approx(5.5, abs=0.2)
    assert sum(s.uncontrolled_ev_kwh for s in (first, second, third)) == pytest.approx(11.0)


# ── Thermostat in allowed hours ──────────────────────────────────────────────

def test_a_thermostat_in_allowed_hours_stays_off_outside_them_and_catches_up() -> None:
    """The cooler drifts +1 °C/h from 19.5 °C.  A plain thermostat would
    start at 20 °C after 30 minutes; allowed from +60 to +120 minutes only,
    it waits (20.5 °C, out of the band), runs when the hours begin (net
    −1 °C/h) and is cut off when they end."""
    house = UncontrolledHouse(device_hours={"cooler": _window(60, 120)})
    tracker = SavingsTracker([BAT], step_minutes=60, devices=[COOLER], house=house)
    tracker.neutral = False

    def at(m: int) -> LiveSample:
        return _sample(m, 0.0, price=0.30, devices={"cooler": DeviceLive(0.0, 19.5)})

    slots = _run(tracker, [at(m) for m in range(60)])
    sim = tracker.state.devices["cooler"]
    assert not sim.running
    assert sim.value == pytest.approx(19.5 + 59 / 60, abs=1e-6)
    slots += _run(tracker, [at(m) for m in range(60, 62)])
    assert sim.running
    slots += _run(tracker, [at(m) for m in range(62, 120)])
    assert sim.running
    slots += _run(tracker, [at(m) for m in range(120, 182)])
    assert not sim.running
    first, second = slots[:2]
    assert first.devices["cooler"]["unc_kwh"] == pytest.approx(0.0, abs=1e-9)
    assert second.devices["cooler"]["unc_kwh"] == pytest.approx(1.0, abs=0.02)


# ── Settings and texts ───────────────────────────────────────────────────────

SITE = Site(pv="pv", batteries=["bat"], chargers={"wb": 1.4}, devices=["boiler"],
            labels={"bat": "Battery", "wb": "Wallbox", "boiler": "Water heater"})

EVERY_OPTION = {
    "pv": True,
    "batteries": {"bat": {"mode": NIGHT_CHARGE, "charge_start": "01:00", "charge_end": "05:00",
                          "level": 80}},
    "chargers": {"wb": {"baseline": WINDOW, "start": "23:00", "end": "05:30"}},
    "devices": {"boiler": {"mode": ALLOWED_HOURS, "start": "22:00", "end": "06:00"}},
}


def _user(settings: dict) -> Profile:
    return Profile(2, "Mine", USER, "mine", T0, settings=settings)


def test_every_option_is_checked_and_resolved() -> None:
    clean, problems = check_settings(SITE, EVERY_OPTION)
    assert problems == []
    assert clean["batteries"]["bat"] == {"mode": NIGHT_CHARGE, "charge_start": "01:00",
                                         "charge_end": "05:00", "level": 80.0}
    resolved = resolve(_user(clean), SITE)
    assert resolved.house.grid_charge == {"bat": (Window(60, 300), 80.0)}
    assert resolved.chargers["wb"].window == Window(23 * 60, 5 * 60 + 30)
    assert resolved.house.device_hours == {"boiler": Window(22 * 60, 6 * 60)}
    texts = {d["device_id"]: device_text(d) for d in resolved.devices}
    assert "from 01:00 to 05:00 it charges from the grid up to 80 %" in texts["bat"]
    assert "from 23:00 to 05:30" in texts["wb"]
    assert "only from 22:00 to 06:00" in texts["boiler"]


def test_an_option_field_left_out_takes_its_default_other_fields_are_dropped() -> None:
    clean, problems = check_settings(SITE, {
        "batteries": {"bat": {"mode": PEAK_DISCHARGE, "charge_start": "01:00"}},
        "chargers": {"wb": {"baseline": PLUG_IN, "start": "23:00"}},
        "devices": {"boiler": {"mode": "thermostat", "start": "22:00"}},
    })
    assert problems == []
    assert clean["batteries"]["bat"] == {"mode": PEAK_DISCHARGE, "peak_start": "17:00",
                                         "peak_end": "21:00"}
    assert clean["chargers"]["wb"] == {"baseline": PLUG_IN}
    assert clean["devices"]["boiler"] == {"mode": "thermostat"}


@pytest.mark.parametrize(("settings", "problem"), [
    ({"batteries": {"bat": {"mode": "grid"}}}, "Battery: unknown option 'grid'"),
    ({"batteries": {"bat": {"mode": NIGHT_CHARGE, "charge_end": "25:00"}}},
     "Battery: charges until must be a time of day"),
    ({"batteries": {"bat": {"mode": NIGHT_CHARGE, "level": 0}}}, "charge level (%) must be above 0"),
    ({"batteries": {"bat": {"mode": NIGHT_CHARGE, "level": 100.5}}}, "at most 100"),
    ({"chargers": {"wb": {"baseline": WINDOW, "start": "22:00", "end": "22:00"}}},
     "Wallbox: a time window must not start and end at the same time"),
    ({"devices": {"boiler": {"mode": ALLOWED_HOURS, "start": "6:00", "end": "06:00"}}},
     "Water heater: a time window must not start and end at the same time"),
])
def test_invalid_options_are_refused_with_a_readable_message(settings: dict, problem: str) -> None:
    _, problems = check_settings(SITE, settings)
    assert any(problem in p for p in problems), problems


def test_a_level_of_100_and_a_window_a_minute_long_are_fine() -> None:
    _, problems = check_settings(SITE, {
        "batteries": {"bat": {"mode": NIGHT_CHARGE, "level": 100}},
        "devices": {"boiler": {"mode": ALLOWED_HOURS, "start": "22:00", "end": "22:01"}},
    })
    assert problems == []


def test_a_profile_of_before_resolves_to_the_same_house() -> None:
    old = resolve(_user({"pv": True, "batteries": {"bat": True},
                         "chargers": {"wb": {"baseline": PLUG_IN, "start": "22:00"}}}), SITE)
    assert old.house == UncontrolledHouse()
    assert old.house.grid_charge == {} and old.house.device_hours == {}
    assert [d["setting"] for d in old.devices] == ["present", "present", PLUG_IN, "thermostat"]
    without = resolve(_user({"batteries": {"bat": False}}), SITE)
    assert without.house.absent == frozenset({"bat"})


def test_options_count_for_the_same_house() -> None:
    plain = resolve(_user({"pv": True}), SITE).key()
    assert resolve(_user({"pv": True, "batteries": {"bat": {"mode": "present"}}}), SITE).key() == plain
    for settings in ({"batteries": {"bat": {"mode": NIGHT_CHARGE}}},
                     {"batteries": {"bat": {"mode": PEAK_DISCHARGE}}},
                     {"chargers": {"wb": {"baseline": WINDOW}}},
                     {"devices": {"boiler": {"mode": ALLOWED_HOURS}}}):
        assert resolve(_user({"pv": True, **settings}), SITE).key() != plain
    level = {"batteries": {"bat": {"mode": NIGHT_CHARGE, "level": 90}}}
    assert (resolve(_user(level), SITE).key()
            != resolve(_user({"batteries": {"bat": {"mode": NIGHT_CHARGE}}}), SITE).key())


def test_option_fields_for_the_editor() -> None:
    battery = options_json("battery")
    assert battery["mode"]["default"] == "present"
    assert set(battery["mode"]["choice_help"]) == set(battery["mode"]["choices"])
    assert battery["charge_start"]["when"] == {"mode": NIGHT_CHARGE}
    assert battery["charge_start"]["widget"] == "time"
    charger = options_json("charger")
    assert charger["start"]["when"] == {"baseline": ["start_at", WINDOW]}
    assert charger["end"]["when"] == {"baseline": WINDOW}
    assert options_json("device")["end"]["default"] == "06:00"


# ── Backfill and live agree ──────────────────────────────────────────────────

def test_a_profile_with_every_option_books_the_same_replayed_as_live() -> None:
    """Six hours of 5-minute buckets.  Load 0.5 kW; the real battery idles at
    its minimum, the real car charges 11 kWh in hour 4.  The profile: battery
    on a night charge in hour 1, the charger's window in hour 2, the cooler
    allowed in hours 3 and 4.  The replay simulates the cooler (no record of
    its own) like live."""
    five = timedelta(minutes=5)
    house = UncontrolledHouse(grid_charge={"bat": (_window(60, 120), 50.0)},
                              device_hours={"cooler": _window(180, 300)})
    w = _window(120, 180)
    chargers = {"cp": ChargerBaseline(WINDOW, start_minute=w.start_minute, end_minute=w.end_minute)}
    goal = {"remaining_kwh": 11.0, "deadline": T0 + timedelta(hours=5), "vehicle_id": "ev1"}
    buckets = []
    for n in range(73):
        car = 11.0 if 48 <= n < 60 else 0.0
        buckets.append(HistoryBucket(
            start=T0 + n * five, site_net_kw=0.5 + car, storage_kw={"bat": 0.0},
            stored_kwh={"bat": 0.0}, ev_kw={"cp": car}, secondary=[],
            import_price=(0.30, 0.10, 0.20, 0.40, 0.30, 0.40, 0.40)[n // 12], export_price=0.08,
            cost_basis={"bat": 0.20}, devices={"cooler": (DeviceLive(0.0, 19.5), None)},
        ))
    sessions = [RebuildSession("cp", T0, T0 + timedelta(hours=6))]

    def tracker() -> SavingsTracker:
        t = SavingsTracker([BAT], step_minutes=60, devices=[COOLER], chargers=chargers, house=house)
        t.neutral = False
        return t

    replayed = tracker()
    slots = rebuild_slots(replayed, buckets, sessions, five, {"cp": 11.0},
                          goals={"cp": [(T0 + timedelta(minutes=1), goal)]})

    live = tracker()
    live._max_gap_s = five.total_seconds() * 1.5
    live_slots: list[SavingsSlot] = []
    for i, b in enumerate([buckets[0], *buckets]):
        at = b.start + five if i > 0 else b.start
        if i == 1:
            live.set_ev_goal("cp", **goal)
        live_slots += live.tick(LiveSample(
            timestamp=at, site_net_kw=b.site_net_kw, storage_kw=dict(b.storage_kw),
            stored_kwh=dict(b.stored_kwh), ev={"cp": EvLive(True, b.ev_kw["cp"], 11.0)},
            secondary=[], import_price=b.import_price, export_price=b.export_price,
            cost_basis=dict(b.cost_basis), devices={"cooler": DeviceLive(0.0, 19.5)}))

    assert len(slots) == len(live_slots) == 6
    for x, y in zip(slots, live_slots):
        for name in ("uncontrolled_cost", "uncontrolled_bill", "uncontrolled_ev_kwh",
                     "uncontrolled_battery_kwh"):
            assert getattr(x, name) == pytest.approx(getattr(y, name), abs=0.02), (x.start, name)
        assert x.devices["cooler"]["unc_kwh"] == pytest.approx(y.devices["cooler"]["unc_kwh"], abs=0.02)
    # What the options did: 4 kWh bought in hour 1 (4 kW, short of 50 %), the car in hour 2, the
    # cooler only from hour 3 on.
    assert slots[1].uncontrolled_battery_kwh == pytest.approx(4.0)
    assert slots[2].uncontrolled_ev_kwh == pytest.approx(11.0)
    assert sum(s.devices["cooler"]["unc_kwh"] for s in slots[:3]) == pytest.approx(0.0, abs=1e-9)
    assert slots[3].devices["cooler"]["unc_kwh"] > 0.5
