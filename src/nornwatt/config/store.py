"""DeviceConfigStore — edits the ``devices:`` section of config.yaml in place.

The configuration UI changes one device at a time.  ``config.yaml`` stays the
single source of truth and stays hand-editable: an edit rewrites only the
lines of the touched device entry; every other line of the file — comments,
blank lines, formatting, the other sections — is kept byte for byte.  Inside
the touched entry, comments and ``!secret`` tags of unchanged keys are kept.

Workflow (see ``server``: ``PUT /api/config/devices/{id}``)::

    store = DeviceConfigStore(path)
    doc = store.read()                       # text + revision + device entries
    new_text = doc.with_device("car", entry) # nothing written yet
    ...check new_text with YamlConfigLoader.load_text + validate_plugins...
    store.write(new_text, expected_revision=doc.revision)

Device entries are exchanged in *structured* form (``entry_to_form`` /
``form_to_entry``): the model keys of ``core/device_model`` plus the plugin's
own settings under ``settings``.  Values that are ``!secret name`` in the file
appear as ``{"!secret": "name"}``; settings declared ``secret`` that hold a
plain value are never handed out (``{"!hidden": true}``, which on the way back
means "keep what is in the file").

``write`` keeps a timestamped copy of the previous file in ``config_backups/``
next to it (the newest ``KEEP_BACKUPS``).
"""

from __future__ import annotations

import io
import os
import re
from datetime import datetime
from pathlib import Path

from ruamel.yaml.comments import CommentedMap

from .document import (  # noqa: F401  (re-exported)
    STYLES,
    ConfigDocument,
    _yaml,
    revision_of,
)
from .errors import (  # noqa: F401  (re-exported)
    ConfigConflictError,
    ConfigStoreError,
)
from .form import (  # noqa: F401  (re-exported)
    HIDDEN,
    SECRET,
    entry_to_form,
    form_to_entry,
    mask_secrets,
    prune_empty,
    unmask_secrets,
)

KEEP_BACKUPS = 20
BACKUP_DIR = "config_backups"
_SECRET_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


class DeviceConfigStore:
    """Reads and atomically writes the config file."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def text(self) -> str:
        """The file content (empty when there is no file yet)."""
        return self.path.read_text() if self.path.exists() else ""

    def read(self) -> ConfigDocument:
        return ConfigDocument(self.text())

    def revision(self) -> str:
        return revision_of(self.text())

    def write(self, text: str, expected_revision: str | None = None) -> str:
        """Replace the file with *text*; returns the new revision.

        Raises ``ConfigConflictError`` when the file no longer has
        *expected_revision* (someone edited it in the meantime).
        """
        current = self.path.read_text() if self.path.exists() else ""
        if expected_revision is not None and revision_of(current) != expected_revision:
            raise ConfigConflictError(
                "config.yaml was changed in the meantime — reload the page and try again"
            )
        if text == current:
            return revision_of(current)
        if current:
            self._backup(current)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(text)
        if self.path.exists():
            os.chmod(tmp, self.path.stat().st_mode & 0o777)
        os.replace(tmp, self.path)
        return revision_of(text)

    def _backup(self, text: str) -> None:
        directory = self.path.parent / BACKUP_DIR
        directory.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        target = directory / f"{self.path.stem}-{stamp}{self.path.suffix}"
        target.write_text(text)
        os.chmod(target, 0o600)
        backups = sorted(directory.glob(f"{self.path.stem}-*{self.path.suffix}"))
        for old in backups[:-KEEP_BACKUPS]:
            old.unlink(missing_ok=True)


class SecretsStore:
    """Reads the names in ``secrets.yaml`` and sets or removes entries.

    Values are write-only here: they are never returned.  The file keeps its
    comments and order, is written atomically with mode 600, and the previous
    version is kept in ``config_backups/`` (mode 600, newest ``KEEP_BACKUPS``).
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def _load(self) -> CommentedMap:
        if not self.path.exists():
            return CommentedMap()
        try:
            data = _yaml().load(self.path.read_text()) or CommentedMap()
        except Exception as exc:
            raise ConfigStoreError(f"secrets.yaml is not valid YAML: {exc}") from exc
        if not isinstance(data, CommentedMap):
            raise ConfigStoreError("secrets.yaml must be a mapping of name → value")
        return data

    def names(self) -> list[str]:
        return [str(name) for name in self._load()]

    def set(self, name: str, value: str) -> None:
        if not _SECRET_NAME_RE.match(name):
            raise ConfigStoreError(
                f"secret name {name!r}: use letters, digits, '_' and '-', starting with a letter"
            )
        if not isinstance(value, str) or not value:
            raise ConfigStoreError("a secret needs a value")
        data = self._load()
        data[name] = value
        self._write(data)

    def delete(self, name: str) -> None:
        data = self._load()
        if name not in data:
            raise ConfigStoreError(f"secret {name!r} is not in secrets.yaml")
        del data[name]
        self._write(data)

    def _write(self, data: CommentedMap) -> None:
        store = DeviceConfigStore(self.path)
        buf = io.StringIO()
        _yaml().dump(data, buf)
        current = self.path.read_text() if self.path.exists() else ""
        if current:
            store._backup(current)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(buf.getvalue())
        os.replace(tmp, self.path)


