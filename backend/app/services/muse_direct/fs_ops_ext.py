"""Extended VM file operations: inline text editing and folders."""

from __future__ import annotations

import base64

from app.services.muse_direct.constants import WORKSPACE_PERSONA_FILES
from app.services.muse_direct.errors import MuseDirectError
from app.services.muse_direct.files import _normalize_vm_path
from app.services.muse_direct.transport import _session

MAX_TEXT_BYTES = 512 * 1024
_READ_KEYS = ("content", "text", "data")


class VmFileTooLargeError(MuseDirectError):
    """Raised when a VM file exceeds the inline preview or edit limit."""


def _guard_vm_path(path: str) -> str:
    """Validate a VM path and reject hidden dotfiles."""
    clean = _normalize_vm_path(path)
    if any(part.startswith(".") for part in clean.split("/")):
        raise MuseDirectError("不允许访问虚拟机隐藏文件")
    return clean


def _entry_size(entry: dict) -> int:
    """Read a byte size from an fs.stat payload without ever raising."""
    try:
        return int(entry.get("size") or entry.get("bytes") or 0)
    except (TypeError, ValueError):
        return 0


def _entry_is_dir(entry: dict) -> bool:
    """Detect directories across the fs.stat type/kind variants."""
    kind = str(entry.get("type") or entry.get("kind") or "").lower()
    return bool(entry.get("is_dir") or kind in ("dir", "directory"))


def _stat_payload(gateway, path: str) -> dict:
    """Fetch one fs.stat row, treating a failed probe as an absent file."""
    try:
        result = gateway.call_json("fs.stat", body={"path": path}, timeout=15)
    except Exception:  # noqa: BLE001 - missing metadata must not abort the caller
        return {}
    return result if isinstance(result, dict) else {}


def _payload_bytes(payload) -> bytes | None:
    """Extract file bytes from the fs.read response shapes Meta builds return."""
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    if isinstance(payload, str):
        return payload.encode("utf-8")
    if not isinstance(payload, dict):
        return None
    for key in _READ_KEYS:
        value = payload.get(key)
        if isinstance(value, str):
            return value.encode("utf-8")
        if isinstance(value, (bytes, bytearray)):
            return bytes(value)
        if isinstance(value, dict):
            nested = _payload_bytes(value)
            if nested is not None:
                return nested
    encoded = payload.get("data_base64")
    if isinstance(encoded, str):
        try:
            return base64.b64decode(encoded)
        except (TypeError, ValueError):
            return None
    return None


def _raw_bytes(gateway, path: str) -> bytes:
    """Fetch raw file bytes through the binary fs.raw route."""
    raw = gateway.request("fs.raw", path_params={"*path": path}, timeout=30)
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    return str(raw).encode("utf-8")


def _read_bytes(gateway, path: str) -> bytes:
    """Read a VM file through fs.read and fall back to fs.raw when unsupported."""
    try:
        result = gateway.call_json("fs.read", body={"path": path}, timeout=30)
    except Exception:  # noqa: BLE001 - older Meta builds only expose fs.raw
        return _raw_bytes(gateway, path)
    data = _payload_bytes(result)
    return data if data is not None else _raw_bytes(gateway, path)


def read_vm_text_file(agent, path: str, max_bytes: int = MAX_TEXT_BYTES) -> dict:
    """Read one VM text file with a hard inline size cap and binary detection."""
    clean = _guard_vm_path(path)
    with _session(agent, slot="approval") as gateway:
        stat = _stat_payload(gateway, clean)
        if _entry_is_dir(stat):
            raise MuseDirectError("该路径是文件夹，无法作为文本打开")
        size = _entry_size(stat)
        if size > max_bytes:
            raise VmFileTooLargeError(f"文件超过 {max_bytes // 1024} KB，请改用下载")
        data = _read_bytes(gateway, clean)
        if len(data) > max_bytes:
            raise VmFileTooLargeError(f"文件超过 {max_bytes // 1024} KB，请改用下载")
    if b"\x00" in data:
        return {"path": clean, "size": len(data), "is_binary": True, "content": "", "truncated": False}
    text = data.decode("utf-8", errors="replace")
    return {
        "path": clean,
        "size": len(data),
        "is_binary": False,
        "content": text,
        "truncated": len(data) >= max_bytes,
    }


def write_vm_text_file(agent, path: str, content: str) -> dict:
    """Persist edited text back into a VM file with a strict size cap."""
    clean = _guard_vm_path(path)
    if not isinstance(content, str):
        raise MuseDirectError("文件内容必须是字符串")
    if any(part in WORKSPACE_PERSONA_FILES for part in clean.split("/")):
        raise MuseDirectError("请通过灵魂文件编辑器修改该文件")
    size = len(content.encode("utf-8"))
    if size > MAX_TEXT_BYTES:
        raise VmFileTooLargeError("文件内容超过 512 KB，无法保存")
    body = {"path": clean, "text": content, "overwrite": True, "append": False, "create_parent": True}
    with _session(agent, slot="approval") as gateway:
        result = gateway.call_json("fs.write", body=body, timeout=30)
    payload = result if isinstance(result, dict) else {}
    return {"path": str(payload.get("path") or clean), "size": size, "saved": True}


def mkdir_vm_dir(agent, path: str) -> dict:
    """Create one VM directory through fs.mkdir."""
    clean = _guard_vm_path(path)
    with _session(agent, slot="approval") as gateway:
        result = gateway.call_json("fs.mkdir", body={"path": clean}, timeout=15)
    payload = result if isinstance(result, dict) else {}
    return {"path": str(payload.get("path") or clean), "created": True}


def rename_vm_path(agent, src_path: str, dst_path: str) -> dict:
    """Rename or move one VM entry after validating both paths."""
    src = _guard_vm_path(src_path)
    dst = _guard_vm_path(dst_path)
    if src == dst:
        raise MuseDirectError("源路径与目标路径相同")
    with _session(agent, slot="approval") as gateway:
        result = gateway.call_json("fs.rename", body={"src": src, "dst": dst}, timeout=15)
    payload = result if isinstance(result, dict) else {}
    return {
        "src_path": str(payload.get("src") or src),
        "dst_path": str(payload.get("dst") or dst),
        "renamed": True,
    }


def export_vm_path(agent, path: str) -> tuple[bytes, str]:
    """Download one VM file or folder as a zip archive through fs.export."""
    clean = _guard_vm_path(path)
    name = clean.rstrip("/").rsplit("/", 1)[-1] or "export"
    with _session(agent, slot="approval") as gateway:
        try:
            raw = gateway.request("fs.export", body={"path": clean}, timeout=180)
        except Exception:  # noqa: BLE001 - single files fall back to raw bytes
            data = _read_bytes(gateway, clean)
            return data, name if "." in name else f"{name}.zip"
        data = bytes(raw) if isinstance(raw, (bytes, bytearray)) else (_payload_bytes(raw) or b"")
    if not data:
        raise MuseDirectError("导出失败：Muse 返回了空内容")
    return data, f"{name}.zip"


__all__ = [
    "MAX_TEXT_BYTES",
    "VmFileTooLargeError",
    "read_vm_text_file",
    "write_vm_text_file",
    "mkdir_vm_dir",
    "rename_vm_path",
    "export_vm_path",
]
