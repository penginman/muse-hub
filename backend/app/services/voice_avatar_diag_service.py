"""Business services for native speech, avatar identity, channels and diagnostics."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict

import httpx
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models import Agent
from app.services.muse_direct import voice_avatar_diag
from app.services.muse_direct.errors import MuseAuthError, MuseCancelledError
from app.services.muse_direct.voice_avatar_diag import VoiceSpeakError
from app.services.workspace_service import get_direct_agent

logger = logging.getLogger(__name__)

MAX_AUDIO_BYTES = voice_avatar_diag.MAX_AUDIO_BYTES
DEFAULT_SAMPLE_RATE = voice_avatar_diag.DEFAULT_SAMPLE_RATE

SPEECH_AUTH_HINT = "该 Agent 的 Muse 登录已失效，请在 Agent 设置里更新 Cookie 后重试"
SPEECH_FORBIDDEN_HINT = "当前 Muse 账号未开通原生语音朗读功能"
SPEECH_REJECTED_HINT = "上游 Muse 拒绝了这次朗读请求，请稍后重试并确认该 Agent 的音色配置"
_SPEECH_DISABLED_MARKERS = (
    "voice_calling_not_enabled",
    "speech feature is not available",
    "voice_not_enabled",
)
SPEECH_UNAVAILABLE_HINT = "上游 Muse 语音服务暂时不可用，请稍后重试"
SPEECH_TIMEOUT_HINT = "语音合成超时，请稍后重试"
SPEECH_NETWORK_HINT = "无法连接 Meta 语音服务，请检查网络或代理后重试"
SPEECH_UNKNOWN_HINT = "朗读失败：语音服务返回了无法识别的内容，请稍后重试"


async def _run(func, *args):
    """Run one blocking Meta call off the event loop and keep explicit HTTP codes."""
    try:
        return await asyncio.to_thread(func, *args)
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001 - Meta protocol failures are user-visible 400s
        raise AppError(str(exc) or "Muse 直连调用失败", 400) from exc


def _agent(db: Session, agent_id: int) -> Agent:
    """Load one logged-in direct Muse agent or raise 404/409."""
    return get_direct_agent(db, agent_id)


def _speak_agent(db: Session, agent_id: int) -> Agent:
    """Load the speech target, keeping 404/409 distinct for the speech UI."""
    try:
        return _agent(db, agent_id)
    except AppError as exc:
        code = {404: "agent_missing", 409: "agent_unavailable"}.get(exc.status_code)
        raise VoiceSpeakError(code or "invalid_request", exc.detail, exc.status_code) from exc


def _exception_chain(exc: BaseException):
    """Yield an exception and its wrapped causes, nearest first, without looping."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(seen) < 8:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _upstream_status(exc: BaseException) -> int | None:
    """Return the Muse gateway status carried inside a wrapped error, if any."""
    for item in _exception_chain(exc):
        if type(item).__name__ == "GatewayError":
            status = getattr(item, "status", None)
            return status if isinstance(status, int) else -1
    return None


def _is_timeout(exc: BaseException) -> bool:
    """Detect timeouts across httpx, asyncio and the gateway's bare TimeoutError."""
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return True
    return "timeout" in type(exc).__name__.lower()


def _is_speech_disabled(chain: list[BaseException]) -> bool:
    """Detect account-level 403 feature-not-enabled wrapped inside MuseAuthError."""
    for item in chain:
        if type(item).__name__ == "GatewayError" and getattr(item, "status", None) == 403:
            text = f"{getattr(item, 'payload', '')} {item}".lower()
            if any(marker in text for marker in _SPEECH_DISABLED_MARKERS):
                return True
    return False


