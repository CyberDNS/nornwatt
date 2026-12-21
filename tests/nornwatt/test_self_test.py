"""Device self-test (#218): the steps and verdicts, the control loop's
override, the savings while a battery is tested, storage and the API."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from nornwatt.core.control import (
    SELF_TEST_MODE,
    ControlLoop,
    LiveSituation,
    StorageControlContributor,
)
from nornwatt.core.control.grid_limit import GridLimit
from nornwatt.core.control.ledger import BatteryCostLedger
from nornwatt.core.health import ControlHealth, HealthChecks, HealthSnapshot
from nornwatt.core.models import (
    Behaviour,
    ControlIntent,
    DeviceState,
    EnergyPlan,
    StorageConstraints,
)
from nornwatt.core.savings import LiveSample, SavingsTracker
from nornwatt.core.self_test import (
    BATTERY_EMPTY,
    BATTERY_FULL,
    FAILED,
    FELL_BACK,
    LIMIT,
    LOW_LOAD,
    NO_CAR,
    NO_REACTION,
    NOT_TESTED,
    PASSED,
    RESULT_FAILED,
    RESULT_INCOMPLETE,
    RESULT_PASSED,
    RESULT_STOPPED,
    WRONG_DIRECTION,
    WRONG_SIZE,
    SelfTest,
    StepContext,
    battery_steps,
    charger_steps,
    thermal_steps,
)
from nornwatt.storage.sqlite import SqliteStorageBackend

T0 = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

# A device model: (setpoint now, seconds since it was sent) → measured W.
Model = Callable[[float, float], float]


def follows(delay_s: float = 10.0, factor: float = 1.0) -> Model:
    return lambda sp, t: sp * factor if t >= delay_s else 0.0


def run(test: SelfTest, model: Model, ctx: StepContext | None = None,
        *, limit: Callable[[float], float] | None = None, dt: float = 5.0) -> SelfTest:
    """Drive *test* like the runner and the control loop would: a command
    is sent at the next loop, the device answers by *model*."""
    ctx = ctx or StepContext(soc_pct=50.0, house_load_w=2000.0, plugged=True)
    now = T0
    command = None
    sent = None
    changed_at = now
    current_sp = 0.0
    for _ in range(2000):
        if command is not None:
            sp = limit(command.setpoint_w) if limit else command.setpoint_w
            if sent is None or sent[0] != command.token:
                changed_at = now
                current_sp = sp
            sent = (command.token, sp, now)
        measured = model(current_sp, (now - changed_at).total_seconds())
        command = test.tick(now, ctx, measured_w=measured, measured_at=now, sent=sent)
        if command is None:
            return test
        now += timedelta(seconds=dt)
    raise AssertionError("the test never ended")


def battery(max_kw: float = 3.0) -> SelfTest:
    return SelfTest("bat", "battery", battery_steps(max_kw, max_kw), started_at=T0,
                    min_soc_pct=10.0, max_soc_pct=95.0)


def by_key(test: SelfTest) -> dict[str, Any]:
    return {s.key: s for s in test.steps}


# ── steps and verdicts ───────────────────────────────────────────────────────


def test_a_battery_that_follows_passes_every_step_with_its_reaction_time() -> None:
    test = run(battery(), follows(delay_s=10.0))
    assert test.result == RESULT_PASSED
    steps = by_key(test)
    assert [s.status for s in test.steps] == [PASSED, PASSED, PASSED]
    assert steps["charge"].setpoint_w == 1000.0
    assert steps["discharge"].setpoint_w == -1000.0
    assert steps["charge"].measured_w == pytest.approx(1000.0)
    assert steps["charge"].reaction_s == 10.0
    assert steps["hold"].reaction_s == 0.0


def test_the_test_power_is_capped_by_the_battery() -> None:
    steps = battery_steps(0.8, 0.6)
    assert [s.target_w for s in steps] == [0.0, 800.0, -600.0]


def test_a_reversed_sign_is_the_wrong_direction() -> None:
    test = run(battery(), follows(factor=-1.0))
    steps = by_key(test)
    assert test.result == RESULT_FAILED
    assert steps["charge"].status == FAILED and steps["charge"].reason == WRONG_DIRECTION
    assert "discharged when told to charge" in steps["charge"].message
    assert steps["discharge"].reason == WRONG_DIRECTION


def test_a_setpoint_scaled_wrong_shows_the_factor() -> None:
    test = run(battery(), follows(factor=0.4))
    charge = by_key(test)["charge"]
    assert charge.reason == WRONG_SIZE
    assert charge.factor == pytest.approx(0.4)
    assert "0.4 × the setpoint" in charge.message


def test_kw_read_as_w_is_no_reaction() -> None:
    # 1000 W sent as 1000 kW is clipped by the device; sent as 1 W it does nothing.
    test = run(battery(), follows(factor=0.001))
    assert by_key(test)["charge"].reason == NO_REACTION


def test_a_slow_device_passes_within_the_settling_time() -> None:
    test = run(battery(), follows(delay_s=80.0))
    assert test.result == RESULT_PASSED
    assert by_key(test)["charge"].reaction_s == 80.0


def test_a_device_slower_than_the_settling_time_does_not_react() -> None:
    test = run(battery(), follows(delay_s=100.0))
    charge = by_key(test)["charge"]
    assert charge.status == FAILED and charge.reason == NO_REACTION
    assert "No reaction" in charge.message


def test_a_device_that_reacts_and_falls_back() -> None:
    def model(sp: float, t: float) -> float:
        return sp if 10.0 <= t < 25.0 else 0.0

    test = run(battery(), model)
    charge = by_key(test)["charge"]
    assert charge.reason == FELL_BACK
    assert charge.reaction_s == 10.0
    assert "reacted after 10 s, then fell back" in charge.message


def test_a_stale_first_reading_is_no_reaction() -> None:
    # The reading still shows the previous step's power for a moment, then
    # the reversed one: wrong direction, not "reacted and fell back".
    test = battery()
    test.steps[0].status = PASSED
    test.index = 1
    previous = {"charge": 0.0, "discharge": -1000.0}

    def model(sp: float, t: float) -> float:
        key = "charge" if sp > 0 else "discharge"
        return previous[key] if t < 10 else -sp

    run(test, model)
    steps = by_key(test)
    assert steps["discharge"].reason == WRONG_DIRECTION
    assert steps["discharge"].reaction_s is None


def test_a_reversed_device_that_answers_before_the_first_reading() -> None:
    # The reading already shows the reversed power at the step's first
    # reading: still the wrong direction, not "unchanged".
    test = run(battery(), lambda sp, t: -sp)
    assert by_key(test)["charge"].reason == WRONG_DIRECTION
    assert by_key(test)["discharge"].reason == WRONG_DIRECTION


def test_a_device_that_keeps_running_on_its_own_does_not_react() -> None:
    # It discharges 600 W whatever it is told (its own mode).
    test = run(battery(), lambda sp, t: -600.0)
    steps = by_key(test)
    assert steps["hold"].reason == NO_REACTION and "did not stop" in steps["hold"].message
    assert steps["charge"].reason == NO_REACTION


def test_a_full_battery_skips_charging_and_an_empty_one_discharging() -> None:
    full = run(battery(), follows(), StepContext(soc_pct=94.0, house_load_w=2000.0))
    assert by_key(full)["charge"].status == NOT_TESTED
    assert by_key(full)["charge"].reason == BATTERY_FULL
    assert by_key(full)["discharge"].status == PASSED
    assert full.result == RESULT_INCOMPLETE

    empty = run(battery(), follows(), StepContext(soc_pct=11.0, house_load_w=2000.0))
    assert by_key(empty)["discharge"].reason == BATTERY_EMPTY


def test_discharge_is_capped_to_the_house_load_and_skipped_below_300_w() -> None:
    capped = run(battery(), follows(), StepContext(soc_pct=50.0, house_load_w=600.0))
    assert by_key(capped)["discharge"].setpoint_w == -600.0
    assert by_key(capped)["discharge"].status == PASSED

    low = run(battery(), follows(), StepContext(soc_pct=50.0, house_load_w=200.0))
    assert by_key(low)["discharge"].reason == LOW_LOAD


def test_a_step_held_down_by_a_limit_is_not_tested() -> None:
    test = run(battery(), follows(), limit=lambda sp: min(sp, 400.0))
    charge = by_key(test)["charge"]
    assert charge.status == NOT_TESTED and charge.reason == LIMIT
    assert "+400 W" in charge.message
    assert by_key(test)["discharge"].status == PASSED


def test_a_charger_without_a_car_is_not_tested() -> None:
    test = SelfTest("wb", "charger", charger_steps(1.38, 11.0), started_at=T0)
    run(test, follows(), StepContext(plugged=False))
    assert [s.status for s in test.steps[:-1]] == [NOT_TESTED, NOT_TESTED]
    assert test.steps[0].reason == NO_CAR


def test_a_car_taking_less_than_the_setpoint_passes() -> None:
    test = SelfTest("wb", "charger", charger_steps(1.38, 11.0), started_at=T0)
    assert [s.key for s in test.steps] == ["start", "raise", "stop"]
    run(test, lambda sp, t: min(sp, 1500.0) if t >= 20 else 0.0)
    assert test.result == RESULT_PASSED
    assert "the car took less" in test.steps[1].message


def test_a_charger_that_never_starts() -> None:
    test = SelfTest("wb", "charger", charger_steps(1.38, 11.0), started_at=T0)
    run(test, lambda sp, t: 0.0)
    assert test.steps[0].reason == NO_REACTION
    assert test.steps[2].status == PASSED


def test_a_thermal_load_passes_on_with_half_its_rated_power() -> None:
    test = SelfTest("cooler", "thermal_load", thermal_steps(0.2), started_at=T0)
    run(test, lambda sp, t: 0.6 * sp)
    assert test.result == RESULT_PASSED


def test_stop_ends_the_test_and_it_round_trips() -> None:
    test = battery()
    command = test.tick(T0, StepContext(soc_pct=50.0))
    assert command is not None and command.setpoint_w == 0.0 and command.behaviour == "hold"
    copy = SelfTest.from_dict(test.to_dict())
    assert copy.current is not None and copy.current.key == "hold"
    copy.stop(T0 + timedelta(seconds=20), "Stopped by the user.")
    assert copy.result == RESULT_STOPPED and copy.finished
    assert copy.tick(T0, StepContext()) is None
    public = copy.public()
    assert public["running"] is False and "samples" not in public["steps"][0]


# ── control loop: the override ───────────────────────────────────────────────


def _bat(did: str) -> StorageControlContributor:
    return StorageControlContributor(StorageConstraints(
        device_id=did, capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
        min_soc_pct=10.0, max_soc_pct=95.0,
    ))


def _live(grid_w: float, states: dict[str, float]) -> LiveSituation:
    return LiveSituation(
        timestamp=T0, grid_power_w=grid_w, dt_hours=0.0,
        device_states={d: DeviceState(device_id=d, power_w=w, soc_pct=50.0) for d, w in states.items()},
        current_price_eur_per_kwh=0.30, pv_opportunity_price_eur_per_kwh=0.08,
    )


def _plan(*intents: ControlIntent) -> EnergyPlan:
    return EnergyPlan(created_at=T0, intents=list(intents))


def _setpoints(loop: ControlLoop, grid_w: float, states: dict[str, float]) -> dict[str, Any]:
    return {d: (sp, mode) for d, sp, mode in loop.describe_setpoints(_live(grid_w, states))}


def test_an_overridden_battery_gets_its_setpoint_and_the_others_are_planned_without_it() -> None:
    loop = ControlLoop(ledger=BatteryCostLedger(), contributors=[_bat("a"), _bat("b")])
    loop.update_plan(_plan(
        ControlIntent(device_id="a", timestep=T0, power_kw=-2.0),
        ControlIntent(device_id="b", timestep=T0, power_kw=-2.0),
    ))
    # The house draws 1500 W.  a charges 1000 W for its test: b covers the
    # house, not a's charge.
    loop.set_override("a", 1000.0, "charge", token=7)
    rows = _setpoints(loop, 2500.0, {"a": 1000.0, "b": 0.0})
    assert rows["a"] == (1000.0, SELF_TEST_MODE)
    assert loop.last_behaviours["a"] == Behaviour.CHARGE
    assert rows["b"][0] == pytest.approx(-1500.0, abs=1.0)
    # a discharges 1000 W for its test (b covers all of the house now): b
    # steps back to what is left, so a has load to discharge into.
    loop.set_override("a", -1000.0, "discharge", token=8)
    rows = _setpoints(loop, 0.0, {"a": 0.0, "b": -1500.0})
    assert rows["a"] == (-1000.0, SELF_TEST_MODE)
    assert rows["b"][0] == pytest.approx(-500.0, abs=1.0)
    loop.clear_override("a")
    assert _setpoints(loop, 1500.0, {"a": 0.0, "b": 0.0})["a"][1] != SELF_TEST_MODE


def test_an_override_is_held_down_by_the_grid_limit() -> None:
    loop = ControlLoop(ledger=BatteryCostLedger(), contributors=[_bat("a")],
                       grid_limit=GridLimit(max_import_w=3000.0))
    loop.update_plan(_plan(ControlIntent(device_id="a", timestep=T0, power_kw=0.0)))
    loop.set_override("a", 1000.0, "charge")
    [(_, sp, _)] = loop.describe_setpoints(_live(2800.0, {"a": 0.0}))
    assert sp is not None and sp < 1000.0


async def test_an_override_is_sent_to_an_observed_device() -> None:
    sent: list[Any] = []

    async def record(command: Any) -> None:
        sent.append(command)

    loop = ControlLoop(ledger=BatteryCostLedger(), contributors=[_bat("a")])
    loop.update_plan(_plan(ControlIntent(device_id="a", timestep=T0, power_kw=0.0)))
    registry = SimpleNamespace(get=lambda did: SimpleNamespace(send_command=record))
    await loop.tick(_live(500.0, {"a": 0.0}), registry, observed={"a"})  # type: ignore[arg-type]
    assert sent == []
    loop.set_override("a", -800.0, "discharge", token=3)
    await loop.tick(_live(500.0, {"a": 0.0}), registry, observed={"a"})  # type: ignore[arg-type]
    assert [(c.value, c.behaviour) for c in sent] == [(-800.0, Behaviour.DISCHARGE)]
    assert loop.override_sent["a"].token == 3 and loop.override_sent["a"].setpoint_w == -800.0
    # Released by the fail-safe: nothing is sent, and the test sees it.
    await loop.tick(_live(500.0, {"a": 0.0}), registry, send_commands=False)  # type: ignore[arg-type]
    assert len(sent) == 1 and loop.override_sent["a"].setpoint_w is None


def test_a_device_under_test_raises_no_not_following_alert() -> None:
    control = ControlHealth("bat", "Battery", "battery", setpoint_w=1000.0, behaviour="charge",
                            measured_w=-1000.0, soc_pct=50.0)
    checks = HealthChecks()
    assert checks.run(HealthSnapshot(now=T0, uptime_s=3600.0, controls=(control,)))
    assert checks.run(HealthSnapshot(now=T0, uptime_s=3600.0, controls=(control,),
                                     under_test=frozenset({"bat"}))) == []


# ── savings: the test's energy is booked in both houses ─────────────────────


def _battery_c() -> StorageConstraints:
    return StorageConstraints(
        device_id="bat", capacity_kwh=10.0, max_charge_kw=3.0, max_discharge_kw=3.0,
        charge_efficiency=1.0, discharge_efficiency=1.0, min_soc_pct=10.0, max_soc_pct=100.0,
    )


def _saving(mirrored: bool, neutral: bool = True) -> tuple[float, list]:
    """House load 1 kW, no PV.  The battery charges 1 kW for 2 min, then
    discharges 1 kW for 2 min (the self-test).  *neutral*: with neutral
    holding (False: plain accounting)."""
    tracker = SavingsTracker([_battery_c()], step_minutes=15)
    tracker.neutral = neutral
    stored = 5.0
    slots = []
    flows = [0.0] + [1.0] * 24 + [-1.0] * 24 + [0.0] * 132
    for i, kw in enumerate(flows):
        t = T0 + timedelta(seconds=5 * i)
        stored += kw * 5 / 3600
        slots += tracker.tick(LiveSample(
            timestamp=t, site_net_kw=1.0 + kw, storage_kw={"bat": kw}, stored_kwh={"bat": stored},
            ev={}, secondary=[], import_price=0.30, export_price=0.08, pv_kw=0.0,
            mirrored=frozenset({"bat"}) if mirrored else frozenset(),
        ))
    assert slots
    return sum(s.saving for s in slots), slots


def test_a_mirrored_self_test_is_neither_saving_nor_loss() -> None:
    saving, slots = _saving(mirrored=True)
    assert saving == pytest.approx(0.0, abs=1e-6)
    assert slots[0].mirrored_kwh["bat"] == pytest.approx(0.0667, abs=0.002)
    assert sum(s.held["batteries"]["open_eur"] for s in slots[-1:]) == pytest.approx(0.0, abs=1e-6)
    # Without the mirror, the uncontrolled battery covers the load while the
    # real one holds: the real house paid first, so the difference is open
    # money of the batteries, not booked; plain accounting books it as a loss.
    _booked, unmirrored = _saving(mirrored=False)
    assert unmirrored[-1].held["batteries"]["open_eur"] > 0.001
    assert _saving(mirrored=False, neutral=False)[0] < -0.001


# ── storage and restart ──────────────────────────────────────────────────────


async def test_self_tests_are_stored_and_only_the_last_five_kept(tmp_path: Path) -> None:
    db = SqliteStorageBackend(tmp_path / "h.db")
    await db.start()
    try:
        running = await db.save_self_test(None, "bat", T0, None, battery().to_dict())
        assert [r["id"] for r in await db.load_self_tests(running=True)] == [running]
        for i in range(7):
            t = T0 + timedelta(hours=i + 1)
            test_id = await db.save_self_test(None, "bat", t, None, battery().to_dict())
            await db.save_self_test(test_id, "bat", t, t + timedelta(minutes=8), battery().to_dict())
        finished = await db.load_self_tests("bat", running=False)
        assert len(finished) == 5
        assert finished[0]["started_at"] == T0 + timedelta(hours=7)
        assert len(await db.load_self_tests(running=True)) == 1   # the running one stays
    finally:
        await db.stop()


async def test_a_test_interrupted_by_a_restart_is_closed_and_its_device_released(
    tmp_path: Path,
) -> None:
    from nornwatt.server.self_test_api import SelfTestRunner

    db = SqliteStorageBackend(tmp_path / "h.db")
    await db.start()
    released: list[str] = []

    async def release(device: Any) -> None:
        released.append(device.device_id)

    test = battery()
    test.tick(T0, StepContext(soc_pct=50.0))
    await db.save_self_test(None, "bat", T0, None, test.to_dict())
    app = SimpleNamespace(
        _storage=db, _dry_run=False, _release_device=release,
        _cfg=SimpleNamespace(devices={"bat": SimpleNamespace(controlled_by=None)}),
        _registry=SimpleNamespace(get=lambda did: SimpleNamespace(device_id=did)),
    )
    try:
        await SelfTestRunner(app).recover()  # type: ignore[arg-type]
        assert released == ["bat"]
        [row] = await db.load_self_tests("bat")
        assert row["finished_at"] is not None
        assert row["state"]["result"] == RESULT_STOPPED
        assert row["state"]["message"] == "Interrupted by a restart."
    finally:
        await db.stop()


# ── API ──────────────────────────────────────────────────────────────────────

CONFIG = """\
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
"""


@pytest.fixture
async def running(tmp_path: Path, monkeypatch) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    from nornwatt.server import Application

    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setenv("NORNWATT_PORT", str(port))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    app = Application(config_path=config, db_path=tmp_path / "data" / "history.db")
    await app.start()
    await asyncio.wait_for(app._first_poll_done.wait(), 30)
    transport = httpx.ASGITransport(app=app._api, client=("127.0.0.1", 1))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client
    finally:
        app._dry_run = True
        await app.stop()


class _FakeBattery:
    device_id = "home_battery"

    def __init__(self) -> None:
        self.sp = 0.0
        self.releases = 0

    async def get_state(self) -> DeviceState:
        return DeviceState(device_id=self.device_id, power_w=self.sp, soc_pct=50.0)

    async def release(self) -> None:
        self.releases += 1


def _ready(app: Any, monkeypatch: pytest.MonkeyPatch) -> _FakeBattery:
    """Make the app commanding (not a dry run, a fresh plan) with a fake battery."""
    fake = _FakeBattery()
    now = datetime.now(UTC)
    app._dry_run = False
    app._control_loop.update_plan(EnergyPlan(created_at=now, intents=[
        ControlIntent(device_id="home_battery", timestep=now, power_kw=0.0)]))
    app._failsafe.released = False
    monkeypatch.setattr(app._registry, "get", lambda did: fake if did == "home_battery" else None)
    monkeypatch.setattr(app, "_run_plan", lambda: asyncio.sleep(0))
    return fake


async def test_the_api_refuses_a_test_in_a_dry_run(running) -> None:
    _app, client = running
    resp = await client.post("/api/devices/home_battery/self-test", json={})
    assert resp.status_code == 409 and "dry-run" in resp.json()["detail"]
    resp = await client.get("/api/devices/home_battery/self-test")
    assert resp.json()["available"] is True and resp.json()["running"] is None
    assert (await client.get("/api/devices/grid_meter/self-test")).json()["available"] is False
    assert (await client.get("/api/devices/nope/self-test")).status_code == 404


async def test_the_api_starts_and_stops_one_test_at_a_time(running, monkeypatch) -> None:
    app, client = running
    fake = _ready(app, monkeypatch)
    try:
        resp = await client.post("/api/devices/home_battery/self-test", json={})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["running"]["device_id"] == "home_battery"
        assert [s["key"] for s in body["running"]["steps"]] == ["hold", "charge", "discharge"]
        await asyncio.sleep(0.05)
        assert app._control_loop.overrides["home_battery"].setpoint_w == 0.0

        again = await client.post("/api/devices/home_battery/self-test", json={})
        assert again.status_code == 409 and "is running" in again.json()["detail"]

        resp = await client.delete("/api/devices/home_battery/self-test")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["running"] is None
        assert body["last"]["result"] == RESULT_STOPPED
        assert body["last"]["message"] == "Stopped by the user."
        assert app._control_loop.overrides == {}
        assert fake.releases == 1
        overview = (await client.get("/api/self-tests")).json()
        assert overview["last"]["home_battery"]["result"] == RESULT_STOPPED
        assert (await client.delete("/api/devices/home_battery/self-test")).status_code == 409
    finally:
        app._dry_run = True
