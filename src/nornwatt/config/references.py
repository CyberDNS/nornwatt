"""A device id changed in config.yaml, with every reference to it.

Where the file names a device is known from the schema: the connections of
a device (``metered_by``, ``controlled_by``, ``included_in``) and every
setting whose ``ParamSpec.ref`` says it holds a device id — in a category's
params, a plugin's settings and the settings sections (a person's cars,
calendar rules, devices without alerts, …).  Everything else stays as it
is, comments and order included.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .document import ConfigDocument
from .errors import ConfigStoreError

_CONNECTIONS = ("metered_by", "controlled_by", "included_in")


def _walk(value: Any, spec: Any, old: str, new: str) -> Any:
    """*value* of a setting with spec *spec*, with device id *old* renamed."""
    if spec is None:
        return value
    if spec.ref and isinstance(value, str):
        return new if value == old else value
    if isinstance(value, list) and spec.items is not None:
        return [_walk(v, spec.items, old, new) for v in value]
    if isinstance(value, Mapping):
        if spec.fields is not None:
            return {k: _walk(v, spec.fields.get(k), old, new) for k, v in value.items()}
        if spec.values is not None or spec.keys is not None:
            rename_keys = spec.keys is not None and bool(spec.keys.ref)
            return {(new if rename_keys and k == old else k): _walk(v, spec.values, old, new)
                    for k, v in value.items()}
    return value


def _walk_all(values: Mapping[str, Any], specs: Mapping[str, Any] | None, old: str, new: str) -> dict:
    specs = specs or {}
    return {k: _walk(v, specs.get(k), old, new) for k, v in values.items()}


def _device_entry(entry: dict[str, Any], old: str, new: str) -> dict[str, Any]:
    from ..core.device_model import CATEGORY_SCHEMAS, DeviceCategory  # noqa: PLC0415
    from ..plugins import registry as plugin_registry  # noqa: PLC0415

    out = dict(entry)
    for key in _CONNECTIONS:
        if out.get(key) == old:
            out[key] = new
    try:
        category = CATEGORY_SCHEMAS.get(DeviceCategory(out.get("category")))
    except ValueError:
        category = None
    if category is not None and isinstance(out.get("params"), Mapping):
        out["params"] = _walk_all(out["params"], category.params, old, new)
    info = plugin_registry.device_info(out["type"]) if isinstance(out.get("type"), str) else None
    if info is not None and info.settings:
        settings = {k: v for k, v in out.items() if k in info.settings}
        out.update(_walk_all(settings, info.settings, old, new))
    return out


def _renamed_id_line(doc: ConfigDocument, old: str, new: str) -> str:
    """The text with the device's own id changed (its ``id:`` line, or its
    key in the mapping form)."""
    coll = doc._collection("devices")  # noqa: SLF001
    span = coll.spans.get(old)
    if span is None:
        raise ConfigStoreError(f"devices: {old!r} is not in the config file")
    lines = list(doc._lines)  # noqa: SLF001
    q = re.escape(old)
    pattern = (re.compile(rf"^(\s*(?:-\s+)?id:\s*)(['\"]?){q}\2(\s*(?:#.*)?)$") if coll.is_list
               else re.compile(rf"^(\s*)(['\"]?){q}\2(:.*)$"))
    for n in range(span.start, span.end):
        body = lines[n].rstrip("\n")
        m = pattern.match(body)
        if m:
            end = "\n" if lines[n].endswith("\n") else ""
            lines[n] = f"{m.group(1)}{m.group(2)}{new}{m.group(2)}{m.group(3)}{end}"
            break
    else:
        raise ConfigStoreError(f"devices: the id line of {old!r} was not found")
    return "".join(lines)


def renamed_device(doc: ConfigDocument, old: str, new: str) -> str:
    """The text of *doc* with device *old* called *new*: its own id (when it
    is in the file: a consumer of the Energy dashboard is not) and every
    reference to it."""
    from ..core.config_schema import SECTION_SCHEMAS  # noqa: PLC0415

    text = doc.text
    if old in doc.device_ids():
        entry = doc.entry("devices", old)
        text = _renamed_id_line(doc, old, new)
        doc = ConfigDocument(text)
        if doc.entry("devices", new) != entry or old in doc.device_ids():
            raise ConfigStoreError(f"devices: {old!r} could not be renamed in the config file")
    for device_id in doc.device_ids():
        entry = doc.entry("devices", device_id) or {}
        changed = _device_entry(entry, old, new)
        if changed != entry:
            text = doc.with_entry("devices", device_id, changed)
            doc = ConfigDocument(text)
    for name, schema in SECTION_SCHEMAS.items():
        values = doc.section(name)
        if not values:
            continue
        changed = _walk_all(values, schema.fields, old, new)
        if changed != values:
            text = doc.with_section(name, changed)
            doc = ConfigDocument(text)
    return text
