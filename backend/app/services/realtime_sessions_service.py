"""Realtime sessions service: per-agent stream quota, VM wake and cloud session actions."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import AsyncIterator

from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models import Agent, Message, normalize_reactions
from app.services.muse_direct import realtime_sessions
from app.services.muse_direct.errors import MuseAuthError, MuseDirectError
from app.services.workspace_service import get_direct_agent

logger = logging.getLogger(__name__)

MAX_STREAMS_PER_AGENT = 2
MAX_STREAM_SECONDS = 25.0
POLL_WINDOW_SECONDS = 10.0
EVENTS_PER_WINDOW = 20

_slots: dict[int, threading.BoundedSemaphore] = {}
_slots_lock = threading.Lock()


def acquire_stream_slot(agent_id: int) -> bool:
    """Reserve one of the two realtime stream slots for this agent."""
    with _slots_lock:
        slot = _slots.setdefault(int(agent_id), threading.BoundedSemaphore(MAX_STREAMS_PER_AGENT))
    return slot.acquire(blocking=False)


def release_stream_slot(agent_id: int) -> None:
    """Return a previously reserved stream slot, tolerating double release."""
    with _slots_lock:
        slot = _slots.get(int(agent_id))
    if slot is None:
        return
    try:
        slot.release()
    except ValueError:
        logger.warning("realtime stream slot over-release agent_id=%s", agent_id)


def reset_stream_slots() -> None:
    """Drop every slot counter; used by tests and after a full shutdown."""
    with _slots_lock:
        _slots.clear()


def get_agent(db: Session, agent_id: int) -> Agent:
    """Load one logged-in direct Muse agent or raise 404/409."""
    return get_direct_agent(db, agent_id)


async def _run(func, *args):
    """Run one blocking Muse call off the event loop and map failures to HTTP errors."""
    try:
        return await asyncio.to_thread(func, *args)
    except AppError:
        raise
    except MuseAuthError as exc:
        raise AppError(str(exc) or "Muse 登录已失效，请更新 Cookie", 401) from exc
    except MuseDirectError as exc:
        raise AppError(str(exc) or "Muse 网关暂不可用", 502) from exc
    except Exception as exc:  # noqa: BLE001 - gateway failures must stay user-visible
        raise AppError(str(exc) or "Muse 实时能力调用失败", 502) from exc


async def wake_vm(db: Session, agent_id: int, retry_count: int = 0) -> dict:
    """Wake one sleeping VM and return its public wake state."""
    agent = get_agent(db, agent_id)
    result = await _run(realtime_sessions.wake_agent_vm, agent, retry_count)
    logger.info(
        "muse vm wake agent_id=%s vm_id=%s status=%s awake=%s retryable=%s",
        agent_id, result.get("vm_id"), result.get("status"), result.get("awake"), result.get("retryable"),
    )
    return {"agent_id": agent_id, **result}


async def list_sessions(db: Session, agent_id: int) -> dict:
    """List the native cloud sessions of one Muse account."""
    agent = get_agent(db, agent_id)
    sessions = await _run(realtime_sessions.list_cloud_sessions, agent)
    return {"agent_id": agent_id, "sessions": sessions, "total": len(sessions)}


async def run_session_action(
    db: Session, agent_id: int, session_id: str, action: str, title: str | None = None
) -> dict:
    """Apply one whitelisted action to a native cloud session."""
    agent = get_agent(db, agent_id)
    result = await _run(realtime_sessions.manage_cloud_session, agent, session_id, action, title)
    logger.info(
        "audit action=cloud_session.%s agent_id=%s session_id=%s title=%s",
        action, agent_id, result.get("session_id"), result.get("title"),
    )
    return {"agent_id": agent_id, **result}


async def poke_session(db: Session, agent_id: int, session_id: str | None = None) -> dict:
    """Nudge a stuck native conversation."""
    agent = get_agent(db, agent_id)
    result = await _run(realtime_sessions.poke_cloud_session, agent, session_id)
    logger.info("audit action=cloud_session.poke agent_id=%s session_id=%s", agent_id, result.get("session_id"))
    return {"agent_id": agent_id, **result}


def _sync_local_reactions(
    db: Session, agent_id: int, message_id: str, emoji: str, remote: list[str] | None
) -> list[dict]:
    """Persist native reactions without clobbering Hub-local source entries.

    Native reactions have no known source, so they land as unknown-source
    entries; agent/admin entries recorded in the Hub are always kept.
    """
    rows = (
        db.query(Message)
        .filter(Message.sender_id == agent_id, Message.meta_json.contains(message_id))
        .order_by(Message.id.desc())
        .limit(5)
        .all()
    )
    target = next((row for row in rows if row.meta.get("native_message_id") == message_id), None)
    if target is None:
        return normalize_reactions(remote if remote is not None else [emoji])
    meta = dict(target.meta)
    current = normalize_reactions(meta.get("reactions"))
    known = [item for item in current if item["by"] or item["agent_id"] is not None]
    if remote is not None:
        unknown = [
            {"emoji": item, "by": "", "agent_id": None}
            for item in remote
            if not any(entry["emoji"] == item for entry in known)
        ]
        updated = normalize_reactions([*known, *unknown])
    else:
        entry = {"emoji": emoji, "by": "", "agent_id": None}
        updated = (
            [item for item in current if item != entry]
            if entry in current else [*current, entry]
        )
    meta["reactions"] = updated
    target.meta_json = json.dumps(meta, ensure_ascii=False)
    db.commit()
    return updated


async def toggle_reaction(db: Session, agent_id: int, message_id: str, emoji: str) -> dict:
    """Toggle one native reaction on a Muse message."""
    agent = get_agent(db, agent_id)
    result = await _run(realtime_sessions.toggle_native_reaction, agent, message_id, emoji)
    synced = _sync_local_reactions(db, agent_id, result["message_id"], result["emoji"], result.get("reactions"))
    logger.info("audit action=native_reaction.toggle agent_id=%s message_id=%s", agent_id, result.get("message_id"))
    return {"agent_id": agent_id, **result, "reactions": synced}


def _sse(payload: dict) -> str:
    """Encode one SSE data frame."""
    return f"data: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"


async def _topic_frames(
    agent: Agent, topic: str, window: float, seen: set[str]
) -> AsyncIterator[str]:
    """Poll one topic once and yield its unseen events tagged with that topic."""
    try:
        events = await asyncio.wait_for(
            _run(realtime_sessions.poll_subscription_events, agent, topic, EVENTS_PER_WINDOW, window * 0.9),
            timeout=window,
        )
    except (AppError, asyncio.TimeoutError) as exc:
        detail = exc.detail if isinstance(exc, AppError) else "实时主题读取超时"
        yield _sse({"type": "error", "topic": topic, "detail": detail})
        return
    for event in events:
        digest = f"{topic}|{event.get('kind')}|{json.dumps(event.get('data'), sort_keys=True, ensure_ascii=False)}"
        if digest in seen:
            continue
        seen.add(digest)
        if len(seen) > 500:
            seen.clear()
        yield _sse({"type": "event", "topic": topic, **event})


async def stream_frames(
    agent: Agent, agent_id: int, topics: str | list[str], *, release_on_exit: bool = True
) -> AsyncIterator[str]:
    """Yield bounded SSE frames for one agent; one stream carries its subscribed topics."""
    wanted = [topics] if isinstance(topics, str) else list(topics)
    deadline = time.monotonic() + MAX_STREAM_SECONDS
    seen: set[str] = set()
    try:
        yield _sse(
            {"type": "open", "topics": wanted, "topic": ",".join(wanted), "max_seconds": MAX_STREAM_SECONDS}
        )
        while time.monotonic() < deadline:
            cycle = time.monotonic()
            fresh = 0
            # The pooled gateway serializes reads. Share a short polling round fairly.
            for index, topic in enumerate(wanted):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                budget = min(POLL_WINDOW_SECONDS / len(wanted), remaining / (len(wanted) - index))
                async for frame in _topic_frames(agent, topic, budget, seen):
                    fresh += 1
                    yield frame
            if not fresh:
                yield ": ping\n\n"
            await asyncio.sleep(max(0, min(deadline, cycle + 0.5) - time.monotonic()))
        yield _sse(
            {
                "type": "closed",
                "topics": wanted,
                "topic": ",".join(wanted),
                "reason": "server_timeout",
                "reconnect_after_ms": 1500,
            }
        )
    finally:
        if release_on_exit:
            release_stream_slot(agent_id)


__all__ = [
    "MAX_STREAMS_PER_AGENT",
    "MAX_STREAM_SECONDS",
    "EVENTS_PER_WINDOW",
    "POLL_WINDOW_SECONDS",
    "acquire_stream_slot",
    "release_stream_slot",
    "reset_stream_slots",
    "get_agent",
    "wake_vm",
    "list_sessions",
    "run_session_action",
    "poke_session",
    "toggle_reaction",
    "stream_frames",
]
