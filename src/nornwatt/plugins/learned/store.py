"""Where learned models are kept: one JSON file per model.

Every learner keeps what it learned in ``<data_dir>/learned_models/``.
``path_for`` builds the file name, ``ModelStore`` reads and writes it.  A file
is written next to the old one and then moved over it (``os.replace``), so a
crash or a full disk never leaves half a model behind; a file that cannot be
read is logged and counts as "nothing learned yet".
"""

from __future__ import annotations

import gzip
import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

MODELS_DIR = "learned_models"

_log = logging.getLogger(__name__)


def models_dir(data_dir: Path | None) -> Path | None:
    """The directory of the learned models below *data_dir* (None without one)."""
    return data_dir / MODELS_DIR if data_dir is not None else None


def path_for(data_dir: Path | None, kind: str, model_id: str) -> Path | None:
    """The file of the model *model_id* of a learner *kind*.

    ``<data_dir>/learned_models/<kind>_<id>.json``; a forecast (``kind`` empty)
    is ``<id>.json``.  None without a data directory: nothing is kept.
    """
    if data_dir is None:
        return None
    name = f"{kind}_{model_id}" if kind else model_id
    return data_dir / MODELS_DIR / f"{name}.json"


class ModelStore:
    """One model file: tolerant read, atomic write.

    *owner* names the learner in log messages (``thermal:boiler``); *log* is
    the learner's logger.  ``load_error`` / ``save_error`` are the texts of
    the two warnings (``{path}`` is replaced by the file).  With *gz* the
    JSON is gzip-compressed.
    """

    def __init__(
        self,
        path: Path | None,
        owner: str,
        *,
        log: logging.Logger | None = None,
        indent: int | None = None,
        compact: bool = False,
        gz: bool = False,
        load_error: str = "could not read {path}",
        save_error: str = "could not save {path}",
    ) -> None:
        self.path = path
        self._owner = owner
        self._log = log or _log
        self._indent = indent
        self._separators = (",", ":") if compact else None
        self._gz = gz
        self._load_error = load_error
        self._save_error = save_error

    def exists(self) -> bool:
        return self.path is not None and self.path.exists()

    def load[T](self, parse: Callable[[Any], T] | None = None) -> T | None:
        """The file's content passed through *parse*, or None when there is
        no file or it cannot be read or parsed (logged)."""
        if self.path is None or not self.path.exists():
            return None
        try:
            raw = self.path.read_bytes()
            data = json.loads(gzip.decompress(raw) if self._gz else raw)
            return parse(data) if parse is not None else data
        except Exception as exc:  # noqa: BLE001 — an unreadable model is learned again
            self._log.warning("%s: %s: %s", self._owner,
                              self._load_error.format(path=self.path), exc)
            return None

    def save(self, data: Any) -> bool:
        """Write *data* as JSON; False when it could not be written (logged)
        or there is no file to write to."""
        if self.path is None:
            return False
        text = json.dumps(data, indent=self._indent, separators=self._separators).encode()
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(gzip.compress(text) if self._gz else text)
            os.replace(tmp, self.path)
        except OSError as exc:
            self._log.warning("%s: %s: %s", self._owner,
                              self._save_error.format(path=self.path), exc)
            tmp.unlink(missing_ok=True)
            return False
        return True

    def delete(self) -> None:
        if self.path is not None:
            self.path.unlink(missing_ok=True)
