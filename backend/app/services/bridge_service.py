"""External agent bridge: handshake, heartbeat, mailbox, tasks and messages."""

import asyncio
import json
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.models import Agent, AgentRun, AgentRunStep, Channel, ChannelMember, InteractionRequest, Message, Task, Thread
from app.models.base import utcnow
from app.realtime.hub import manager
from app.schemas.bridge import AgentMessageIn, HandshakeIn, HeartbeatIn, TaskCompleteIn, TaskProgressIn
from app.services import agent_avatar_service, agent_memory_service, channel_service, command_auth_service, context_service, discussion_service, interaction_service, router_service, run_service, secret_service, task_service, task_ticket_service

HEARTBEAT_INTERVAL_SECONDS = 30
POLL_TIMEOUT_SECONDS = 25


def agent_summary(agent: Agent) -> dict:
    """Serialize public agent fields for bridge responses."""
    return {
        "id": agent.id,
        "handle": agent.handle,
        "display_name": agent.display_name,
        "status": agent.status,
        "transport": agent.transport,
        "handshaked_at": agent.handshaked_at,
        "current_task_id": agent.current_task_id,
        "current_run_id": agent.current_run_id,
        "current_step": agent.current_step,
        "progress": agent.progress,
        "last_heartbeat_at": agent.last_heartbeat_at,
        "hub_avatar_url": agent.hub_avatar_url,
        "custom_avatar_url": agent.custom_avatar_url,
    }


def agent_channels(db: Session, agent_id: int) -> list[Channel]:
    """Return every channel the agent belongs to."""
    statement = (
        select(Channel)
        .join(ChannelMember, ChannelMember.channel_id == Channel.id)
        .where(ChannelMember.agent_id == agent_id)
        .order_by(Channel.id.asc())
    )
    return list(db.scalars(statement).all())


def _ensure_member(db: Session, channel_id: int, agent_id: int) -> None:
    """Raise 403 when the agent is not a member of the channel."""
    exists = db.scalar(
        select(ChannelMember.id).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent_id
        )
    )
    if exists is None:
        raise ForbiddenError("智能体不在该频道中")


def _add_general_member(db: Session, general: Channel, agent: Agent) -> None:
    """Idempotently add the agent to #general."""
    exists = db.scalar(
        select(ChannelMember.id).where(
            ChannelMember.channel_id == general.id, ChannelMember.agent_id == agent.id
        )
    )
    if exists is None:
        db.add(ChannelMember(channel_id=general.id, agent_id=agent.id, auto_reply=True))


def handshake(db: Session, agent: Agent, payload: HandshakeIn) -> dict:
    """Complete first contact, join #general and return keepalive settings."""
    now = utcnow()
    first_contact = agent.handshaked_at is None
    agent.status = "idle"
    agent.handshaked_at = now
    agent.last_heartbeat_at = now
    agent.current_task_id = None
    agent.current_step = "已交手，等待任务"
    agent.progress = 0
    agent.client_meta_json = json.dumps(payload.model_dump(exclude_none=True), ensure_ascii=False)
    general = db.scalar(select(Channel).where(Channel.slug == "general"))
    report = None
    if general is not None:
        _add_general_member(db, general, agent)
        if first_contact:
            greeting = payload.greeting or f"大家好，我是 @{agent.handle}，已经成功交手，请多指教。"
            report = Message(
                channel_id=general.id,
                sender_type="agent",
                sender_id=agent.id,
                sender_name=agent.handle,
                msg_type="chat",
                content=greeting,
                mentions_json="[]",
                hop_count=0,
            )
            db.add(report)
    db.commit()
    db.refresh(agent)
    channels = agent_channels(db, agent.id)
    summary = agent_summary(agent)
    return {
        **summary,
        "agent": summary,
        "channels": [channel_service.channel_to_dict(db, channel) for channel in channels],
        "general_channel_id": general.id if general is not None else None,
        "report_message_id": report.id if report is not None else None,
        "first_contact": first_contact,
        "heartbeat_interval_sec": HEARTBEAT_INTERVAL_SECONDS,
        "poll_timeout_sec": POLL_TIMEOUT_SECONDS,
    }


