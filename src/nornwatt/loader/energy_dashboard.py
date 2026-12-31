"""Import the consumers of the Home Assistant Energy dashboard as devices.

Opt-in with a top-level ``energy_dashboard:`` section::

    energy_dashboard:
      import_consumers: true
      # Leave out entries that are modelled otherwise (EV chargers, the heat
      # pump, controllable loads).  Matches the energy sensor, the power
      # sensor, the name shown in HA or the generated device id.
      exclude:
        - sensor.chargepoint_bella_energy
        - Bandit
      # Entries that are heating or cooling (an air conditioner, a heat pump):
      # listed with the heating and cooling devices instead of the appliances.
      heating_cooling:
        - Climate Cinema
      tariff: household          # optional; default: the default tariff
      learning:                  # optional extra options for the learned forecasts
        history_days: 365

Every "Individual device" of the Energy dashboard becomes a consumer:

* with a power sensor (``stat_rate``) a ``homeassistant_sensor`` device that
  reads it live and learns its forecast from it (default learning, see
  ``forecast_config``);
* with only an energy meter, a virtual ``generic_consumer`` whose ``learned``
  forecast is trained on the meter's hourly consumption.

Entries whose sensors already appear anywhere in a configured device are
skipped, so a device you configured yourself always wins.  A device nested
under another one in the dashboard ("upstream device") is marked
``included_in`` its parent, and the parent learns its own load minus the
children's.

The dashboard configuration is only reachable over the WebSocket API.  The
last copy fetched is cached next to the database, so a restart while Home
Assistant is down keeps the same devices; an empty answer while the cached
copy has devices is not believed either (``DashboardStatus.accept_empty``).
Which copy is in use is kept in a ``DashboardStatus``, so the settings page
can say that it may be old and ``server/app/dashboard_watch`` retries.

Ids: each energy sensor keeps the id it was given first
(``energy_dashboard_ids.json`` next to the cache), so a device keeps its
history and what it learned when it is renamed, gets a power sensor or moves
in the dashboard.  A removed device's id stays reserved for it.  The first
start with that memory fills it with the ids as they were made before: from
the name, numbered in the dashboard's order.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path
from typing import Any

from ..core.config import AppConfig
from ..core.device_model import Capability, DeviceCategory, DeviceSpec

_log = logging.getLogger(__name__)

_FETCH_TIMEOUT_S = 20.0
CACHE_FILE = "energy_dashboard_prefs.json"
IDS_FILE = "energy_dashboard_ids.json"


@dataclass
class DashboardStatus:
    """Which copy of the dashboard the running devices were made from."""

    fresh: bool = False
    """Read from Home Assistant at the last build (else the cached copy, or none)."""
    read_at: datetime | None = None
    """When the copy in use was read from Home Assistant."""
    problem: str | None = None
    """Why the last read was not used (``unreachable``, ``empty``)."""
    applied: str | None = None
    """``imported_fingerprint`` of the devices made at the last build."""
    accept_empty: bool = False
    """Believe an empty answer (it stayed empty long enough)."""

    def to_dict(self) -> dict[str, Any]:
        return {"fresh": self.fresh, "problem": self.problem,
                "read_at": self.read_at.isoformat() if self.read_at else None}


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "consumer"


def _strings(value: Any) -> set[str]:
    """Every string anywhere inside *value* (dicts, lists, scalars)."""
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        return set().union(*(_strings(v) for v in value.values())) if value else set()
    if isinstance(value, (list, tuple)):
        return set().union(*(_strings(v) for v in value)) if value else set()
    return set()


def entry_keys(entry: dict[str, Any]) -> set[str]:
    """What ``exclude`` and ``heating_cooling`` may call an entry of the
    dashboard (lower case): its sensors, its name, the id made from it."""
    stat, name = str(entry["stat_consumption"]), str(entry.get("name") or entry["stat_consumption"])
    return {k for k in (stat.lower(), str(entry.get("stat_rate") or "").lower(), name.lower(), _slug(name)) if k}


def sensor_owners(devices: Iterable[DeviceSpec]) -> dict[str, str]:
    """Every string in the configured *devices* (so every sensor) → the device."""
    used: dict[str, str] = {}
    for spec in devices:
        for s in _strings(spec.to_dict()):
            used.setdefault(s, spec.id)
    return used


def dashboard_entries(
    prefs: dict[str, Any], options: dict[str, Any], devices: Iterable[DeviceSpec]
) -> list[dict[str, Any]]:
    """The dashboard's individual devices and what Nornwatt does with each, for
    the settings page: ``use`` is ``appliance``, ``heating_cooling``,
    ``left_out`` or ``own`` (set up as a device of its own: ``device_id``).

    ``state`` is what runs of it (*devices*: the running ones): ``measured``
    (read from its power sensor), ``estimated`` (from its energy meter),
    ``left_out``, ``own``, ``no_learning`` (only a meter, and learning is
    off) or ``pending`` (not running yet: it comes with the next take-over)."""
    devices = list(devices)
    owners = sensor_owners(d for d in devices if not d.energy_dashboard)
    imported = {d.energy_dashboard: d.id for d in devices if d.energy_dashboard}
    running = {d.energy_dashboard: d for d in devices if d.energy_dashboard}
    learning = options.get("learning", True)
    exclude = {str(e).lower() for e in options.get("exclude") or []}
    heating = {str(e).lower() for e in options.get("heating_cooling") or []}
    out = []
    for entry in prefs.get("device_consumption") or []:
        stat = entry.get("stat_consumption")
        if not stat:
            continue
        rate, keys = entry.get("stat_rate") or None, entry_keys(entry)
        owner = owners.get(stat) or (owners.get(rate) if rate else None)
        use = ("left_out" if keys & exclude else "own" if owner
               else "heating_cooling" if keys & heating else "appliance")
        spec = running.get(stat)
        if use in ("left_out", "own"):
            state = use
        elif spec is not None:
            state = "measured" if spec.bound_entity(Capability.POWER_W) else "estimated"
        elif rate is None and learning is False:
            state = "no_learning"
        else:
            state = "pending"
        out.append({
            "stat": stat, "power": rate, "name": str(entry.get("name") or stat), "keys": sorted(keys),
            "use": use, "device_id": owner if use == "own" else imported.get(stat), "state": state,
        })
    return out


_SENSOR_TYPES = ("homeassistant_sensor", "generic_homeassistant")  # read through Home Assistant sensors


def _readable(entity_id: str | None) -> str | None:
    """A name made from an entity id (``sensor.grid_import_energy`` → "Grid import energy"),
    for a sensor Home Assistant has no friendly name for: never the raw id."""
    if not entity_id:
        return None
    words = entity_id.split(".", 1)[-1].split(":", 1)[-1].replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else None


def _entity(value: Any) -> str | None:
    """*value* when it is an entity id (a statistic of another source,
    ``tibber:energy``, cannot be read live)."""
    return value if isinstance(value, str) and "." in value and ":" not in value else None


def _power_binding(source: dict[str, Any], kind: str) -> dict[str, Any] | None:
    """The ``power_w`` binding of an energy source, in Nornwatt's sign.

    Home Assistant counts what flows *out of* the source as positive (from the
    grid, produced, discharged); Nornwatt what the device draws or charges (a
    grid meter: imports).  So solar and batteries are inverted."""
    cfg = source.get("power_config") or {}
    out_of, into = _entity(cfg.get("stat_rate_from")), _entity(cfg.get("stat_rate_to"))
    if out_of and into:
        one, other = (out_of, into) if kind == "grid" else (into, out_of)
        return {"import_entity": one, "export_entity": other}
    inverted = _entity(cfg.get("stat_rate_inverted"))
    entity = inverted or _entity(cfg.get("stat_rate")) or _entity(source.get("stat_rate"))
    if entity is None:
        return None
    invert = (kind != "grid") != bool(inverted)
    return {"entity": entity, **({"invert_sign": True} if invert else {})}


def _grid_connections(source: dict[str, Any]) -> list[dict[str, Any]]:
    """A grid source as one entry per connection.  Home Assistant before 2026
    kept lists of flows and power sensors in one source."""
    if "flow_from" not in source and "flow_to" not in source:
        return [source]
    out = []
    for flow, back, power in zip_longest(
            source.get("flow_from") or [], source.get("flow_to") or [], source.get("power") or [], fillvalue={}):
        out.append({
            **power, "type": "grid",
            "stat_energy_from": flow.get("stat_energy_from"), "stat_energy_to": back.get("stat_energy_to"),
            "entity_energy_price": flow.get("entity_energy_price"),
            "number_energy_price": flow.get("number_energy_price"),
            "entity_energy_price_export": back.get("entity_energy_price"),
            "number_energy_price_export": back.get("number_energy_price"),
        })
    return out


def dashboard_sources(
    prefs: dict[str, Any], devices: Iterable[DeviceSpec], entities: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The grid connections, solar systems and batteries of the dashboard, as
    far as it describes them, to be set up as devices (the settings page asks
    for the rest).  *entities*: Home Assistant's entities
    (``HAClient.entity_catalog``), to find what the dashboard does not name on
    the same Home Assistant device.  ``device_id``: the device that already
    reads one of its sensors."""
    devices = list(devices)
    owners = sensor_owners(d for d in devices if not d.energy_dashboard)
    specs = {d.id: d for d in devices}
    catalogue = {e["entity_id"]: e for e in entities}

    def sibling(of: list[str | None], unit: tuple[str, ...], device_class: str) -> str | None:
        homes = {catalogue[e].get("device") for e in of if e in catalogue} - {None}
        found = [i for i, e in catalogue.items() if e.get("device") in homes
                 and e.get("unit") in unit and e.get("device_class") == device_class]
        return found[0] if len(found) == 1 else None

    out = []
    for raw in prefs.get("energy_sources") or []:
        kind = raw.get("type")
        if kind not in ("grid", "solar", "battery"):
            continue
        for source in _grid_connections(raw) if kind == "grid" else [raw]:
            energy = [source.get("stat_energy_from"), source.get("stat_energy_to")]
            binding = _power_binding(source, kind)
            if binding is None and (found := sibling(energy, ("W", "kW"), "power")):
                binding = {"entity": found, **({"invert_sign": True} if kind == "solar" else {})}
            cfg = source.get("power_config") or {}
            sensors = [s for s in (*energy, source.get("stat_rate"), *cfg.values()) if isinstance(s, str)]
            entry: dict[str, Any] = {
                "key": next(iter(sensors), f"{kind}_{len(out)}"), "kind": kind,
                "name": source.get("name") or None, "power": binding,
                # What tells two batteries apart when they have no name.
                "sensor": next((catalogue[s].get("name") or _readable(s) for s in (
                    *((binding or {}).get(k) for k in ("entity", "import_entity")), *sensors) if s in catalogue),
                    _readable(next(iter(sensors), None))),
                "device_id": next((owners[s] for s in sensors if s in owners), None),
            }
            # Set up before the dashboard had a power sensor for it: offered.
            # Only for a device read through Home Assistant sensors; one with an
            # integration of its own or calculated from others has a power already.
            own = specs.get(entry["device_id"] or "")
            entry["power_missing"] = bool(
                own is not None and binding is not None and own.type in _SENSOR_TYPES
                and Capability.POWER_W not in own.capabilities)
            if kind == "battery":
                entry["soc"] = _entity(source.get("stat_soc")) or sibling(sensors, ("%",), "battery")
                entry["capacity_kwh"] = source.get("capacity")
            if kind == "grid":
                entry["price"] = {
                    "import": source.get("number_energy_price"), "import_entity": source.get("entity_energy_price"),
                    "export": source.get("number_energy_price_export"),
                    "export_entity": source.get("entity_energy_price_export"),
                }
            out.append(entry)
    return out


