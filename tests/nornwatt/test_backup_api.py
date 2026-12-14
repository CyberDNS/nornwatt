"""Backup & move API (server/backup_api.py): export, check, apply."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import socket
import sqlite3
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from nornwatt import backup
from nornwatt.server import Application
from nornwatt.storage.sqlite import SCHEMA_VERSION
from nornwatt.support import age

PASS = "Grüne Wiese 2026"  # not ASCII: sent URI-encoded in the header
SECRET = "hunter2-very-secret"
CONFIG = """\
tariffs:
  grid:
    type: flat_rate
    price_eur_per_kwh: 0.30

devices:
  - id: grid_meter
    category: meter
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175
    password: !secret meter_password
  - id: baseline
    category: consumer
    type: generic_consumer
    metered_by: grid_meter

optimizer:
  horizon_hours: 4
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@asynccontextmanager
async def _app(root: Path, monkeypatch, *, config: str | None = CONFIG
               ) -> AsyncIterator[tuple[Application, httpx.AsyncClient]]:
    root.mkdir(parents=True, exist_ok=True)
    config_path = root / "config.yaml"
    if config is not None:
        config_path.write_text(config)
        (root / "secrets.yaml").write_text(f"meter_password: {SECRET}\n")
    monkeypatch.setenv("NORNWATT_PORT", str(_free_port()))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    app = Application(config_path=config_path, db_path=root / "data" / "history.db")
    await app.start()
    transport = httpx.ASGITransport(app=app._api, client=("127.0.0.1", 1))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test",
                                     timeout=60) as client:
            yield app, client
    finally:
        await app.stop()


@pytest.fixture(autouse=True)
def _fast_scrypt(monkeypatch) -> None:
    monkeypatch.setattr(age, "SCRYPT_WORK_FACTOR", 10)


def _no_secrets(*texts: str) -> None:
    for text in texts:
        assert SECRET not in text
        assert PASS not in text
        assert quote(PASS) not in text


async def _export(client: httpx.AsyncClient) -> bytes:
    response = await client.post("/api/backup/export", json={"passphrase": PASS})
    assert response.status_code == 200, response.text
    assert ".nwbackup" in response.headers["content-disposition"]
    return response.content


async def _import(client: httpx.AsyncClient, data: bytes, passphrase: str = PASS) -> httpx.Response:
    return await client.post("/api/backup/import", content=data,
                             headers={"X-Backup-Passphrase": quote(passphrase)})


