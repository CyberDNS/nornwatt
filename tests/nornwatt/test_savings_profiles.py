"""Comparison profiles: uncontrolled houses with fewer devices or other
charger behaviours (core/savings/profiles, core/savings UncontrolledHouse)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from nornwatt.core.models import StorageConstraints
from nornwatt.core.savings import (
    BATTERIES,
    PLUG_IN,
    PV,
    PV_SURPLUS,
    START_AT,
    LiveSample,
    SavingsTracker,
    UncontrolledHouse,
)
from nornwatt.core.savings.profiles import (
    BUILTIN,
    USER,
    Profile,
    Site,
    applicable_builtins,
    check_entity_id,
    check_settings,
    display_name,
    from_charger_params,
    resolve,
    same_as_user,
)

T0 = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
BAT = StorageConstraints(
    device_id="bat", capacity_kwh=10.0, max_charge_kw=4.0, max_discharge_kw=4.0,
    charge_efficiency=1.0, discharge_efficiency=1.0, min_soc_pct=0.0,
)
IMPORT, EXPORT = 0.30, 0.08


def _sample(minute: int, *, site_kw: float, battery_kw: float, stored: float,
            pv_kw: float | None) -> LiveSample:
    return LiveSample(
        timestamp=T0 + timedelta(minutes=minute), site_net_kw=site_kw,
        storage_kw={"bat": battery_kw}, stored_kwh={"bat": stored}, ev={}, secondary=[],
        import_price=IMPORT, export_price=EXPORT, cost_basis={"bat": 0.20}, pv_kw=pv_kw,
    )


def _slot(house: UncontrolledHouse, *, site_kw: float, battery_kw: float, pv_kw: float | None,
          missing_pv_at: int | None = None):
    """One 15-minute slot of 1-minute samples; the battery holds 5 kWh at
    0.20 €/kWh and moves *battery_kw*."""
    tracker = SavingsTracker([BAT], step_minutes=15, house=house)
    tracker.tick(_sample(-1, site_kw=site_kw, battery_kw=battery_kw, stored=5.0, pv_kw=pv_kw))
    slots = []
    for minute in range(17):
        stored = 5.0 + battery_kw * (minute + 1) / 60.0
        pv = None if minute == missing_pv_at else pv_kw
        slots += tracker.tick(_sample(minute, site_kw=site_kw, battery_kw=battery_kw,
                                      stored=stored, pv_kw=pv))
    return tracker, next(s for s in slots if s.start == T0)


def test_without_pv_and_battery_the_pv_saved_everything() -> None:
    """Load 2 kW, PV 3 kW, 1 kW fed in: the house without PV imports 2 kW."""
    _, slot = _slot(UncontrolledHouse(pv=False, absent=frozenset({"bat"})),
                    site_kw=-1.0, battery_kw=0.0, pv_kw=3.0)
    q = 0.25
    assert slot.uncontrolled_cost == pytest.approx(2.0 * q * IMPORT)
    assert slot.real_cost == pytest.approx(-1.0 * q * EXPORT)
    assert slot.components[PV] == pytest.approx(2.0 * q * IMPORT + 1.0 * q * EXPORT)
    assert slot.components[BATTERIES] == pytest.approx(0.0, abs=1e-9)
    assert sum(slot.components.values()) == pytest.approx(slot.saving)


def test_without_a_battery_it_stores_nothing_and_holds_the_real_energy_at_cost() -> None:
    """At night the real battery covers the 2 kW load from 0.20 €/kWh energy;
    the house without it imports at 0.30."""
    tracker, slot = _slot(UncontrolledHouse(absent=frozenset({"bat"})),
                          site_kw=0.0, battery_kw=-2.0, pv_kw=0.0)
    q = 0.25
    assert slot.uncontrolled_cost == pytest.approx(2.0 * q * IMPORT)
    assert slot.saving == pytest.approx(2.0 * q * (IMPORT - 0.20))
    assert slot.components[BATTERIES] == pytest.approx(slot.saving)
    assert PV not in slot.components
    assert "bat" not in tracker.state.unc and "bat" not in slot.uncontrolled_stored
    # Held for later: the real battery's usable energy at its cost, with
    # nothing set aside (its saving is booked when the energy is used).
    held = tracker.held()[BATTERIES]
    led = tracker.state.real["bat"]
    usable = led.stored_kwh             # min SoC 0
    assert held["kwh"] == pytest.approx(usable, abs=1e-4)
    assert held["open_eur"] == 0.0 and held["open_kwh"] == 0.0
    assert held["held_eur"] == pytest.approx(usable * led.paid_per_kwh, abs=1e-4)


def test_pv_component_and_batteries_add_up_to_the_total() -> None:
    """No PV in the uncontrolled house, but its battery: the real battery
    stores the 1 kW surplus, the uncontrolled one has none to store."""
    _, slot = _slot(UncontrolledHouse(pv=False), site_kw=0.0, battery_kw=1.0, pv_kw=3.0)
    q = 0.25
    # Load 2 kW: the uncontrolled battery covers it, so with the PV on those
    # flows all 3 kW would have been fed in.
    assert slot.uncontrolled_battery_kwh == pytest.approx(-2.0 * q)
    assert slot.components[PV] == pytest.approx(3.0 * q * EXPORT)
    assert slot.components[PV] + slot.components[BATTERIES] == pytest.approx(slot.saving)


def test_a_missing_pv_reading_is_a_gap_without_pv_only() -> None:
    _, gap = _slot(UncontrolledHouse(pv=False), site_kw=1.0, battery_kw=0.0, pv_kw=0.0,
                         missing_pv_at=5)
    _, full = _slot(UncontrolledHouse(), site_kw=1.0, battery_kw=0.0, pv_kw=0.0, missing_pv_at=5)
    assert full.hours == pytest.approx(0.25)
    assert gap.hours == pytest.approx(0.25 - 1 / 60)


# ── Profiles on the devices ──────────────────────────────────────────────────

SITE = Site(pv="pv", batteries=["bat"], chargers={"wb": 1.4}, devices=["hp"],
            labels={"pv": "Roof", "bat": "Battery", "wb": "Wallbox", "hp": "Heat pump"})


def _user(settings: dict) -> Profile:
    return Profile(2, "Mine", USER, "mine", T0, settings)


def _builtin(key: str) -> Profile:
    return Profile(3, key, BUILTIN, f"savings_{key}", T0, key=key)


def test_builtins_follow_the_devices() -> None:
    assert [b.key for b in applicable_builtins(SITE)] == [
        "without_pv_and_battery", "pv_only", "pv_battery",
        "pv_battery_cars_night", "pv_battery_cars_pv_surplus"]
    assert [display_name(b, SITE) for b in applicable_builtins(SITE)] == [
        "No PV/battery, cars charge at plug-in", "PV only, cars charge at plug-in",
        "PV + battery, cars charge at plug-in",
        "PV + battery, cars on a night timer", "PV + battery, cars on a smart wallbox"]
    # Without a charger no level has cars to name; keys and entity ids stay.
    no_car = Site(pv="pv", batteries=["bat"])
    assert [display_name(b, no_car) for b in applicable_builtins(no_car)] == [
        "No PV/battery", "PV only", "PV + battery"]
    assert [b.key for b in applicable_builtins(no_car)] == [
        "without_pv_and_battery", "pv_only", "pv_battery"]
    # No battery: "PV + battery" is "PV only"; no charger: no charger levels.
    assert [b.key for b in applicable_builtins(Site(pv="pv"))] == [
        "without_pv_and_battery", "pv_only"]
    # No PV: one level only, and no charger levels that need PV.
    assert [b.key for b in applicable_builtins(Site(batteries=["bat"], chargers={"wb": 1.4}))] == [
        "without_pv_and_battery", "pv_battery"]
    assert applicable_builtins(Site()) == [applicable_builtins(Site(pv="pv"))[0]]


def test_a_builtin_that_is_a_user_profile_is_not_listed() -> None:
    def builtin(pid: int, key: str) -> Profile:
        return Profile(pid, key, BUILTIN, f"savings_{key}", T0, key=key)

    builtins = [builtin(3, "pv_battery"), builtin(4, "pv_battery_cars_night"), builtin(5, "pv_only")]
    # Profile 1 of most installations: everything there, chargers at once.
    at_once = Profile(1, "Without Nornwatt", USER, "savings", T0,
                      {"pv": True, "batteries": {"bat": True}, "chargers": {"wb": {"baseline": PLUG_IN}}})
    assert same_as_user([at_once, *builtins], SITE) == {3: 1}
    # The night timer at the built-in's time is that level; a minute later it is not.
    night = {"pv": True, "chargers": {"wb": {"baseline": START_AT, "start": "22:00"}}}
    assert same_as_user([_user(night), *builtins], SITE) == {4: 2}
    later = {"pv": True, "chargers": {"wb": {"baseline": START_AT, "start": "22:01"}}}
    assert same_as_user([_user(later), *builtins], SITE) == {}
    # No user profile like it (deleted): listed again.
    assert same_as_user(builtins, SITE) == {}


def test_builtins_resolve_to_their_house() -> None:
    none = resolve(_builtin("without_pv_and_battery"), SITE)
    assert none.house == UncontrolledHouse(pv=False, absent=frozenset({"bat"}))
    assert none.chargers["wb"].profile == PLUG_IN
    night = resolve(_builtin("pv_battery_cars_night"), SITE)
    assert night.house == UncontrolledHouse()
    assert (night.chargers["wb"].profile, night.chargers["wb"].start_minute) == (START_AT, 22 * 60)


def test_without_pv_a_charger_charges_at_once() -> None:
    resolved = resolve(_user({"pv": False, "chargers": {"wb": {"baseline": PV_SURPLUS}}}), SITE)
    assert resolved.chargers["wb"].profile == PLUG_IN
    _, problems = check_settings(SITE, {"pv": False, "chargers": {"wb": {"baseline": PV_SURPLUS}}})
    assert problems and "PV surplus" in problems[0]


def test_a_device_added_later_runs_with_its_default() -> None:
    old = _user({"pv": True, "batteries": {}, "chargers": {}})
    resolved = resolve(old, SITE)
    entries = {d["device_id"]: d for d in resolved.devices}
    assert entries["bat"]["setting"] == "present" and entries["bat"]["added"]
    assert entries["wb"]["setting"] == PLUG_IN and entries["wb"]["added"]
    assert not entries["pv"]["added"]
    # A device that is gone is left out.
    gone = resolve(_user({"batteries": {"old": False}}), SITE)
    assert "old" not in {d["device_id"] for d in gone.devices}
    assert gone.house.absent == frozenset()


def test_profile_one_from_the_former_charger_settings() -> None:
    settings = from_charger_params(SITE, {"wb": {"baseline": START_AT, "baseline_start": "23:30"}})
    assert settings == {"pv": True, "batteries": {"bat": True},
                        "chargers": {"wb": {"baseline": START_AT, "start": "23:30"}}}
    # Not set: at once when plugged in.
    assert from_charger_params(SITE, {})["chargers"]["wb"]["baseline"] == PLUG_IN


def test_entity_ids() -> None:
    assert check_entity_id("a" * 40, []) is None
    assert check_entity_id("a" * 41, []) is not None
    assert check_entity_id("", []) is not None
    assert check_entity_id("My-Id", []) is not None
    assert check_entity_id("mine", ["mine"]) is not None
    assert check_entity_id("savings_pv_only", []) is not None


# ── Home Assistant entities ──────────────────────────────────────────────────


def test_profile_one_keeps_its_entities_others_get_their_own() -> None:
    from nornwatt.mqtt.savings_entities import (
        _savings_discovery_configs,
        savings_entities,
    )

    first = _savings_discovery_configs()
    assert [c["unique_id"] for _, c in first] == [
        "nw_savings_real", "nw_savings_planned_today", "nw_savings_planned_tomorrow"]
    assert first[0][1]["name"] == "Settled savings" and "default_entity_id" not in first[0][1]
    assert first[0][1]["state_topic"] == "nornwatt/kpi/savings"
    mine = _savings_discovery_configs("mine", "Mine")
    assert [c["unique_id"] for _, c in mine] == [
        "nw_mine_real", "nw_mine_planned_today", "nw_mine_planned_tomorrow"]
    assert mine[0][1]["name"] == "Settled savings (Mine)"
    assert mine[0][1]["default_entity_id"] == "sensor.nornwatt_mine_real"
    assert mine[0][1]["state_topic"] == "nornwatt/kpi/mine"
    assert [e["entity_id"] for e in savings_entities("savings_pv_only")] == [
        "sensor.nornwatt_savings_pv_only_real", "sensor.nornwatt_savings_pv_only_planned_today",
        "sensor.nornwatt_savings_pv_only_planned_tomorrow"]


# ── Server: profiles with their storage ──────────────────────────────────────


async def _app(tmp_path):
    from types import SimpleNamespace

    from test_savings import BAT as SERVER_BAT
    from test_savings import TestServerWiring

    app = await TestServerWiring()._app(tmp_path)
    app._optimizer = SimpleNamespace(step_minutes=15)
    app._power_charges = None
    app._pv_device_id = "pv"
    assert app._storage_constraints == [SERVER_BAT]
    return app


def _row(start: datetime, saving: float):
    from nornwatt.core.savings import SavingsSlot

    return SavingsSlot(start, 0.25, 1.0 - saving, 1.0, 1.0 - saving, 1.0, 0.0,
                       components={BATTERIES: saving})


async def test_the_uncontrolled_house_of_before_becomes_profile_one(tmp_path) -> None:
    app = await _app(tmp_path)
    try:
        start = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(hours=2)
        start -= timedelta(minutes=start.minute % 15)
        await app._storage.save_savings_slot(_row(start, 0.1))
        before = await app._storage.query_savings_slots(start, start + timedelta(hours=1))
        await app._setup_profiles()
        profiles = {p.id: p for p in app._profiles.values()}
        first = profiles[1]
        assert (first.name, first.kind, first.entity_id) == ("Without Nornwatt", USER, "savings")
        assert first.created_at == start
        assert [p.key for p in profiles.values() if p.kind == BUILTIN] == [
            "without_pv_and_battery", "pv_only", "pv_battery"]
        assert await app._storage.query_savings_slots(start, start + timedelta(hours=1)) == before
        assert app._savings is app._profile_trackers[1]
        # A second start adds nothing.
        await app._setup_profiles()
        assert len(await app._storage.load_savings_profiles()) == 4
    finally:
        await app._storage.stop()


async def test_stored_builtins_show_the_names_of_the_code(tmp_path) -> None:
    app = await _app(tmp_path)
    try:
        await app._setup_profiles()
        before = {p.key: (p.id, p.entity_id) for p in app._profiles.values() if p.kind == BUILTIN}
        await app._storage._db.execute(
            "UPDATE savings_profiles SET name = 'Without PV and battery' WHERE key = 'without_pv_and_battery'")
        await app._storage._db.execute(
            "UPDATE savings_profiles SET name = 'PV + battery without Nornwatt' WHERE key = 'pv_battery'")
        await app._storage._db.commit()
        await app._setup_profiles()
        builtins = [p for p in app._profiles.values() if p.kind == BUILTIN]
        assert [p.name for p in builtins] == ["No PV/battery", "PV only", "PV + battery"]
        assert {p.key: (p.id, p.entity_id) for p in builtins} == before
    finally:
        await app._storage.stop()


async def test_create_and_delete_a_profile(tmp_path) -> None:
    import httpx

    from nornwatt.core.savings import BASELINE_VERSION
    from nornwatt.core.savings.profiles import MAX_USER_PROFILES

    app = await _app(tmp_path)
    try:
        await app._setup_profiles()
        app._profile_trackers[1].state.baseline = BASELINE_VERSION
        transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
            bad = await c.post("/api/savings/profiles", json={
                "name": "No battery", "entity_id": "savings_pv_only", "settings": {}})
            assert bad.status_code == 400 and "used by another profile" in bad.json()["detail"]
            made = (await c.post("/api/savings/profiles", json={
                "name": "No battery", "entity_id": "no_battery",
                "settings": {"pv": True, "batteries": {"bat": False}}})).json()
            pid = made["id"]
            assert made["pending"] and made["since"] is None
            assert {d["device_id"]: d["setting"] for d in made["devices"]}["bat"] == "absent"
            # Each profile reads its own rows.
            start = datetime.now(UTC) - timedelta(hours=1)
            start -= timedelta(minutes=start.minute % 15, seconds=start.second,
                               microseconds=start.microsecond)
            await app._storage.save_savings_slot(_row(start, 0.1))
            await app._storage.save_savings_slot(_row(start, 0.3), profile=pid)
            one = (await c.get("/api/savings", params={"days": 1})).json()
            mine = (await c.get("/api/savings", params={"days": 1, "profile": pid})).json()
            assert (one["profile"], mine["profile"]) == (1, pid)
            assert one["totals"]["saved"] == pytest.approx(0.1)
            assert mine["totals"]["saved"] == pytest.approx(0.3)
            assert mine["since"] == start.isoformat()
            assert (await c.get("/api/savings", params={"profile": 999})).status_code == 404
            # Built-ins cannot be deleted; a user profile goes with its rows.
            builtin = next(p.id for p in app._profiles.values() if p.kind == BUILTIN)
            assert (await c.delete(f"/api/savings/profiles/{builtin}")).status_code == 400
            assert (await c.delete(f"/api/savings/profiles/{pid}")).status_code == 200
            assert pid not in {p["id"] for p in (await c.get("/api/savings/profiles")).json()["profiles"]}
            assert pid not in {r["id"] for r in await app._storage.load_savings_profiles()}
            # The limit: profile 1 and MAX_USER_PROFILES - 1 more.
            for n in range(MAX_USER_PROFILES - 1):
                assert (await c.post("/api/savings/profiles", json={
                    "name": f"P{n}", "entity_id": f"p{n}", "settings": {}})).status_code == 200
            over = await c.post("/api/savings/profiles", json={
                "name": "One more", "entity_id": "one_more", "settings": {}})
            assert over.status_code == 400 and "at most" in over.json()["detail"]
    finally:
        await app._storage.stop()


async def test_a_profile_with_a_battery_option_is_described_with_its_timer(tmp_path) -> None:
    import httpx

    from nornwatt.core.savings import BASELINE_VERSION

    app = await _app(tmp_path)
    try:
        await app._setup_profiles()
        app._profile_trackers[1].state.baseline = BASELINE_VERSION
        transport = httpx.ASGITransport(app=app._build_api(), client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://ea") as c:
            listed = (await c.get("/api/savings/profiles")).json()
            battery = next(d for d in listed["devices"] if d["kind"] == "battery")
            assert battery["default"] == {"mode": "present"}
            assert "night_charge" in battery["fields"]["mode"]["choices"]
            assert battery["fields"]["mode"]["choice_help"]["night_charge"]
            bad = await c.post("/api/savings/profiles", json={
                "name": "Night", "entity_id": "night", "settings": {
                    "batteries": {"bat": {"mode": "night_charge", "charge_start": "02:00",
                                          "charge_end": "02:00"}}}})
            assert bad.status_code == 400
            assert "must not start and end at the same time" in bad.json()["detail"]
            made = (await c.post("/api/savings/profiles", json={
                "name": "Night", "entity_id": "night", "settings": {
                    "batteries": {"bat": {"mode": "night_charge", "charge_start": "02:00",
                                          "charge_end": "05:00", "level": 60}}}})).json()
            bat = next(d for d in made["devices"] if d["device_id"] == "bat")
            assert bat["setting"] == "night_charge"
            assert bat["options"] == {"mode": "night_charge", "charge_start": "02:00",
                                      "charge_end": "05:00", "level": 60.0}
            # Its meter as configured, then its timer.
            assert bat["text"].startswith("stores the PV surplus and covers the load at the")
            assert bat["text"].endswith(
                "; from 02:00 to 05:00 it charges from the grid up to 60 % and does not discharge")
            tracker = app._profile_trackers[made["id"]]
            assert set(tracker.house.grid_charge) == {"bat"}
    finally:
        await app._storage.stop()


async def test_a_baseline_change_recomputes_every_profile_one_per_tick(tmp_path) -> None:
    from nornwatt.core.savings import BASELINE_VERSION

    app = await _app(tmp_path)
    try:
        await app._setup_profiles()
        for tracker in app._profile_trackers.values():
            tracker.state.baseline = BASELINE_VERSION - 1
        rebuilt: list[int] = []

        async def rebuild(now, pid=1):
            rebuilt.append(pid)
            app._profile_trackers[pid].state.baseline = BASELINE_VERSION

        async def sample(now, price, states):
            return _sample(0, site_kw=0.0, battery_kw=0.0, stored=5.0, pv_kw=0.0)

        async def nothing(*_):
            return None

        app._rebuild_savings = rebuild
        app._savings_sample = sample
        app._track_projected_savings = nothing
        for _ in range(len(app._profile_trackers) + 1):
            await app._track_savings(T0, IMPORT, {})
        assert rebuilt == list(app._profile_trackers)
    finally:
        await app._storage.stop()


# ── Start-up: profiles are resolved against the complete device list ─────────

STARTUP_CONFIG = """\
backends:
  ocpp:
    port: {ocpp_port}
