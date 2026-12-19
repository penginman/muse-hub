"""Per-channel shared workspace: server files, git history and VM sync.

The server copy is the source of truth.  Before a direct agent is triggered
the Markdown files are copied into its VM at
``workspace/hub-shared/channel-<id>/``; only the channel supervisor's copy is
pulled back afterwards (single writer), other members get a read-only
snapshot whose edits are never collected.  Every sync outcome is recorded so
the UI can show it, and a sync failure never blocks chat.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.models import Agent, Channel, ChannelMember, ContextItem
from app.services import muse_direct_client

logger = logging.getLogger(__name__)

WORKSPACE_FILES = ("README.md", "MEMORY.md", "STATUS.md", "decisions.md", "RULES.md")
MAX_FILE_BYTES = 512 * 1024
_KIND_LABELS = {
    "thread_summary": "阶段摘要",
    "decision": "结论",
    "fact": "事实",
    "open_question": "待决问题",
}
_locks: dict[int, threading.RLock] = {}
_locks_guard = threading.Lock()
_git_missing = False
NO_HISTORY_NOTE = "无版本历史（服务器未安装 git，文件已同步）"


def _note_git_missing() -> None:
    """Remember git is unavailable so sync degrades instead of failing."""
    global _git_missing
    if not _git_missing:
        logger.warning("git not available; shared workspace syncs without history")
    _git_missing = True


def git_history_available() -> bool:
    """Whether server-side git auto-commit can run in this environment."""
    return not _git_missing and shutil.which("git") is not None


def _lock_for(channel_id: int) -> threading.RLock:
    """Return the per-channel lock serializing server-side file/git access."""
    with _locks_guard:
        return _locks.setdefault(channel_id, threading.RLock())


def workspace_root() -> Path:
    """Root holding every channel workspace; defaults beside the SQLite DB."""
    configured = (getattr(settings, "shared_workspace_dir", "") or "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path(settings.db_path).expanduser().parent / "shared-workspaces"


def channel_dir(channel_id: int) -> Path:
    """Server directory for one channel's shared workspace git repo."""
    return workspace_root() / f"channel-{int(channel_id)}"


def vm_workspace_path(channel_id: int) -> str:
    """Path inside an agent VM where the snapshot is synced."""
    return f"workspace/hub-shared/channel-{int(channel_id)}"


def supervisor_agent(db: Session, channel: Channel) -> Agent | None:
    """Resolve the single writer: default agent first, then supervisor role."""
    if channel.default_agent_id is not None:
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel.id,
            ChannelMember.agent_id == channel.default_agent_id,
        ))
        if member is not None:
            return db.get(Agent, channel.default_agent_id)
    member = db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel.id,
        ChannelMember.channel_role == "supervisor",
    ).order_by(ChannelMember.id.asc()).limit(1))
    return db.get(Agent, member.agent_id) if member is not None else None


def is_supervisor(db: Session, channel: Channel, agent_id: int) -> bool:
    """Whether this agent is the channel's single workspace writer."""
    supervisor = supervisor_agent(db, channel)
    return supervisor is not None and supervisor.id == agent_id


def prompt_context(db: Session, channel: Channel, agent_id: int) -> dict:
    """Describe the workspace for prompt assembly (path + writer role)."""
    supervisor = supervisor_agent(db, channel)
    return {
        "path": vm_workspace_path(channel.id),
        "is_supervisor": supervisor is not None and supervisor.id == agent_id,
        "supervisor_handle": supervisor.handle if supervisor is not None else "",
    }


def _ledger_items(db: Session, channel_id: int) -> list[ContextItem]:
    """Active conclusion-ledger rows, oldest first, capped for the seed file."""
    rows = list(db.scalars(
        select(ContextItem)
        .where(ContextItem.channel_id == channel_id, ContextItem.superseded_by.is_(None))
        .order_by(ContextItem.id.desc()).limit(100)
    ).all())
    return list(reversed(rows))


