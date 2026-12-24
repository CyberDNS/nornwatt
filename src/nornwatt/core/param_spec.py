"""``ParamSpec``: the description of one setting, from which the loader validates and the UI builds its forms."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any


class DeviceConfigError(ValueError):
    """The ``devices:`` section is invalid.  ``errors`` lists every problem."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__(
            "Invalid configuration:\n" + "\n".join(f"  - {e}" for e in self.errors)
        )


# ---------------------------------------------------------------------------
# Category schemas
# ---------------------------------------------------------------------------


_NOT_NAMED = object()


@dataclass(frozen=True)
class ParamSpec:
    """One model parameter of a category."""

    kind: type
    """``float``, ``int``, ``bool``, ``str``, ``list``, ``dict`` or ``object``
    (any scalar or list)."""
    required: bool = False
    ui_required: bool = False
    """Required in the config UI (a new entry must have it), but not when the
    config is loaded: an older config without it keeps working."""
    choices: tuple[str, ...] = ()
    choice_labels: Mapping[str, str] | None = None
    """Readable name per choice for the config UI (default: the value)."""
    open_choices: bool = False
    """The choices are only what the config UI offers by name: any value the
    ``validator`` accepts is valid too (e.g. any ISO 4217 currency code)."""
    minimum: float | None = None
    exclusive_minimum: bool = False
    maximum: float | None = None
    description: str = ""
    validator: Callable[[Any], str | None] | None = None
    """Extra check of the value's content; returns an error text or None."""
    default: Any = None
    """Value used when the key is left out (shown as a hint in the config UI)."""
    secret: bool = False
    """A password or token: belongs in secrets.yaml (``!secret name``) and is
    never sent to the config UI."""
    ref: tuple[str, ...] = ()
    """The value is a device id; the categories it may name (``"*"`` = any).
    The config UI offers those devices in a dropdown."""
    entity: bool = False
    """The value is a Home Assistant entity id."""
    options_from: tuple[str, str] | None = None
    """``(entity key, attribute)``: the config UI offers the values listed in
    that attribute (``options``, ``hvac_modes``, …) of the entity chosen in
    the nearest field named *entity key* (this form or an enclosing one)."""
    attribute_of: str | None = None
    """The value is an attribute name of the entity chosen in the field
    *attribute_of*: the config UI offers that entity's attributes."""
    units: tuple[str, ...] = ()
    """``entity``: the units of measurement a fitting entity has (``W``,
    ``kW``, …).  Only narrows what the config UI suggests; not checked."""
    unit_free_domains: tuple[str, ...] = ()
    """``entity`` with ``units``: domains suggested whatever their unit (e.g.
    a climate entity whose temperature is an attribute)."""
    unit: str = ""
    """A number's unit in config.yaml (``°C``, ``°C/h``, ``km``, ``kWh/100 km``).
    The config UI shows and takes the value in the installation's units
    (miles, °F) and writes it in this one.  Keys ending in ``_c`` and ``_km``
    have it without being told."""
    unit_key: str = ""
    """The sibling setting that holds the unit instead of ``°C`` (a thermal
    device's ``unit``): with another unit set there, nothing is converted."""
    domains: tuple[str, ...] = ()
    """``entity``: the entity domains it may be (``sensor``, ``switch``, …;
    empty = any, and the value is not checked).  Set: the value must be an
    entity id of one of them, and the config UI only suggests these."""
    tariff: bool | str = False
    """The value is a tariff id: ``True``, or the direction of the tariffs it
    may name (``"import"`` / ``"export"``)."""
    items: ParamSpec | None = None
    """``list``: the spec of each item."""
    fields: Mapping[str, ParamSpec] | None = None
    """``dict`` with fixed keys: the spec of each key (other keys are errors)."""
    values: ParamSpec | None = None
    """``dict`` with free keys: the spec of each value."""
    keys: ParamSpec | None = None
    """``dict`` with free keys: the spec of each key (e.g. its choices)."""
    plugin: str = ""
    """``dict`` that configures a plugin, selected by its ``type`` key:
    ``"forecast"``.  Checked against that plugin's settings."""
    restart: bool = False
    """A change only takes effect after a restart (not by a config reload)."""
    label: str = ""
    """Short title for the config UI (default: the key)."""
    widget: str = ""
    """Name of a dedicated editor in the config UI: ``load_profile``,
    ``weekdays``, ``time`` / ``time_end`` (quarter hours; ``time_end`` also
    offers 24:00), ``month_day`` (``MM-DD``), ``checkbox`` (a yes/no that is
    off when unset), ``exclusive`` (a yes/no that only one item of the list
    may have: picked in one dropdown for the whole list) …"""
    item_label: str = ""
    """``list`` / ``dict`` with free keys: what one item is called in the
    config UI ("period" → "+ Add period", "Remove period")."""
    summary: str = ""
    """``dict`` item of a list: the title of its card in the config UI, with
    ``{field}`` placeholders (e.g. ``"{name} · {price_per_kwh} {currency}/kWh"``;
    ``{currency}`` is the installation's currency, never a field)."""
    choices_from: tuple[str, str] | None = None
    """``(list key, field)``: the config UI offers the *field* values of the
    items of the nearest list named *list key* (e.g. the names of the
    periods).  Only a suggestion; not checked here."""
    initial: Any = None
    """Value a new entry starts with in the config UI (an example to adapt,
    unlike ``default``, which applies when the key is left out)."""
    when: Mapping[str, Any] | None = None
    """The setting only applies while sibling settings have these values:
    ``{key: value}`` or ``{key: (value, …)}``; ``"*"`` = any value, ``None`` =
    not set.  An unset sibling counts with its default.  ``required`` only
    holds while the condition does, and the config UI hides the field
    otherwise."""
    advanced: bool = False
    """Rarely needed: the config UI keeps it under "Expert settings"."""
    group: str = ""
    """The card of the device page the setting is on: ``""`` the device itself
    (a plugin's setting: the connection; ``device`` puts it with the device),
    ``connection``, ``sensors``, ``control``, ``costs``, ``trips`` or ``learning``."""
    legacy: bool = False
    """Still accepted, but only offered by the config UI where it is in use."""
    hidden: bool = False
    """Still accepted and kept in the file, but never offered by the config UI
    nor documented: a setting of before that only a migration reads."""
    selector: bool = False
    """A choice between alternative sets of keys that only the config UI
    shows (e.g. one signed entity or separate import and export entities):
    never written to the file.  The other keys depend on it through ``when``;
    its value is derived from which of them are set (``selected``)."""

    def selected(self, key: str, values: Mapping[str, Any],
                 specs: Mapping[str, ParamSpec]) -> Any:
        """A selector's value for *values*: the first choice whose fields (the
        specs whose ``when`` names *key* with that choice) hold a value, else
        the default.  Mirrored in the config UI (``SchemaForm.selected``)."""
        for choice in self.choices:
            for name, spec in specs.items():
                wanted = (spec.when or {}).get(key, _NOT_NAMED)
                named = wanted == choice or (isinstance(wanted, tuple) and choice in wanted)
                if named and values.get(name) not in (None, "", [], {}):
                    return choice
        return self.default

    def _check_nested(self, value: Any) -> str | None:
        """Check list items and dict keys / values against their specs."""
        if self.items is not None and isinstance(value, list):
            for i, item in enumerate(value):
                if (problem := self.items.check(item)) is not None:
                    return f"[{i + 1}] {problem}"
        if (self.fields is not None and isinstance(value, Mapping)
                and (problems := check_fields(value, self.fields))):
            return "; ".join(problems)
        if self.keys is not None and isinstance(value, Mapping):
            for key in value:
                if (problem := self.keys.check(key)) is not None:
                    return f"key {key!r} {problem}"
        if self.values is not None and isinstance(value, Mapping):
            for key, item in value.items():
                if (problem := self.values.check(item)) is not None:
                    return f"{key}: {problem}"
        return None

    def _check_entity(self, value: str) -> str | None:
        domain, dot, object_id = value.partition(".")
        if not dot or not domain or not object_id:
            return f"must be an entity id like sensor.name, got {value!r}"
        if domain not in self.domains:
            return f"must be a {' / '.join(self.domains)} entity, got {value!r}"
        return None

    def applies(self, values: Mapping[str, Any], specs: Mapping[str, ParamSpec]) -> bool:
        """Whether the ``when`` condition holds for the sibling *values*."""
        for key, wanted in (self.when or {}).items():
            value = values.get(key)
            if key in specs and specs[key].selector:
                value = specs[key].selected(key, values, specs)
            elif value in (None, "") and key in specs:
                value = specs[key].default
            if wanted is None:
                ok = value in (None, "", [], {})
            elif wanted == "*":
                ok = value not in (None, "", [], {})
            else:
                ok = value in wanted if isinstance(wanted, tuple) else value == wanted
            if not ok:
                return False
        return True

    def to_dict(self, key: str = "") -> dict[str, Any]:
        """JSON form for the config UI (``GET /api/config/schema``).  *key* is
        the setting's name; it gives the label when none is set."""
        out: dict[str, Any] = {
            "kind": self.kind.__name__, "required": self.required or self.ui_required,
        }
        if key:
            out["label"] = self.label or humanize(key)
        if self.choices:
            out["choices"] = list(self.choices)
        if self.choice_labels:
            out["choice_labels"] = dict(self.choice_labels)
        if self.open_choices:
            out["open_choices"] = True
        if self.minimum is not None:
            out["minimum"] = self.minimum
            out["exclusive_minimum"] = self.exclusive_minimum
        if self.maximum is not None:
            out["maximum"] = self.maximum
        if self.description:
            out["description"] = self.description
        if self.default is not None:
            out["default"] = self.default
        if self.secret:
            out["secret"] = True
        if self.ref:
            out["ref"] = list(self.ref)
        if self.entity:
            out["entity"] = True
        if self.domains:
            out["domains"] = list(self.domains)
        if self.units:
            out["units"] = list(self.units)
        if self.unit_free_domains:
            out["unit_free_domains"] = list(self.unit_free_domains)
        unit = self.unit or (_unit_of_key(key) if self.kind in (int, float) else "")
        if unit:
            out["unit"] = unit
        if self.unit_key:
            out["unit_key"] = self.unit_key
        if self.options_from:
            out["options_from"] = {"entity": self.options_from[0], "attribute": self.options_from[1]}
        if self.attribute_of:
            out["attribute_of"] = self.attribute_of
        if self.tariff:
            out["tariff"] = self.tariff
        if self.items is not None:
            out["items"] = self.items.to_dict()
        if self.fields is not None:
            out["fields"] = specs_to_dict(self.fields)
        if self.values is not None:
            out["values"] = self.values.to_dict()
        if self.keys is not None:
            out["keys"] = self.keys.to_dict()
        if self.plugin:
            out["plugin"] = self.plugin
        if self.restart:
            out["restart"] = True
        if self.label:
            out["label"] = self.label
        if self.widget:
            out["widget"] = self.widget
        if self.item_label:
            out["item_label"] = self.item_label
        if self.summary:
            out["summary"] = self.summary
        if self.choices_from:
            out["choices_from"] = {"list": self.choices_from[0], "field": self.choices_from[1]}
        if self.initial is not None:
            out["initial"] = self.initial
        if self.when:
            out["when"] = {k: list(v) if isinstance(v, tuple) else v for k, v in self.when.items()}
        if self.advanced:
            out["advanced"] = True
        if self.group:
            out["group"] = self.group
        if self.legacy:
            out["legacy"] = True
        if self.hidden:
            out["hidden"] = True
        if self.selector:
            out["selector"] = True
        if self.kind is object:
            out["kind"] = "any"
        return out

    def check(self, value: Any) -> str | None:
        """Return an error text for *value*, or None when it is valid."""
        if self.selector:
            return "is only a switch in the config UI: leave it out"
        if self.kind is object:
            ok = isinstance(value, (str, int, float, bool, list, Mapping))
        elif self.kind is float:
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
        elif self.kind is int:
            ok = isinstance(value, int) and not isinstance(value, bool)
        else:
            ok = isinstance(value, self.kind)
        if not ok:
            return f"must be a {self.kind.__name__}, got {value!r}"
        if (problem := self._check_nested(value)) is not None:
            return problem
        if self.choices and not self.open_choices and value not in self.choices:
            return f"must be one of {', '.join(self.choices)}, got {value!r}"
        if (self.entity and self.domains and isinstance(value, str)
                and (problem := self._check_entity(value))):
            return problem
        too_small = self.minimum is not None and isinstance(value, (int, float)) and (
            value < self.minimum or (self.exclusive_minimum and value == self.minimum)
        )
        if too_small:
            op = ">" if self.exclusive_minimum else ">="
            return f"must be {op} {self.minimum:g}, got {value!r}"
        if self.maximum is not None and isinstance(value, (int, float)) and value > self.maximum:
            return f"must be <= {self.maximum:g}, got {value!r}"
        if self.validator is not None:
            return self.validator(value)
        return None


