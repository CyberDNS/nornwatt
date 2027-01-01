"""Device ids that changed: what Nornwatt remembers about its devices, to see
when an id disappeared and a new one appeared, and to ask whether it is the
same device.

Everything Nornwatt stores about a device is keyed by its id.  An id that
changes outside the UI (an edit of config.yaml) cuts the device off from its
data; ``observe`` notices it by comparing the devices with the list it kept
(``IdState.known``), and ``questions`` says which new device may be which
vanished one.  Nothing here moves data: that happens only when the user says
so (``storage/sqlite/device_ids``, ``server/app/device_ids``).

The identity a device was first published with in Home Assistant is kept too
(``identities``), so that its entities stay the same after its id changed.

Pure functions; the state is kept as JSON in the database (``site_values``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .device_model import DeviceSpec

#: ``site_values`` key of the kept state (``IdState.to_dict``).
STATE_KEY = "device_ids"

#: What a device id looks like (as ``config/document._ID_RE``).
ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_ENTITY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
#: Plugin settings that tell where a device is reached.
_PLACE_KEYS = ("host", "ip", "address", "url", "serial", "port_name", "device_sn", "sn")


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def record_of(spec: DeviceSpec) -> dict[str, Any]:
    """What is remembered of a device to recognise it under another id:
    category, type, name, where it is reached (host, Home Assistant
    entities) and, for a consumer of the Energy dashboard, its energy sensor
    (which stays the same when the consumer is renamed there)."""
    links: set[str] = set()
    for key, value in spec.settings.items():
        if any(part in key for part in _PLACE_KEYS):
            links.update(f"{key}={s}" for s in _strings(value) if s)
    for binding in spec.capabilities.values():
        links.update(s for s in _strings(binding) if _ENTITY_RE.match(s))
    for part in (spec.history, spec.forecast if isinstance(spec.forecast, dict) else None):
        links.update(s for s in _strings(part or {}) if _ENTITY_RE.match(s))
    return {
        "category": spec.category.value,
        "type": spec.type,
        "label": spec.display_name,
        "links": sorted(links),
        "energy": spec.energy_dashboard,
    }


@dataclass
class IdState:
    """What Nornwatt remembers between starts."""

    known: dict[str, dict[str, Any]] = field(default_factory=dict)
    """The devices of the configuration seen last: id → ``record_of``."""
    vanished: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Devices that disappeared while data is stored for them, until the
    data is moved or the id comes back."""
    new: list[str] = field(default_factory=list)
    """Devices that appeared while a device of their category had vanished,
    not answered yet."""
    declined: list[tuple[str, str]] = field(default_factory=list)
    """``(old, new)``: the user said the new device is not the old one."""
    identities: dict[str, str] = field(default_factory=dict)
    """Device id → the id it was first published with in Home Assistant
    (only where the two differ)."""
    retired: list[str] = field(default_factory=list)
    """Published ids whose Home Assistant entities are to be removed: those a
    device had under its new id before its data was moved to it."""

    @classmethod
    def from_dict(cls, raw: Any) -> IdState | None:
        if not isinstance(raw, Mapping):
            return None
        return cls(
            known={str(k): dict(v) for k, v in (raw.get("known") or {}).items() if isinstance(v, Mapping)},
            vanished={str(k): dict(v) for k, v in (raw.get("vanished") or {}).items()
                      if isinstance(v, Mapping)},
            new=[str(v) for v in raw.get("new") or []],
            declined=[(str(p[0]), str(p[1])) for p in raw.get("declined") or []
                      if isinstance(p, (list, tuple)) and len(p) == 2],
            identities={str(k): str(v) for k, v in (raw.get("identities") or {}).items()},
            retired=[str(v) for v in raw.get("retired") or []],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "known": self.known, "vanished": self.vanished, "new": self.new,
            "declined": [list(p) for p in self.declined],
            "identities": self.identities, "retired": self.retired,
        }

    def identity(self, device_id: str) -> str:
        """The id *device_id* is published with in Home Assistant."""
        return self.identities.get(device_id, device_id)


