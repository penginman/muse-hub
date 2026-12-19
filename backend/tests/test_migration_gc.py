"""Schema migration versioning + attachment GC (#36)."""

import os
import sqlite3
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.core import db as db_module
from app.services import attachment_gc_service as gc
from app.services import backup_service as backup

NOW = time.time()
DAY = 86400


@pytest.fixture()
def temp_engine(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'muse.db'}")
    monkeypatch.setattr(db_module, "engine", engine)
    yield engine
    engine.dispose()


def _versions(engine):
    with engine.connect() as conn:
        return [row[0] for row in conn.execute(
            text("SELECT version FROM schema_version ORDER BY version"))]


def test_fresh_db_records_all_migrations_without_snapshot(temp_engine, monkeypatch):
    calls = []
    monkeypatch.setattr(backup, "snapshot_before_schema_migration",
                        lambda *a, **k: calls.append(a))
    db_module.init_db()
    assert _versions(temp_engine) == [m[0] for m in db_module.MIGRATIONS]
    assert db_module.current_schema_version() == db_module.LATEST_SCHEMA_VERSION
    assert calls == []  # fresh install: nothing to roll back to
    db_module.init_db()  # second boot: nothing pending, no re-record
    assert _versions(temp_engine) == [m[0] for m in db_module.MIGRATIONS]
    assert calls == []


def test_legacy_db_snapshots_before_baseline(temp_engine, monkeypatch):
    db_module.init_db()
    with temp_engine.begin() as conn:  # simulate pre-versioning database
        conn.execute(text("DROP TABLE schema_version"))
    calls = []
    monkeypatch.setattr(backup, "snapshot_before_schema_migration",
                        lambda *a, **k: calls.append(a))
    db_module.init_db()
    assert calls == [(0, db_module.LATEST_SCHEMA_VERSION)]
    assert _versions(temp_engine) == [m[0] for m in db_module.MIGRATIONS]


def test_snapshot_failure_stops_migration(temp_engine, monkeypatch):
    db_module.init_db()
    with temp_engine.begin() as conn:
        conn.execute(text("DELETE FROM schema_version"))

    def boom(*_a, **_k):
        raise backup.BackupError("no rollback point")

    monkeypatch.setattr(backup, "snapshot_before_schema_migration", boom)
    with pytest.raises(backup.BackupError):
        db_module.init_db()
    assert _versions(temp_engine) == []  # nothing migrated, nothing recorded


def test_newer_schema_refuses_startup(temp_engine):
    db_module.init_db()
    with temp_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO schema_version (version, name) VALUES (999, 'future')"))
    with pytest.raises(RuntimeError, match="高于当前代码"):
        db_module.init_db()


def test_schema_snapshot_helper_names_transition(tmp_path, monkeypatch):
    db_file = tmp_path / "muse.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(backup.settings, "enable_backup", True)
    created = backup.snapshot_before_schema_migration(
        3, 5, db_file=db_file, backup_dir=tmp_path / "backups")
    assert created is not None
    assert created.name.startswith("muse-preupgrade-schema3-to-5-")
    assert backup.parse_snapshot_name(created.name)[0] == "preupgrade"
    # No transition / disabled backup: no snapshot.
    assert backup.snapshot_before_schema_migration(
        5, 5, db_file=db_file, backup_dir=tmp_path / "backups") is None
    monkeypatch.setattr(backup.settings, "enable_backup", False)
    assert backup.snapshot_before_schema_migration(
        3, 5, db_file=db_file, backup_dir=tmp_path / "backups") is None


def _upload(directory: Path, name: str, age_days: float, size: int = 10) -> Path:
    path = directory / name
    path.write_bytes(b"x" * size)
    path.with_suffix(path.suffix + ".meta.json").write_text("{}", encoding="utf-8")
    stamp = NOW - age_days * DAY
    os.utime(path, (stamp, stamp))
    return path


@pytest.fixture()
def gc_env(tmp_path):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    db_file = tmp_path / "muse.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, "
                 "content TEXT, meta_json TEXT)")
    conn.execute("CREATE TABLE agents (id INTEGER PRIMARY KEY, "
                 "custom_avatar_file_id VARCHAR(64))")
    conn.execute("INSERT INTO messages VALUES (1, 'see /api/media/"
                 + "a" * 32 + ".png', '{}')")
    conn.execute("INSERT INTO agents VALUES (1, ?)", ("b" * 32 + ".jpg",))
    conn.commit()
    conn.close()
    return uploads, db_file


def test_gc_deletes_only_old_orphans(gc_env):
    uploads, db_file = gc_env
    referenced_old = _upload(uploads, "a" * 32 + ".png", age_days=30)
    avatar_old = _upload(uploads, "b" * 32 + ".jpg", age_days=30)
    orphan_old = _upload(uploads, "c" * 32 + ".png", age_days=8)
    orphan_young = _upload(uploads, "d" * 32 + ".png", age_days=1)
    foreign = uploads / "keep-me.txt"
    foreign.write_text("not ours", encoding="utf-8")
    os.utime(foreign, (NOW - 90 * DAY, NOW - 90 * DAY))
    stray_sidecar = uploads / ("e" * 32 + ".png.meta.json")
    stray_sidecar.write_text("{}", encoding="utf-8")
    os.utime(stray_sidecar, (NOW - 8 * DAY, NOW - 8 * DAY))

    report = gc.run_gc_once(uploads=uploads, db_file=db_file, now=NOW)
    assert report["scanned"] == 4
    assert report["referenced"] == 2
    assert report["orphans"] == 2
    assert report["deleted"] == 1
    assert not orphan_old.exists()
    assert not orphan_old.with_suffix(".png.meta.json").exists()
    assert referenced_old.exists() and avatar_old.exists()
    assert orphan_young.exists()  # inside 7-day grace
    assert foreign.exists()  # not a managed file_id
    assert not stray_sidecar.exists()


def test_gc_dry_run_and_quota_watermark(gc_env):
    uploads, db_file = gc_env
    _upload(uploads, "a" * 32 + ".png", age_days=30, size=900)
    orphan = _upload(uploads, "c" * 32 + ".png", age_days=8, size=100)
    report = gc.run_gc_once(uploads=uploads, db_file=db_file, now=NOW,
                            quota_bytes=1000, dry_run=True)
    assert report["deleted"] == 1 and orphan.exists()  # dry run deletes nothing
    assert report["usage_bytes"] == 900
    assert report["quota_level"] == "warn"  # >= 80% of quota
    report = gc.run_gc_once(uploads=uploads, db_file=db_file, now=NOW,
                            quota_bytes=800)
    assert not orphan.exists()
    assert report["quota_level"] == "over"  # referenced files never swept for quota
    assert gc.quota_level(10, 0, 80) == "ok"  # unlimited
