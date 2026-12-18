"""Attachment staging and VM artifact materialization."""

import mimetypes
import re

from app.models import Agent, Message
from app.services import media_service, muse_direct_client
from app.services.muse_direct import vm_media_ops
from app.services.muse_direct_runtime.state import logger

_MEDIA_NAME_RE = re.compile(
    r"(?:media-generation-[\w.-]+|your_files/[\w./-]+)\.(?:mp4|webm|mov|png|jpg|jpeg|webp|gif|pdf)"
)
_VIDEO_EXTENSIONS = {"mp4", "webm", "mov"}


def _attachment_limit(name: str) -> int:
    """Pick the local cache ceiling: 150MB for video, 50MB otherwise."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return media_service.MAX_VM_VIDEO_BYTES if ext in _VIDEO_EXTENSIONS else media_service.MAX_VM_ATTACHMENT_BYTES


def _precheck_vm_size(agent: Agent, ref: str, limit: int) -> int | None:
    """Return the remote size when it already exceeds the local cache ceiling."""
    try:
        stat = vm_media_ops.stat_vm_file(agent, ref)
    except Exception:  # noqa: BLE001 - a failed stat falls back to the old download path
        return None
    if not isinstance(stat, dict) or stat.get("kind") == "dir":
        return None
    size = int(stat.get("size") or 0)
    return size if size > limit else None


def _vm_direct_attachment(agent: Agent, ref: str, name: str, mime: str, size: int = 0) -> dict | None:
    """Build a direct VM download card for oversized or special VM artifacts."""
    from urllib.parse import quote

    try:
        clean_ref = muse_direct_client._normalize_vm_path(ref)
    except Exception:  # noqa: BLE001
        return None
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return {
        "file_id": f"vm-{agent.id}-{abs(hash(clean_ref)) % 10**10}",
        "url": f"/api/agents/{agent.id}/vm-files/download?path={quote(clean_ref)}",
        "filename": name[:250],
        "mime": mime or "application/octet-stream",
        "kind": media_service.kind_for_extension(ext),
        "size": size,
        "source": "vm_direct",
    }

def _save_vm_attachments(agent: Agent, files: list) -> list[dict]:
    """Download Meta VM files locally (video <=150MB) with path dedupe."""
    saved: list[dict] = []
    seen: set[str] = set()
    for item in files[:12]:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        ref = str(item["path"])
        try:
            key = muse_direct_client._normalize_vm_path(ref)
        except Exception:  # noqa: BLE001 - keep the raw ref for odd VM paths
            key = ref
        if key in seen:
            continue
        seen.add(key)
        path_name = ref.rstrip("/").rsplit("/", 1)[-1]
        name = path_name if "." in path_name else str(item.get("label") or path_name or "file")
        mime = str(item.get("mime") or "application/octet-stream")
        limit = _attachment_limit(name)
        remote_size = _precheck_vm_size(agent, ref, limit)
        if remote_size is not None:
            fallback = _vm_direct_attachment(agent, ref, name, mime, size=remote_size)
            if fallback is not None:
                saved.append(fallback)
            continue
        try:
            data = muse_direct_client.download_vm_file(agent, ref)
            if len(data) <= limit:
                try:
                    saved.append(media_service.save_bytes(data, name, mime, max_bytes=limit))
                    continue
                except Exception:  # noqa: BLE001 - fall back to direct VM download card
                    pass
            fallback = _vm_direct_attachment(agent, ref, name, mime, size=len(data))
            if fallback is not None:
                saved.append(fallback)
        except Exception as error:  # noqa: BLE001 - one bad file must not kill the reply
            logger.warning("vm attachment download failed for @%s: %s", agent.handle, error)
            fallback = _vm_direct_attachment(agent, ref, name, mime, size=0)
            if fallback is not None:
                saved.append(fallback)
    return saved

def _existing_names(existing_files: list | None) -> set[str]:
    """Collect file names already present on a message."""
    names: set[str] = set()
    for item in existing_files or []:
        if not isinstance(item, dict):
            continue
        for key in ("filename", "label", "name", "path", "url"):
            value = str(item.get(key) or "")
            if value:
                names.add(value.rsplit("/", 1)[-1].split("?", 1)[0])
    return names


def _explicit_vm_file(agent: Agent, ref: str, name: str) -> dict | None:
    """Return an attachment row when an explicit your_files path exists."""
    try:
        stat = vm_media_ops.stat_vm_file(agent, ref)
    except Exception:  # noqa: BLE001 - sniffing is best effort
        return None
    if not isinstance(stat, dict) or stat.get("kind") == "dir":
        return None
    try:
        clean_ref = muse_direct_client._normalize_vm_path(ref)
    except Exception:  # noqa: BLE001
        clean_ref = ref
    return {
        "path": clean_ref,
        "label": name,
        "mime": mimetypes.guess_type(name)[0] or "application/octet-stream",
    }


def sniff_reply_vm_files(agent: Agent, text: str, existing_files: list | None = None) -> list[dict]:
    """Recover media files the model named in text but forgot to attach."""
    matches = [item for item in _MEDIA_NAME_RE.findall(text or "") if item]
    names = list(dict.fromkeys(item.rsplit("/", 1)[-1] for item in matches))
    missing = [name for name in names if name not in _existing_names(existing_files)][:6]
    if not missing:
        return []
    explicit: dict[str, str] = {}
    for ref in matches:
        name = ref.rsplit("/", 1)[-1]
        if name in missing and ref.startswith("your_files/") and name not in explicit:
            explicit[name] = ref
    found: list[dict] = []
    used: set[str] = set()
    for name in missing:
        ref = explicit.get(name)
        if ref:
            item = _explicit_vm_file(agent, ref, name)
            if item is not None:
                found.append(item)
                used.add(name)
    remaining = [name for name in missing if name not in used]
    if remaining:
        try:
            entries = muse_direct_client.list_workspace_files(agent, "your_files")
        except Exception as error:  # noqa: BLE001 - sniffing is best effort
            logger.warning("vm file sniff failed for @%s: %s", agent.handle, error)
            return found
        by_name = {str(entry.get("name") or ""): entry for entry in entries if isinstance(entry, dict)}
        for name in remaining:
            entry = by_name.get(name)
            if entry is not None and entry.get("path"):
                found.append({
                    "path": str(entry["path"]),
                    "label": str(entry.get("name") or name),
                    "mime": mimetypes.guess_type(name)[0] or "application/octet-stream",
                })
    return found[:6]


def _trigger_file_id(item: dict) -> str:
    """Resolve a media file id from an attachment row or its public URL."""
    file_id = str(item.get("file_id") or "").strip()
    if file_id:
        return file_id
    url = str(item.get("url") or "")
    if not url.startswith("/api/media/"):
        return ""
    return url[len("/api/media/"):].split("?", 1)[0].split("/", 1)[0]


def _upload_trigger_file(agent: Agent, path, remote_name: str) -> str | None:
    """Upload once, retry once on failure; return the VM path or None."""
    for _attempt in (1, 2):
        try:
            remote = muse_direct_client.upload_file_to_vm(agent, str(path), remote_name)
        except Exception as error:  # noqa: BLE001 - retried once, then reported
            logger.warning("trigger attachment upload failed: %s", error)
            remote = None
        if remote:
            return remote
    return None


def _stage_trigger_attachments(agent: Agent, trigger: Message | None) -> str:
    """Upload human/teammate attachments into the VM; failures are explicit.

    No login-protected media URL is ever handed to the VM as a fallback
    (it would only 401 there); a failed delivery is stated in the prompt so
    the agent tells the owner instead of pretending it saw the file.
    """
    if trigger is None:
        return ""
    rows = (trigger.meta or {}).get("attachments") or []
    inbox = str(getattr(trigger, "sender_type", "human")) == "agent"
    lines: list[str] = []
    for item in rows[:6]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("filename") or "附件")
        file_id = _trigger_file_id(item)
        if not file_id:
            lines.append(f"[附件 {name} 投递失败：缺少文件标识，未能送达沙箱，请告知主人重新发送]")
            continue
        try:
            path, metadata = media_service.get_file_path(file_id)
            name = str(item.get("filename") or metadata.get("filename") or path.name)
        except Exception as error:  # noqa: BLE001 - reported, never a dead link
            logger.warning("trigger attachment staging failed: %s", error)
            lines.append(f"[附件 {name} 投递失败：服务器上找不到该文件，未能送达沙箱，请告知主人重新发送]")
            continue
        remote = _upload_trigger_file(agent, path, f"hub_inbox/{name}" if inbox else name)
        if remote:
            lines.append(f"[附件 {name} 已上传到沙箱：{remote}]")
        else:
            lines.append(
                f"[附件 {name} 投递失败：重试一次后仍未能上传到沙箱"
                "（可能超过大小上限或 VM 不可达），请告知主人，不要假装已看到附件内容]"
            )
    return "\n".join(lines)

__all__ = [
    "_vm_direct_attachment",
    "_save_vm_attachments",
    "sniff_reply_vm_files",
    "_stage_trigger_attachments",
]
