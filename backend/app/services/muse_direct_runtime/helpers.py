"""Database, session and progress helpers for direct Muse runs."""

import asyncio
import inspect
import json
import time
from types import SimpleNamespace

from sqlalchemy import func, or_, select

from datetime import timedelta, timezone

from app.core.config import settings
from app.core.db import SessionLocal
from app.models.base import utcnow
from app.models import Agent, AgentRun, AgentRunStep, Channel, ChannelMember, Task
from app.realtime.hub import manager
from app.services import cloud_login_cdp, discussion_service, muse_direct_client, run_service, session_binding_service
from app.services.error_text import is_transient_error
from app.services.muse_direct_runtime.state import PROGRESS_STEP_LIMIT, REFRESH_COOLDOWN_SECONDS, _refresh_cooldown, logger


async def _try_auto_refresh(agent_id: int) -> bool:
    """Rate-limited headless cookie renewal when a saved cloud profile exists."""
    now = asyncio.get_running_loop().time()
    if now - _refresh_cooldown.get(agent_id, 0.0) < REFRESH_COOLDOWN_SECONDS:
        return False
    if not cloud_login_cdp.has_profile(agent_id):
        return False
    _refresh_cooldown[agent_id] = now
    return await cloud_login_cdp.headless_refresh(agent_id)

def _direct_agents(db) -> list[Agent]:
    """Return authenticated direct agents whose queue must be examined.

    Working / waiting-human agents are included on purpose: the dispatcher
    is the only place that releases a stale running run, and excluding busy
    agents made that release unreachable, deadlocking their queue forever.
    _next_queued_run still refuses to start new work while a live run exists.
    """
    statement = select(Agent).where(
        Agent.transport == "muse_direct",
        Agent.status.in_(("idle", "thinking", "working", "waiting_human")),
        Agent.muse_cookie_enc.is_not(None),
    )
    return list(db.scalars(statement).all())

def _next_queued_run(db, agent_id: int) -> AgentRun | None:
    """Find a run that is a chat delivery or a still-pending task when agent is not already running."""
    running = db.scalar(
        select(AgentRun).where(AgentRun.agent_id == agent_id, AgentRun.status == "running").limit(1)
    )
    if running is not None:
        # A background run past the absolute cap is truly stuck; release the
        # agent instead of blocking its queue forever.
        started = running.started_at or running.created_at
        if started is not None and started.tzinfo is None:
            # SQLite hands back naive datetimes; stored values are UTC.
            started = started.replace(tzinfo=timezone.utc)
        cap = settings.muse_reply_max_seconds + settings.muse_reply_idle_timeout_seconds
        if started is not None and utcnow() - started > timedelta(seconds=cap):
            owns = run_service.owns_agent(db, agent_id, running.id)
            run_service.transition(
                db, running, "failed", expected="running",
                reason="background_run_stale", actor="direct_runner")
            agent = db.get(Agent, agent_id)
            if owns and agent is not None and agent.status in ("working", "thinking", "waiting_human"):
                agent.status = "idle"
                agent.current_task_id = None
                agent.current_step = "后台任务超时未回，已释放队列"
                agent.progress = 0
            db.commit()
        else:
            return None
    statement = (
        select(AgentRun)
        .outerjoin(Task, Task.id == AgentRun.task_id)
        .where(
            AgentRun.agent_id == agent_id,
            AgentRun.status == "queued",
            or_(AgentRun.task_id.is_(None), Task.status.in_(("pending", "rejected"))),
        )
        .order_by(AgentRun.priority.desc(), AgentRun.id.asc())
        .limit(1)
    )
    run = db.scalar(statement)
    if run is not None and not discussion_service.discussion_turn_ready(db, run):
        return None
    return run

def _ensure_member(db, channel_id: int, agent_id: int) -> None:
    """Keep direct agents as explicit channel members."""
    exists = db.scalar(
        select(ChannelMember.id).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent_id
        )
    )
    if exists is None:
        db.add(ChannelMember(channel_id=channel_id, agent_id=agent_id, auto_reply=True))
        db.flush()

def _add_step(db, run_id: int, kind: str, detail: dict) -> None:
    """Append one ordered execution step."""
    current = db.scalar(
        select(AgentRunStep.step_no)
        .where(AgentRunStep.run_id == run_id)
        .order_by(AgentRunStep.step_no.desc())
    )
    db.add(AgentRunStep(
        run_id=run_id,
        step_no=int(current or 0) + 1,
        kind=kind,
        detail_json=json.dumps(detail, ensure_ascii=False, default=str),
    ))

def _agent_channel(db, agent: Agent) -> Channel | None:
    """Pick a DM first, then #general, then any joined channel for cards."""
    dm = db.scalar(
        select(Channel).where(Channel.channel_type == "dm", Channel.dm_agent_id == agent.id)
    )
    if dm is not None:
        return dm
    general = db.scalar(select(Channel).where(Channel.slug == "general"))
    if general is not None:
        member = db.scalar(
            select(ChannelMember.id).where(
                ChannelMember.channel_id == general.id, ChannelMember.agent_id == agent.id
            )
        )
        if member is not None:
            return general
    return db.scalar(
        select(Channel)
        .join(ChannelMember, ChannelMember.channel_id == Channel.id)
        .where(ChannelMember.agent_id == agent.id)
        .order_by(Channel.id.asc())
    )

