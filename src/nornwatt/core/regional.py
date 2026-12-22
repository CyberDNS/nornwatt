"""Where the installation is: time zone, currency, units, language, country.

The ``regional:`` section of config.yaml may set each of them; a key left out
takes what Home Assistant reports for the home (``get_config``), and without
Home Assistant a fixed fallback (``FALLBACK``).  The values Home Assistant
reported last are kept in the database, so a start while it is unreachable
does not fall back to the fallbacks.

``resolve`` turns the configured and the reported values into the effective
ones, each with its source.  Everything else asks this module (``current()``,
``site_zone()``) and never reads the section itself; the application sets the
current settings at start, on every config reload and when Home Assistant
reports new values (``use``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

#: The settings, in the order they are shown.
KEYS = ("time_zone", "currency", "distance_unit", "temperature_unit", "language", "country")

#: Without a configured value and without Home Assistant.
FALLBACK: dict[str, str | None] = {
    "time_zone": "Europe/Berlin",
    "currency": "EUR",
    "distance_unit": "km",
    "temperature_unit": "°C",
    "language": "en",
    "country": None,
}

CONFIGURED = "configured"
HOME_ASSISTANT = "homeassistant"
DEFAULT = "fallback"

DISTANCE_UNITS = {"km": "Kilometres (km)", "mi": "Miles (mi)"}
TEMPERATURE_UNITS = {"°C": "Celsius (°C)", "°F": "Fahrenheit (°F)"}

#: The languages the web UI ships.
UI_LANGUAGES = {"en": "English"}

#: Names of languages Home Assistant may report, for the hint that one is not
#: available yet (anything else is shown by its code).
_LANGUAGE_NAMES = {
    "bg": "Bulgarian", "ca": "Catalan", "cs": "Czech", "da": "Danish", "de": "German",
    "el": "Greek", "en": "English", "es": "Spanish", "et": "Estonian", "fi": "Finnish",
    "fr": "French", "ga": "Irish", "hr": "Croatian", "hu": "Hungarian", "is": "Icelandic",
    "it": "Italian", "lb": "Luxembourgish", "lt": "Lithuanian", "lv": "Latvian",
    "nb": "Norwegian", "nl": "Dutch", "nn": "Norwegian", "no": "Norwegian", "pl": "Polish",
    "pt": "Portuguese", "ro": "Romanian", "sk": "Slovak", "sl": "Slovenian", "sr": "Serbian",
    "sv": "Swedish", "tr": "Turkish", "uk": "Ukrainian",
}

#: The currencies offered by name; any other ISO 4217 code is accepted too.
EUROPEAN_CURRENCIES = {
    "EUR": "Euro (EUR)",
    "CHF": "Swiss franc (CHF)",
    "GBP": "Pound sterling (GBP)",
    "SEK": "Swedish krona (SEK)",
    "NOK": "Norwegian krone (NOK)",
    "DKK": "Danish krone (DKK)",
    "ISK": "Icelandic króna (ISK)",
    "PLN": "Polish złoty (PLN)",
    "CZK": "Czech koruna (CZK)",
    "HUF": "Hungarian forint (HUF)",
    "RON": "Romanian leu (RON)",
    "BGN": "Bulgarian lev (BGN)",
    "RSD": "Serbian dinar (RSD)",
    "BAM": "Bosnia and Herzegovina mark (BAM)",
    "MKD": "Macedonian denar (MKD)",
    "ALL": "Albanian lek (ALL)",
    "MDL": "Moldovan leu (MDL)",
    "UAH": "Ukrainian hryvnia (UAH)",
    "TRY": "Turkish lira (TRY)",
}

#: The ISO 4217 currency codes in use.
ISO_4217 = frozenset("""
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN
BWP BYN BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD
FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY
KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP
MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR
RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT
TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XCG XOF XPF YER ZAR
ZMW ZWG
""".split())


@cache
def time_zones() -> tuple[str, ...]:
    """The zones offered by name: the ``Area/City`` zones and UTC (any other
    name the zone database knows is accepted too)."""
    skip = ("Etc/", "SystemV/", "posix/", "right/", "US/", "Canada/", "Mexico/", "Brazil/",
            "Chile/")
    names = {z for z in available_timezones() if "/" in z and not z.startswith(skip)}
    return ("UTC", *sorted(names))


def zone_problem(value: Any) -> str | None:
    """Why *value* is not a time zone (None: it is one)."""
    try:
        ZoneInfo(str(value))
    except (ZoneInfoNotFoundError, ValueError):
        return f"{value!r} is not a known time zone (an IANA name such as Europe/Berlin)"
    return None


def currency_problem(value: Any) -> str | None:
    """Why *value* is not an ISO 4217 currency code (None: it is one)."""
    if isinstance(value, str) and value in ISO_4217:
        return None
    return f"{value!r} is not an ISO 4217 currency code (three capital letters such as EUR or CHF)"


@cache
def _countries() -> dict[str, str]:
    from .ev.public_holidays import countries

    return countries()


def countries() -> dict[str, str]:
    """ISO 3166 country code → name."""
    return dict(_countries())


def language_name(code: str | None) -> str:
    """A language's English name (its code when it is not known here)."""
    if not code:
        return ""
    primary = code.split("-")[0].split("_")[0].lower()
    return UI_LANGUAGES.get(primary) or _LANGUAGE_NAMES.get(primary) or code


