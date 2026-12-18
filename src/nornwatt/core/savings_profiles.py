"""Comparison profiles of the savings accounting.

A **comparison profile** is a complete uncontrolled house: for every device
whether it is there and, if so, how it behaves without Nornwatt.  Every
profile runs live next to the real house (one ``SavingsTracker`` each, on the
same samples) and keeps its own slots; which one the UI shows is only a view.

* **PV**: there or not.  Without PV the house has no production and no
  feed-in; its chargers then charge at once when the car is plugged in (a
  behaviour that needs PV surplus has none to take).
* **Batteries**: each there (on its meter as configured, a fact of the
  hardware) or not (no storage, no wear).
* **Chargers**: always there (a charger that does not exist cannot charge the
  car the real house charged); one of the baseline behaviours of
  ``core/savings`` (``CHARGER_BASELINES``), the timer with its start time.
* **Threshold devices**: always there, as a plain thermostat.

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

from .savings import (
    CHARGER_BASELINES,
    MIN_PV,
    PLUG_IN,
    PV_CAR_FIRST,
    PV_SURPLUS,
    START_AT,
    ChargerBaseline,
    UncontrolledHouse,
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
    """User profiles: ``{"pv": bool, "batteries": {id: bool},
    "chargers": {id: {"baseline": str, "start": "HH:MM"}}}`` (only the
    devices there were when it was made).  Built-ins: empty (their rules)."""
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
    ``setting`` (``present`` / ``absent`` / a charger behaviour /
    ``thermostat``), ``start`` (timer: "HH:MM") and ``added`` (True: the
    device came after the profile, it runs with its default)."""

    def key(self) -> tuple:
        """What makes two profiles the same house."""
        return (
            self.house.pv, tuple(sorted(self.house.absent)),
            tuple(sorted((cid, b.profile, b.start_minute if b.profile == START_AT else 0)
                         for cid, b in self.chargers.items())),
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
                        "setting": "present" if pv else "absent", "added": not named})
    absent: set[str] = set()
    for device_id in site.batteries:
        chosen = (settings.get("batteries") or {}).get(device_id)
        there = spec.batteries if spec is not None else (True if chosen is None else bool(chosen))
        if not there:
            absent.add(device_id)
        devices.append({"device_id": device_id, "kind": "battery",
                        "setting": "present" if there else "absent",
                        "added": spec is None and chosen is None})
    chargers: dict[str, ChargerBaseline] = {}
    for cid, min_kw in site.chargers.items():
        chosen = (settings.get("chargers") or {}).get(cid)
        if spec is not None:
            behaviour, start = spec.charger, spec.start_minute
        elif isinstance(chosen, Mapping) and chosen.get("baseline") in CHARGER_BASELINES:
            behaviour = str(chosen["baseline"])
            start = minute_of(chosen.get("start"))
        else:
            behaviour, start = PLUG_IN, DEFAULT_START
        if not pv and behaviour in NEEDS_PV:
            behaviour = PLUG_IN   # nothing to take: the lowest level of control
        chargers[cid] = ChargerBaseline(profile=behaviour, start_minute=start, min_kw=min_kw)
        devices.append({"device_id": cid, "kind": "charger", "setting": behaviour,
                        "start": hhmm(start) if behaviour == START_AT else None,
                        "added": spec is None and chosen is None})
    for device_id in site.devices:
        devices.append({"device_id": device_id, "kind": "device", "setting": "thermostat",
                        "added": False})
    for d in devices:
        d["label"] = site.labels.get(d["device_id"], d["device_id"])
    return Resolved(
        house=UncontrolledHouse(pv=pv, absent=frozenset(absent)),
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
    batteries = settings.get("batteries") or {}
    out["batteries"] = {b: bool(batteries.get(b, True)) for b in site.batteries}
    chargers = settings.get("chargers") or {}
    out["chargers"] = {}
    for cid in site.chargers:
        chosen = chargers.get(cid) or {}
        behaviour = str(chosen.get("baseline") or PLUG_IN)
        if behaviour not in CHARGER_BASELINES:
            problems.append(f"{cid}: unknown behaviour {behaviour!r}")
            continue
        if not out.get("pv", True) and behaviour in NEEDS_PV:
            problems.append(f"{site.labels.get(cid, cid)}: without PV a charger has no PV "
                            "surplus to charge from")
            continue
        start = chosen.get("start") or hhmm(DEFAULT_START)
        if behaviour == START_AT and minute_of(start, -1) < 0:
            problems.append(f"{site.labels.get(cid, cid)}: start time must be HH:MM")
            continue
        out["chargers"][cid] = {"baseline": behaviour, "start": hhmm(minute_of(start))}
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
    "start_at": "starts charging at {time}, up to the planned level",
    "last_moment": "charges at the last moment that still reaches the plan",
}
_LAST_MOMENT = "; what is missing for the plan is charged at the last moment"


def device_text(entry: Mapping[str, Any]) -> str:
    """What a device does in a profile (``Resolved.devices`` entry), one line."""
    kind, setting = entry["kind"], entry["setting"]
    if kind == "pv":
        text = "produces as measured" if setting == "present" else "not there: no production, no feed-in"
    elif kind == "battery":
        text = ("stores the PV surplus and covers the load at its meter" if setting == "present"
                else "not there: no storage, no wear")
    elif kind == "charger":
        text = _BEHAVIOUR_TEXT.get(setting, setting).format(time=entry.get("start") or "")
        if setting not in ("plug_in", "last_moment"):
            text += _LAST_MOMENT
    else:
        text = "a plain thermostat: on at one threshold, off at the other"
    if entry.get("added"):
        text += " (added after the profile was made: its default)"
    return text
