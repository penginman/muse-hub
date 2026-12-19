"""Automatic consistent snapshots: VACUUM INTO, rotation, pre-upgrade."""

import json
import sqlite3
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services import backup_service as backup

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def _make_db(path: Path, rows: int = 3) -> Path:
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    conn.executemany("INSERT INTO items (name) VALUES (?)",
                     [(f"item-{i}",) for i in range(rows)])
    conn.commit()
    conn.close()
    return path


def _touch_snapshot(directory: Path, reason: str, stamp: datetime,
                    version: str = "") -> Path:
    middle = f"-{version}" if version else ""
    name = f"muse-{reason}{middle}-{stamp.strftime('%Y%m%d-%H%M%S')}Z.db"
    path = directory / name
    path.write_bytes(b"snapshot")
    return path


def test_snapshot_is_consistent_verified_and_private(tmp_path):
    db_file = _make_db(tmp_path / "muse.db")
    # Keep a writer connection open with WAL data not yet checkpointed:
    # VACUUM INTO must still see every committed row.
    writer = sqlite3.connect(str(db_file))
    writer.execute("INSERT INTO items (name) VALUES ('wal-row')")
    writer.commit()
    try:
        created = backup.create_snapshot(
            "scheduled", db_file=db_file, backup_dir=tmp_path / "backups", now=NOW)
    finally:
        writer.close()
    assert created is not None
    assert created.name == "muse-scheduled-20261219-120000Z.db"
    assert stat.S_IMODE(created.stat().st_mode) == 0o600
    assert stat.S_IMODE(created.parent.stat().st_mode) == 0o700
    conn = sqlite3.connect(f"file:{created}?mode=ro", uri=True)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        names = [row[0] for row in conn.execute("SELECT name FROM items ORDER BY id")]
    finally:
        conn.close()
    assert names == ["item-0", "item-1", "item-2", "wal-row"]


def test_snapshot_missing_or_memory_db_returns_none(tmp_path):
    assert backup.create_snapshot(
        db_file=tmp_path / "nope.db", backup_dir=tmp_path / "backups") is None
    assert backup.resolve_db_path(":memory:") is None


def test_snapshot_failure_raises_and_records_status(tmp_path):
    db_file = tmp_path / "muse.db"
    db_file.write_bytes(b"this is not sqlite at all" * 64)
    with pytest.raises(backup.BackupError):
        backup.run_scheduled_once(
            db_file=db_file, backup_dir=tmp_path / "backups", now=NOW)
    status = json.loads(
        (tmp_path / "backups" / backup.STATUS_FILENAME).read_text(encoding="utf-8"))
    assert status["ok"] is False and status["error"]
    # No half-written snapshot or temp file is left behind.
    leftovers = [p.name for p in (tmp_path / "backups").iterdir()
                 if p.name.endswith(".db")]
    assert leftovers == []


def test_scheduled_once_due_logic_and_status(tmp_path):
    db_file = _make_db(tmp_path / "muse.db")
    directory = tmp_path / "backups"
    created = backup.run_scheduled_once(db_file=db_file, backup_dir=directory, now=NOW)
    assert created is not None and created.is_file()
    status = json.loads(
        (directory / backup.STATUS_FILENAME).read_text(encoding="utf-8"))
    assert status["ok"] is True and status["file"] == created.name
    # Not due again within the interval; due after it.
    assert backup.run_scheduled_once(
        db_file=db_file, backup_dir=directory, now=NOW + timedelta(hours=1)) is None
    later = backup.run_scheduled_once(
        db_file=db_file, backup_dir=directory, now=NOW + timedelta(hours=25))
    assert later is not None and later != created


