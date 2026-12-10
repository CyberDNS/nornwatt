"""Export an installation into one encrypted file and import it into another.

Moves a Nornwatt (with its configuration, secrets and all stored data) to
another Home Assistant add-on channel (dev, edge, stable) or another machine.

The file (``nornwatt-<version>-<YYYYMMDD-HHMM>.nwbackup``) is a zip, always
encrypted with a passphrase in the age format (``age -d`` opens it too)::

    manifest.json        format, versions, time, sha256 and size of every file
    config/config.yaml
    config/secrets.yaml
    data/nornwatt.db     an SQLite online backup, never a copy of the live file
    data/<other files>   learned models, caches: everything else in the data folder

An import is checked completely before anything is touched (``check_import``):
it is refused when the file does not decrypt or is damaged, when its database
schema is newer than this build reads (``storage.sqlite.SCHEMA_VERSION``) or
when its configuration does not validate here.  A checked import waits in
``<data>/import-pending/``; once the user confirms, the app restarts and
``apply_pending_import`` (before anything opens the database) moves the
current files to ``<data>/pre-import/`` and the imported ones into place.

The passphrase and the secrets are never logged.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from .config.yaml import YamlConfigLoader
from .loader.baseline import ensure_baseline
from .loader.device_loader import validate_plugins
from .storage.sqlite import SCHEMA_VERSION, online_backup
from .support import age
from .version import version_info

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_log = logging.getLogger(__name__)

FORMAT = 1
EXTENSION = ".nwbackup"
MIN_PASSPHRASE = 8
PENDING_DIR = "import-pending"
PREVIOUS_DIR = "pre-import"
# In PENDING_DIR: written once the user confirmed; only then is it applied.
_APPLY_MARKER = "apply"
_REPORT = "report.json"
_APPLIED = "imported.json"  # in pre-import/: what replaced it
_TMP_PREFIX = ".nwbackup-"

_MANIFEST = "manifest.json"
_CONFIG_FILES = ("config.yaml", "secrets.yaml")
_DB_ARC = "data/nornwatt.db"
_DB_SUFFIXES = ("", "-wal", "-shm", "-journal")
# Files in the data folder that belong to the add-on or to SQLite, not to
# Nornwatt's state (the Supervisor writes options.json).
_SKIP_TOP = {"options.json", PENDING_DIR, PREVIOUS_DIR}
_SKIP_SUFFIXES = (".db", ".db-wal", ".db-shm", ".db-journal", ".tmp", ".part")


class BackupError(Exception):
    """An export or import that cannot be done; the message is for the user."""


@dataclass
class Report:
    """What ``check_import`` found: refused when ``errors`` is not empty."""

    errors: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    source_version: str | None = None
    target_version: str = ""
    source_schema: int | None = None
    target_schema: int = SCHEMA_VERSION
    created_at: str | None = None
    files: int = 0
    size: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "errors": self.errors, "notices": self.notices,
            "source_version": self.source_version, "target_version": self.target_version,
            "source_schema": self.source_schema, "target_schema": self.target_schema,
            "created_at": self.created_at, "files": self.files, "size": self.size,
        }


# ── versions ─────────────────────────────────────────────────────────────────

_VERSION_RE = re.compile(r"^(\d+(?:\.\d+)*)(?:-([a-z]+)(?:\.(\d+))?)?(?:\+.*)?$")


def version_key(label: str | None) -> tuple | None:
    """A sort key for a version label (``0.2.0``, ``0.2.1-dev.20261129153012``,
    ``0.2.0-dev+1a2b3c4``), or None when it cannot be compared.  A dev build of
    a version comes before its release."""
    match = _VERSION_RE.match((label or "").strip())
    if match is None:
        return None
    release = tuple(int(p) for p in match.group(1).split("."))
    release += (0,) * (4 - len(release))
    if match.group(2) is None:
        return (release, 1, 0)
    return (release, 0, int(match.group(3) or 0))


def _this_version() -> str:
    return str(version_info()["version"])


# ── files ────────────────────────────────────────────────────────────────────

def _db_files(db_path: Path) -> list[Path]:
    return [db_path.with_name(db_path.name + suffix) for suffix in _DB_SUFFIXES]


def data_files(data_dir: Path, db_path: Path, config_dir: Path | None = None) -> Iterator[Path]:
    """The state files in *data_dir* that go into an export, besides the
    database: learned models, caches, imported history (any file a plugin
    writes there)."""
    if not data_dir.is_dir():
        return
    skip = set(_db_files(db_path))
    if config_dir is not None:
        skip |= {config_dir / name for name in _CONFIG_FILES}
    for root, dirs, files in os.walk(data_dir):
        here = Path(root)
        if here == data_dir:
            dirs[:] = [d for d in dirs if d not in _SKIP_TOP]
        dirs[:] = [d for d in dirs if not d.startswith(_TMP_PREFIX)]
        for name in sorted(files):
            path = here / name
            if (path in skip or path.is_symlink() or name.startswith(_TMP_PREFIX)
                    or name.endswith(_SKIP_SUFFIXES)
                    or (here == data_dir and name in _SKIP_TOP)):
                continue
            yield path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _safe_arcname(name: str) -> PurePosixPath | None:
    """*name* when it is a plain relative path under ``config/`` or ``data/``."""
    path = PurePosixPath(name)
    if (path.is_absolute() or "\\" in name or any(p in ("", ".", "..") for p in path.parts)
            or len(path.parts) < 2):
        return None
    if path.parts[0] == "config":
        return path if len(path.parts) == 2 and path.name in _CONFIG_FILES else None
    if path.parts[0] == "data":
        return path
    return None


# ── export ───────────────────────────────────────────────────────────────────

def export_name(now: datetime | None = None) -> str:
    stamp = (now or datetime.now(UTC)).astimezone().strftime("%Y%m%d-%H%M")
    label = re.sub(r"[^A-Za-z0-9.+-]", "_", _this_version())
    return f"nornwatt-{label}-{stamp}{EXTENSION}"


def check_passphrase(passphrase: str | None) -> str:
    if not passphrase or len(passphrase) < MIN_PASSPHRASE:
        raise BackupError(f"the passphrase must have at least {MIN_PASSPHRASE} characters")
    return passphrase


async def build_export(
    config_path: Path,
    db_path: Path,
    passphrase: str,
    *,
    copy_db: Callable[[Path], Awaitable[None]] | None = None,
    work_factor: int | None = None,
) -> Path:
    """The encrypted export file, in the data folder (the caller removes it
    once sent).  *copy_db* writes a consistent copy of the database to the
    given path (the running app's ``storage.online_backup``); without it the
    database file is copied with SQLite's online backup directly."""
    check_passphrase(passphrase)
    data_dir = db_path.parent
    data_dir.mkdir(parents=True, exist_ok=True)
    stem = data_dir / f"{_TMP_PREFIX}{os.getpid()}-{os.urandom(4).hex()}"
    db_copy, plain, encrypted = (stem.with_suffix(s) for s in (".db.part", ".zip.part", EXTENSION))
    try:
        if db_path.exists():
            if copy_db is not None:
                await copy_db(db_copy)
            else:
                await asyncio.to_thread(online_backup, db_path, db_copy)
        await asyncio.to_thread(
            _write_zip, plain, config_path, db_path, db_copy if db_copy.exists() else None)
        await asyncio.to_thread(age.encrypt_file, plain, encrypted, passphrase,
                                work_factor=work_factor or age.SCRYPT_WORK_FACTOR)
    except BaseException:
        encrypted.unlink(missing_ok=True)
        raise
    finally:
        db_copy.unlink(missing_ok=True)
        plain.unlink(missing_ok=True)
    _log.info("Export made (%d bytes)", encrypted.stat().st_size)
    return encrypted


def _write_zip(dest: Path, config_path: Path, db_path: Path, db_copy: Path | None) -> None:
    config_dir = config_path.parent
    entries: list[tuple[str, Path]] = []
    for name in _CONFIG_FILES:
        path = config_dir / name
        if path.is_file():
            entries.append((f"config/{name}", path))
    schema = None
    if db_copy is not None:
        entries.append((_DB_ARC, db_copy))
        schema = _user_version(db_copy)
    data_dir = db_path.parent
    for path in data_files(data_dir, db_path, config_dir):
        entries.append(("data/" + path.relative_to(data_dir).as_posix(), path))

    files: dict[str, dict[str, Any]] = {}
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for arcname, path in entries:
            try:
                files[arcname] = {"sha256": _sha256(path), "size": path.stat().st_size}
                zf.write(path, arcname)
            except FileNotFoundError:  # a cache replaced while we read
                files.pop(arcname, None)
        info = version_info()
        manifest = {
            "format": FORMAT,
            "nornwatt_version": info["version"],
            "release": info["release"],
            "schema_version": schema,
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "files": files,
        }
        zf.writestr(_MANIFEST, json.dumps(manifest, indent=2))


def _user_version(db: Path) -> int:
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


# ── import: check ────────────────────────────────────────────────────────────

def pending_dir(db_path: Path) -> Path:
    return db_path.parent / PENDING_DIR


def discard_pending(db_path: Path) -> None:
    shutil.rmtree(pending_dir(db_path), ignore_errors=True)


def check_import(upload: Path, passphrase: str, db_path: Path) -> Report:
    """Check the export file *upload*; when it can be imported, its files wait
    in ``<data>/import-pending/files`` (``apply_pending_import`` uses them
    after ``confirm_pending``).  A refused import leaves nothing behind.

    *upload* is removed either way.  Everything else outside the pending
    folder stays untouched."""
    work = pending_dir(db_path)
    report = Report(target_version=_this_version())
    try:
        report = _check(upload, passphrase, work, report)
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise
    finally:
        upload.unlink(missing_ok=True)
    if not report.ok:
        shutil.rmtree(work, ignore_errors=True)
        _log.info("Import refused: %s", " ".join(report.errors))
    else:
        (work / _REPORT).write_text(json.dumps(report.to_dict()))
        _log.info("Import checked: from Nornwatt %s, %d files, %d bytes",
                  report.source_version, report.files, report.size)
    return report


def _check(upload: Path, passphrase: str, work: Path, report: Report) -> Report:
    files_dir = work / "files"
    if files_dir.exists():
        shutil.rmtree(files_dir)
    files_dir.mkdir(parents=True)
    plain = work / f"{_TMP_PREFIX}import.zip"
    try:
        age.decrypt_file(upload, plain, passphrase)
    except age.AgeError as exc:
        plain.unlink(missing_ok=True)
        reason = "wrong passphrase" if "passphrase" in str(exc) else str(exc)
        report.errors.append(
            f"The file could not be decrypted ({reason}). Is it a Nornwatt export, "
            "and is the passphrase the one it was made with?")
        return report
    except OSError as exc:
        plain.unlink(missing_ok=True)
        report.errors.append(f"The file could not be read: {exc.strerror or exc}")
        return report
    upload.unlink(missing_ok=True)  # space: the decrypted copy replaces it
    try:
        manifest = _extract(plain, files_dir, report)
    finally:
        plain.unlink(missing_ok=True)
    if manifest is None:
        return report

    report.source_version = str(manifest.get("nornwatt_version") or "") or None
    report.created_at = manifest.get("created_at")
    source_key = version_key(report.source_version)
    target_key = version_key(report.target_version)
    source_newer = source_key is not None and target_key is not None and source_key > target_key
    made_by = f"Nornwatt {report.source_version or '(unknown version)'}"

    db = files_dir / _DB_ARC
    if db.exists():
        try:
            schema = _user_version(db)
            report.source_schema = schema
            if schema > SCHEMA_VERSION:
                into = (f"{report.source_version} or newer" if source_newer
                        else "the version that made it or a newer one")
                report.errors.append(
                    f"This export was made by {made_by}, which stores data this version "
                    f"({report.target_version}) cannot read yet (data format {schema}, this "
                    f"version reads up to {SCHEMA_VERSION}). Import it into {into}, or wait "
                    "for the release that contains it.")
                return report
            conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
            try:
                result = [r[0] for r in conn.execute("PRAGMA quick_check").fetchall()]
            finally:
                conn.close()
            if result != ["ok"]:
                report.errors.append(
                    "The database in this export is damaged (" + "; ".join(result[:3]) + ").")
                return report
        except sqlite3.DatabaseError as exc:
            report.errors.append(f"The database in this export cannot be opened ({exc}).")
            return report

    problems = config_problems(files_dir / "config" / "config.yaml")
    if problems:
        lead = (f"This export uses settings that Nornwatt {report.target_version} doesn't "
                f"know yet (it was made by {made_by}). Import it into "
                f"{report.source_version} or newer, or wait for the release that contains them."
                if source_newer else
                "The configuration in this export does not work with this version of Nornwatt.")
        report.errors.append(lead)
        report.errors.extend(problems[:20])
        if len(problems) > 20:
            report.errors.append(f"… and {len(problems) - 20} more")
        return report

    if source_newer:
        report.notices.append(
            f"This export was made by a newer version ({report.source_version}). Data only "
            f"that version knows about is kept but not used by {report.target_version}.")
    return report


def _extract(plain: Path, files_dir: Path, report: Report) -> dict[str, Any] | None:
    try:
        zf = zipfile.ZipFile(plain)
    except zipfile.BadZipFile:
        report.errors.append("The file is not a Nornwatt export (no archive inside).")
        return None
    with zf:
        try:
            manifest = json.loads(zf.read(_MANIFEST))
        except (KeyError, ValueError):
            report.errors.append("The file is not a Nornwatt export (no manifest).")
            return None
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            report.errors.append(
                f"This export has a format ({manifest.get('format') if isinstance(manifest, dict) else '?'}) "
                "this version of Nornwatt does not know. Import it into the version that "
                "made it or a newer one.")
            return None
        listed: dict[str, Any] = manifest.get("files") or {}
        names = {i.filename for i in zf.infolist() if not i.is_dir()} - {_MANIFEST}
        if names != set(listed):
            report.errors.append("The export is incomplete or was changed (its file list "
                                 "does not match the manifest).")
            return None
        for name in sorted(names):
            arc = _safe_arcname(name)
            meta = listed.get(name)
            if arc is None or not isinstance(meta, dict):
                report.errors.append(f"The export holds a file it must not: {name!r}.")
                return None
            target = files_dir.joinpath(*arc.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            size = 0
            with zf.open(name) as src, target.open("wb") as dst:
                while block := src.read(1 << 20):
                    digest.update(block)
                    size += len(block)
                    dst.write(block)
            if digest.hexdigest() != meta.get("sha256"):
                report.errors.append(f"The export is damaged: {name} does not match its checksum.")
                return None
            if arc.name == "secrets.yaml":
                target.chmod(0o600)
            report.files += 1
            report.size += size
    return manifest


def config_problems(config_file: Path) -> list[str]:
    """Why *config_file* (with the ``secrets.yaml`` next to it) does not
    validate with this build; empty when it does (or there is none)."""
    if not config_file.exists():
        return []
    try:
        cfg = YamlConfigLoader(config_file).load_text(config_file.read_text())
        ensure_baseline(cfg)
        validate_plugins(cfg.devices, cfg.tariffs)
    except Exception as exc:  # noqa: BLE001 — every problem is a reason to refuse
        errors = getattr(exc, "errors", None)
        return [str(e) for e in errors] if errors else [str(exc) or type(exc).__name__]
    return []


def pending_report(db_path: Path) -> dict[str, Any] | None:
    """The report of the checked import waiting to be applied, if any."""
    path = pending_dir(db_path) / _REPORT
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def confirm_pending(db_path: Path) -> None:
    """Mark the checked import to be applied at the next start."""
    work = pending_dir(db_path)
    if not (work / _REPORT).exists():
        raise BackupError("there is no checked import to apply; upload the export again")
    (work / _APPLY_MARKER).write_text(datetime.now(UTC).isoformat())


# ── import: apply (at startup) ───────────────────────────────────────────────

def apply_pending_import(config_path: Path, db_path: Path) -> bool:
    """Put a confirmed import in place: before the app opens anything.

    The current configuration, secrets, database and data files move to
    ``<data>/pre-import/`` (replacing an older one).  An import that was
    checked but never confirmed is dropped.  True when an import was applied.
    """
    data_dir = db_path.parent
    work = data_dir / PENDING_DIR
    if not work.exists():
        return False
    if not (work / _APPLY_MARKER).exists():
        shutil.rmtree(work, ignore_errors=True)
        _log.info("An import that was not confirmed was dropped")
        return False
    files = work / "files"
    config_dir = config_path.parent
    previous = data_dir / PREVIOUS_DIR
    shutil.rmtree(previous, ignore_errors=True)
    (previous / "config").mkdir(parents=True)
    (previous / "data").mkdir(parents=True)

    # The current state → pre-import/
    for name in _CONFIG_FILES:
        if (config_dir / name).exists():
            shutil.move(config_dir / name, previous / "config" / name)
    for path in _db_files(db_path):
        if path.exists():
            shutil.move(path, previous / "data" / path.name)
    for path in list(data_files(data_dir, db_path, config_dir)):
        dest = previous / "data" / path.relative_to(data_dir)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(path, dest)
    _remove_empty_dirs(data_dir)

    # The imported state → in place
    config_dir.mkdir(parents=True, exist_ok=True)
    for name in _CONFIG_FILES:
        src = files / "config" / name
        if src.exists():
            shutil.move(src, config_dir / name)
            if name == "secrets.yaml":
                (config_dir / name).chmod(0o600)
    imported_db = files / _DB_ARC
    if imported_db.exists():
        shutil.move(imported_db, db_path)
    imported_data = files / "data"
    if imported_data.exists():
        for src in sorted(p for p in imported_data.rglob("*") if p.is_file()):
            dest = data_dir / src.relative_to(imported_data)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(src, dest)
    # What was imported and when, for the UI after the restart.
    try:
        applied = json.loads((work / _REPORT).read_text())
    except (OSError, ValueError):
        applied = {}
    applied["applied_at"] = datetime.now(UTC).isoformat()
    (previous / _APPLIED).write_text(json.dumps(applied))
    shutil.rmtree(work, ignore_errors=True)
    _log.info("Import applied; the previous state is in %s", previous)
    return True


def last_import(db_path: Path) -> dict[str, Any] | None:
    """The report of the import applied last (with ``applied_at``), if any."""
    try:
        return json.loads((db_path.parent / PREVIOUS_DIR / _APPLIED).read_text())
    except (OSError, ValueError):
        return None


def _remove_empty_dirs(data_dir: Path) -> None:
    for root, _dirs, _files in os.walk(data_dir, topdown=False):
        here = Path(root)
        if here == data_dir or here.relative_to(data_dir).parts[0] in _SKIP_TOP:
            continue
        if not any(here.iterdir()):
            here.rmdir()
