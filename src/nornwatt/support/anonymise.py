"""Anonymisation of everything that goes into a support bundle.

Always removed (``<redacted>``, ``<ip>``, ``<host>``, …):

* the values of secrets (``secrets.yaml``, ``NORNWATT_SECRET_*``) wherever
  they appear, and every value of a setting whose name says it is secret
  (password, token, API key, cloud/device/product key, Tibber ``home_id``,
  user name)
* IP addresses, MAC addresses / EUIs, host names, e-mail addresses
* URLs: credentials, host (unless a well-known public service) and path
* coordinates (latitude / longitude) and serial numbers
* bearer tokens, JWTs, long hex strings and other token-like strings, UUIDs

Replaced by stable placeholders when ``placeholders`` is on (default): Home
Assistant entity ids (``sensor.entity_3``, the domain stays), device labels
(``Label 2``) and vehicle names and ids (``vehicle_1`` / ``Vehicle 1``).  The
same value always gets the same placeholder within one bundle, so the parts
of a bundle still fit together.

Kept: numbers (power, energy, SoC, prices), timestamps, device ids (except
vehicles'), categories and plugin types — what reproducing a problem needs.
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

import yaml

REDACTED = "<redacted>"

# Setting names whose value is always removed, whatever its type.
SENSITIVE_KEYS = frozenset({
    "password", "passwd", "pwd", "pass", "token", "api_token", "api_key", "apikey",
    "access_token", "refresh_token", "client_secret", "secret", "authorization",
    "cloud_key", "device_key", "product_key", "app_key", "app_secret", "pin",
    "home_id", "username", "user", "login", "email",
    "latitude", "longitude", "lat", "lon", "lng", "location", "coordinates",
    "serial", "serial_number", "serialnumber", "sn", "mac", "mac_address", "eui",
    "host", "hostname", "ip", "ip_address", "address_host",
})
# Text values that look like settings: ``password=…``, ``"token": "…"``.
_KEY_VALUE = re.compile(
    r"(?i)(?<![\w-])(password|passwd|pwd|token|api_token|api_key|apikey|access_token|refresh_token|"
    r"client_secret|secret|cloud_key|device_key|product_key|home_id|serial(?:_?number)?|"
    r"latitude|longitude|lat|lon|lng|username|mac)"
    r"(\"?'?\s*[:=]\s*\"?'?)"
    r"(?!<)([^\s\"',;}&)\]]+)"
)
# Home Assistant entity ids.
_HA_DOMAINS = (  # not ``time``, ``event``, ``date``, …: those are Python names too
    "sensor|binary_sensor|switch|number|select|button|"
    "input_number|input_boolean|input_select|input_datetime|input_text|input_button|"
    "climate|water_heater|light|fan|cover|valve|humidifier|vacuum|lawn_mower|"
    "media_player|camera|remote|siren|alarm_control_panel|device_tracker|person|zone|"
    "weather|automation"
)
ENTITY_ID = re.compile(rf"(?<![\w.<])(?:{_HA_DOMAINS})\.[a-z0-9_]+(?![\w])")
_URL = re.compile(r"(?i)\b[a-z][a-z0-9+.-]{1,15}://[^\s'\"<>)\]}]+")
_EMAIL = re.compile(r"(?i)(?<![\w.+-])[\w.+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+(?![\w-])")
_IPV4 = re.compile(r"(?<![\d.\w])(?:\d{1,3}\.){3}\d{1,3}(?![\d.]*\d)(?::\d{1,5})?")
_IPV6 = re.compile(
    r"(?i)(?<![\w:.])(?:"
    r"(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}"
    r"|(?:[0-9a-f]{1,4}:){1,7}:(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,6})?"
    r"|::(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,6})"
    r")(?![\w:])"
)
_MAC = re.compile(r"(?i)(?<![\w:-])[0-9a-f]{2}([:-])(?:[0-9a-f]{2}\1){4}[0-9a-f]{2}(?:\1[0-9a-f]{2}\1[0-9a-f]{2})?(?![\w:-])")
_UUID = re.compile(r"(?i)(?<![\w-])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![\w-])")
_JWT = re.compile(r"\beyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*")
_BEARER = re.compile(r"(?i)\b(bearer|basic)(\s+)(?!<)[\w\-.~+/]{12,}=*")
_LONG_HEX = re.compile(r"(?i)(?<![\w-])[0-9a-f]{24,}(?![\w-])")
_TOKENISH = re.compile(r"(?<![\w+/-])[A-Za-z0-9+/_-]{24,}={0,2}(?![\w+/-])")
_HOSTNAME = re.compile(
    r"(?i)(?<![\w.@/-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    # Not ``io``, ``app``, ``at``, …: ``self.app`` and ``df.at`` are code.
    r"(?:local|lan|home|internal|intranet|localdomain|box|arpa|"
    r"com|net|org|cloud|eu|de|lu|fr|nl|ch|uk)"
    r"(?![\w.-]*\w)(?::\d{1,5})?"
)
# Public services whose names say nothing about the installation.
PUBLIC_HOSTS = (
    "github.com", "nornwatt.com", "tibber.com", "forecast.solar", "open-meteo.com",
    "solcast.com.au", "awattar.de", "awattar.at", "entsoe.eu", "home-assistant.io",
    "pypi.org", "docker.io", "ghcr.io", "age-encryption.org",
)
_KEEP_IPS = frozenset({"127.0.0.1", "0.0.0.0"})


def _is_public_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == h or host.endswith("." + h) for h in PUBLIC_HOSTS)


def _is_tokenish(s: str) -> bool:
    return (
        any(c.isdigit() for c in s)
        and any(c.isupper() for c in s)
        and any(c.islower() for c in s)
    )


class Anonymiser:
    """Removes personal data from text and JSON-like data (see module doc).

    Feed it what the installation knows first: ``add_secret`` for values that
    must never appear, ``add_entity`` / ``add_label`` / ``add_vehicle`` for
    names to replace by placeholders, or ``learn_config`` for all of them from
    the parsed configuration."""

    def __init__(self, placeholders: bool = True) -> None:
        self.placeholders = placeholders
        self._secrets: set[str] = set()
        self._names: dict[str, str] = {}  # exact text → placeholder
        self._icase: set[str] = set()      # names matched case-insensitively
        self._counters: dict[str, int] = {}
        self._by_kind: dict[tuple[str, str], str] = {}
        self._pattern: re.Pattern[str] | None = None
        self._secret_pattern: re.Pattern[str] | None = None

    # ── what to look for ──────────────────────────────────────────────────

    def _next(self, kind: str, value: str, fmt: str) -> str:
        key = (kind, value)
        if key not in self._by_kind:
            self._counters[kind] = self._counters.get(kind, 0) + 1
            self._by_kind[key] = fmt.format(n=self._counters[kind])
        return self._by_kind[key]

    def add_secret(self, value: Any) -> None:
        """A value that must never appear (shorter than 4 characters is ignored:
        replacing it would garble the text and reveal little)."""
        if value is None or isinstance(value, bool):
            return
        text = str(value).strip()
        if len(text) >= 4:
            self._secrets.add(text)
            self._secret_pattern = None

    def add_entity(self, entity_id: str) -> str:
        domain, _, _ = entity_id.partition(".")
        placeholder = self._next(f"entity:{domain}", entity_id, f"{domain}.entity_{{n}}")
        if self.placeholders:
            self._names[entity_id] = placeholder
            self._pattern = None
        return placeholder

    def add_label(self, label: str) -> None:
        label = label.strip()
        if len(label) < 3 or not self.placeholders or label in self._names:
            return
        self._names[label] = self._next("label", label, "Label {n}")
        self._pattern = None

    def add_vehicle(self, vehicle_id: str, label: str | None = None) -> None:
        """A vehicle: its id becomes ``vehicle_<n>``, its label ``Vehicle <n>``."""
        if not self.placeholders:
            return
        placeholder = self._next("vehicle", vehicle_id, "vehicle_{n}")
        n = placeholder.rsplit("_", 1)[1]
        for name, value in ((vehicle_id, placeholder), (label, f"Vehicle {n}")):
            if name and len(name.strip()) >= 3:
                self._names[name.strip()] = value
                self._icase.add(name.strip().lower())
        self._pattern = None

    def device_id(self, device_id: str) -> str:
        """*device_id* as it appears in the bundle (vehicles get placeholders)."""
        return self._names.get(device_id, device_id) if self.placeholders else device_id

    def add_secrets_file(self, path: os.PathLike[str] | str) -> None:
        """Every value in ``secrets.yaml`` and every ``NORNWATT_SECRET_*``."""
        try:
            with open(path) as f:
                data = yaml.safe_load(f) or {}
        except (OSError, yaml.YAMLError):
            data = {}
        if isinstance(data, Mapping):
            for value in data.values():
                self.add_secret(value)
        for name, value in os.environ.items():
            if name.startswith("NORNWATT_SECRET_"):
                self.add_secret(value)

    def learn_config(self, cfg: Any) -> None:
        """Names and sensitive values of a parsed configuration (a mapping as
        ``yaml.safe_load`` gives it, ``!secret`` tags already resolved or not)."""
        devices = cfg.get("devices") if isinstance(cfg, Mapping) else None
        if isinstance(devices, list):
            for dev in devices:
                if isinstance(dev, Mapping) and dev.get("category") == "vehicle" and dev.get("id"):
                    label = dev.get("label")
                    self.add_vehicle(str(dev["id"]), str(label) if label else None)

        def walk(node: Any, key: str | None) -> None:
            if isinstance(node, Mapping):
                for k, v in node.items():
                    walk(v, str(k).lower())
            elif isinstance(node, list):
                for v in node:
                    walk(v, key)
            elif isinstance(node, str):
                if key in SENSITIVE_KEYS or (key or "").endswith(("_password", "_token", "_key")):
                    self.add_secret(node)
                    return
                if key in ("label", "name"):
                    self.add_label(node)
                for match in ENTITY_ID.finditer(node):
                    self.add_entity(match.group(0))
                for url in _URL.findall(node):
                    host = urlsplit(url).hostname
                    if host and not _is_public_host(host):
                        self.add_secret(host)
            elif (
                key in SENSITIVE_KEYS
                and isinstance(node, (int, float)) and not isinstance(node, bool)
                and (abs(node) >= 1000 or key in ("latitude", "longitude", "lat", "lon", "lng"))
            ):
                self.add_secret(str(node))

        walk(cfg, None)

    # ── anonymising ──────────────────────────────────────────────────────

    def _name_pattern(self) -> re.Pattern[str] | None:
        if self._pattern is None and self._names:
            names = sorted(self._names, key=len, reverse=True)
            self._pattern = re.compile(
                "|".join(rf"(?<![\w.]){re.escape(n)}(?![\w])" for n in names),
                re.IGNORECASE,
            )
        return self._pattern

    def _secrets_re(self) -> re.Pattern[str] | None:
        if self._secret_pattern is None and self._secrets:
            vals = sorted(self._secrets, key=len, reverse=True)
            # Whole values only: a secret "house" must not eat "household".
            self._secret_pattern = re.compile(
                "|".join(rf"(?<![A-Za-z0-9_]){re.escape(v)}(?![A-Za-z0-9_])" for v in vals)
            )
        return self._secret_pattern

    def _replace_name(self, m: re.Match[str]) -> str:
        found = m.group(0)
        if found in self._names:
            return self._names[found]
        if found.lower() in self._icase:
            for name, value in self._names.items():
                if name.lower() == found.lower():
                    return value
        return found  # a label matched case-insensitively: not the label

    def _url(self, m: re.Match[str]) -> str:
        url = m.group(0)
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
        except ValueError:
            return "<url>"
        scheme = parts.scheme.lower()
        if host and _is_public_host(host) or host in _KEEP_IPS or host in ("localhost",):
            shown = host
        else:
            shown = "<host>"
        port = ""
        try:
            if parts.port and shown != "<host>":
                port = f":{parts.port}"
        except ValueError:
            pass
        path = "/<path>" if parts.path not in ("", "/") or parts.query else parts.path
        return f"{scheme}://{shown}{port}{path}"

    def _ip(self, m: re.Match[str]) -> str:
        text = m.group(0)
        addr = text.rsplit(":", 1)[0] if text.count(".") == 3 and ":" in text else text
        try:
            ipaddress.ip_address(addr)
        except ValueError:
            return text
        return text if addr in _KEEP_IPS else "<ip>"

    def _ipv6(self, m: re.Match[str]) -> str:
        text = m.group(0)
        try:
            ipaddress.IPv6Address(text)
        except ValueError:
            return text
        return "<ip>" if any(c.isalnum() for c in text) else text

    def _uuid(self, m: re.Match[str]) -> str:
        return self._next("uuid", m.group(0).lower(), "<id-{n}>")

    def _entity(self, m: re.Match[str]) -> str:
        return self.add_entity(m.group(0)) if self.placeholders else m.group(0)

    def _host(self, m: re.Match[str]) -> str:
        host = m.group(0).split(":")[0]
        return m.group(0) if _is_public_host(host) else "<host>"

    def text(self, text: str) -> str:
        """*text* with everything personal removed or replaced."""
        if not text:
            return text
        # URLs first: credentials, host and path go as a whole (secrets in
        # them would otherwise end the URL early and leave its path).
        text = _URL.sub(self._url, text)
        if (sec := self._secrets_re()) is not None:
            text = sec.sub(REDACTED, text)
        text = _EMAIL.sub("<email>", text)
        text = _JWT.sub("<token>", text)
        text = _BEARER.sub(lambda m: f"{m.group(1)}{m.group(2)}<token>", text)
        text = _KEY_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
        text = _UUID.sub(self._uuid, text)
        text = _MAC.sub("<mac>", text)
        text = _IPV6.sub(self._ipv6, text)
        text = _IPV4.sub(self._ip, text)
        text = _HOSTNAME.sub(self._host, text)
        text = _LONG_HEX.sub("<hex>", text)
        text = _TOKENISH.sub(lambda m: "<token>" if _is_tokenish(m.group(0)) else m.group(0), text)
        if self.placeholders:
            if (names := self._name_pattern()) is not None:
                text = names.sub(self._replace_name, text)
            text = ENTITY_ID.sub(self._entity, text)
        return text

    def data(self, node: Any, key: str | None = None) -> Any:
        """JSON-like *node* anonymised: values of sensitive keys removed,
        strings and mapping keys through ``text``, numbers kept."""
        if key is not None:
            lk = key.lower()
            if lk in SENSITIVE_KEYS or lk.endswith(("_password", "_token", "_secret")):
                return node if node is None or node == "" else REDACTED
        if isinstance(node, Mapping):
            return {self.text(str(k)): self.data(v, str(k)) for k, v in node.items()}
        if isinstance(node, (list, tuple)):
            return [self.data(v, key) for v in node]
        if isinstance(node, str):
            return self.text(node)
        return node

    def lines(self, lines: Iterable[str]) -> list[str]:
        return [self.text(line) for line in lines]
