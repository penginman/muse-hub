"""Business logic for the artifact wall, gallery forwarding and Space sharing."""

import json
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models import Agent, ChannelMember, Message, User
from app.schemas.message import MessageCreate
from app.services import channel_service, media_service, muse_direct_client, router_service, workspace_service
from app.services.agent_snapshot import snapshot_agent
from app.services.error_text import _friendly_error
from app.services.muse_direct import artifacts_spaces
from app.services.muse_direct.constants import VM_SUBDIR_ROOTS
from app.services.muse_direct.errors import MuseDirectError
from app.services.muse_direct.files import download_vm_file, _normalize_vm_path

_MAX_ERROR_CHARS = 200


def _direct_agents(db: Session) -> list[Agent]:
    """Return every Muse-direct agent with a stored cookie."""
    query = (
        select(Agent)
        .where(Agent.transport == "muse_direct", Agent.muse_cookie_enc.is_not(None), Agent.muse_cookie_enc != "")
        .order_by(Agent.id.asc())
    )
    return list(db.scalars(query).all())


def _error_text(exc: Exception) -> str:
    """Build one bounded per-agent failure message."""
    return (str(exc).strip() or _friendly_error(exc))[:_MAX_ERROR_CHARS]


def _guard(action: str, func, *args):
    """Translate gateway failures into user-facing AppError."""
    try:
        return func(*args)
    except AppError:
        raise
    except MuseDirectError as exc:
        raise AppError(f"{action}失败：{str(exc).strip() or _friendly_error(exc)}", 400) from exc
    except Exception as exc:  # noqa: BLE001 - re-raised with context
        raise AppError(f"{action}失败：{_friendly_error(exc)}", 400) from exc


def _artifacts_row(agent, limit: int) -> list[dict]:
    """Read one agent's artifacts and tag them with its identity."""
    rows = artifacts_spaces.list_artifacts(agent, limit)
    return [{**row, "agent_id": agent.id, "handle": agent.handle, "display_name": agent.display_name} for row in rows]


def _fleet_agents(db: Session, agent_id: int | None) -> list:
    """Resolve the agents taking part in one fleet aggregation."""
    if agent_id is not None:
        return [snapshot_agent(workspace_service.get_direct_agent(db, agent_id))]
    return [snapshot_agent(agent) for agent in _direct_agents(db)]


def list_fleet_artifacts(db: Session, agent_id: int | None = None, limit: int = 40) -> dict:
    """Aggregate the native artifact feed of every direct Muse concurrently."""
    agents = _fleet_agents(db, agent_id)
    if not agents:
        return {"items": [], "failed": [], "count": 0}
    items: list[dict] = []
    failed: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(5, len(agents))) as pool:
        futures = {pool.submit(_artifacts_row, agent, limit): agent for agent in agents}
        for future, agent in futures.items():
            try:
                items.extend(future.result())
            except Exception as exc:  # noqa: BLE001 - per-agent isolation
                failed.append({"agent_id": agent.id, "handle": agent.handle, "error": _error_text(exc)})
    items.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
    return {"items": items, "failed": failed, "count": len(items)}


def pin_artifact(db: Session, agent_id: int, artifact_ref: str, pinned: bool) -> dict:
    """Pin or unpin one artifact of one agent."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    return _guard("更新作品置顶", artifacts_spaces.pin_artifact, agent, artifact_ref, pinned)


def share_artifact(db: Session, agent_id: int, artifact_ref: str) -> dict:
    """Create a share link for one artifact."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    return _guard("分享作品", artifacts_spaces.share_artifact, agent, artifact_ref)


def remove_artifact(db: Session, agent_id: int, artifact_ref: str) -> dict:
    """Remove one artifact from the account library."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    return _guard("删除作品", artifacts_spaces.remove_artifact, agent, artifact_ref)


def rename_space(db: Session, agent_id: int, slug: str, name: str) -> dict:
    """Rename one Space."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    return _guard("重命名 Space", artifacts_spaces.rename_space, agent, slug, name)


