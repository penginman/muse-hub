"""Read-only pull queries for external agents with strict channel isolation."""

from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError, NotFoundError
from app.models import Agent, Channel, ChannelMember, Message, Task
from app.services import command_auth_service, media_service

ACTIVE_TASK_STATUSES = ("pending", "running", "waiting_human", "rejected")
SECRET_RECEIPT = "secret_receipt"


def _joined_channel_ids(db: Session, agent_id: int) -> list[int]:
    rows = db.scalars(select(ChannelMember.channel_id).where(ChannelMember.agent_id == agent_id))
    return list(rows)


def _member_for_channel(db: Session, agent: Agent, channel_id: int) -> ChannelMember:
    member = db.scalar(
        select(ChannelMember).where(
            ChannelMember.channel_id == channel_id,
            ChannelMember.agent_id == agent.id,
        )
    )
    if member is None or db.get(Channel, channel_id) is None:
        raise ForbiddenError("你不是该频道成员")
    return member


def _channel_for_member(db: Session, agent: Agent, channel_id: int) -> Channel:
    member = _member_for_channel(db, agent, channel_id)
    return db.get(Channel, member.channel_id)


def _last_own_message_id(db: Session, agent_id: int, channel_id: int) -> int | None:
    return db.scalar(
        select(func.max(Message.id)).where(
            Message.channel_id == channel_id,
            Message.sender_type == "agent",
            Message.sender_id == agent_id,
            Message.msg_type != SECRET_RECEIPT,
        )
    )


def _sender_role(message: Message, agent_id: int) -> str:
    if message.sender_type == "system":
        return "system"
    if message.sender_type == "agent":
        return "self" if message.sender_id == agent_id else "peer"
    return "owner"


def _attachments(message: Message) -> list[dict]:
    entries = message.meta.get("attachments")
    if not isinstance(entries, list):
        return []
    return [
        {
            "file_id": str(item.get("file_id") or "")[:64],
            "filename": str(item.get("filename") or "")[:250],
            "kind": str(item.get("kind") or "file")[:24],
            "size": int(item.get("size") or 0),
        }
        for item in entries
        if isinstance(item, dict) and item.get("file_id")
    ]


def _serialize_message(db: Session, agent: Agent, message: Message) -> dict:
    task_status = None
    if message.task_id is not None:
        task = db.get(Task, message.task_id)
        task_status = task.status if task is not None else None
    return {
        "id": message.id,
        "sender_type": message.sender_type,
        "sender_role": _sender_role(message, agent.id),
        "sender_name": message.sender_name,
        "msg_type": message.msg_type,
        "content": (message.content or "")[:2000],
        "created_at": message.created_at.isoformat() if message.created_at else None,
        "task_id": message.task_id,
        "task_status": task_status,
        "attachments": _attachments(message),
    }


def _message_stmt(channel_id: int, *, before_id=None, since_id=None, q=None):
    stmt = select(Message).where(
        Message.channel_id == channel_id,
        Message.msg_type != SECRET_RECEIPT,
    )
    if before_id is not None:
        stmt = stmt.where(Message.id < int(before_id))
    if since_id is not None:
        stmt = stmt.where(Message.id > int(since_id))
    keyword = (q or "").strip()
    if keyword:
        stmt = stmt.where(Message.content.ilike(f"%{keyword[:200]}%"))
    return stmt


def _unread_count(db: Session, agent: Agent, member: ChannelMember) -> int:
    last_own = _last_own_message_id(db, agent.id, member.channel_id) or 0
    marker = max(int(member.last_read_message_id or 0), last_own)
    stmt = select(func.count(Message.id)).where(
        Message.channel_id == member.channel_id,
        Message.msg_type != SECRET_RECEIPT,
        Message.sender_type != "system",
        Message.id > marker,
    )
    return int(db.scalar(stmt) or 0)


def query_channel_messages(
    db: Session,
    agent: Agent,
    channel_id: int,
    *,
    limit: int = 15,
    before_id: int | None = None,
    since_id: int | None = None,
    unread_only: bool = False,
    q: str | None = None,
) -> dict:
    """Return channel messages after a strict membership and secret-receipt gate."""
    member = _member_for_channel(db, agent, channel_id)
    channel = db.get(Channel, member.channel_id)
    limit = max(1, min(int(limit or 15), 50))
    if unread_only:
        marker = max(int(member.last_read_message_id or 0), _last_own_message_id(db, agent.id, channel.id) or 0)
        since_id = max(int(since_id or 0), marker)
    stmt = _message_stmt(
        channel.id, before_id=before_id, since_id=since_id, q=q
    ).order_by(Message.id.desc()).limit(limit + 1)
    rows = list(db.scalars(stmt).all())
    has_more = len(rows) > limit
    rows = rows[:limit][::-1]
    return {
        "channel_id": channel.id,
        "channel_name": channel.name,
        "channel_type": channel.channel_type,
        "has_more": has_more,
        "cursor": int(member.last_read_message_id or 0),
        "next_cursor": rows[-1].id if rows else int(member.last_read_message_id or 0),
        "unread_count": _unread_count(db, agent, member),
        "messages": [_serialize_message(db, agent, message) for message in rows],
    }