#: ``{currency}`` in a label, description or summary is the installation's
#: currency (``regional.currency``); the web UI puts in its symbol or code, the
#: documentation export a generic word (``scripts/export_docs_schema.py``).
CURRENCY = "{currency}"

#: Key suffix → unit; the suffix is taken off the label.  Every config key that
#: ends in ``_per_kwh`` is a price (money per kWh): name an energy ratio otherwise.
_UNITS = (
    ("_per_kwh", f"{CURRENCY}/kWh"), ("_per_kw_month", f"{CURRENCY}/kW/month"),
    ("_per_h", "per h"), ("_kwh", "kWh"), ("_kwp", "kWp"),
    ("_kw", "kW"), ("_pct", "%"), ("_min", "min"), ("_minutes", "min"),
    ("_hours", "h"), ("_days", "days"), ("_w", "W"), ("_v", "V"), ("_a", "A"), ("_s", "s"),
    ("_h", "h"), ("_c", "°C"), ("_km", "km"),
)
_WORDS = {"soc": "SoC", "ha": "Home Assistant", "id": "ID", "ids": "IDs", "url": "URL",
          "api": "API", "pv": "PV", "ev": "EV", "mqtt": "MQTT", "kwp": "kWp"}


def _unit_of_key(key: str) -> str:
    """The unit the config UI converts for a key by its suffix (``_c``, ``_km``)."""
    if key.endswith("_c") and len(key) > 2:
        return "°C"
    if key.endswith("_km") and len(key) > 3:
        return "km"
    return ""


