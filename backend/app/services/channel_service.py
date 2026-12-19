"""Channel, membership, DM and message persistence helpers."""

import json

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError
from app.core.logging_config import audit
from app.models import Agent, AgentRun, Channel, ChannelMember, ContextItem, Message, Task, TaskEvent, Thread
from app.models.base import utcnow
from app.schemas.channel import ChannelCreate, ChannelUpdate
from app.services import agent_service, run_service, supervisor_service


def get_channel(db: Session, channel_id: int) -> Channel:
    """Fetch a channel or raise a 404 business error."""
    channel = db.get(Channel, channel_id)
    if channel is None:
        raise NotFoundError(f"频道 {channel_id} 不存在")
    return channel


def _serialize_channel(channel: Channel, members: list[dict]) -> dict:
    """Serialize one channel row with preloaded member payloads."""
    return {
        "id": channel.id,
        "slug": channel.slug,
        "name": channel.name,
        "topic": channel.topic,
        "channel_type": channel.channel_type,
        "dm_agent_id": channel.dm_agent_id,
        "default_agent_id": channel.default_agent_id,
        "is_muted": channel.is_muted,
        "max_hops": channel.max_hops,
        "created_at": channel.created_at,
        "members": members,
    }


def channels_to_dicts(db: Session, channels: list[Channel]) -> list[dict]:
    """Batch-serialize channels and members in one joined query (avoids N+1)."""
    if not channels:
        return []
    channel_ids = [channel.id for channel in channels]
    rows = db.execute(
        select(ChannelMember, Agent)
        .join(Agent, Agent.id == ChannelMember.agent_id)
        .where(ChannelMember.channel_id.in_(channel_ids))
        .order_by(ChannelMember.channel_id.asc(), ChannelMember.id.asc())
    ).all()
    grouped: dict[int, list[dict]] = {}
    for member, agent in rows:
        grouped.setdefault(member.channel_id, []).append({
            "id": member.id,
            "agent_id": agent.id,
            "handle": agent.handle,
            "display_name": agent.display_name,
            "auto_reply": member.auto_reply,
            "channel_role": member.channel_role,
            "hub_avatar_url": agent.hub_avatar_url,
            "custom_avatar_url": agent.custom_avatar_url,
            "joined_at": member.joined_at,
        })
    return [_serialize_channel(channel, grouped.get(channel.id, [])) for channel in channels]


def channel_to_dict(db: Session, channel: Channel) -> dict:
    """Serialize a channel plus its agent members without exposing ORM objects."""
    return channels_to_dicts(db, [channel])[0]


def list_channels(
    db: Session, page: int, page_size: int, channel_type: str | None = None
) -> tuple[list[Channel], int]:
    """Return one page of channels plus the filtered total."""
    statement = select(Channel)
    count_statement = select(func.count()).select_from(Channel)
    if channel_type:
        statement = statement.where(Channel.channel_type == channel_type)
        count_statement = count_statement.where(Channel.channel_type == channel_type)
    statement = statement.order_by(Channel.id.desc()).offset((page - 1) * page_size).limit(page_size)
    return list(db.scalars(statement).all()), int(db.scalar(count_statement) or 0)


def create_channel(db: Session, payload: ChannelCreate) -> Channel:
    """Create a group channel with a unique slug."""
    if db.scalar(select(Channel.id).where(Channel.slug == payload.slug)) is not None:
        raise ConflictError(f"频道 slug {payload.slug} 已被占用")
    channel = Channel(**payload.model_dump(), channel_type="group")
    db.add(channel)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(f"频道 slug {payload.slug} 已被占用") from exc
    db.refresh(channel)
    return channel


