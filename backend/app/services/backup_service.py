"""Automatic consistent SQLite snapshots with daily/weekly rotation.

Snapshots are taken with ``VACUUM INTO`` so a snapshot is transactionally
consistent even while the app is writing in WAL mode; copying ``muse.db``
by hand is not. Only the database file is snapshotted: ``uploads/``,
``profiles/`` and the ``.env`` secrets are separate parts of the recovery
unit and must be backed up separately (see docs/guide/backup-restore.md).
"""

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.config import BACKEND_DIR, settings

logger = logging.getLogger(__name__)

DAILY_KEEP = 7
WEEKLY_KEEP = 4
PREUPGRADE_KEEP = 4
STATUS_FILENAME = "last-backup.json"
VERSION_MARKER_FILENAME = ".last-run-version"
_SNAPSHOT_RE = re.compile(
    r"^muse-(?P<reason>scheduled|manual|preupgrade)"
    r"(?:-[A-Za-z0-9.+-]+)?-(?P<stamp>\d{8}-\d{6})Z(?:-\d+)?\.db$"
)
_snapshot_lock = threading.Lock()


class BackupError(RuntimeError):
    """A snapshot could not be created or verified."""


def resolve_db_path(raw: str | None = None) -> Path | None:
    """Resolve DB_PATH the same way core.db does; None for in-memory DBs."""
    value = (settings.db_path if raw is None else raw).strip()
    if not value or value == ":memory:":
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = BACKEND_DIR / path
    return path


def resolve_backup_dir(db_file: Path, raw: str | None = None) -> Path:
    """Snapshot directory: BACKUP_DIR if set, else ``backups/`` beside the DB."""
    value = (settings.backup_dir if raw is None else raw).strip()
    if not value:
        return db_file.parent / "backups"
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = BACKEND_DIR / path
    return path


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _snapshot_name(reason: str, now: datetime, version: str | None) -> str:
    stamp = now.strftime("%Y%m%d-%H%M%S")
    if reason == "preupgrade" and version:
        safe = re.sub(r"[^A-Za-z0-9.+]+", "-", version).strip("-") or "unknown"
        return f"muse-preupgrade-{safe}-{stamp}Z.db"
    return f"muse-{reason}-{stamp}Z.db"


def parse_snapshot_name(name: str) -> tuple[str, datetime] | None:
    """Return (reason, timestamp) for our snapshot names, else None."""
    match = _SNAPSHOT_RE.match(name)
    if not match:
        return None
    try:
        stamp = datetime.strptime(match.group("stamp"), "%Y%m%d-%H%M%S")
    except ValueError:
        return None
    return match.group("reason"), stamp.replace(tzinfo=timezone.utc)