def observe(
    state: IdState | None, current: Mapping[str, dict[str, Any]], has_data: Callable[[str], bool],
) -> IdState:
    """The state after a look at the devices *current* (id → ``record_of``).

    The first look only remembers them.  A device that is gone and has data
    stored is kept as vanished; one that appeared while a device of its
    category had vanished waits for an answer (``questions``).  *has_data*
    tells whether anything is stored under an id."""
    if state is None:
        return IdState(known=dict(current))
    known, vanished = dict(state.known), dict(state.vanished)
    for gone in set(known) - set(current):
        if has_data(gone):
            vanished[gone] = known[gone]
    vanished = {k: v for k, v in vanished.items() if k not in current and has_data(k)}
    new = [n for n in state.new if n in current]
    new += sorted(n for n in set(current) - set(known) if n not in new)
    declined = [p for p in state.declined if p[0] in vanished and p[1] in current]
    out = IdState(known=dict(current), vanished=vanished, new=new, declined=declined,
                  identities=dict(state.identities), retired=list(state.retired))
    out.new = [n for n in new if candidates(out, n)]
    return out


def _clear(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    """Whether *old* and *new* are clearly the same device: the same energy
    sensor of the Energy dashboard, or the same type reached the same way."""
    if old.get("energy") and old.get("energy") == new.get("energy"):
        return True
    return old.get("type") == new.get("type") and bool(set(old.get("links") or ()) & set(new.get("links") or ()))


def candidates(state: IdState, new_id: str) -> list[dict[str, Any]]:
    """The vanished devices *new_id* may be, of its category: each with its
    ``id``, ``label``, ``type`` and whether it is a ``clear`` match; clear
    matches first."""
    rec = state.known.get(new_id)
    if rec is None:
        return []
    out = [
        {"id": old, "label": v.get("label") or old, "type": v.get("type"), "clear": _clear(v, rec)}
        for old, v in sorted(state.vanished.items())
        if v.get("category") == rec.get("category") and (old, new_id) not in state.declined
    ]
    return sorted(out, key=lambda c: not c["clear"])


def questions(state: IdState) -> list[dict[str, Any]]:
    """What to ask: per new device its candidates and the one suggested (the
    only clear match, else none)."""
    out = []
    for new_id in state.new:
        found = candidates(state, new_id)
        if not found:
            continue
        clear = [c for c in found if c["clear"]]
        rec = state.known.get(new_id) or {}
        out.append({
            "device_id": new_id, "label": rec.get("label") or new_id,
            "category": rec.get("category"), "candidates": found,
            "suggested": clear[0]["id"] if len(clear) == 1 else None,
        })
    return out


def after_move(state: IdState, old: str, new: str) -> IdState:
    """The state once the data of *old* is under *new*: *new* keeps the
    identity *old* was published with, and what Home Assistant has of *new*
    itself is removed."""
    identities = dict(state.identities)
    published = identities.pop(old, old)
    own = identities.pop(new, new)
    if published != new:
        identities[new] = published
    retired = [r for r in state.retired if r != published]
    if own != published and own not in retired:
        retired.append(own)
    known = dict(state.known)
    if old in known:
        rec = known.pop(old)
        known.setdefault(new, rec)
    return IdState(
        known=known,
        vanished={k: v for k, v in state.vanished.items() if k != old},
        new=[n for n in state.new if n != new],
        declined=[p for p in state.declined if old not in p and new not in p],
        identities=identities, retired=retired,
    )


def after_decline(state: IdState, new: str) -> IdState:
    """The state once the user said *new* is a new device: it is not asked
    about again, and the data of the vanished devices stays where it is."""
    pairs = [(c["id"], new) for c in candidates(state, new)]
    return IdState(
        known=dict(state.known), vanished=dict(state.vanished),
        new=[n for n in state.new if n != new],
        declined=[*state.declined, *(p for p in pairs if p not in state.declined)],
        identities=dict(state.identities), retired=list(state.retired),
    )


def kept_identities(state: IdState) -> set[str]:
    """Published ids whose entities stay in Home Assistant although no device
    has them now: those of vanished devices, whose data may still move."""
    return {state.identity(v) for v in state.vanished}
