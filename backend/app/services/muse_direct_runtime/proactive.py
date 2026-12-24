"""Proactive push and side-channel event synchronization."""

import asyncio
import json
from datetime import timedelta

from sqlalchemy import select

from app.core.db import SessionLocal, release_connection
from app.models import Agent, AgentRun, Channel, ChannelMember, Message
from app.models.base import utcnow
from app.services import agent_avatar_service, agent_memory_service, bridge_service, muse_direct_client, notification_service, router_service, run_service, shared_workspace_service, task_ticket_service
from app.services.muse_direct_runtime.approvals import _mark_auth_expired
from app.services.muse_direct_runtime.attachments import _save_vm_attachments
from app.services.muse_direct_runtime.helpers import _agent_channel, _try_auto_refresh
from app.services.muse_direct_runtime.refresh import (
    _clear_stale_transient_step,
    _note_transient_auth_error,
)
from app.services.muse_direct_runtime.state import _seen_task_runs, _session_seen_seq, logger


def _proactive_channel(db, agent: Agent) -> Channel | None:
    """Route proactive pushes by agent.proactive_target: dm, general, selected, or off."""
    target = getattr(agent, "proactive_target", "dm") or "dm"
    if target == "off":
        return None
    if target == "selected":
        channel_id = getattr(agent, "proactive_channel_id", None)
        channel = db.get(Channel, channel_id) if channel_id else None
        member = db.scalar(select(ChannelMember.id).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent.id
        )) if channel is not None else None
        if channel is not None and channel.channel_type == "group" and member is not None:
            return channel
        logger.warning("proactive selected channel unavailable for @%s: %s", agent.handle, channel_id)
        return None
    if target == "dm":
        dm = db.scalar(select(Channel).where(Channel.slug == f"dm-{agent.id}"))
        if dm is not None:
            return dm
        return _agent_channel(db, agent)
    general = db.scalar(select(Channel).where(Channel.slug == "general"))
    if general is not None:
        member = db.scalar(
            select(ChannelMember.id).where(
                ChannelMember.channel_id == general.id, ChannelMember.agent_id == agent.id
            )
        )
        if member is not None:
            return general
    return _agent_channel(db, agent)

def _route_synced_message(db, channel: Channel, message: Message, agent=None) -> list[int]:
    """Route a synced agent message like a normal reply.

    Late replies delivered after the wait window (and proactive pushes)
    used to bypass routing entirely: the bubble appeared in the channel
    but an @mention inside it never triggered the mentioned member.
    Agent senders without mentions route to nobody, so this only wakes
    explicitly mentioned peers (pure-ack and hop guards still apply).
    """
    extra_ids: list[int] = []
    if agent is not None:
        avatar = agent_avatar_service.process_message_marker(db, message, agent)
        if avatar is not None and avatar.get("feedback_message_id"):
            extra_ids.append(avatar["feedback_message_id"])
    if channel.channel_type == "group":
        router_service.route_message(db, channel, message, "chat")
        if agent is not None:
            outcome = task_ticket_service.process_message_markers(
                db, channel, message, agent)
            return [*extra_ids, *outcome["card_message_ids"],
                    *outcome.get("feedback_message_ids", [])]
    return extra_ids


def _build_proactive_message(
    agent: Agent, channel: Channel, rich: dict, *, proactive_badge: bool = True,
    db=None, hop_count: int = 1,
    thread_id: int | None = None, task_id: int | None = None,
) -> Message | None:
    """Persist one proactive push or async follow-up with its rich metadata."""
    text = str(rich.get("text") or "").strip()
    if not text and not rich.get("files"):
        return None
    if db is not None and rich.get("files"):
        release_connection(db)  # attachment downloads must not hold a pooled connection
    attachments = _save_vm_attachments(agent, rich.get("files") or [])
    meta: dict = {"choices": rich.get("choices") or []}
    if proactive_badge:
        meta["proactive_push"] = True
    if attachments:
        meta["attachments"] = attachments
    if rich.get("card"):
        meta["card"] = rich["card"]
    message = Message(
        channel_id=channel.id, thread_id=thread_id, sender_type="agent", sender_id=agent.id,
        sender_name=agent.handle, msg_type="chat", content=text or "（附件媒体）",
        mentions_json=json.dumps(router_service.parse_mentions(text), ensure_ascii=False),
        task_id=task_id,
        hop_count=hop_count,
        meta_json=json.dumps(meta, ensure_ascii=False),
    )
    agent.last_seen_seq = max(agent.last_seen_seq, int(rich.get("seq") or 0))
    return message

