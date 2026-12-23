"""Interaction card persistence, ownership checks and human decisions."""

import asyncio
import hmac
import json
import logging
import secrets
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.models import Agent, AgentRun, ChannelMember, InteractionRequest, Message, Task, Thread, User
from app.models.base import utcnow
from app.schemas.interaction import InteractionCreate, InteractionRespond
from app.services import channel_service, run_service, task_service

logger = logging.getLogger("muse.interactions")


def interaction_to_dict(interaction: InteractionRequest) -> dict:
    """Serialize a card without exposing ORM state."""
    return {
        "id": interaction.id,
        "channel_id": interaction.channel_id,
        "message_id": interaction.message_id,
        "task_id": interaction.task_id,
        "run_id": interaction.run_id,
        "thread_id": interaction.thread_id,
        "agent_id": interaction.agent_id,
        "kind": interaction.kind,
        "external_approval_id": interaction.external_approval_id,
        "choices": _decode_choices(interaction.choices_json),
        "title": interaction.title,
        "description": interaction.description,
        "action_url": interaction.action_url,
        "status": interaction.status,
        "decision_choice": interaction.decision_choice,
        "decision_note": interaction.decision_note,
        "expires_at": interaction.expires_at,
        "resolved_by": interaction.resolved_by,
        "resolved_at": interaction.resolved_at,
        "created_at": interaction.created_at,
    }


def _decode_choices(raw: str | None) -> list[dict]:
    """Normalize native Sentinel options while keeping old rows compatible."""
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    choices = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        choice_id = item.get("choice_id") or item.get("id") or item.get("kind")
        if not choice_id:
            continue
        choices.append({
            "choice_id": str(choice_id),
            "label": str(item.get("label") or choice_id),
            "kind": item.get("kind") or str(choice_id),
            "scope": item.get("scope") if isinstance(item.get("scope"), (str, dict)) else None,
        })
    return choices


def _ensure_member(db: Session, channel_id: int, agent_id: int) -> None:
    """Reject agents that are not members of the target channel."""
    exists = db.scalar(
        select(ChannelMember.id).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent_id
        )
    )
    if exists is None:
        raise ForbiddenError("智能体不在该频道中")


def _validate_task(db: Session, payload: InteractionCreate, agent: Agent) -> Task | None:
    """Validate that an optional task belongs to the same channel and agent."""
    if payload.task_id is None:
        return None
    task = task_service.get_task(db, payload.task_id)
    if task.channel_id != payload.channel_id:
        raise ConflictError("任务不属于目标频道")
    if task.assignee_agent_id not in (None, agent.id):
        raise ForbiddenError("任务已指派给其他智能体")
    if task.status not in task_service.ACTIVE_TASK_STATUSES:
        raise ConflictError("任务已结束，不能发起人工介入")
    return task


def _card_message(
    db: Session, agent: Agent, payload: InteractionCreate,
    task_id: int | None = None, thread_id: int | None = None,
) -> Message:
    """Create the visible approval card message in the channel stream."""
    icon = "⏳ 等待批准" if payload.kind == "approval" else "📣 需要去 Muse App 手动确认"
    lines = [f"{icon}：{payload.title}", payload.description]
    if payload.action_url:
        lines.append(f"操作链接：{payload.action_url}")
    message = Message(
        channel_id=payload.channel_id,
        thread_id=thread_id,
        sender_type="agent",
        sender_id=agent.id,
        sender_name=agent.handle,
        msg_type="approval",
        content="\n".join(lines),
        mentions_json="[]",
        task_id=task_id,
        hop_count=1,
    )
    db.add(message)
    db.flush()
    return message