def _new_id(slug: str, taken: Iterable[str] | set[str]) -> str:
    device_id, n = slug, 2
    while device_id in taken:
        device_id = f"{slug}_{n}"
        n += 1
    return device_id


def add_dashboard_consumers(
    app_config: AppConfig, prefs: dict[str, Any], options: dict[str, Any],
    ids: dict[str, str] | None = None, quiet: bool = False,
) -> list[str]:
    """Add the dashboard's consumers from *prefs* to ``app_config.devices``.

    *ids*: the id each energy sensor was given before (``IDS_FILE``); a known
    sensor gets its id back, a new one a new id that no sensor had (added to
    *ids*).  Without it, ids are made as before that memory existed: from the
    name, numbered in the dashboard's order.

    *quiet*: only a look at what the dashboard would make (logged at debug level).

    Returns the ids of the devices added.
    """
    info = _log.debug if quiet else _log.info
    exclude = {str(e).lower() for e in options.get("exclude") or []}
    heating_cooling = {str(e).lower() for e in options.get("heating_cooling") or []}
    learning = options.get("learning", True)
    learn_opts = dict(learning) if isinstance(learning, dict) else {}
    tariff = options.get("tariff")

    used = sensor_owners(app_config.devices.values())

    added: dict[str, DeviceSpec] = {}        # device id → spec
    by_stat: dict[str, str] = {}             # stat_consumption → device id
    entries: list[dict[str, Any]] = []
    consumption = [e for e in prefs.get("device_consumption") or [] if e.get("stat_consumption")]
    if ids is not None:
        # Known sensors first, so a new one never takes an id of theirs; new
        # ones in the order of their sensor, so the order of the dashboard
        # does not decide which of two of the same name gets which id.
        consumption.sort(key=lambda e: (0, "") if e["stat_consumption"] in ids
                         else (1, str(e["stat_consumption"])))
    for entry in consumption:
        stat = entry["stat_consumption"]
        rate = entry.get("stat_rate") or None
        name = str(entry.get("name") or stat)
        slug = _slug(name)
        keys = entry_keys(entry)
        if keys & exclude:
            info("Energy dashboard: %s (%s) excluded", name, stat)
            continue
        owner = used.get(stat) or (used.get(rate) if rate else None)
        if owner is not None:
            info("Energy dashboard: %s (%s) is already configured as %r", name, stat, owner)
            continue
        if rate is None and learning is False:
            # Nothing to read live and nothing to forecast.
            continue

        known = ids.get(stat) if ids is not None else None
        if known is not None and known not in app_config.devices and known not in added:
            device_id = known
        else:
            reserved = set(ids.values()) if ids is not None else set()
            device_id = _new_id(slug, reserved | set(app_config.devices) | set(added))
            if ids is not None:
                ids[stat] = device_id

        spec = DeviceSpec(
            id=device_id,
            category=DeviceCategory.CONSUMER,
            type="generic_consumer",
            label=name,
            import_tariff=tariff or None,
            energy_dashboard=stat,
        )
        if keys & heating_cooling:
            spec.params["purpose"] = "heating_cooling"
        if rate is not None:
            spec.type = "homeassistant_sensor"
            spec.capabilities = {Capability.POWER_W: {"entity": rate}}
            spec.learning = dict(learn_opts) if learning is not False else False
        else:
            spec.forecast = {"type": "learned", "history_entity": stat, **learn_opts}
        added[device_id] = spec
        by_stat[stat] = device_id
        entries.append(entry)

    # Nesting: a child's load is inside its parent's meter.
    for entry in entries:
        parent_stat = entry.get("included_in_stat")
        if not parent_stat:
            continue
        child_id = by_stat[entry["stat_consumption"]]
        parent_id = by_stat.get(parent_stat)
        if parent_id is None:
            if parent_stat in used and not quiet:
                _log.warning(
                    "Energy dashboard: %s is part of %r — its load may be counted twice; "
                    "exclude one of them", child_id, used[parent_stat],
                )
            continue
        child, parent = added[child_id], added[parent_id]
        child.included_in = parent_id
        child_entity = (
            child.bound_entity(Capability.POWER_W) or (child.forecast or {})["history_entity"]
        )
        target = parent.forecast or parent.learning
        if isinstance(target, dict):
            target.setdefault("subtract", []).append(child_entity)
            target["subtract"].sort()

    app_config.devices.update(added)
    if added:
        info("Energy dashboard: imported %d consumers: %s", len(added), ", ".join(added))
    return list(added)