def _safe_node_id() -> str:
    """Return this Muse Hub instance's muse-cli device/node id, or empty if unavailable."""
    try:
        return muse_direct_client._node_id()
    except Exception:  # noqa: BLE001
        return ""

def _event_device_and_exec(event: dict) -> tuple[str, str]:
    """Extract originating device_id and root_message_execution_id from a Meta event."""
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    ctx = payload.get("chat_context") if isinstance(payload.get("chat_context"), dict) else {}
    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    dev = str(ctx.get("device_id") or meta.get("client_device_id") or "").strip()
    exec_id = str(meta.get("root_message_execution_id") or "").strip()
    return dev, exec_id

def _external_exec_ids(events: list[dict], our_node_id: str) -> set[str]:
    """Collect execution ids triggered by user messages from the official Muse App/Web."""
    ids: set[str] = set()
    for ev in events:
        if ev.get("event_name") != "message.user":
            continue
        dev, exec_id = _event_device_and_exec(ev)
        if exec_id and (not our_node_id or (dev and dev != our_node_id)):
            ids.add(exec_id)
    return ids

def _is_external_client_event(event: dict, our_node_id: str, ext_exec_ids: set[str]) -> bool:
    """Return True when an assistant reply belongs to an external official Muse App chat."""
    dev, exec_id = _event_device_and_exec(event)
    if exec_id and exec_id in ext_exec_ids:
        return True
    return bool(dev and our_node_id and dev != our_node_id)

def _should_sync_event(event: dict, rich: dict | None) -> bool:
    """Accept proactive pushes, late-arriving media files, and async assistant follow-ups."""
    if not rich or not rich.get("final") or muse_direct_client._is_commentary(event):
        return False
    if rich.get("push") or rich.get("files"):
        return True
    return event.get("event_name") == "message.assistant"

def _sync_scheduled_task_runs(db, agent: Agent, channel: Channel, already_pushed: bool) -> list[int]:
    """Catch scheduled Meta task completions even when Muse writes to a sub-session."""
    release_connection(db)
    try:
        runs = muse_direct_client.list_recent_scheduled_runs(agent, limit=8)
    except Exception:  # noqa: BLE001 - best-effort safety net
        return []
    seen = _seen_task_runs.get(agent.id)
    if seen is None:
        _seen_task_runs[agent.id] = {str(r.get("run_id") or "") for r in runs if r.get("run_id")}
        return []
    created: list[int] = []
    for row in reversed(runs):
        rid = str(row.get("run_id") or "")
        if not rid or rid in seen:
            continue
        seen.add(rid)
        if already_pushed or row.get("status") != "succeeded" or row.get("trigger_reason") != "scheduled":
            continue
        job_id = str(row.get("job_id") or "").lower()
        if job_id == "heartbeat" or job_id.startswith("feed-pulse"):
            continue
        summary = str(row.get("result_summary") or "").strip()
        lower = summary.lower()
        if not summary or any(k in lower for k in ("skipped heartbeat", "tier_offslot", "slot unconsumed")):
            continue
        title = str(row.get("job_id") or "定时任务")
        msg = Message(
            channel_id=channel.id, sender_type="agent", sender_id=agent.id,
            sender_name=agent.handle, msg_type="chat",
            content=f"⏰ 定时任务「{title}」已触发：\n{summary}",
            mentions_json=json.dumps(
                router_service.parse_mentions(summary), ensure_ascii=False
            ),
            hop_count=1,
            meta_json=json.dumps({"choices": [], "proactive_push": True}, ensure_ascii=False),
        )
        db.add(msg)
        db.flush()
        created.extend(_route_synced_message(db, channel, msg, agent))
        created.append(msg.id)
        notification_service.notify_webhook("proactive_push", f"@{agent.handle} 定时任务触发", msg.content[:500])
    return created