def list_channels_for_agent(db: Session, agent: Agent) -> list[dict]:
    """List joined channels with unread and active task counters."""
    rows = db.scalars(
        select(Channel)
        .join(ChannelMember, ChannelMember.channel_id == Channel.id)
        .where(ChannelMember.agent_id == agent.id)
        .order_by(Channel.id)
    ).all()
    memberships = {
        member.channel_id: member for member in db.scalars(
            select(ChannelMember).where(ChannelMember.agent_id == agent.id)
        )
    }
    result = []
    for channel in rows:
        last_own = _last_own_message_id(db, agent.id, channel.id)
        unread_stmt = select(func.count(Message.id)).where(
            Message.channel_id == channel.id,
            Message.msg_type != SECRET_RECEIPT,
            Message.sender_type != "system",
        )
        marker = max(last_own or 0, int(memberships[channel.id].last_read_message_id or 0))
        if marker:
            unread_stmt = unread_stmt.where(Message.id > marker)
        unread_count = min(int(db.scalar(unread_stmt) or 0), 99)
        active_count = db.scalar(
            select(func.count(Task.id)).where(
                Task.channel_id == channel.id,
                Task.status.in_(ACTIVE_TASK_STATUSES),
            )
        ) or 0
        last_message_id = db.scalar(
            select(func.max(Message.id)).where(Message.channel_id == channel.id)
        )
        result.append({
            "id": channel.id,
            "slug": channel.slug,
            "name": channel.name,
            "topic": channel.topic,
            "channel_type": channel.channel_type,
            "unread_count": unread_count,
            "active_task_count": int(active_count),
            "last_message_id": last_message_id,
        })
    return result


def query_dm_messages(
    db: Session,
    agent: Agent,
    *,
    limit: int = 15,
    before_id: int | None = None,
    q: str | None = None,
) -> dict:
    """Return only this agent's own 1v1 DM, never another agent's thread."""
    channel_id = db.scalar(
        select(Channel.id)
        .join(ChannelMember, ChannelMember.channel_id == Channel.id)
        .where(
            Channel.channel_type == "dm",
            ChannelMember.agent_id == agent.id,
        )
        .order_by(Channel.id)
        .limit(1)
    )
    if channel_id is None:
        return {"channel_id": None, "messages": [], "has_more": False}
    result = query_channel_messages(
        db, agent, channel_id, limit=limit, before_id=before_id, q=q
    )
    return {
        "channel_id": result["channel_id"],
        "messages": result["messages"],
        "has_more": result["has_more"],
    }


def _task_payload(db: Session, task: Task) -> dict:
    assignee = db.get(Agent, task.assignee_agent_id) if task.assignee_agent_id else None
    return {
        "id": task.id,
        "channel_id": task.channel_id,
        "title": task.title,
        "status": task.status,
        "priority": task.priority,
        "progress": task.progress,
        "assignee_handle": assignee.handle if assignee else None,
        "depends_on_task_id": task.depends_on_task_id,
        "review_mode": task.review_mode,
        "current_step": task.current_step,
        "result_summary": (task.result_summary or "")[:1500] or None,
        "artifacts": task.artifacts,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
    }


def query_tasks_for_agent(
    db: Session,
    agent: Agent,
    *,
    channel_id: int | None = None,
    status: str | None = None,
    limit: int = 20,
) -> list[dict]:
    """List tasks only inside channels the agent has actually joined."""
    joined = _joined_channel_ids(db, agent.id)
    if channel_id is not None:
        target = int(channel_id)
        if target not in joined:
            raise ForbiddenError("你不是该频道成员")
        joined = [target]
        command_auth_service.authorize(
            db, agent, "tickets.read", db.get(Channel, target))
    else:
        command_auth_service.authorize(db, agent, "tickets.read")
    if not joined:
        return []
    stmt = select(Task).where(Task.channel_id.in_(joined))
    if status:
        stmt = stmt.where(Task.status == status)
    limit = max(1, min(int(limit or 20), 100))
    tasks = db.scalars(
        stmt.order_by(Task.updated_at.desc(), Task.id.desc()).limit(limit)
    ).all()
    return [_task_payload(db, task) for task in tasks]


def get_task_for_agent(db: Session, agent: Agent, task_id: int) -> dict:
    """Return one task only when it belongs to a channel the agent joined."""
    task = db.get(Task, task_id)
    if task is None:
        raise NotFoundError("任务不存在")
    if task.channel_id not in _joined_channel_ids(db, agent.id):
        raise ForbiddenError("你不是该频道成员")
    command_auth_service.authorize(
        db, agent, "tickets.read", db.get(Channel, task.channel_id),
        task=task)
    return _task_payload(db, task)


def _message_has_file(message: Message, file_id: str) -> bool:
    entries = message.meta.get("attachments")
    return isinstance(entries, list) and any(
        isinstance(item, dict) and item.get("file_id") == file_id for item in entries
    )


def get_media_for_agent(db: Session, agent: Agent, file_id: str) -> tuple[Path, dict]:
    """Allow media downloads only when a visible joined-channel message cites it."""
    path, metadata = media_service.get_file_path(file_id)
    joined = _joined_channel_ids(db, agent.id)
    if joined:
        messages = db.scalars(
            select(Message).where(
                Message.channel_id.in_(joined),
                Message.msg_type != SECRET_RECEIPT,
                Message.meta_json.like(f"%{file_id}%"),
            )
        ).all()
        if any(_message_has_file(message, file_id) for message in messages):
            return path, metadata
    raise ForbiddenError("无权下载该媒体文件")