def _derive_interaction_context(
    db: Session, agent: Agent, payload: InteractionCreate, task: Task | None
) -> tuple[int | None, int | None, int | None]:
    """Resolve (run_id, task_id, thread_id) with strict channel/agent ownership."""
    run = None
    if payload.run_id is not None:
        run = db.get(AgentRun, payload.run_id)
        if run is None or run.agent_id != agent.id or run.channel_id != payload.channel_id:
            raise ConflictError("run 不属于目标频道或智能体")
    elif task is not None:
        run = db.scalar(select(AgentRun).where(
            AgentRun.task_id == task.id, AgentRun.agent_id == agent.id,
            AgentRun.status.in_(run_service.ACTIVE_STATUSES),
        ).order_by(AgentRun.id.desc()).limit(1)) or db.scalar(select(AgentRun).where(
            AgentRun.task_id == task.id, AgentRun.agent_id == agent.id,
        ).order_by(AgentRun.id.desc()).limit(1))
    elif agent.current_run_id is not None:
        candidate = db.get(AgentRun, agent.current_run_id)
        if (
            candidate is not None and candidate.agent_id == agent.id
            and candidate.channel_id == payload.channel_id
        ):
            run = candidate

    task_id = task.id if task is not None else (run.task_id if run is not None else None)
    if task_id is not None and task is None:
        bound_task = db.get(Task, task_id)
        if bound_task is None or bound_task.channel_id != payload.channel_id:
            task_id = None

    thread_id = payload.thread_id
    trigger = db.get(Message, run.trigger_message_id) if run is not None else None
    if thread_id is None and task is not None and task.thread_id is not None:
        thread_id = task.thread_id
    if thread_id is None and trigger is not None and trigger.channel_id == payload.channel_id:
        thread_id = trigger.thread_id
    if thread_id is not None:
        thread = db.get(Thread, thread_id)
        if thread is None or thread.channel_id != payload.channel_id:
            raise ConflictError("话题串不在本频道")
    return (run.id if run is not None else None), task_id, thread_id


def _pause_task(db: Session, task: Task, interaction: InteractionRequest) -> None:
    """CAS the associated task and its active run into a human-wait state."""
    task_service.cas_task_transition(
        db,
        task.id,
        task_service.ACTIVE_TASK_STATUSES,
        "waiting_human",
        current_step=f"等待人工处理：{interaction.title}",
        lease_expires_at=None,
    )
    if interaction.run_id is not None:
        run_service.transition_where(
            db,
            [AgentRun.id == interaction.run_id,
             AgentRun.agent_id == interaction.agent_id,
             AgentRun.status.in_(run_service.ACTIVE_STATUSES)],
            "waiting_approval", actor="interaction",
        )
    else:
        run_service.transition_where(
            db,
            [AgentRun.task_id == task.id,
             AgentRun.agent_id == interaction.agent_id,
             AgentRun.status.in_(("queued", "running"))],
            "waiting_approval", actor="interaction",
        )
    db.commit()


def create_interaction(
    db: Session, agent: Agent, payload: InteractionCreate
) -> tuple[InteractionRequest, Message]:
    """Create a card and pause the agent (and task when supplied)."""
    channel_service.get_channel(db, payload.channel_id)
    _ensure_member(db, payload.channel_id, agent.id)
    task = _validate_task(db, payload, agent)
    run_id, task_id, thread_id = _derive_interaction_context(db, agent, payload, task)
    message = _card_message(db, agent, payload, task_id=task_id, thread_id=thread_id)
    interaction = InteractionRequest(
        channel_id=payload.channel_id,
        message_id=message.id,
        task_id=task_id,
        run_id=run_id,
        thread_id=thread_id,
        agent_id=agent.id,
        kind=payload.kind,
        title=payload.title,
        description=payload.description,
        action_url=payload.action_url,
        expires_at=utcnow() + timedelta(seconds=payload.ttl_seconds),
    )
    db.add(interaction)
    agent.status = "waiting_human"
    agent.current_step = f"等待人工处理：{payload.title}"
    if task is not None:
        agent.current_task_id = task.id
    db.flush()
    if task is not None:
        _pause_task(db, task, interaction)
    else:
        db.commit()
    db.refresh(interaction)
    db.refresh(message)
    return interaction, message