def _collect_sync_rich_items(events: list[dict], cursor: int, our_node_id: str) -> list[dict]:
    """Filter new non-external final events and merge trailing media presentations into prior text."""
    ext_exec_ids = _external_exec_ids(events, our_node_id)
    items: list[dict] = []
    for event in sorted(events, key=lambda item: int(item.get("seq") or 0)):
        seq = int(event.get("seq") or 0)
        if seq <= cursor or _is_external_client_event(event, our_node_id, ext_exec_ids):
            continue
        rich = muse_direct_client.rich_message(event)
        if not _should_sync_event(event, rich):
            continue
        if items and not rich.get("text") and rich.get("files") and (seq - int(items[-1].get("seq") or 0)) <= 3:
            items[-1]["files"] = [*(items[-1].get("files") or []), *rich["files"]]
            items[-1]["seq"] = seq
            continue
        items.append(dict(rich))
    return items

def _superseded_by_interrupt(db, agent: Agent, channel: Channel | None) -> bool:
    """True while an interrupted run's merged successor has not finished.

    Any assistant event synced in that window belongs to the interrupted
    generation (the successor prompt has not produced its reply yet, or
    its own run owns delivery), so it must be dropped, not surfaced.
    """
    conditions = [AgentRun.agent_id == agent.id, AgentRun.status == "interrupted"]
    if channel is not None:
        conditions.append(AgentRun.channel_id == channel.id)
    interrupted = db.scalar(
        select(AgentRun).where(*conditions).order_by(AgentRun.id.desc()).limit(1)
    )
    if interrupted is None:
        return False
    successor = db.scalar(select(AgentRun.id).where(
        AgentRun.interrupted_run_id == interrupted.id,
        AgentRun.status.in_(("queued", "running", "waiting_approval")),
    ).limit(1))
    return successor is not None


def _recent_run(db, agent: Agent, channel: Channel) -> bool:
    """Whether this agent finished a run here recently (async follow-up)."""
    since = utcnow() - timedelta(minutes=30)
    return db.scalar(select(AgentRun.id).where(
        AgentRun.agent_id == agent.id, AgentRun.channel_id == channel.id,
        AgentRun.status == "done", AgentRun.finished_at >= since,
    ).limit(1)) is not None