#: Key suffixes of an amount of money, kept in the label: ``purchase_price`` →
#: "Purchase price ({currency})".
_MONEY = ("_price", "_cost")


def humanize(key: str) -> str:
    """A readable label for a config key: ``max_charge_kw`` → "Max charge (kW)",
    ``markup_per_kwh`` → "Markup ({currency}/kWh)"."""
    unit = ""
    for suffix, text in _UNITS:
        if key.endswith(suffix) and len(key) > len(suffix):
            key, unit = key[: -len(suffix)], f" ({text})"
            break
    else:
        if key.endswith(_MONEY):
            unit = f" ({CURRENCY})"
    words = [_WORDS.get(w, w) for w in key.split("_") if w]
    if words and words[0].islower():
        words[0] = words[0].capitalize()
    return " ".join(words) + unit


def specs_to_dict(specs: Mapping[str, ParamSpec]) -> dict[str, Any]:
    """``{key: spec}`` in JSON form, each with its label."""
    return {name: spec.to_dict(name) for name, spec in specs.items()}


def file_keys(specs: Mapping[str, ParamSpec]) -> list[str]:
    """The keys of *specs* that can be in the file (not the UI-only selectors)."""
    return [name for name, spec in specs.items() if not spec.selector]


def check_fields(
    values: Mapping[str, Any], specs: Mapping[str, ParamSpec], *, what: str = "key"
) -> list[str]:
    """Problems of the mapping *values* against *specs*: unknown keys, wrong
    values and missing required keys.  An empty value counts as left out."""
    problems: list[str] = []
    for name, value in values.items():
        spec = specs.get(name)
        if spec is None:
            problems.append(f"unknown {what} {name!r} (allowed: {', '.join(file_keys(specs)) or 'none'})")
        elif value is None:
            continue
        elif (problem := spec.check(value)) is not None:
            problems.append(f"{name} {problem}")
    for name, spec in specs.items():
        if spec.required and values.get(name) in (None, "") and spec.applies(values, specs):
            problems.append(f"{what} {name!r} is required"
                            + (f" ({spec.description})" if spec.description else ""))
    return problems


def spec_value(specs: Mapping[str, ParamSpec], values: Mapping[str, Any] | None, key: str) -> Any:
    """The value of setting *key*: what *values* (a config entry) says, else
    the default its spec declares.

    The spec is the only place a setting's default is written: the loader
    validates against it, the UI shows it, and the code reads it from here."""
    value = (values or {}).get(key)
    if value is not None:
        return value
    return specs[key].default