def ui_language(code: str | None) -> str | None:
    """The UI language for a language tag (``de-CH`` → ``de``), None when the
    UI does not ship it."""
    if not code:
        return None
    primary = code.split("-")[0].split("_")[0].lower()
    return primary if primary in UI_LANGUAGES else None


def from_homeassistant(core: Mapping[str, Any] | None) -> dict[str, str]:
    """The settings in Home Assistant's ``get_config`` result *core*; values
    that are missing or that Nornwatt cannot use are left out."""
    if not isinstance(core, Mapping):
        return {}
    out: dict[str, str] = {}
    zone = core.get("time_zone")
    if isinstance(zone, str) and zone and zone_problem(zone) is None:
        out["time_zone"] = zone
    currency = core.get("currency")
    if isinstance(currency, str) and currency.upper() in ISO_4217:
        out["currency"] = currency.upper()
    units = core.get("unit_system")
    if isinstance(units, Mapping):
        if units.get("length") in DISTANCE_UNITS:
            out["distance_unit"] = str(units["length"])
        if units.get("temperature") in TEMPERATURE_UNITS:
            out["temperature_unit"] = str(units["temperature"])
    language = core.get("language")
    if isinstance(language, str) and language:
        out["language"] = language
    country = core.get("country")
    if isinstance(country, str) and country.upper() in _countries():
        out["country"] = country.upper()
    return out


@dataclass(frozen=True)
class Setting:
    """The effective value of one setting and where it comes from."""

    value: str | None
    source: str
    """``configured``, ``homeassistant`` or ``fallback``."""

    def to_dict(self) -> dict[str, Any]:
        return {"value": self.value, "source": self.source}


@dataclass(frozen=True)
class RegionalSettings:
    """The effective settings (``resolve``)."""

    settings: Mapping[str, Setting]
    homeassistant: Mapping[str, str] = field(default_factory=dict)
    """What Home Assistant reported (live or kept), in Nornwatt's keys."""

    def value(self, key: str) -> str | None:
        return self.settings[key].value

    def source(self, key: str) -> str:
        return self.settings[key].source

    @property
    def time_zone(self) -> str:
        return str(self.value("time_zone"))

    @property
    def currency(self) -> str:
        return str(self.value("currency"))

    @property
    def language(self) -> str:
        return str(self.value("language"))

    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.time_zone)

    def inherited(self, key: str) -> Setting:
        """The value *key* takes when it is not configured: Home Assistant's,
        else the fallback."""
        return _inherited(key, self.homeassistant)

    def to_dict(self) -> dict[str, Any]:
        return {key: self.settings[key].to_dict() for key in KEYS}