def list_interactions(
    db: Session,
    page: int,
    page_size: int,
    status: str | None = None,
    channel_id: int | None = None,
    task_id: int | None = None,
    run_id: int | None = None,
    thread_id: int | None = None,
) -> tuple[list[InteractionRequest], int]:
    """Return one page of interaction cards with admin filters."""
    conditions = []
    if status:
        conditions.append(InteractionRequest.status == status)
    if channel_id is not None:
        conditions.append(InteractionRequest.channel_id == channel_id)
    if task_id is not None:
        conditions.append(InteractionRequest.task_id == task_id)
    if run_id is not None:
        conditions.append(InteractionRequest.run_id == run_id)
    if thread_id is not None:
        conditions.append(InteractionRequest.thread_id == thread_id)
    statement = select(InteractionRequest)
    count_statement = select(func.count()).select_from(InteractionRequest)
    if conditions:
        statement = statement.where(*conditions)
        count_statement = count_statement.where(*conditions)
    statement = statement.order_by(InteractionRequest.id.desc()).offset((page - 1) * page_size).limit(page_size)
    return list(db.scalars(statement).all()), int(db.scalar(count_statement) or 0)


def get_for_agent(db: Session, interaction_id: int, agent: Agent) -> InteractionRequest:
    """Fetch a card only when the requesting agent is its initiator."""
    interaction = db.get(InteractionRequest, interaction_id)
    if interaction is None:
        raise NotFoundError(f"交互卡片 {interaction_id} 不存在")
    if interaction.agent_id != agent.id:
        raise ForbiddenError("只能查看自己发起的交互卡片")
    return interaction


def _expire_if_needed(db: Session, interaction: InteractionRequest) -> None:
    """Expire a stale pending card (settling task/run/agent) before it is answered."""
    now = utcnow()
    expires_at = interaction.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=now.tzinfo)
    if now.tzinfo is None:
        now = now.replace(tzinfo=expires_at.tzinfo)
    if interaction.status != "pending" or expires_at >= now:
        return
    _expire_interaction(db, interaction)
    raise ConflictError("交互卡片已过期")


def _verify_pin(pin: str | None) -> None:
    """Require the optional APPROVAL_PIN before a native Meta decision."""
    expected = settings.approval_pin
    if expected and not hmac.compare_digest(pin or "", expected):
        raise ForbiddenError("审批 PIN 错误")


def _native_choice(payload: InteractionRespond) -> str:
    """Resolve a native choice from an explicit option or approve/reject fallback."""
    choice = payload.choice_id
    if not choice and payload.action == "approve":
        choice = "allow_once"
    if not choice and payload.action == "reject":
        choice = "deny"
    if not choice:
        raise ConflictError("原生审批必须提供 choice_id")
    return choice


def _native_scope(interaction: InteractionRequest, choice: str) -> str | None:
    """Return the scope attached to the selected native option, if any."""
    for item in _decode_choices(interaction.choices_json):
        if item["choice_id"] == choice:
            scope = item.get("scope")
            return scope if isinstance(scope, str) and scope else None
    return None


def _apply_native_decision(
    db: Session, interaction: InteractionRequest, payload: InteractionRespond
) -> str:
    """Send the real decision to Meta Sentinel and return the local status."""
    from app.services import muse_direct_client

    _verify_pin(payload.pin)
    choice = _native_choice(payload)
    choices = _decode_choices(interaction.choices_json)
    if choices and choice not in {item["choice_id"] for item in choices}:
        raise ConflictError("原生审批选项不存在")
    agent = db.get(Agent, interaction.agent_id)
    if agent is None or not interaction.external_approval_id:
        raise ConflictError("原生审批记录不完整")
    scope = _native_scope(interaction, choice)
    kwargs = {"always_scope": scope} if scope else {}
    try:
        muse_direct_client.decide_approval(
            agent, interaction.external_approval_id, choice, **kwargs
        )
    except muse_direct_client.MuseAuthError as exc:
        agent.status = "auth_expired"
        db.commit()
        raise ConflictError("Muse 登录已失效，审批未能回传") from exc
    except Exception as exc:
        raise ConflictError("回传 Meta Muse 审批失败") from exc
    interaction.decision_choice = choice
    return "rejected" if choice in ("deny", "reject") else "approved"