def update_channel(db: Session, channel_id: int, payload: ChannelUpdate) -> tuple[Channel, list[int]]:
    """Patch channel metadata and cancel queued runs when muting."""
    channel = get_channel(db, channel_id)
    data = payload.model_dump(exclude_unset=True)
    cancelled: list[int] = []
    if data.get("is_muted") is True and not channel.is_muted:
        cancelled = cancel_queued_runs(db, channel.id, "channel_muted", commit=False)
    if "default_agent_id" in data and data["default_agent_id"] is not None:
        agent_service.get_agent(db, data["default_agent_id"])
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel.id,
            ChannelMember.agent_id == data["default_agent_id"],
        ))
        if member is None:
            raise ConflictError("默认主管必须是本频道成员")
        if member.channel_role == "observer":
            raise ConflictError("观察者不能当频道主管，请先改其频道角色")
    for field, value in data.items():
        if field == "default_agent_id":
            continue  # synced below, both designations together
        if value is not None:
            setattr(channel, field, value)
    if "default_agent_id" in data:
        if data["default_agent_id"] is None:
            # Clearing the default leaves a supervisor-role holder as
            # supervisor via the role tier; it does not demote them.
            channel.default_agent_id = None
        else:
            # One supervisor per channel: setting the default also sets
            # the supervisor role, demoting the previous holder, so the
            # two designations can never point at different people.
            supervisor_service.designate_supervisor(
                db, channel, data["default_agent_id"])
    db.commit()
    db.refresh(channel)
    return channel, cancelled


def get_or_create_dm(db: Session, agent_id: int) -> Channel:
    """Return the 1v1 DM for an agent, creating it and its membership lazily."""
    agent = agent_service.get_agent(db, agent_id)
    existing = db.scalar(
        select(Channel).where(Channel.channel_type == "dm", Channel.dm_agent_id == agent_id)
    )
    if existing is not None:
        return existing
    channel = Channel(
        slug=f"dm-{agent.id}",
        name=f"@{agent.handle}",
        topic="1v1 私聊",
        channel_type="dm",
        dm_agent_id=agent.id,
    )
    db.add(channel)
    try:
        db.flush()
        db.add(ChannelMember(channel_id=channel.id, agent_id=agent.id, auto_reply=True))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        existing = db.scalar(
            select(Channel).where(Channel.channel_type == "dm", Channel.dm_agent_id == agent_id)
        )
        if existing is None:
            raise ConflictError("私聊频道创建冲突") from exc
        return existing
    db.refresh(channel)
    return channel


def add_member(db: Session, channel_id: int, agent_id: int, auto_reply: bool = True, channel_role: str = "member") -> ChannelMember:
    """Add an active agent to a channel; DM membership is fixed to its target."""
    channel = get_channel(db, channel_id)
    agent = agent_service.get_agent(db, agent_id)
    if channel.channel_type == "dm" and channel.dm_agent_id != agent.id:
        raise ConflictError("私聊频道只能包含目标智能体")
    if db.scalar(
        select(ChannelMember.id).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent_id
        )
    ) is not None:
        raise ConflictError(f"智能体 @{agent.handle} 已在频道中")
    member = ChannelMember(
        channel_id=channel_id, agent_id=agent_id, auto_reply=auto_reply,
        # Insert as member first; designate_supervisor promotes below so
        # the one-supervisor index never sees two holders mid-write.
        channel_role="member" if channel_role == "supervisor" else channel_role,
    )
    db.add(member)
    db.flush()
    if channel_role == "supervisor" or (
        channel.default_agent_id == agent_id and channel_role == "member"
    ):
        supervisor_service.designate_supervisor(db, channel, agent_id)
    audit("channel.member_added", actor="admin", channel_id=channel_id,
          agent_id=agent_id, channel_role=member.channel_role)
    db.commit()
    db.refresh(member)
    return member


def remove_member(db: Session, channel_id: int, agent_id: int) -> None:
    """Remove an agent membership, returning 404 when it does not exist."""
    get_channel(db, channel_id)
    member = db.scalar(
        select(ChannelMember).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent_id
        )
    )
    if member is None:
        raise NotFoundError(f"智能体 {agent_id} 不在频道 {channel_id} 中")
    channel = get_channel(db, channel_id)
    if channel.default_agent_id == agent_id:
        channel.default_agent_id = None
    audit("channel.member_removed", actor="admin", channel_id=channel_id,
          agent_id=agent_id, channel_role=member.channel_role)
    db.delete(member)
    db.commit()


