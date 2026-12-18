"""Admin endpoints for native speech, avatar identity, channels and log bundles."""

import logging
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User
from app.routes.deps import require_admin
from app.services import voice_avatar_diag_service
from app.services.muse_direct.native_extras import safe_attachment_filename
from app.services.muse_direct.voice_avatar_diag import (
    DEFAULT_SAMPLE_RATE,
    MAX_AUDIO_BYTES,
    VoiceSpeakError,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["voice-avatar-diag"], dependencies=[Depends(require_admin)])

_ASCII_NAME = re.compile(r"[^A-Za-z0-9._-]+")


class SpeechRequest(BaseModel):
    """Payload for native text-to-speech playback.

    Length is validated in the gateway adapter so empty or oversized text
    returns the contractual 400 instead of a schema-level 422.
    """

    model_config = ConfigDict(extra="forbid")

    text: str = ""
    voice_id: str | None = Field(default=None, max_length=120)


class ThemeSelection(BaseModel):
    """Payload for switching the account chat theme."""

    model_config = ConfigDict(extra="forbid")

    theme_id: str = Field(min_length=1, max_length=120)


def _audit(admin: User, action: str, agent_id: int, **extra: object) -> None:
    """Write one admin action to the application audit log."""
    detail = " ".join(f"{key}={value}" for key, value in extra.items())
    logger.info("audit action=%s admin=%s agent=%s %s", action, admin.username, agent_id, detail)


def _attachment_headers(filename: str) -> dict[str, str]:
    """Force a download with an injection-safe filename and no content sniffing."""
    safe = safe_attachment_filename(filename)
    ascii_name = _ASCII_NAME.sub("_", safe).strip("._") or "bundle"
    disposition = (
        f'attachment; filename="{ascii_name}"; '
        f"filename*=UTF-8''{quote(safe, safe='')}"
    )
    return {"Content-Disposition": disposition, "X-Content-Type-Options": "nosniff"}


def _download(data: bytes, filename: str) -> Response:
    """Return a binary attachment response for diagnostics bundles."""
    media_type = "application/zip" if filename.endswith(".zip") else "application/octet-stream"
    return Response(content=data, media_type=media_type, headers=_attachment_headers(filename))


def _speech_error(exc: VoiceSpeakError) -> JSONResponse:
    """Return one speech failure as a safe detail plus a stable machine code."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "code": exc.code},
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/agents/{agent_id}/voice/speak")
async def speak(
    agent_id: int,
    payload: SpeechRequest,
    db: Session = Depends(get_db),
) -> Response:
    """Render one sentence through Muse native speech and return inline audio."""
    try:
        data, media_type = await voice_avatar_diag_service.speak_text(
            db, agent_id, payload.text, payload.voice_id
        )
    except VoiceSpeakError as exc:
        logger.info("voice speak rejected agent_id=%s code=%s", agent_id, exc.code)
        return _speech_error(exc)
    return Response(
        content=data,
        media_type=media_type,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/agents/{agent_id}/voice/dictation")
async def dictation(
    agent_id: int,
    file: UploadFile = File(...),
    sample_rate_hz: int = Query(default=DEFAULT_SAMPLE_RATE),
    db: Session = Depends(get_db),
) -> dict:
    """Transcribe one uploaded recording through Muse native dictation."""
    audio = await file.read(MAX_AUDIO_BYTES + 1)
    data = await voice_avatar_diag_service.transcribe_audio(db, agent_id, audio, sample_rate_hz)
    return {"data": data}


@router.get("/agents/{agent_id}/native-profile")
async def native_profile(agent_id: int, db: Session = Depends(get_db)) -> dict:
    """Return identity, avatar, channel status and theme state in one payload."""
    data = await voice_avatar_diag_service.native_profile(db, agent_id)
    return {"data": data}


@router.get("/agents/{agent_id}/avatar-thumbnail")
async def avatar_thumbnail(
    agent_id: int,
    path: str = Query(min_length=1, max_length=512),
    db: Session = Depends(get_db),
) -> Response:
    """Return one avatar asset thumbnail through the authenticated admin proxy."""
    data, media_type = await voice_avatar_diag_service.avatar_thumbnail(db, agent_id, path)
    return Response(
        content=data,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/agents/{agent_id}/avatar-video")
async def avatar_video(
    agent_id: int,
    path: str = Query(min_length=1, max_length=512),
    db: Session = Depends(get_db),
) -> Response:
    """Return one avatar animation video through the authenticated admin proxy."""
    data, media_type = await voice_avatar_diag_service.avatar_video(db, agent_id, path)
    return Response(
        content=data,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/agents/{agent_id}/chat-theme")
async def chat_theme(
    agent_id: int,
    payload: ThemeSelection,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    """Switch the account chat theme to one official option."""
    data = await voice_avatar_diag_service.save_chat_theme(db, agent_id, payload.theme_id)
    _audit(admin, "save_chat_theme", agent_id, theme=data.get("selected_theme_id"))
    return {"data": data}


@router.post("/agents/{agent_id}/diagnostics/dyi-export")
async def dyi_export(
    agent_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> Response:
    """Export the locked dynamic identity package as a download."""
    data, filename = await voice_avatar_diag_service.download_dyi_export(db, agent_id)
    _audit(admin, "export_agent_dyi", agent_id, filename=filename, size=len(data))
    return _download(data, filename)


@router.post("/agents/{agent_id}/diagnostics/bug-report")
async def bug_report(
    agent_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> Response:
    """Create and download one VM diagnostic log bundle."""
    data, filename = await voice_avatar_diag_service.download_bug_report(db, agent_id)
    _audit(admin, "download_bug_report", agent_id, filename=filename, size=len(data))
    return _download(data, filename)