def _sync_channel_session_followups(
    db, agent: Agent, channel: Channel, session_id: str, our_node_id: str
) -> list[int]:
    """Pull async follow-up messages and screenshots/videos from one channel's side-chat session."""
    background_run = db.scalar(select(AgentRun).where(
        AgentRun.agent_id == agent.id, AgentRun.channel_id == channel.id,
        AgentRun.status == "running", AgentRun.error_detail == "background_timeout",
    ).limit(1))
    release_connection(db)
    trigger = db.get(Message, background_run.trigger_message_id) if background_run is not None else None
    late_thread_id = (
        trigger.thread_id
        if trigger is not None and trigger.channel_id == channel.id
        else None
    )
    late_task_id = background_run.task_id if background_run is not None else None
    events = muse_direct_client.list_chat_events(agent, session_id=session_id, limit=25)
    max_seq = max((int(ev.get("seq") or 0) for ev in events), default=0)
    key = (agent.id, session_id)
    cursor = _session_seen_seq.get(key, agent.last_seen_seq)
    if cursor == 0 and background_run is None:
        _session_seen_seq[key] = max_seq
        return []
    if background_run is None and channel.channel_type == "group" and not _recent_run(db, agent, channel):
        # No-mention, no-reply: a spontaneous side-chat reply with no
        # corresponding run never enters a group channel; just advance
        # the cursor so it cannot replay later. DM channels keep syncing,
        # and async follow-ups to a just-finished run still land.
        _session_seen_seq[key] = max(cursor, max_seq)
        if max_seq > agent.last_seen_seq:
            agent.last_seen_seq = max_seq
        return []
    if background_run is None and _superseded_by_interrupt(db, agent, channel):
        # Drop the interrupted generation's late events and move the cursor
        # past them so they can never replay after the merged reply lands.
        _session_seen_seq[key] = max(cursor, max_seq)
        if max_seq > agent.last_seen_seq:
            agent.last_seen_seq = max_seq
        return []
    created: list[int] = []
    reacted = False
    for rich in _collect_sync_rich_items(events, cursor, our_node_id):
        emojis = agent_memory_service.emoji_only_reactions(str(rich.get("text") or ""))
        if emojis and background_run is not None and not rich.get("files"):
            # Late emoji-only reply: reaction on the trigger, no text bubble.
            agent_memory_service.add_reactions(
                db, agent, channel.id, background_run.trigger_message_id, emojis
            )
            reacted = True
            continue
        hop_count = background_run.hop_count + 1 if background_run is not None else 1
        message = _build_proactive_message(
            agent, channel, rich, proactive_badge=False, db=db, hop_count=hop_count,
            thread_id=late_thread_id, task_id=late_task_id,
        )
        if message is None:
            continue
        db.add(message)
        db.flush()
        card_ids = _route_synced_message(db, channel, message, agent)
        created.append(message.id)
        created.extend(card_ids)
    _session_seen_seq[key] = max(cursor, max_seq)
    if max_seq > agent.last_seen_seq:
        agent.last_seen_seq = max_seq
    if (created or reacted) and background_run is not None:
        # The late final reply just landed: close the background run and
        # release the agent so its queue can move again.
        owns = run_service.owns_agent(db, agent.id, background_run.id)
        run_service.transition(
            db, background_run, "done", expected="running",
            actor="proactive_sync")
        if owns and agent.status in ("working", "thinking", "waiting_human"):
            agent.status = "idle"
            agent.current_task_id = None
            agent.current_step = "回复完成"
            agent.progress = 100
        # The supervisor may have edited the shared workspace meanwhile.
        shared_workspace_service.pull_from_vm(db, agent, channel)
    return created

def _sync_side_chat_followups(db, agent: Agent, our_node_id: str) -> list[int]:
    """Keep every channel's bound Meta side-chat session alive so async browser/file follow-ups arrive."""
    main_sid = (agent.muse_session_id or "").strip()
    rows = db.execute(
        select(ChannelMember, Channel)
        .join(Channel, Channel.id == ChannelMember.channel_id)
        .where(ChannelMember.agent_id == agent.id, ChannelMember.meta_session_id.is_not(None))
    ).all()
    created: list[int] = []
    for member, channel in rows:
        sid = (member.meta_session_id or "").strip()
        if not sid or sid == main_sid:
            continue
        busy = db.scalar(select(AgentRun).where(
            AgentRun.agent_id == agent.id, AgentRun.channel_id == channel.id, AgentRun.status == "running"
        ).limit(1))
        # A live run owns its reply; a background-timeout run has no waiter
        # left, so this sync is the only path that can deliver its reply.
        if busy is not None and busy.error_detail != "background_timeout":
            continue
        try:
            created.extend(_sync_channel_session_followups(db, agent, channel, sid, our_node_id))
        except muse_direct_client.MuseAuthError:
            raise
        except muse_direct_client.MuseDirectError as error:
            _note_transient_auth_error(db, agent, error)
            continue
        except Exception as error:  # noqa: BLE001 - one flaky side-chat must not break peers
            logger.warning("side-chat follow-up poll failed for @%s ch=%s: %s", agent.handle, channel.id, error)
    return created

def _proactive_agent(agent_id: int) -> tuple[bool, list[int]]:
    """Collect one idle agent's side-chat async follow-ups and main-session proactive pushes."""
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        if agent is None:
            return False, []
        if agent.status == "auth_expired":
            # Do not poll side-chat/main history upstream for already-expired
            # cookies every 8s; recovery is handled by the renewal paths.
            return False, []
        was_auth_expired = agent.status == "auth_expired"
        was_busy = agent.status in ("working", "thinking")
        our_node_id = _safe_node_id()
        created: list[int] = []
        try:
            created.extend(_sync_side_chat_followups(db, agent, our_node_id))
        except muse_direct_client.MuseAuthError:
            _mark_auth_expired(db, agent, "Muse Cookie 已失效，主动推送失败")
            return True, []
        if was_busy:
            # Busy agents only get background-run reconciliation above;
            # main-session proactive pushes wait until they are idle so a
            # live reply is never delivered twice.
            db.commit()
            return False, created
        channel = _proactive_channel(db, agent)
        if channel is not None:
            created.extend(_sync_main_proactive(db, agent, channel, our_node_id))
        db.commit()
        auth_changed = agent.status == "auth_expired" and not was_auth_expired
        return auth_changed, created

