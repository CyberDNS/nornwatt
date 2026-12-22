"""Migration of configurations from before purchase and feed-in tariffs were separate.

Before, every tariff had a purchase and a feed-in price; the purchase tariff
of a device was its own ``tariff:`` or the tariff marked ``default: true``,
and every kWh fed in was paid by the first tariff with a feed-in price.  Now a
tariff is either a purchase or a feed-in tariff (``direction``), and the
meters name both (``import_tariff`` / ``export_tariff``, see
``core/tariff_resolution``).

``migrate(raw)`` turns the first form into the second with the same prices
for every device and every kWh fed in.  It is pure and idempotent: a
configuration without anything of the old form is returned as it is.  It
works on plain data (``dict`` / ``list``), on the file as ``yaml`` reads it
and on the file as the config store reads it (``{"!secret": name}``): values
are copied as they are, never resolved.

Steps:

1. *D*, the old default tariff (``default: true``, else the first tariff that
   is not feed-in only, else the first), becomes the grid connection meter's
   ``import_tariff``; the grid meter's old ``tariff:`` (usually the feed-in
   tariff, which did not bill anything there) is dropped.  A sub-meter's
   ``tariff:`` becomes its ``import_tariff``.  The first sub-meter on *D*
   becomes the default meter (else the grid meter).
2. A ``differential`` consumer on a tariff of its own (a heat pump: grid
   meter minus household meter) gets a difference meter ``<id>_meter`` with
   that tariff and sits behind it.  It keeps its id, so its history,
   learning and forecasts stay.
3. Every other device whose old tariff (its ``tariff:``, else *D*) is not
   what the meters now give it keeps it as an ``import_tariff`` override.
4. The tariff that paid the feed-in (the first in the file with a feed-in
   price) is turned into a feed-in tariff — in place when nothing
   else uses it, else as a new ``<id>_feed_in`` — and becomes the grid
   meter's ``export_tariff``.
5. The feed-in settings are removed from the purchase tariffs, and
   ``flat_rate``'s ``import_price_eur_per_kwh`` is now ``price_per_kwh``.

``migrate_money_keys`` then names the amounts of money without a currency
(``markup_eur_per_kwh`` → ``markup_per_kwh``, ``MONEY_KEYS``): the
installation has a currency of its own (``regional.currency``) and the values
are in it.  Nothing is converted, only the keys are renamed.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

#: Keys of the old form, per tariff type: feed-in settings.
_EXPORT_KEYS = {
    "flat_rate": ("export_price_eur_per_kwh",),
    "time_of_use": ("export_price_eur_per_kwh",),
    "entsoe": ("export",),
}
_EPS = 0.001


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _flat(entry: Mapping[str, Any]) -> dict[str, Any]:
    """A device entry with a legacy ``source:`` merged in (for reading)."""
    out = dict(entry)
    if isinstance(out.get("source"), Mapping):
        out.update(out.pop("source"))
    return out


def _is_legacy(tariffs: Mapping[str, Any], devices: list[tuple[str, dict[str, Any]]]) -> bool:
    for cfg in tariffs.values():
        if not isinstance(cfg, Mapping) or cfg.get("direction") == "export":
            continue
        if "default" in cfg or any(k in cfg for k in _EXPORT_KEYS.get(cfg.get("type"), ())):
            return True
        if cfg.get("type") == "flat_rate" and "import_price_eur_per_kwh" in cfg:
            return True
    return any("tariff" in entry for _, entry in devices)


class _Tariffs:
    """Static view of the old tariffs' feed-in prices."""

    def __init__(self, tariffs: Mapping[str, Any]) -> None:
        self.cfg = tariffs

    def base(self, tariff_id: str) -> str | None:
        cfg = self.cfg.get(tariff_id)
        base = cfg.get("base") if isinstance(cfg, Mapping) else None
        return base if isinstance(base, str) and base in self.cfg else None

    def export_const(self, tariff_id: str, seen: tuple[str, ...] = ()) -> float | None:
        """The old feed-in price of *tariff_id* when it is constant; ``None``
        when it follows the spot price."""
        cfg = self.cfg.get(tariff_id)
        if not isinstance(cfg, Mapping) or tariff_id in seen:
            return 0.0
        kind = cfg.get("type")
        if kind == "flat_rate":
            return _num(cfg.get("export_price_eur_per_kwh"))
        if kind == "time_of_use":
            own = _num(cfg.get("export_price_eur_per_kwh"))
            base = self.base(tariff_id)
            if base is None:
                return own
            b = self.export_const(base, (*seen, tariff_id))
            return None if b is None else b + own
        if kind == "entsoe":
            rule = cfg.get("export") if isinstance(cfg.get("export"), Mapping) else {}
            mode = rule.get("type") or "none"
            if mode == "spot":
                return None
            if mode == "fixed":
                return _num(rule.get("price_eur_per_kwh"))
        return 0.0

    def pays_feed_in(self, tariff_id: str) -> bool:
        """Whether the old rule took the feed-in price from *tariff_id*."""
        const = self.export_const(tariff_id)
        return const is None or const > _EPS

    def feed_in_only(self, tariff_id: str) -> bool:
        cfg = self.cfg.get(tariff_id)
        return (isinstance(cfg, Mapping) and cfg.get("type") == "flat_rate"
                and _num(cfg.get("import_price_eur_per_kwh")) <= 0.0
                and self.pays_feed_in(tariff_id))


