"""Garbage-collect unreferenced uploads and report quota watermark.

An upload is referenced when its file_id appears anywhere in the
database text (message meta/content, agent avatar, task artifacts,
...). Scanning every text column errs on the safe side: a false
positive only keeps a file, a false negative would delete a live
attachment. Unreferenced files are deleted only after a grace period
(default 7 days) so a just-uploaded file that is not attached yet --
or a message still in flight -- is never swept.

Quota is a watermark, not a hard cap: when UPLOADS_QUOTA_BYTES is set,
each run reports ok/warn/over so disk growth is visible in logs and
audit before the disk fills. Referenced files are never deleted to
meet quota.
"""

import asyncio
import logging
import re
import sqlite3
import time
from pathlib import Path

from app.core.config import settings
from app.core.logging_config import audit
from app.services import backup_service, media_service

logger = logging.getLogger(__name__)

_FILE_ID_IN_TEXT = re.compile(r"[a-f0-9]{32}\.[a-z0-9]{2,5}")
_TEXT_TYPES = ("TEXT", "VARCHAR", "CHAR", "CLOB", "JSON")


def collect_referenced_file_ids(db_file: Path | None = None) -> set[str]:
    """Every file_id mentioned in any database text column."""
    source = db_file if db_file is not None else backup_service.resolve_db_path()
    if source is None or not source.is_file():
        return set()
    referenced: set[str] = set()
    conn = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=30)
    try:
        tables = [str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name != 'schema_version'")]
        for table in tables:
            columns = [
                str(row[1]) for row in conn.execute(
                    f'PRAGMA table_info("{table}")')
                if any(kind in str(row[2]).upper() for kind in _TEXT_TYPES)
            ]
            for column in columns:
                cursor = conn.execute(
                    f'SELECT "{column}" FROM "{table}" '
                    f'WHERE "{column}" IS NOT NULL')
                while rows := cursor.fetchmany(1000):
                    for (value,) in rows:
                        if isinstance(value, str) and "." in value:
                            referenced.update(_FILE_ID_IN_TEXT.findall(value))
    finally:
        conn.close()
    return referenced


def _sidecar(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".meta.json")


def quota_level(usage_bytes: int, quota_bytes: int, warn_percent: int) -> str:
    """Watermark level: ok, warn (>= warn_percent of quota) or over."""
    if quota_bytes <= 0:
        return "ok"
    if usage_bytes >= quota_bytes:
        return "over"
    if usage_bytes * 100 >= quota_bytes * warn_percent:
        return "warn"
    return "ok"


def run_gc_once(*, uploads: Path | None = None, db_file: Path | None = None,
                now: float | None = None, grace_days: int | None = None,
                quota_bytes: int | None = None, dry_run: bool = False) -> dict:
    """One GC pass; returns the report dict (also audit-logged)."""
    directory = uploads if uploads is not None else media_service.uploads_dir()
    moment = time.time() if now is None else now
    grace_seconds = (settings.attachment_gc_grace_days
                     if grace_days is None else grace_days) * 86400
    quota = settings.uploads_quota_bytes if quota_bytes is None else quota_bytes
    referenced = collect_referenced_file_ids(db_file)

    scanned = orphans = deleted = 0
    usage_bytes = freed_bytes = 0
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if not path.is_file() or not media_service.FILE_ID_RE.fullmatch(path.name):
                continue
            scanned += 1
            size = path.stat().st_size
            usage_bytes += size
            if path.name in referenced:
                continue
            orphans += 1
            if moment - path.stat().st_mtime < grace_seconds:
                continue  # inside grace: may not be attached yet
            if not dry_run:
                path.unlink(missing_ok=True)
                _sidecar(path).unlink(missing_ok=True)
            deleted += 1
            freed_bytes += size
            usage_bytes -= size
        # Sidecars whose file is already gone are pure litter.
        for path in sorted(directory.glob("*.meta.json")):
            base = path.name[: -len(".meta.json")]
            if media_service.FILE_ID_RE.fullmatch(base) and not (directory / base).exists():
                if moment - path.stat().st_mtime >= grace_seconds and not dry_run:
                    path.unlink(missing_ok=True)

    report = {
        "scanned": scanned,
        "referenced": scanned - orphans,
        "orphans": orphans,
        "deleted": deleted,
        "freed_bytes": freed_bytes,
        "usage_bytes": usage_bytes,
        "quota_bytes": quota,
        "quota_level": quota_level(
            usage_bytes, quota, settings.uploads_quota_warn_percent),
        "dry_run": dry_run,
    }
    if report["quota_level"] != "ok":
        logger.warning(
            "uploads 配额水位 %s：已用 %d / 配额 %d 字节（GC 后）",
            report["quota_level"], usage_bytes, quota)
    if deleted or report["quota_level"] != "ok":
        audit("attachment.gc", actor="gc", **report)
    logger.info("附件 GC 完成：%s", report)
    return report


async def attachment_gc_loop() -> None:
    """Run GC on the configured interval; never crash the app."""
    interval = settings.attachment_gc_interval_hours * 3600
    while True:
        try:
            await asyncio.to_thread(run_gc_once)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("附件 GC 失败，将在下个周期重试")
        await asyncio.sleep(interval)


def main() -> int:
    """Manual pass: ``python -m app.services.attachment_gc_service [--dry-run]``."""
    import json
    import sys

    print(json.dumps(run_gc_once(dry_run="--dry-run" in sys.argv),
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