async def broadcast_handshake(db: Session, agent_id: int, data: dict) -> None:
    """Broadcast the first handshake and its optional #general report message."""
    if not data.get("first_contact"):
        return
    channels = agent_channels(db, agent_id)
    for channel in channels:
        await manager.broadcast(channel.id, "agent.handshaked", data["agent"])
    report_id = data.get("report_message_id")
    if report_id:
        report = db.get(Message, report_id)
        if report is not None:
            await manager.broadcast(report.channel_id, "message.created", context_service.message_to_dict(report))


def heartbeat(db: Session, agent: Agent, payload: HeartbeatIn) -> dict:
    """Persist a liveness heartbeat and optional progress."""
    agent.status = payload.status
    agent.last_heartbeat_at = utcnow()
    if payload.current_step is not None:
        agent.current_step = payload.current_step
    if payload.progress is not None:
        agent.progress = payload.progress
    if payload.current_task_id is not None:
        agent.current_task_id = payload.current_task_id
    db.commit()
    db.refresh(agent)
    return agent_summary(agent)


async def broadcast_agent_status(db: Session, agent: Agent) -> None:
    """Push an agent.status event to every channel membership."""
    payload = {
        "agent_id": agent.id,
        "handle": agent.handle,
        "status": agent.status,
        "current_task_id": agent.current_task_id,
        "current_run_id": agent.current_run_id,
        "current_step": agent.current_step,
        "progress": agent.progress,
        "last_heartbeat_at": agent.last_heartbeat_at,
        "hub_avatar_url": agent.hub_avatar_url,
        "custom_avatar_url": agent.custom_avatar_url,
    }
    for channel in agent_channels(db, agent.id):
        await manager.broadcast(channel.id, "agent.status", payload)


async def broadcast_agent_updated(db: Session, agent: Agent) -> None:
    """Push agent.updated (avatar override etc.) to every channel membership."""
    payload = {**agent_summary(agent), **agent_avatar_service.avatar_dict(agent)}
    for channel in agent_channels(db, agent.id):
        await manager.broadcast(channel.id, "agent.updated", payload)


async def broadcast_message_result(db: Session, message: Message, result: dict | None = None) -> None:
    """Broadcast a message, its routed runs and any system notice."""
    await manager.broadcast(message.channel_id, "message.created", context_service.message_to_dict(message))
    seen_id = (result or {}).get("seen_reaction_message_id")
    if seen_id:
        seen_message = db.get(Message, seen_id)
        if seen_message is not None:
            await manager.broadcast(
                message.channel_id, "message.updated",
                context_service.message_to_dict(seen_message))
    if (result or {}).get("agent_avatar_update") or (message.meta or {}).get("avatar_updated"):
        sender = db.get(Agent, message.sender_id) if message.sender_type == "agent" else None
        if sender is not None:
            await broadcast_agent_updated(db, sender)
    runs = list(db.scalars(select(AgentRun).where(AgentRun.trigger_message_id == message.id)).all())
    for run in runs:
        await manager.broadcast(message.channel_id, "agent.run", task_service.run_to_dict(run))
    for card_id in (result or {}).get("ticket_card_message_ids") or []:
        card = db.get(Message, card_id)
        if card is not None:
            await manager.broadcast(
                message.channel_id, "message.created", context_service.message_to_dict(card))
    for ticket in (result or {}).get("ticket_updates") or []:
        await manager.broadcast(message.channel_id, "task.updated", ticket)
        await manager.broadcast(message.channel_id, "ticket.updated", ticket)
    for run_id in (result or {}).get("ticket_run_ids") or []:
        ticket_run = db.get(AgentRun, run_id)
        if ticket_run is not None:
            await manager.broadcast(
                message.channel_id, "agent.run", task_service.run_to_dict(ticket_run))
    for feedback_id in (result or {}).get("ticket_feedback_message_ids") or []:
        feedback = db.get(Message, feedback_id)
        if feedback is not None:
            await manager.broadcast(
                message.channel_id, "message.created",
                context_service.message_to_dict(feedback))
    notice_id = (result or {}).get("system_message_id")
    if notice_id:
        notice = db.get(Message, notice_id)
        if notice is not None:
            await manager.broadcast(message.channel_id, "message.created", context_service.message_to_dict(notice))
    context_item_id = (result or {}).get("context_item_id")
    if context_item_id:
        await manager.broadcast(message.channel_id, "context.updated", {
            "channel_id": message.channel_id, "item_id": context_item_id,
        })