async def test_export_check_and_apply(tmp_path: Path, monkeypatch, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    async with _app(tmp_path / "a", monkeypatch) as (app_a, client_a):
        info = (await client_a.get("/api/backup")).json()
        assert info["schema_version"] == SCHEMA_VERSION
        assert info["pending"] is None
        data = await _export(client_a)
        assert data.startswith(b"age-encryption.org/v1\n-> scrypt ")
        assert not list(app_a.db_path.parent.glob(".nwbackup-*"))  # removed once sent

    # A fresh installation without configuration.
    async with _app(tmp_path / "b", monkeypatch, config=None) as (app_b, client_b):
        response = await _import(client_b, data)
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["ok"] and report["errors"] == []
        assert (await client_b.get("/api/backup")).json()["pending"]["ok"] is True

        refused = await client_b.post("/api/backup/import/apply", json={})
        assert refused.status_code == 400
        assert not app_b.restart_requested

        applied = await client_b.post("/api/backup/import/apply", json={"confirmed_stopped": True})
        assert applied.status_code == 200
        assert app_b.restart_requested
        _no_secrets(response.text, refused.text, applied.text)

    # What __main__ does at the next start.
    assert backup.apply_pending_import(tmp_path / "b" / "config.yaml",
                                       tmp_path / "b" / "data" / "history.db")
    assert (tmp_path / "b" / "config.yaml").read_text() == CONFIG
    assert SECRET in (tmp_path / "b" / "secrets.yaml").read_text()
    _no_secrets(caplog.text)


async def test_export_without_a_passphrase_is_refused(tmp_path: Path, monkeypatch) -> None:
    async with _app(tmp_path / "a", monkeypatch) as (_, client):
        assert (await client.post("/api/backup/export", json={})).status_code == 422
        short = await client.post("/api/backup/export", json={"passphrase": "short"})
        assert short.status_code == 400
        assert "8 characters" in short.json()["detail"]


async def test_refused_import_is_a_409_with_the_reasons(tmp_path: Path, monkeypatch, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    async with _app(tmp_path / "a", monkeypatch) as (_, client):
        data = await _export(client)

        # A newer schema than this build reads.
        zipped = age.decrypt_with_passphrase(data, PASS)
        with zipfile.ZipFile(io.BytesIO(zipped)) as zf:
            files = {n: zf.read(n) for n in zf.namelist()}
        db = tmp_path / "newer.db"
        db.write_bytes(files["data/nornwatt.db"])
        conn = sqlite3.connect(db)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        conn.commit()
        conn.close()
        files["data/nornwatt.db"] = db.read_bytes()
        manifest = json.loads(files.pop("manifest.json"))
        manifest["files"]["data/nornwatt.db"]["sha256"] = hashlib.sha256(
            files["data/nornwatt.db"]).hexdigest()
        manifest["nornwatt_version"] = "99.0.0"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, content in files.items():
                zf.writestr(name, content)
            zf.writestr("manifest.json", json.dumps(manifest))
        newer = age.encrypt_with_passphrase(buf.getvalue(), PASS, work_factor=10)

    async with _app(tmp_path / "b", monkeypatch) as (app_b, client_b):
        before = (tmp_path / "b" / "config.yaml").read_text()
        response = await _import(client_b, newer)
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["ok"] is False
        assert "cannot read yet" in detail["errors"][0]
        assert "99.0.0 or newer" in detail["errors"][0]

        wrong = await _import(client_b, data, passphrase="not the passphrase")
        assert wrong.status_code == 409
        assert "could not be decrypted" in wrong.json()["detail"]["errors"][0]

        missing = await client_b.post("/api/backup/import", content=data)
        assert missing.status_code == 400

        assert not backup.pending_dir(app_b.db_path).exists()
        assert (tmp_path / "b" / "config.yaml").read_text() == before
        nothing = await client_b.post("/api/backup/import/apply", json={"confirmed_stopped": True})
        assert nothing.status_code == 409
        assert not app_b.restart_requested
        _no_secrets(response.text, wrong.text)
    _no_secrets(caplog.text)


async def test_discarding_a_checked_import(tmp_path: Path, monkeypatch) -> None:
    async with _app(tmp_path / "a", monkeypatch) as (app, client):
        data = await _export(client)
        assert (await _import(client, data)).status_code == 200
        assert backup.pending_dir(app.db_path).exists()
        assert (await client.delete("/api/backup/import")).status_code == 200
        assert not backup.pending_dir(app.db_path).exists()


async def test_request_restart_ends_run_forever_normally(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "config.yaml").write_text(CONFIG)
    (tmp_path / "secrets.yaml").write_text(f"meter_password: {SECRET}\n")
    monkeypatch.setenv("NORNWATT_PORT", str(_free_port()))
    monkeypatch.setenv("NORNWATT_DRY_RUN", "1")
    app = Application(config_path=tmp_path / "config.yaml", db_path=tmp_path / "history.db")
    main = asyncio.create_task(app.run_forever())
    async with asyncio.timeout(30):
        while not app.tasks:
            await asyncio.sleep(0.05)
        app.request_restart(delay_s=0.05)
        await main  # returns: no exception, no hang
    assert app.restart_requested
    assert app.tasks == []


def test_restart_runs_the_same_command_line_again(monkeypatch) -> None:
    from nornwatt import __main__ as entry

    calls = []
    monkeypatch.setattr(entry.os, "execv", lambda path, args: calls.append((path, args)))
    monkeypatch.setattr(entry.sys, "orig_argv",
                        ["/usr/bin/python3", "-X", "utf8", "/usr/local/bin/nornwatt", "--db", "x.db"])
    monkeypatch.setattr(entry.logging, "shutdown", lambda: None)
    entry._restart()
    assert calls == [(entry.sys.executable,
                      [entry.sys.executable, "-X", "utf8", "/usr/local/bin/nornwatt", "--db", "x.db"])]


# ── bodies that arrive as a stream, without a Content-Length ──────────────
# (Behind the Home Assistant ingress with ingress_stream on, every POST does.)

async def _chunks(data: bytes, size: int = 1 << 20) -> AsyncIterator[bytes]:
    for i in range(0, len(data), size):
        yield data[i:i + size]


async def test_import_streams_a_body_above_16_mib_without_content_length(
        tmp_path: Path, monkeypatch) -> None:
    big = bytes(17 * 1024 * 1024 + 5)
    seen: list[int] = []
    real_check = backup.check_import

    def check(upload: Path, *args, **kwargs):
        seen.append(upload.stat().st_size)  # the whole body reached the disk
        return real_check(upload, *args, **kwargs)

    monkeypatch.setattr(backup, "check_import", check)
    async with _app(tmp_path / "a", monkeypatch, config=None) as (_, client):
        response = await client.post("/api/backup/import", content=_chunks(big),
                                     headers={"X-Backup-Passphrase": quote(PASS)})
        assert "content-length" not in response.request.headers
        assert response.request.headers["transfer-encoding"] == "chunked"
        assert response.status_code == 409, response.text  # not an export: refused after the check
        assert seen == [len(big)]


async def test_write_endpoints_accept_a_chunked_body(tmp_path: Path, monkeypatch) -> None:
    """One call per family, sent once with and once without a Content-Length:
    the answers are the same."""
    async with _app(tmp_path / "a", monkeypatch) as (_, client):
        text = (await client.get("/api/config/text")).json()
        calls = [
            ("POST", "/api/config/validate",
             {"kind": "section", "id": "optimizer", "value": {"horizon_hours": 4}}),
            ("PUT", "/api/config/sections/optimizer", {"value": {"horizon_hours": 4}}),
            ("PUT", "/api/config/text", {"text": text["text"], "revision": text["revision"]}),
            ("PUT", "/api/config/secrets/meter_password", {"value": SECRET}),
            ("POST", "/api/backup/export", {"passphrase": PASS}),
            ("POST", "/api/backup/import/apply", {}),
            ("POST", "/api/devices/baseline/self-test", {"switch_ok": False}),
            ("POST", "/api/support/preview",
             {"start": "2026-12-01T00:00:00Z", "end": "2026-12-02T00:00:00Z", "sections": ["config"]}),
        ]
        for method, url, body in calls:
            raw = json.dumps(body).encode()
            plain = await client.request(method, url, content=raw,
                                         headers={"Content-Type": "application/json"})
            streamed = await client.request(method, url, content=_chunks(raw, 7),
                                            headers={"Content-Type": "application/json"})
            assert "content-length" not in streamed.request.headers, url
            assert streamed.status_code == plain.status_code, (url, streamed.text, plain.text)
            assert plain.status_code != 422, (url, plain.text)  # the body was understood
            if url == "/api/support/preview":  # the manifest carries a creation time
                assert ([f["name"] for f in streamed.json()["files"]]
                        == [f["name"] for f in plain.json()["files"]])
            elif "json" in plain.headers.get("content-type", ""):
                assert streamed.json() == plain.json(), url
