"""Browser test: move an installation with Settings → Backup & move.

Two real Nornwatts (not a mocked API).  In Chromium:

1. A: an export is downloaded with a passphrase;
2. B (fresh, no config.yaml): a wrong passphrase is refused and nothing
   changes; with the right one the file is checked, "Import and restart"
   stays disabled until the old installation is confirmed stopped;
3. B restarts (here: stopped, the pending import applied as ``__main__``
   does, started again on the same port) and the page reloads by itself
   into A's configuration and data.

Needs the built frontend, Playwright 1.65.3 and its Chromium; see
tests/conftest.py (one error when asked for, one skip under --slow).  See ``test_savings_ranges.py`` for how to run it locally.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from nornwatt import backup
from nornwatt.server import Application
from nornwatt.support import age

FRONTEND = Path(__file__).resolve().parents[2] / "src" / "nornwatt" / "frontend"
PASS = "a long passphrase"
SECRET = "s3cret-token-value"
CONFIG = """\
devices:
  - id: grid_meter
    category: meter
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175
    password: !secret meter_password
  - id: moved_house
    category: consumer
    type: generic_consumer
    metered_by: grid_meter
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.contextmanager
def _app_in_thread(root: Path, port: int, monkeypatch) -> Iterator[tuple[str, Application]]:
    if not (FRONTEND / "index.html").exists():
        pytest.skip("frontend not built (cd frontend && npm run build)")
    monkeypatch.setenv("NORNWATT_PORT", str(port))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.delenv("NORNWATT_API_TOKEN", raising=False)
    app = Application(config_path=root / "config.yaml", db_path=root / "data" / "history.db")
    loop = asyncio.new_event_loop()
    started = threading.Event()

    def run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(app.start())
        started.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert started.wait(30), "the app did not start"
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 15
    while True:
        try:
            if httpx.get(f"{base}/health").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        assert time.monotonic() < deadline, "the API did not come up"
        time.sleep(0.1)
    try:
        yield base, app
    finally:
        asyncio.run_coroutine_threadsafe(app.stop(), loop).result(30)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)


@pytest.fixture
def page():
    try:
        with sync_api.sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                yield browser.new_page(viewport={"width": 1280, "height": 1400}, accept_downloads=True)
            finally:
                browser.close()
    except Exception as exc:
        if "Executable doesn't exist" in str(exc):
            pytest.skip("Chromium for Playwright is not installed")
        raise


def test_an_installation_is_moved_in_the_ui(tmp_path: Path, monkeypatch, page) -> None:
    monkeypatch.setattr(age, "SCRYPT_WORK_FACTOR", 10)  # fast; the format is the same
    expect = sync_api.expect
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "config.yaml").write_text(CONFIG)
    (a / "secrets.yaml").write_text(f"meter_password: {SECRET}\n")
    (a / "data").mkdir()
    (a / "data" / "learned_models").mkdir()
    (a / "data" / "learned_models" / "model.json").write_text('{"learned": true}')

    # 1 — export A.
    with _app_in_thread(a, _free_port(), monkeypatch) as (base_a, _):
        page.goto(base_a + "/#/settings/backup")
        export = page.get_by_test_id("backup-export")
        export.get_by_test_id("backup-export-pass").fill(PASS)
        export.get_by_test_id("backup-export-repeat").fill("something else")
        expect(export.get_by_test_id("backup-export-button")).to_be_disabled()
        export.get_by_test_id("backup-export-repeat").fill(PASS)
        with page.expect_download() as download:
            export.get_by_test_id("backup-export-button").click()
        assert download.value.suggested_filename.endswith(".nwbackup")
        file = tmp_path / download.value.suggested_filename
        download.value.save_as(file)
        expect(page.get_by_test_id("backup-exported")).to_contain_text("stop this add-on")
    assert file.read_bytes().startswith(b"age-encryption.org/v1\n-> scrypt ")

    # 2 — check it in a fresh B.
    port_b = _free_port()
    with _app_in_thread(b, port_b, monkeypatch) as (base_b, app_b):
        page.goto(base_b + "/#/settings/backup")
        imp = page.get_by_test_id("backup-import")
        imp.get_by_test_id("backup-import-file").set_input_files(file)
        imp.get_by_test_id("backup-import-pass").fill("not the passphrase")
        imp.get_by_test_id("backup-import-check").click()
        expect(imp.get_by_test_id("backup-import-errors")).to_contain_text("could not be decrypted")
        expect(imp.get_by_test_id("backup-import-errors")).to_contain_text("Nothing was changed")
        assert not (b / "config.yaml").exists()

        imp.get_by_test_id("backup-import-pass").fill(PASS)
        imp.get_by_test_id("backup-import-check").click()
        expect(imp.get_by_test_id("backup-import-report")).to_contain_text("can be imported")
        expect(imp.get_by_test_id("backup-two-instances")).to_contain_text("Stop the installation")
        apply = imp.get_by_test_id("backup-apply")
        expect(apply).to_be_disabled()
        imp.get_by_test_id("backup-confirm-stopped").check()
        apply.click()
        expect(imp.get_by_test_id("backup-restarting")).to_be_visible()
        deadline = time.monotonic() + 10
        while not app_b.restart_requested:
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert not (b / "config.yaml").exists()  # nothing changes before the restart

    # 3 — the restart: what __main__ does, then B again on the same port.
    assert backup.apply_pending_import(b / "config.yaml", b / "data" / "history.db")
    with _app_in_thread(b, port_b, monkeypatch) as (base_b, _):
        # The page notices the new process and reloads.
        expect(page.get_by_test_id("backup-restarting")).to_have_count(0, timeout=30_000)
        expect(page.get_by_test_id("backup-import-check")).to_be_visible()
        expect(page.get_by_test_id("backup-last-import")).to_contain_text("Import applied")
        status = httpx.get(f"{base_b}/api/status").json()
        # A's meter and consumer, and the household baseline.
        assert status["configuration"]["state"] == "running"
        assert status["configuration"]["devices"] == 3
    assert (b / "config.yaml").read_text() == CONFIG
    assert SECRET in (b / "secrets.yaml").read_text()
    assert (b / "data" / "learned_models" / "model.json").read_text() == '{"learned": true}'
    with contextlib.closing(sqlite3.connect(b / "data" / "history.db")) as conn:
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    assert (b / "data" / backup.PREVIOUS_DIR).is_dir()
