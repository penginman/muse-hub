"""Message option selection, deletion and retry workflows."""

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError
from app.models import Agent, AgentRun, ChannelMember, Message, Task
from app.models.base import utcnow
from app.schemas.message import MessageChooseRequest, MessageRetryRequest
from app.services import channel_service, router_service, run_service


def list_messages(db: Session, channel_id: int, page: int = 1, page_size: int = 50,
                 thread_id: int | None = None, after_id: int | None = None,
                 before_id: int | None = None):
    """Compatibility wrapper for the channel pagination service."""
    return channel_service.list_messages(
        db, channel_id, page, page_size, thread_id, after_id, before_id
    )


def _choice_index(choices: list, widget_id: str | None, option: str) -> int:
    """Find the widget containing the requested option."""
    widget_found = False
    for index, choice in enumerate(choices):
        if not isinstance(choice, dict):
            continue
        if widget_id and choice.get("id") != widget_id:
            continue
        widget_found = True
        if option in (choice.get("options") or []):
            return index
    if widget_id and not widget_found:
        raise NotFoundError(f"选项组件 {widget_id} 不存在")
    raise ConflictError("该消息不包含此选项")


def choose_option(
    db: Session, message_id: int, payload: MessageChooseRequest
) -> tuple[Message, Message, dict]:
    """Mark a widget option selected and create one directed human reply."""
    message = db.get(Message, message_id)
    if message is None:
        raise NotFoundError("消息不存在")
    channel = channel_service.get_channel(db, message.channel_id)
    meta = dict(message.meta or {})
    choices = [dict(item) for item in meta.get("choices", []) if isinstance(item, dict)]
    index = _choice_index(choices, payload.widget_id, payload.option)
    choices[index]["selected"] = payload.option
    meta["choices"] = choices
    message.meta_json = json.dumps(meta, ensure_ascii=False)
    agent = db.get(Agent, message.sender_id) if message.sender_type == "agent" else None
    if agent is None:
        raise ConflictError("该选项消息没有可回复的智能体")
    reply = Message(
        channel_id=channel.id,
        thread_id=message.thread_id,
        sender_type="human",
        sender_id=None,
        sender_name="admin",
        msg_type="chat",
        content=f"@{agent.handle} {payload.option}",
        mentions_json=json.dumps([agent.handle], ensure_ascii=False),
        meta_json="{}",
        hop_count=0,
    )
    db.add(reply)
    db.flush()
    result = router_service.route_message(db, channel, reply, "chat")
    db.commit()
    db.refresh(message)
    db.refresh(reply)
    return message, reply, result


def delete_message(db: Session, message_id: int) -> tuple[int, int]:
    """Delete one message and return its channel for broadcasting."""
    message = db.get(Message, message_id)
    if message is None:
        raise NotFoundError("消息不存在")
    channel_id = message.channel_id
    db.delete(message)
    db.commit()
    return message_id, channel_id


def _retry_target(db: Session, message: Message, payload: MessageRetryRequest) -> int:
    """Resolve the agent that should retry the failed trigger."""
    meta = message.meta or {}
    target_id = payload.agent_id or meta.get("failed_agent_id") or message.sender_id
    agent = db.get(Agent, int(target_id)) if target_id else None
    if agent is None:
        raise ConflictError("无法确定需要重试的智能体")
    member = db.scalar(
        select(ChannelMember.id).where(
            ChannelMember.channel_id == message.channel_id, ChannelMember.agent_id == agent.id
        )
    )
    if member is None:
        raise ConflictError("该智能体不在当前频道")
    return agent.id


def _retry_task_reset(db: Session, run: AgentRun) -> None:
    """Return a failed task to pending for its fresh retry run."""
    if run.task_id:
        task = db.get(Task, run.task_id)
        if task is not None and task.status == "failed":
            task.status = "pending"
            task.current_step = "等待重试"
            task.error_detail = None


def retry_message(
    db: Session, channel_id: int, message_id: int, payload: MessageRetryRequest
) -> AgentRun:
    """Queue a fresh run behind a failed trigger; the old run stays history."""
    message = db.get(Message, message_id)
    if message is None or message.channel_id != channel_id:
        raise NotFoundError("消息不存在")
    channel_service.get_channel(db, channel_id)
    target_id = _retry_target(db, message, payload)
    meta = message.meta or {}
    trigger_id = int(meta.get("retry_message_id") or message.id)
    previous = db.scalar(
        select(AgentRun).where(
            AgentRun.trigger_message_id == trigger_id, AgentRun.agent_id == target_id
        ).order_by(AgentRun.id.desc())
    )
    if previous is not None:
        if previous.status not in ("failed", "cancelled"):
            raise ConflictError("该消息当前无需重试")
        _retry_task_reset(db, previous)
    run = run_service.queue_run(
        db, channel_id=channel_id, trigger_message_id=trigger_id,
        agent_id=target_id,
        task_id=previous.task_id if previous is not None else None,
        trigger_type=previous.trigger_type if previous is not None else "mention",
        hop_count=previous.hop_count if previous is not None else 0,
        actor="retry",
    )
    db.commit()
    db.refresh(run)
    return run