def imported_fingerprint(app_config: AppConfig) -> str:
    """What the dashboard made of *app_config*: its imported devices, in a
    form that does not depend on the dashboard's order."""
    made = {spec.id: spec.to_dict() for spec in app_config.devices.values() if spec.energy_dashboard}
    return json.dumps(made, sort_keys=True, default=str)


def has_consumers(prefs: dict[str, Any] | None) -> bool:
    return any(e.get("stat_consumption") for e in (prefs or {}).get("device_consumption") or [])


def read_cache(data_dir: Path | None) -> dict[str, Any] | None:
    """The copy of the dashboard read last (None: none, or unreadable)."""
    cache = data_dir / CACHE_FILE if data_dir is not None else None
    if cache is None or not cache.exists():
        return None
    try:
        return json.loads(cache.read_text())
    except (OSError, ValueError) as exc:
        _log.warning("Energy dashboard cache unreadable: %s", exc)
        return None


def write_cache(data_dir: Path | None, prefs: dict[str, Any]) -> None:
    if data_dir is None:
        return
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / CACHE_FILE).write_text(json.dumps(prefs, indent=2))
    except OSError as exc:
        _log.warning("Could not cache the energy dashboard: %s", exc)


def _cache_time(data_dir: Path | None) -> datetime | None:
    try:
        return datetime.fromtimestamp((data_dir / CACHE_FILE).stat().st_mtime, UTC) if data_dir else None
    except OSError:
        return None