def _inherited(key: str, ha: Mapping[str, str]) -> Setting:
    reported = ha.get(key)
    if key == "language":
        if reported:
            # A language the UI does not ship gives English, still "from
            # Home Assistant": the user did not choose it here.
            return Setting(ui_language(reported) or FALLBACK["language"], HOME_ASSISTANT)
    elif reported:
        return Setting(reported, HOME_ASSISTANT)
    return Setting(FALLBACK[key], DEFAULT)


def configured_problem(key: str, value: Any) -> str | None:
    """Why *value* cannot be configured for *key* (None: it can)."""
    if key == "time_zone":
        return zone_problem(value)
    if key == "currency":
        return currency_problem(value)
    if key == "country":
        if value in _countries():
            return None
        return f"{value!r} is not an ISO 3166 country code (two capital letters such as CH)"
    allowed: Mapping[str, str] = {
        "distance_unit": DISTANCE_UNITS, "temperature_unit": TEMPERATURE_UNITS,
        "language": UI_LANGUAGES,
    }[key]
    return None if value in allowed else f"{value!r} is not one of {', '.join(allowed)}"


def resolve(configured: Mapping[str, Any] | None,
            homeassistant: Mapping[str, str] | None = None) -> RegionalSettings:
    """The effective settings: the value of ``regional:`` (*configured*),
    else what Home Assistant reported (live, or the values kept from its last
    report), else the fallback.  A configured value that is not valid (the
    loader reports it) is passed over."""
    configured = configured if isinstance(configured, Mapping) else {}
    ha = dict(homeassistant or {})
    out: dict[str, Setting] = {}
    for key in KEYS:
        value = configured.get(key)
        if value not in (None, "") and configured_problem(key, value) is None:
            out[key] = Setting(str(value), CONFIGURED)
        else:
            out[key] = _inherited(key, ha)
    return RegionalSettings(out, ha)


# ---------------------------------------------------------------------------
# The current settings of the running application
# ---------------------------------------------------------------------------

_current = resolve(None)


def current() -> RegionalSettings:
    """The settings the application runs with (the fallbacks until it has
    resolved them)."""
    return _current


def use(settings: RegionalSettings) -> None:
    """Make *settings* the current ones (application start, config reload,
    a new report of Home Assistant)."""
    global _current
    _current = settings


def site_zone() -> ZoneInfo:
    """The installation's time zone: the one the house's days, the cars'
    weekly plans and the tariffs' schedules are local to."""
    return _current.zone()


def value_label(key: str, value: str | None) -> str:
    """How *value* of setting *key* reads (a name where there is one)."""
    if value is None:
        return "none"
    names: Mapping[str, str] = {
        "currency": EUROPEAN_CURRENCIES, "distance_unit": DISTANCE_UNITS,
        "temperature_unit": TEMPERATURE_UNITS, "country": _countries(),
    }.get(key, {})
    if key == "language":
        return language_name(value)
    return names.get(value, value)


def inherited_hints(settings: RegionalSettings) -> dict[str, dict[str, Any]]:
    """Per setting what it takes when left empty, for the config UI: the
    value (``default``), where it comes from (``default_source``:
    ``homeassistant`` or ``fallback``) and a line that says so
    (``default_note``)."""
    out: dict[str, dict[str, Any]] = {}
    for key in KEYS:
        inherited = settings.inherited(key)
        label = value_label(key, inherited.value)
        if inherited.source == HOME_ASSISTANT:
            note = f"{label}, from Home Assistant"
            reported = settings.homeassistant.get(key)
            if key == "language" and reported and ui_language(reported) is None:
                note += (f" (its language, {language_name(reported)}, is not available in "
                         "Nornwatt yet)")
        else:
            note = f"{label} (default)" if inherited.value is not None else "not set"
        out[key] = {"default": inherited.value, "default_source": inherited.source,
                    "default_note": note}
    return out