def migrate(raw: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """*raw* in the current form, and what was changed that the user should
    know (empty when nothing was): the per-car and per-tariff time zones
    removed (``migrate_time_zones``), purchase and feed-in tariffs separated,
    the amounts of money named without a currency (``migrate_money_keys``)."""
    raw, zone_notes, _changed = migrate_time_zones(raw)
    raw, notes = _migrate_tariffs(raw)
    raw, money_notes = migrate_money_keys(raw)
    return raw, [*zone_notes, *notes, *money_notes]


def _migrate_tariffs(raw: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """*raw* in the form with separate purchase and feed-in tariffs, and what
    was changed (empty when nothing was)."""
    raw = dict(raw)
    raw_tariffs = raw.get("tariffs")
    tariffs_list = isinstance(raw_tariffs, list)
    if tariffs_list:
        tariffs = {str(e["id"]): {k: v for k, v in e.items() if k != "id"}
                   for e in raw_tariffs if isinstance(e, Mapping) and e.get("id")}
    elif isinstance(raw_tariffs, Mapping):
        tariffs = dict(raw_tariffs)
    else:
        tariffs = {}
    raw_devices = raw.get("devices")
    devices_list = isinstance(raw_devices, list)
    if devices_list:
        devices = [(str(e["id"]), dict(e)) for e in raw_devices
                   if isinstance(e, Mapping) and e.get("id")]
    elif isinstance(raw_devices, Mapping):
        devices = [(str(k), dict(v)) for k, v in raw_devices.items() if isinstance(v, Mapping)]
    else:
        devices = []
    if not _is_legacy(tariffs, devices):
        return raw, []

    tariffs = copy.deepcopy(tariffs)
    devices = copy.deepcopy(devices)
    notes: list[str] = []
    old = _Tariffs(copy.deepcopy(tariffs))
    by_id = dict(devices)
    flat = {did: _flat(e) for did, e in devices}

    def is_meter(did: str | None) -> bool:
        return did is not None and flat.get(did, {}).get("category") == "meter"

    # -- 1: the default tariff, the grid meter and the sub-meters -------------
    marked = [t for t, c in tariffs.items() if isinstance(c, Mapping) and c.get("default")]
    default = (marked[0] if marked
               else next((t for t in tariffs if not old.feed_in_only(t)), None)
               or next(iter(tariffs), None))
    for c in tariffs.values():
        if isinstance(c, dict) and "default" in c:
            del c["default"]
    old_tariff = {did: e.get("tariff") for did, e in devices}
    old_tariff = {did: t if isinstance(t, str) and t else None for did, t in old_tariff.items()}

    grid = next((did for did, e in devices if is_meter(did) and not e.get("metered_by")), None)
    if grid is not None:
        entry = by_id[grid]
        if old_tariff.get(grid) and old_tariff[grid] != default:
            notes.append(f"devices: {grid}: 'tariff: {old_tariff[grid]}' removed (it did not "
                         "bill anything at the grid connection)")
        entry.pop("tariff", None)
        if default and not entry.get("import_tariff"):
            entry["import_tariff"] = default
            notes.append(f"devices: {grid}: purchase tariff {default!r} "
                         "(was the default tariff)")
    for did, entry in devices:
        if did != grid and is_meter(did) and old_tariff.get(did):
            del entry["tariff"]
            entry.setdefault("import_tariff", old_tariff[did])
            notes.append(f"devices: {did}: 'tariff:' is now 'import_tariff:'")
    if grid is not None and not any(e.get("default") for _, e in devices):
        default_meter = next(
            (did for did, e in devices
             if did != grid and is_meter(did) and e.get("metered_by")
             and e.get("import_tariff") == default),
            grid)
        by_id[default_meter]["default"] = True
        notes.append(f"devices: {default_meter}: is the default meter (devices outside the "
                     "metering tree are billed on its tariffs)")

    # -- 2: difference meters for differential consumers on their own tariff --
    ids = {did for did, _ in devices}
    insert_after: dict[str, tuple[str, dict[str, Any]]] = {}
    for did, entry in devices:
        f = flat[did]
        tariff_id = old_tariff.get(did)
        if (f.get("category") != "consumer" or f.get("type") != "differential"
                or not tariff_id or tariff_id == default or grid is None):
            continue
        meter_id, n = f"{did}_meter", 2
        while meter_id in ids:
            meter_id, n = f"{did}_meter_{n}", n + 1
        ids.add(meter_id)
        minuend = f.get("minuend")
        meter: dict[str, Any] = {"category": "meter", "type": "differential"}
        label = f.get("label")
        meter["label"] = f"{label} meter" if label else f"{did.replace('_', ' ').title()} meter"
        for key in ("minuend", "subtrahend", "minuend_field", "subtrahend_field",
                    "min_w", "max_w"):
            if key in f:
                meter[key] = copy.deepcopy(f[key])
        meter["import_tariff"] = tariff_id
        meter["metered_by"] = minuend if is_meter(minuend) else grid
        insert_after[did] = (meter_id, meter)
        del entry["tariff"]
        entry["metered_by"] = meter_id
        flat[meter_id] = meter
        notes.append(f"devices: {meter_id}: new difference meter with purchase tariff "
                     f"{tariff_id!r}; {did} sits behind it")
    if insert_after:
        new_devices: list[tuple[str, dict[str, Any]]] = []
        for did, entry in devices:
            new_devices.append((did, entry))
            if did in insert_after:
                new_devices.append(insert_after[did])
        devices = new_devices
        by_id = dict(devices)
        # The consumer's tariff is now its meter's.
        for did, (meter_id, meter) in insert_after.items():
            old_tariff[meter_id] = meter["import_tariff"]
            old_tariff[did] = meter["import_tariff"]

    # -- 3: overrides where the meters give another tariff than before --------
    def resolved(did: str) -> str | None:
        seen: list[str] = []
        for start in (did, next((d for d, e in devices if e.get("default")), grid)):
            cur: str | None = start
            while cur is not None and cur in by_id and cur not in seen:
                seen.append(cur)
                if by_id[cur].get("import_tariff"):
                    return by_id[cur]["import_tariff"]
                cur = by_id[cur].get("metered_by")
        return None if grid is not None else default

    def depth(did: str) -> int:
        n, cur, seen = 0, by_id[did].get("metered_by"), {did}
        while cur in by_id and cur not in seen:
            seen.add(cur)
            n, cur = n + 1, by_id[cur].get("metered_by")
        return n

    for did in sorted((d for d, _ in devices), key=depth):
        entry = by_id[did]
        if did == grid or (is_meter(did) and entry.get("import_tariff")):
            continue
        target = old_tariff.get(did) or default
        own = entry.pop("tariff", None)
        if entry.get("import_tariff") or target is None:
            continue
        if resolved(did) != target:
            entry["import_tariff"] = target
            notes.append(f"devices: {did}: purchase tariff {target!r} kept as its own "
                         "(the meter it is behind has another)")
        elif own:
            notes.append(f"devices: {did}: 'tariff: {own}' removed (its meter has it)")

    # -- 4: the feed-in tariff ----------------------------------------------
    # The old rule went through the tariffs in the order of the file.
    feed_in = next((t for t in old.cfg if old.pays_feed_in(t)
                    and tariff_kind(old.cfg.get(t)) != "export"), None)
    dashboard = raw.get("energy_dashboard")
    dashboard_tariff = dashboard.get("tariff") if isinstance(dashboard, Mapping) else None

    def used_for_import(tariff_id: str, ignore: set[str]) -> bool:
        if tariff_id == default or tariff_id == dashboard_tariff:
            return True
        if any(e.get("import_tariff") == tariff_id for _, e in devices):
            return True
        return any(isinstance(c, Mapping) and c.get("base") == tariff_id
                   and tariff_kind(c) != "export" and t not in ignore
                   for t, c in tariffs.items())

    converted: dict[str, str] = {}
    in_place: set[str] = set()

    def place(tariff_id: str, cfg: dict[str, Any]) -> str:
        if not used_for_import(tariff_id, in_place):
            in_place.add(tariff_id)
            tariffs[tariff_id] = cfg
            notes.append(f"tariffs: {tariff_id}: is now a feed-in tariff")
            return tariff_id
        new_id, n = f"{tariff_id}_feed_in", 2
        while new_id in tariffs:
            new_id, n = f"{tariff_id}_feed_in_{n}", n + 1
        items = list(tariffs.items())
        at = [t for t, _ in items].index(tariff_id) + 1
        items.insert(at, (new_id, cfg))
        tariffs.clear()
        tariffs.update(items)
        notes.append(f"tariffs: {new_id}: new feed-in tariff with the feed-in price of "
                     f"{tariff_id!r}")
        return new_id

    def convert(tariff_id: str) -> str:
        if tariff_id in converted:
            return converted[tariff_id]
        cfg = old.cfg[tariff_id]
        const = old.export_const(tariff_id)
        if const is not None:
            new: dict[str, Any] = {"type": "flat_rate", "direction": "export",
                                   "price_per_kwh": round(const, 6)}
        elif cfg.get("type") == "entsoe":
            rule = cfg.get("export") or {}
            new = {"type": "entsoe", "direction": "export"}
            for key in ("zone", "token", "api_url"):
                if key in cfg:
                    new[key] = copy.deepcopy(cfg[key])
            for key in ("factor", "offset_eur_per_kwh"):
                if key in rule:
                    new[MONEY_KEYS.get(key, key)] = copy.deepcopy(rule[key])
        else:  # time_of_use on a base whose feed-in follows the spot price
            own = _num(cfg.get("export_price_eur_per_kwh"))
            base = old.base(tariff_id)
            assert base is not None
            if abs(own) <= 0.0:
                converted[tariff_id] = convert(base)
                return converted[tariff_id]
            # Decide this tariff's place first: in place, it no longer uses its base.
            new = {"type": "time_of_use", "direction": "export"}
            new["periods"] = [{"name": "feed_in", "price_per_kwh": own, "default": True}]
            new_id = place(tariff_id, new)
            new["base"] = convert(base)
            converted[tariff_id] = new_id
            return new_id
        converted[tariff_id] = place(tariff_id, new)
        return converted[tariff_id]

    feed_in_id = convert(feed_in) if feed_in is not None else None
    if feed_in_id is not None and grid is not None and not by_id[grid].get("export_tariff"):
        by_id[grid]["export_tariff"] = feed_in_id
        notes.append(f"devices: {grid}: feed-in tariff {feed_in_id!r}")

    # -- 5: feed-in settings off the purchase tariffs --------------------------
    for tariff_id, cfg in tariffs.items():
        if not isinstance(cfg, dict) or tariff_kind(cfg) == "export":
            continue
        kind = cfg.get("type")
        for key in _EXPORT_KEYS.get(kind, ()):
            cfg.pop(key, None)
        if kind == "flat_rate" and "import_price_eur_per_kwh" in cfg:
            notes.append(_renamed_note(f"tariffs: {tariff_id}", "import_price_eur_per_kwh",
                                       "price_per_kwh", "price_per_kwh" in cfg))
            _rename(cfg, "import_price_eur_per_kwh", "price_per_kwh")

    # Without meters the first tariff of each direction is the site's.
    if grid is None:
        first = [t for t in (default, feed_in_id) if t is not None]
        tariffs = {**{t: tariffs[t] for t in first}, **{t: c for t, c in tariffs.items()
                                                        if t not in first}}

    if tariffs_list:
        raw["tariffs"] = [{"id": t, **c} for t, c in tariffs.items()]
    elif raw_tariffs is not None or tariffs:
        raw["tariffs"] = tariffs
    if devices_list:
        raw["devices"] = [{"id": did, **{k: v for k, v in e.items() if k != "id"}}
                          for did, e in devices]
    elif raw_devices is not None:
        raw["devices"] = dict(devices)
    return raw, notes


# ---------------------------------------------------------------------------
# Amounts of money without a currency in their names
# ---------------------------------------------------------------------------

#: Config keys that named the euro: old → new.  The values stay as they are,
#: in the installation's currency (``regional.currency``).
MONEY_KEYS = {
    "price_eur_per_kwh": "price_per_kwh",
    "markup_eur_per_kwh": "markup_per_kwh",
    "grid_fee_eur_per_kwh": "grid_fee_per_kwh",
    "taxes_eur_per_kwh": "taxes_per_kwh",
    "offset_eur_per_kwh": "offset_per_kwh",
    "excess_eur_per_kwh": "excess_per_kwh",
    "eur_per_kw_month": "price_per_kw_month",
    "purchase_price_eur": "purchase_price",
    "trade_margin_eur_per_kwh": "trade_margin_per_kwh",
}

#: Every rename of a key (also the legacy tariff's): ``ConfigDocument.with_entry``
#: renames these in place, so their position and comments stay.
RENAMED_KEYS = {**MONEY_KEYS, "import_price_eur_per_kwh": "price_per_kwh"}

#: Where the keys are, below a tariff and below a device: a mapping, or a
#: list of mappings.
_TARIFF_PARTS = ("formula", "periods", "power_charges")
_DEVICE_PARTS = ("params",)


def _rename(cfg: dict[str, Any], old: str, new: str) -> None:
    """*old* of *cfg* renamed to *new*, in its place; dropped when *new* is
    there already (it wins)."""
    if new in cfg:
        del cfg[old]
        return
    items = [(new if k == old else k, v) for k, v in cfg.items()]
    cfg.clear()
    cfg.update(items)


def _renamed_note(where: str, old: str, new: str, both: bool) -> str:
    if both:
        return f"{where}: {old!r} removed ({new!r} is set)"
    return f"{where}: {old!r} is now {new!r}"


def _rename_money(cfg: dict[str, Any], where: str, notes: list[str]) -> None:
    for old, new in MONEY_KEYS.items():
        if old in cfg:
            note = _renamed_note(where, old, new, new in cfg)
            _rename(cfg, old, new)
            if note not in notes:
                notes.append(note)


def migrate_money_keys(raw: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """*raw* with the amounts of money of tariffs and devices named without a
    currency (``MONEY_KEYS``), and one note per key and place renamed (empty
    when nothing was).  Values, ``!secret`` references included, are kept."""
    def found(entry: Mapping[str, Any], parts: tuple[str, ...]) -> bool:
        maps = [entry]
        for part in parts:
            value = entry.get(part)
            maps += value if isinstance(value, list) else [value]
        return any(isinstance(m, Mapping) and not MONEY_KEYS.keys().isdisjoint(m) for m in maps)

    sections = (("tariffs", _TARIFF_PARTS), ("devices", _DEVICE_PARTS))
    if not any(found(e, parts) for name, parts in sections
               for _, e in _entries_of(raw.get(name))):
        return dict(raw), []
    raw = copy.deepcopy(dict(raw))
    notes: list[str] = []
    for name, parts in sections:
        for entry_id, entry in _entries_of(raw.get(name)):
            where = f"{name}: {entry_id}"
            _rename_money(entry, where, notes)
            for part in parts:
                value = entry.get(part)
                for item in value if isinstance(value, list) else [value]:
                    if isinstance(item, dict):
                        _rename_money(item, f"{where}: {part}", notes)
    return raw, notes


# ---------------------------------------------------------------------------
# Time zones of cars and time-of-use tariffs → the installation's
# ---------------------------------------------------------------------------

#: The zone a car or a time-of-use tariff had when it named none.
_OLD_DEFAULT_ZONE = "Europe/Berlin"


def _entries_of(section: Any) -> list[tuple[str, dict[str, Any]]]:
    """``(id, entry)`` of a collection in the mapping or the old list form."""
    if isinstance(section, Mapping):
        return [(str(k), v) for k, v in section.items() if isinstance(v, dict)]
    if isinstance(section, list):
        return [(str(e["id"]), e) for e in section if isinstance(e, dict) and e.get("id")]
    return []


def migrate_time_zones(raw: Mapping[str, Any]) -> tuple[dict[str, Any], list[str], bool]:
    """*raw* without the ``timezone`` of cars (``params.timezone``) and of
    time-of-use tariffs: the installation's time zone (``regional.time_zone``)
    applies to them now.  Returns the new *raw*, what the user should know
    and whether anything changed.

    When ``regional.time_zone`` is not set, an explicit zone moves there: the
    first car's (the zone the calendars' days were in), without cars the
    first tariff's.  Values equal to the zone the installation ends up with,
    or to the old default when none is moved, are dropped quietly; any other
    value is reported."""
    raw = copy.deepcopy(dict(raw))
    cars = [(cid, e) for cid, e in _entries_of(raw.get("devices"))
            if _flat(e).get("category") == "vehicle"]
    tariffs = [(tid, e) for tid, e in _entries_of(raw.get("tariffs"))
               if e.get("type") == "time_of_use"]
    found: list[tuple[str, Any]] = []   # (what, value) in file order
    first_car: Any = None
    for i, (cid, entry) in enumerate(cars):
        params = entry.get("params")
        if isinstance(params, dict) and "timezone" in params:
            value = params.pop("timezone")
            if not params:
                entry.pop("params")
            found.append((f"car {cid!r}", value))
            if i == 0:
                first_car = value
    first_tariff: Any = None
    for tid, entry in tariffs:
        if "timezone" in entry:
            value = entry.pop("timezone")
            found.append((f"tariff {tid!r}", value))
            if first_tariff in (None, ""):
                first_tariff = value
    if not found:
        return raw, [], False

    from ..core.regional import zone_problem

    section = raw.get("regional")
    configured = section.get("time_zone") if isinstance(section, Mapping) else None
    moved: str | None = None
    if configured in (None, ""):
        candidate = first_car if cars else first_tariff
        if (candidate not in (None, "", _OLD_DEFAULT_ZONE)
                and zone_problem(candidate) is None):
            moved = str(candidate)
            raw["regional"] = {**(section if isinstance(section, Mapping) else {}),
                               "time_zone": moved}
    target = str(configured) if configured not in (None, "") else moved

    notes: list[str] = []
    if moved is not None:
        notes.append(f"the time zone {moved} of {found[[v for _, v in found].index(moved)][0]} "
                     "is now the installation's time zone (regional: time_zone)")
    applies = target or "the installation's time zone"
    for what, value in found:
        if value in (None, "") or value == target or (target is None
                                                     and value == _OLD_DEFAULT_ZONE):
            continue
        notes.append(f"{what}: its own time zone {value} was removed; {applies} applies "
                     "to it now")
    return raw, notes, True


def migrate_document(text: str) -> tuple[str, list[str]]:
    """The config file *text* migrated (``migrate``) through the config store:
    only the entries that change are rewritten, comments, ``!secret`` tags
    and the rest of the file stay as they are.  ``(text, [])`` when there is
    nothing to migrate.  Raises ``ConfigStoreError`` when the file cannot be
    changed safely."""
    from .store import ConfigDocument

    doc = ConfigDocument(text)
    raw: dict[str, Any] = {"tariffs": doc.entries("tariffs"), "devices": doc.entries("devices")}
    if doc.top_level("energy_dashboard") is not None:
        raw["energy_dashboard"] = doc.section("energy_dashboard")
    raw["regional"] = doc.section("regional")
    raw, zone_notes, zones_changed = migrate_time_zones(raw)
    if zones_changed:
        if raw["regional"] != doc.section("regional"):
            doc = ConfigDocument(doc.with_section("regional", raw["regional"]))
        for collection in ("tariffs", "devices"):
            for entry_id, entry in (raw.get(collection) or {}).items():
                if doc.entry(collection, entry_id) != entry:
                    doc = ConfigDocument(doc.with_entry(collection, entry_id, entry))
    new, notes = _migrate_tariffs(raw)
    new, money_notes = migrate_money_keys(new)
    notes = [*zone_notes, *notes, *money_notes]
    if not notes and not zones_changed:
        return text, []
    if not notes:
        # Only values that change nothing were dropped.
        notes = ["removed the time zones of cars and time-of-use tariffs that were the "
                 "installation's anyway"]
    for collection in ("tariffs", "devices"):
        entries = new.get(collection) or {}
        for entry_id, entry in entries.items():
            if doc.entry(collection, entry_id) != entry:
                doc = ConfigDocument(doc.with_entry(collection, entry_id, entry,
                                                    renamed=RENAMED_KEYS))
    # Without meters the first tariff of each direction is the site's.
    devices = new.get("devices") or {}
    if not any(_flat(e).get("category") == "meter" for e in devices.values()):
        tariffs = new.get("tariffs") or {}
        firsts = [next((t for t, c in tariffs.items() if tariff_kind(c) == kind), None)
                  for kind in ("import", "export")]
        for tariff_id in reversed([t for t in firsts if t is not None]):
            doc = ConfigDocument(doc.with_entry_first("tariffs", tariff_id))
    return doc.text, notes


def tariff_kind(cfg: Any) -> str:
    """``import`` or ``export``."""
    return "export" if isinstance(cfg, Mapping) and cfg.get("direction") == "export" else "import"