tariffs:
  grid:
    type: flat_rate
    import_price_eur_per_kwh: 0.30
    default: true
devices:
  - id: grid_meter
    category: meter
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175
  - id: roof
    category: pv
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175
    metered_by: grid_meter
  - id: home_battery
    category: battery
    type: modbus
    profile: sma_sunny_boy_storage
    host: 127.0.0.1:9
    metered_by: grid_meter
    params:
      capacity_kwh: 7.4
      max_charge_kw: 3.0
      max_discharge_kw: 3.0
  - id: wallbox
    category: charger
    type: ocpp
    charge_point_id: garage
    connector_id: 1
    phases: 3
"""

ALL_BUILTINS = ["without_pv_and_battery", "pv_only", "pv_battery",
                "pv_battery_cars_night", "pv_battery_cars_pv_surplus"]


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_startup_records_every_builtin_against_the_known_pv(tmp_path, monkeypatch) -> None:
    from nornwatt.server import Application

    config = tmp_path / "config.yaml"
    config.write_text(STARTUP_CONFIG.format(ocpp_port=_free_port()))
    monkeypatch.setenv("NORNWATT_PORT", str(_free_port()))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    app = Application(config_path=config, db_path=tmp_path / "data" / "history.db")
    # Bounded: a start that fails half-way must fail the test, not hang it.
    try:
        await asyncio.wait_for(app.start(), 10)
        assert app._pv_device_id == "roof"
        builtins = [p for p in app._profiles.values() if p.kind == BUILTIN]
        assert [p.key for p in builtins] == ALL_BUILTINS
        assert all(p.id in app._profile_trackers for p in builtins)
        no_pv = app._profile_trackers[builtins[0].id]
        assert no_pv.house.pv is False
        assert no_pv.house.absent == frozenset({"home_battery"})
        assert app._profile_trackers[builtins[1].id].house.pv is True
        # The listing too; the plug-in level is recorded but not listed here:
        # user profile 1 (the wallbox's own setting) is the same house.
        listed = [p["key"] for p in (await app._profiles_json())["profiles"] if p["kind"] == BUILTIN]
        assert listed == [k for k in ALL_BUILTINS if k != "pv_battery"]
    finally:
        await asyncio.wait_for(app.stop(), 10)


async def test_profiles_are_not_resolved_before_the_pv_is_known(tmp_path) -> None:
    app = await _app(tmp_path)
    try:
        app._profile_devices_known = False   # a start-up before step 2 found the PV
        with pytest.raises(RuntimeError, match="before the devices are known"):
            await app._setup_profiles()
        app._profile_devices_known = True
        await app._setup_profiles()
    finally:
        await app._storage.stop()


async def test_an_upgrade_recomputes_every_profile_once(tmp_path, caplog) -> None:
    from nornwatt.core.savings import BASELINE_VERSION, PROFILE_REPAIR, SavingsState

    app = await _app(tmp_path)
    try:
        await app._setup_profiles()
        ids = list(app._profiles)
        # The state of before: recorded and up to date, never repaired.
        for pid in ids:
            await app._storage.save_savings_state(
                SavingsState(baseline=BASELINE_VERSION).to_dict(), profile=pid)
        # A start that saw no PV dropped "PV only" from the listing; its row stays.
        app._pv_device_id = None
        with caplog.at_level("WARNING"):
            await app._setup_profiles()
        assert "is stored but not recorded" in caplog.text
        assert len(await app._storage.load_savings_profiles()) == len(ids)

        app._pv_device_id = "pv"
        await app._setup_profiles()
        assert list(app._profiles) == ids          # none dropped
        assert all(t.state.baseline < BASELINE_VERSION and t.state.repaired == PROFILE_REPAIR
                   for t in app._profile_trackers.values())
        # Recomputed (here: nothing recorded to recompute), the state is saved.
        now = datetime.now(UTC)
        for pid in ids:
            await app._rebuild_savings(now, pid)
        await app._setup_profiles()
        assert all(t.state.baseline == BASELINE_VERSION for t in app._profile_trackers.values())
    finally:
        await app._storage.stop()


async def test_a_tracker_with_another_house_than_listed_is_logged(tmp_path, caplog) -> None:
    app = await _app(tmp_path)
    try:
        await app._setup_profiles()
        with caplog.at_level("WARNING"):
            app._check_profile_houses()
        assert "another house" not in caplog.text
        app._pv_device_id = None
        with caplog.at_level("WARNING"):
            app._check_profile_houses()
        assert "another house than it is listed with" in caplog.text
    finally:
        await app._storage.stop()
