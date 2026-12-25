"""Currency-neutral field names of everything the API and the MCP tools serve.

Money is in the installation's currency (``core/regional``), but many internal
names (and the plans, inputs, savings and ledgers stored before) still say
``eur``.  The outward names drop it: ``price_eur_per_kwh`` → ``price_per_kwh``,
``cost_eur`` → ``cost`` (``OUTWARD``).  The renaming happens here, on the way
out, for every answer of the API (``server/field_names.NeutralJSONResponse``,
the default response class of the app), its server-sent events and so the MCP tools, which
read the API; data recorded before the update is served with the new names
too.  Readers of what the API served (the replay of recorded plan inputs)
take both forms (``internal``).

Only the names listed here are renamed (an id that happens to contain "eur"
stays as it is); a test sweeps the API's answers for names that slipped
through.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

_log = logging.getLogger(__name__)

#: Internal (and stored) names that carry money and are renamed on the way out.
_INTERNAL = """
    charge_price_eur_per_kwh cost_basis_eur_per_kwh cost_eur current_price_eur_per_kwh
    energy_value_eur_per_kwh excess_eur_per_kwh export_price_eur_per_kwh gap_abs_eur gap_eur
    grid_fee_eur_per_kwh held_eur import_price_eur_per_kwh learned_value_eur_per_kwh
    marginal_price_eur_per_kwh market_price_eur_per_kwh markup_eur_per_kwh offset_eur_per_kwh
    open_eur paid_eur_per_kwh pending_eur price_eur_per_kwh purchase_price_eur
    pv_opportunity_price_eur_per_kwh pv_opportunity_price_eur_per_kwh_effective real_eur
    real_wear_eur secondary_price_eur_per_kwh taxes_eur_per_kwh time_limit_gap_eur
    tolerance_eur trade_margin_eur_per_kwh unc_eur uncontrolled_wear_eur value_eur
    value_eur_per_kwh wear_eur wear_eur_per_kwh eur_per_kw_month
""".split()

#: Where dropping the token would clash with a name next to it.
_OVERRIDES = {
    "gap_eur": "gap_abs",                  # next to ``gap`` (the relative gap)
    "gap_abs_eur": "gap_abs",
    "time_limit_gap_eur": "time_limit_gap_abs",  # next to ``time_limit_gap``
    "eur_per_kw_month": "price_per_kw_month",
}

_TOKEN = re.compile(r"_eur(?=_|$)|^eur_")


def neutral_name(name: str) -> str:
    """The outward name of the internal *name*."""
    return _OVERRIDES.get(name) or _TOKEN.sub("", name)


#: Internal name → outward name.
OUTWARD: dict[str, str] = {name: neutral_name(name) for name in _INTERNAL}

_warned: set[str] = set()


def neutral(data: Any) -> Any:
    """*data* (plain JSON data) with the outward names; parts without a name
    to rename are returned as they are (not copied)."""
    if isinstance(data, Mapping):
        out: dict[Any, Any] | None = None
        for i, (key, value) in enumerate(data.items()):
            new_value = neutral(value)
            new_key = OUTWARD.get(key, key) if isinstance(key, str) else key
            if new_key != key and new_key in data:
                # Both names in one object: keep the internal one rather than
                # lose a value.
                if key not in _warned:
                    _warned.add(key)
                    _log.warning("API field %r not renamed: %r is there too", key, new_key)
                new_key = key
            if out is None and (new_key != key or new_value is not value):
                out = dict(list(data.items())[:i])
            if out is not None:
                out[new_key] = new_value
        if out is None:
            return data if isinstance(data, dict) else dict(data)
        return out
    if isinstance(data, list | tuple):
        items = [neutral(v) for v in data]
        if all(a is b for a, b in zip(items, data, strict=True)):
            return data
        return items
    return data



#: Outward name → internal name, for the names that say what they are without
#: the token (``price_per_kwh``; not ``cost``, ``value`` or ``open``, which
#: other fields carry too).
_INWARD: dict[str, str] = {
    out: name for name, out in OUTWARD.items()
    if "per_kw" in out or out == "purchase_price"
}


def internal(data: Any) -> Any:
    """*data* as the API served it (or as it was recorded) with the internal
    names of the prices: the inverse of ``neutral`` for the names in
    ``_INWARD``, which is what recorded plan inputs carry."""
    if isinstance(data, Mapping):
        return {(_INWARD.get(k, k) if isinstance(k, str) else k): internal(v)
                for k, v in data.items()}
    if isinstance(data, list | tuple):
        return [internal(v) for v in data]
    return data
