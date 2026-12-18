"""VM file and workspace-file operations for Meta Muse."""

from app.services.muse_direct.constants import MAX_WORKSPACE_FILE_CHARS, VM_SUBDIR_ROOTS, WORKSPACE_PERSONA_FILES
from app.services.muse_direct.errors import MuseDirectError
from app.services.muse_direct.transport import _session


def download_vm_file(agent, ref, slot: str = "approval") -> bytes:
    """Download one VM file over the warm Noise tunnel without blocking active chat."""
    with _session(agent, slot=slot) as gateway:
        data = gateway.download_file(ref, timeout=60)
    return bytes(data)

def upload_file_to_vm(agent, local_path: str, remote_name: str) -> str | None:
    """Upload a local image/file into the Muse VM workspace via fs.write data_base64."""
    try:
        from pathlib import Path
        import base64
        data = Path(local_path).read_bytes()
        if len(data) > 10 * 1024 * 1024:
            return None
        clean_name = remote_name.lstrip("/")
        target_path = clean_name if clean_name.startswith("workspace/") else f"workspace/your_files/{clean_name}"
        body = {
            "path": target_path,
            "data_base64": base64.b64encode(data).decode("ascii"),
            "overwrite": True,
            "append": False,
            "create_parent": True,
        }
        with _session(agent, slot="approval") as gateway:
            result = gateway.call_json("fs.write", body=body, timeout=60)
        raw_out = str(result.get("path") or target_path) if isinstance(result, dict) else target_path
        return raw_out.lstrip("/")
    except Exception:  # noqa: BLE001 - uploads must never break the main reply
        return None

def _require_workspace_name(filename: str) -> str:
    """Reject any persona file outside the fixed workspace whitelist."""
    if filename not in WORKSPACE_PERSONA_FILES:
        raise MuseDirectError(f"不允许访问工作区文件：{filename}")
    return filename

def read_workspace_file(agent, filename: str) -> str:
    """Read one whitelisted persona file from the Meta workspace."""
    name = _require_workspace_name(filename)
    with _session(agent, slot="approval") as gateway:
        raw = gateway.request("fs.raw", path_params={"*path": name}, timeout=15)
    return raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)

def write_workspace_file(agent, filename: str, content: str) -> dict:
    """Write one whitelisted persona file, enforcing the size limit."""
    name = _require_workspace_name(filename)
    if not isinstance(content, str):
        raise MuseDirectError("文件内容必须是字符串")
    if len(content) > MAX_WORKSPACE_FILE_CHARS:
        raise MuseDirectError("文件内容不能超过 50000 字符")
    with _session(agent, slot="approval") as gateway:
        result = gateway.call_json(
            "fs.write",
            body={"path": name, "text": content, "overwrite": True, "append": False, "create_parent": True},
            timeout=15,
        )
    return result if isinstance(result, dict) else {"ok": True}

def _normalize_vm_subdir(subdir: str | None) -> str:
    """Validate a relative VM subdirectory and return its normalized path."""
    raw = ("your_files" if subdir is None else subdir).strip().replace("\\", "/")
    if raw.startswith("/") or ".." in raw.split("/"):
        raise MuseDirectError("非法的虚拟机目录")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if parts and parts[0] not in VM_SUBDIR_ROOTS:
        raise MuseDirectError("不允许访问该虚拟机目录")
    return "/".join(parts)

def _normalize_vm_path(path: str) -> str:
    """Validate a relative VM file path, rejecting traversal, null bytes and absolute paths."""
    raw = (path or "").strip().replace("\\", "/")
    if not raw or "\x00" in raw or raw.startswith("/") or ".." in raw.split("/"):
        raise MuseDirectError("非法的虚拟机文件路径")
    cleaned = "/".join(part for part in raw.split("/") if part not in ("", "."))
    if not cleaned:
        raise MuseDirectError("非法的虚拟机文件路径")
    return cleaned

def _normalize_vm_entry(item: dict, base: str) -> dict:
    """Normalize one fs.list row for the HTTP API (supports Meta's type/modifiedAt)."""
    path = str(item.get("path") or (f"{base}/{item.get('name')}" if base else item.get("name") or ""))
    path = path.lstrip("/")
    if path.startswith("./"):
        path = path[2:]
    name = str(item.get("name") or path.rsplit("/", 1)[-1])
    raw_type = str(item.get("type") or item.get("kind") or "").lower()
    is_dir = bool(item.get("is_dir") or raw_type in ("dir", "directory"))
    return {
        "path": path,
        "name": name,
        "size": int(item.get("size") or 0),
        "kind": "dir" if is_dir else (raw_type or "file"),
        "is_dir": is_dir,
        "modified_at": item.get("modified_at") or item.get("modifiedAt") or item.get("mtime"),
    }

