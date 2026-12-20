"""Colours of the groups and devices in the web UI.

The colours come from one curated palette of named swatches, each with a
variant for the light and one for the dark theme (checked for contrast and
colour-vision deficiency in the palette's order, like the chart series).
config.yaml stores only a swatch's name: ``appearance:`` per group and
``color:`` per device.  The frontend (``lib/colors.ts``) resolves what is
drawn from them; this module is the one copy of the palette.

Loading is lenient: an unknown name (a file written by hand, or a swatch a
later version dropped) is ignored and that colour falls back to its default,
so a colour never stops planning or control.  Saving and validating are
strict (``colour_errors``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Swatch:
    name: str
    label: str
    light: str
    dark: str


#: The palette, in the order its neighbours were checked for colour-vision
#: deficiency (an automatic device colour is picked from it).
PALETTE: tuple[Swatch, ...] = (
    Swatch("blue", "Blue", "#2a78d6", "#3987e5"),
    Swatch("orange", "Orange", "#eb6834", "#d95926"),
    Swatch("green", "Green", "#1baf7a", "#199e70"),
    Swatch("violet", "Violet", "#6250d6", "#9085e9"),
    Swatch("amber", "Amber", "#b86e00", "#c98500"),
    Swatch("teal", "Teal", "#0b97b0", "#1fb0c8"),
    Swatch("red", "Red", "#e34948", "#e66767"),
    Swatch("magenta", "Magenta", "#b23fc3", "#c560d6"),
    Swatch("lime", "Lime", "#6f9a00", "#6f9e10"),
    Swatch("pink", "Pink", "#e87ba4", "#d55181"),
    Swatch("gold", "Gold", "#eda100", "#c09200"),
)

SWATCH_NAMES: tuple[str, ...] = tuple(s.name for s in PALETTE)


@dataclass(frozen=True)
class ColourGroup:
    key: str
    label: str
    default: str
    description: str


#: The groups with a colour of their own, in the order of the settings.
GROUPS: tuple[ColourGroup, ...] = (
    ColourGroup("solar", "Solar", "amber", "PV production, and PV systems without a colour of their own."),
    ColourGroup("battery", "Batteries", "blue", "Home batteries, together and each without a colour of its own."),
    ColourGroup("car", "Cars", "green", "Cars and chargers."),
    ColourGroup("heating", "Heating & cooling", "orange", "Heat pumps, boilers and air conditioning."),
    ColourGroup("appliance", "Appliances", "violet",
                "Washing machines, dishwashers and other appliances. By default the same colour as Home."),
    ColourGroup("home", "Home", "violet", "The house's consumption."),
    ColourGroup("grid_import", "Grid import", "red", "Energy bought from the grid, and meters."),
    ColourGroup("grid_export", "Grid export", "pink", "Energy sold to the grid."),
)

GROUP_KEYS: tuple[str, ...] = tuple(g.key for g in GROUPS)


#: The group whose colour a device of a purpose (``device_model.Purpose``) takes.
PURPOSE_GROUP: dict[str, str] = {
    "generation": "solar", "storage": "battery", "mobility": "car", "heating_cooling": "heating",
    "appliance": "appliance", "metering": "grid_import",
}


def is_swatch(value: Any) -> bool:
    return isinstance(value, str) and value in SWATCH_NAMES


def known_colour(value: Any) -> str | None:
    """*value* when it names a swatch, else None (its default applies)."""
    return value if is_swatch(value) else None


def _problem(where: str, value: Any) -> str:
    return (f"{where}: {value!r} is not a colour of the palette "
            f"(allowed: {', '.join(SWATCH_NAMES)})")


def colour_errors(raw: Mapping[str, Any] | None) -> list[str]:
    """Every unknown colour name in a parsed config file, in words.

    Only saving and validating report these; loading ignores them."""
    if not isinstance(raw, Mapping):
        return []
    errors: list[str] = []
    section = raw.get("appearance")
    if isinstance(section, Mapping):
        for key in GROUP_KEYS:
            value = section.get(key)
            if value is not None and not is_swatch(value):
                label = next(g.label for g in GROUPS if g.key == key)
                errors.append(_problem(f"appearance: {key} ({label})", value))
    devices = raw.get("devices")
    entries: list[tuple[str, Any]] = []
    if isinstance(devices, Mapping):
        entries = [(str(k), v) for k, v in devices.items()]
    elif isinstance(devices, list):
        entries = [(str(d.get("id")), d) for d in devices if isinstance(d, Mapping)]
    for device_id, entry in entries:
        if isinstance(entry, Mapping) and entry.get("color") is not None and not is_swatch(entry["color"]):
            errors.append(_problem(f"device {device_id!r}: color", entry["color"]))
    return errors


def lenient_section(section: Any) -> Any:
    """The ``appearance:`` section with unknown colour names left out, so
    validating its form (and loading) does not fail on them."""
    if not isinstance(section, Mapping):
        return section
    return {k: v for k, v in section.items() if not (k in GROUP_KEYS and v is not None and not is_swatch(v))}


def group_colours(section: Mapping[str, Any] | None) -> dict[str, str]:
    """The configured (known) colour of each group; groups left out use their default."""
    section = section or {}
    return {k: section[k] for k in GROUP_KEYS if is_swatch(section.get(k))}


def palette_payload() -> dict[str, Any]:
    """The palette and the groups for the UI (``GET /api/appearance``, the schema)."""
    return {
        "palette": [{"name": s.name, "label": s.label, "light": s.light, "dark": s.dark} for s in PALETTE],
        "groups": [{"key": g.key, "label": g.label, "default": g.default} for g in GROUPS],
    }


def appearance_state(groups: Mapping[str, str],
                     devices: list[tuple[str, str, str, str | None]]) -> dict[str, Any]:
    """What the UI resolves the colours from (with the palette of ``palette_payload``):
    the configured group colours and every device in config order as
    ``(id, purpose, category, colour)``, with its group."""
    return {
        "groups": dict(groups),
        "devices": [{"id": i, "group": PURPOSE_GROUP.get(purpose, "appliance"), "category": category,
                     "color": known_colour(colour)} for i, purpose, category, colour in devices],
    }
