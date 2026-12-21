"""Config entries as the UI exchanges them: secrets masked, empty values pruned, keys in file order."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..core.device_model import MODEL_KEYS, ConnectionType, ParamSpec
from .errors import ConfigStoreError

SECRET = "!secret"
HIDDEN = "!hidden"

#: Key order of a newly written entry (plugin settings follow the tariffs).
_HEAD_KEYS = ("id", "category", "label", "color", "type", "default", "import_tariff", "export_tariff")
_TAIL_KEYS = ("capabilities", "params", *(c.value for c in ConnectionType),
              "forecast", "learning", "history", "ha_discovery", "energy_dashboard", "control")


def _ordered(entry: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: entry[k] for k in _HEAD_KEYS if k in entry}
    out.update({k: v for k, v in entry.items() if k not in _HEAD_KEYS and k not in _TAIL_KEYS})
    out.update({k: entry[k] for k in _TAIL_KEYS if k in entry})
    return out


# ---------------------------------------------------------------------------
# Structured form  <->  raw entry
# ---------------------------------------------------------------------------


def mask_secrets(values: Any, specs: Mapping[str, ParamSpec] | None) -> Any:
    """*values* (a mapping checked by *specs*) with every plain value of a
    ``secret`` setting replaced by ``{"!hidden": true}``, at any depth."""
    if not isinstance(values, Mapping) or not specs:
        return values
    out = dict(values)
    for name, value in values.items():
        spec = specs.get(name)
        if spec is None or value is None:
            continue
        if spec.secret:
            if not _is_secret_ref(value):
                out[name] = {HIDDEN: True}
        elif spec.fields is not None:
            out[name] = mask_secrets(value, spec.fields)
    return out


def unmask_secrets(values: Any, existing: Any, where: str = "") -> Any:
    """*values* with every ``{"!hidden": true}`` replaced by the value at the
    same place in *existing* (what is in the file)."""
    if isinstance(values, Mapping):
        if set(values) == {HIDDEN}:
            if existing is None:
                raise ConfigStoreError(f"{where or 'value'}: no stored value to keep")
            return existing
        old = existing if isinstance(existing, Mapping) else {}
        return {k: unmask_secrets(v, old.get(k), f"{where}.{k}" if where else str(k))
                for k, v in values.items()}
    if isinstance(values, list):
        old_list = existing if isinstance(existing, list) else []
        return [unmask_secrets(v, old_list[i] if i < len(old_list) else None, where)
                for i, v in enumerate(values)]
    return values


def prune_empty(value: Any) -> Any:
    """*value* without keys whose value is empty (None, "", {}, [])."""
    if isinstance(value, Mapping):
        if set(value) in ({SECRET}, {HIDDEN}):
            return dict(value)
        out = {k: prune_empty(v) for k, v in value.items()}
        return {k: v for k, v in out.items() if v is not None and v != "" and v != {} and v != []}
    if isinstance(value, list):
        return [prune_empty(v) for v in value]
    return value


def entry_to_form(
    device_id: str,
    entry: Mapping[str, Any],
    setting_specs: Mapping[str, ParamSpec] | None = None,
) -> dict[str, Any]:
    """The structured form of a raw device entry (see module docstring)."""
    entry = dict(entry)
    if isinstance(entry.get("source"), Mapping):  # legacy nested plugin settings
        entry.update(entry.pop("source"))
    settings = mask_secrets({k: v for k, v in entry.items() if k not in MODEL_KEYS},
                            setting_specs)
    form: dict[str, Any] = {
        "id": device_id,
        "category": entry.get("category"),
        "type": entry.get("type"),
        "label": entry.get("label"),
        "color": entry.get("color"),
        "import_tariff": entry.get("import_tariff"),
        "export_tariff": entry.get("export_tariff"),
        "default": entry.get("default") is True,
        "settings": settings,
        "capabilities": entry.get("capabilities") or {},
        "params": entry.get("params") or {},
    }
    for conn in ConnectionType:
        form[conn.value] = entry.get(conn.value)
    form["forecast"] = entry.get("forecast")
    form["learning"] = entry.get("learning", True)
    form["history"] = entry.get("history")
    form["ha_discovery"] = entry.get("ha_discovery", True) is not False
    if entry.get("energy_dashboard"):
        form["energy_dashboard"] = entry["energy_dashboard"]
    form["control"] = entry.get("control")
    return form


def form_to_entry(form: Mapping[str, Any], existing: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The raw entry (without ``id``) for a structured *form*.

    Empty values are left out.  ``{"!hidden": true}`` settings take their
    value from *existing* (the entry as it is in the file).
    """
    existing = dict(existing or {})
    if isinstance(existing.get("source"), Mapping):
        existing.update(existing.pop("source"))
    entry: dict[str, Any] = {}

    def put(key: str, value: Any) -> None:
        if value is None or value == "" or value == {} or value == []:
            return
        entry[key] = value

    put("category", form.get("category"))
    put("label", form.get("label"))
    put("color", form.get("color"))
    put("type", form.get("type"))
    if form.get("default") is True:
        entry["default"] = True
    put("import_tariff", form.get("import_tariff"))
    put("export_tariff", form.get("export_tariff"))
    settings = form.get("settings") or {}
    if not isinstance(settings, Mapping):
        raise ConfigStoreError("'settings' must be a mapping")
    for name, value in settings.items():
        if name in MODEL_KEYS or name == "source":
            raise ConfigStoreError(f"{name!r} is not a plugin setting")
        put(name, prune_empty(unmask_secrets(value, existing.get(name), f"setting {name!r}")))
    put("capabilities", prune_empty(form.get("capabilities") or {}))
    put("params", prune_empty(form.get("params") or {}))
    for conn in ConnectionType:
        put(conn.value, form.get(conn.value))
    put("forecast", prune_empty(form.get("forecast")))
    learning = form.get("learning", True)
    if learning is False:
        entry["learning"] = False
    elif isinstance(learning, Mapping) and (options := prune_empty(learning)):
        entry["learning"] = options
    put("history", prune_empty(form.get("history")))
    if form.get("ha_discovery") is False:
        entry["ha_discovery"] = False
    put("energy_dashboard", form.get("energy_dashboard"))
    put("control", form.get("control"))
    return entry


def _is_secret_ref(value: Any) -> bool:
    return isinstance(value, Mapping) and set(value) == {SECRET}