def _check_action(
    db: Session, interaction: InteractionRequest, payload: InteractionRespond
) -> str:
    """Map an admin action to the resulting card status."""
    if interaction.kind == "muse_native_approval":
        return _apply_native_decision(db, interaction, payload)
    if interaction.kind == "approval" and payload.action in ("approve", "reject"):
        return "approved" if payload.action == "approve" else "rejected"
    if interaction.kind == "external_action" and payload.action in ("continue", "reject"):
        return "continued" if payload.action == "continue" else "rejected"
    raise ConflictError("操作与卡片类型不匹配")


def _restore_task(db: Session, task: Task, action: str, strict: bool = True) -> None:
    """Resume with the original lease, or clear it only on rejection."""
    target = "failed" if action == "reject" else "running"
    values = {"updated_at": utcnow(), "lease_expires_at": None}
    if target == "failed":
        values["error_detail"] = "approval_rejected"
        values["lease_token"] = None
    else:
        values["lease_token"] = task.lease_token or secrets.token_urlsafe(24)
        values["lease_expires_at"] = utcnow() + timedelta(seconds=task_service.LEASE_SECONDS)
    result = db.execute(
        update(Task)
        .where(Task.id == task.id, Task.status.in_(("waiting_human", "running")))
        .values(status=target, **values)
    )
    if result.rowcount == 0:
        if strict:
            raise ConflictError("关联任务状态已变化，无法恢复")
        # Native approvals already forwarded the decision to Meta; a stale
        # local task must not turn that into a 409, only an audit trail.
        task_service.record_event(db, task.id, "approval_context_stale", "system", {
            "action": action, "requested_status": target,
        })


def _restore_run(db: Session, interaction: InteractionRequest, action: str) -> None:
    """Move the waiting run back to running or fail it."""
    if interaction.task_id is None and interaction.run_id is None:
        return
    target = "failed" if action == "reject" else "running"
    if interaction.run_id is not None:
        conditions = [
            AgentRun.id == interaction.run_id,
            AgentRun.agent_id == interaction.agent_id,
            AgentRun.status == "waiting_approval",
        ]
    else:
        conditions = [
            AgentRun.task_id == interaction.task_id,
            AgentRun.agent_id == interaction.agent_id,
            AgentRun.status == "waiting_approval",
        ]
    run_service.transition_where(
        db, conditions, target, actor="interaction",
        error_detail="approval_rejected" if target == "failed" else None,
    )


def _apply_agent_state(db: Session, interaction: InteractionRequest, status: str) -> None:
    """Move the owning agent, task and run to their post-decision state."""
    rejected = status == "rejected"
    agent = db.get(Agent, interaction.agent_id)
    if agent is not None and (
        interaction.task_id is None or agent.current_task_id in (None, interaction.task_id)
    ):
        agent.status = "working" if interaction.task_id and not rejected else "idle"
        agent.current_step = "已驳回" if rejected else "人工处理完成"
        if rejected or interaction.task_id is None:
            agent.current_task_id = None
            agent.progress = 0 if rejected else 100
    if interaction.task_id:
        task = db.get(Task, interaction.task_id)
        if task is not None:
            _restore_task(
                db, task, "reject" if rejected else "approve",
                strict=(interaction.kind != "muse_native_approval"),
            )
    _restore_run(db, interaction, "reject" if rejected else "approve")


def apply_local_resolution(
    db: Session,
    interaction: InteractionRequest,
    status: str,
    note: str | None,
    resolved_by: str | None,
) -> InteractionRequest:
    """Apply card, agent, task and run state locally without contacting Muse."""
    interaction.status = status
    interaction.decision_note = note
    interaction.resolved_by = resolved_by
    interaction.resolved_at = utcnow()
    _apply_agent_state(db, interaction, status)
    if interaction.task_id:
        task_service.record_event(db, interaction.task_id, "approval_resolved", resolved_by or "system", {
            "interaction_id": interaction.id, "status": status,
            "decision_choice": interaction.decision_choice,
            "run_id": interaction.run_id, "thread_id": interaction.thread_id,
        })
    db.commit()
    db.refresh(interaction)
    return interaction