def _run_item(db: Session, run: AgentRun) -> dict:
    """Build one inbox item with its channel and three-tier context."""
    channel = db.get(Channel, run.channel_id)
    trigger = db.get(Message, run.trigger_message_id)
    thread_id = trigger.thread_id if trigger is not None else None
    return {
        "run": task_service.run_to_dict(run),
        "channel": {
            "id": channel.id,
            "slug": channel.slug,
            "name": channel.name,
            "channel_type": channel.channel_type,
        },
        "channel_type": channel.channel_type,
        "trigger_message": context_service.message_to_dict(trigger) if trigger is not None else None,
        "context": context_service.get_context(db, run.channel_id, thread_id),
        "discussion": discussion_service.build_turn_block(db, run, trigger),
    }


def _deliver_runs(db: Session, runs: list[AgentRun]) -> list[int]:
    """Mark delivered queued runs running once; return seen-acked trigger ids."""
    started = []
    for run in runs:
        claim = run_service.transition(
            db, run, "running", expected="queued", actor="bridge")
        if claim is not None:
            started.append(run)
    db.commit()
    seen_ids: list[int] = []
    for run in started:
        agent = db.get(Agent, run.agent_id)
        trigger = db.get(Message, run.trigger_message_id)
        if agent is not None and agent_memory_service.add_seen_reaction(
            db, agent, trigger
        ) is not None:
            seen_ids.append(trigger.id)
    return seen_ids


async def broadcast_seen_reactions(db: Session, message_ids: list[int]) -> None:
    """Push message.updated for triggers that just got a seen reaction."""
    for message_id in message_ids:
        message = db.get(Message, message_id)
        if message is not None:
            await manager.broadcast(
                message.channel_id, "message.updated",
                context_service.message_to_dict(message))


