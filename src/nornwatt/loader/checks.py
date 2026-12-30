"""Checking a configuration: the one place that says whether a file is valid.

A configuration is checked in two steps, and every caller uses these:

``load_checked``
    What the file itself says: YAML, sections, devices and their
    connections, and every plugin's settings.
``complete_config``
    What Nornwatt adds before it builds anything (the consumers of the Home
    Assistant Energy dashboard, the built-in baseline), checked the same way.

The start, a reload, a save from the UI and an import of a backup all go
through them, so a file that is accepted in one place is accepted in all.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config.yaml import YamlConfigLoader, colour_problems, holiday_problems
from ..core.config import AppConfig
from ..core.device_model import DeviceConfigError
from .baseline import ensure_baseline
from .device_loader import validate_plugins
from .energy_dashboard import DashboardStatus, import_energy_dashboard


def problems_of(exc: Exception) -> list[str]:
    """The config problems an exception stands for (one line each)."""
    errors = getattr(exc, "errors", None)
    if isinstance(errors, (list, tuple)) and errors:
        return [str(e) for e in errors]
    if isinstance(exc, DeviceConfigError):
        return ["invalid configuration"]
    return [str(exc) or type(exc).__name__]


def load_checked(config_path: Path, text: str) -> AppConfig:
    """Parse *text* as the content of *config_path* and check what it says.
    Raises ``DeviceConfigError`` (or another exception for problems outside
    ``devices:``)."""
    cfg = YamlConfigLoader(config_path).load_text(text)
    validate_plugins(cfg.devices, cfg.tariffs)
    return cfg


def complete_offline(cfg: AppConfig) -> str | None:
    """Add the built-in baseline to *cfg* and check the result; returns the
    baseline's id (None: a house without a meter has none)."""
    baseline_id = ensure_baseline(cfg)
    validate_plugins(cfg.devices, cfg.tariffs)
    return baseline_id


async def complete_config(
    cfg: AppConfig, ha_client: Any = None, data_dir: Path | None = None,
    dashboard: DashboardStatus | None = None,
) -> str | None:
    """Add what Nornwatt adds to a loaded configuration (Energy dashboard
    consumers when enabled and Home Assistant is there, then the baseline)
    and check the result; returns the baseline's id.  *dashboard*: told
    which copy of the Energy dashboard was used."""
    await import_energy_dashboard(cfg, ha_client, data_dir, dashboard)
    return complete_offline(cfg)


async def check_config_text(
    config_path: Path, text: str, ha_client: Any = None, data_dir: Path | None = None
) -> AppConfig:
    """Parse and fully check *text*, exactly as a start with it would.
    Raises on the first step that fails; changes nothing."""
    cfg = load_checked(config_path, text)
    await complete_config(cfg, ha_client, data_dir)
    return cfg


def file_problems(config_file: Path) -> list[str]:
    """Why *config_file* (with the ``secrets.yaml`` next to it) is not valid
    for this build, without Home Assistant; empty when it is (or there is
    none)."""
    if not config_file.exists():
        return []
    try:
        complete_offline(load_checked(config_file, config_file.read_text()))
    except Exception as exc:  # noqa: BLE001 — every problem is a reason to refuse
        return problems_of(exc)
    return []


def soft_problems(text: str) -> list[str]:
    """What loading ignores but saving reports: unknown colour names and
    unknown public holiday countries or regions."""
    return colour_problems(text) + holiday_problems(text)