def find_native_approval(
    db: Session, agent_id: int, external_approval_id: str
) -> InteractionRequest | None:
    """Return the local card for one native approval, whatever its status."""
    return (
        db.execute(
            select(InteractionRequest).where(
                InteractionRequest.agent_id == agent_id,
                InteractionRequest.kind == "muse_native_approval",
                InteractionRequest.external_approval_id == external_approval_id,
            )
        )
        .scalars()
        .first()
    )


def complete_native_approval(
    db: Session, agent_id: int, external_approval_id: str, resolved_by: str
) -> InteractionRequest | None:
    """Mark the pending native card approved after Muse already accepted the decision."""
    interaction = find_native_approval(db, agent_id, external_approval_id)
    if interaction is not None and interaction.status != "pending":
        return None
    if interaction is None:
        return None
    interaction.decision_choice = "allow"
    return apply_local_resolution(db, interaction, "approved", interaction.decision_note, resolved_by)


def respond_interaction(
    db: Session, interaction_id: int, payload: InteractionRespond, user: User
) -> InteractionRequest:
    """Apply an admin decision, restore agent/task state and wake the poll loop."""
    interaction = db.get(InteractionRequest, interaction_id)
    if interaction is None:
        raise NotFoundError(f"交互卡片 {interaction_id} 不存在")
    _expire_if_needed(db, interaction)
    if interaction.status != "pending":
        raise ConflictError("交互卡片已被处理")
    new_status = _check_action(db, interaction, payload)
    return apply_local_resolution(db, interaction, new_status, payload.note, user.username)


def _fail_bound_runs(db: Session, interaction: InteractionRequest, *, include_running: bool) -> None:
    """Fail runs that belong to an expired approval (CAS, never raises)."""
    statuses = ("running", "queued", "waiting_approval") if include_running else ("waiting_approval",)
    run_ids: list[int] = []
    if interaction.run_id is not None:
        run_ids.append(interaction.run_id)
    if interaction.task_id is not None:
        run_ids.extend(db.scalars(select(AgentRun.id).where(
            AgentRun.task_id == interaction.task_id,
            AgentRun.agent_id == interaction.agent_id,
            AgentRun.status.in_(statuses),
        )).all())
    for run_id in dict.fromkeys(run_ids):
        run_service.transition(
            db, run_id, "failed", expected=statuses,
            reason="approval_expired", actor="interaction", error_detail="approval_expired",
        )


def _settle_task_on_timeout(db: Session, interaction: InteractionRequest) -> None:
    """Map an expired approval to Task failed/approval_expired (real enum, no blocked)."""
    if interaction.task_id is None:
        return
    task = db.get(Task, interaction.task_id)
    if task is None or task.status not in task_service.ACTIVE_TASK_STATUSES:
        return
    result = db.execute(
        update(Task)
        .where(Task.id == task.id, Task.status.in_(task_service.ACTIVE_TASK_STATUSES))
        .values(
            status="failed", error_detail="approval_expired", current_step="审批超时",
            lease_token=None, lease_expires_at=None, updated_at=utcnow(),
        )
    )
    if result.rowcount:
        task_service.record_event(db, task.id, "status_changed", "system", {
            "from": list(task_service.ACTIVE_TASK_STATUSES), "to": "failed",
            "reason": "approval_expired", "interaction_id": interaction.id,
            "run_id": interaction.run_id, "thread_id": interaction.thread_id,
        })