def cancel_queued_runs(
    db: Session,
    channel_id: int,
    reason: str,
    commit: bool = True,
    trigger_types: tuple[str, ...] | None = None,
    agent_id: int | None = None,
) -> list[int]:
    """Cancel queued runs with status and optional trigger-type guards."""
    conditions = [AgentRun.channel_id == channel_id, AgentRun.status == "queued"]
    if trigger_types:
        conditions.append(AgentRun.trigger_type.in_(trigger_types))
    if agent_id is not None:
        conditions.append(AgentRun.agent_id == agent_id)
    run_ids = list(db.scalars(select(AgentRun.id).where(*conditions)).all())
    moved = run_service.transition_many(
        db, run_ids, "cancelled", expected="queued", reason=reason,
        actor="channel_service")
    if commit:
        db.commit()
    return moved


def _queued_run(db: Session, channel_id: int, run_id: int) -> AgentRun:
    """Load one run scoped to its channel; queue ops never cross channels."""
    get_channel(db, channel_id)
    run = db.get(AgentRun, run_id)
    if run is None or run.channel_id != channel_id:
        raise NotFoundError(f"排队 run {run_id} 不在本频道")
    return run


def queue_position(db: Session, run: AgentRun) -> int:
    """1-based position among queued runs for this agent in this channel."""
    if run.status != "queued":
        return 0
    ahead = db.scalar(select(func.count()).select_from(AgentRun).where(
        AgentRun.channel_id == run.channel_id,
        AgentRun.agent_id == run.agent_id,
        AgentRun.status == "queued",
        (AgentRun.priority > run.priority)
        | ((AgentRun.priority == run.priority) & (AgentRun.id < run.id)),
    ))
    return int(ahead or 0) + 1


def cancel_queued_run(db: Session, channel_id: int, run_id: int) -> AgentRun:
    """Cancel one queued run (agent+channel scoped); running work is untouched."""
    run = _queued_run(db, channel_id, run_id)
    moved = run_service.transition(
        db, run, "cancelled", expected="queued", reason="queue_cancelled",
        actor="admin")
    if moved is None:
        db.rollback()
        db.refresh(run)
        raise ConflictError(f"run 当前状态为 {run.status}，只能取消排队中的 run")
    db.commit()
    db.refresh(run)
    return run


def prioritize_queued_run(db: Session, channel_id: int, run_id: int) -> AgentRun:
    """Bump one queued run to the front of its agent's queue."""
    run = _queued_run(db, channel_id, run_id)
    if run.status != "queued":
        raise ConflictError(f"run 当前状态为 {run.status}，只能插队排队中的 run")
    queued_max = db.scalar(select(func.max(AgentRun.priority)).where(
        AgentRun.agent_id == run.agent_id,
        AgentRun.status == "queued",
        AgentRun.id != run.id,
    ))
    run.priority = max(int(queued_max or 0) + 1, run.priority + 1)
    db.commit()
    db.refresh(run)
    return run


def set_muted(db: Session, channel_id: int, muted: bool) -> tuple[Channel, list[int]]:
    """Toggle mute and atomically cancel every queued run when muting."""
    channel = get_channel(db, channel_id)
    cancelled: list[int] = []
    if muted:
        cancelled = cancel_queued_runs(db, channel.id, "channel_muted", commit=False)
    channel.is_muted = muted
    db.commit()
    db.refresh(channel)
    return channel, cancelled


def _message_conditions(channel_id: int, thread_id: int | None, after_id: int | None,
                         before_id: int | None) -> list:
    """Build the shared filter list for message pagination."""
    conditions = [Message.channel_id == channel_id]
    if thread_id is not None:
        conditions.append(Message.thread_id == thread_id)
    if after_id is not None:
        conditions.append(Message.id > after_id)
    if before_id is not None and after_id is None:
        conditions.append(Message.id < before_id)
    return conditions


def list_messages(
    db: Session, channel_id: int, page: int, page_size: int, thread_id: int | None = None,
    after_id: int | None = None, before_id: int | None = None
) -> tuple[list[Message], int, bool]:
    """Return a chronological page plus has_more for cursor and latest modes."""
    get_channel(db, channel_id)
    conditions = _message_conditions(channel_id, thread_id, after_id, before_id)
    total = int(db.scalar(select(func.count()).select_from(Message).where(*conditions)) or 0)
    statement = select(Message).where(*conditions)
    if before_id is not None and after_id is None:
        rows = list(db.scalars(statement.order_by(Message.id.desc()).limit(page_size + 1)).all())
        return rows[:page_size][::-1], total, len(rows) > page_size
    if after_id is not None:
        offset = (page - 1) * page_size
        rows = list(db.scalars(statement.order_by(Message.id.asc()).offset(offset).limit(page_size)).all())
        return rows, total, offset + len(rows) < total
    rows = list(db.scalars(statement.order_by(Message.id.desc()).limit(page_size + 1)).all())
    return rows[:page_size][::-1], total, len(rows) > page_size


