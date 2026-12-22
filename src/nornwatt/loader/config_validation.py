"""Checks of the config sections other than ``devices:``, and of the
forecast / learning options inside devices.

``validate_sections(raw)`` returns every problem in the settings sections
(``core/config_schema.SECTION_SCHEMAS``) and in ``tariffs:`` / ``forecasts:``
(against the plugin each entry names).  ``forecast_errors`` /
``learning_errors`` check a device's ``forecast:`` and ``learning:``.

The configuration UI builds its forms from the same specs
(``GET /api/config/schema``), so what the UI offers is what the loader accepts.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..core import regional
from ..core.appearance import lenient_section
from ..core.config_schema import (
    COLLECTIONS,
    LEARNING_KINDS,
    SECTION_SCHEMAS,
    THERMAL_LEARNING,
)
from ..core.device_model import DeviceSpec, ParamSpec, check_fields
from ..core.ev.calendar_source import rules_errors
from ..core.ev.public_holidays import lenient_household
from ..core.tariff_resolution import EXPORT, IMPORT, tariff_direction
from ..plugins import registry as plugin_registry
from ..plugins.learned import LEARNING_OPTIONS

#: Top-level sections the loader knows.
KNOWN_SECTIONS = ("devices", *SECTION_SCHEMAS, *COLLECTIONS)


def learning_options(kind: str) -> Mapping[str, ParamSpec]:
    """The options of ``learning:`` for a consumer or a thermal load."""
    return THERMAL_LEARNING if kind == "thermal_load" else LEARNING_OPTIONS


def _plugin_info(kind: str, type_name: Any) -> Any:
    if not isinstance(type_name, str):
        return None
    return (plugin_registry.tariff_info(type_name) if kind == "tariff"
            else plugin_registry.forecast_info(type_name))


def _plugin_types(kind: str, scope: str = "") -> list[str]:
    infos = plugin_registry.tariff_infos() if kind == "tariff" else plugin_registry.forecast_infos()
    return [i.type_name for i in infos if not scope or scope in i.scopes]


def plugin_entry_errors(
    where: str,
    cfg: Any,
    kind: str,
    *,
    scope: str = "",
    common: Mapping[str, ParamSpec] | None = None,
    currency: str | None = None,
) -> list[str]:
    """Problems of one tariff or forecast configuration.  *currency*: the
    installation's (None: the current one, ``core/regional``)."""
    if not isinstance(cfg, Mapping):
        return [f"{where}: must be a mapping with a 'type'"]
    type_name = cfg.get("type")
    info = _plugin_info(kind, type_name)
    if info is None or (scope and scope not in info.scopes):
        known = ", ".join(_plugin_types(kind, scope))
        return [f"{where}: unknown {kind} type {type_name!r} (one of {known})"]
    if info.settings is None:
        return []
    specs = {**info.settings, **(common or {})}
    values = {k: v for k, v in cfg.items() if k != "type"}
    errors = [f"{where}: {p}" for p in check_fields(values, specs, what="setting")]
    if kind == "tariff":
        errors.extend(f"{where}: {p}" for p in _direction_errors(info, values, specs))
    if not errors and info.validator is not None:
        errors.extend(f"{where}: {p}" for p in info.validator(values))
    if info.currency_problem is not None:
        why = info.currency_problem(currency or regional.current().currency)
        if why:
            errors.append(f"{where}: {why}")
    # Nested plugin configurations (a learned forecast's fallback).
    for name, spec in specs.items():
        if spec.plugin and isinstance(values.get(name), Mapping):
            errors.extend(plugin_entry_errors(f"{where}: {name}", values[name], spec.plugin,
                                              scope="device" if spec.plugin == "forecast" else "",
                                              currency=currency))
    return errors


_KIND = {IMPORT: "purchase", EXPORT: "feed-in"}


def _direction_errors(info: Any, values: Mapping[str, Any], specs: Mapping[str, ParamSpec]) -> list[str]:
    """A tariff's direction must be one its type offers, and its settings
    must be for that direction."""
    direction = tariff_direction(values)
    if direction not in info.directions:
        offered = " or ".join(f"a {_KIND[d]} tariff" for d in info.directions)
        return [(f"type {info.type_name!r} cannot be a {_KIND[direction]} tariff "
                 f"(only {offered})")]
    return [
        f"{name} is only for {_KIND[EXPORT if direction == IMPORT else IMPORT]} tariffs"
        for name, value in values.items()
        if value is not None and (spec := specs.get(name)) is not None
        and spec.when and "direction" in spec.when and not spec.applies(values, specs)
    ]


def forecast_errors(spec: DeviceSpec) -> list[str]:
    """Problems of a device's ``forecast:``."""
    if spec.forecast is None:
        return []
    return plugin_entry_errors(f"device {spec.id!r}: forecast", spec.forecast, "forecast",
                               scope="device")


def learning_errors(spec: DeviceSpec) -> list[str]:
    """Problems of a device's ``learning:`` options."""
    if not isinstance(spec.learning, Mapping):
        return []
    kind = LEARNING_KINDS.get(spec.category)
    if kind is None:
        return [(f"device {spec.id!r}: 'learning:' options are only for consumers and thermal "
                 "loads (use true or false)")]
    return [f"device {spec.id!r}: learning: {p}"
            for p in check_fields(spec.learning, learning_options(kind), what="option")]