def classify_speak_failure(exc: BaseException) -> VoiceSpeakError:
    """Map one speech failure onto a distinct code, Hub status and safe hint."""
    chain = list(_exception_chain(exc))
    if _is_speech_disabled(chain):
        return VoiceSpeakError("forbidden", SPEECH_FORBIDDEN_HINT, 403)
    if any(isinstance(item, MuseAuthError) for item in chain):
        return VoiceSpeakError("muse_auth", SPEECH_AUTH_HINT, 401)
    if any(isinstance(item, MuseCancelledError) for item in chain):
        return VoiceSpeakError("cancelled", "朗读请求已取消", 409)
    status = _upstream_status(exc)
    if status is not None:
        if status in (401, 403):
            return VoiceSpeakError("muse_auth", SPEECH_AUTH_HINT, 401)
        if 400 <= status < 500:
            return VoiceSpeakError("upstream_rejected", SPEECH_REJECTED_HINT, 502)
        return VoiceSpeakError("upstream_unavailable", SPEECH_UNAVAILABLE_HINT, 502)
    if any(_is_timeout(item) for item in chain):
        return VoiceSpeakError("timeout", SPEECH_TIMEOUT_HINT, 504)
    if any(isinstance(item, (httpx.ProxyError, httpx.ConnectError)) for item in chain):
        return VoiceSpeakError("network", SPEECH_NETWORK_HINT, 503)
    return VoiceSpeakError("unknown", SPEECH_UNKNOWN_HINT, 502)


async def _run_speech(func, *args):
    """Run one blocking speech call and map every failure onto a coded AppError."""
    try:
        return await asyncio.to_thread(func, *args)
    except VoiceSpeakError:
        raise
    except AppError as exc:
        raise VoiceSpeakError("invalid_request", exc.detail, exc.status_code) from exc
    except Exception as exc:  # noqa: BLE001 - speech failures never collapse into 400
        raise classify_speak_failure(exc) from exc


def _check_audio_size(audio: bytes) -> None:
    """Reject an empty or oversized recording before it reaches the gateway."""
    if not audio:
        raise AppError("录音内容为空", 400)
    if len(audio) > MAX_AUDIO_BYTES:
        raise AppError("录音文件不能超过 8MB", 413)


async def speak_text(
    db: Session, agent_id: int, text: str, voice_id: str | None = None
) -> tuple[bytes, str]:
    """Synthesize one sentence and return the audio payload plus media type."""
    agent = _speak_agent(db, agent_id)
    try:
        data, media_type = await _run_speech(
            voice_avatar_diag.synthesize_voice_speech, agent, text, voice_id
        )
    except VoiceSpeakError as exc:
        logger.warning(
            "native voice speak failed agent_id=%s code=%s status=%s",
            agent_id,
            exc.code,
            exc.status_code,
        )
        raise
    logger.info(
        "native voice speak agent_id=%s chars=%s bytes=%s",
        agent.id,
        len(text or ""),
        len(data),
    )
    return data, media_type


async def transcribe_audio(
    db: Session,
    agent_id: int,
    audio: bytes,
    sample_rate_hz: int = DEFAULT_SAMPLE_RATE,
) -> dict:
    """Transcribe one recorded clip and echo the normalized sample rate."""
    _check_audio_size(audio)
    agent = _agent(db, agent_id)
    result = await _run(voice_avatar_diag.transcribe_voice_audio, agent, audio, sample_rate_hz)
    logger.info(
        "native voice dictation agent_id=%s bytes=%s chars=%s",
        agent.id,
        len(audio),
        len(result.get("text") or ""),
    )
    return {"agent_id": agent.id, **result}


_PROFILE_CACHE_TTL = 300.0
_MEDIA_CACHE_TTL = 1800.0
_PROFILE_CACHE: dict[int, tuple[float, dict]] = {}
_THUMB_CACHE: OrderedDict[tuple[int, str], tuple[float, bytes, str]] = OrderedDict()
_VIDEO_CACHE: OrderedDict[tuple[int, str], tuple[float, bytes, str]] = OrderedDict()


def _media_get(
    store: OrderedDict[tuple[int, str], tuple[float, bytes, str]], key: tuple[int, str]
) -> tuple[bytes, str] | None:
    """Read one non-expired binary avatar entry from an LRU store."""
    entry = store.get(key)
    if entry is None:
        return None
    expires_at, data, media_type = entry
    if time.monotonic() >= expires_at:
        store.pop(key, None)
        return None
    store.move_to_end(key)
    return data, media_type


