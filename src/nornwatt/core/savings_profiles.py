"""Comparison profiles of the savings accounting.

A **comparison profile** is a complete uncontrolled house: for every device
whether it is there and, if so, how it behaves without Nornwatt.  Every
profile runs live next to the real house (one ``SavingsTracker`` each, on the
same samples) and keeps its own slots; which one the UI shows is only a view.

* **PV**: there or not.  Without PV the house has no production and no
  feed-in; its chargers then charge at once when the car is plugged in (a
  behaviour that needs PV surplus has none to take).
* **Batteries**: each not there (no storage, no wear), self-consumption at
  its meter (as configured, a fact of the hardware), on a night timer
  (self-consumption plus charging from the grid in a window up to a level)
  or discharging only in peak hours (``BATTERY_MODES``).
* **Chargers**: always there (a charger that does not exist cannot charge the
  car the real house charged); one of the baseline behaviours of
  ``core/savings`` (``CHARGER_BASELINES``), the timer with its start time,
  the window with its start and end.
* **Threshold devices**: always there (a house without one would not get
  the same service), as a plain thermostat or one that may only run in
  allowed hours (``DEVICE_MODES``).

What each device can choose is described once, as field specs with labels,
help and conditions like the configuration's (``options_of``); the profile
editor shows them with the configuration UI's form.

Profiles cannot be edited: "changing" one saves a new user profile, and the
old one keeps its history until it is deleted.  A device that a profile does
not name (added after the profile was made) runs with its default there
(PV and batteries there, a charger at once when plugged in, a thermostat as a
thermostat), so the profile records on without a gap; a device that is gone
is left out.

**Built-in profiles** form levels, from no PV and no battery up to the
chargers more controlled.  They follow the device list (their settings are
rules, not a list of devices) and exist where the installation has the
devices for them; one that would be the same house as an earlier one is not
created.  User profile 1 is the uncontrolled house an installation had before
profiles (its chargers' baseline settings); it keeps the recorded slots and
the Home Assistant entities of that time.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .device_model import ParamSpec
from .savings import (
    CHARGER_BASELINES,
    LAST_MOMENT,
    MIN_PV,
    PLUG_IN,
    PV_CAR_FIRST,
    PV_SURPLUS,
    START_AT,
    WINDOW,
    ChargerBaseline,
    UncontrolledHouse,
    Window,
)

BUILTIN = "builtin"
USER = "user"

FIRST_PROFILE = 1
"""Id of user profile 1: the uncontrolled house from before profiles, with
the slots, state and entities recorded then (``storage/sqlite``)."""

MAX_USER_PROFILES = 5
"""Most user profiles at a time.  Each profile is one more tracker per control
tick and one more slot per accounting slot; with the built-ins this keeps an
installation at about eight trackers (see ``docs/development.md``)."""

FIRST_ENTITY = "savings"
"""Entity id of user profile 1: the Home Assistant entities of before
(``nw_savings_real`` …)."""

NEEDS_PV = frozenset({PV_SURPLUS, PV_CAR_FIRST, MIN_PV})
"""Charger behaviours that take PV surplus: not offered without PV."""

DEFAULT_START = 22 * 60
DEFAULT_END = 6 * 60

PRESENT = "present"
ABSENT = "absent"
NIGHT_CHARGE = "night_charge"
PEAK_DISCHARGE = "peak_discharge"
BATTERY_MODES = (ABSENT, PRESENT, NIGHT_CHARGE, PEAK_DISCHARGE)
"""What a battery does in a user profile (``present``: self-consumption)."""

THERMOSTAT = "thermostat"
ALLOWED_HOURS = "allowed_hours"
DEVICE_MODES = (THERMOSTAT, ALLOWED_HOURS)
"""What a threshold device does in a user profile."""

TIMED_CHARGERS = (START_AT, WINDOW)
"""Charger behaviours with a start time."""

_ENTITY_RE = re.compile(r"^[a-z0-9_]{1,40}$")


@dataclass(frozen=True)
class BuiltinSpec:
    key: str
    name: str
    pv: bool
    batteries: bool
    charger: str
    start_minute: int = DEFAULT_START
    needs: str = ""
    """What the installation must have for it to be a level of its own:
    ``chargers`` (it differs from the one before only in them)."""

    @property
    def entity_id(self) -> str:
        return f"savings_{self.key}"


BUILTINS: tuple[BuiltinSpec, ...] = (
    BuiltinSpec("without_pv_and_battery", "No PV/battery", False, False, PLUG_IN),
    BuiltinSpec("pv_only", "PV only", True, False, PLUG_IN),
    BuiltinSpec("pv_battery", "PV + battery, cars charge at plug-in", True, True, PLUG_IN),
    BuiltinSpec("pv_battery_cars_night", "PV + battery, cars on a night timer", True, True,
                START_AT, needs="chargers"),
    BuiltinSpec("pv_battery_cars_pv_surplus", "PV + battery, cars on a smart wallbox", True, True,
                PV_SURPLUS, needs="chargers"),
)
"""The built-in levels, in order, from the simplest house to the one closest to
Nornwatt.  Their keys and entity ids never change; the name shown always comes
from here (:func:`display_name`), not from the stored row."""

NO_CARS_NAME = "PV + battery"


def display_name(spec: BuiltinSpec, site: Site) -> str:
    """The name shown for a built-in on *site*: without a charger the
    plug-in level has no cars to name."""
    if spec.key == "pv_battery" and not site.chargers:
        return NO_CARS_NAME
    return spec.name


@dataclass(frozen=True)
class Site:
    """The devices of the installation a profile is resolved against."""

    pv: str | None = None
    """Device id of the measured PV (None: no PV)."""
    batteries: Sequence[str] = ()
    chargers: Mapping[str, float] = field(default_factory=dict)
    """Charger id → its lowest charging power (kW, for ``min_pv``)."""
    devices: Sequence[str] = ()
    """Threshold devices."""
    labels: Mapping[str, str] = field(default_factory=dict)


@dataclass
class Profile:
    """A stored comparison profile (immutable once saved)."""

    id: int
    name: str
    kind: str
    entity_id: str
    created_at: datetime
    settings: dict[str, Any] = field(default_factory=dict)
    """User profiles: ``{"pv": bool, "batteries": {id: {"mode": …,
    "charge_start", "charge_end", "level" | "peak_start", "peak_end"}},
    "chargers": {id: {"baseline": str, "start": "HH:MM", "end": "HH:MM"}},
    "devices": {id: {"mode": …, "start", "end"}}}`` (only the devices there
    were when it was made; the fields of the option chosen).  A battery's
    ``True`` / ``False`` of before means self-consumption / not there, a
    threshold device not named a plain thermostat.  Built-ins: empty (their
    rules)."""
    key: str | None = None
    """Built-ins: the ``BuiltinSpec.key``."""

    @property
    def builtin(self) -> BuiltinSpec | None:
        return next((b for b in BUILTINS if b.key == self.key), None) if self.kind == BUILTIN else None


@dataclass(frozen=True)
class Resolved:
    """A profile on the devices there are now."""

    house: UncontrolledHouse
    chargers: dict[str, ChargerBaseline]
    devices: list[dict[str, Any]]
    """Per device: ``device_id``, ``kind`` (pv / battery / charger / device),
    ``setting`` (``present`` / ``absent`` / a battery mode / a charger
    behaviour / a device mode), ``start`` / ``end`` ("HH:MM", for an option
    with a time window or a start time), ``level`` (night charge, %),
    ``options`` (the option's values as the profile editor's form holds
    them) and ``added`` (True: the device came after the profile, it runs
    with its default)."""

    def key(self) -> tuple:
        """What makes two profiles the same house."""
        house = self.house
        return (
            house.pv, tuple(sorted(house.absent)),
            tuple(sorted((cid, b.profile, b.start_minute if b.profile in TIMED_CHARGERS else 0,
                          b.end_minute if b.profile == WINDOW else 0)
                         for cid, b in self.chargers.items())),
            tuple(sorted((d, w.start_minute, w.end_minute, level)
                         for d, (w, level) in house.grid_charge.items())),
            tuple(sorted((d, w.start_minute, w.end_minute) for d, w in house.discharge_window.items())),
            tuple(sorted((d, w.start_minute, w.end_minute) for d, w in house.device_hours.items())),
        )


def minute_of(text: Any, default: int = DEFAULT_START) -> int:
    """Minute of the day of ``"HH:MM"``; *default* when it is not one."""
    if isinstance(text, str):
        hour, _, minute = text.partition(":")
        if hour.isdigit() and minute.isdigit() and int(hour) < 24 and int(minute) < 60:
            return int(hour) * 60 + int(minute)
    return default


def hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


# ---------------------------------------------------------------------------
# The options per device kind
# ---------------------------------------------------------------------------

_WINDOW_HELP = "Local time; the window may cross midnight (e.g. 22:00 to 06:00)."

PV_OPTIONS: dict[str, ParamSpec] = {
    "mode": ParamSpec(
        str, default=PRESENT, label="PV", choices=(PRESENT, ABSENT),
        choice_labels={PRESENT: "There", ABSENT: "Not there"}),
}

BATTERY_OPTIONS: dict[str, ParamSpec] = {
    "mode": ParamSpec(
        str, default=PRESENT, label="Without Nornwatt the battery",
        choices=(ABSENT, PRESENT, NIGHT_CHARGE, PEAK_DISCHARGE),
        choice_labels={
            ABSENT: "Is not there",
            PRESENT: "Self-consumption",
            NIGHT_CHARGE: "Self-consumption, charging from the grid at night",
            PEAK_DISCHARGE: "Discharges in peak hours only",
        },
        description="The meter it regulates at is the one set for the battery."),
    "charge_start": ParamSpec(
        str, default="00:00", label="Charges from the grid from", widget="time",
        when={"mode": NIGHT_CHARGE}, description=_WINDOW_HELP),
    "charge_end": ParamSpec(
        str, default="06:00", label="Charges until", widget="time", when={"mode": NIGHT_CHARGE}),
    "level": ParamSpec(
        float, default=100, label="Charge level (%)", minimum=0, exclusive_minimum=True, maximum=100,
        when={"mode": NIGHT_CHARGE},
        description="Charge level it charges to from the grid; at most the battery's highest "
                    "charge level"),
    "peak_start": ParamSpec(
        str, default="17:00", label="Covers the load from", widget="time",
        when={"mode": PEAK_DISCHARGE}, description=_WINDOW_HELP),
    "peak_end": ParamSpec(
        str, default="21:00", label="Covers the load until", widget="time", when={"mode": PEAK_DISCHARGE}),
}

CHARGER_OPTIONS: dict[str, ParamSpec] = {
    "baseline": ParamSpec(
        str, default=PLUG_IN, label="Without Nornwatt it charges", choices=CHARGER_BASELINES,
        choice_labels={
            PLUG_IN: "At once, when the car is plugged in",
            PV_SURPLUS: "From PV surplus the house battery leaves",
            PV_CAR_FIRST: "From PV surplus, before the house battery",
            MIN_PV: "With its lowest power, more with PV surplus",
            START_AT: "From a set time of day",
            LAST_MOMENT: "At the last moment only",
            WINDOW: "In a time window",
        },
        description="Whatever you choose, the car reaches the planned charge level by the "
                    "planned time: what is missing is charged at the last moment."),
    "start": ParamSpec(
        str, default=hhmm(DEFAULT_START), label="Starts at", widget="time",
        when={"baseline": TIMED_CHARGERS}, description="Local time."),
    "end": ParamSpec(
        str, default=hhmm(DEFAULT_END), label="Stops at", widget="time",
        when={"baseline": WINDOW}, description=_WINDOW_HELP),
}

DEVICE_OPTIONS: dict[str, ParamSpec] = {
    "mode": ParamSpec(
        str, default=THERMOSTAT, label="Without Nornwatt it runs", choices=DEVICE_MODES,
        choice_labels={THERMOSTAT: "As a plain thermostat",
                       ALLOWED_HOURS: "As a thermostat in allowed hours only"}),
    "start": ParamSpec(
        str, default=hhmm(DEFAULT_START), label="Allowed from", widget="time",
        when={"mode": ALLOWED_HOURS}, description=_WINDOW_HELP),
    "end": ParamSpec(
        str, default=hhmm(DEFAULT_END), label="Allowed until", widget="time",
        when={"mode": ALLOWED_HOURS}),
}

OPTIONS: dict[str, dict[str, ParamSpec]] = {
    "pv": PV_OPTIONS, "battery": BATTERY_OPTIONS, "charger": CHARGER_OPTIONS,
    "device": DEVICE_OPTIONS,
}
"""The option fields per device kind; the first field is the choice."""

CHOICE_HELP: dict[str, dict[str, str]] = {
    "pv": {
        PRESENT: "Produces as measured.",
        ABSENT: "No production and no feed-in: the profile shows what the PV saves.",
    },
    "battery": {
        ABSENT: "No storage and no wear: the profile shows what the battery saves.",
        PRESENT: "Stores the PV surplus and covers the load at its meter, as the battery "
                 "does on its own.",
        NIGHT_CHARGE: "As self-consumption, and in a time window (a cheap night tariff) it "
                      "charges from the grid as fast as it can, up to a level. In the window "
                      "it does not discharge.",
        PEAK_DISCHARGE: "Stores the PV surplus at any time, but covers the load only in a time "
                        "window (the expensive hours).",
    },
    "charger": {
        PLUG_IN: "Charges at full power as soon as the car is plugged in.",
        PV_SURPLUS: "Charges only from the PV surplus the house battery leaves.",
        PV_CAR_FIRST: "Charges from the PV surplus before the house battery takes it.",
        MIN_PV: "Charges with its lowest power all the time, more when there is PV surplus.",
        START_AT: "Waits for a set time of day, then charges at full power. A car plugged in "
                  "up to 8 hours later starts at once.",
        LAST_MOMENT: "Waits and charges only what the plan needs, as late as possible.",
        WINDOW: "Charges at full power (PV first) only between a start and an end time; a car "
                "plugged in during the window starts at once.",
    },
    "device": {
        THERMOSTAT: "On at one threshold, off at the other, at any time of day.",
        ALLOWED_HOURS: "A timer lets it run only between a start and an end time (e.g. a water "
                       "heater at night). Outside these hours it stays off even past its "
                       "threshold, so its value can leave the band; when the hours begin it "
                       "goes on as a thermostat.",
    },
}
"""One line of help per choice, shown with it in the profile editor."""

NEEDS_PV_REASON = "needs PV, which this profile leaves out"

_WINDOWS = (("charge_start", "charge_end"), ("peak_start", "peak_end"), ("start", "end"))


def options_json(kind: str) -> dict[str, Any]:
    """The option fields of a device *kind* in the config UI's JSON form,
    the choice with its help per option (``choice_help``)."""
    specs = OPTIONS[kind]
    fields = {name: spec.to_dict(name) for name, spec in specs.items()}
    fields[next(iter(specs))]["choice_help"] = dict(CHOICE_HELP[kind])
    return fields


def clean_option(kind: str, chosen: Mapping[str, Any], label: str = "") -> tuple[dict[str, Any], list[str]]:
    """The values of a device's option: the choice and the fields that
    belong to it (a field left out: its default), and what is wrong."""
    specs = OPTIONS[kind]
    choice_key = next(iter(specs))
    values = {k: v for k, v in chosen.items() if k in specs and v not in (None, "")}
    choice = values.get(choice_key, specs[choice_key].default)
    prefix = f"{label}: " if label else ""
    if choice not in specs[choice_key].choices:
        return {}, [f"{prefix}unknown option {choice!r}"]
    values[choice_key] = choice
    out: dict[str, Any] = {}
    problems: list[str] = []
    for name, spec in specs.items():
        if not spec.applies(values, specs):
            continue
        value = values.get(name, spec.default)
        if spec.widget == "time":
            if minute_of(value, -1) < 0:
                problems.append(f"{prefix}{spec.label.lower()} must be a time of day (HH:MM)")
                continue
            value = hhmm(minute_of(value))
        elif spec.kind is float:
            number = value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
            if number is None and isinstance(value, str):
                try:
                    number = float(value)
                except ValueError:
                    number = None
            if number is None or not (spec.minimum or 0) < number <= (spec.maximum or number):
                problems.append(f"{prefix}{spec.label.lower()} must be above {spec.minimum:g} "
                                f"and at most {spec.maximum:g}")
                continue
            value = float(number)
        out[name] = value
    for a, b in _WINDOWS:
        if a in out and b in out and out[a] == out[b]:
            problems.append(f"{prefix}a time window must not start and end at the same time")
    return out, problems


def _stored_battery(chosen: Any) -> Mapping[str, Any]:
    """A battery's stored setting as option values (``True`` / ``False``
    of before: self-consumption / not there)."""
    if chosen is False:
        return {"mode": ABSENT}
    if isinstance(chosen, Mapping):
        return chosen
    return {}


def _option(kind: str, chosen: Mapping[str, Any]) -> dict[str, Any]:
    """Lenient ``clean_option`` for a stored profile: what cannot be read is
    the option's (or the kind's) default."""
    out, problems = clean_option(kind, chosen)
    if problems:
        out, problems = clean_option(kind, {k: v for k, v in chosen.items()
                                            if k == next(iter(OPTIONS[kind]))})
    if problems:
        out, _ = clean_option(kind, {})
    return out


def _window(values: Mapping[str, Any], start: str, end: str) -> Window:
    return Window(minute_of(values[start]), minute_of(values[end]))


def resolve(profile: Profile, site: Site) -> Resolved:
    """*profile* on *site*'s devices: the uncontrolled house its tracker runs
    and what each device does there."""
    spec = profile.builtin
    settings = profile.settings or {}
    devices: list[dict[str, Any]] = []
    pv = True
    if site.pv is not None:
        named = spec is not None or "pv" in settings
        pv = spec.pv if spec is not None else bool(settings.get("pv", True))
        devices.append({"device_id": site.pv, "kind": "pv",
                        "setting": PRESENT if pv else ABSENT,
                        "options": {"mode": PRESENT if pv else ABSENT}, "added": not named})
    absent: set[str] = set()
    grid_charge: dict[str, tuple[Window, float]] = {}
    discharge_window: dict[str, Window] = {}
    for device_id in site.batteries:
        chosen = (settings.get("batteries") or {}).get(device_id)
        if spec is not None:
            values = {"mode": PRESENT if spec.batteries else ABSENT}
        else:
            values = _option("battery", _stored_battery(chosen))
        mode = values["mode"]
        entry: dict[str, Any] = {"device_id": device_id, "kind": "battery", "setting": mode,
                                 "options": values, "added": spec is None and chosen is None}
        if mode == ABSENT:
            absent.add(device_id)
        elif mode == NIGHT_CHARGE:
            window = _window(values, "charge_start", "charge_end")
            grid_charge[device_id] = (window, values["level"])
            entry.update(start=values["charge_start"], end=values["charge_end"], level=values["level"])
        elif mode == PEAK_DISCHARGE:
            discharge_window[device_id] = _window(values, "peak_start", "peak_end")
            entry.update(start=values["peak_start"], end=values["peak_end"])
        devices.append(entry)
    chargers: dict[str, ChargerBaseline] = {}
    for cid, min_kw in site.chargers.items():
        chosen = (settings.get("chargers") or {}).get(cid)
        if spec is not None:
            values = {"baseline": spec.charger}
            if spec.charger in TIMED_CHARGERS:
                values["start"] = hhmm(spec.start_minute)
        else:
            values = _option("charger", chosen if isinstance(chosen, Mapping) else {})
        if not pv and values["baseline"] in NEEDS_PV:
            values = {"baseline": PLUG_IN}   # nothing to take: the lowest level of control
        behaviour = values["baseline"]
        start = minute_of(values.get("start"))
        end = minute_of(values.get("end"), DEFAULT_END)
        chargers[cid] = ChargerBaseline(profile=behaviour, start_minute=start, min_kw=min_kw,
                                        end_minute=end)
        devices.append({"device_id": cid, "kind": "charger", "setting": behaviour,
                        "start": hhmm(start) if behaviour in TIMED_CHARGERS else None,
                        "end": hhmm(end) if behaviour == WINDOW else None,
                        "options": values, "added": spec is None and chosen is None})
    device_hours: dict[str, Window] = {}
    for device_id in site.devices:
        chosen = (settings.get("devices") or {}).get(device_id) if spec is None else None
        values = _option("device", chosen if isinstance(chosen, Mapping) else {})
        entry = {"device_id": device_id, "kind": "device", "setting": values["mode"],
                 "options": values, "added": False}
        if values["mode"] == ALLOWED_HOURS:
            device_hours[device_id] = _window(values, "start", "end")
            entry.update(start=values["start"], end=values["end"])
        devices.append(entry)
    for d in devices:
        d["label"] = site.labels.get(d["device_id"], d["device_id"])
    return Resolved(
        house=UncontrolledHouse(pv=pv, absent=frozenset(absent), grid_charge=grid_charge,
                                discharge_window=discharge_window, device_hours=device_hours),
        chargers=chargers, devices=devices,
    )


def applicable_builtins(site: Site) -> list[BuiltinSpec]:
    """The built-ins that are a level of their own on *site*: in order, each
    one that is not the same house as one before it (no PV: "PV only" is the
    house without PV and battery; no battery: "PV + battery" is "PV only";
    no charger: the charger levels are "PV + battery")."""
    out: list[BuiltinSpec] = []
    seen: set[tuple] = set()
    now = datetime.now().astimezone()
    for spec in BUILTINS:
        if spec.needs == "chargers" and (not site.chargers or site.pv is None):
            continue
        key = resolve(Profile(0, spec.name, BUILTIN, spec.entity_id, now, key=spec.key), site).key()
        if key in seen:
            continue
        seen.add(key)
        out.append(spec)
    return out


def same_as_user(profiles: Iterable[Profile], site: Site) -> dict[int, int]:
    """Built-in id → the user profile that is the same house on *site*.

    Such a built-in is still recorded (its Home Assistant entities keep their
    figures) but not listed: two profiles with the same figures.  It is listed
    again when that user profile is deleted or no longer the same house (a
    device added later)."""
    profiles = list(profiles)
    users: dict[tuple, int] = {}
    for p in profiles:
        if p.kind == USER:
            users.setdefault(resolve(p, site).key(), p.id)
    return {p.id: users[k] for p in profiles
            if p.kind == BUILTIN and (k := resolve(p, site).key()) in users}


def from_charger_params(site: Site, params: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """User profile 1's settings from the chargers' former ``baseline`` /
    ``baseline_start`` settings (*params* per charger id): the uncontrolled
    house an installation had before profiles."""
    chargers: dict[str, dict[str, Any]] = {}
    for cid in site.chargers:
        p = params.get(cid) or {}
        behaviour = str(p.get("baseline") or PLUG_IN)
        if behaviour not in CHARGER_BASELINES:
            behaviour = PLUG_IN
        chargers[cid] = {"baseline": behaviour,
                         "start": hhmm(minute_of(p.get("baseline_start")))}
    out: dict[str, Any] = {"batteries": {b: True for b in site.batteries}, "chargers": chargers}
    if site.pv is not None:
        out["pv"] = True
    return out


def check_settings(site: Site, settings: Any) -> tuple[dict[str, Any], list[str]]:
    """A user profile's *settings* as given by the UI, cleaned to the
    devices there are, and the problems with them."""
    problems: list[str] = []
    if not isinstance(settings, Mapping):
        return {}, ["settings must be an object"]
    out: dict[str, Any] = {}
    if site.pv is not None:
        out["pv"] = bool(settings.get("pv", True))

    def section(key: str, kind: str, ids: Iterable[str], stored=lambda v: v) -> None:
        given = settings.get(key) or {}
        if not isinstance(given, Mapping):
            problems.append(f"{key} must be an object")
            given = {}
        out[key] = {}
        for device_id in ids:
            chosen = stored(given.get(device_id))
            label = site.labels.get(device_id, device_id)
            values, wrong = clean_option(kind, chosen if isinstance(chosen, Mapping) else {}, label)
            if kind == "charger" and not wrong and not out.get("pv", True) \
                    and values["baseline"] in NEEDS_PV:
                wrong = [f"{label}: without PV a charger has no PV surplus to charge from"]
            problems.extend(wrong)
            if not wrong:
                out[key][device_id] = values

    section("batteries", "battery", site.batteries, _stored_battery)
    section("chargers", "charger", site.chargers)
    section("devices", "device", site.devices)
    return out, problems


def check_entity_id(entity_id: Any, taken: Sequence[str]) -> str | None:
    """Problem with a user profile's entity id, None when it is fine."""
    if not isinstance(entity_id, str) or not _ENTITY_RE.match(entity_id):
        return "entity id: 1 to 40 of a-z, 0-9 and _"
    if entity_id in taken or entity_id in {b.entity_id for b in BUILTINS}:
        return f"entity id {entity_id!r} is used by another profile"
    return None