def validate_sections(raw: Mapping[str, Any]) -> list[str]:
    """Every problem in the sections other than ``devices:``."""
    errors: list[str] = []
    for name in raw:
        # Removed sections (topology, assets) get their own migration hints.
        if name not in KNOWN_SECTIONS and name not in ("topology", "assets"):
            errors.append(f"unknown section {name!r} (known: {', '.join(KNOWN_SECTIONS)})")

    for name, schema in SECTION_SCHEMAS.items():
        section = raw.get(name)
        if section is None:
            continue
        if not isinstance(section, Mapping):
            errors.append(f"{name}: must be a mapping")
            continue
        # backends.iobroker is ignored with a warning by the loader.
        values = {k: v for k, v in section.items() if not (name == "backends" and k == "iobroker")}
        if name == "appearance":
            # An unknown colour falls back to its default here; only saving
            # and validating report it (core/appearance.colour_errors).
            values = lenient_section(values)
        if name == "household":
            # The same for an unknown public holiday country or region
            # (core/ev/public_holidays.config_errors).
            values = lenient_household(values)
        errors.extend(f"{name}: {p}" for p in check_fields(values, schema.fields, what="setting"))
        learning = values.get("learning") if name == "energy_dashboard" else None
        if isinstance(learning, Mapping):
            errors.extend(f"{name}: learning: {p}" for p in
                          check_fields(learning, LEARNING_OPTIONS, what="option"))

    # The currency this file runs with: its own regional settings, else what
    # Home Assistant reported (a price source in another one is a problem).
    currency = regional.resolve(raw.get("regional"), regional.current().homeassistant).currency
    for name, collection in COLLECTIONS.items():
        entries = _entries(raw.get(name))
        if entries is None:
            errors.append(f"{name}: must be a mapping of id → settings")
            continue
        for entry_id, cfg in entries.items():
            errors.extend(plugin_entry_errors(
                f"{name}: {entry_id}", cfg, collection.plugin_kind,
                scope=collection.scope, common=collection.common, currency=currency,
            ))
    if isinstance(raw.get("calendars"), Mapping):
        household = raw.get("household") if isinstance(raw.get("household"), Mapping) else {}
        people = [str(p.get("id")) for p in household.get("people") or []
                  if isinstance(p, Mapping) and p.get("id")]
        errors.extend(rules_errors(raw["calendars"], people))
    tariffs = _entries(raw.get("tariffs")) or {}
    errors.extend(_base_tariff_errors(tariffs))
    dashboard_tariff = (raw.get("energy_dashboard") or {}).get("tariff") \
        if isinstance(raw.get("energy_dashboard"), Mapping) else None
    if dashboard_tariff:
        errors.extend(f"energy_dashboard: {p}" for p in
                      tariff_ref_errors("tariff", dashboard_tariff, IMPORT, tariffs))
    return errors


def tariff_ref_errors(key: str, tariff_id: Any, direction: str,
                      tariffs: Mapping[str, Any]) -> list[str]:
    """Problems of a reference *key*: *tariff_id* to a tariff of *direction*."""
    if tariff_id not in tariffs:
        known = ", ".join(t for t, c in tariffs.items() if tariff_direction(c) == direction)
        return [(f"{key} {tariff_id!r} is not a configured {_KIND[direction]} tariff "
                 f"(one of {known or 'none'})")]
    if tariff_direction(tariffs[tariff_id]) != direction:
        return [(f"{key} {tariff_id!r} is a {_KIND[tariff_direction(tariffs[tariff_id])]} "
                 f"tariff, expected a {_KIND[direction]} tariff")]
    return []


def _base_tariff_errors(tariffs: Mapping[str, Any]) -> list[str]:
    """A tariff's ``base`` must name another tariff of the same direction,
    without a cycle."""
    bases = {t: cfg.get("base") for t, cfg in tariffs.items()
             if isinstance(cfg, Mapping) and cfg.get("base")}
    errors: list[str] = []
    for tariff_id, base in bases.items():
        if base not in tariffs:
            errors.append(f"tariffs: {tariff_id}: base tariff {base!r} is not a configured tariff")
            continue
        own, other = tariff_direction(tariffs[tariff_id]), tariff_direction(tariffs[base])
        if own != other:
            errors.append(f"tariffs: {tariff_id}: base tariff {base!r} is a {_KIND[other]} "
                          f"tariff; a {_KIND[own]} tariff can only be added to a {_KIND[own]} "
                          "tariff")
            continue
        seen = [tariff_id]
        cur = base
        while cur in bases and cur not in seen:
            seen.append(cur)
            cur = bases[cur]
        if cur == tariff_id:
            errors.append(f"tariffs: {tariff_id}: base tariffs form a cycle "
                          f"({' → '.join([*seen, tariff_id])})")
    return errors


def tariff_build_order(tariffs: Mapping[str, Any]) -> list[str]:
    """Tariff ids with every ``base`` tariff before the tariffs built on it
    (otherwise config order; ids in a cycle come last and fail to build)."""
    order: list[str] = []
    visiting: set[str] = set()

    def visit(tariff_id: str) -> None:
        if tariff_id in order or tariff_id in visiting:
            return
        visiting.add(tariff_id)
        cfg = tariffs.get(tariff_id)
        base = cfg.get("base") if isinstance(cfg, Mapping) else None
        if isinstance(base, str) and base in tariffs:
            visit(base)
        visiting.discard(tariff_id)
        order.append(tariff_id)

    for tariff_id in tariffs:
        visit(tariff_id)
    return order


def _entries(section: Any) -> dict[str, Any] | None:
    """A collection section as ``{id: cfg}`` (list form with ``id`` keys accepted)."""
    if section is None:
        return {}
    if isinstance(section, Mapping):
        return dict(section)
    if isinstance(section, list):
        return {
            str(e["id"]): {k: v for k, v in e.items() if k != "id"}
            for e in section if isinstance(e, Mapping) and e.get("id")
        }
    return None
