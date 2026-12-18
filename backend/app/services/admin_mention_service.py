"""@admin mentions: the human owner's inbox inside a channel.

Agents write ``@admin`` when reporting results or asking the owner to decide.
The token is recorded in ``messages.mentions_json`` like any handle, but it
never routes to an agent (see router_service). This service lists those
messages with read state for the frontend ``@我的`` entry.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models import AdminMentionRead, Agent, Message
from app.services import channel_service, router_service

SCAN_LIMIT = 1000
SUMMARY_LIMIT = 160


def _is_admin_mention(message: Message) -> bool:
    """Agent-authored message mentioning @admin (legacy rows may lack mentions)."""
    if message.sender_type != "agent":
        return False
    if router_service.ADMIN_HANDLE in message.mentions:
        return True
    return router_service.ADMIN_HANDLE in router_service.parse_mentions(message.content)


def _summary(content: str) -> str:
    text = " ".join((content or "").split())
    return text[:SUMMARY_LIMIT]


def list_admin_mentions(db: Session, channel_id: int, limit: int = 50) -> dict:
    """Return recent @admin messages (newest first) plus the unread count."""
    channel_service.get_channel(db, channel_id)
    messages = db.scalars(
        select(Message)
        .where(Message.channel_id == channel_id, Message.sender_type == "agent")
        .order_by(Message.id.desc())
        .limit(SCAN_LIMIT)
    ).all()
    mentions = [message for message in messages if _is_admin_mention(message)]
    read_ids = set(db.scalars(
        select(AdminMentionRead.message_id).where(
            AdminMentionRead.channel_id == channel_id
        )
    ).all())
    agent_ids = {m.sender_id for m in mentions if m.sender_id}
    display_names = {
        agent.id: agent.display_name
        for agent in db.scalars(select(Agent).where(Agent.id.in_(agent_ids))).all()
    } if agent_ids else {}
    items = [
        {
            "message_id": message.id,
            "channel_id": message.channel_id,
            "sender_name": display_names.get(message.sender_id) or message.sender_name,
            "sender_handle": message.sender_name,
            "summary": _summary(message.content),
            "content": message.content,
            "created_at": message.created_at.isoformat() if message.created_at else None,
            "read": message.id in read_ids,
        }
        for message in mentions[:limit]
    ]
    return {
        "items": items,
        "unread_count": sum(1 for m in mentions if m.id not in read_ids),
        "total": len(mentions),
    }


def mark_admin_mention_read(db: Session, channel_id: int, message_id: int) -> dict:
    """Mark one @admin message read; idempotent, 404 outside the channel."""
    channel_service.get_channel(db, channel_id)
    message = db.get(Message, message_id)
    if message is None or message.channel_id != channel_id:
        raise NotFoundError("消息不存在")
    existing = db.scalar(
        select(AdminMentionRead).where(AdminMentionRead.message_id == message_id)
    )
    if existing is None:
        db.add(AdminMentionRead(message_id=message_id, channel_id=channel_id))
        db.commit()
    result = list_admin_mentions(db, channel_id)
    return {
        "message_id": message_id,
        "read": True,
        "unread_count": result["unread_count"],
    }