def _release_agent_after_expiry(db: Session, interaction: InteractionRequest) -> None:
    """Release only the agent that still owns this card's task/run context."""
    agent = db.get(Agent, interaction.agent_id)
    if agent is None:
        return
    still_active = db.scalar(select(AgentRun.id).where(
        AgentRun.agent_id == agent.id, AgentRun.status.in_(run_service.ACTIVE_STATUSES)
    ).limit(1))
    still_pending = db.scalar(select(InteractionRequest.id).where(
        InteractionRequest.agent_id == agent.id, InteractionRequest.status == "pending"
    ).limit(1))
    owns_context = (
        (interaction.task_id is not None and agent.current_task_id == interaction.task_id)
        or (interaction.task_id is None and agent.current_run_id in (None, interaction.run_id))
    )
    if still_active is None and still_pending is None and owns_context:
        if agent.status in ("waiting_human", "working", "thinking"):
            agent.status = "idle"
        if interaction.task_id is not None and agent.current_task_id == interaction.task_id:
            agent.current_task_id = None
        agent.current_step = "审批超时"
        agent.progress = 0


def _expire_interaction(
    db: Session, interaction: InteractionRequest, *,
    resolved_by: str = "system", note: str = "approval_expired",
) -> bool:
    """CAS-expire one pending card and settle task/run/agent atomically."""
    result = db.execute(
        update(InteractionRequest)
        .where(InteractionRequest.id == interaction.id, InteractionRequest.status == "pending")
        .values(status="expired", resolved_at=utcnow(),
                resolved_by=resolved_by, decision_note=note)
    )
    if not result.rowcount:
        db.rollback()
        return False
    _settle_task_on_timeout(db, interaction)
    _fail_bound_runs(db, interaction, include_running=interaction.task_id is not None)
    _release_agent_after_expiry(db, interaction)
    db.commit()
    return True


def expire_stale_cards(db: Session, now=None) -> list[InteractionRequest]:
    """Expire pending cards past TTL and settle their task/run/agent."""
    now = now or utcnow()
    cards = list(db.scalars(
        select(InteractionRequest).where(
            InteractionRequest.status == "pending",
            InteractionRequest.expires_at < now,
        ).order_by(InteractionRequest.id.asc())
    ).all())
    expired: list[InteractionRequest] = []
    for card in cards:
        if _expire_interaction(db, card):
            db.refresh(card)
            expired.append(card)
    return expired


def expire_stale(db: Session) -> int:
    """Backward-compatible count API for existing callers/tests."""
    return len(expire_stale_cards(db))


def _expire_stale_ids_in_thread() -> list[int]:
    with SessionLocal() as db:
        return [card.id for card in expire_stale_cards(db)]


async def expire_interactions_once() -> int:
    """Expire TTL-elapsed cards in a worker thread and broadcast terminal events."""
    from app.realtime.hub import manager
    from app.services import bridge_service

    ids = await asyncio.to_thread(_expire_stale_ids_in_thread)
    for interaction_id in ids:
        with SessionLocal() as db:
            interaction = db.get(InteractionRequest, interaction_id)
            if interaction is None:
                continue
            task = db.get(Task, interaction.task_id) if interaction.task_id else None
            agent = db.get(Agent, interaction.agent_id)
            await manager.broadcast(interaction.channel_id, "interaction.resolved", {
                "interaction_id": interaction.id, "status": interaction.status,
                "action": "expire", "agent_id": interaction.agent_id,
                "task_id": interaction.task_id, "run_id": interaction.run_id,
                "thread_id": interaction.thread_id,
                "decision_note": interaction.decision_note, "reason": "approval_expired",
            })
            if task is not None:
                await manager.broadcast(interaction.channel_id, "task.updated",
                                        task_service.task_to_dict(task))
            if agent is not None:
                await bridge_service.broadcast_agent_status(db, agent)
    return len(ids)


async def expire_interactions_loop(interval_seconds: float = 15.0) -> None:
    """Background expiry sweep; runs unconditionally like the lease reaper."""
    while True:
        try:
            await expire_interactions_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("interaction expiry sweep failed")
        await asyncio.sleep(interval_seconds)