def _reply_rich(reply) -> dict:
    """Normalize a legacy string or rich reply into the metadata contract."""
    rich = getattr(reply, "rich", None)
    if isinstance(rich, dict):
        return rich
    return {"text": str(reply or ""), "choices": [], "files": [], "card": None, "seq": 0}

def _ensure_channel_session(
    run_id: int, agent_id: int, scope_type: str = "channel", scope_id: int | None = None
) -> str | None:
    """Route runs by agent.session_mode and bind side chats to channel/thread/task scope."""
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        agent = db.get(Agent, agent_id)
        channel = db.get(Channel, run.channel_id) if run is not None else None
        if agent is None or channel is None:
            return None
        mode = getattr(agent, "session_mode", "side_chat") or "side_chat"
        if mode == "main":
            return None
        if mode == "custom":
            return agent.muse_session_id or None
        binding = session_binding_service.get_or_create_binding(
            db, agent.id, channel.id, scope_type, scope_id or channel.id
        )
        db.commit()
        return session_binding_service.ensure_meta_session(db, agent, channel, binding)

def _is_transient(error: Exception) -> bool:
    """Recognize the short network faults that deserve one delayed retry."""
    return is_transient_error(error)

def _is_heartbeat_text(text: str) -> bool:
    """Return whether a progress line is only a silence heartbeat."""
    return text.startswith("已运行 ") or text.startswith("已等待 ") or "无新进度" in text

def _sync_agent_step(agent_id: int, text: str) -> None:
    """Mirror meaningful progress onto the agent row for live-status readers."""
    try:
        with SessionLocal() as db:
            agent = db.get(Agent, agent_id)
            if agent is None:
                return
            agent.current_step = text[:200]
            agent.progress = 30
            db.commit()
    except Exception:  # noqa: BLE001 - progress never blocks the run
        pass

def _record_progress_step(run_id: int, text: str, elapsed: int, stalled: bool) -> None:
    """Persist one meaningful progress step in an isolated session, best effort."""
    try:
        with SessionLocal() as db:
            count = db.scalar(
                select(func.count()).select_from(AgentRunStep).where(
                    AgentRunStep.run_id == run_id, AgentRunStep.kind == "progress")
            )
            if int(count or 0) >= PROGRESS_STEP_LIMIT:
                return
            _add_step(db, run_id, "progress", {
                "current_step": text[:200], "text": text[:200],
                "elapsed_seconds": int(elapsed), "stalled": bool(stalled),
            })
            db.commit()
    except Exception:  # noqa: BLE001 - progress never blocks the run
        pass

def _progress_callback(loop, channel_id: int, agent: Agent, run_id: int | None = None):
    """Build a thread-safe status callback that records meaningful progress."""
    agent_id, handle = agent.id, agent.handle
    started_at = time.monotonic()
    last_text = [""]
    def report(text: str) -> None:
        value = str(text or "").strip()
        if not value:
            return
        now = time.monotonic()
        elapsed = int(max(0.0, now - started_at))
        heartbeat = _is_heartbeat_text(value)
        stalled = "无新进度" in value or value.startswith("已等待 ")
        draft = value.startswith("✍️ ")
        if value != last_text[0]:
            last_text[0] = value
            if not heartbeat:
                _sync_agent_step(agent_id, value)
            if not draft and run_id is not None:
                _record_progress_step(run_id, value, elapsed, stalled)
        payload = {"agent_id": agent_id, "handle": handle, "status": "working",
                   "current_step": value[:400] if draft else value[:200], "progress": 30,
                   "elapsed_seconds": elapsed, "stalled": stalled, "draft": draft}
        try:
            loop.call_soon_threadsafe(lambda: asyncio.create_task(
                manager.broadcast(channel_id, "agent.status", payload)))
        except RuntimeError:
            pass
    return report

def _supports_kwarg(send_callable, name: str) -> bool:
    """Return whether a send callable accepts the named keyword argument."""
    try:
        params = inspect.signature(send_callable).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
    )


def _supports_progress(send_callable) -> bool:
    return _supports_kwarg(send_callable, "on_progress")

async def _send_direct(snapshot, prompt: str, session_id: str | None, on_progress=None,
                       cancel_event=None):
    """Send one prompt with the required 1.5s transient-failure retry."""
    send_callable = muse_direct_client.send_message
    extra = {"on_progress": on_progress} if on_progress is not None and _supports_progress(send_callable) else {}
    if cancel_event is not None and _supports_kwarg(send_callable, "cancel_event"):
        extra["cancel_event"] = cancel_event
    for attempt in (1, 2):
        if cancel_event is not None and cancel_event.is_set():
            raise muse_direct_client.MuseCancelledError("已手动停止生成")
        try:
            return await asyncio.to_thread(
                send_callable, snapshot, prompt, session_id=session_id, **extra
            )
        except muse_direct_client.MuseAuthError:
            raise
        except Exception as error:  # noqa: BLE001
            if attempt == 2 or not _is_transient(error):
                raise
            await asyncio.sleep(1.5)


__all__ = [
    "_try_auto_refresh",
    "_direct_agents",
    "_next_queued_run",
    "_ensure_member",
    "_add_step",
    "_agent_channel",
    "_reply_rich",
    "_ensure_channel_session",
    "_is_transient",
    "_is_heartbeat_text",
    "_sync_agent_step",
    "_record_progress_step",
    "_progress_callback",
    "_supports_progress",
    "_send_direct",
]
