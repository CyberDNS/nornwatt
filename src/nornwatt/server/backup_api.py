"""Backup & move: export the whole installation, import it into another one.

Routes::

    GET    /api/backup               versions, limits, a checked import waiting and
                                     the import applied last
    POST   /api/backup/export        {passphrase}: the encrypted export file
    POST   /api/backup/import        raw body = the export file, passphrase in the
                                     X-Backup-Passphrase header (URI-encoded):
                                     checked; 409 with the reasons when refused
    DELETE /api/backup/import        drop the checked import
    POST   /api/backup/import/apply  {confirmed_stopped: true}: restart into it

See ``nornwatt.backup``.  The passphrase is never logged or returned.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from .. import backup
from ..storage.sqlite import SCHEMA_VERSION
from ..support import age
from ..version import version_info
from .support_api import install_type

if TYPE_CHECKING:
    from . import Application

_log = logging.getLogger(__name__)

PASSPHRASE_HEADER = "X-Backup-Passphrase"


class ExportBody(BaseModel):
    passphrase: str


class ApplyBody(BaseModel):
    confirmed_stopped: bool = False


def mount_backup_api(api: FastAPI, app: Application) -> None:
    # One export or import at a time: each needs disk space of the database's size.
    busy = asyncio.Lock()

    def _db_path() -> Path:
        return app.db_path

    @api.get("/api/backup")
    async def backup_info() -> dict:
        return {
            "version": version_info()["version"],
            "schema_version": SCHEMA_VERSION,
            "install_type": install_type(),
            "min_passphrase": backup.MIN_PASSPHRASE,
            "extension": backup.EXTENSION,
            "pending": backup.pending_report(_db_path()),
            "last_import": backup.last_import(_db_path()),
            "restart_requested": app.restart_requested,
        }

    @api.post("/api/backup/export")
    async def backup_export(body: ExportBody) -> FileResponse:
        """The export file; it is made in the data folder and removed once sent."""
        try:
            backup.check_passphrase(body.passphrase)
        except backup.BackupError as exc:
            raise HTTPException(400, str(exc)) from None
        if busy.locked():
            raise HTTPException(409, "an export or import is already running")
        async with busy:
            storage = getattr(app, "_storage", None)
            path = await backup.build_export(
                app.config_path, _db_path(), body.passphrase,
                copy_db=storage.online_backup if storage is not None else None,
            )
        return FileResponse(
            path, media_type="application/octet-stream", filename=backup.export_name(),
            # Encrypted: compressing it again would only cost time.
            headers={"Content-Encoding": "identity", "Cache-Control": "no-store"},
            background=BackgroundTask(path.unlink, missing_ok=True),
        )

    @api.post("/api/backup/import")
    async def backup_import(request: Request) -> dict:
        """Check an uploaded export (streamed to disk, never held in memory)."""
        raw = request.headers.get(PASSPHRASE_HEADER)
        if not raw:
            raise HTTPException(400, "the passphrase of the export is missing")
        passphrase = unquote(raw)
        if busy.locked():
            raise HTTPException(409, "an export or import is already running")
        async with busy:
            db_path = _db_path()
            backup.discard_pending(db_path)
            work = backup.pending_dir(db_path)
            work.mkdir(parents=True)
            upload = work / f"{backup._TMP_PREFIX}upload{backup.EXTENSION}"
            size = 0
            try:
                with upload.open("wb") as out:
                    async for chunk in request.stream():
                        out.write(chunk)
                        size += len(chunk)
            except Exception:
                backup.discard_pending(db_path)
                raise
            if not size:
                backup.discard_pending(db_path)
                raise HTTPException(400, "the upload is empty")
            try:
                report = await asyncio.to_thread(backup.check_import, upload, passphrase, db_path)
            except (OSError, age.AgeError) as exc:
                raise HTTPException(500, f"the export could not be checked: {exc}") from None
        if not report.ok:
            raise HTTPException(409, report.to_dict())
        return report.to_dict()

    @api.delete("/api/backup/import")
    async def backup_import_discard() -> dict:
        if busy.locked():
            raise HTTPException(409, "an export or import is running")
        backup.discard_pending(_db_path())
        return {"pending": None}

    @api.post("/api/backup/import/apply")
    async def backup_import_apply(body: ApplyBody) -> dict:
        """Restart into the checked import (applied before anything starts)."""
        if not body.confirmed_stopped:
            raise HTTPException(
                400, "confirm that the installation the export comes from is stopped")
        if busy.locked():
            raise HTTPException(409, "an export or import is running")
        try:
            backup.confirm_pending(_db_path())
        except backup.BackupError as exc:
            raise HTTPException(409, str(exc)) from None
        app.request_restart()
        return {"restarting": True}
