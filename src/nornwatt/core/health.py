"""Health checks: what is wrong with the installation right now (#67).

``HealthChecks.run(snapshot)`` looks at a ``HealthSnapshot`` — plain data the
application collects every few seconds — and returns one ``Finding`` per
problem.  Delays and hysteresis are not handled here: every finding names
how long it must last before it is an alert (``core/alerts.py``).

=====================  ====================================================
kind                   raised when
=====================  ====================================================
configuration_needed   config.yaml has problems: nothing is planned or
                       controlled
control_released       the fail-safe released every device (stale plan,
                       stuck control loop; ``core/control/failsafe.py``)
device_unavailable     a device does not answer, or delivers no new values
not_following          a battery, charger or switch does not do what was
                       sent: an entity written through Home Assistant shows
                       another value, or the measured power is far from the
                       setpoint
connection             Home Assistant or the MQTT broker is not connected
planning               planning runs fail, or the plan is older than two
                       planning intervals
plan_time_limit        planning keeps hitting its time limit
prices_missing         tomorrow's prices are not there after the usual
                       publication time
tariff_currency        a tariff's prices are in another currency than the
                       installation's: they are not used
pv_forecast_missing    the PV forecast delivers nothing
price_outlook_missing  the plan has no outlook beyond its horizon although
                       one is set: the spot price forecast does not estimate
                       (its source is not reachable, its weather forecast is
                       too old, the model is still learning)
soc_jump               a battery's state of charge jumped
negative_load          a calculated consumer reports negative consumption
car_not_charging       a car that must charge now for its goal draws nothing
calendar_unreadable    a selected Home Assistant calendar cannot be read:
                       the day types it gave before stay in use
public_holidays        a person's public holiday country or region is not
                       known: no holidays, or only the national ones
vehicle_max_power      a car has no max charge power of its own: its power
                       curve is learned against the chargers' limit (info)
=====================  ====================================================

A charger without a car is unavailable by design and never reported; a car
whose state of charge cannot be read is only an info.  A device calculated
from others (differential, the baseline) is not reported while one of its
sources is: that one is the problem.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import money
from .alerts import AlertDef, Finding, Severity, alert_key
from .learning.power_curve import CLEARLY_BELOW

CONFIGURATION_NEEDED = "configuration_needed"
CONTROL_RELEASED = "control_released"
DEVICE_UNAVAILABLE = "device_unavailable"
NOT_FOLLOWING = "not_following"
CONNECTION = "connection"
PLANNING = "planning"
PLAN_TIME_LIMIT = "plan_time_limit"
PRICES_MISSING = "prices_missing"
TARIFF_CURRENCY = "tariff_currency"
PV_FORECAST_MISSING = "pv_forecast_missing"
CALENDAR_UNREADABLE = "calendar_unreadable"
PUBLIC_HOLIDAYS = "public_holidays"
PRICE_OUTLOOK_MISSING = "price_outlook_missing"
SOC_JUMP = "soc_jump"
NEGATIVE_LOAD = "negative_load"
CAR_NOT_CHARGING = "car_not_charging"
VEHICLE_MAX_POWER_MISSING = "vehicle_max_power"
POWER_SENSOR_UNBOUND = "power_sensor_unbound"
DEVICE_ID_CHANGED = "device_id_changed"

#: Behaviours with a power the device itself must reach (``core.models.Behaviour``);
#: with the others the device follows surplus and load on its own.
_FORCED = frozenset({"charge", "discharge", "hold", "stop"})

# A problem that lasts this long is critical where control depends on it.
_ESCALATE_AFTER_S = 30 * 60.0
# Local hour by which the day-ahead prices of tomorrow are published
# (the auction closes at noon CET; the results follow within the hour).
PRICES_EXPECTED_HOUR = 15
# Planning runs in a row that must hit the time limit with a meaningful part
# of their cost unproven before it is reported.
_TIME_LIMIT_RUNS = 4
# "Meaningful": more than both of these is left unproven (the larger counts).
_TIME_LIMIT_GAP_EUR = 0.25
_TIME_LIMIT_GAP_SHARE = 0.005


def time_limit_counts(gap_eur: float | None, gap: float | None, money_scale: float = 1.0) -> bool:
    """Whether a plan that stopped at the solver's time limit counts towards
    the "time limit" alert: *gap_eur* (in the installation's currency) and
    *gap* (share of the plan's cost) are what it left unproven. Unknown
    (None) counts; a few cents open is a good plan.  *money_scale*: the
    plan's factor on euro amounts (``core/money_scale``)."""
    if gap_eur is None:
        return True
    return (gap_eur > money_scale * _TIME_LIMIT_GAP_EUR
            and (gap is None or gap > _TIME_LIMIT_GAP_SHARE))
# Planning runs in a row that must fail before it is reported.
_FAILED_RUNS = 2
_SOC_JUMP_PCT = 10.0
_SOC_JUMP_WINDOW_S = 180.0
_SOC_JUMP_SHOWN_S = 3600.0
_NEGATIVE_LOAD_W = -100.0
# A car that must charge: a setpoint of at least this (not the 1 W sentinel
# of PV charging), at most this measured, this far below its target.
_CAR_SETPOINT_MIN_W = 1000.0
_CAR_IDLE_W = 100.0
_CAR_SOC_MARGIN_PCT = 2.0
_CAR_FULL_PCT = 99.0


@dataclass(frozen=True)
class HealthSettings:
    """Thresholds of the checks (``alerts:`` in config.yaml)."""

    unavailable_after_s: float = 300.0
    not_following_after_s: float = 600.0
    deviation_w: float = 300.0
    ignore_devices: frozenset[str] = frozenset()

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None) -> HealthSettings:
        cfg = cfg or {}
        base = cls()
        return cls(
            unavailable_after_s=float(cfg.get("unavailable_after_min", base.unavailable_after_s / 60)) * 60,
            not_following_after_s=float(
                cfg.get("not_following_after_min", base.not_following_after_s / 60)) * 60,
            deviation_w=float(cfg.get("deviation_w", base.deviation_w)),
            ignore_devices=frozenset(cfg.get("ignore_devices") or ()),
        )


@dataclass(frozen=True)
class DeviceHealth:
    device_id: str
    label: str
    category: str
    available: bool | None
    """``None``: the device has not answered once since the start."""
    age_s: float | None = None
    """Age of its newest reading."""
    power_w: float | None = None
    soc_pct: float | None = None
    depends_on: tuple[str, ...] = ()
    """Devices this one is calculated from."""
    derived: bool = False
    controlled: bool = False
    """A battery, charger, thermal load or switch: Nornwatt sends to it."""
    actuators: tuple[dict[str, Any], ...] = ()
    """Entities written through Home Assistant (``ActuatorHealth.to_dict``)."""
    core: bool = False
    """Planning or control depends on it (meter, PV, battery, …)."""


@dataclass(frozen=True)
class ControlHealth:
    """What the control loop sent to a device, next to what it does."""

    device_id: str
    label: str
    category: str
    setpoint_w: float | None
    behaviour: str | None
    measured_w: float | None
    soc_pct: float | None = None
    min_soc_pct: float = 0.0
    max_soc_pct: float = 100.0
    controls_charge: bool = True
    """False: the device has no command for charging (it charges on its own)."""
    forced_charge: bool = False
    """The battery charges on its own right now and says so (it calibrates
    its state of charge, ``DeviceState.forced_charge_w``): nothing to follow."""
    grid_power_w: float | None = None
    """Power at the grid connection (+ = import), when known."""
    curve_charge_w: float | None = None
    curve_discharge_w: float | None = None
    """The least power the battery normally takes or gives at its SoC now
    when asked for more, from its learned power curve (W, magnitude,
    ``PowerCurve.slowest_kw``); ``None``: nothing learned in that direction."""


@dataclass(frozen=True)
class CarChargeHealth:
    """A configured car, its goal and what its charger is sent and does."""

    vehicle_id: str
    label: str
    charger_id: str | None = None
    """The charger it has its session at; ``None``: away."""
    charger_label: str | None = None
    plugged: bool = False
    soc_pct: float | None = None
    target_soc_pct: float | None = None
    """The goal's target (a departure goal of the last plan, or a force
    charge); ``None``: no goal, nothing to check."""
    target_by: datetime | None = None
    """When the goal is due (local time of the car); ``None``: a force charge."""
    setpoint_w: float | None = None
    behaviour: str | None = None
    measured_w: float | None = None
    max_charge_kw_set: bool = True
    """The car has its own max charge power in the config."""


@dataclass(frozen=True)
class ConnectionHealth:
    connection_id: str
    label: str
    connected: bool
    core: bool = False


@dataclass(frozen=True)
class PlanningHealth:
    plan_interval_s: float = 900.0
    plan_age_s: float | None = None
    """Age of the active plan; ``None``: there is none yet."""
    failed_runs: int = 0
    """Planning runs that failed in a row."""
    last_error: str = ""
    time_limit_runs: int = 0
    """Planning runs in a row that stopped at the time limit with a meaningful
    part of their cost unproven (:func:`time_limit_counts`)."""
    time_limit_gap_eur: float | None = None
    time_limit_gap: float | None = None
    """What the latest of those runs left unproven (euros, share of its
    cost); ``None``: the solver could not tell."""
    dropped_car_goals: tuple[str, ...] = ()
    """The cars (names) whose charging goal the last plan left out: with it
    no plan could be made."""
    timed_out_car_goals: tuple[str, ...] = ()
    """The cars (names) whose charging goal the last plan left out because
    planning ran out of time before it found a plan with it."""
    prices_missing_for: str | None = None
    """Local date (text) whose prices should be there by now and are not."""
    pv_forecast_missing: bool = False
    price_outlook_missing: str | None = None
    """Why the plan has no outlook although one is set (the spot price forecast
    does not estimate); ``None``: it has one, or none is set."""


@dataclass(frozen=True)
class CalendarHealth:
    """A selected calendar (``server/calendars.py``) and its last read."""

    entity: str
    label: str
    error: str | None = None
    """Why its last read failed; None: it was read."""


@dataclass(frozen=True)
class HealthSnapshot:
    now: datetime
    uptime_s: float
    """Seconds since this configuration started running."""
    configuration_problems: tuple[str, ...] = ()
    dry_run: bool = False
    commanding: bool = True
    """The control loop sends commands (not released, not a dry run)."""
    stale_after_s: float = 300.0
    devices: tuple[DeviceHealth, ...] = ()
    controls: tuple[ControlHealth, ...] = ()
    connections: tuple[ConnectionHealth, ...] = ()
    failsafe: dict[str, Any] | None = None
    planning: PlanningHealth | None = None
    """``None``: nothing is planned (configuration needed)."""
    cars: tuple[CarChargeHealth, ...] = ()
    unbound_power_sensors: tuple[tuple[str, str, str], ...] = ()
    """``(switch id, label, entity)``: a power sensor of the switch's Home
    Assistant device that is not bound."""
    calendars: tuple[CalendarHealth, ...] = ()
    holiday_problems: tuple[tuple[str, str], ...] = ()
    """``(person, problem)``: a person whose public holiday country or region
    is not known (``core/ev/public_holidays.problem``)."""
    tariff_problems: tuple[tuple[str, str], ...] = ()
    """``(tariff id, problem)``: a tariff whose prices are not used, e.g. in
    another currency than the installation's (its ``price_problem``)."""
    id_changes: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    """``(new id, its label, labels of the vanished devices it may be)``: a
    device that appeared while one of its category vanished with data stored
    (``core/device_ids``); the user says whether it is the same device."""
    under_test: frozenset[str] = frozenset()
    """Devices under a self-test (``core/self_test.py``): the test judges
    them, not the "does not follow" check."""


def _minutes(seconds: float) -> str:
    return f"{seconds / 60:.0f} min"


def catalog(snapshot: HealthSnapshot, settings: HealthSettings) -> list[AlertDef]:
    """Every alert that can be raised with this configuration."""

    def one(kind: str, name: str, device_id: str | None = None) -> AlertDef:
        return AlertDef(alert_key(kind, device_id), kind, name, device_id)

    defs = [
        one(CONFIGURATION_NEEDED, "Configuration needed"),
        one(CONTROL_RELEASED, "Devices released to their own operation"),
        one(PLANNING, "Planning fails or the plan is outdated"),
        one(PLAN_TIME_LIMIT, "Planning hits its time limit"),
        one(PRICES_MISSING, "Tomorrow's prices are missing"),
        one(PV_FORECAST_MISSING, "PV forecast is missing"),
        one(PRICE_OUTLOOK_MISSING, "Price outlook missing"),
    ]
    defs += [one(CONNECTION, f"{c.label} not connected", c.connection_id)
             for c in snapshot.connections]
    controlled = {c.device_id: c for c in snapshot.controls}
    for device in snapshot.devices:
        if device.device_id in settings.ignore_devices:
            continue
        if device.category != "charger":
            defs.append(one(DEVICE_UNAVAILABLE, f"{device.label} not responding", device.device_id))
        if device.controlled or device.device_id in controlled or device.actuators:
            defs.append(one(NOT_FOLLOWING, f"{device.label} not following", device.device_id))
        if device.category == "battery":
            defs.append(one(SOC_JUMP, f"{device.label} state of charge jumped", device.device_id))
        if device.derived and device.category == "consumer":
            defs.append(one(NEGATIVE_LOAD, f"{device.label} negative consumption", device.device_id))
    defs += [one(CAR_NOT_CHARGING, f"{car.label} does not charge", car.vehicle_id)
             for car in snapshot.cars if car.vehicle_id not in settings.ignore_devices]
    defs += [one(VEHICLE_MAX_POWER_MISSING, f"{car.label} has no max charge power", car.vehicle_id)
             for car in snapshot.cars
             if not car.max_charge_kw_set and car.vehicle_id not in settings.ignore_devices]
    defs += [one(CALENDAR_UNREADABLE, f"Calendar {c.label} cannot be read", c.entity)
             for c in snapshot.calendars]
    if snapshot.holiday_problems:
        defs.append(one(PUBLIC_HOLIDAYS, "Public holidays not found"))
    defs += [one(TARIFF_CURRENCY, f"Tariff {tariff_id} in another currency", tariff_id)
             for tariff_id, _why in snapshot.tariff_problems]
    defs += [one(POWER_SENSOR_UNBOUND, f"{label} has a power sensor that is not used", sid)
             for sid, label, _entity in snapshot.unbound_power_sensors
             if sid not in settings.ignore_devices]
    defs += [one(DEVICE_ID_CHANGED, f"{label}: is it a device that had another ID?", new_id)
             for new_id, label, _olds in snapshot.id_changes]
    return defs


def _unproven_text(p: PlanningHealth) -> str:
    if p.time_limit_gap_eur is None:
        return ""
    share = f" ({p.time_limit_gap * 100:.1f} %)" if p.time_limit_gap is not None else ""
    return (f"The latest plan left about {p.time_limit_gap_eur:.2f} {money.sign()} of its cost "
            f"unproven{share}. ")


@dataclass
class HealthChecks:
    """The checks, with the little memory some of them need."""

    settings: HealthSettings = field(default_factory=HealthSettings)
    # Battery → (SoC, when) of the previous run, for the jump check.
    _last_soc: dict[str, tuple[float, datetime]] = field(default_factory=dict)
    # Battery → (when, text) of its last jump, shown for a while.
    _jumps: dict[str, tuple[datetime, str]] = field(default_factory=dict)

    def run(self, snapshot: HealthSnapshot) -> list[Finding]:
        if snapshot.configuration_problems:
            return [self._configuration(snapshot)]
        findings: list[Finding] = []
        findings += self._failsafe(snapshot)
        findings += self._connections(snapshot)
        findings += self._not_following(snapshot)
        findings += self._car_not_charging(snapshot)
        findings += self._vehicle_max_power(snapshot)
        findings += self._unbound_power_sensors(snapshot)
        findings += self._id_changes(snapshot)
        findings += self._devices(snapshot)
        findings += self._planning(snapshot)
        findings += self._plausibility(snapshot)
        findings += self._calendars(snapshot)
        findings += self._public_holidays(snapshot)
        findings += self._tariff_problems(snapshot)
        ignore = self.settings.ignore_devices
        # The question about a changed id is about the device's data, not a
        # problem of the device: it is asked for every device.
        return [f for f in findings
                if f.device_id is None or f.device_id not in ignore or f.kind == DEVICE_ID_CHANGED]

    # ------------------------------------------------------------------

    @staticmethod
    def _configuration(snapshot: HealthSnapshot) -> Finding:
        problems = snapshot.configuration_problems
        return Finding(
            CONFIGURATION_NEEDED, Severity.CRITICAL,
            "Nornwatt needs its configuration fixed: nothing is planned or controlled",
            "\n".join(problems), link="/settings",
        )

    @staticmethod
    def _failsafe(snapshot: HealthSnapshot) -> list[Finding]:
        safe = snapshot.failsafe or {}
        if not safe.get("released") or safe.get("reason") in (None, "start") or snapshot.dry_run:
            return []
        reason = safe.get("reason_text") or safe.get("reason")
        detail = safe.get("detail") or ""
        return [Finding(
            CONTROL_RELEASED, Severity.CRITICAL,
            f"Nornwatt has released all devices to their own operation: {reason}",
            (f"{detail[:1].upper()}{detail[1:]}. " if detail else "")
            + "Control resumes by itself once this is resolved.",
            link="/plan",
        )]

    def _connections(self, snapshot: HealthSnapshot) -> list[Finding]:
        return [
            Finding(
                CONNECTION, Severity.WARNING, f"{c.label} is not connected",
                "Nornwatt keeps trying to connect. Check that it is running and that the "
                "address and login under Settings, Connections are right.",
                device_id=c.connection_id,
                raise_after_s=self.settings.unavailable_after_s,
                escalate_to=Severity.CRITICAL if c.core else None,
                escalate_after_s=_ESCALATE_AFTER_S,
                link="/settings/connections",
            )
            for c in snapshot.connections if not c.connected
        ]

    def _devices(self, snapshot: HealthSnapshot) -> list[Finding]:
        down = {
            d.device_id for d in snapshot.devices
            if d.available is not True or (d.age_s is not None and d.age_s > snapshot.stale_after_s)
        }
        findings = []
        for d in snapshot.devices:
            if d.device_id not in down or d.category == "charger":
                continue
            if any(source in down for source in d.depends_on):
                continue  # reported for the device it is calculated from
            stale = d.available is True
            if d.category == "vehicle":
                severity, escalate = Severity.INFO, None
            else:
                severity, escalate = Severity.WARNING, (Severity.CRITICAL if d.core else None)
            findings.append(Finding(
                DEVICE_UNAVAILABLE, severity,
                f"{d.label} has delivered no new values for more than "
                f"{_minutes(snapshot.stale_after_s)}" if stale else f"{d.label} is not responding",
                "Nornwatt cannot read it. Check that the device is switched on and reachable, "
                "and the connection it is read through.",
                device_id=d.device_id,
                # A stale reading has been old for a while already.
                raise_after_s=0.0 if stale else self.settings.unavailable_after_s,
                clear_after_s=60.0,
                escalate_to=escalate, escalate_after_s=_ESCALATE_AFTER_S,
                link=f"/devices/{d.device_id}",
            ))
        return findings

    def _not_following(self, snapshot: HealthSnapshot) -> list[Finding]:
        if not snapshot.commanding:
            return []
        findings = []
        controls = {c.device_id: c for c in snapshot.controls
                    if c.device_id not in snapshot.under_test}

        def finding(device_id: str, label: str, message: str) -> Finding:
            return Finding(
                NOT_FOLLOWING, Severity.WARNING,
                f"{label} does not follow what Nornwatt sends", message,
                device_id=device_id,
                raise_after_s=self.settings.not_following_after_s,
                clear_after_s=120.0,
                escalate_to=Severity.CRITICAL, escalate_after_s=_ESCALATE_AFTER_S,
                link=f"/devices/{device_id}",
            )

        # Entities written through Home Assistant that show another value.
        for d in snapshot.devices:
            if d.device_id in snapshot.under_test:
                continue
            refused = [a for a in d.actuators if a.get("followed") is False]
            if not refused:
                continue
            a = refused[0]
            findings.append(finding(
                d.device_id, d.label,
                f"{a.get('entity_id')} was set to {a.get('desired')!r} and shows "
                f"{a.get('current')!r}. Check that the entity can be changed in Home Assistant "
                "and that nothing else writes it.",
            ))
        # Measured power far from a setpoint the device itself must reach.
        for c in controls.values():
            text = self._power_deviation(c)
            if text:
                findings.append(finding(c.device_id, c.label, text))
        return findings

    def _car_not_charging(self, snapshot: HealthSnapshot) -> list[Finding]:
        """A car that must charge now for its goal and draws nothing.  A car
        may take less than it is sent (full, cold, its own limit), so this
        only judges the case where its goal needs the energy: a missed
        departure target cannot be made up later, hence critical.  A guest
        car has no goal and is not checked."""
        if not snapshot.commanding:
            return []
        findings = []
        for car in snapshot.cars:
            if (not car.plugged or car.charger_id is None
                    or car.charger_id in snapshot.under_test
                    or car.target_soc_pct is None or car.soc_pct is None
                    or car.behaviour != "charge"
                    or car.setpoint_w is None or car.setpoint_w < _CAR_SETPOINT_MIN_W
                    or car.measured_w is None or abs(car.measured_w) > _CAR_IDLE_W
                    or car.soc_pct >= car.target_soc_pct - _CAR_SOC_MARGIN_PCT
                    or car.soc_pct >= _CAR_FULL_PCT):
                continue
            goal = f"the goal {car.target_soc_pct:.0f} %"
            if car.target_by is not None:
                goal += f" by {car.target_by:%H:%M}"
            charger = car.charger_label or car.charger_id
            findings.append(Finding(
                CAR_NOT_CHARGING, Severity.CRITICAL, f"{car.label} is not charging",
                f"Nornwatt sends {car.setpoint_w:.0f} W to {charger} for {goal}, it measures "
                f"{car.measured_w:.0f} W (the car is at {car.soc_pct:.0f} %). Check that the plug "
                "is seated at both ends, the car's own charge limit and charging schedule, "
                "and the wallbox's state.",
                device_id=car.vehicle_id,
                raise_after_s=self.settings.not_following_after_s,
                clear_after_s=120.0,
                link=f"/cars/{car.vehicle_id}",
            ))
        return findings

    @staticmethod
    def _vehicle_max_power(snapshot: HealthSnapshot) -> list[Finding]:
        """A car without its own max charge power: an older config.  Its
        power curve is then learned against the highest limit of the
        chargers, which is not the car's."""
        return [
            Finding(
                VEHICLE_MAX_POWER_MISSING, Severity.INFO,
                f"Set the max charge power of {car.label}",
                f"{car.label} has no max charge power in its settings. Enter its on-board "
                "charger's AC power from the car's data sheet: the power the car takes is "
                "learned against it. Until then, the highest limit of the chargers stands in.",
                device_id=car.vehicle_id,
                link=f"/settings/devices?device={car.vehicle_id}",
            )
            for car in snapshot.cars if not car.max_charge_kw_set
        ]

    @staticmethod
    def _unbound_power_sensors(snapshot: HealthSnapshot) -> list[Finding]:
        """A switch whose Home Assistant device measures its power, while the
        switch has no power sensor bound: its power while on is a configured
        guess where it could be measured and learned."""
        return [
            Finding(
                POWER_SENSOR_UNBOUND, Severity.INFO,
                f"Bind the power sensor of {label}",
                f"{label} has a power sensor in Home Assistant, {entity}, that is not bound in "
                "Nornwatt. Bind it under Power in the switch's settings: the live power is then "
                "measured, and the power while on is learned from it instead of the configured "
                "value.",
                device_id=sid,
                link=f"/settings/devices?device={sid}",
            )
            for sid, label, entity in snapshot.unbound_power_sensors
        ]

    @staticmethod
    def _id_changes(snapshot: HealthSnapshot) -> list[Finding]:
        """A new device while a device of its category vanished with data
        stored: maybe its id changed (config.yaml edited by hand).  Nothing
        moves until the user says it is the same device."""
        out = []
        for new_id, label, olds in snapshot.id_changes:
            old_text = olds[0] if len(olds) == 1 else ", ".join(olds[:-1]) + " or " + olds[-1]
            out.append(Finding(
                DEVICE_ID_CHANGED, Severity.WARNING,
                f"Is {label} the same device as {old_text}?",
                f"{label} is new, and {old_text} is gone, with its history, costs and learned "
                "values still stored. If it is the same device with another ID, its data can move "
                "to it, and its entities in Home Assistant stay the same. Nothing moves until you "
                "answer on its settings page.",
                device_id=new_id,
                link=f"/settings/devices?device={new_id}",
            ))
        return out

    def _power_deviation(self, c: ControlHealth) -> str | None:
        """Why *c* counts as not following its setpoint (None: it follows)."""
        if c.setpoint_w is None or c.measured_w is None or c.forced_charge:
            return None
        sp, measured = c.setpoint_w, c.measured_w
        tolerance = max(self.settings.deviation_w, 0.3 * abs(sp))
        told = f"Nornwatt sends {sp:+.0f} W, the device measures {measured:+.0f} W."
        if c.behaviour not in _FORCED:
            # Following the load on its own, a battery may store PV surplus;
            # charging while the house buys from the grid is not that.
            if (c.category == "battery" and c.behaviour == "self_consumption" and sp < 0
                    and measured > tolerance
                    and c.grid_power_w is not None and c.grid_power_w > tolerance):
                return f"It charges from the grid although it was told to cover the load. {told}"
            return None
        if c.category == "charger":
            # A car takes what it wants up to the setpoint (full, cold, its
            # own limit): only charging against a stop is a deviation.
            if sp == 0 and measured > tolerance:
                return f"It charges although it was told to stop. {told}"
            return None
        if c.category != "battery":
            return None
        full = c.soc_pct is not None and c.soc_pct >= c.max_soc_pct - 1.0
        empty = c.soc_pct is not None and c.soc_pct <= c.min_soc_pct + 1.0

        def curve_text(verb: str, limit_w: float) -> str:
            return (f"Nornwatt sends {sp:+.0f} W, at {c.soc_pct:.0f} % it can {verb} about "
                    f"{round(limit_w, -1):.0f} W, the device measures {measured:+.0f} W.")

        if sp > 0:
            if not c.controls_charge:
                return None
            curve = c.curve_charge_w
            if curve is not None and curve < sp:
                # It slows down as learned: clearly less than it normally
                # takes at its slowest here does not follow, also when nearly full.
                if measured < CLEARLY_BELOW * curve and not full:
                    return ("It charges much less than it has learned to take at this charge "
                            f"level. {curve_text('take', curve)}")
            elif measured < sp - tolerance and not full:
                return f"It charges less than it was told to. {told}"
            if measured > sp + tolerance:
                return f"It charges more than it was told to. {told}"
        elif sp < 0:
            curve = c.curve_discharge_w
            if curve is not None and curve < -sp:
                if measured > -CLEARLY_BELOW * curve and not empty:
                    return ("It discharges much less than it has learned to give at this charge "
                            f"level. {curve_text('give', curve)}")
            elif measured > sp + tolerance and not empty:
                return f"It discharges less than it was told to. {told}"
            if measured < sp - tolerance:
                return f"It discharges more than it was told to. {told}"
        elif abs(measured) > tolerance and c.controls_charge:
            if (measured > 0 and full) or (measured < 0 and empty):
                return None
            return f"It was told to hold and does not. {told}"
        return None

    def _planning(self, snapshot: HealthSnapshot) -> list[Finding]:
        p = snapshot.planning
        if p is None:
            return []
        findings = []
        limit_s = 2 * p.plan_interval_s + 120.0
        age_s = p.plan_age_s if p.plan_age_s is not None else snapshot.uptime_s
        if p.failed_runs >= _FAILED_RUNS or age_s > limit_s:
            if p.failed_runs >= _FAILED_RUNS:
                title = f"The last {p.failed_runs} planning runs failed"
            elif p.plan_age_s is None:
                title = f"No plan yet, {_minutes(age_s)} after the start"
            else:
                title = f"The plan is {_minutes(age_s)} old"
            findings.append(Finding(
                PLANNING, Severity.WARNING, title,
                (f"Last error: {p.last_error}. " if p.last_error else "")
                + "The devices keep following the last plan; without a new one they are "
                  "released to their own operation.",
                clear_after_s=0.0, link="/plan",
            ))
        elif p.dropped_car_goals:
            cars = " and ".join(p.dropped_car_goals)
            findings.append(Finding(
                PLANNING, Severity.WARNING,
                f"The charging goal of {cars} is left out of the plan",
                "With it no plan could be made, so the plan is made without it: the car is not "
                "charged for its target. The other devices follow the plan as usual. Check the "
                "car's target, charge limit and state of charge.",
                clear_after_s=0.0, link="/plan",
            ))
        elif p.timed_out_car_goals:
            cars = " and ".join(p.timed_out_car_goals)
            findings.append(Finding(
                PLANNING, Severity.WARNING,
                f"The charging goal of {cars} is left out of the plan: planning took too long",
                "Planning ran out of time before it found a plan with it, so this plan is made "
                "without it: the car is not charged for its target in this plan. The other "
                "devices follow the plan as usual. The next plan tries again.",
                clear_after_s=0.0, link="/plan",
            ))
        if p.time_limit_runs >= _TIME_LIMIT_RUNS:
            findings.append(Finding(
                PLAN_TIME_LIMIT, Severity.INFO,
                "Planning keeps hitting its time limit",
                f"{_unproven_text(p)}The plans are usable, but may not be the best ones. Longer "
                "slots, a shorter planning horizon or a lower precision under Settings, Planning "
                "make planning faster.",
                link="/settings/planning",
            ))
        if p.prices_missing_for:
            findings.append(Finding(
                PRICES_MISSING, Severity.WARNING,
                f"The prices for tomorrow ({p.prices_missing_for}) are missing",
                "They are usually published in the early afternoon. Until they arrive the plan "
                "uses today's prices for tomorrow.",
                raise_after_s=30 * 60.0, link="/plan",
            ))
        if p.pv_forecast_missing:
            findings.append(Finding(
                PV_FORECAST_MISSING, Severity.WARNING,
                "The PV forecast delivers no values",
                "The plan assumes no PV production until the forecast is back. Check the "
                "forecast under Settings, Forecasts.",
                raise_after_s=30 * 60.0, link="/settings/forecasts",
            ))
        if p.price_outlook_missing:
            findings.append(Finding(
                PRICE_OUTLOOK_MISSING, Severity.WARNING,
                "The plan has no price outlook for the days after its horizon",
                f"{p.price_outlook_missing} The prices after the published ones are estimated "
                "from the mean of the last week, so the plan cannot hold stored energy for a "
                "price peak in the coming days. This clears by itself once the spot price "
                "forecast estimates again.",
                clear_after_s=0.0, link="/learning",
            ))
        return findings

    @staticmethod
    def _calendars(snapshot: HealthSnapshot) -> list[Finding]:
        return [Finding(
            CALENDAR_UNREADABLE, Severity.WARNING,
            f"The calendar {c.label} cannot be read",
            f"Home Assistant answered: {c.error}. The day types this calendar gave before stay "
            "in use; new or changed events are not seen until it can be read again. Check the "
            "calendar in Home Assistant, or its selection under Settings, Calendars.",
            device_id=c.entity, link="/settings/calendars",
        ) for c in snapshot.calendars if c.error]

    @staticmethod
    def _public_holidays(snapshot: HealthSnapshot) -> list[Finding]:
        if not snapshot.holiday_problems:
            return []
        who = "; ".join(f"{person}: {why}" for person, why in snapshot.holiday_problems)
        return [Finding(
            PUBLIC_HOLIDAYS, Severity.WARNING,
            "The public holidays of a person cannot be found",
            f"{who}. Choose the country and region again under Settings, People.",
            link="/settings/people",
        )]

    @staticmethod
    def _tariff_problems(snapshot: HealthSnapshot) -> list[Finding]:
        return [Finding(
            TARIFF_CURRENCY, Severity.WARNING,
            f"The prices of tariff {tariff_id} are not used",
            f"{why} Until then the plan has no prices from this tariff.",
            device_id=tariff_id, clear_after_s=0.0, link="/settings/tariffs",
        ) for tariff_id, why in snapshot.tariff_problems]

    def _plausibility(self, snapshot: HealthSnapshot) -> list[Finding]:
        findings = []
        now = snapshot.now
        for d in snapshot.devices:
            if d.category == "battery":
                previous = self._last_soc.get(d.device_id)
                if d.soc_pct is not None:
                    if (previous is not None
                            and (now - previous[1]).total_seconds() <= _SOC_JUMP_WINDOW_S
                            and abs(d.soc_pct - previous[0]) >= _SOC_JUMP_PCT):
                        self._jumps[d.device_id] = (
                            now, f"from {previous[0]:.0f} % to {d.soc_pct:.0f} %")
                    self._last_soc[d.device_id] = (d.soc_pct, now)
                jump = self._jumps.get(d.device_id)
                if jump is not None:
                    if (now - jump[0]).total_seconds() > _SOC_JUMP_SHOWN_S:
                        del self._jumps[d.device_id]
                    else:
                        findings.append(Finding(
                            SOC_JUMP, Severity.INFO,
                            f"The state of charge of {d.label} jumped {jump[1]}",
                            "The battery corrected its own estimate, or a reading was wrong. "
                            "The plan and the cost of the stored energy start from the new value.",
                            device_id=d.device_id, link=f"/devices/{d.device_id}",
                        ))
            if (d.derived and d.category == "consumer" and d.available
                    and d.power_w is not None and d.power_w < _NEGATIVE_LOAD_W):
                findings.append(Finding(
                    NEGATIVE_LOAD, Severity.INFO,
                    f"{d.label} is calculated as negative consumption",
                    "It is calculated from other devices. One of them probably measures "
                    "something else than configured, or reports late.",
                    device_id=d.device_id, raise_after_s=15 * 60.0, clear_after_s=120.0,
                    link=f"/devices/{d.device_id}",
                ))
        return findings


def prices_missing_for(
    estimated_by_ts: dict[datetime, bool], now: datetime, horizon_end: datetime,
) -> str | None:
    """The local date of tomorrow when its prices should be published by
    *now* (local time, aware) and the price curve has none: every price of
    tomorrow in *estimated_by_ts* (timestamp → estimated?) is an estimate, or
    the curve ends before tomorrow.  ``None`` when they are there, when it is
    too early in the day, when the plan does not reach tomorrow, or without
    any prices (no tariff with a price curve)."""
    if now.hour < PRICES_EXPECTED_HOUR or not estimated_by_ts:
        return None
    tomorrow = (now + timedelta(days=1)).date()
    if horizon_end.astimezone(now.tzinfo).date() < tomorrow:
        return None
    known = [ts for ts, estimated in estimated_by_ts.items() if not estimated]
    if any(ts.astimezone(now.tzinfo).date() >= tomorrow for ts in known):
        return None
    return tomorrow.isoformat()