def _sync_main_proactive(db, agent: Agent, channel: Channel, our_node_id: str) -> list[int]:
    """Poll the agent's primary/configured Meta session for unsolicited pushes and cron runs."""
    release_connection(db)
    try:
        events = muse_direct_client.list_chat_events(
            agent, session_id=agent.muse_session_id or None, limit=30
        )
    except muse_direct_client.MuseAuthError:
        _mark_auth_expired(db, agent, "Muse Cookie 已失效，主动推送失败")
        return []
    except muse_direct_client.MuseDirectError as error:
        _note_transient_auth_error(db, agent, error)
        return []
    except Exception as error:  # noqa: BLE001
        logger.warning("proactive history failed for @%s: %s", agent.handle, error)
        return []
    if _clear_stale_transient_step(agent):
        logger.info("muse_direct cleared stale transient step agent_id=%s", agent.id)
    max_seq = max((int(event.get("seq") or 0) for event in events), default=0)
    if agent.last_seen_seq == 0:
        agent.last_seen_seq = max_seq
        return []
    if _superseded_by_interrupt(db, agent, None):
        if max_seq > agent.last_seen_seq:
            agent.last_seen_seq = max_seq
        return []
    created: list[int] = []
    for rich in _collect_sync_rich_items(events, agent.last_seen_seq, our_node_id):
        message = _build_proactive_message(agent, channel, rich, proactive_badge=True, db=db)
        if message is None:
            continue
        db.add(message)
        db.flush()
        card_ids = _route_synced_message(db, channel, message, agent)
        created.append(message.id)
        created.extend(card_ids)
        notification_service.notify_webhook(
            "proactive_push", f"@{agent.handle} 主动推送", (message.content or "")[:500]
        )
    if max_seq > agent.last_seen_seq:
        agent.last_seen_seq = max_seq
    created.extend(_sync_scheduled_task_runs(db, agent, channel, already_pushed=bool(created)))
    return created

async def sync_proactive_pushes_once() -> int:
    """Poll direct agents for Meta-initiated pushes without replaying history."""
    with SessionLocal() as db:
        rows = list(db.execute(select(Agent.id, Agent.current_step).where(
            Agent.transport == "muse_direct", Agent.muse_cookie_enc.is_not(None)
        )).all())
    agent_ids = [row[0] for row in rows]
    before_steps = {row[0]: row[1] for row in rows}
    count = 0
    for idx, agent_id in enumerate(agent_ids):
        if idx > 0:
            await asyncio.sleep(0.4)
        auth_changed, message_ids = await asyncio.to_thread(_proactive_agent, agent_id)
        if auth_changed and await _try_auto_refresh(agent_id):
            continue
        with SessionLocal() as db:
            agent = db.get(Agent, agent_id)
            if agent is None:
                continue
            step_changed = agent.current_step != before_steps.get(agent_id)
            if auth_changed or message_ids or step_changed:
                await bridge_service.broadcast_agent_status(db, agent)
            for message_id in message_ids:
                message = db.get(Message, message_id)
                if message is not None:
                    await bridge_service.broadcast_message_result(db, message)
            count += len(message_ids)
    return count


__all__ = [
    "_proactive_channel",
    "_build_proactive_message",
    "_safe_node_id",
    "_event_device_and_exec",
    "_external_exec_ids",
    "_is_external_client_event",
    "_should_sync_event",
    "_sync_scheduled_task_runs",
    "_collect_sync_rich_items",
    "_sync_channel_session_followups",
    "_sync_side_chat_followups",
    "_proactive_agent",
    "_sync_main_proactive",
    "sync_proactive_pushes_once",
]
