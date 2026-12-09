"""Support page API: anonymised (and by default encrypted) support bundles.

Routes::

    GET  /api/support          what a bundle can hold, defaults, version
    POST /api/support/preview  the bundle's files as they would be shared
    POST /api/support/bundle   the bundle file to download (zip)

The bundle is built from the app's own REST API (read in-process, never over
the network) and the in-memory log buffer; see ``nornwatt.support``.
"""

from __future__ import annotations

import gzip
import logging
import os
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from ..support import age, logbuffer
from ..support.anonymise import Anonymiser
from ..support.bundle import (
    DEFAULT_RECIPIENT,
    MAX_WINDOW,
    SECTION_IDS,
    SECTIONS,
    BundleRequest,
    DeviceInfo,
    SystemInfo,
    build_zip,
    collect,
    encrypt_bundle,
)
from ..version import version_info

if TYPE_CHECKING:
    from . import Application

_log = logging.getLogger(__name__)

ISSUE_URL = "https://github.com/CyberDNS/nornwatt/issues/new"
ISSUE_TEMPLATE = "bug_report.yml"
_LEVELS = {"DEBUG": logging.DEBUG, "INFO": logging.INFO, "WARNING": logging.WARNING,
           "ERROR": logging.ERROR}
# Text files are shown in full in the preview up to this size, then cut.
_PREVIEW_CHARS = 200_000


class BundleBody(BaseModel):
    start: datetime
    end: datetime
    sections: list[str] = Field(default_factory=lambda: list(SECTION_IDS))
    log_level: str = "INFO"
    placeholders: bool = True
    encrypt: bool = True
    category: str = ""
    what_happened: str = ""
    expected: str = ""


def install_type() -> str:
    """``addon``, ``docker`` or ``other``."""
    if os.environ.get("SUPERVISOR_TOKEN") or Path("/data/options.json").exists():
        return "addon"
    if Path("/.dockerenv").exists() or os.environ.get("container"):
        return "docker"
    return "other"


class _SecretTag(yaml.SafeLoader):
    """Reads ``!secret name`` as the text ``!secret name`` (never the value)."""


_SecretTag.add_constructor("!secret", lambda loader, node: f"!secret {loader.construct_scalar(node)}")


def _parse_config(text: str) -> Any:
    try:
        return yaml.load(text, Loader=_SecretTag)  # a SafeLoader
    except yaml.YAMLError:
        return None


