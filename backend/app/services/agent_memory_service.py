"""Agent-owned channel memory snapshot and read-cursor operations."""

import json
import unicodedata

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.models import Agent, ContextItem, Message, normalize_reactions
from app.services.agent_pull_service import _member_for_channel, _unread_count
from app.services.context_service import context_item_to_dict


def _active_summary(db: Session, channel_id: int) -> ContextItem | None:
    statement = (
        select(ContextItem)
        .where(
            ContextItem.channel_id == channel_id,
            ContextItem.kind == "thread_summary",
            ContextItem.superseded_by.is_(None),
            ContextItem.thread_id.is_(None),
        )
        .order_by(ContextItem.id.desc())
        .limit(1)
    )
    return db.scalar(statement)


def _active_items(db: Session, channel_id: int) -> list[ContextItem]:
    statement = (
        select(ContextItem)
        .where(
            ContextItem.channel_id == channel_id,
            ContextItem.kind != "thread_summary",
            ContextItem.superseded_by.is_(None),
        )
        .order_by(ContextItem.id.desc())
        .limit(50)
    )
    return list(db.scalars(statement).all())


def channel_memory_snapshot(db: Session, agent: Agent, channel_id: int) -> dict:
    """Return the agent-readable memory overview plus its current read cursor."""
    member = _member_for_channel(db, agent, channel_id)
    summary = _active_summary(db, channel_id)
    return {
        "channel_id": channel_id,
        "summary": context_item_to_dict(summary) if summary else None,
        "items": [context_item_to_dict(item) for item in _active_items(db, channel_id)],
        "cursor": int(member.last_read_message_id or 0),
        "unread_count": _unread_count(db, agent, member),
    }


def _validated_source_ids(db: Session, channel_id: int, source_ids: list[int]) -> list[int]:
    ids = sorted(set(int(item) for item in source_ids))
    if not ids:
        return []
    count = db.scalar(
        select(func.count(Message.id)).where(
            Message.channel_id == channel_id,
            Message.id.in_(ids),
            Message.msg_type != "secret_receipt",
        )
    )
    if int(count or 0) != len(ids):
        raise ConflictError("source_message_ids 不属于该频道")
    return ids


