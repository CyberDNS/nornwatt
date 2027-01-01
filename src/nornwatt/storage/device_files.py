"""A device's files in the data directory, and their move to another id.

Learned models, the status of the past-data import and a plugin's own state
are files named after the device id.  Their move is part of the move of the
device's data (``server/app/device_ids``) and is all or nothing with it:

1. ``stage``: the old id's files are copied into a staging folder, with a
   journal of where each goes;
2. the database moves in one transaction, which also writes the journal's
   token (``storage/sqlite/device_ids.DONE_KEY``);
3. ``finish``: the staged files take their places and the old ones go.

A move interrupted before 2 leaves everything as it was (``recover`` removes
the staging folder); one interrupted after it is finished on the next start.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

_log = logging.getLogger(__name__)

STAGE_DIR = ".device-id-move"
_JOURNAL = "journal.json"
#: The copy of the database made before a move.
BACKUP_FILE = "before-device-id-change.db"
#: The ids the Energy dashboard's consumers were given (``loader/energy_dashboard``).
DASHBOARD_IDS = "energy_dashboard_ids.json"

#: Learned models: ``learned_models/<kind>_<id>.json``.
_MODEL_KINDS = ("efficiency", "regulation", "power_curve", "habits", "on_power", "thermal")
#: Learned forecasts: ``learned_models/<id><suffix>``.
_FORECAST_SUFFIXES = ("_forecast.json", "_forecast_weather.json.gz", "_forecast_fallback.json")


@dataclass(frozen=True)
class FileMove:
    src: str
    """Path of the old id's file, relative to the data directory."""
    dst: str
    """Where it goes."""
    old_wins: bool
    """A file of the new id there is replaced (a learned model: the old one
    rests on more data); else the new id's file stays (current state)."""


def device_files(old: str, new: str) -> list[FileMove]:
    """Every file of *old* that moves to *new* (whether it exists or not)."""
    moves = [FileMove(f"learned_models/{k}_{old}.json", f"learned_models/{k}_{new}.json", True)
             for k in _MODEL_KINDS]
    moves += [FileMove(f"learned_models/{old}{s}", f"learned_models/{new}{s}", True)
              for s in _FORECAST_SUFFIXES]
    moves += [FileMove(f"{d}/{old}.json", f"{d}/{new}.json", False) for d in ("history_import", "zendure")]
    return moves


def stored_files(data_dir: Path, device_id: str) -> list[str]:
    """The files kept for *device_id* (relative paths)."""
    return [m.src for m in device_files(device_id, device_id) if (data_dir / m.src).exists()]


def stage(data_dir: Path, old: str, new: str) -> str:
    """Copy the files of *old* into the staging folder and write the
    journal; returns its token.  Nothing in place is changed."""
    folder = data_dir / STAGE_DIR
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    token = uuid.uuid4().hex
    entries = []
    for n, move in enumerate(device_files(old, new)):
        src = data_dir / move.src
        if not src.exists():
            continue
        shutil.copy2(src, folder / str(n))
        entries.append({"n": n, "src": move.src, "dst": move.dst, "old_wins": move.old_wins})
    journal = {"token": token, "old": old, "new": new, "files": entries}
    tmp = folder / (_JOURNAL + ".tmp")
    tmp.write_text(json.dumps(journal))
    os.replace(tmp, folder / _JOURNAL)
    return token


def discard(data_dir: Path) -> None:
    """Remove the staging folder: the move did not happen."""
    shutil.rmtree(data_dir / STAGE_DIR, ignore_errors=True)


def finish(data_dir: Path) -> None:
    """Put the staged files in their places (safe to repeat)."""
    folder = data_dir / STAGE_DIR
    journal = _read_journal(data_dir)
    if journal is None:
        discard(data_dir)
        return
    for entry in journal["files"]:
        staged, dst, src = folder / str(entry["n"]), data_dir / entry["dst"], data_dir / entry["src"]
        if staged.exists():
            if entry["old_wins"] or not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staged, dst)
            else:
                staged.unlink()
        if src != dst:
            src.unlink(missing_ok=True)
    rename_dashboard_id(data_dir, journal["old"], journal["new"])
    discard(data_dir)


def rename_dashboard_id(data_dir: Path, old: str, new: str) -> None:
    """An Energy dashboard consumer keeps its new id: the energy sensor that
    had *old* gets *new*."""
    path = data_dir / DASHBOARD_IDS
    if not path.exists():
        return
    try:
        raw = json.loads(path.read_text())
        ids = {str(k): str(v) for k, v in (raw.get("ids") or {}).items()}
    except (OSError, ValueError, AttributeError):
        return
    if old not in ids.values():
        return
    ids = {k: (new if v == old else v) for k, v in ids.items()}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"ids": ids}, indent=2, sort_keys=True))
    os.replace(tmp, path)


def _read_journal(data_dir: Path) -> dict | None:
    path = data_dir / STAGE_DIR / _JOURNAL
    try:
        journal = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return journal if isinstance(journal, dict) and "token" in journal else None


def pending_token(data_dir: Path) -> str | None:
    """The token of a move left unfinished, if any."""
    journal = _read_journal(data_dir)
    return str(journal["token"]) if journal else None


def recover(data_dir: Path, done_token: str | None) -> str | None:
    """After a start: finish a move whose database part was done
    (*done_token*, the token the database holds), or undo one that was not.
    Returns ``"finished"``, ``"undone"`` or None (nothing was pending)."""
    if not (data_dir / STAGE_DIR).exists():
        return None
    token = pending_token(data_dir)
    if token is not None and token == done_token:
        finish(data_dir)
        _log.info("Finished moving the files of a device whose id changed")
        return "finished"
    discard(data_dir)
    _log.warning("A move of a device's data to a new id was interrupted: nothing was moved")
    return "undone"