_BEHAVIOUR_TEXT = {
    "plug_in": "charges at once when the car is plugged in, up to the planned level",
    "pv_surplus": "charges from the PV surplus the house battery leaves",
    "pv_car_first": "charges from the PV surplus before the house battery",
    "min_pv": "charges with its lowest power, more with PV surplus",
    "start_at": "starts charging at {start}, up to the planned level",
    "last_moment": "charges at the last moment that still reaches the plan",
    "window": "charges at full power from {start} to {end} (PV first), not outside these hours",
}
_LAST_MOMENT = "; what is missing for the plan is charged at the last moment"
_ADDED = " (added after the profile was made: its default)"


def battery_timer_text(entry: Mapping[str, Any]) -> str:
    """The timer of a battery in a profile, to follow what it does at its
    meter ("" for plain self-consumption)."""
    if entry.get("setting") == NIGHT_CHARGE:
        return (f"; from {entry['start']} to {entry['end']} it charges from the grid up to "
                f"{entry['level']:g} % and does not discharge")
    if entry.get("setting") == PEAK_DISCHARGE:
        return f"; it covers the load only from {entry['start']} to {entry['end']}"
    return ""


def device_text(entry: Mapping[str, Any]) -> str:
    """What a device does in a profile (``Resolved.devices`` entry), one line."""
    kind, setting = entry["kind"], entry["setting"]
    if kind == "pv":
        text = "produces as measured" if setting == PRESENT else "not there: no production, no feed-in"
    elif kind == "battery":
        text = ("not there: no storage, no wear" if setting == ABSENT
                else "stores the PV surplus and covers the load at its meter"
                + battery_timer_text(entry))
    elif kind == "charger":
        text = _BEHAVIOUR_TEXT.get(setting, setting).format(
            start=entry.get("start") or "", end=entry.get("end") or "")
        if setting not in ("plug_in", "last_moment"):
            text += _LAST_MOMENT
    elif setting == ALLOWED_HOURS:
        text = (f"a thermostat allowed to run only from {entry['start']} to {entry['end']}: "
                "outside these hours it stays off, also past its threshold")
    else:
        text = "a plain thermostat: on at one threshold, off at the other"
    if entry.get("added"):
        text += _ADDED
    return text