def _verify_snapshot(path: Path) -> None:
    """Raise BackupError unless the snapshot passes integrity_check."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise BackupError(f"快照校验失败 {path.name}: {exc}") from exc
    if not row or row[0] != "ok":
        raise BackupError(f"快照 integrity_check 未通过 {path.name}: {row}")


def _vacuum_into(db_file: Path, target: Path) -> None:
    """Write a consistent copy of db_file to target via VACUUM INTO."""
    escaped = str(target).replace("'", "''")
    try:
        conn = sqlite3.connect(str(db_file), timeout=30)
        try:
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute(f"VACUUM INTO '{escaped}'")
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise BackupError(f"VACUUM INTO 失败: {exc}") from exc


def _write_status(backup_dir: Path, ok: bool, reason: str,
                  file_name: str | None, error: str | None) -> None:
    """Record the last backup outcome beside the snapshots (no secrets)."""
    payload = {
        "ok": ok, "reason": reason, "file": file_name, "error": error,
        "at": _utcnow().isoformat(),
    }
    try:
        tmp = backup_dir / f".{STATUS_FILENAME}.{uuid.uuid4().hex}.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, backup_dir / STATUS_FILENAME)
    except OSError:
        logger.warning("无法写入备份状态文件 %s", backup_dir, exc_info=True)


def create_snapshot(reason: str = "scheduled", *, db_file: Path | None = None,
                    backup_dir: Path | None = None, now: datetime | None = None,
                    version: str | None = None) -> Path | None:
    """Create one verified snapshot; None when there is no DB file yet.

    Raises BackupError on any failure so callers can surface it instead
    of silently running without backups.
    """
    source = db_file if db_file is not None else resolve_db_path()
    if source is None or not source.is_file():
        logger.info("跳过备份：数据库文件不存在（全新安装或内存库）")
        return None
    directory = backup_dir if backup_dir is not None else resolve_backup_dir(source)
    moment = now or _utcnow()
    with _snapshot_lock:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            os.chmod(directory, 0o700)
        except OSError as exc:
            raise BackupError(f"备份目录不可用 {directory}: {exc}") from exc
        target = directory / _snapshot_name(reason, moment, version)
        suffix = 2
        while target.exists():
            target = directory / f"{target.stem}-{suffix}{target.suffix}"
            suffix += 1
        tmp = directory / f".tmp-{uuid.uuid4().hex}.db"
        try:
            _vacuum_into(source, tmp)
            _verify_snapshot(tmp)
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    logger.info("已生成%s快照 %s", reason, target.name)
    return target


def _list_snapshots(backup_dir: Path) -> list[tuple[str, datetime, Path]]:
    entries = []
    if not backup_dir.is_dir():
        return entries
    for path in backup_dir.iterdir():
        parsed = parse_snapshot_name(path.name)
        if parsed and path.is_file():
            entries.append((parsed[0], parsed[1], path))
    return sorted(entries, key=lambda item: item[1], reverse=True)


def rotate_snapshots(backup_dir: Path, *, now: datetime | None = None,
                     daily_keep: int = DAILY_KEEP, weekly_keep: int = WEEKLY_KEEP,
                     preupgrade_keep: int = PREUPGRADE_KEEP) -> list[Path]:
    """Keep newest-per-day for daily_keep days, then newest-per-week.

    Pre-upgrade snapshots are exempt from the daily/weekly rule and keep
    their newest ``preupgrade_keep``. Files that are not our snapshots
    are never touched. Returns the deleted paths.
    """
    moment = now or _utcnow()
    entries = _list_snapshots(backup_dir)
    keep: set[Path] = set()
    if entries:
        keep.add(entries[0][2])  # never delete the newest snapshot overall
    regular = [e for e in entries if e[0] != "preupgrade"]
    daily_start = moment.date() - timedelta(days=daily_keep - 1)
    seen_days: set = set()
    for _reason, stamp, path in regular:
        if stamp.date() >= daily_start and stamp.date() not in seen_days:
            seen_days.add(stamp.date())
            keep.add(path)
    seen_weeks: set = set()
    for _reason, stamp, path in regular:
        if stamp.date() >= daily_start:
            continue
        week = stamp.isocalendar()[:2]
        if week not in seen_weeks and len(seen_weeks) < weekly_keep:
            seen_weeks.add(week)
            keep.add(path)
    preupgrade = [e for e in entries if e[0] == "preupgrade"]
    keep.update(path for _r, _s, path in preupgrade[:preupgrade_keep])
    deleted = []
    for _reason, _stamp, path in entries:
        if path not in keep:
            path.unlink(missing_ok=True)
            deleted.append(path)
    if deleted:
        logger.info("备份轮转删除 %d 份过期快照", len(deleted))
    return deleted


def snapshot_due(backup_dir: Path, *, now: datetime | None = None,
                 interval: timedelta | None = None) -> bool:
    """True when no scheduled/manual snapshot exists within the interval."""
    moment = now or _utcnow()
    window = interval or timedelta(hours=settings.backup_interval_hours)
    for reason, stamp, _path in _list_snapshots(backup_dir):
        if reason in ("scheduled", "manual"):
            return moment - stamp >= window
    return True


def run_scheduled_once(*, db_file: Path | None = None,
                       backup_dir: Path | None = None,
                       now: datetime | None = None) -> Path | None:
    """Take a scheduled snapshot if due, rotate, and record the outcome."""
    source = db_file if db_file is not None else resolve_db_path()
    if source is None:
        return None
    directory = backup_dir if backup_dir is not None else resolve_backup_dir(source)
    if not snapshot_due(directory, now=now):
        return None
    try:
        created = create_snapshot("scheduled", db_file=source,
                                  backup_dir=directory, now=now)
        if created is not None:
            rotate_snapshots(directory, now=now)
    except BackupError as exc:
        if directory.is_dir():
            _write_status(directory, False, "scheduled", None, str(exc))
        raise
    if created is not None:
        _write_status(directory, True, "scheduled", created.name, None)
    return created


async def backup_loop() -> None:
    """Check hourly (or per interval) and snapshot when due; never crash."""
    interval = timedelta(hours=settings.backup_interval_hours)
    check_seconds = max(60.0, min(3600.0, interval.total_seconds()))
    while True:
        try:
            await asyncio.to_thread(run_scheduled_once)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("定时备份失败，将在下个周期重试")
        await asyncio.sleep(check_seconds)


def _marker_path(backup_dir: Path) -> Path:
    return backup_dir / VERSION_MARKER_FILENAME


def snapshot_before_upgrade_if_needed(*, db_file: Path | None = None,
                                     backup_dir: Path | None = None,
                                     version: str | None = None) -> Path | None:
    """Snapshot before migrations when the app version changed.

    Must run before init_db(). A missing marker with an existing DB is
    treated as an upgrade (first run of this feature). Failure raises
    BackupError so startup stops visibly instead of migrating without a
    rollback point; set ENABLE_BACKUP=false to proceed knowingly.
    """
    if not settings.enable_backup:
        return None
    source = db_file if db_file is not None else resolve_db_path()
    if source is None or not source.is_file():
        return None
    directory = backup_dir if backup_dir is not None else resolve_backup_dir(source)
    current = version or settings.app_version
    marker = _marker_path(directory)
    try:
        previous = marker.read_text(encoding="utf-8").strip()
    except OSError:
        previous = ""
    if previous == current:
        return None
    try:
        created = create_snapshot("preupgrade", db_file=source,
                                  backup_dir=directory, version=current)
        if created is not None:
            rotate_snapshots(directory)
            _write_status(directory, True, "preupgrade", created.name, None)
        return created
    except BackupError as exc:
        if directory.is_dir():
            _write_status(directory, False, "preupgrade", None, str(exc))
        raise BackupError(
            f"升级前快照失败，已停止启动以免无回滚点迁移：{exc}。"
            "修复备份目录后重启，或设置 ENABLE_BACKUP=false 跳过。"
        ) from exc


def snapshot_before_schema_migration(current: int, target: int, *,
                                     db_file: Path | None = None,
                                     backup_dir: Path | None = None) -> Path | None:
    """Snapshot before pending schema migrations run (init_db hook).

    Ties the rollback point to the schema transition itself, so a
    migration shipped without an app-version bump still gets one.
    Failure raises BackupError: startup must stop visibly rather than
    migrate with no way back. ENABLE_BACKUP=false proceeds knowingly.
    """
    if not settings.enable_backup or current >= target:
        return None
    source = db_file if db_file is not None else resolve_db_path()
    if source is None or not source.is_file():
        return None
    directory = backup_dir if backup_dir is not None else resolve_backup_dir(source)
    try:
        created = create_snapshot(
            "preupgrade", db_file=source, backup_dir=directory,
            version=f"schema{current}-to-{target}")
        if created is not None:
            rotate_snapshots(directory)
            _write_status(directory, True, "preupgrade", created.name, None)
        return created
    except BackupError as exc:
        if directory.is_dir():
            _write_status(directory, False, "preupgrade", None, str(exc))
        raise BackupError(
            f"schema {current}→{target} 迁移前快照失败，已停止启动以免无回滚点迁移：{exc}。"
            "修复备份目录后重启，或设置 ENABLE_BACKUP=false 跳过。"
        ) from exc


def record_version_marker(*, db_file: Path | None = None,
                          backup_dir: Path | None = None,
                          version: str | None = None) -> None:
    """Remember the version that last started successfully (post-init_db)."""
    if not settings.enable_backup:
        return
    source = db_file if db_file is not None else resolve_db_path()
    if source is None:
        return
    directory = backup_dir if backup_dir is not None else resolve_backup_dir(source)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        _marker_path(directory).write_text(
            (version or settings.app_version) + "\n", encoding="utf-8")
    except OSError:
        logger.warning("无法写入版本标记 %s", directory, exc_info=True)


def main() -> int:
    """Manual snapshot: ``python -m app.services.backup_service``."""
    try:
        created = create_snapshot("manual")
        if created is None:
            print("未生成快照：数据库文件不存在")
            return 1
        rotate_snapshots(created.parent)
        _write_status(created.parent, True, "manual", created.name, None)
    except BackupError as exc:
        print(f"备份失败：{exc}")
        return 1
    print(created)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
