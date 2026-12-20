"""ConfigManager protocol and structured AppConfig data classes.

Phase 1 — YAML config
----------------------
``AppConfig`` is the fully-parsed representation of the 6-section YAML file:

    backends:    connection parameters for Home Assistant and the MQTT broker
    tariffs:     pricing models, keyed by name
    devices:     device declarations (``DeviceSpec``), keyed by device_id;
                 their ``metered_by`` connections form the metering tree
    optimizer:   algorithm, horizon, schedule

``devices`` is parsed into typed ``DeviceSpec`` objects and validated against
the category schemas (``core/device_model``).  The ``tariffs``
and ``optimizer`` sections are kept as raw dicts so each plugin can validate
its own slice.

Editing at runtime
------------------
``config.yaml`` stays the single source of truth.  The configuration UI edits
its device entries in place (``config/store``) and the application applies
the file without a restart (``server.Application.reload_config``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from .device_model import DeviceSpec
from .models import ConfigEntry
from .tariff_resolution import TariffResolution

# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


class ConfigManager(Protocol):
    """Manages device/plugin configuration entries."""

    async def load_entries(self) -> list[ConfigEntry]:
        """Return all declared device entries."""
        ...

    async def save_entry(self, entry: ConfigEntry) -> None:
        """Persist a new or updated entry."""
        ...

    async def delete_entry(self, entry_id: str) -> None:
        """Remove the entry with *entry_id*."""
        ...


# ---------------------------------------------------------------------------
# Structured config data classes
# ---------------------------------------------------------------------------


@dataclass
class HomeAssistantConfig:
    """Connection parameters for the Home Assistant REST API."""

    url: str
    token: str
    timeout_s: float = 10.0
    #: Websocket URL when it is not ``<url>/api/websocket`` (Supervisor proxy).
    ws_url: str | None = None
    #: The Home Assistant this add-on runs in, reached through the Supervisor
    #: (no ``backends.homeassistant`` configured) — see ``config/yaml.py``.
    supervisor: bool = False


@dataclass
class MqttConfig:
    """Connection parameters for an MQTT broker."""

    host: str
    port: int = 1883
    username: str | None = None
    password: str | None = None


@dataclass
class OcppConfig:
    """The OCPP 1.6J central system wallboxes connect to (``backends.ocpp``)."""

    port: int = 9000
    host: str = "0.0.0.0"
    #: RFID tags a wallbox may start charging with; empty = every tag.
    allowed_tags: list[str] = field(default_factory=list)
    #: OCPP Security Profile 1 (HTTP Basic auth, user = charge point id).
    password: str | None = None


@dataclass
class BackendsConfig:
    """Connection parameters for all configured backends."""

    homeassistant: HomeAssistantConfig | None = None
    mqtt: MqttConfig | None = None
    ocpp: OcppConfig | None = None


@dataclass
class AppConfig:
    """Fully-parsed application configuration from the YAML file.

    ``devices`` holds validated ``DeviceSpec`` objects.  The raw dicts in
    ``tariffs`` and ``optimizer`` are validated by the relevant
    plugins / loaders — not here.
    """

    backends: BackendsConfig = field(default_factory=BackendsConfig)
    tariffs: dict[str, dict[str, Any]] = field(default_factory=dict)
    devices: dict[str, DeviceSpec] = field(default_factory=dict)
    forecasts: dict[str, dict[str, Any]] = field(default_factory=dict)
    optimizer: dict[str, Any] = field(default_factory=dict)
    controller: dict[str, Any] = field(default_factory=dict)
    server: dict[str, Any] = field(default_factory=dict)
    logging: dict[str, Any] = field(default_factory=dict)
    energy_dashboard: dict[str, Any] = field(default_factory=dict)
    alerts: dict[str, Any] = field(default_factory=dict)
    """Where alerts go and when they are raised (``core/health.py``,
    ``server/alert_channels.py``)."""
    appearance: dict[str, str] = field(default_factory=dict)
    household: dict[str, Any] = field(default_factory=dict)
    """The people of the household (``core/day_types.parse_people``)."""
    calendars: dict[str, Any] = field(default_factory=dict)
    """The Home Assistant calendars read into day types, and the rules
    (``core/calendar_source.parse_calendars``)."""
    habit_excludes: dict[str, list[Any]] = field(default_factory=dict)
    """Car id → the excluded periods of an older version's habits learning,
    still in the file (``config/yaml.pop_habit_excludes``)."""
    """The configured colour of each group (swatch names, ``core/appearance``);
    unknown names are left out."""
    """Import of the Home Assistant Energy dashboard's consumers
    (``loader/energy_dashboard.py``)."""
    default_tariff_id: str | None = None
    """The site's purchase tariff: that of the default meter
    (``core/tariff_resolution``).  What the planner, the status and the price
    chart price with, and every device that is not billed on another one."""
    feed_in_tariff_id: str | None = None
    """The grid connection's feed-in tariff: what every kWh fed in pays."""

    def tariff_resolution(self) -> TariffResolution:
        """Which tariffs each device is billed on (``core/tariff_resolution``)."""
        return TariffResolution(self.devices, self.tariffs, site_import=self.default_tariff_id,
                                feed_in=self.feed_in_tariff_id)

    def import_tariff_of(self, device_id: str | None) -> str | None:
        """The purchase tariff *device_id* is billed on."""
        return self.tariff_resolution().import_tariff_of(device_id)
