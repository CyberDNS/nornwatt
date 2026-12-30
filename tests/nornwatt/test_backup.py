"""Export / import of a whole installation (nornwatt.backup)."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import threading
import zipfile
from pathlib import Path

import pytest

from nornwatt import backup
from nornwatt.storage import sqlite as storage_sqlite
from nornwatt.storage.sqlite import SCHEMA_VERSION, SqliteStorageBackend, online_backup
from nornwatt.support import age

PASS = "correct horse battery"
# A low scrypt work factor keeps the tests fast; the format is the same.
WF = 10

CONFIG = """\
tariffs:
  grid:
    type: flat_rate
    price_per_kwh: 0.30

devices:
  - id: grid_meter
    category: meter
    type: tasmota
    host: 127.0.0.1:9
    profile: iskra_mt175
    password: !secret meter_password

optimizer:
  horizon_hours: 4
"""
SECRET = "hunter2-very-secret"


async def _install(root: Path, *, rows: int = 50, config: str = CONFIG) -> tuple[Path, Path]:
    """An installation: config + secrets in root/config, DB and state files in root/data."""
    config_path = root / "config" / "config.yaml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(config)
    (config_path.parent / "secrets.yaml").write_text(f"meter_password: {SECRET}\n")
    db_path = root / "data" / "history.db"
    storage = SqliteStorageBackend(db_path)
    await storage.start()
    await storage.stop()
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE IF NOT EXISTS extra (n INTEGER)")
    conn.executemany("INSERT INTO extra VALUES (?)", [(i,) for i in range(rows)])
    conn.commit()
    conn.close()
    data = db_path.parent
    (data / "learned_models").mkdir()
    (data / "learned_models" / "baseline.json").write_text('{"weights": [1, 2, 3]}')
    (data / "entsoe").mkdir()
    (data / "entsoe" / "NL_x.npz").write_bytes(b"\x00\x01" * 100)
    (data / "options.json").write_text("{}")  # the Supervisor's, never exported
    return config_path, db_path


def _snapshot(*dirs: Path) -> dict[str, str]:
    out = {}
    for d in dirs:
        for p in sorted(d.rglob("*")):
            if p.is_file():
                out[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _counts(db: Path) -> dict[str, int]:
    conn = sqlite3.connect(db)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
    finally:
        conn.close()


async def _export(config_path: Path, db_path: Path, dest: Path) -> Path:
    made = await backup.build_export(config_path, db_path, PASS, work_factor=WF)
    made.replace(dest)
    return dest


def _upload(export: Path, db_path: Path) -> Path:
    """A copy of *export* where the API would put the upload."""
    work = backup.pending_dir(db_path)
    work.mkdir(parents=True, exist_ok=True)
    upload = work / "upload.nwbackup"
    upload.write_bytes(export.read_bytes())
    return upload


def _decrypted_zip(export: Path) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(age.decrypt_with_passphrase(export.read_bytes(), PASS)))


def _reencrypt(export: Path, change) -> Path:
    """*export* with its zip changed by *change(files, manifest)*."""
    with _decrypted_zip(export) as zf:
        files = {n: zf.read(n) for n in zf.namelist()}
    manifest = json.loads(files.pop("manifest.json"))
    change(files, manifest)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
        zf.writestr("manifest.json", json.dumps(manifest))
    out = export.with_name("changed.nwbackup")
    out.write_bytes(age.encrypt_with_passphrase(buf.getvalue(), PASS, work_factor=WF))
    return out


def _rehash(files: dict[str, bytes], manifest: dict, name: str) -> None:
    manifest["files"][name] = {"sha256": hashlib.sha256(files[name]).hexdigest(),
                               "size": len(files[name])}


# ── export ───────────────────────────────────────────────────────────────────

async def test_export_holds_config_secrets_db_and_state_files(tmp_path: Path) -> None:
    config_path, db_path = await _install(tmp_path / "a")
    export = await _export(config_path, db_path, tmp_path / "x.nwbackup")
    raw = export.read_bytes()
    assert raw.startswith(b"age-encryption.org/v1\n-> scrypt ")
    assert SECRET.encode() not in raw
    with _decrypted_zip(export) as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("manifest.json"))
        assert SECRET in zf.read("config/secrets.yaml").decode()
    assert names == {
        "manifest.json", "config/config.yaml", "config/secrets.yaml", "data/nornwatt.db",
        "data/learned_models/baseline.json", "data/entsoe/NL_x.npz",
    }
    assert manifest["format"] == backup.FORMAT
    assert manifest["schema_version"] == SCHEMA_VERSION
    assert set(manifest["files"]) == names - {"manifest.json"}
    # Nothing left behind in the data folder besides the export itself.
    assert not list((tmp_path / "a" / "data").glob(".nwbackup-*"))


def test_online_backup_is_consistent_while_writes_go_on(tmp_path: Path) -> None:
    """The writer holds one big transaction open (its pages already in the database
    file) while the backup starts, once per round.  The overlap is made by signals
    and the work is bounded (the writer commits only once the backup has been started,
    and the test fails if that did not hold), so the duration does not depend on thread scheduling.
    A writer committing flat out would starve the backup's read lock instead: the
    backup polls for it every 250 ms, and a lost race costs that much each time."""
    seed, txn_rows, rounds = 5_000, 302, 2
    db = tmp_path / "live.db"
    conn = sqlite3.connect(db)
    # No durability syncs on the test's own connections: the writer spills almost every
    # page of its transaction (each spill syncs the journal first), so on a runner whose
    # disk syncs slowly the test would take seconds.  The pages still reach the file.
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("CREATE TABLE t (a INTEGER, b TEXT)")
    conn.executemany("INSERT INTO t VALUES (?, ?)", [(i, "x" * 200) for i in range(seed)])
    conn.commit()
    conn.close()
    stop = threading.Event()
    go = threading.Event()  # the test asks for the next transaction
    mid_write = threading.Event()  # a transaction is open and not committed
    backup_started = threading.Event()  # set by the test just before the backup call
    backup_done = threading.Event()
    committed = threading.Semaphore(0)  # one release per commit
    overlapped: list[bool] = []  # per commit: the backup was under way when it came

    def writer() -> None:
        w = sqlite3.connect(db, timeout=30, isolation_level=None)
        # A tiny page cache pushes the pages of an open transaction into the database
        # file before the commit: a plain file copy taken now holds half a transaction.
        w.execute("PRAGMA cache_size=2")
        w.execute("PRAGMA synchronous=OFF")
        while go.wait(10) and not stop.is_set():
            go.clear()
            w.execute("BEGIN")
            w.executemany("INSERT INTO t VALUES (?, ?)", [(0, "y" * 200)] * txn_rows)
            mid_write.set()
            # Stays open until the test is about to start the backup, then a short hold
            # for the backup to reach its lock request.
            started = backup_started.wait(5)
            stop.wait(0.1)
            overlapped.append(started and not backup_done.is_set())
            w.execute("COMMIT")
            mid_write.clear()
            committed.release()
        w.close()

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        for n in range(rounds):
            backup_started.clear()
            backup_done.clear()
            go.set()
            assert mid_write.wait(5), "the writer does not write"
            backup_started.set()
            online_backup(db, tmp_path / f"copy{n}.db")  # waits for the open transaction
            backup_done.set()
            assert committed.acquire(timeout=5), "the writer did not commit"
            c = sqlite3.connect(tmp_path / f"copy{n}.db")
            assert c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            rows = c.execute("SELECT COUNT(*) FROM t").fetchone()[0]
            c.close()
            # Seed rows plus whole transactions only (the open one is in or out, not half).
            assert rows >= seed + txn_rows * n
            assert (rows - seed) % txn_rows == 0
    finally:
        stop.set()
        go.set()
        backup_started.set()
        thread.join()
    # A run in which a commit came before the backup had started proves nothing.
    assert overlapped == [True] * rounds


async def test_export_needs_a_passphrase_of_eight_characters(tmp_path: Path) -> None:
    config_path, db_path = await _install(tmp_path / "a")
    with pytest.raises(backup.BackupError):
        await backup.build_export(config_path, db_path, "short", work_factor=WF)


# ── import ───────────────────────────────────────────────────────────────────

async def test_round_trip_into_an_empty_installation(tmp_path: Path) -> None:
    config_path, db_path = await _install(tmp_path / "a")
    export = await _export(config_path, db_path, tmp_path / "x.nwbackup")

    target_config = tmp_path / "b" / "config" / "config.yaml"
    target_db = tmp_path / "b" / "data" / "nornwatt.db"
    report = backup.check_import(_upload(export, target_db), PASS, target_db)
    assert report.ok, report.errors
    assert report.notices == []
    assert report.files == 5
    # Checked, but nothing applied until confirmed: a start drops it.
    assert backup.pending_report(target_db)["ok"] is True
    assert not target_config.exists()

    assert backup.last_import(target_db) is None
    backup.confirm_pending(target_db)
    assert backup.apply_pending_import(target_config, target_db)
    last = backup.last_import(target_db)
    assert last["ok"] and last["files"] == 5 and last["applied_at"]
    assert target_config.read_text() == CONFIG
    assert SECRET in (target_config.parent / "secrets.yaml").read_text()
    assert (target_config.parent / "secrets.yaml").stat().st_mode & 0o777 == 0o600
    assert _counts(target_db) == _counts(db_path)
    data = target_db.parent
    assert (data / "learned_models" / "baseline.json").read_text() == '{"weights": [1, 2, 3]}'
    assert (data / "entsoe" / "NL_x.npz").exists()
    assert not backup.pending_dir(target_db).exists()
    # Older → same: the normal start still works on the imported database.
    storage = SqliteStorageBackend(target_db)
    await storage.start()
    await storage.stop()


async def test_apply_keeps_the_previous_state_in_pre_import(tmp_path: Path) -> None:
    config_path, db_path = await _install(tmp_path / "a", rows=10)
    export = await _export(config_path, db_path, tmp_path / "x.nwbackup")
    t_config, t_db = await _install(tmp_path / "b", rows=3,
                                    config=CONFIG.replace("horizon_hours: 4", "horizon_hours: 6"))
    (t_db.parent / "learned_models" / "only_in_b.json").write_text("{}")
    assert backup.check_import(_upload(export, t_db), PASS, t_db).ok
    backup.confirm_pending(t_db)
    assert backup.apply_pending_import(t_config, t_db)

    assert t_config.read_text() == CONFIG
    assert _counts(t_db)["extra"] == 10
    assert not (t_db.parent / "learned_models" / "only_in_b.json").exists()
    assert (t_db.parent / "options.json").exists()  # the add-on's own file stays
    previous = t_db.parent / backup.PREVIOUS_DIR
    assert "horizon_hours: 6" in (previous / "config" / "config.yaml").read_text()
    assert (previous / "config" / "secrets.yaml").exists()
    assert _counts(previous / "data" / "history.db")["extra"] == 3
    assert (previous / "data" / "learned_models" / "only_in_b.json").exists()

    # A second import replaces the older pre-import folder.
    assert backup.check_import(_upload(export, t_db), PASS, t_db).ok
    backup.confirm_pending(t_db)
    backup.apply_pending_import(t_config, t_db)
    assert _counts(previous / "data" / "history.db")["extra"] == 10


async def test_unconfirmed_import_is_dropped_at_start(tmp_path: Path) -> None:
    config_path, db_path = await _install(tmp_path / "a")
    export = await _export(config_path, db_path, tmp_path / "x.nwbackup")
    t_config, t_db = await _install(tmp_path / "b")
    before = _snapshot(tmp_path / "b")
    assert backup.check_import(_upload(export, t_db), PASS, t_db).ok
    assert not backup.apply_pending_import(t_config, t_db)
    assert _snapshot(tmp_path / "b") == before


def _newer_schema(files: dict[str, bytes], manifest: dict, tmp: Path) -> None:
    db = tmp / "newer.db"
    db.write_bytes(files["data/nornwatt.db"])
    conn = sqlite3.connect(db)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.commit()
    conn.close()
    files["data/nornwatt.db"] = db.read_bytes()
    _rehash(files, manifest, "data/nornwatt.db")
    manifest["nornwatt_version"] = "99.0.0-dev.20991231000000"


def _unknown_setting(files: dict[str, bytes], manifest: dict) -> None:
    files["config/config.yaml"] = (CONFIG + "brand_new_section:\n  enabled: true\n").encode()
    _rehash(files, manifest, "config/config.yaml")
    manifest["nornwatt_version"] = "99.0.0"


def _bad_hash(files: dict[str, bytes], manifest: dict) -> None:
    files["data/learned_models/baseline.json"] = b'{"weights": [6, 6, 6]}'


def _escape(files: dict[str, bytes], manifest: dict) -> None:
    files["data/../../evil.txt"] = b"x"
    _rehash(files, manifest, "data/../../evil.txt")


@pytest.mark.parametrize(("case", "message"), [
    ("newer_schema", "cannot read yet"),
    ("unknown_setting", "doesn't know yet"),
    ("bad_hash", "checksum"),
    ("wrong_passphrase", "could not be decrypted"),
    ("not_age", "could not be decrypted"),
    ("unknown_format", "format"),
    ("escape", "must not"),
])
async def test_refused_import_leaves_the_target_untouched(
    tmp_path: Path, case: str, message: str,
) -> None:
    config_path, db_path = await _install(tmp_path / "a")
    export = await _export(config_path, db_path, tmp_path / "x.nwbackup")
    if case == "newer_schema":
        export = _reencrypt(export, lambda f, m: _newer_schema(f, m, tmp_path))
    elif case == "unknown_setting":
        export = _reencrypt(export, _unknown_setting)
    elif case == "bad_hash":
        export = _reencrypt(export, _bad_hash)
    elif case == "escape":
        export = _reencrypt(export, _escape)
    elif case == "unknown_format":
        export = _reencrypt(export, lambda f, m: m.update(format=99))
    elif case == "not_age":
        export.write_bytes(b"PK\x03\x04 not encrypted")
    t_config, t_db = await _install(tmp_path / "b", rows=7)
    before = _snapshot(tmp_path / "b")

    passphrase = "wrong passphrase!" if case == "wrong_passphrase" else PASS
    report = backup.check_import(_upload(export, t_db), passphrase, t_db)
    assert not report.ok
    assert message in " ".join(report.errors)
    if case == "newer_schema":
        assert "99.0.0-dev.20991231000000 or newer" in report.errors[0]
    if case == "unknown_setting":
        assert any("brand_new_section" in e for e in report.errors)
    assert _snapshot(tmp_path / "b") == before
    assert not backup.pending_dir(t_db).exists()
    assert not (tmp_path / "evil.txt").exists()
    # A start afterwards changes nothing either.
    assert not backup.apply_pending_import(t_config, t_db)
    assert _snapshot(tmp_path / "b") == before


async def test_newer_version_with_the_same_schema_is_allowed_with_a_notice(tmp_path: Path) -> None:
    config_path, db_path = await _install(tmp_path / "a")
    export = await _export(config_path, db_path, tmp_path / "x.nwbackup")
    export = _reencrypt(export, lambda f, m: m.update(nornwatt_version="99.0.0-dev.1"))
    t_db = tmp_path / "b" / "data" / "nornwatt.db"
    report = backup.check_import(_upload(export, t_db), PASS, t_db)
    assert report.ok, report.errors
    assert report.source_version == "99.0.0-dev.1"
    assert len(report.notices) == 1
    assert "newer version (99.0.0-dev.1)" in report.notices[0]


async def test_older_database_is_migrated_at_the_first_start(tmp_path: Path, monkeypatch) -> None:
    config_path, db_path = await _install(tmp_path / "a")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version = 0")
    conn.commit()
    conn.close()
    export = await _export(config_path, db_path, tmp_path / "x.nwbackup")
    t_config = tmp_path / "b" / "config" / "config.yaml"
    t_db = tmp_path / "b" / "data" / "nornwatt.db"
    report = backup.check_import(_upload(export, t_db), PASS, t_db)
    assert report.ok and report.source_schema == 0
    backup.confirm_pending(t_db)
    backup.apply_pending_import(t_config, t_db)
    storage = SqliteStorageBackend(t_db)
    await storage.start()
    await storage.stop()
    conn = sqlite3.connect(t_db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == storage_sqlite.SCHEMA_VERSION
    conn.close()


@pytest.mark.parametrize(("older", "newer"), [
    ("0.2.0", "0.2.1"),
    ("0.2.0", "0.2.1-dev.20261129153012"),
    ("0.2.1-dev.20261129153012", "0.2.1"),
    ("0.2.1-dev.1", "0.2.1-dev.2"),
    ("0.2.0-dev+1a2b3c4", "0.2.0"),
    ("0.9", "0.10.0"),
])
def test_version_order(older: str, newer: str) -> None:
    assert backup.version_key(older) < backup.version_key(newer)


def test_unparseable_version_is_not_compared() -> None:
    assert backup.version_key("nightly") is None
    assert backup.version_key(None) is None


def test_data_files_skip_the_database_and_the_add_on_files(tmp_path: Path) -> None:
    data = tmp_path / "data"
    for name in ("history.db", "history.db-wal", "options.json", "energy-assistant.db",
                 "model.json.tmp", ".nwbackup-123.zip.part", "import-pending/files/x",
                 "pre-import/data/y", "learned_models/a.json", "zendure/b.json"):
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        (data / name).write_text("x")
    found = {p.relative_to(data).as_posix() for p in backup.data_files(data, data / "history.db")}
    assert found == {"learned_models/a.json", "zendure/b.json"}