def decode_mentions(raw: str) -> list[str]:
    """Decode the stored mentions JSON defensively."""
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def update_member_auto_reply(
    db: Session, channel_id: int, agent_id: int, auto_reply: bool | None = None,
    channel_role: str | None = None,
) -> ChannelMember:
    """Update one member's auto-reply switch and/or channel role.

    Role writes keep the supervisor designations in sync: promoting to
    supervisor designates (demoting the previous holder and setting the
    default), and demoting the default agent clears the default so the
    demotion actually takes effect.
    """
    channel = get_channel(db, channel_id)
    member = db.scalar(
        select(ChannelMember).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent_id
        )
    )
    if member is None:
        raise NotFoundError(f"智能体 {agent_id} 不在频道 {channel_id} 中")
    if auto_reply is not None:
        member.auto_reply = auto_reply
    if channel_role is not None and channel_role != member.channel_role:
        previous_role = member.channel_role
        if channel_role == "supervisor":
            supervisor_service.designate_supervisor(db, channel, agent_id)
        else:
            member.channel_role = channel_role
            if channel.default_agent_id == agent_id:
                channel.default_agent_id = None
            if channel_role == "observer":
                member.auto_reply = False
        audit("channel.member_role_changed", actor="admin",
              channel_id=channel_id, agent_id=agent_id,
              previous_role=previous_role, channel_role=member.channel_role)
    db.commit()
    db.refresh(member)
    return member


def delete_channel(db: Session, channel_id: int) -> None:
    """Delete a custom channel and let database cascades clean all related rows."""
    channel = get_channel(db, channel_id)
    if channel.slug == "general":
        raise ConflictError("默认频道 #general 禁止删除")
    audit("channel.deleted", actor="admin", channel_id=channel_id,
          slug=channel.slug)
    db.delete(channel)
    db.commit()


def clear_messages(db: Session, channel_id: int, keep_pinned_context: bool = True) -> int:
    """Delete chat history while preserving members and optionally pinned rules."""
    get_channel(db, channel_id)
    total = select(func.count()).select_from(Message).where(Message.channel_id == channel_id)
    deleted = int(db.scalar(total) or 0)
    db.execute(delete(Message).where(Message.channel_id == channel_id))
    if not keep_pinned_context:
        db.execute(delete(ContextItem).where(ContextItem.channel_id == channel_id))
    audit("channel.messages_cleared", actor="admin", channel_id=channel_id,
          deleted=deleted, keep_pinned_context=keep_pinned_context)
    db.commit()
    return deleted



def thread_to_dict(db: Session, thread: Thread) -> dict:
    """Serialize a thread with its reply count."""
    count = int(db.scalar(
        select(func.count()).select_from(Message).where(Message.thread_id == thread.id)
    ) or 0)
    return {
        "id": thread.id, "channel_id": thread.channel_id,
        "root_message_id": thread.root_message_id, "task_id": thread.task_id,
        "title": thread.title, "status": thread.status,
        "created_by": thread.created_by, "created_at": thread.created_at,
        "updated_at": thread.updated_at, "message_count": count,
    }


def list_threads(db: Session, channel_id: int, status: str | None = None) -> list[Thread]:
    get_channel(db, channel_id)
    statement = select(Thread).where(Thread.channel_id == channel_id)
    if status:
        statement = statement.where(Thread.status == status)
    return list(db.scalars(statement.order_by(Thread.updated_at.desc(), Thread.id.desc())).all())


