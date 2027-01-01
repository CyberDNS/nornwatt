"""The online services Nornwatt contacts, and what it sends them.

A plugin whose configured instance contacts a service on the internet (a
price source, a weather or solar forecast, a maker's cloud) declares it at
registration (``online=…`` of ``register_device`` / ``register_tariff`` /
``register_forecast``): from the instance's settings it returns one
``OnlineUse`` per service, with the values it really sends.  A plugin that
talks only to devices in the home network says so with ``home_network=True``.
``tests/nornwatt/test_online_services.py`` fails for a plugin that makes outbound
requests and declares neither.

The list the UI shows (``GET /api/online-services``) is built from the
running configuration and these declarations (``online_services``): one entry
per service, with every setting that uses it.  A secret (a token, a key) is
only ever named, never returned.

Each client records its last contact in memory (``record_contact``, or the
``ServiceClient`` that does it for every request); after a restart a service
has not been contacted yet.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

import httpx

if TYPE_CHECKING:
    from .config import AppConfig
    from .plugin_registry import PluginRegistry

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class OnlineService:
    """A service on the internet: its name and its website."""

    id: str
    name: str
    url: str


ENTSOE = OnlineService("entsoe", "ENTSO-E Transparency Platform", "https://transparency.entsoe.eu")
TIBBER = OnlineService("tibber", "Tibber", "https://tibber.com")
FORECAST_SOLAR = OnlineService("forecast_solar", "Forecast.Solar", "https://forecast.solar")
OPEN_METEO = OnlineService("open_meteo", "Open-Meteo", "https://open-meteo.com")
ZENDURE_CLOUD = OnlineService("zendure_cloud", "Zendure cloud", "https://zendure.com")


OftenKind = Literal["every", "every_plane", "prices", "live", "while_bridge_down"]


@dataclass(frozen=True)
class Often:
    """How often a service is contacted.

    ``every``: every *minutes*; ``every_plane``: every *minutes* for each roof
    plane; ``prices``: every *minutes*, more often while the next day's prices
    are awaited; ``live``: a lasting connection (with a request every
    *minutes*, when set); ``while_bridge_down``: a lasting connection, only
    while the device in the home does not answer.
    """

    kind: OftenKind
    minutes: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "minutes": self.minutes}


@dataclass(frozen=True)
class Sent:
    """One thing a service receives.  *what* names it (the UI has a text for
    each), *values* are the values as they are sent, as text.  A secret is
    never one of the values: ``Sent("token")`` only names it."""

    what: str
    values: Mapping[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"what": self.what, "values": dict(self.values)}


@dataclass(frozen=True)
class OnlineUse:
    """What one configured instance uses one service for (*purpose*, the UI
    has a text for each), what it sends and how often."""

    service: OnlineService
    purpose: str
    sends: tuple[Sent, ...]
    often: Often


#: ``online(cfg) -> uses`` of a plugin (see the module docstring).
OnlineDeclaration = Callable[[Mapping[str, Any]], list[OnlineUse]]


def has_value(cfg: Mapping[str, Any], key: str) -> bool:
    """Whether *key* is set to something that is not blank."""
    value = cfg.get(key)
    return value is not None and str(value).strip() != ""


# ── last contact ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Contact:
    """The last contact with a service: when, whether it worked and, when
    it did not, why (``unreachable``: no answer; ``refused``: an error
    answer, with its HTTP *status* when there is one)."""

    at: datetime
    ok: bool
    problem: Literal["unreachable", "refused"] | None = None
    status: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"at": self.at.isoformat(), "ok": self.ok, "problem": self.problem,
                "status": self.status}


_contacts: dict[str, Contact] = {}


def record_contact(service: OnlineService, *, ok: bool,
                   problem: Literal["unreachable", "refused"] | None = None,
                   status: int | None = None, now: datetime | None = None) -> None:
    """Remember the outcome of a contact with *service* (in memory)."""
    _contacts[service.id] = Contact(now or datetime.now(UTC), ok,
                                    None if ok else (problem or "refused"), status)


def last_contact(service: OnlineService | str) -> Contact | None:
    return _contacts.get(service if isinstance(service, str) else service.id)


def forget_contacts() -> None:
    """Tests: as after a start."""
    _contacts.clear()


class ServiceClient(httpx.AsyncClient):
    """An ``httpx.AsyncClient`` that records every request's outcome as the
    last contact with *service*."""

    def __init__(self, service: OnlineService, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._service = service

    async def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:  # type: ignore[override]
        try:
            response = await super().send(request, **kwargs)
        except httpx.HTTPError:
            record_contact(self._service, ok=False, problem="unreachable")
            raise
        code = response.status_code
        record_contact(self._service, ok=code < 400, problem="refused", status=code)
        return response


# ── the list ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Setting:
    """The setting that uses a service: a tariff, forecast or device, and
    for a forecast inside it (a fallback) the key it is under."""

    kind: Literal["tariff", "forecast", "device"]
    id: str
    label: str = ""
    via: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "id": self.id, "label": self.label or self.id,
                "via": self.via}


def _uses_of(registry: PluginRegistry, kind: Literal["tariff", "forecast", "device"],
             cfg: Mapping[str, Any], setting: Setting) -> list[tuple[Setting, OnlineUse]]:
    info: Any = {"tariff": registry.tariff_info, "forecast": registry.forecast_info,
                 "device": registry.device_info}[kind](str(cfg.get("type") or ""))
    if info is None:
        return []
    out: list[tuple[Setting, OnlineUse]] = []
    if info.online is not None:
        try:
            out += [(setting, use) for use in info.online(cfg)]
        except Exception as exc:  # noqa: BLE001 — a broken entry is not built either
            _log.warning("Online services of %s %r: %s", kind, setting.id, exc)
    # A forecast inside the entry (e.g. a fallback) is a use of its own.
    for key, spec in (info.settings or {}).items():
        sub = cfg.get(key)
        if spec.plugin in ("tariff", "forecast") and isinstance(sub, Mapping):
            inner = Setting(setting.kind, setting.id, setting.label, setting.via or key)
            out += _uses_of(registry, spec.plugin, sub, inner)
    return out


def online_services(cfg: AppConfig, registry: PluginRegistry) -> list[dict[str, Any]]:
    """Every online service the configuration *cfg* uses, each with the
    settings that use it: what for, what is sent, how often; and its last
    contact.  In the order they first appear in tariffs, forecasts, devices."""
    found: list[tuple[Setting, OnlineUse]] = []
    for tariff_id, entry in cfg.tariffs.items():
        found += _uses_of(registry, "tariff", entry, Setting("tariff", tariff_id))
    for forecast_id, entry in cfg.forecasts.items():
        found += _uses_of(registry, "forecast", entry, Setting("forecast", forecast_id))
    for device_id, spec in cfg.devices.items():
        setting = Setting("device", device_id, spec.label or "")
        found += _uses_of(registry, "device", spec.plugin_config(), setting)
        if isinstance(spec.forecast, Mapping):
            found += _uses_of(registry, "forecast", spec.forecast,
                              Setting("device", device_id, spec.label or "", "forecast"))
    services: dict[str, dict[str, Any]] = {}
    for setting, use in found:
        entry = services.get(use.service.id)
        if entry is None:
            contact = last_contact(use.service)
            entry = services[use.service.id] = {
                "id": use.service.id, "name": use.service.name, "url": use.service.url,
                "last_contact": contact.to_dict() if contact is not None else None,
                "uses": [],
            }
        entry["uses"].append({
            "purpose": use.purpose, "setting": setting.to_dict(),
            "sends": [s.to_dict() for s in use.sends], "often": use.often.to_dict(),
        })
    return list(services.values())