def _media_put(
    store: OrderedDict[tuple[int, str], tuple[float, bytes, str]],
    key: tuple[int, str],
    data: bytes,
    media_type: str,
    max_items: int,
) -> None:
    """Store one avatar binary entry with TTL and bounded LRU eviction."""
    store[key] = (time.monotonic() + _MEDIA_CACHE_TTL, data, media_type)
    store.move_to_end(key)
    while len(store) > max_items:
        store.popitem(last=False)


def clear_avatar_caches(agent_id: int | None = None) -> None:
    """Invalidate cached profile/avatar entries for one agent or all agents."""
    if agent_id is None:
        _PROFILE_CACHE.clear()
        _THUMB_CACHE.clear()
        _VIDEO_CACHE.clear()
        return
    _PROFILE_CACHE.pop(agent_id, None)
    for store in (_THUMB_CACHE, _VIDEO_CACHE):
        for key in [k for k in store if k[0] == agent_id]:
            store.pop(key, None)


async def native_profile(db: Session, agent_id: int) -> dict:
    """Read identity, avatar, channel status and themes for one agent (5m cached)."""
    agent = _agent(db, agent_id)
    cached = _PROFILE_CACHE.get(agent.id)
    if cached and time.monotonic() < cached[0]:
        return dict(cached[1])
    data = await _run(voice_avatar_diag.get_native_profile_bundle, agent)
    result = {"agent_id": agent.id, **data}
    _PROFILE_CACHE[agent.id] = (time.monotonic() + _PROFILE_CACHE_TTL, result)
    return dict(result)


async def avatar_thumbnail(db: Session, agent_id: int, path: str) -> tuple[bytes, str]:
    """Return a thumbnail for one avatar asset path (30m LRU cached)."""
    agent = _agent(db, agent_id)
    key = (agent.id, path)
    if cached := _media_get(_THUMB_CACHE, key):
        return cached
    data, media_type = await _run(voice_avatar_diag.fetch_avatar_thumbnail, agent, path)
    _media_put(_THUMB_CACHE, key, data, media_type, max_items=64)
    return data, media_type


async def avatar_video(db: Session, agent_id: int, path: str) -> tuple[bytes, str]:
    """Return one avatar animation video for the identity card (30m LRU cached)."""
    agent = _agent(db, agent_id)
    key = (agent.id, path)
    if cached := _media_get(_VIDEO_CACHE, key):
        return cached
    data, media_type = await _run(voice_avatar_diag.fetch_avatar_video, agent, path)
    _media_put(_VIDEO_CACHE, key, data, media_type, max_items=32)
    return data, media_type


async def save_chat_theme(db: Session, agent_id: int, theme_id: str) -> dict:
    """Switch the Muse account chat theme after validating the id."""
    agent = _agent(db, agent_id)
    data = await _run(voice_avatar_diag.set_chat_theme, agent, theme_id)
    _PROFILE_CACHE.pop(agent.id, None)
    logger.info(
        "native chat theme agent_id=%s theme=%s", agent.id, data.get("selected_theme_id")
    )
    return {"agent_id": agent.id, **data}


async def download_dyi_export(db: Session, agent_id: int) -> tuple[bytes, str]:
    """Export the locked dynamic identity package for one agent."""
    agent = _agent(db, agent_id)
    data, filename = await _run(voice_avatar_diag.export_agent_dyi, agent)
    logger.info("native dyi export agent_id=%s bytes=%s", agent.id, len(data))
    return data, filename


async def download_bug_report(db: Session, agent_id: int) -> tuple[bytes, str]:
    """Create and download one VM diagnostic log bundle."""
    agent = _agent(db, agent_id)
    data, filename = await _run(voice_avatar_diag.create_and_download_bug_report, agent)
    logger.info("native bug report agent_id=%s bytes=%s", agent.id, len(data))
    return data, filename
