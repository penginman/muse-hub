"""Validated local media storage shared by uploads and VM file sync."""

import json
import mimetypes
import re
from pathlib import Path
from uuid import uuid4

from app.core.config import settings
from app.core.exceptions import AppError, NotFoundError

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_VM_ATTACHMENT_BYTES = 50 * 1024 * 1024
MAX_VM_VIDEO_BYTES = 150 * 1024 * 1024
FILE_ID_RE = re.compile(r"^[a-f0-9]{32}\.[a-z0-9]{2,5}$")
ALLOWED_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "webp": "image/webp", "gif": "image/gif", "svg": "image/svg+xml",
    "mp4": "video/mp4", "webm": "video/webm", "mov": "video/quicktime",
    "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4", "ogg": "audio/ogg",
    "pdf": "application/pdf",
    "txt": "text/plain; charset=utf-8", "md": "text/markdown; charset=utf-8",
    "csv": "text/csv; charset=utf-8", "json": "application/json; charset=utf-8",
    "html": "text/html; charset=utf-8", "xml": "application/xml; charset=utf-8",
    "zip": "application/zip",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
VIDEO_EXTENSIONS = {"mp4", "webm", "mov"}
AUDIO_EXTENSIONS = {"mp3", "wav", "m4a", "ogg"}
# SVG is scriptable XML: it may be stored, but is never inline-safe and
# never counts as an avatar image; serving always forces attachment.
INLINE_SAFE_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | {"pdf", "txt", "md", "csv", "json"}


def mime_for_extension(ext: str) -> str:
    """Map an extension to its MIME type; client claims are never used."""
    clean = (ext or "").lower().lstrip(".")
    return ALLOWED_TYPES.get(clean) or mimetypes.guess_type(f"file.{clean}")[0] or "application/octet-stream"


def kind_for_extension(ext: str) -> str:
    """Classify a normalized file extension into image, video, audio or generic file."""
    clean = (ext or "").lower().lstrip(".")
    if clean in IMAGE_EXTENSIONS:
        return "image"
    if clean in VIDEO_EXTENSIONS:
        return "video"
    if clean in AUDIO_EXTENSIONS:
        return "audio"
    return "file"


def uploads_dir() -> Path:
    """Return the persistent upload directory beside the SQLite database."""
    directory = Path(settings.db_path).parent / "uploads"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _sidecar(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".meta.json")


def _extension(filename: str) -> str:
    return Path(filename or "").suffix.lower().lstrip(".")


def _write_metadata(path: Path, metadata: dict) -> None:
    _sidecar(path).write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")


def _read_metadata(file_id: str, path: Path) -> dict:
    try:
        raw = json.loads(_sidecar(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    ext = _extension(file_id)
    return {
        "file_id": file_id,
        "url": f"/api/media/{file_id}",
        "filename": str(raw.get("filename") or file_id),
        # Ignore any sidecar MIME: older uploads stored the client-claimed
        # type, which let a .png be served as text/html. Extension wins.
        "mime": mime_for_extension(ext),
        "kind": kind_for_extension(ext),
        "size": int(raw.get("size") or path.stat().st_size),
    }


MIME_TO_EXT = {
    "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif",
    "image/svg+xml": "svg",
    "video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov",
    "audio/mpeg": "mp3", "audio/wav": "wav", "audio/x-wav": "wav", "audio/mp4": "m4a", "audio/ogg": "ogg",
    "application/pdf": "pdf", "text/plain": "txt", "text/markdown": "md",
    "text/csv": "csv", "application/json": "json", "text/html": "html", "application/xml": "xml",
    "application/zip": "zip", "application/x-zip-compressed": "zip",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
}


def save_bytes(
    data: bytes, filename: str, content_type: str | None = None, *, max_bytes: int = MAX_UPLOAD_BYTES
) -> dict:
    """Validate and persist bytes under an unguessable UUID filename."""
    if len(data) > max_bytes:
        mb = max(1, max_bytes // (1024 * 1024))
        raise AppError(f"文件超过 {mb}MB 限制", status_code=413)
    extension = _extension(filename)
    if extension not in ALLOWED_TYPES and content_type:
        extension = MIME_TO_EXT.get(content_type.split(";", 1)[0].strip().lower(), "")
    if extension not in ALLOWED_TYPES:
        raise AppError("不支持的文件类型", status_code=400)
    file_id = f"{uuid4().hex}.{extension}"
    path = uploads_dir() / file_id
    path.write_bytes(data)
    base_name = Path(filename).name[:250] if filename else ""
    display_name = base_name if _extension(base_name) else f"{base_name or 'file'}.{extension}"
    # MIME always comes from the stored extension, never the client:
    # trusting content_type let uploads be served as text/html inline.
    metadata = {
        "filename": display_name,
        "mime": ALLOWED_TYPES[extension],
        "size": len(data),
    }
    _write_metadata(path, metadata)
    return _read_metadata(file_id, path)


def get_file_path(file_id: str) -> tuple[Path, dict]:
    """Resolve a strictly validated file id, never trusting client paths."""
    if not FILE_ID_RE.fullmatch(file_id or ""):
        raise NotFoundError("文件不存在")
    path = uploads_dir() / file_id
    if not path.is_file():
        raise NotFoundError("文件不存在")
    return path, _read_metadata(file_id, path)


def attachment_meta(file_ids: list[str]) -> list[dict]:
    """Resolve existing attachment ids into public metadata entries."""
    result: list[dict] = []
    for file_id in file_ids:
        try:
            _path, metadata = get_file_path(file_id)
        except NotFoundError as exc:
            raise AppError(f"附件不存在：{file_id}", status_code=400) from exc
        result.append(metadata)
    return result