def _ledger_lines(items: list[ContextItem]) -> list[str]:
    """Render ledger rows as Markdown bullets with provenance."""
    lines = []
    for item in items:
        label = _KIND_LABELS.get(item.kind, item.kind)
        stamp = item.created_at.date().isoformat() if item.created_at else ""
        content = " ".join(str(item.content or "").split())[:2000]
        lines.append(f"- [{label}] {content}" + (f"（{stamp}）" if stamp else ""))
    return lines


def _seed_memory(db: Session, channel: Channel) -> str:
    """Initial MEMORY.md exported from the existing conclusion ledger."""
    lines = _ledger_lines(_ledger_items(db, channel.id))
    body = "\n".join(lines) if lines else "（暂无既有结论，由主管在此沉淀。）"
    return f"# {channel.name} · 频道记忆\n\n{body}\n"


def _seed_decisions(db: Session, channel: Channel) -> str:
    """Initial decisions.md with only the decision rows from the ledger."""
    items = [item for item in _ledger_items(db, channel.id) if item.kind == "decision"]
    body = "\n".join(_ledger_lines(items)) if items else "（暂无已拍板结论。）"
    return f"# {channel.name} · 决策记录\n\n{body}\n"


def _seed_contents(db: Session, channel: Channel, supervisor: Agent | None) -> dict[str, str]:
    """First-creation contents for the shared files (incl. project RULES.md)."""
    writer = f"@{supervisor.handle}" if supervisor is not None else "（尚未指定主管）"
    readme = (
        f"# {channel.name} · 共享工作区\n\n"
        f"- 频道 ID：{channel.id}\n- 单写维护：主管 {writer}，其他成员只读并在群里建议记录什么。\n"
        "- `MEMORY.md` 长期记忆；`STATUS.md` 当前状态；`decisions.md` 已拍板结论；"
        "`RULES.md` 本频道项目规则（守则第三层，主管单写）。\n"
        "- 服务器副本为真相源，主管触发前同步进 VM、回复后拉回并自动提交 git。\n"
    )
    status = f"# {channel.name} · 当前状态\n\n（由主管 {writer} 维护：进行中事项、阻塞与下一步。）\n"
    return {
        "README.md": readme,
        "MEMORY.md": _seed_memory(db, channel),
        "STATUS.md": status,
        "decisions.md": _seed_decisions(db, channel),
        "RULES.md": _seed_rules(channel),
    }


def _seed_rules(channel: Channel) -> str:
    """Initial RULES.md placeholder; kept in sync with rules_service default."""
    return (
        "# 项目规则\n\n"
        "（本频道项目规则，由主管单写维护；暂无额外规则时保持本说明即可。）\n"
    )