def test_rotation_keeps_7_days_plus_4_weeks(tmp_path):
    directory = tmp_path / "backups"
    directory.mkdir()
    keep, drop = [], []
    for days_ago in range(7):  # daily window: 12-13 .. 12-19
        keep.append(_touch_snapshot(
            directory, "scheduled", NOW - timedelta(days=days_ago)))
    # Older same-day duplicate inside the daily window is rotated out.
    drop.append(_touch_snapshot(directory, "scheduled", NOW - timedelta(hours=6)))
    for days_ago in (7, 14, 21, 28):  # newest of each of 4 older weeks
        keep.append(_touch_snapshot(
            directory, "scheduled", NOW - timedelta(days=days_ago)))
    drop.append(_touch_snapshot(directory, "scheduled", NOW - timedelta(days=35)))
    drop.append(_touch_snapshot(directory, "scheduled", NOW - timedelta(days=80)))
    for days_ago in (1, 10, 20, 30):  # pre-upgrade: newest 4 exempt
        keep.append(_touch_snapshot(
            directory, "preupgrade", NOW - timedelta(days=days_ago), "1.0.0"))
    drop.append(_touch_snapshot(
        directory, "preupgrade", NOW - timedelta(days=40), "0.9.0"))
    unrelated = directory / "notes.txt"
    unrelated.write_text("keep me", encoding="utf-8")

    deleted = backup.rotate_snapshots(directory, now=NOW)

    assert sorted(p.name for p in deleted) == sorted(p.name for p in drop)
    assert all(path.is_file() for path in keep)
    assert unrelated.is_file()


def test_preupgrade_snapshot_on_version_change(tmp_path, monkeypatch):
    monkeypatch.setattr(backup.settings, "enable_backup", True)
    db_file = _make_db(tmp_path / "muse.db")
    directory = tmp_path / "backups"
    # Existing DB, no marker yet (first run of this feature): snapshot.
    created = backup.snapshot_before_upgrade_if_needed(
        db_file=db_file, backup_dir=directory, version="2.0.0")
    assert created is not None and "preupgrade-2.0.0" in created.name
    backup.record_version_marker(
        db_file=db_file, backup_dir=directory, version="2.0.0")
    # Same version restarts without another snapshot.
    assert backup.snapshot_before_upgrade_if_needed(
        db_file=db_file, backup_dir=directory, version="2.0.0") is None
    # Next upgrade snapshots again, labelled with the target version.
    upgraded = backup.snapshot_before_upgrade_if_needed(
        db_file=db_file, backup_dir=directory, version="2.1.0")
    assert upgraded is not None and "preupgrade-2.1.0" in upgraded.name


def test_preupgrade_skips_fresh_install_and_disabled(tmp_path, monkeypatch):
    monkeypatch.setattr(backup.settings, "enable_backup", True)
    assert backup.snapshot_before_upgrade_if_needed(
        db_file=tmp_path / "muse.db", backup_dir=tmp_path / "backups",
        version="2.0.0") is None
    monkeypatch.setattr(backup.settings, "enable_backup", False)
    db_file = _make_db(tmp_path / "muse.db")
    assert backup.snapshot_before_upgrade_if_needed(
        db_file=db_file, backup_dir=tmp_path / "backups", version="2.0.0") is None


def test_preupgrade_failure_blocks_with_escape_hatch(tmp_path, monkeypatch):
    monkeypatch.setattr(backup.settings, "enable_backup", True)
    db_file = tmp_path / "muse.db"
    db_file.write_bytes(b"garbage" * 128)
    with pytest.raises(backup.BackupError, match="ENABLE_BACKUP=false"):
        backup.snapshot_before_upgrade_if_needed(
            db_file=db_file, backup_dir=tmp_path / "backups", version="2.0.0")


def test_parse_snapshot_name():
    assert backup.parse_snapshot_name("muse-scheduled-20261219-120000Z.db") == (
        "scheduled", NOW)
    parsed = backup.parse_snapshot_name(
        "muse-preupgrade-1.1.18+pengin.1-20261219-120000Z.db")
    assert parsed == ("preupgrade", NOW)
    assert backup.parse_snapshot_name("muse.db") is None
    assert backup.parse_snapshot_name("muse-scheduled-20261319-120000Z.db") is None