def create_agent_memory(db: Session, agent: Agent, channel_id: int, payload) -> dict:
    """Persist one low-trust memory item written by a channel member agent."""
    _member_for_channel(db, agent, channel_id)
    content = payload.content.strip()
    if not content:
        raise ConflictError("记忆内容不能为空")
    source_ids = _validated_source_ids(db, channel_id, payload.source_message_ids)
    item = ContextItem(
        channel_id=channel_id,
        thread_id=payload.thread_id,
        agent_id=agent.id,
        kind=payload.kind,
        content=content,
        trust="low",
        pinned=False,
        source_message_ids_json=json.dumps(source_ids),
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return context_item_to_dict(item)


def mark_channel_read(db: Session, agent: Agent, channel_id: int, message_id: int) -> dict:
    """Advance the member's read cursor, never moving it backwards."""
    member = _member_for_channel(db, agent, channel_id)
    message = db.get(Message, message_id)
    if message is None or message.channel_id != channel_id:
        raise NotFoundError("消息不存在")
    if message_id > int(member.last_read_message_id or 0):
        member.last_read_message_id = message_id
        db.commit()
        db.refresh(member)
    cursor = int(member.last_read_message_id or 0)
    return {"last_read_message_id": cursor, "cursor": cursor}


def _clean_emoji(emoji: str) -> str:
    """Validate exactly one emoji (any kind; ZWJ/skin-tone sequences kept)."""
    clean = str(emoji or "").strip()
    if emoji_only_reactions(clean) != [clean]:
        raise AppError("emoji 必须是单个表情")
    return clean


def _toggle_entry(
    reactions: list[dict], emoji: str, by: str, agent_id: int | None
) -> list[dict]:
    """Toggle one person's entry; other people's same emoji stays."""
    entry = {"emoji": emoji, "by": by, "agent_id": agent_id}
    if entry in reactions:
        return [item for item in reactions if item != entry]
    return [*reactions, entry]


def _channel_message(db: Session, channel_id: int, message_id: int) -> Message:
    message = db.get(Message, message_id)
    if message is None or message.channel_id != channel_id:
        raise NotFoundError("消息不在本频道")
    return message


def _save_reactions(db: Session, message: Message, reactions: list[dict]) -> list[dict]:
    meta = message.meta
    meta["reactions"] = normalize_reactions(reactions)
    message.meta_json = json.dumps(meta, ensure_ascii=False)
    db.commit()
    db.refresh(message)
    return meta["reactions"]


def toggle_reaction(db: Session, agent: Agent, channel_id: int, message_id: int, emoji: str) -> dict:
    """Toggle this agent's emoji reaction (ack without waking anyone)."""
    _member_for_channel(db, agent, channel_id)
    message = _channel_message(db, channel_id, message_id)
    clean = _clean_emoji(emoji or "👍")
    reactions = _toggle_entry(
        normalize_reactions(message.meta.get("reactions")), clean, agent.handle, agent.id
    )
    saved = _save_reactions(db, message, reactions)
    return {"message_id": message_id, "emoji": clean, "reactions": saved}


def toggle_admin_reaction(
    db: Session, channel_id: int, message_id: int, emoji: str
) -> dict:
    """Toggle admin's Hub-local reaction on any message in the channel."""
    message = _channel_message(db, channel_id, message_id)
    clean = _clean_emoji(emoji)
    reactions = _toggle_entry(
        normalize_reactions(message.meta.get("reactions")), clean, "admin", None
    )
    saved = _save_reactions(db, message, reactions)
    return {
        "message_id": message_id, "emoji": clean, "reactions": saved,
        "message": message,
    }


_EMOJI_RANGES = (
    (0x1F000, 0x1FAFF), (0x2600, 0x27BF), (0x2300, 0x23FF),
    (0x2B00, 0x2BFF), (0x1F1E6, 0x1F1FF),
)
_EMOJI_JOINERS = {"\u200d", "\ufe0f", "\ufe0e", "\u20e3"}


def _is_emoji_char(char: str) -> bool:
    """Whether one codepoint can be part of an emoji-only reply."""
    code = ord(char)
    if char in _EMOJI_JOINERS or 0x1F3FB <= code <= 0x1F3FF:  # joiners/skin tones
        return True
    if any(low <= code <= high for low, high in _EMOJI_RANGES):
        return True
    return unicodedata.category(char) == "So"


def emoji_only_reactions(text: str) -> list[str]:
    """Return the emoji list when a reply is emoji-only, else an empty list.

    Grapheme-ish splitting: ZWJ sequences, skin tones and variation
    selectors stay attached to their base emoji; repeats are deduped.
    """
    clean = "".join(str(text or "").split())
    if not clean or len(clean) > 32 or not all(_is_emoji_char(c) for c in clean):
        return []
    if not any(unicodedata.category(c) == "So" or ord(c) >= 0x1F000 for c in clean):
        return []
    parts: list[str] = []
    for char in clean:
        regional = 0x1F1E6 <= ord(char) <= 0x1F1FF
        joins = (
            char in _EMOJI_JOINERS or 0x1F3FB <= ord(char) <= 0x1F3FF
            or (regional and parts and len(parts[-1]) == 1
                and 0x1F1E6 <= ord(parts[-1]) <= 0x1F1FF)
        )
        if parts and (joins or parts[-1].endswith("\u200d")):
            parts[-1] += char
        else:
            parts.append(char)
    return list(dict.fromkeys(part for part in parts if len(part) <= 16))


def add_reactions(
    db: Session, agent: Agent, channel_id: int, message_id: int, emojis: list[str]
) -> dict:
    """Idempotently add emoji reactions to a message (never toggles off)."""
    _member_for_channel(db, agent, channel_id)
    message = _channel_message(db, channel_id, message_id)
    reactions = normalize_reactions(message.meta.get("reactions"))
    for emoji in emojis:
        entry = {"emoji": emoji, "by": agent.handle, "agent_id": agent.id}
        if emoji and entry not in reactions:
            reactions.append(entry)
    saved = _save_reactions(db, message, reactions)
    return {"message_id": message_id, "reactions": saved, "message": message}


def seen_emoji_for(agent: Agent) -> str:
    """Configured seen emoji: per-agent signature override, else global."""
    from app.core.config import settings

    try:
        meta = json.loads(agent.client_meta_json or "{}")
    except (TypeError, ValueError):
        meta = {}
    override = str(meta.get("seen_emoji") or "").strip() if isinstance(meta, dict) else ""
    if override and emoji_only_reactions(override) == [override]:
        return override
    configured = str(settings.seen_reaction_emoji or "").strip()
    if configured and emoji_only_reactions(configured) == [configured]:
        return configured
    return ""


def add_seen_reaction(db: Session, agent: Agent, trigger: Message | None) -> Message | None:
    """Auto-ack: when a run starts, react to the trigger so admin sees it landed.

    Idempotent, never creates a bubble and never routes. Returns the
    trigger message when a reaction is present for broadcast, else None.
    """
    if trigger is None or trigger.sender_type == "system":
        return None
    if trigger.sender_type == "agent" and trigger.sender_id == agent.id:
        return None
    emoji = seen_emoji_for(agent)
    if not emoji:
        return None
    try:
        result = add_reactions(db, agent, trigger.channel_id, trigger.id, [emoji])
    except Exception:  # noqa: BLE001 - ack must never block the run
        db.rollback()
        return None
    return result["message"]


def split_leading_emoji(text: str) -> tuple[list[str], str]:
    """Split a leading emoji-only first line from a reply body.

    "👀\\n正文" -> (["👀"], "正文") so the emoji becomes a reaction on the
    trigger while the body still posts. Emoji-only replies are untouched.
    """
    lines = str(text or "").split("\n", 1)
    if len(lines) != 2:
        return [], text
    emojis = emoji_only_reactions(lines[0].strip())
    body = lines[1].strip("\n")
    if not emojis or not body.strip():
        return [], text
    return emojis, body