def mount_support_api(api: FastAPI, app: Application) -> None:

    def _recipient() -> str:
        configured = str(app._cfg.server.get("support_recipient") or "").strip()
        return configured or DEFAULT_RECIPIENT

    def _request(body: BundleBody) -> BundleRequest:
        start = body.start if body.start.tzinfo else body.start.replace(tzinfo=UTC)
        end = body.end if body.end.tzinfo else body.end.replace(tzinfo=UTC)
        if end <= start:
            raise HTTPException(400, "the end of the time window must be after its start")
        if end - start > MAX_WINDOW:
            raise HTTPException(400, f"the time window is limited to {MAX_WINDOW.days} days")
        unknown = set(body.sections) - set(SECTION_IDS)
        if unknown:
            raise HTTPException(400, f"unknown sections: {sorted(unknown)}")
        level = _LEVELS.get(body.log_level.upper())
        if level is None:
            raise HTTPException(400, f"log_level must be one of {list(_LEVELS)}")
        return BundleRequest(
            start=start, end=end, sections=frozenset(body.sections), log_level=level,
            placeholders=body.placeholders,
            report={k: v for k, v in {
                "category": body.category, "what_happened": body.what_happened,
                "expected": body.expected,
            }.items() if v},
        )

    async def _build(body: BundleBody) -> tuple[BundleRequest, dict[str, bytes]]:
        request = _request(body)
        anonymiser = Anonymiser(placeholders=request.placeholders)
        anonymiser.add_secrets_file(app.config_path.parent / "secrets.yaml")
        for name in ("NORNWATT_API_TOKEN",):
            anonymiser.add_secret(os.environ.get(name))
        config_text = app.config_path.read_text() if app.config_path.exists() else ""
        config = _parse_config(config_text)
        if config is not None:
            anonymiser.learn_config(config)
        specs = app.running_devices()
        for spec in specs.values():
            if spec.category.value == "vehicle":
                anonymiser.add_vehicle(spec.id, spec.label)
            elif spec.label:
                anonymiser.add_label(spec.label)

        ha = app.ha_client()
        system = SystemInfo(
            version=version_info(),
            install_type=install_type(),
            python=platform.python_version(),
            platform=f"{sys.platform} {platform.machine()}",
            ha_version=ha.ha_version if ha is not None else None,
            configuration=app.configuration_state(),
        )
        resolution = app._cfg.tariff_resolution()
        devices = [
            DeviceInfo(
                id=spec.id, category=spec.category.value, type=spec.type,
                capabilities=sorted(c.value for c in spec.capabilities),
                control=app.effective_control(spec.id),
                metered_by=spec.metered_by, controlled_by=spec.controlled_by,
                included_in=spec.included_in, tariff=resolution.import_tariff_of(spec.id),
            )
            for spec in specs.values()
        ]
        buffer = logbuffer.get()
        lines = buffer.lines(request.start, request.end, request.log_level) if buffer else None

        transport = httpx.ASGITransport(app=api, client=("127.0.0.1", 0))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://nornwatt", timeout=120
        ) as client:
            async def fetch(path: str, params: dict[str, Any] | None) -> Any:
                try:
                    response = await client.get(path, params=params)
                except Exception:  # noqa: BLE001 — a bundle with a gap beats none
                    _log.warning("Support bundle: %s failed", path, exc_info=True)
                    return None
                if response.status_code != 200:
                    return None
                return response.json()

            files = await collect(
                request, fetch, anonymiser,
                system=system, devices=devices, config=config, log_lines=lines,
            )
        return request, files

    @api.get("/api/support")
    async def support_info() -> dict:
        """Sections a bundle can hold, the defaults and what goes into the issue."""
        buffer = logbuffer.get()
        oldest = buffer.oldest() if buffer else None
        return {
            "sections": [vars(s) for s in SECTIONS],
            "max_window_hours": MAX_WINDOW.total_seconds() / 3600,
            "log_levels": list(_LEVELS),
            "logs_since": oldest.isoformat() if oldest else None,
            "recipient": _recipient(),
            "version": version_info(),
            "install_type": install_type(),
            "issue_url": ISSUE_URL,
            "issue_template": ISSUE_TEMPLATE,
        }

    @api.post("/api/support/preview")
    async def support_preview(body: BundleBody) -> dict:
        """The files of the bundle, anonymised, as they would be shared."""
        _, files = await _build(body)
        out = []
        for name, content in files.items():
            decoded = None
            try:
                # Compressed files are shown unpacked: what is shared is their content.
                raw = gzip.decompress(content) if name.endswith(".gz") else content
                decoded = raw.decode()
            except (UnicodeDecodeError, OSError):
                pass
            out.append({
                "name": name, "size": len(content),
                # None: not text, shown by name and size only.
                "text": decoded[:_PREVIEW_CHARS] if decoded is not None else None,
                "truncated": decoded is not None and len(decoded) > _PREVIEW_CHARS,
            })
        return {"files": out, "size": sum(len(c) for c in files.values())}

    @api.post("/api/support/bundle")
    async def support_bundle(body: BundleBody) -> Response:
        """The bundle as a zip file: encrypted for the maintainers (default)
        or plain (anonymised either way)."""
        request, files = await _build(body)
        data = build_zip(files)
        stamp = request.end.astimezone(UTC).strftime("%Y%m%d-%H%M")
        name = f"nornwatt-support-{stamp}"
        if body.encrypt:
            try:
                data = encrypt_bundle(data, _recipient())
            except age.AgeError as exc:
                raise HTTPException(500, f"support_recipient is not a valid age key: {exc}") from exc
            name += "-encrypted"
        _log.info("Support bundle made (%s, %d bytes, %s)", name, len(data),
                  "encrypted" if body.encrypt else "not encrypted")
        return Response(
            content=data, media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{name}.zip"'},
        )

