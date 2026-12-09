"""Which tariffs a device is billed on.

A tariff is a **purchase** (``direction: import``, the default) or a
**feed-in** tariff (``direction: export``).  Meters name the tariffs of the
devices behind them::

    devices:
      - id: grid
        category: meter
        import_tariff: household     # what a kWh drawn costs
        export_tariff: feed_in       # what a kWh fed in pays
      - id: house
        category: meter
        metered_by: grid
        default: true                # devices outside the metering tree
      - id: heat_pump_meter
        category: meter
        type: differential           # grid − house
        metered_by: grid
        import_tariff: heat_pump

A device's tariff is its own ``import_tariff`` / ``export_tariff`` (an
override, for special cases), else that of the nearest meter up its
``metered_by`` chain that names one, else that of the **default meter**
(``default: true``; without one the grid connection meter) and its chain.
Without any meter naming one: the first tariff of that direction.

``site_import_tariff`` (the default meter's purchase tariff) is what the
planner, the status and the price chart price with; ``feed_in_tariff`` (the
grid connection's feed-in tariff) is the price of every kWh fed in.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from .device_model import DeviceCategory, DeviceSpec

IMPORT = "import"
EXPORT = "export"
DIRECTIONS = (IMPORT, EXPORT)

Direction = Literal["import", "export"]


def tariff_direction(cfg: Any) -> str:
    """``import`` or ``export`` of one tariff's configuration."""
    if isinstance(cfg, Mapping) and cfg.get("direction") == EXPORT:
        return EXPORT
    return IMPORT


def tariff_ids(tariffs: Mapping[str, Any] | None, direction: str) -> list[str]:
    """The ids of the tariffs of *direction*, in config order."""
    return [t for t, cfg in (tariffs or {}).items() if tariff_direction(cfg) == direction]


def _attr(direction: str) -> str:
    return "import_tariff" if direction == IMPORT else "export_tariff"


class TariffResolution:
    """The tariffs of every device of one configuration."""

    def __init__(
        self,
        devices: Mapping[str, DeviceSpec],
        tariffs: Mapping[str, Any] | None,
        *,
        site_import: str | None = None,
        feed_in: str | None = None,
    ) -> None:
        """*site_import* / *feed_in*: what a device is billed on when no meter
        names a tariff (default: the first tariff of that direction)."""
        self._devices = devices
        self._tariffs = dict(tariffs or {})
        self._fallback = {IMPORT: site_import, EXPORT: feed_in}
        meters = [s for s in devices.values() if s.category is DeviceCategory.METER]
        self.grid_meter_id: str | None = next(
            (s.id for s in meters if s.metered_by is None), None)
        self.default_meter_id: str | None = next(
            (s.id for s in meters if s.default), self.grid_meter_id)

    def _chain(self, device_id: str | None) -> list[str]:
        """*device_id* and the meters up its ``metered_by`` chain."""
        out: list[str] = []
        cur = device_id
        while cur is not None and cur not in out and cur in self._devices:
            out.append(cur)
            cur = self._devices[cur].metered_by
        return out

    def _resolve(self, device_id: str | None, direction: str) -> str | None:
        attr = _attr(direction)
        for chain in (self._chain(device_id), self._chain(self.default_meter_id)):
            for did in chain:
                tariff_id = getattr(self._devices[did], attr)
                if tariff_id:
                    return tariff_id
        return self._fallback[direction] or next(iter(tariff_ids(self._tariffs, direction)), None)

    def import_tariff_of(self, device_id: str | None) -> str | None:
        """The purchase tariff *device_id* is billed on (``None``: the site's)."""
        return self._resolve(device_id, IMPORT)

    def export_tariff_of(self, device_id: str | None) -> str | None:
        """The feed-in tariff of *device_id* (``None``: the site's)."""
        return self._resolve(device_id, EXPORT)

    def tariff_of(self, device_id: str | None, direction: str) -> str | None:
        return self._resolve(device_id, direction)

    @property
    def site_import_tariff(self) -> str | None:
        """The default meter's purchase tariff: what the planner prices with."""
        return self._resolve(self.default_meter_id, IMPORT)

    @property
    def feed_in_tariff(self) -> str | None:
        """The grid connection's feed-in tariff: the price of every kWh fed in."""
        return self._resolve(self.grid_meter_id, EXPORT)


def import_tariff_of(
    devices: Mapping[str, DeviceSpec], tariffs: Mapping[str, Any] | None, device_id: str | None,
) -> str | None:
    """Shortcut for ``TariffResolution(devices, tariffs).import_tariff_of(device_id)``."""
    return TariffResolution(devices, tariffs).import_tariff_of(device_id)