def delete_space(db: Session, agent_id: int, slug: str) -> dict:
    """Delete one Space."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    return _guard("删除 Space", artifacts_spaces.delete_space, agent, slug)


def get_space_share_settings(db: Session, agent_id: int, slug: str) -> dict:
    """Read one Space sharing configuration."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    return _guard("读取分享设置", artifacts_spaces.get_space_share_settings, agent, slug)


def share_space(db: Session, agent_id: int, slug: str, payload: dict) -> dict:
    """Publish one Space with the supplied sharing payload."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    return _guard("分享 Space", artifacts_spaces.share_space, agent, slug, payload)


def _safe_gallery_path(path: str) -> str:
    """Validate a gallery VM path before downloading it."""
    try:
        clean = _normalize_vm_path(path)
    except MuseDirectError as exc:
        raise AppError(str(exc), 400) from exc
    parts = clean.split("/")
    if any(part.startswith(".") for part in parts):
        raise AppError("不允许转发隐藏文件", 400)
    if parts[0] not in VM_SUBDIR_ROOTS:
        raise AppError("仅允许转发作品目录中的文件", 400)
    return clean


def _forward_text(caption: str | None, filename: str) -> str:
    """Compose the forwarded message body."""
    text = f"转发作品：{filename}"
    extra = str(caption or "").strip()
    return f"{text}\n{extra}" if extra else text


def _record_forward(db: Session, message: Message, agent: Agent, path: str) -> None:
    """Attach the origin metadata to the forwarded message."""
    try:
        meta = json.loads(message.meta_json or "{}")
    except ValueError:
        meta = {}
    meta["forwarded_from"] = {"agent_id": agent.id, "handle": agent.handle, "path": path}
    message.meta_json = json.dumps(meta, ensure_ascii=False)
    db.commit()


def _cancel_interrupted_remote(db: Session, channel_id: int, interrupted: list[dict]) -> None:
    """Best-effort remote cancel for supervisor runs an interjection interrupted."""
    for item in interrupted:
        agent = db.get(Agent, item["agent_id"])
        if agent is None or agent.transport != "muse_direct" or not agent.muse_cookie_enc:
            continue
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent.id
        ))
        session_id = (member.meta_session_id if member is not None else None) or agent.muse_session_id
        try:
            muse_direct_client.cancel_chat(agent, session_id=session_id or None)
        except Exception:  # noqa: BLE001 - remote cancel is best effort
            pass


def forward_gallery_item(
    db: Session, user: User, agent_id: int, channel_id: int, path: str, caption: str | None = None
) -> dict:
    """Download one VM gallery item and post it into a Hub channel as an attachment."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    channel = channel_service.get_channel(db, channel_id)
    clean = _safe_gallery_path(path)
    data = _guard("下载作品", download_vm_file, agent, clean)
    filename = clean.rsplit("/", 1)[-1]
    metadata = media_service.save_bytes(data, filename, max_bytes=media_service.MAX_VM_ATTACHMENT_BYTES)
    payload = MessageCreate(content=_forward_text(caption, metadata.get("filename") or filename), attachment_ids=[metadata["file_id"]])
    message, result = router_service.post_human_message(db, channel, user, payload)
    _cancel_interrupted_remote(db, channel.id, result.get("interrupted_runs") or [])
    _record_forward(db, message, agent, clean)
    return {
        "message_id": message.id,
        "channel_id": channel.id,
        "agent_id": agent.id,
        "file_id": metadata["file_id"],
        "filename": metadata.get("filename") or filename,
        "path": clean,
        "triggered_agent_ids": result.get("triggered_agent_ids") or [],
        "system_message_id": result.get("system_message_id"),
    }


__all__ = [
    "list_fleet_artifacts",
    "pin_artifact",
    "share_artifact",
    "remove_artifact",
    "rename_space",
    "delete_space",
    "get_space_share_settings",
    "share_space",
    "forward_gallery_item",
]