def _git(directory: Path, *args: str, author: Agent | None = None) -> subprocess.CompletedProcess:
    """Run one git command in the workspace repo with a fixed identity."""
    name = (author.display_name or author.handle) if author is not None else "Muse Hub"
    email = f"{author.handle}@muse-hub.local" if author is not None else "hub@muse-hub.local"
    env = {**os.environ, "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
           "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}
    return subprocess.run(
        ["git", "-C", str(directory), *args],
        capture_output=True, text=True, timeout=30, env=env, check=False,
    )


def _commit_if_changed(directory: Path, supervisor: Agent | None, message: str) -> bool:
    """Init the repo when needed and auto-commit workspace file changes.

    A missing git binary (e.g. an image without git installed) degrades to
    file-only sync: files are already written, history is skipped, and the
    sync state carries a no-history note instead of an error.
    """
    if shutil.which("git") is None:
        _note_git_missing()
        return False
    try:
        return _commit_with_git(directory, supervisor, message)
    except FileNotFoundError:
        _note_git_missing()
        return False


def _commit_with_git(directory: Path, supervisor: Agent | None, message: str) -> bool:
    """Run the git init/add/commit sequence; raises on real git failures."""
    if not (directory / ".git").exists():
        init = _git(directory, "init", "-b", "main")
        if init.returncode != 0:  # very old git without -b
            init = _git(directory, "init")
        if init.returncode != 0:
            raise RuntimeError(f"git init 失败：{(init.stderr or init.stdout).strip()[:200]}")
    _git(directory, "add", "--", *WORKSPACE_FILES)
    status = _git(directory, "status", "--porcelain", "--", *WORKSPACE_FILES)
    if not status.stdout.strip():
        return False
    commit = _git(directory, "commit", "-m", message, author=supervisor)
    if commit.returncode != 0:
        raise RuntimeError(f"git commit 失败：{(commit.stderr or commit.stdout).strip()[:200]}")
    return True


def ensure_workspace(db: Session, channel: Channel) -> Path:
    """Create/seed the server workspace and commit; never overwrite edits."""
    directory = channel_dir(channel.id)
    with _lock_for(channel.id):
        directory.mkdir(parents=True, exist_ok=True)
        supervisor = supervisor_agent(db, channel)
        seeds = _seed_contents(db, channel, supervisor)
        for name in WORKSPACE_FILES:
            path = directory / name
            if not path.exists():
                path.write_text(seeds[name], encoding="utf-8")
        _commit_if_changed(directory, supervisor, f"chore(workspace): sync channel {channel.id}")
    return directory


def _state_path(channel_id: int) -> Path:
    """Sync-state sidecar kept outside the git repo/synced snapshot."""
    return workspace_root() / f".channel-{int(channel_id)}.sync.json"


def read_sync_state(channel_id: int) -> dict:
    """Return {status, last_synced_at, error}; never-synced is explicit."""
    try:
        raw = json.loads(_state_path(channel_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    state = {
        "status": str(raw.get("status") or "never"),
        "last_synced_at": raw.get("last_synced_at") or None,
        "error": raw.get("error") or None,
    }
    if raw.get("note"):
        state["note"] = str(raw["note"])
    return state


def record_sync(
    channel_id: int, *, ok: bool, error: str = "", touch: bool = True
) -> dict:
    """Persist one sync outcome; last_synced_at only moves on success."""
    previous = read_sync_state(channel_id)
    state = {
        "status": "ok" if ok else "error",
        "last_synced_at": (
            datetime.now(timezone.utc).isoformat()
            if ok and touch else previous["last_synced_at"]
        ),
        "error": None if ok else (str(error).strip()[:500] or "同步失败"),
    }
    if ok and not git_history_available():
        state["note"] = NO_HISTORY_NOTE
    try:
        _state_path(channel_id).parent.mkdir(parents=True, exist_ok=True)
        _state_path(channel_id).write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8"
        )
    except OSError as exc:  # state persistence must not break chat either
        logger.warning("shared workspace sync-state write failed ch=%s: %s", channel_id, exc)
    return state


def _file_rows(directory: Path) -> list[dict]:
    """Serialize the workspace files in contract order with mtime stamps."""
    rows = []
    for name in WORKSPACE_FILES:
        path = directory / name
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
            updated = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        except OSError:
            content, updated = "", None
        rows.append({"name": name, "content": content, "updated_at": updated})
    return rows


def _clear_stale_git_error(channel_id: int) -> None:
    """Drop a leftover missing-git failure once files ensure cleanly."""
    state = read_sync_state(channel_id)
    error = str(state.get("error") or "")
    if state["status"] == "error" and "git" in error and "No such file" in error:
        record_sync(channel_id, ok=True, touch=False)


def get_workspace(db: Session, channel_id: int) -> dict:
    """API contract payload; creates/seeds on first access."""
    channel = db.get(Channel, channel_id)
    if channel is None:
        raise NotFoundError("频道不存在")
    try:
        directory = ensure_workspace(db, channel)
        _clear_stale_git_error(channel_id)
    except Exception as exc:  # noqa: BLE001 - surface as sync error, still list files
        logger.warning("shared workspace ensure failed ch=%s: %s", channel_id, exc)
        record_sync(channel_id, ok=False, error=str(exc))
        directory = channel_dir(channel_id)
        directory.mkdir(parents=True, exist_ok=True)
    with _lock_for(channel_id):
        files = _file_rows(directory)
    return {"files": files, "sync": read_sync_state(channel_id)}


def _snapshot_bytes(db: Session, channel: Channel) -> dict[str, bytes]:
    """Ensure the workspace, then read a consistent copy of the workspace files."""
    directory = ensure_workspace(db, channel)
    with _lock_for(channel.id):
        return {name: (directory / name).read_bytes() for name in WORKSPACE_FILES}


def sync_to_vm(db: Session, agent: Agent, channel: Channel) -> dict:
    """Copy the server workspace into an agent VM; record, never raise.

    Only the supervisor's sync drives the UI-visible state; a member's
    read-only snapshot failing must not mask the supervisor's status.
    """
    record = is_supervisor(db, channel, agent.id)
    try:
        payloads = _snapshot_bytes(db, channel)
        for name in WORKSPACE_FILES:
            muse_direct_client.upload_workspace_bytes(
                agent, name, payloads[name], subdir=vm_workspace_path(channel.id)
            )
    except Exception as exc:  # noqa: BLE001 - sync failure must not block chat
        logger.warning("shared workspace sync-in failed ch=%s agent=%s: %s",
                       channel.id, getattr(agent, "id", "?"), exc)
        state = record_sync(channel.id, ok=False, error=str(exc)) if record else read_sync_state(channel.id)
        return {"ok": False, "sync": state}
    state = record_sync(channel.id, ok=True) if record else read_sync_state(channel.id)
    return {"ok": True, "sync": state}


def _download_vm_files(agent: Agent, channel: Channel) -> tuple[dict[str, bytes], list[str]]:
    """Download the supervisor's workspace files, collecting per-file errors."""
    downloaded: dict[str, bytes] = {}
    errors: list[str] = []
    for name in WORKSPACE_FILES:
        try:
            data = muse_direct_client.download_vm_file(
                agent, f"{vm_workspace_path(channel.id)}/{name}"
            )
        except Exception as exc:  # noqa: BLE001 - keep server copy for this file
            errors.append(f"{name}: {exc}")
            continue
        if len(data) > MAX_FILE_BYTES:
            errors.append(f"{name}: 超过 {MAX_FILE_BYTES // 1024}KB 上限，未回收")
            continue
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"{name}: 不是 UTF-8 文本，未回收")
            continue
        downloaded[name] = data
    return downloaded, errors


def _apply_pulled_files(db: Session, channel: Channel, downloaded: dict[str, bytes]) -> bool:
    """Write changed files back and auto-commit as the supervisor."""
    directory = ensure_workspace(db, channel)
    supervisor = supervisor_agent(db, channel)
    changed = False
    with _lock_for(channel.id):
        for name, data in downloaded.items():
            path = directory / name
            if not path.exists() or path.read_bytes() != data:
                path.write_bytes(data)
                changed = True
        if changed:
            _commit_if_changed(
                directory, supervisor, f"docs(workspace): supervisor update channel {channel.id}"
            )
    return changed


def pull_from_vm(db: Session, agent: Agent, channel: Channel) -> dict:
    """Collect the supervisor's edits after a reply; record, never raise."""
    if not is_supervisor(db, channel, agent.id):
        return {"ok": True, "skipped": True, "sync": read_sync_state(channel.id)}
    try:
        downloaded, errors = _download_vm_files(agent, channel)
        changed = _apply_pulled_files(db, channel, downloaded)
    except Exception as exc:  # noqa: BLE001 - sync failure must not block chat
        logger.warning("shared workspace pull failed ch=%s agent=%s: %s",
                       channel.id, getattr(agent, "id", "?"), exc)
        return {"ok": False, "sync": record_sync(channel.id, ok=False, error=str(exc))}
    if errors:
        state = record_sync(channel.id, ok=False, error="; ".join(errors))
        return {"ok": False, "changed": changed, "sync": state}
    return {"ok": True, "changed": changed, "sync": record_sync(channel.id, ok=True)}


__all__ = [
    "WORKSPACE_FILES",
    "channel_dir",
    "ensure_workspace",
    "get_workspace",
    "is_supervisor",
    "prompt_context",
    "pull_from_vm",
    "read_sync_state",
    "record_sync",
    "supervisor_agent",
    "sync_to_vm",
    "vm_workspace_path",
    "workspace_root",
]
