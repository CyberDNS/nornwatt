"""Alerts (#67): raise and clear with hysteresis, the health checks, and the
channels — Home Assistant notifications, push, MQTT entities, the history."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers.fake_ha_client import FakeHAClient

from nornwatt.core.alerts import Alert, AlertDef, AlertRegistry, Finding, Severity
from nornwatt.core.health import (
    CarChargeHealth,
    ConnectionHealth,
    ControlHealth,
    DeviceHealth,
    HealthChecks,
    HealthSettings,
    HealthSnapshot,
    PlanningHealth,
    catalog,
    prices_missing_for,
    time_limit_counts,
)
from nornwatt.core.models import ForecastQuantity, SolveStats
from nornwatt.mqtt.alert_entities import _alert_discovery_configs, _alert_payload
from nornwatt.server.alert_channels import (
    AlertNotifier,
    NotifierSettings,
    notification_id,
)
from nornwatt.server.alerting import AlertService
from nornwatt.storage.sqlite import SqliteStorageBackend

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def _at(minutes: float) -> datetime:
    return NOW + timedelta(minutes=minutes)


def _finding(**kw) -> Finding:
    base = {"kind": "device_unavailable", "severity": Severity.WARNING, "title": "Meter is not responding",
                "device_id": "meter", "raise_after_s": 300, "clear_after_s": 60}
    return Finding(**{**base, **kw})


# ── Registry ──────────────────────────────────────────────────────────────────


def test_a_problem_is_an_alert_only_after_it_lasted() -> None:
    registry = AlertRegistry()
    assert not registry.evaluate([_finding()], _at(0))
    assert not registry.evaluate([_finding()], _at(4))

    changes = registry.evaluate([_finding()], _at(5))

    [alert] = changes.raised
    assert alert.key == "device_unavailable.meter"
    assert alert.since == _at(0) and alert.raised_at == _at(5)
    assert registry.active == [alert]


def test_a_short_problem_raises_nothing_and_starts_over() -> None:
    registry = AlertRegistry()
    registry.evaluate([_finding()], _at(0))
    registry.evaluate([], _at(2))        # gone again
    registry.evaluate([_finding()], _at(3))

    assert not registry.evaluate([_finding()], _at(7))   # 4 min since it came back
    assert registry.evaluate([_finding()], _at(8)).raised


def test_an_alert_is_cleared_only_after_the_problem_stayed_away() -> None:
    registry = AlertRegistry()
    registry.evaluate([_finding(raise_after_s=0)], _at(0))

    assert not registry.evaluate([], _at(0.5))           # gone for 30 s: still active
    assert not registry.evaluate([_finding(raise_after_s=0)], _at(0.8))   # back: the same alert
    assert not registry.evaluate([], _at(1.5))           # gone for 42 s
    assert registry.active

    changes = registry.evaluate([], _at(2))              # gone for more than a minute
    [cleared] = changes.cleared
    assert cleared.cleared_at == _at(2) and not cleared.active and cleared.since == _at(0)
    assert registry.active == [] and registry.history == [cleared]


def test_an_alert_escalates_once_when_it_lasts() -> None:
    registry = AlertRegistry()
    finding = _finding(raise_after_s=0, escalate_to=Severity.CRITICAL, escalate_after_s=1800)
    registry.evaluate([finding], _at(0))
    assert registry.active[0].severity is Severity.WARNING
    assert not registry.evaluate([finding], _at(29))

    changes = registry.evaluate([finding], _at(30))

    assert [a.severity for a in changes.escalated] == [Severity.CRITICAL]
    assert not registry.evaluate([finding], _at(31))
    assert registry.highest_severity() is Severity.CRITICAL


def test_a_changing_message_is_not_a_change() -> None:
    registry = AlertRegistry()
    registry.evaluate([_finding(raise_after_s=0, message="sends +3000 W, measures +10 W")], _at(0))

    assert not registry.evaluate([_finding(raise_after_s=0, message="sends +3000 W, measures +12 W")], _at(1))
    assert registry.active[0].message == "sends +3000 W, measures +12 W"


def test_active_alerts_are_ordered_by_severity_then_age() -> None:
    registry = AlertRegistry()
    registry.evaluate([_finding(raise_after_s=0, device_id="a")], _at(0))
    registry.evaluate([
        _finding(raise_after_s=0, device_id="a"),
        _finding(raise_after_s=0, device_id="b", severity=Severity.CRITICAL),
        _finding(raise_after_s=0, device_id="c", severity=Severity.INFO),
    ], _at(1))

    assert [a.device_id for a in registry.active] == ["b", "a", "c"]
    assert registry.summary()["count"] == 3 and registry.summary()["severity"] == "critical"


def test_restored_alerts_survive_the_warm_up_and_keep_their_start() -> None:
    old = Alert(key="prices_missing", kind="prices_missing", severity=Severity.WARNING,
                title="The prices for tomorrow are missing", message="", since=_at(-60),
                raised_at=_at(-30), last_seen=_at(-10))
    registry = AlertRegistry()
    registry.restore([old])
    registry.hold(_at(0), 180)

    assert not registry.evaluate([], _at(1))             # not seen yet: kept
    finding = Finding("prices_missing", Severity.WARNING, "The prices for tomorrow are missing")
    assert not registry.evaluate([finding], _at(2))      # seen again: the same alert
    assert registry.active[0].since == _at(-60)
    assert registry.evaluate([], _at(3)).cleared         # really gone


# ── Health checks ─────────────────────────────────────────────────────────────


def _device(device_id: str = "battery", category: str = "battery", **kw) -> DeviceHealth:
    base = {"device_id": device_id, "label": device_id.title(), "category": category, "available": True,
                "age_s": 5.0, "core": category in ("meter", "pv", "battery")}
    return DeviceHealth(**{**base, **kw})


def _snapshot(**kw) -> HealthSnapshot:
    base = {"now": NOW, "uptime_s": 3600.0, "planning": PlanningHealth(plan_age_s=60.0)}
    return HealthSnapshot(**{**base, **kw})


def _kinds(findings: list[Finding]) -> list[str]:
    return [f.key for f in findings]


def test_a_healthy_installation_has_no_findings() -> None:
    snapshot = _snapshot(
        devices=(_device("meter", "meter"), _device()),
        controls=(ControlHealth("battery", "Battery", "battery", 2000.0, "charge", 1950.0, soc_pct=50.0),),
        connections=(ConnectionHealth("homeassistant", "Home Assistant", True),),
        failsafe={"released": False, "reason": None},
    )
    assert HealthChecks().run(snapshot) == []


def test_a_broken_configuration_is_the_only_finding() -> None:
    [finding] = HealthChecks().run(_snapshot(configuration_problems=("devices: x: unknown type",)))
    assert finding.kind == "configuration_needed" and finding.severity is Severity.CRITICAL
    assert finding.message == "devices: x: unknown type"


def test_unavailable_devices_are_reported_but_not_idle_chargers_or_derived_ones() -> None:
    findings = HealthChecks().run(_snapshot(devices=(
        _device("meter", "meter", available=False),
        _device("heat_pump", "consumer", available=False, depends_on=("meter",), derived=True),
        _device("wallbox", "charger", available=False),
        _device("car", "vehicle", available=False),
        _device("plug", "consumer", available=None),          # never answered
        _device("pv", "pv"),
    )))

    assert _kinds(findings) == ["device_unavailable.meter", "device_unavailable.car",
                                "device_unavailable.plug"]
    meter, car, plug = findings
    assert meter.title == "Meter is not responding"
    assert (meter.severity, meter.escalate_to, meter.raise_after_s) == (Severity.WARNING, Severity.CRITICAL, 300)
    assert (car.severity, car.escalate_to) == (Severity.INFO, None)
    assert plug.escalate_to is None                           # nothing depends on a plug


def test_a_device_without_new_values_is_reported_at_once() -> None:
    [finding] = HealthChecks().run(_snapshot(
        stale_after_s=300, devices=(_device("meter", "meter", age_s=5400.0),)))
    assert finding.title == "Meter has delivered no new values for more than 5 min"
    assert finding.raise_after_s == 0


def test_ignored_devices_raise_nothing() -> None:
    checks = HealthChecks(HealthSettings(ignore_devices=frozenset({"plug"})))
    assert checks.run(_snapshot(devices=(_device("plug", "consumer", available=False),))) == []


def test_released_devices_are_critical_but_not_at_start_or_in_a_dry_run() -> None:
    released = {"released": True, "reason": "plan_stale", "reason_text": "no current plan",
                "detail": "the newest plan is 50 min old"}
    [finding] = HealthChecks().run(_snapshot(failsafe=released))
    assert finding.kind == "control_released" and finding.severity is Severity.CRITICAL
    assert finding.title.endswith("no current plan")
    assert finding.message.startswith("The newest plan is 50 min old. ")

    assert HealthChecks().run(_snapshot(failsafe={"released": True, "reason": "start"})) == []
    assert HealthChecks().run(_snapshot(failsafe=released, dry_run=True)) == []


def test_a_lost_connection_is_critical_only_when_devices_depend_on_it() -> None:
    ha, mqtt = HealthChecks().run(_snapshot(connections=(
        ConnectionHealth("homeassistant", "Home Assistant", False, core=True),
        ConnectionHealth("mqtt", "The MQTT broker", False),
    )))
    assert (ha.key, ha.title, ha.escalate_to) == (
        "connection.homeassistant", "Home Assistant is not connected", Severity.CRITICAL)
    assert (mqtt.key, mqtt.escalate_to) == ("connection.mqtt", None)


@pytest.mark.parametrize(("control", "expected"), [
    # battery told to charge and idling
    ({"setpoint_w": 3000.0, "behaviour": "charge", "measured_w": 10.0, "soc_pct": 50.0}, "charges less"),
    # full: cannot charge
    ({"setpoint_w": 3000.0, "behaviour": "charge", "measured_w": 10.0, "soc_pct": 99.5}, None),
    # within 30 % of the setpoint
    ({"setpoint_w": 3000.0, "behaviour": "charge", "measured_w": 2200.0, "soc_pct": 50.0}, None),
    # no command for charging: it charges on its own
    ({"setpoint_w": 3000.0, "behaviour": "charge", "measured_w": 10.0, "soc_pct": 50.0, "controls_charge": False}, None),
    ({"setpoint_w": -2000.0, "behaviour": "discharge", "measured_w": 0.0, "soc_pct": 50.0}, "discharges less"),
    # empty: cannot discharge
    ({"setpoint_w": -2000.0, "behaviour": "discharge", "measured_w": 0.0, "soc_pct": 10.5, "min_soc_pct": 10.0}, None),
    ({"setpoint_w": 0.0, "behaviour": "hold", "measured_w": -1500.0, "soc_pct": 50.0}, "told to hold"),
    # the device follows surplus and load itself: no power to compare
    ({"setpoint_w": 0.0, "behaviour": "self_consumption", "measured_w": -1500.0, "soc_pct": 50.0}, None),
    ({"setpoint_w": None, "behaviour": None, "measured_w": -1500.0, "soc_pct": 50.0}, None),
])
def test_a_battery_far_from_its_setpoint_is_not_following(control: dict, expected: str | None) -> None:
    findings = HealthChecks().run(_snapshot(
        controls=(ControlHealth("battery", "Battery", "battery", **control),)))
    if expected is None:
        assert findings == []
        return
    [finding] = findings
    assert finding.key == "not_following.battery" and expected in finding.message
    assert (finding.raise_after_s, finding.escalate_to, finding.escalate_after_s) == (
        600, Severity.CRITICAL, 1800)


def test_a_car_may_take_less_than_offered_but_not_charge_against_a_stop() -> None:
    def run(setpoint_w: float, measured_w: float) -> list[Finding]:
        return HealthChecks().run(_snapshot(controls=(
            ControlHealth("wallbox", "Wallbox", "charger", setpoint_w, "charge" if setpoint_w else "stop",
                          measured_w),)))

    assert run(11000.0, 0.0) == []          # full, or the car's own limit
    [finding] = run(0.0, 7000.0)
    assert "charges although it was told to stop" in finding.message


def _car(**kw) -> CarChargeHealth:
    """A car plugged in at its wallbox that must charge now for its goal and draws nothing."""
    base = {"vehicle_id": "car", "label": "Car", "charger_id": "wallbox", "charger_label": "Garage",
            "plugged": True, "soc_pct": 64.0, "target_soc_pct": 100.0,
            "target_by": datetime(2026, 12, 12, 8, 35), "setpoint_w": 11000.0, "behaviour": "charge",
            "measured_w": 0.0}
    return CarChargeHealth(**{**base, **kw})


def test_a_car_that_must_charge_for_its_goal_and_draws_nothing_is_critical() -> None:
    [finding] = HealthChecks().run(_snapshot(cars=(_car(),)))
    assert finding.key == "car_not_charging.car"
    assert finding.severity == Severity.CRITICAL
    assert finding.title == "Car is not charging"
    assert "11000 W to Garage for the goal 100 % by 08:35" in finding.message
    assert "measures 0 W" in finding.message and "plug" in finding.message
    assert finding.link == "/cars/car"
    assert finding.raise_after_s == 600.0
    # A force charge without a departure time.
    [forced] = HealthChecks().run(_snapshot(cars=(_car(target_by=None, target_soc_pct=90.0),)))
    assert "for the goal 90 %, it measures" in forced.message


@pytest.mark.parametrize("car", [
    pytest.param({"soc_pct": 100.0}, id="full"),
    pytest.param({"soc_pct": 99.5, "target_soc_pct": 100.0}, id="nearly-full"),
    pytest.param({"soc_pct": 80.0, "target_soc_pct": 80.0}, id="at-target"),
    pytest.param({"soc_pct": 90.0, "target_soc_pct": 90.0}, id="at-its-own-limit"),
    pytest.param({"behaviour": "absorb_surplus", "setpoint_w": 4000.0}, id="pv-surplus"),
    pytest.param({"setpoint_w": 0.0, "behaviour": "stop"}, id="stopped"),
    pytest.param({"setpoint_w": 1.0}, id="pv-sentinel"),
    pytest.param({"target_soc_pct": None, "target_by": None}, id="no-goal"),
    pytest.param({"plugged": False, "measured_w": None}, id="not-plugged"),
    pytest.param({"charger_id": None, "plugged": False}, id="away"),
    pytest.param({"measured_w": 10300.0}, id="charging"),
    pytest.param({"soc_pct": None}, id="soc-unknown"),
])
def test_a_car_that_needs_nothing_now_raises_nothing(car: dict) -> None:
    assert HealthChecks().run(_snapshot(cars=(_car(**car),))) == []


def test_a_car_raises_nothing_under_self_test_or_while_nothing_is_sent() -> None:
    assert HealthChecks().run(_snapshot(cars=(_car(),), under_test=frozenset({"wallbox"}))) == []
    assert HealthChecks().run(_snapshot(cars=(_car(),), commanding=False)) == []


def test_an_entity_that_shows_another_value_is_not_following() -> None:
    device = _device("cooler_plug", "switch", actuators=(
        {"entity_id": "switch.cooler", "desired": True, "current": False, "followed": False},))
    [finding] = HealthChecks().run(_snapshot(devices=(device,)))
    assert finding.key == "not_following.cooler_plug"
    assert "switch.cooler was set to True and shows False" in finding.message


def test_nothing_is_not_following_while_nothing_is_sent() -> None:
    snapshot = _snapshot(
        commanding=False,
        controls=(ControlHealth("battery", "Battery", "battery", 3000.0, "charge", 0.0, soc_pct=50.0),))
    assert HealthChecks().run(snapshot) == []


def test_planning_problems() -> None:
    def run(**planning) -> list[Finding]:
        return HealthChecks().run(_snapshot(planning=PlanningHealth(**{"plan_age_s": 60.0, **planning})))

    assert run(failed_runs=1) == []                      # one failed run is retried
    [failed] = run(failed_runs=2, last_error="solver crashed")
    assert failed.title == "The last 2 planning runs failed"
    assert failed.message.startswith("Last error: solver crashed. ")
    [old] = run(plan_age_s=40 * 60.0)                    # two intervals of 15 min and more
    assert old.key == "planning" and old.title == "The plan is 40 min old"
    assert run(time_limit_runs=3) == []
    assert _kinds(run(time_limit_runs=4)) == ["plan_time_limit"]
    [prices] = run(prices_missing_for="2026-12-01")
    assert prices.title == "The prices for tomorrow (2026-12-01) are missing"
    assert _kinds(run(pv_forecast_missing=True)) == ["pv_forecast_missing"]
    [outlook] = run(price_outlook_missing="ENTSO-E is not reachable: HTTP 599.")
    assert outlook.key == "price_outlook_missing" and outlook.severity is Severity.WARNING
    assert outlook.message.startswith("ENTSO-E is not reachable: HTTP 599. ")
    assert outlook.raise_after_s == 0.0 and outlook.clear_after_s == 0.0


def test_a_car_goal_left_out_of_the_plan_names_the_car() -> None:
    def run(**planning) -> list[Finding]:
        return HealthChecks().run(_snapshot(planning=PlanningHealth(**{"plan_age_s": 60.0, **planning})))

    [dropped] = run(dropped_car_goals=("Banzert",))
    assert dropped.key == "planning"
    assert dropped.title == "The charging goal of Banzert is left out of the plan"
    assert dropped.message.endswith("Check the car's target, charge limit and state of charge.")
    # Left out because planning ran out of time: says so, not the car's settings.
    [timed_out] = run(timed_out_car_goals=("Banzert",))
    assert timed_out.key == "planning" and timed_out.severity is dropped.severity
    assert timed_out.link == dropped.link and timed_out.clear_after_s == dropped.clear_after_s
    assert timed_out.title == "The charging goal of Banzert is left out of the plan: planning took too long"
    assert "not charged for its target in this plan" in timed_out.message
    assert timed_out.message.endswith("The next plan tries again.")
    assert "charge limit" not in timed_out.message
    # Failing planning is the alert while it lasts.
    [failed] = run(dropped_car_goals=("Banzert",), failed_runs=2)
    assert failed.title == "The last 2 planning runs failed"


def test_a_plans_solve_tells_which_car_goals_were_left_out_and_why() -> None:
    service = _outlook_service()
    service.plan_solved(SolveStats(
        dropped_car_goals=["a", "b"], dropped_car_goal_reasons={"a": "infeasible", "b": "time_limit"}))
    assert service._dropped_car_goals == ("a",) and service._timed_out_car_goals == ("b",)
    service.plan_solved(SolveStats())
    assert service._dropped_car_goals == () and service._timed_out_car_goals == ()


def test_a_first_solve_without_a_plan_by_the_time_limit_counts_as_a_time_limit_run() -> None:
    service = _outlook_service()
    # Retried and proven: nothing of the plan is open, but the first solve
    # found no plan in time.
    for _ in range(4):
        service.plan_solved(SolveStats(
            no_plan_by_time_limit=True, retried=True, retry_found_plan=True, gap=0.0, gap_eur=0.0))
    assert service._time_limit_runs == 4 and service._time_limit_gap == (None, None)
    service.plan_solved(SolveStats(gap=0.0, gap_eur=0.0))
    assert service._time_limit_runs == 0


def test_no_plan_after_the_start_is_reported_once_two_intervals_passed() -> None:
    planning = PlanningHealth(plan_age_s=None)
    assert HealthChecks().run(_snapshot(uptime_s=600.0, planning=planning)) == []
    [finding] = HealthChecks().run(_snapshot(uptime_s=2400.0, planning=planning))
    assert finding.title == "No plan yet, 40 min after the start"


def test_a_soc_jump_is_shown_for_an_hour() -> None:
    checks = HealthChecks()

    def run(minutes: float, soc: float | None) -> list[str]:
        return _kinds(checks.run(_snapshot(now=_at(minutes), devices=(_device(soc_pct=soc),))))

    assert run(0, 50.0) == []
    assert run(0.5, 51.0) == []
    assert run(1, 80.0) == ["soc_jump.battery"]
    assert run(30, 81.0) == ["soc_jump.battery"]
    assert run(62, 82.0) == []
    # After a gap in the readings a different value is no jump.
    assert run(63, None) == [] and run(120, 20.0) == []


def test_negative_consumption_of_a_calculated_device() -> None:
    def run(**kw) -> list[str]:
        return _kinds(HealthChecks().run(_snapshot(devices=(_device("rest", "consumer", **kw),))))

    assert run(derived=True, power_w=-400.0) == ["negative_load.rest"]
    assert run(derived=True, power_w=-40.0) == []
    assert run(derived=False, power_w=-400.0) == []      # measured: a balcony PV behind a plug


def test_prices_for_tomorrow_are_expected_in_the_afternoon() -> None:
    tz = datetime.now().astimezone().tzinfo
    noon = datetime(2026, 11, 30, 12, 0, tzinfo=tz)
    afternoon = datetime(2026, 11, 30, 16, 0, tzinfo=tz)
    today = {datetime(2026, 11, 30, h, tzinfo=tz): False for h in range(24)}
    estimated = {datetime(2026, 12, 1, h, tzinfo=tz): True for h in range(16)}
    published = {datetime(2026, 12, 1, h, tzinfo=tz): False for h in range(24)}
    horizon_end = afternoon + timedelta(hours=24)

    assert prices_missing_for({**today, **estimated}, noon, horizon_end) is None
    assert prices_missing_for({**today, **estimated}, afternoon, horizon_end) == "2026-12-01"
    assert prices_missing_for({**today, **published}, afternoon, horizon_end) is None
    assert prices_missing_for({}, afternoon, horizon_end) is None
    # A plan that ends today needs no prices for tomorrow.
    assert prices_missing_for(today, afternoon, afternoon + timedelta(hours=6)) is None


def test_catalog_lists_what_can_be_raised() -> None:
    snapshot = _snapshot(
        devices=(_device("meter", "meter"), _device(controlled=True), _device("wallbox", "charger", controlled=True),
                 _device("rest", "consumer", derived=True), _device("plug", "consumer")),
        connections=(ConnectionHealth("mqtt", "The MQTT broker", True),),
        cars=(CarChargeHealth("car", "Car"),),
    )
    keys = {d.key for d in catalog(snapshot, HealthSettings(ignore_devices=frozenset({"plug"})))}

    assert {"configuration_needed", "control_released", "planning", "prices_missing", "connection.mqtt",
            "device_unavailable.meter", "device_unavailable.battery", "not_following.battery",
            "soc_jump.battery", "not_following.wallbox", "negative_load.rest",
            "car_not_charging.car", "price_outlook_missing"} <= keys
    assert "device_unavailable.wallbox" not in keys       # no car, no answer: by design
    assert not any(k.endswith(".plug") for k in keys)


class _Spot:
    """A spot price forecast as the alert service sees it."""

    quantity = ForecastQuantity.SPOT_PRICE

    def __init__(self, problem: str | None, weather_model: bool = True) -> None:
        self.problem, self.has_weather_model, self.refresh_attempts = problem, weather_model, 0

    def estimate_problem(self) -> str | None:
        return self.problem


def _outlook_service(*providers: object, outlook_h: float = 72.0) -> AlertService:
    app = SimpleNamespace(_forecast_providers=list(providers), _outlook=timedelta(hours=outlook_h))
    return AlertService(app)  # type: ignore[arg-type]


def test_a_missing_price_outlook_is_reported_after_one_more_refresh_and_clears() -> None:
    spot = _Spot("ENTSO-E is not reachable: HTTP 599.")
    alerts = _outlook_service(spot)
    alerts.price_outlook_seen(estimate_source="spot_weekly_mean", has_outlook=False)
    assert alerts._price_outlook_missing is None          # the first plan: a refresh is running
    spot.refresh_attempts = 1
    alerts.price_outlook_seen(estimate_source="weekly_mean", has_outlook=False)
    assert alerts._price_outlook_missing == "ENTSO-E is not reachable: HTTP 599."
    alerts.price_outlook_seen(estimate_source="spot_forecast", has_outlook=True)
    assert alerts._price_outlook_missing is None          # the next plan with its outlook


@pytest.mark.parametrize(("spot", "outlook_h", "source"), [
    (_Spot("x", weather_model=False), 72.0, "spot_weekly_mean"),   # the weekly mean by design
    (_Spot(None), 72.0, "weekly_mean"),                     # first start: still fetching
    (_Spot("x"), 0.0, "weekly_mean"),                       # no outlook set
    (_Spot("x"), 72.0, "spot_forecast"),                    # the plan uses the forecast
    (_Spot("x"), 72.0, None),                               # no prices at all
])
def test_no_price_outlook_alert_where_none_is_expected(spot: _Spot, outlook_h: float,
                                                       source: str | None) -> None:
    alerts = _outlook_service(spot, outlook_h=outlook_h)
    for attempts in (0, 1, 2):
        spot.refresh_attempts = attempts
        alerts.price_outlook_seen(estimate_source=source, has_outlook=False)
    assert alerts._price_outlook_missing is None


# ── Channels ──────────────────────────────────────────────────────────────────


def _alert(key: str = "not_following.battery", severity: Severity = Severity.WARNING, **kw) -> Alert:
    base = {"key": key, "kind": key.split(".")[0], "severity": severity, "title": "Battery does not follow",
                "message": "It charges less than it was told to.", "since": NOW, "raised_at": NOW, "last_seen": NOW}
    return Alert(**{**base, **kw})


def _notifier(client: FakeHAClient, **settings) -> AlertNotifier:
    notifier = AlertNotifier()
    notifier.configure(NotifierSettings(**settings), client)
    return notifier


async def test_home_assistant_notification_is_created_once_and_dismissed() -> None:
    client = FakeHAClient()
    notifier = _notifier(client)
    alert = _alert()

    await notifier.sync([alert])
    await notifier.sync([alert])                         # unchanged: nothing sent

    [(domain, service, data)] = client.calls
    assert (domain, service) == ("persistent_notification", "create")
    assert data["notification_id"] == "nornwatt_not_following_battery" == notification_id(alert.key)
    assert data["title"] == "Nornwatt: Battery does not follow"
    assert data["message"].startswith("It charges less than it was told to.\n\nSince ")

    await notifier.sync([])
    assert client.calls[-1] == ("persistent_notification", "dismiss",
                                {"notification_id": "nornwatt_not_following_battery"})
    await notifier.sync([])
    assert len(client.calls) == 2


async def test_notification_respects_the_severity_and_is_replaced_on_escalation() -> None:
    client = FakeHAClient()
    notifier = _notifier(client)
    await notifier.sync([_alert(severity=Severity.INFO)])
    assert client.calls == []

    await notifier.sync([_alert()])
    await notifier.sync([_alert(severity=Severity.CRITICAL)])
    assert [c[1] for c in client.calls] == ["create", "create"]


async def test_a_failed_call_is_tried_again() -> None:
    class Flaky(FakeHAClient):
        fail = True

        async def call_service(self, domain, service, data=None) -> None:
            if self.fail:
                raise ConnectionError("Home Assistant is restarting")
            await super().call_service(domain, service, data)

    client = Flaky()
    notifier = _notifier(client)
    await notifier.sync([_alert()])
    assert client.calls == []
    client.fail = False
    await notifier.sync([_alert()])
    assert [c[1] for c in client.calls] == ["create"]


async def test_notifications_can_be_switched_off_and_then_go_away() -> None:
    client = FakeHAClient()
    notifier = _notifier(client)
    await notifier.sync([_alert()])
    notifier.configure(NotifierSettings(bell=False), client)
    await notifier.sync([_alert()])
    assert [c[1] for c in client.calls] == ["create", "dismiss"]


async def test_push_goes_to_the_companion_app_for_critical_alerts_only() -> None:
    client = FakeHAClient()
    notifier = _notifier(client, bell=False, push_target="notify.mobile_app_phone")
    warning = _alert()
    assert await notifier.sync([warning]) == [] and client.calls == []

    critical = _alert(severity=Severity.CRITICAL)
    assert await notifier.sync([critical]) == [critical]
    assert critical.pushed == "critical"
    [(domain, service, data)] = client.calls
    assert (domain, service) == ("notify", "mobile_app_phone")
    assert data["title"] == "Nornwatt: Battery does not follow"
    assert data["data"]["tag"] == "nornwatt_not_following_battery"
    assert data["data"]["push"] == {"interruption-level": "time-sensitive"}

    assert await notifier.sync([critical]) == []         # pushed once
    await notifier.sync([])                              # cleared: removed from the phone
    assert client.calls[-1] == ("notify", "mobile_app_phone", {
        "message": "clear_notification", "data": {"tag": "nornwatt_not_following_battery"}})


async def test_push_is_sent_again_when_an_alert_escalates() -> None:
    client = FakeHAClient()
    notifier = _notifier(client, bell=False, push_target="notify.mobile_app_phone",
                         push_min=Severity.WARNING)
    await notifier.sync([_alert()])
    await notifier.sync([_alert(severity=Severity.CRITICAL)])
    assert [c[1] for c in client.calls] == ["mobile_app_phone", "mobile_app_phone"]


async def test_push_to_a_notify_entity_uses_send_message() -> None:
    client = FakeHAClient({"notify.family": "unknown"})
    notifier = _notifier(client, bell=False, push_target="notify.family")
    await notifier.sync([_alert(severity=Severity.CRITICAL)])
    [(domain, service, data)] = client.calls
    assert (domain, service) == ("notify", "send_message")
    assert data["entity_id"] == "notify.family" and "data" not in data
    await notifier.sync([])                              # nothing to remove there
    assert len(client.calls) == 1


async def test_after_a_restart_nothing_is_pushed_twice_and_old_notifications_are_dismissed() -> None:
    client = FakeHAClient()
    notifier = _notifier(client, push_target="notify.mobile_app_phone")
    still = _alert(severity=Severity.CRITICAL, pushed="critical")
    gone = _alert("device_unavailable.meter")
    notifier.restore([still, gone])

    await notifier.sync([still])

    assert sorted((c[1], c[2]["notification_id"]) for c in client.calls) == [
        ("create", "nornwatt_not_following_battery"),      # shown again: it may have been dismissed
        ("dismiss", "nornwatt_device_unavailable_meter"),
    ]


async def test_without_home_assistant_nothing_is_sent() -> None:
    notifier = AlertNotifier()
    notifier.configure(NotifierSettings(push_target="notify.mobile_app_phone"), None)
    assert await notifier.sync([_alert(severity=Severity.CRITICAL)]) == []


def test_notifier_settings_from_config() -> None:
    assert NotifierSettings.from_config(None) == NotifierSettings()
    settings = NotifierSettings.from_config({
        "homeassistant": {"enabled": False, "min_severity": "critical"},
        "push": {"target": " notify.mobile_app_phone ", "min_severity": "warning"},
    })
    assert settings == NotifierSettings(False, Severity.CRITICAL, "notify.mobile_app_phone", Severity.WARNING)
    assert HealthSettings.from_config({"unavailable_after_min": 2, "ignore_devices": ["plug"]}) \
        == HealthSettings(unavailable_after_s=120.0, ignore_devices=frozenset({"plug"}))


# ── MQTT ──────────────────────────────────────────────────────────────────────


def test_mqtt_has_a_problem_sensor_per_alert_and_a_summary() -> None:
    defs = [AlertDef("device_unavailable.sma_battery", "device_unavailable", "SMA Battery not responding",
                     "sma_battery")]
    configs = dict(_alert_discovery_configs(defs))

    sensor = configs["homeassistant/binary_sensor/nw_alert_device_unavailable_sma_battery/config"]
    assert sensor["name"] == "Alert: SMA Battery not responding"
    assert sensor["device_class"] == "problem" and sensor["entity_category"] == "diagnostic"
    assert sensor["state_topic"] == "nornwatt/alerts/device_unavailable_sma_battery"
    assert sensor["device"]["identifiers"] == ["nornwatt_kpis"]
    assert configs["homeassistant/sensor/nw_alerts_active/config"]["value_template"] == "{{ value_json.count }}"
    assert configs["homeassistant/sensor/nw_alerts_severity/config"]["options"] == [
        "none", "info", "warning", "critical"]
    assert _alert_discovery_configs([]) == []

    assert json.loads(_alert_payload(None))["state"] == "OFF"
    on = json.loads(_alert_payload(_alert().to_dict()))
    assert on["state"] == "ON" and on["attributes"]["severity"] == "warning"
    assert on["attributes"]["title"] == "Battery does not follow"


async def test_mqtt_publishes_alert_states_only_on_change() -> None:
    from nornwatt.core.config import MqttConfig
    from nornwatt.mqtt.publisher import EvMqttPublisher

    async def noop(*_a) -> None:
        return None

    defs = [AlertDef("planning", "planning", "Planning fails or the plan is outdated"),
            AlertDef("not_following.battery", "not_following", "Battery not following", "battery")]
    publisher = EvMqttPublisher(MqttConfig(host="broker"), [], noop, noop, noop, alerts=defs)
    registry = AlertRegistry()

    await publisher.publish_alerts(registry.summary())
    first = {}
    while not publisher._queue.empty():
        topic, payload, retain = publisher._queue.get_nowait()
        first[topic] = json.loads(payload)
        assert retain
    assert first["nornwatt/alerts/planning"]["state"] == "OFF"
    assert first["nornwatt/alerts/summary"] == {"count": 0, "severity": "none", "alerts": []}

    registry.evaluate([Finding("not_following", Severity.CRITICAL, "Battery does not follow",
                               device_id="battery")], NOW)
    await publisher.publish_alerts(registry.summary())
    await publisher.publish_alerts(registry.summary())   # unchanged
    second = {}
    while not publisher._queue.empty():
        topic, payload, _ = publisher._queue.get_nowait()
        assert topic not in second
        second[topic] = json.loads(payload)
    assert set(second) == {"nornwatt/alerts/not_following_battery", "nornwatt/alerts/summary"}
    assert second["nornwatt/alerts/not_following_battery"]["state"] == "ON"
    assert second["nornwatt/alerts/summary"]["severity"] == "critical"
    assert second["nornwatt/alerts/summary"]["alerts"][0]["device_id"] == "battery"

    silent = EvMqttPublisher(MqttConfig(host="broker"), [], noop, noop, noop)   # a dry run
    await silent.publish_alerts(registry.summary())
    assert silent._queue.empty()


# ── History ───────────────────────────────────────────────────────────────────


async def test_alerts_are_stored_and_purged_with_the_diagnostics(tmp_path: Path) -> None:
    storage = SqliteStorageBackend(tmp_path / "history.db")
    await storage.start()
    try:
        active = _alert(severity=Severity.CRITICAL, pushed="critical", device_id="battery",
                        link="/devices/battery")
        old = _alert("device_unavailable.meter", since=_at(-600), raised_at=_at(-595),
                     last_seen=_at(-500), cleared_at=_at(-480))
        recent = _alert("planning", since=_at(-60), raised_at=_at(-60), last_seen=_at(-40),
                        cleared_at=_at(-30))
        await storage.save_alerts([active, old, recent])

        [restored] = await storage.load_active_alerts()
        assert restored == active
        assert [a.key for a in await storage.query_alert_history(_at(-1000))] == [
            "planning", "device_unavailable.meter"]
        assert [a.key for a in await storage.query_alert_history(_at(-100))] == ["planning"]

        # The same occurrence is updated, not added again.
        active.cleared_at = _at(5)
        await storage.save_alerts([active])
        assert await storage.load_active_alerts() == []

        await storage.purge_before(_at(-120))
        assert [a.key for a in await storage.query_alert_history(_at(-1000))] == [
            "not_following.battery", "planning"]
    finally:
        await storage.stop()


def test_a_car_without_its_max_charge_power_is_an_info() -> None:
    car = CarChargeHealth("car", "Car", max_charge_kw_set=False)
    [finding] = HealthChecks().run(_snapshot(cars=(car,)))
    assert finding.key == "vehicle_max_power.car"
    assert finding.severity == Severity.INFO
    assert finding.link == "/settings/devices?device=car"
    assert "data sheet" in finding.message
    keys = {d.key for d in catalog(_snapshot(cars=(car,)), HealthSettings())}
    assert "vehicle_max_power.car" in keys
    assert HealthChecks().run(_snapshot(cars=(CarChargeHealth("car", "Car"),))) == []


@pytest.mark.parametrize(("gap_eur", "gap", "counts"), [
    (0.10, 0.002, False),      # the plans of a good day at the limit
    (0.25, 0.05, False),       # at the euro floor
    (0.26, 0.05, True),        # just above it
    (5.0, 0.005, False),       # large plan: at 0.5 %
    (5.0, 0.0051, True),       # just above 0.5 %
    (0.26, 0.0, False),        # a tiny objective's share is guarded by the share, too
    (None, None, True),        # the solver cannot tell: as before
    (0.0, 0.0, False),         # proven
])
def test_a_stop_at_the_limit_counts_only_with_a_meaningful_amount_open(gap_eur, gap, counts) -> None:
    assert time_limit_counts(gap_eur, gap) is counts


def test_time_limit_alert_follows_the_unproven_amount() -> None:
    service = _outlook_service()

    def plan(eur, gap, *, hit=True):
        service.plan_made(hit_time_limit=hit, gap_eur=eur, gap=gap)

    for _ in range(6):
        plan(0.10, 0.002)
    assert service._time_limit_runs == 0
    for _ in range(4):
        plan(1.2, 0.02)
    assert service._time_limit_runs == 4
    service.plan_failed("boom")
    assert service._time_limit_runs == 4          # a failed plan does not change the count
    plan(1.2, 0.02, hit=False)                    # a plan in time ends the run
    assert service._time_limit_runs == 0
    plan(None, None)                              # unknown gap counts as before
    assert service._time_limit_runs == 1


def test_time_limit_alert_text_names_the_unproven_amount() -> None:
    planning = PlanningHealth(plan_age_s=60.0, time_limit_runs=4, time_limit_gap_eur=1.234,
                              time_limit_gap=0.0123)
    [finding] = HealthChecks().run(_snapshot(planning=planning))
    assert "1.23 €" in finding.message and "1.2 %" in finding.message
    assert "shorter planning horizon" in finding.message
