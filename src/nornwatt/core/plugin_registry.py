"""PluginRegistry — maps type-name strings to factory callables.

All device and tariff plugin types register themselves here.
The device loader calls the registry without knowing anything about
specific plugin implementations.

Build context
-------------
Every factory receives a ``BuildContext`` with all infrastructure objects
needed to construct a device or tariff:

    ctx.backends        — parsed BackendsConfig (host, port, tokens)
    ctx.ha_client       — HAClient (or None)
    ctx.modbus_pool     — shared ModbusConnectionPool, created on first use
    ctx.device_registry — populated DeviceRegistry (set in second pass,
                          available only for deferred factory types)
    ctx.data_dir        — writable directory for persistent plugin state
                          (e.g. fitted forecast models), or None

Device plugin metadata
----------------------
``register_device`` also declares what a plugin type can be used for, so the
loader can check the ``devices:`` section at startup:

``categories``  device categories the plugin can serve (empty = any).
``provides``    capabilities the plugin always provides natively, from its
                own settings (e.g. an openWB chargepoint has ``power_w``).
``bindable``    capabilities that can be bound in the device's
                ``capabilities:`` config (e.g. ``{entity: sensor.…}`` for
                Home Assistant backed plugins).
``settings``    the plugin's own settings (host, profile, …) as
                ``ParamSpec``s.  ``None`` = not declared (anything goes);
                otherwise unknown, missing and ill-typed settings are config
                errors, and the config UI builds its form from them.
``binding``     the keys a capability binding of this plugin accepts
                (default: ``entity``).
``bindings``    per capability, when its binding accepts other keys than
                ``binding`` (e.g. ``import_entity`` only for power).

Tariff and forecast plugins declare their ``settings`` the same way
(``register_tariff`` / ``register_forecast``); ``core/config_schema`` checks
the ``tariffs:`` / ``forecasts:`` sections and the devices' ``forecast:``
against them.

``online``      the online services a configured instance contacts, and what
                it sends them (``core/online_services``); ``home_network``:
                the plugin contacts only devices in the home network.  A
                plugin that makes outbound requests declares one of them
                (``tests/nornwatt/test_online_services.py``).  Tariffs and forecasts
                the same.

``source``      where the plugin's values come from: ``homeassistant``
                (entities of Home Assistant), ``native`` (the device itself:
                Modbus, MQTT, HTTP, OCPP, a vendor API), ``virtual`` (no
                hardware, e.g. a consumer known only by its forecast) or
                ``derived`` (computed from other devices).  Code outside the
                plugins asks ``registry.source_of(type)`` instead of looking
                at the type name.

What a factory does when it cannot build
----------------------------------------
A factory returns the built object.  When something it needs is not there (a
backend that is not configured, a device it builds on that was not built) it
raises ``PluginUnavailable(reason)``: the registry logs ``<reason> —
skipping`` and the entry is left out.  A mistake in the entry's own settings
is a ``DeviceConfigError`` (``core/device_model``), which stops the start.

Shared connections
------------------
Plugins that share one connection between devices (an MQTT bridge per
broker, an API client per account, a Modbus TCP connection per gateway) keep
it in a ``SharedPool``.  When the configuration is reloaded at runtime,
connections that are still used are kept and the others are stopped
(``begin_build`` / ``sweep``); ``stop_all`` stops every one when the
application stops.

Deferred factories
------------------
Some devices (e.g. ``differential``) depend on other devices having been
built first.  Register them with ``deferred=True``; the loader collects them
in a second pass after the registry has been fully populated.
"""

from __future__ import annotations

import logging
import weakref
from collections.abc import Awaitable, Callable, Hashable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from .config import BackendsConfig
from .device_model import Capability, DeviceCategory, ParamSpec, humanize, specs_to_dict

if TYPE_CHECKING:
    from ..plugins._homeassistant.client import HAClient
    from ..plugins._modbus.client import ModbusConnectionPool
    from .online_services import OnlineDeclaration
    from .registry import DeviceRegistry