def list_workspace_files(agent, subdir: str = "your_files") -> list[dict]:
    """List files in a whitelisted VM subdirectory through fs.list."""
    base = _normalize_vm_subdir(subdir)
    if base == "":
        candidates = [(".", ""), ("workspace", "workspace")]
    elif base == "your_files":
        candidates = [("your_files", "your_files"), ("workspace/your_files", "workspace/your_files")]
    else:
        candidates = [(base, base)]
    result = None
    active_base = base
    with _session(agent, slot="approval") as gateway:
        for wire_path, candidate in candidates:
            try:
                result = gateway.call_json("fs.list", body={"path": wire_path}, timeout=15)
                active_base = candidate
                break
            except Exception as exc:  # noqa: BLE001 - fall back when subdir does not exist yet
                if "not_found" in str(exc) or "404" in str(exc):
                    continue
                raise
    rows = result
    if isinstance(result, dict):
        rows = result.get("entries") or result.get("files") or result.get("items")
        if not isinstance(rows, list) and isinstance(result.get("data"), dict):
            nested = result["data"]
            rows = nested.get("entries") or nested.get("files") or nested.get("items")
    if not isinstance(rows, list):
        return []
    entries = [_normalize_vm_entry(item, active_base) for item in rows if isinstance(item, dict)]
    return [entry for entry in entries if not entry["name"].startswith(".")]

def download_workspace_file(agent, path: str) -> bytes:
    """Download a validated VM file through the shared download entry point."""
    return download_vm_file(agent, _normalize_vm_path(path))

def delete_workspace_file(agent, path: str) -> dict:
    """Delete a validated ordinary VM artifact, never a persona or dotfile."""
    clean = _normalize_vm_path(path)
    parts = clean.split("/")
    if any(part.startswith(".") for part in parts):
        raise MuseDirectError("不允许删除系统文件")
    if any(part in WORKSPACE_PERSONA_FILES for part in parts) or clean in WORKSPACE_PERSONA_FILES:
        raise MuseDirectError("不允许删除灵魂文件")
    if len(parts) < 2 or parts[0] not in VM_SUBDIR_ROOTS:
        raise MuseDirectError("不允许删除该虚拟机文件")
    with _session(agent, slot="approval") as gateway:
        result = gateway.call_json("fs.delete", body={"path": clean, "recursive": False}, timeout=15)
    return result if isinstance(result, dict) else {"ok": True, "path": clean}

def upload_workspace_bytes(agent, filename: str, data: bytes, subdir: str = "your_files") -> dict:
    """Write one uploaded artifact into a validated VM directory via fs.write."""
    name = (filename or "").replace("\\", "/").split("/")[-1].strip()
    if not name or name.startswith(".") or ".." in name or "\x00" in name:
        raise MuseDirectError("非法的文件名")
    if len(data) > 10 * 1024 * 1024:
        raise MuseDirectError("文件不能超过 10MB")
    base = _normalize_vm_subdir(subdir)
    # Persona guard protects the VM-root files only; a same-named file in a
    # subdirectory (e.g. the shared-workspace snapshot MEMORY.md) is fine.
    if name in WORKSPACE_PERSONA_FILES and base in ("", "workspace"):
        raise MuseDirectError("请通过人格工作区编辑器修改灵魂文件")
    base = base or "your_files"
    target = f"workspace/your_files/{name}" if base == "your_files" else f"{base}/{name}"
    import base64
    body = {
        "path": target,
        "data_base64": base64.b64encode(data).decode("ascii"),
        "overwrite": True,
        "append": False,
        "create_parent": True,
    }
    with _session(agent, slot="approval") as gateway:
        result = gateway.call_json("fs.write", body=body, timeout=60)
    path = str(result.get("path") or target) if isinstance(result, dict) else target
    return {"ok": True, "path": path.lstrip("/"), "name": name, "size": len(data)}


__all__ = [
    "download_vm_file",
    "upload_file_to_vm",
    "_require_workspace_name",
    "read_workspace_file",
    "write_workspace_file",
    "_normalize_vm_subdir",
    "_normalize_vm_path",
    "_normalize_vm_entry",
    "list_workspace_files",
    "download_workspace_file",
    "delete_workspace_file",
    "upload_workspace_bytes",
]