def create_thread(db: Session, channel_id: int, payload, created_by: str) -> Thread:
    """Create a thread, validating root message and task belong to the channel."""
    get_channel(db, channel_id)
    if payload.root_message_id is not None:
        root = db.get(Message, payload.root_message_id)
        if root is None or root.channel_id != channel_id:
            raise ConflictError("根消息不在本频道")
    if payload.task_id is not None:
        task = db.get(Task, payload.task_id)
        if task is None or task.channel_id != channel_id:
            raise ConflictError("任务不在本频道")
    thread = Thread(
        channel_id=channel_id, root_message_id=payload.root_message_id,
        task_id=payload.task_id, title=payload.title, created_by=created_by,
    )
    db.add(thread)
    db.flush()
    if payload.task_id is not None:
        task = db.get(Task, payload.task_id)
        if task is not None and task.thread_id is None:
            task.thread_id = thread.id
    db.commit()
    db.refresh(thread)
    return thread


def update_thread(db: Session, channel_id: int, thread_id: int, payload) -> Thread:
    thread = db.get(Thread, thread_id)
    if thread is None or thread.channel_id != channel_id:
        raise NotFoundError(f"话题串 {thread_id} 不存在")
    data = payload.model_dump(exclude_unset=True)
    if data.get("task_id") is not None:
        task = db.get(Task, data["task_id"])
        if task is None or task.channel_id != channel_id:
            raise ConflictError("任务不在本频道")
        task.thread_id = thread.id
    for field, value in data.items():
        if value is not None:
            setattr(thread, field, value)
    db.commit()
    db.refresh(thread)
    return thread


def _cancel_stopped_tasks(db: Session, run_ids: list[int]) -> None:
    """Cancel tasks whose every active run was just stopped (stop联动 task)."""
    if not run_ids:
        return
    task_ids = {
        run.task_id for run in db.scalars(
            select(AgentRun).where(AgentRun.id.in_(run_ids))).all()
        if run.task_id is not None
    }
    for task_id in task_ids:
        still_active = db.scalar(select(AgentRun.id).where(
            AgentRun.task_id == task_id,
            AgentRun.status.in_(run_service.ACTIVE_STATUSES),
        ).limit(1))
        if still_active is not None:
            continue
        result = db.execute(
            update(Task)
            .where(Task.id == task_id, Task.status.in_(
                ("pending", "running", "waiting_human", "rejected")))
            .values(status="cancelled", current_step="已手动停止",
                    lease_token=None, lease_expires_at=None,
                    updated_at=utcnow())
        )
        if result.rowcount:
            db.add(TaskEvent(
                task_id=task_id, event_type="ticket_cancelled", actor="admin",
                detail_json=json.dumps({"reason": "user_stopped"}),
            ))


def stop_generating(
    db: Session, channel_id: int, agent_id: int | None = None
) -> tuple[list[int], list[dict]]:
    """Cancel queued work and mark active runs stopped before remote cancel.

    Only runs confirmed cancelled here are returned as snapshots, so the
    caller signals exactly those runs (per-run cancellation) and never
    a successor that started in the meantime.
    """
    channel = get_channel(db, channel_id)
    conditions = [
        AgentRun.channel_id == channel.id,
        AgentRun.status.in_(("running", "waiting_approval")),
    ]
    if agent_id is not None:
        conditions.append(AgentRun.agent_id == agent_id)
    queued = cancel_queued_runs(
        db, channel.id, "user_stopped", commit=False, agent_id=agent_id
    )
    running = list(db.scalars(select(AgentRun).where(*conditions)).all())
    snapshots: list[dict] = []
    for run in running:
        agent = db.get(Agent, run.agent_id)
        if agent is None:
            continue
        owns = run_service.owns_agent(db, agent.id, run.id)
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel.id, ChannelMember.agent_id == agent.id
        ))
        snapshot = {
            "run_id": run.id, "agent_id": agent.id, "handle": agent.handle,
            "transport": agent.transport, "has_cookie": bool(agent.muse_cookie_enc),
            "muse_cookie_enc": agent.muse_cookie_enc, "muse_proxy_url": agent.muse_proxy_url,
            "muse_session_id": (member.meta_session_id if member is not None else None) or agent.muse_session_id,
        }
        moved = run_service.transition(
            db, run, "cancelled", expected=("running", "waiting_approval"),
            reason="user_stopped", actor="admin")
        if moved is None:
            continue
        snapshots.append(snapshot)
        if owns:
            agent.status = "idle"
            agent.current_task_id = None
            agent.current_step = "已手动停止"
            agent.progress = 0
    _cancel_stopped_tasks(db, queued + [item["run_id"] for item in snapshots])
    db.commit()
    return queued, snapshots