def load_ids(app_config: AppConfig, data_dir: Path | None, prefs: dict[str, Any]) -> dict[str, str]:
    """The id each energy sensor was given (``IDS_FILE``).  Without the file
    (the first start with it), the ids made before from the copy read last
    (*prefs* when there is none): those are the ids running until now."""
    path = data_dir / IDS_FILE if data_dir is not None else None
    if path is not None and path.exists():
        try:
            got = json.loads(path.read_text())
            return {str(k): str(v) for k, v in (got.get("ids") or {}).items()}
        except (OSError, ValueError, AttributeError) as exc:
            _log.warning("Energy dashboard ids unreadable (%s) — made again", exc)
    seed = read_cache(data_dir) or prefs
    probe = copy.copy(app_config)
    probe.devices = dict(app_config.devices)
    add_dashboard_consumers(probe, seed, app_config.energy_dashboard or {}, quiet=True)
    return {spec.energy_dashboard: spec.id for spec in probe.devices.values()
            if spec.energy_dashboard and spec.id not in app_config.devices}


def save_ids(data_dir: Path | None, ids: dict[str, str]) -> None:
    if data_dir is None:
        return
    path = data_dir / IDS_FILE
    try:
        if path.exists() and json.loads(path.read_text()).get("ids") == ids:
            return
    except (OSError, ValueError, AttributeError):
        pass
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"ids": ids}, indent=2, sort_keys=True))
    except OSError as exc:
        _log.warning("Could not store the energy dashboard ids: %s", exc)


