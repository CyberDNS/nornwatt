"""Public holidays by country and region (the ``holidays`` library), with names.

A person's public holidays (``core/ev/day_types.Person``) are stored as codes:
``holiday_country`` (``DE``) and ``holiday_region`` (``BY``).  The settings
offer them by name: countries and regions in the language of the UI where the
names exist (``place_names.json``, from the Unicode CLDR, written by
``scripts/update_place_names.py``), else in English, else the library's own
alias of a region, else the code, so a choice never goes missing.

One rule says whether a country and region are valid (``problem``): the
holidays library accepts them.  The settings form, the check when the config
is saved (``config_errors``) and the alert at runtime use it, so they agree.
A region the library still accepts but no longer lists (a deprecated code) is
valid; it is only not offered any more.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import date, timedelta
from functools import cache, lru_cache
from importlib import resources
from typing import Any

_log = logging.getLogger(__name__)

#: The language names are in when the caller does not say (the UI is English).
DEFAULT_LOCALE = "en"


@cache
def _names() -> dict[str, Any]:
    try:
        text = resources.files(__package__).joinpath("place_names.json").read_text(encoding="utf-8")
        return json.loads(text)
    except (OSError, ValueError) as exc:  # pragma: no cover — shipped with the package
        _log.warning("No country and region names: %s", exc)
        return {}


def _localized(locale: str | None, kind: str) -> list[Mapping[str, Any]]:
    """The name tables of *kind* to look in, *locale* first, English last."""
    data = _names()
    out: list[Mapping[str, Any]] = []
    for loc in (locale, (locale or "").split("-")[0].split("_")[0], DEFAULT_LOCALE):
        table = (data.get(loc) or {}).get(kind) if loc else None
        if table and table not in out:
            out.append(table)
    return out


@cache
def _calendar(country: str) -> Any | None:
    """An empty calendar of *country* (any code the library accepts), or None."""
    try:
        import holidays as _lib
        return _lib.country_holidays(country.strip().upper(), years=())
    except Exception:  # noqa: BLE001 — not a country the library knows
        return None


def _calendar_class(country: str) -> Any | None:
    cal = _calendar(country)
    return type(cal) if cal is not None else None


def _codes() -> list[str]:
    try:
        import holidays as _lib
        return sorted(_lib.list_supported_countries(include_aliases=False))
    except Exception:  # noqa: BLE001
        return []


def accepted_codes() -> tuple[str, ...]:
    """Every country code the library accepts (two- and three-letter)."""
    try:
        import holidays as _lib
        return tuple(sorted(_lib.list_supported_countries(include_aliases=True)))
    except Exception:  # noqa: BLE001
        return ()


def _split_camel(name: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)


def country_code(country: str | None) -> str | None:
    """The two-letter code of *country* (any code the library accepts), or None."""
    cls = _calendar_class(country) if country else None
    return getattr(cls, "country", None) if cls else None


def country_name(country: str, locale: str | None = DEFAULT_LOCALE) -> str:
    """The name of *country*; the code where it has none."""
    code = country_code(country) or country
    for table in _localized(locale, "countries"):
        if code in table:
            return str(table[code])
    cls = _calendar_class(code)
    base = next((b for b in (cls.__mro__ if cls else ()) if b.__name__ != code
                 and getattr(b, "country", None) == code), None)
    return _split_camel(base.__name__) if base else code


def countries(locale: str | None = DEFAULT_LOCALE) -> dict[str, str]:
    """Every country with public holidays: code → name, by name."""
    named = {c: country_name(c, locale) for c in _codes()}
    return dict(sorted(named.items(), key=lambda kv: kv[1].casefold()))


def _aliases(country: str) -> dict[str, list[str]]:
    """The library's local-language names of *country*'s regions: code → names."""
    cal = _calendar(country)
    try:
        return dict(cal.get_subdivision_aliases()) if cal is not None else {}
    except Exception:  # noqa: BLE001
        return {}


def regions(country: str | None, locale: str | None = DEFAULT_LOCALE) -> dict[str, str]:
    """The regions of *country* that are offered (not deprecated): code →
    name, by name.  Empty for a country without regions or an unknown one."""
    code = country_code(country)
    cls = _calendar_class(code) if code else None
    if cls is None:
        return {}
    named = {s: region_name(code, s, locale) for s in getattr(cls, "subdivisions", ())}
    return dict(sorted(named.items(), key=lambda kv: kv[1].casefold()))


def region_code(country: str | None, region: str | None) -> str | None:
    """*region* as one of the codes of *country*: itself, or the code a library
    alias stands for (``Bayern`` → ``BY``); None if it is neither."""
    code = country_code(country)
    cls = _calendar_class(code) if code and region else None
    if cls is None:
        return None
    known = (*getattr(cls, "subdivisions", ()), *getattr(cls, "_deprecated_subdivisions", ()))
    if region in known:
        return region
    for sub, names in _aliases(code).items():
        if region in names:
            return sub
    return None


def region_name(country: str, region: str, locale: str | None = DEFAULT_LOCALE) -> str:
    """The name of *region* of *country*: the UI's language, English, the
    library's alias, or the code."""
    code = country_code(country) or country
    sub = region_code(code, region) or region
    for table in _localized(locale, "regions"):
        if sub in (table.get(code) or {}):
            return str(table[code][sub])
    alias = _aliases(code).get(sub)
    return alias[0] if alias else sub


