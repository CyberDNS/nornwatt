"""A stop signal at any moment of the start ends like a normal stop: the
devices already taken over are released and collected data is stored."""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path

import pytest

from nornwatt.server import Application

CONFIG = """\
tariffs:
  grid:
    type: flat_rate
    price_per_kwh: 0.30

devices:
  - id: baseline
    category: consumer
    type: generic_consumer
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _hang() -> None:
    await asyncio.Event().wait()


def _app(tmp_path: Path, monkeypatch) -> Application:
    (tmp_path / "config.yaml").write_text(CONFIG)
    monkeypatch.setenv("NORNWATT_PORT", str(_free_port()))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    return Application(config_path=tmp_path / "config.yaml", db_path=tmp_path / "history.db")


def _spy(app: Application, events: list[str]) -> None:
    release = app._release_devices

    async def released(*args, **kwargs):
        events.append("released")
        await release(*args, **kwargs)

    app._release_devices = released  # type: ignore[method-assign]


@pytest.mark.parametrize("moment", ["storage", "built", "started"])
async def test_a_stop_during_the_start_is_a_normal_stop(tmp_path, monkeypatch, moment) -> None:
    app = _app(tmp_path, monkeypatch)
    events: list[str] = []
    _spy(app, events)
    reached = asyncio.Event()

    if moment == "storage":
        async def stuck() -> None:
            reached.set()
            await _hang()
        app._recover_id_move = stuck  # type: ignore[method-assign]
    else:
        build = app._build_runtime

        async def built(*args, **kwargs):
            await build(*args, **kwargs)
            if moment == "built":
                reached.set()
                await _hang()

        app._build_runtime = built  # type: ignore[method-assign]
        if moment == "started":
            start_loops = app._start_loops

            def started() -> None:
                start_loops()
                reached.set()

            app._start_loops = started  # type: ignore[method-assign]

    main = asyncio.create_task(app.run_forever())
    async with asyncio.timeout(20):
        await reached.wait()
        main.cancel()
        await main  # ends normally: no traceback out of the stop

    assert events == ["released"]
    assert app.tasks == []
    assert app._storage._db is None  # stored and closed
    assert app.stopping_step is None  # every step of the stop ran


async def test_a_stop_before_anything_was_taken_over_ends_cleanly(tmp_path, monkeypatch) -> None:
    app = _app(tmp_path, monkeypatch)
    started = asyncio.Event()

    def load():
        started.set()
        raise asyncio.CancelledError  # the signal arrives before the storage exists

    app._load_config = load  # type: ignore[method-assign]
    main = asyncio.create_task(app.run_forever())
    async with asyncio.timeout(20):
        await started.wait()
        await main
    assert app.stopping_step is None
