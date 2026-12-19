"""Hub custom agent avatars: marker-set by the agent, admin-managed override.

An agent reply carrying the 【设置头像】 marker plus an image attachment
stores that image as the agent's own Hub avatar. Identity comes from the
session-bound sender, so an agent can only ever change its own avatar;
any handle named inside the marker is ignored. Incomplete markers (no
image, non-image attachment) are ignored and never swallow the message.
"""

import json
import logging
import re

from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ForbiddenError
from app.models import Agent, Message
from app.models.base import utcnow
from app.services import command_auth_service, media_service

logger = logging.getLogger(__name__)

AVATAR_MARKER_RE = re.compile(
    r"【\s*(?:设置头像|换头像|更换头像)\s*】|\[\[\s*hub:set-avatar\s*\]\]", re.I
)


def avatar_dict(agent: Agent) -> dict:
    """Public custom-avatar fields for agent/member payloads and broadcasts."""
    return {
        "id": agent.id,
        "agent_id": agent.id,
        "handle": agent.handle,
        "hub_avatar_url": agent.hub_avatar_url,
        "custom_avatar_file_id": agent.custom_avatar_file_id,
        "custom_avatar_url": agent.custom_avatar_url,
        "custom_avatar_updated_at": agent.custom_avatar_updated_at,
    }


def set_avatar(db: Session, agent: Agent, file_id: str) -> dict:
    """Store an existing image file as the agent's custom avatar."""
    _path, metadata = media_service.get_file_path(file_id)
    if metadata["kind"] != "image":
        raise AppError("头像必须是图片文件", status_code=400)
    agent.custom_avatar_file_id = file_id
    agent.custom_avatar_updated_at = utcnow()
    db.commit()
    db.refresh(agent)
    return avatar_dict(agent)


def clear_avatar(db: Session, agent: Agent) -> dict:
    """Reset to the native Muse avatar by dropping the Hub override."""
    agent.custom_avatar_file_id = None
    agent.custom_avatar_updated_at = utcnow()
    db.commit()
    db.refresh(agent)
    return avatar_dict(agent)


def _first_image_file_id(message: Message) -> str | None:
    attachments = (message.meta or {}).get("attachments") or []
    for item in attachments:
        if isinstance(item, dict) and item.get("kind") == "image" and item.get("file_id"):
            return str(item["file_id"])
    return None


def process_message_marker(db: Session, message: Message, agent: Agent) -> dict | None:
    """Apply a 【设置头像】 marker from the agent's own reply, if complete.

    Only the sending agent's avatar can change. Returns the avatar dict
    when updated (and flags the message meta so broadcasters can push
    agent.updated), otherwise None; the message is always kept.
    """
    try:
        if message.sender_type != "agent" or message.sender_id != agent.id:
            return None
        if not AVATAR_MARKER_RE.search(message.content or ""):
            return None
        file_id = _first_image_file_id(message)
        if file_id is None:
            logger.info("avatar marker without image from @%s ignored", agent.handle)
            return None
        try:
            command_auth_service.authorize(
                db, agent, "avatar.upload", target_agent=agent)
        except ForbiddenError as exc:
            notice = Message(
                channel_id=message.channel_id, sender_type="system",
                sender_id=None, sender_name="system", msg_type="system",
                content=f"⚠️ 设置头像标记未生效：{exc.detail}。",
                mentions_json="[]", hop_count=0,
                meta_json=json.dumps(
                    {"avatar_marker_feedback": True}, ensure_ascii=False),
            )
            db.add(notice)
            db.commit()
            return {"feedback_message_id": notice.id}
        result = set_avatar(db, agent, file_id)
        meta = dict(message.meta or {})
        meta["avatar_updated"] = True
        message.meta_json = json.dumps(meta, ensure_ascii=False)
        db.commit()
        return result
    except Exception:  # noqa: BLE001 - a bad marker must never lose the reply
        db.rollback()
        logger.exception("avatar marker processing failed for @%s", agent.handle)
        return None
