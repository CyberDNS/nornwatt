"""Device ids that change: "Change ID" in a device's settings, and the
question when an id changed outside the UI (``core/device_ids``).

One move of the data, two entrances: ``change_device_id`` changes the id in
config.yaml (every reference to it too) and moves the data with it;
``answer_id_change`` moves the data of a vanished device to the new one the
user says it is.  Both run inside ``reload_config``, while nothing records.

Part of ``Application`` (``server/application.py``); ``self`` is the application.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from ...config.references import renamed_device
from ...config.store import ConfigStoreError, DeviceConfigStore, revision_of
from ...core.device_ids import (
    ID_RE,
    STATE_KEY,
    IdState,
    after_decline,
    after_move,
    candidates,
    observe,
    questions,
    record_of,
)
from ...storage import device_files
from ...storage.sqlite.backend import online_backup
from ...storage.sqlite.device_ids import DONE_KEY, RESERVED_NAMES

_log = logging.getLogger(__name__)


class DeviceIdError(ValueError):
    """A change of id that cannot be made (the text says why)."""


class DeviceIdsMixin:
    """Change ID, the detection of ids changed outside the UI, and the move of the data."""

    _id_state: IdState | None = None

    def _data_dir(self) -> Path:
        return self._db_path.parent

    async def _recover_id_move(self) -> None:
        """Finish or undo a move of files an interruption left (before the
        runtime is built)."""
        try:
            done = await self._storage.load_site_value(DONE_KEY)
            device_files.recover(self._data_dir(), done)
        except Exception as exc:  # noqa: BLE001 — must never stop the start
            _log.warning("Could not check for an interrupted move of device data: %s", exc)

    async def _load_id_state(self) -> IdState | None:
        try:
            return IdState.from_dict(await self._storage.load_site_value(STATE_KEY))
        except Exception as exc:  # noqa: BLE001
            _log.warning("Could not read the known devices: %s", exc)
            return None

    async def _observe_device_ids(self) -> None:
        """Compare the devices with the ones seen last and remember them: a
        device that vanished with data stored and a new one of its category
        make a question (and an alert).  Nothing is moved."""
        if self._config_problems:
            return  # the fallback configuration has no devices to compare
        state = await self._load_id_state()
        current = {device_id: record_of(spec) for device_id, spec in self._cfg.devices.items()}
        check = (set(state.known) - set(current)) | set(state.vanished) if state is not None else set()
        has = {i: await self._storage.has_device_data(i) for i in check}
        new_state = observe(state, current, lambda i: has.get(i, False))
        self._id_state = new_state
        if state is None or new_state.to_dict() != state.to_dict():
            await self._storage.save_site_value(STATE_KEY, new_state.to_dict())
        for q in questions(new_state):
            _log.warning("Device %r is new while %s vanished with stored data: is it the same device? "
                         "(answer on its settings page)", q["device_id"],
                         ", ".join(repr(c["id"]) for c in q["candidates"]))

    def id_questions(self) -> list[dict[str, Any]]:
        """The open questions (``core/device_ids.questions``)."""
        return questions(self._id_state) if self._id_state is not None else []

    def identity_of(self, device_id: str) -> str:
        return self._id_state.identity(device_id) if self._id_state is not None else device_id

    async def device_data(self, device_id: str) -> dict[str, Any]:
        """What is stored for *device_id*: the kinds of data in the database
        and the files kept for it."""
        kinds = await self._storage.stored_kinds(device_id)
        files = device_files.stored_files(self._data_dir(), device_id)
        if files:
            kinds.append("learned")
        return {"device_id": device_id, "kinds": kinds,
                "home_assistant": self.identity_of(device_id)}

    # ------------------------------------------------------------------
    # The move (inside reload_config)
    # ------------------------------------------------------------------

    async def _move_device_data(self, old: str, new: str) -> None:
        """Move everything stored under *old* to *new*: a copy of the database
        first, then the files staged, the database in one transaction, and
        the files put in place.  On any error before the database's commit
        nothing has changed."""
        data_dir = self._data_dir()
        await self._storage.flush()
        await asyncio.to_thread(online_backup, self._storage.db_path, data_dir / device_files.BACKUP_FILE)
        token = await asyncio.to_thread(device_files.stage, data_dir, old, new)
        state = self._id_state or IdState()
        moved_state = after_move(state, old, new)
        try:
            counts = await self._storage.rename_device_data(
                old, new, {STATE_KEY: moved_state.to_dict(), DONE_KEY: token},
                fail_after=getattr(self, "_id_move_fail_after", None))
        except BaseException:
            device_files.discard(data_dir)
            raise
        self._id_state = moved_state
        self._alerts.registry.rename_device(old, new)
        await self._alerts.id_question_answered(new, old)
        await asyncio.to_thread(device_files.finish, data_dir)
        _log.info("Moved the data of %r to %r: %s", old, new,
                  ", ".join(f"{k} {v}" for k, v in counts.items() if v) or "nothing stored")

    async def _check_new_id(self, old: str, new: str) -> None:
        if not ID_RE.match(new):
            raise DeviceIdError(f"{new!r}: use lower-case letters, digits and '_', starting with a letter")
        if new == old:
            raise DeviceIdError("the new id is the same as the old one")
        if new in RESERVED_NAMES:
            raise DeviceIdError(f"{new!r} is a name Nornwatt uses itself; choose another id")
        text = self._config_path.read_text() if self._config_path.exists() else ""
        from ...config.store import ConfigDocument  # noqa: PLC0415
        if new in self._cfg.devices or new in ConfigDocument(text).device_ids():
            raise DeviceIdError(f"{new!r} is already the id of another device")
        if await self._storage.has_device_data(new):
            raise DeviceIdError(f"data of another device is stored under {new!r}; choose another id")

    async def change_device_id(self, old: str, new: str, revision: str | None = None) -> dict[str, Any]:
        """"Change ID": *old* becomes *new* in config.yaml, with every
        reference to it, and its data moves along.  All or nothing: when
        anything fails, the previous file is running again and the data is
        where it was."""
        if old not in self._cfg.devices:
            raise DeviceIdError(f"{old!r} is not a device")
        await self._check_new_id(old, new)
        store = DeviceConfigStore(self._config_path)
        try:
            doc = store.read()
        except ConfigStoreError as exc:
            raise DeviceIdError(str(exc)) from exc
        if revision is not None and revision != doc.revision:
            raise DeviceIdError("config.yaml was changed meanwhile; reload the page and try again")
        in_file = old in doc.device_ids()
        if not in_file and not self._cfg.devices[old].energy_dashboard:
            raise DeviceIdError(f"{old!r} is not in config.yaml")
        try:
            text = renamed_device(doc, old, new)
        except ConfigStoreError as exc:
            raise DeviceIdError(str(exc)) from exc
        # A consumer of the Energy dashboard gets its id from the ids the
        # dashboard's sensors were given: that one changes too (and back on
        # failure).
        ids_file = self._data_dir() / device_files.DASHBOARD_IDS
        ids_before = ids_file.read_text() if not in_file and ids_file.exists() else None
        if ids_before is not None:
            device_files.rename_dashboard_id(self._data_dir(), old, new)
        previous = doc.text
        try:
            await self.check_config_text(text)
            if text != previous:
                store.write(text, expected_revision=doc.revision)
            try:
                await self.reload_config(move=(old, new))
            except Exception:
                if text != previous:
                    store.write(previous)
                raise
        except Exception:
            if ids_before is not None:
                ids_file.write_text(ids_before)
            raise
        _log.info("Device id %r changed to %r from the UI", old, new)
        return {"ok": True, "revision": revision_of(text), "device_id": new}

    async def answer_id_change(self, new: str, answer: str, old: str | None = None) -> dict[str, Any]:
        """The answer to the question about *new*: ``move`` (the data of *old*
        moves to it) or ``new`` (a new device: nothing moves, not asked
        again)."""
        state = self._id_state
        if state is None or new not in state.new:
            raise DeviceIdError(f"there is no open question about {new!r}")
        if answer == "new":
            self._id_state = after_decline(state, new)
            await self._storage.save_site_value(STATE_KEY, self._id_state.to_dict())
            await self._alerts.id_question_answered(new)
            _log.info("Device %r is a new device: the data of vanished devices stays unassigned", new)
            return {"ok": True, "moved": False}
        if answer != "move":
            raise DeviceIdError(f"unknown answer {answer!r}")
        if old not in {c["id"] for c in candidates(state, new)}:
            raise DeviceIdError(f"{old!r} is not a device that vanished")
        await self.reload_config(running=True, move=(old, new))
        _log.info("The data of %r moved to %r on request", old, new)
        return {"ok": True, "moved": True}