async def fetch_prefs(ha_client: Any) -> dict[str, Any]:
    """The dashboard as Home Assistant has it now (raises when it cannot be read)."""
    prefs = await asyncio.wait_for(ha_client.get_energy_prefs(), _FETCH_TIMEOUT_S)
    if not isinstance(prefs, dict):
        raise ValueError("the Energy dashboard answered with no configuration")
    return prefs


def add_with_ids(
    app_config: AppConfig, prefs: dict[str, Any], data_dir: Path | None, *, store: bool,
) -> list[str]:
    """``add_dashboard_consumers`` with the remembered ids; *store*: keep the
    ids of new sensors."""
    ids = load_ids(app_config, data_dir, prefs)
    before = dict(ids)
    added = add_dashboard_consumers(app_config, prefs, app_config.energy_dashboard or {}, ids, quiet=not store)
    if store and (ids != before or not (data_dir is not None and (data_dir / IDS_FILE).exists())):
        save_ids(data_dir, ids)
    return added


async def import_energy_dashboard(
    app_config: AppConfig, ha_client: Any, data_dir: Path | None = None,
    status: DashboardStatus | None = None,
) -> list[str]:
    """Fetch the Energy dashboard and add its consumers (if enabled).

    Never raises: without Home Assistant (and without a cached copy) nothing
    is imported.  A dashboard that cannot be read, or answers without devices
    while the cached copy has some, leaves the cached copy in use; *status*
    says which copy was used.
    """
    options = app_config.energy_dashboard or {}
    if not options.get("import_consumers"):
        return []
    if ha_client is None:
        _log.warning("energy_dashboard.import_consumers needs the homeassistant backend")
        return []
    status = status if status is not None else DashboardStatus()

    cached = read_cache(data_dir)
    try:
        prefs = await fetch_prefs(ha_client)
    except Exception as exc:  # noqa: BLE001
        status.fresh, status.problem = False, "unreachable"
        if cached is None:
            _log.warning("Energy dashboard unavailable (%s) — no consumers imported", exc)
            status.read_at, status.applied = None, imported_fingerprint(app_config)
            return []
        _log.warning("Energy dashboard unavailable (%s) — using the cached copy", exc)
        prefs, status.read_at = cached, _cache_time(data_dir)
    else:
        if not has_consumers(prefs) and has_consumers(cached) and not status.accept_empty:
            _log.warning("Energy dashboard answered without devices — using the cached copy for now")
            status.fresh, status.problem = False, "empty"
            prefs, status.read_at = cached or {}, _cache_time(data_dir)
        else:
            status.fresh, status.problem, status.read_at = True, None, datetime.now(UTC)
            status.accept_empty = False
    # The ids first: without their memory they are made from the copy read
    # last, which the fresh one replaces.
    added = add_with_ids(app_config, prefs, data_dir, store=True)
    if status.fresh:
        write_cache(data_dir, prefs)
    status.applied = imported_fingerprint(app_config)
    return added