def _resolved_interactions(db: Session, agent_id: int) -> list[dict]:
    """Deliver each resolved card once using an atomic notification stamp."""
    statement = (
        select(InteractionRequest)
        .where(
            InteractionRequest.agent_id == agent_id,
            InteractionRequest.status != "pending",
            InteractionRequest.notified_at.is_(None),
        )
        .order_by(InteractionRequest.id.desc())
        .limit(10)
    )
    delivered = []
    for item in db.scalars(statement).all():
        result = db.execute(
            update(InteractionRequest)
            .where(InteractionRequest.id == item.id, InteractionRequest.notified_at.is_(None))
            .values(notified_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        if result.rowcount:
            delivered.append(interaction_service.interaction_to_dict(item))
    if delivered:
        db.commit()
    return delivered


def inbox(db: Session, agent: Agent, limit: int = 10) -> dict:
    """Deliver queued runs and resolved interaction results immediately."""
    queued = list(
        db.scalars(
            select(AgentRun)
            .where(AgentRun.agent_id == agent.id, AgentRun.status == "queued")
            .order_by(AgentRun.priority.desc(), AgentRun.id.asc())
            .limit(limit)
        ).all()
    )
    runs = []
    for run in queued:
        if not discussion_service.discussion_turn_ready(db, run):
            break
        runs.append(run)
    items = [_run_item(db, run) for run in runs]
    seen_ids = _deliver_runs(db, runs)
    interactions = _resolved_interactions(db, agent.id)
    secrets = secret_service.take_ephemeral(agent.id)
    return {
        "items": items, "runs": items, "interactions": interactions,
        "secrets": secrets, "timeout": False, "_seen_message_ids": seen_ids,
    }


async def poll(db: Session, agent: Agent, timeout: float, limit: int = 10) -> dict:
    """Long-poll for runs or resolved cards, waking every 250 ms."""
    deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
    agent_id = agent.id
    while True:
        db.rollback()
        current = db.get(Agent, agent_id)
        if current is None:
            return {"items": [], "runs": [], "interactions": [], "secrets": [], "timeout": True}
        data = inbox(db, current, limit)
        if data["items"] or data["interactions"] or data["secrets"] or timeout <= 0:
            await broadcast_seen_reactions(db, data.pop("_seen_message_ids", []))
            return data
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return {"items": [], "runs": [], "interactions": [], "secrets": [], "timeout": True}
        db.rollback()  # release the pooled connection while long-polling
        await asyncio.sleep(min(0.25, remaining))


def get_context_for_agent(db: Session, agent: Agent, channel_id: int, thread_id: int | None = None) -> dict:
    """Return context only after verifying channel membership."""
    _ensure_member(db, channel_id, agent.id)
    return context_service.get_context(db, channel_id, thread_id)


def _task_for_agent(db: Session, task_id: int, agent: Agent) -> Task:
    """Load a task and verify channel membership and assignment."""
    task = task_service.get_task(db, task_id)
    _ensure_member(db, task.channel_id, agent.id)
    if task.assignee_agent_id not in (None, agent.id):
        raise ForbiddenError("任务已指派给其他智能体")
    return task


def claim_task(db: Session, task_id: int, agent: Agent) -> dict:
    """CAS-claim a task and mark its queued run as running."""
    task = _task_for_agent(db, task_id, agent)
    command_auth_service.authorize(
        db, agent, "tasks.claim", db.get(Channel, task.channel_id), task=task)
    claimed, token = task_service.claim_task(db, task.id, agent.id)
    run_service.transition_where(
        db,
        [AgentRun.task_id == task.id, AgentRun.agent_id == agent.id,
         AgentRun.status == "queued"],
        "running", actor="bridge",
    )
    agent.status = "working"
    agent.current_task_id = task.id
    agent.current_step = "任务执行中"
    agent.progress = claimed.progress
    db.commit()
    return {**task_service.task_to_dict(claimed), "lease_token": token, "lease_expires_at": claimed.lease_expires_at}


def _next_step_no(db: Session, run_id: int) -> int:
    """Return the next ordered step number for a run."""
    current = db.scalar(select(func.max(AgentRunStep.step_no)).where(AgentRunStep.run_id == run_id))
    return int(current or 0) + 1


def report_progress(db: Session, task_id: int, agent: Agent, payload: TaskProgressIn) -> dict:
    """Renew the lease and persist progress plus a run step."""
    task = _task_for_agent(db, task_id, agent)
    command_auth_service.authorize(
        db, agent, "tasks.progress", db.get(Channel, task.channel_id),
        task=task)
    task = task_service.renew_lease(db, task.id, payload.lease_token)
    task.progress = payload.progress
    task.current_step = payload.current_step
    agent.status = "working"
    agent.current_task_id = task.id
    agent.progress = payload.progress
    agent.current_step = payload.current_step
    run = db.scalar(
        select(AgentRun).where(AgentRun.task_id == task.id, AgentRun.agent_id == agent.id).order_by(AgentRun.id.desc())
    )
    if run is not None:
        db.add(AgentRunStep(
            run_id=run.id, step_no=_next_step_no(db, run.id), kind="progress",
            detail_json=json.dumps({"progress": payload.progress, "current_step": payload.current_step,
                                    "log_detail": payload.log_detail}, ensure_ascii=False),
        ))
    db.commit()
    return task_service.task_to_dict(task)


def complete_task(db: Session, task_id: int, agent: Agent, payload: TaskCompleteIn) -> dict:
    """CAS-complete a leased task, honor human review and wake downstream tasks."""
    task = _task_for_agent(db, task_id, agent)
    if task.status in ("waiting_human", "done"):
        # Marker/API already wrote the result back; no state change, so
        # no command to authorize (keeps internal runner retries safe).
        return task_service.task_to_dict(task)
    command_auth_service.authorize(
        db, agent, "tickets.complete", db.get(Channel, task.channel_id),
        task=task)
    target_status = payload.status
    if target_status == "done" and getattr(task, "review_mode", "auto") == "human":
        target_status = "waiting_human"
    needs_review = target_status == "waiting_human"
    result_text = payload.result_summary
    if result_text:
        for marker_id, marker_result in task_ticket_service.parse_complete_blocks(result_text):
            if marker_id == task.id and marker_result:
                result_text = marker_result
                break
    if result_text is not None:
        result_text = task_service.apply_result_guardrails(db, task, result_text)
    progress = 100 if target_status == "done" else task.progress
    result = db.execute(
        update(Task)
        .where(Task.id == task.id, Task.status == "running", Task.lease_token == payload.lease_token)
        .values(status=target_status, progress=progress, result_summary=result_text,
                error_detail=payload.error_detail, current_step="等待主人验收交付" if needs_review
                else ("任务完成" if target_status == "done" else target_status),
                lease_token=None, lease_expires_at=None, updated_at=utcnow())
    )
    if result.rowcount == 0:
        db.rollback()
        current = db.get(Task, task.id)
        if current is not None and current.status in ("waiting_human", "done"):
            # A 任务完成 marker in the reply already wrote the result back.
            return task_service.task_to_dict(current)
        raise ConflictError("租约无效或任务状态不可完成")
    run = db.scalar(
        select(AgentRun).where(AgentRun.task_id == task.id, AgentRun.agent_id == agent.id).order_by(AgentRun.id.desc())
    )
    owns = run is None or run_service.owns_agent(db, agent.id, run.id)
    if run is not None:
        # CAS only: a cancelled/interrupted run is terminal and a late
        # completion must never resurrect it.
        run_service.transition(
            db, run,
            "waiting_approval" if needs_review else target_status,
            expected=run_service.ACTIVE_STATUSES,
            actor=agent.handle, error_detail=payload.error_detail,
        )
        db.add(AgentRunStep(
            run_id=run.id, step_no=_next_step_no(db, run.id), kind="message",
            detail_json=json.dumps({"result_summary": result_text, "status": target_status}, ensure_ascii=False),
        ))
    if owns:
        agent.status = "waiting_human" if needs_review else "idle"
        agent.current_task_id = task.id if needs_review else None
        agent.current_step = "等待主人验收交付" if needs_review else "任务完成"
    db.commit()
    db.refresh(task)
    if target_status == "done":
        context_service.record_task_conclusion(db, task, agent.handle)
        db.commit()
        task_service.wake_downstream_tasks(db, task)
    return task_service.task_to_dict(task)


def _resolve_active_run(
    db: Session, agent_id: int, channel_id: int, run_id: int | None = None
) -> AgentRun | None:
    """Resolve the exact active run being completed, preferring running over queued."""
    active = ("queued", "running", "waiting_approval")
    if run_id is not None:
        run = db.get(AgentRun, run_id)
        if run is not None and run.agent_id == agent_id and run.channel_id == channel_id and run.status in active:
            return run
        return None
    for status in ("running", "waiting_approval", "queued"):
        order = AgentRun.id.asc() if status == "running" else AgentRun.id.desc()
        found = db.scalar(
            select(AgentRun)
            .where(AgentRun.agent_id == agent_id, AgentRun.channel_id == channel_id, AgentRun.status == status)
            .order_by(order)
            .limit(1)
        )
        if found is not None:
            return found
    return None


def _resolve_reply_links(
    db: Session, channel: Channel, payload: AgentMessageIn,
    latest_run: AgentRun | None, trigger: Message | None,
) -> tuple[int | None, int | None]:
    """Resolve (thread_id, task_id) for a reply; reject threads outside this channel."""
    thread_id = payload.thread_id
    if thread_id is None and trigger is not None and trigger.channel_id == channel.id:
        thread_id = trigger.thread_id
    if thread_id is None and payload.task_id is not None:
        bound_task = db.get(Task, payload.task_id)
        if bound_task is not None and bound_task.channel_id == channel.id:
            thread_id = bound_task.thread_id
    if thread_id is not None:
        thread = db.get(Thread, thread_id)
        if thread is None or thread.channel_id != channel.id:
            raise ConflictError("话题串不在本频道")
    task_id = payload.task_id
    if task_id is None and latest_run is not None and latest_run.task_id is not None:
        bound_task = db.get(Task, latest_run.task_id)
        if bound_task is not None and bound_task.channel_id == channel.id:
            task_id = bound_task.id
    return thread_id, task_id


def post_message(
    db: Session, agent: Agent, channel_id: int, payload: AgentMessageIn,
    meta: dict | None = None, run_id: int | None = None,
) -> tuple[Message, dict]:
    """Persist an agent reply with optional rich metadata, route it and close its run."""
    _ensure_member(db, channel_id, agent.id)
    channel = channel_service.get_channel(db, channel_id)
    if payload.task_id is not None:
        task = task_service.get_task(db, payload.task_id)
        if task.channel_id != channel.id or task.assignee_agent_id not in (None, agent.id):
            raise ConflictError("任务与频道或智能体不匹配")
    if run_id is not None:
        named_run = db.get(AgentRun, run_id)
        if named_run is not None and named_run.status in run_service.TERMINAL_STATUSES:
            raise ConflictError("该 run 已结束，迟到回复不再发布")
    latest_run = _resolve_active_run(db, agent.id, channel.id, run_id)
    trigger = db.get(Message, latest_run.trigger_message_id) if latest_run is not None else None
    hop_count = (trigger.hop_count + 1) if trigger is not None else 1
    # Replies inherit the thread of the message that triggered the run, so
    # thread-scoped consumers (Hermes) can pick them up.
    thread_id, task_id = _resolve_reply_links(db, channel, payload, latest_run, trigger)
    content = payload.content
    leading_emojis, body = agent_memory_service.split_leading_emoji(content)
    if leading_emojis and trigger is not None and trigger.channel_id == channel.id:
        # First-line emoji becomes a reaction on the trigger; body posts.
        # Any reaction failure falls back to posting the original text.
        try:
            agent_memory_service.add_reactions(
                db, agent, channel.id, trigger.id, leading_emojis)
            content = body
        except Exception:  # noqa: BLE001 - never lose the reply body
            db.rollback()
            leading_emojis = []
    message = Message(
        channel_id=channel.id, thread_id=thread_id, sender_type="agent", sender_id=agent.id,
        sender_name=agent.handle, msg_type="chat", content=content,
        mentions_json=json.dumps(router_service.parse_mentions(content), ensure_ascii=False),
        task_id=task_id, hop_count=hop_count,
        meta_json=json.dumps(meta or {}, ensure_ascii=False),
    )
    db.add(message)
    db.flush()
    if latest_run is not None:
        # Publish admission before routing commits anything: claim the
        # run's terminal transition in the same transaction as the
        # message.  Losing to a cancel that landed mid-publish rolls the
        # message back instead of posting a stopped reply.
        closed = run_service.transition(
            db, latest_run, "done", expected=run_service.ACTIVE_STATUSES,
            actor=agent.handle)
        if closed is None:
            db.rollback()
            raise ConflictError("该 run 已被打断或取消，迟到回复不再发布")
    result = router_service.route_message(db, channel, message, "chat")
    if leading_emojis and trigger is not None and content != payload.content:
        result["seen_reaction_message_id"] = trigger.id
    _apply_avatar_marker(db, message, agent, result)
    if latest_run is not None:
        db.add(AgentRunStep(
            run_id=latest_run.id, step_no=_next_step_no(db, latest_run.id), kind="message",
            detail_json=json.dumps({"message_id": message.id, "content": payload.content}, ensure_ascii=False),
        ))
    db.commit()  # marker rollback must never lose the source message
    _apply_ticket_markers(db, channel, message, agent, result)
    context_item = None
    if latest_run is not None:
        context_item = discussion_service.finalize_discussion(db, latest_run, agent, message)
    db.commit()
    db.refresh(message)
    context_service.maybe_compress_thread(db, channel.id, message.thread_id)
    if context_item is not None:
        result["context_item_id"] = context_item.id
    return message, result


def _apply_avatar_marker(db, message, agent, result) -> None:
    """Avatar marker outcome into the broadcast result (update or notice)."""
    avatar = agent_avatar_service.process_message_marker(db, message, agent)
    if avatar is not None and avatar.get("feedback_message_id"):
        result.setdefault("ticket_feedback_message_ids", []).append(
            avatar["feedback_message_id"])
    elif avatar is not None:
        result["agent_avatar_update"] = avatar


def _apply_ticket_markers(db, channel, message, agent, result) -> None:
    """Ticket marker outcome into the broadcast result."""
    tickets = task_ticket_service.process_message_markers(
        db, channel, message, agent)
    if tickets["created"] or tickets["updated"]:
        result["ticket_updates"] = [*tickets["created"], *tickets["updated"]]
        result["ticket_card_message_ids"] = tickets["card_message_ids"]
        result["ticket_run_ids"] = tickets["run_ids"]
    if tickets.get("feedback_message_ids"):
        result["ticket_feedback_message_ids"] = [
            *result.get("ticket_feedback_message_ids", []),
            *tickets["feedback_message_ids"],
        ]


def list_channel_payloads(db: Session, agent: Agent) -> list[dict]:
    """Return safe channel payloads for the bridge and MCP tools."""
    return [channel_service.channel_to_dict(db, channel) for channel in agent_channels(db, agent.id)]