_log = logging.getLogger(__name__)

PluginSource = Literal["homeassistant", "native", "virtual", "derived"]
"""Where a device plugin's values come from (see the module docstring)."""


class PluginUnavailable(RuntimeError):  # noqa: N818 — a state, not an error in the code
    """A factory cannot build its entry: something it needs is not there.

    *reason* is a full sentence for the log (``Device 'x' (type) requires
    …``).  The registry logs it and leaves the entry out; with ``fatal=True``
    it is raised on to the caller instead (a charger that silently is not
    there would be worse than not starting).
    """

    def __init__(self, reason: str, *, fatal: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.fatal = fatal


# Factory type aliases:  (entity_id, cfg_dict, ctx) -> built object | None
DeviceFactory = Callable[[str, dict[str, Any], "BuildContext"], Any]
TariffFactory = Callable[[str, dict[str, Any], "BuildContext"], Any]
ForecastFactory = Callable[[str, dict[str, Any], "BuildContext"], Any]


@dataclass(frozen=True)
class DevicePluginInfo:
    """What a device plugin type can be used for (see module docstring)."""

    type_name: str
    factory: DeviceFactory
    deferred: bool = False
    categories: frozenset[DeviceCategory] = frozenset()
    provides: frozenset[Capability] = frozenset()
    bindable: frozenset[Capability] = frozenset()
    settings: Mapping[str, ParamSpec] | None = None
    binding: Mapping[str, ParamSpec] = field(default_factory=dict)
    bindings: Mapping[Capability, Mapping[str, ParamSpec]] = field(default_factory=dict)
    title: str = ""
    """Display name (default: the type name, humanized)."""
    description: str = ""
    legacy: bool = False
    """Old name of another type: still accepted, not offered for new devices."""
    source: PluginSource = "native"
    """Where the values come from (see the module docstring)."""
    online: OnlineDeclaration | None = None
    """The online services a configured instance contacts (module docstring)."""
    home_network: bool = False
    """It contacts only devices in the home network."""

    def binding_for(self, capability: Capability) -> Mapping[str, ParamSpec]:
        """The keys a binding of *capability* accepts."""
        return self.bindings.get(capability, self.binding)

    def to_dict(self) -> dict[str, Any]:
        """JSON form for the config UI (``GET /api/config/schema``)."""
        return {
            "type": self.type_name,
            "title": self.title or humanize(self.type_name),
            "description": self.description,
            "categories": sorted(c.value for c in self.categories),
            "provides": sorted(c.value for c in self.provides),
            "bindable": sorted(c.value for c in self.bindable),
            "settings": (
                None if self.settings is None
                else specs_to_dict(self.settings)
            ),
            "binding": specs_to_dict(self.binding),
            "bindings": {
                cap.value: specs_to_dict(specs)
                for cap, specs in sorted(self.bindings.items(), key=lambda i: i[0].value)
            },
            "legacy": self.legacy,
        }


@dataclass(frozen=True)
class ServicePluginInfo:
    """Metadata of a tariff or forecast plugin."""

    type_name: str
    settings: Mapping[str, ParamSpec] | None = None
    """``None`` = not declared (anything goes)."""
    description: str = ""
    scopes: tuple[str, ...] = ()
    title: str = ""
    validator: Callable[[Mapping[str, Any]], list[str]] | None = None
    """Checks of the whole entry beyond its single settings (e.g. overlapping
    time windows); returns the problems.  Only run when the settings are valid."""
    directions: tuple[str, ...] = ()
    """Tariffs: ``import`` (purchase) and / or ``export`` (feed-in)."""
    currency_problem: Callable[[str], str | None] | None = None
    """For a plugin whose prices come in one currency only: why it cannot be
    used in an installation with the given currency (None: it can).  Prices
    are never converted; the loader reports it as a config problem."""
    online: OnlineDeclaration | None = None
    """The online services a configured instance contacts (module docstring)."""
    home_network: bool = False
    """It contacts only devices in the home network."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type_name,
            "title": self.title or humanize(self.type_name),
            "description": self.description,
            "scopes": list(self.scopes),
            "directions": list(self.directions),
            "settings": (
                None if self.settings is None else specs_to_dict(self.settings)
            ),
        }


#: Binding keys of a plugin that binds capabilities to Home Assistant entities.
ENTITY_BINDING: Mapping[str, ParamSpec] = {
    "entity": ParamSpec(str, required=True, entity=True, label="Entity",
                        description="Home Assistant entity this value is read from"),
}


class SharedPool[K: Hashable, V]:
    """Connections shared between devices, keyed by their connection parameters.

    ``get`` returns the existing connection for *key* or creates it.  Around a
    rebuild of all devices call ``begin_build()`` first and ``sweep()``
    afterwards: every connection not asked for in between is stopped.
    ``stop_all()`` stops every connection (the application stops).  All three
    act on every pool that exists; a pool nobody holds any more is forgotten.
    """

    _pools: ClassVar[weakref.WeakSet[SharedPool[Any, Any]]] = weakref.WeakSet()

    def __init__(self, stop: Callable[[V], Awaitable[None]]) -> None:
        self._items: dict[K, V] = {}
        self._used: set[K] = set()
        self._stop = stop
        SharedPool._pools.add(self)

    def get(self, key: K, factory: Callable[[], V]) -> V:
        self._used.add(key)
        item = self._items.get(key)
        if item is None:
            item = self._items[key] = factory()
        return item

    def items(self) -> list[V]:
        """The connections that exist now."""
        return list(self._items.values())

    async def _stop_keys(self, keys: list[K]) -> None:
        for key in keys:
            item = self._items.pop(key)
            try:
                await self._stop(item)
            except Exception as exc:  # noqa: BLE001
                _log.warning("Could not stop unused connection %r: %s", key, exc)

    @classmethod
    def begin_build(cls) -> None:
        for pool in list(cls._pools):
            pool._used.clear()

    @classmethod
    async def sweep(cls) -> None:
        """Stop the connections nobody asked for since ``begin_build``."""
        for pool in list(cls._pools):
            await pool._stop_keys([k for k in pool._items if k not in pool._used])

    @classmethod
    async def stop_all(cls) -> None:
        """Stop every connection of every pool; a later ``get`` makes a new one."""
        for pool in list(cls._pools):
            await pool._stop_keys(list(pool._items))
            pool._used.clear()


@dataclass
class BuildContext:
    """Carries all infrastructure objects into plugin factory functions."""

    backends: BackendsConfig
    ha_client: HAClient | None = None
    modbus_pool: ModbusConnectionPool | None = None   # created on first use
    device_registry: DeviceRegistry | None = None     # deferred pass only
    data_dir: Path | None = None  # writable directory for plugin state (or None)
    storage: Any = None          # Nornwatt's own history (SqliteStorageBackend | None)
    tariffs: dict[str, Any] = field(default_factory=dict)
    """Tariffs built so far (a tariff built on another one finds it here)."""


class PluginRegistry:
    """Registry of device and tariff factory functions, keyed by type name."""

    def __init__(self) -> None:
        self._device: dict[str, DevicePluginInfo] = {}
        self._param_defaults: dict[str, Callable[[Mapping[str, Any]], Mapping[str, Any]]] = {}
        self._checks: dict[str, Callable[[str, dict[str, Any]], list[str]]] = {}
        self._tariff: dict[str, TariffFactory] = {}
        self._forecast: dict[str, ForecastFactory] = {}
        self._tariff_info: dict[str, ServicePluginInfo] = {}
        self._forecast_info: dict[str, ServicePluginInfo] = {}

    def register_device(
        self,
        type_name: str,
        factory: DeviceFactory,
        *,
        deferred: bool = False,
        categories: frozenset[DeviceCategory] | set[DeviceCategory] = frozenset(),
        provides: frozenset[Capability] | set[Capability] = frozenset(),
        bindable: frozenset[Capability] | set[Capability] = frozenset(),
        settings: Mapping[str, ParamSpec] | None = None,
        binding: Mapping[str, ParamSpec] | None = None,
        bindings: Mapping[Capability, Mapping[str, ParamSpec]] | None = None,
        title: str = "",
        description: str = "",
        legacy: bool = False,
        source: PluginSource = "native",
        param_defaults: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
        check: Callable[[str, dict[str, Any]], list[str]] | None = None,
        online: OnlineDeclaration | None = None,
        home_network: bool = False,
    ) -> None:
        """Register *factory* for devices with ``type: <type_name>``.

        Parameters
        ----------
        deferred:
            When ``True`` the factory will be called in the second pass,
            after all non-deferred devices have been built and added to
            ``BuildContext.device_registry``.
        categories, provides, bindable, settings, binding, bindings:
            Plugin metadata, see the module docstring.
        legacy:
            An old type name kept for existing configs.
        source:
            Where the plugin's values come from (module docstring).
        check:
            ``check(device_id, cfg) -> problems``: what is wrong with a device
            entry beyond what its settings and bindings declare (a missing
            binding the control needs, modes that contradict each other).
            The same problems the factory raises as ``DeviceConfigError``,
            found without building, so a save reports them (``check_device``).
        param_defaults:
            Model parameters this device's hardware is known for, from its
            flat config (``DeviceSpec.plugin_config()``); used where the
            configuration leaves them out (see ``param_defaults()``).
        """
        if param_defaults is not None:
            self._param_defaults[type_name] = param_defaults
        if check is not None:
            self._checks[type_name] = check
        self._device[type_name] = DevicePluginInfo(
            type_name=type_name,
            factory=factory,
            deferred=deferred,
            categories=frozenset(categories),
            provides=frozenset(provides),
            bindable=frozenset(bindable),
            settings=settings,
            binding=dict(binding) if binding is not None else (
                dict(ENTITY_BINDING) if bindable else {}
            ),
            bindings={cap: dict(specs) for cap, specs in (bindings or {}).items()},
            title=title,
            description=description,
            legacy=legacy,
            source=source,
            online=online,
            home_network=home_network,
        )

    def device_infos(self) -> list[DevicePluginInfo]:
        """Metadata of every device plugin, sorted by type name."""
        return [self._device[name] for name in sorted(self._device)]

    def device_info(self, type_name: str) -> DevicePluginInfo | None:
        """Metadata of the device plugin *type_name*, or None if unknown."""
        return self._device.get(type_name)

    def source_of(self, type_name: str | None) -> PluginSource | None:
        """Where the values of devices of *type_name* come from; None for an
        unknown type."""
        info = self._device.get(type_name or "")
        return info.source if info is not None else None

    def check_device(self, device_id: str, cfg: dict[str, Any]) -> list[str]:
        """The problems the plugin of *cfg* finds in a device entry (see
        ``register_device(check=…)``); empty when it has no check."""
        check = self._checks.get(cfg.get("type", ""))
        return list(check(device_id, cfg)) if check is not None else []

    def param_defaults(self, type_name: str, cfg: Mapping[str, Any]) -> Mapping[str, Any]:
        """Model parameters the plugin *type_name* knows for the device
        configured as *cfg* (e.g. the measured efficiency of a Modbus
        profile's inverter); empty when it knows none."""
        fn = self._param_defaults.get(type_name)
        if fn is None:
            return {}
        try:
            return fn(cfg)
        except Exception as exc:  # noqa: BLE001
            _log.warning("Device type %r: no parameter defaults — %s", type_name, exc)
            return {}

    def device_types(self) -> list[str]:
        """All registered device plugin type names."""
        return sorted(self._device)

    def register_tariff(
        self,
        type_name: str,
        factory: TariffFactory,
        *,
        settings: Mapping[str, ParamSpec] | None = None,
        description: str = "",
        title: str = "",
        validator: Callable[[Mapping[str, Any]], list[str]] | None = None,
        directions: tuple[str, ...] = ("import",),
        currency_problem: Callable[[str], str | None] | None = None,
        online: OnlineDeclaration | None = None,
        home_network: bool = False,
    ) -> None:
        """Register *factory* for tariffs with ``type: <type_name>``.

        *directions*: what the type can be — ``import`` (a purchase tariff)
        and / or ``export`` (a feed-in tariff).  Settings for one direction
        only say so with ``when={"direction": …}``.  *currency_problem*: see
        ``ServicePluginInfo``.
        """
        self._tariff[type_name] = factory
        self._tariff_info[type_name] = ServicePluginInfo(
            type_name, settings, description, title=title, validator=validator,
            directions=tuple(directions), currency_problem=currency_problem,
            online=online, home_network=home_network,
        )

    def register_forecast(
        self,
        type_name: str,
        factory: ForecastFactory,
        *,
        settings: Mapping[str, ParamSpec] | None = None,
        description: str = "",
        scopes: tuple[str, ...] = ("system", "device"),
        title: str = "",
        currency_problem: Callable[[str], str | None] | None = None,
        online: OnlineDeclaration | None = None,
        home_network: bool = False,
    ) -> None:
        """Register *factory* for forecast providers with ``type: <type_name>``.

        *scopes*: where it can be used — ``"system"`` (the top-level
        ``forecasts:`` section, e.g. PV generation) and / or ``"device"``
        (a consumer's ``forecast:``).  *currency_problem*: see
        ``ServicePluginInfo``.
        """
        self._forecast[type_name] = factory
        self._forecast_info[type_name] = ServicePluginInfo(
            type_name, settings, description, tuple(scopes), title,
            currency_problem=currency_problem, online=online, home_network=home_network,
        )

    def tariff_infos(self) -> list[ServicePluginInfo]:
        return [self._tariff_info[name] for name in sorted(self._tariff_info)]

    def forecast_infos(self) -> list[ServicePluginInfo]:
        return [self._forecast_info[name] for name in sorted(self._forecast_info)]

    def tariff_info(self, type_name: str) -> ServicePluginInfo | None:
        return self._tariff_info.get(type_name)

    def forecast_info(self, type_name: str) -> ServicePluginInfo | None:
        return self._forecast_info.get(type_name)

    def is_deferred(self, type_name: str) -> bool:
        """Return ``True`` when the given device type requires a second pass."""
        entry = self._device.get(type_name)
        return entry.deferred if entry else False

    def build_device(
        self, device_id: str, cfg: dict[str, Any], ctx: BuildContext
    ) -> Any:
        type_name = cfg.get("type", "")
        entry = self._device.get(type_name)
        if entry is None:
            _log.warning(
                "No device factory registered for type %r — skipping %r",
                type_name, device_id,
            )
            return None
        return _build(entry.factory, device_id, cfg, ctx)

    def build_tariff(
        self, tariff_id: str, cfg: dict[str, Any], ctx: BuildContext
    ) -> Any:
        type_name = cfg.get("type", "")
        factory = self._tariff.get(type_name)
        if factory is None:
            _log.warning(
                "No tariff factory registered for type %r — skipping %r",
                type_name, tariff_id,
            )
            return None
        return _build(factory, tariff_id, cfg, ctx)

    def build_forecast(
        self, forecast_id: str, cfg: dict[str, Any], ctx: BuildContext
    ) -> Any:
        type_name = cfg.get("type", "")
        factory = self._forecast.get(type_name)
        if factory is None:
            _log.warning(
                "No forecast factory registered for type %r — skipping %r",
                type_name, forecast_id,
            )
            return None
        return _build(factory, forecast_id, cfg, ctx)


def _build(factory: Callable[[str, dict[str, Any], BuildContext], Any],
           item_id: str, cfg: dict[str, Any], ctx: BuildContext) -> Any:
    """Call *factory*; an entry that is unavailable is logged and left out."""
    try:
        return factory(item_id, cfg, ctx)
    except PluginUnavailable as exc:
        if exc.fatal:
            raise
        _log.warning("%s — skipping", exc.reason)
        return None