def problem(country: str | None, region: str | None) -> str | None:
    """Why *country* / *region* gives no public holidays as set (None: valid;
    no country is valid too: no public holidays)."""
    if not country:
        return f"a region ({region}) needs a country" if region else None
    if country_code(country) is None:
        return f"{country!r} is not a country with public holidays"
    if region and region_code(country, region) is None:
        return (f"{region!r} is not a region of {country_name(country)}: only its national "
                "holidays apply")
    return None


def holiday_language(country: str, locale: str | None = DEFAULT_LOCALE) -> str | None:
    """The language the library writes *country*'s holiday names in for
    *locale*: the locale itself, the same language of another country,
    English, or (None) the country's own."""
    cls = _calendar_class(country)
    supported = tuple(getattr(cls, "supported_languages", ()) or ())
    lang = (locale or DEFAULT_LOCALE).replace("-", "_")
    for want in (lang, lang.split("_")[0], DEFAULT_LOCALE):
        if want in supported:
            return want
        same = [s for s in supported if s.split("_")[0] == want.split("_")[0]]
        if same:
            return "en_US" if "en_US" in same else same[0]
    return None


@lru_cache(maxsize=256)
def holidays_of_year(country: str, region: str | None, year: int,
                     locale: str | None = DEFAULT_LOCALE) -> dict[date, str]:
    """The public holidays of *country* / *region* in *year*: date → name.
    Unknown country: none; unknown region: the national holidays."""
    if country_code(country) is None:
        return {}
    if region and region_code(country, region) is None:
        region = None
    try:
        import holidays as _lib
        cal = _lib.country_holidays(country, subdiv=region, years=year,
                                    language=holiday_language(country, locale))
    except Exception as exc:  # noqa: BLE001 — the library refuses: no holidays
        _log.warning("No public holidays for %s%s: %s", country, f"-{region}" if region else "", exc)
        return {}
    return {d: str(name) for d, name in sorted(cal.items())}


def next_holidays(country: str | None, region: str | None, today: date, *, count: int = 5,
                  days: int = 365, locale: str | None = DEFAULT_LOCALE) -> list[tuple[date, str]]:
    """The next *count* public holidays from *today* on (included), at most
    *days* ahead."""
    if not country:
        return []
    last = today + timedelta(days=days)
    out: list[tuple[date, str]] = []
    for year in range(today.year, last.year + 1):
        for day, name in holidays_of_year(country, region, year, locale).items():
            if today <= day <= last:
                out.append((day, name))
    return out[:count]


def config_errors(people: Any) -> list[str]:
    """The unknown countries and regions of ``household.people`` (as the
    config file writes them).  Loading ignores them (no holidays, or the
    national ones); saving and validating report them."""
    out: list[str] = []
    for item in people if isinstance(people, list) else []:
        if not isinstance(item, Mapping):
            continue
        country = str(item.get("holiday_country") or "").strip().upper() or None
        region = str(item.get("holiday_region") or "").strip() or None
        why = problem(country, region)
        if why:
            out.append(f"household: people: {item.get('id') or '?'}: {why}")
    return out


def lenient_household(section: Any) -> Any:
    """The ``household:`` section with unknown countries and regions left out,
    so validating its form (and loading) does not fail on them: that person
    gets no public holidays, or the national ones (``config_errors``)."""
    if not isinstance(section, Mapping) or not isinstance(section.get("people"), list):
        return section
    people = []
    for item in section["people"]:
        if isinstance(item, Mapping) and item.get("holiday_country"):
            country = str(item["holiday_country"]).strip().upper()
            item = {**item, "holiday_country": country}
            if country_code(country) is None:
                item.pop("holiday_country", None)
                item.pop("holiday_region", None)
            elif item.get("holiday_region") and region_code(country, str(item["holiday_region"]).strip()) is None:
                item.pop("holiday_region", None)
        people.append(item)
    return {**section, "people": people}
