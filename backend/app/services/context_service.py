"""Three-tier context assembly and Tier 1 memory compression."""

import json
import re

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import ContextItem, Message, Task
from app.models.base import utcnow
from app.schemas.context import ContextPinCreate
from app.services import channel_service

ACTIVE_TASK_STATUSES = ("pending", "running", "waiting_human", "rejected")

HATCH_MARKER_RE = re.compile(r"\[\[hatch_[^\]]+\]\]")
_SLASH_CMD_RE = re.compile(r"^\s*/(?:discuss|ask|task|clear|mute)\b\s*", re.IGNORECASE)
_MENTION_PREFIX_RE = re.compile(r"^(?:\s*[@＠][A-Za-z0-9_.-]+\s*)+")
_FILLER_PREFIX_RE = re.compile(r"^(?:好的?[，,。!！\s]+|嗯[，,。\s]+|那(?:就)?|明白[，,。\s]+)+")
_REPEATED_PREFIX_RE = re.compile(r"^([\w\u4e00-\u9fff]{2,8})[：:]\s*\1[：:]\s*")
_NOISE_TEXTS = {"好的", "好", "嗯", "在吗", "收到", "ok", "okay", "?", "？", "。", "你俩聊会天吧", "聊会天吧"}
_SIGNAL_WORDS = ("完成", "确认", "结论", "决定", "规则", "同意", "已撤掉", "取消", "任务", "提醒", "修复", "上线", "总积分", "进度", "产物", "文件")
_FILE_RE = re.compile(
    r"[\w./-]+\.(?:py|js|ts|tsx|jsx|vue|md|json|ya?ml|txt|html|css|sql|sh|go|rs|java|cpp|c|h|zip|pdf|xlsx|docx)",
    re.IGNORECASE,
)


def _clean_text(content: str) -> str:
    """Strip widgets, slash commands, leading @mentions and duplicated prefixes."""
    text = HATCH_MARKER_RE.sub("", content or "")
    text = _SLASH_CMD_RE.sub("", text)
    text = _MENTION_PREFIX_RE.sub("", text)
    text = _REPEATED_PREFIX_RE.sub(r"\1：", text)
    return " ".join(text.split()).strip()


def _first_sentence(text: str, limit: int = 72) -> str:
    """Extract the first complete sentence cleanly without chopping mid-word."""
    clean = _FILLER_PREFIX_RE.sub("", text).strip() or text
    clean = _MENTION_PREFIX_RE.sub("", clean).strip() or clean
    for sep in ("。", "！", "？", "\n"):
        pos = clean.find(sep)
        if 8 <= pos < limit:
            return clean[: pos + 1]
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip("，,、:：") + "…"


def _rank_key_points(kept: list[tuple[Message, str]], limit: int = 3) -> list[tuple[Message, str]]:
    """Select the highest-signal, most recent conclusions in chronological order."""
    scored: list[tuple[int, int, Message, str]] = []
    for idx, (msg, text) in enumerate(kept):
        score = sum(2 for kw in _SIGNAL_WORDS if kw in text)
        if msg.sender_type == "agent":
            score += 2
        if len(text) >= 16:
            score += 1
        scored.append((score, idx, msg, text))
    top = sorted(scored, key=lambda row: (row[0], row[1]), reverse=True)[:limit]
    top.sort(key=lambda row: row[1])
    return [(msg, text) for _s, _i, msg, text in top]


def _meaningful(text: str) -> bool:
    """Drop empty, pure-punctuation and very short acknowledgement messages."""
    compact = re.sub(r"\s+", "", text)
    if not compact or not re.search(r"[\w\u4e00-\u9fff]", compact):
        return False
    return compact.casefold() not in _NOISE_TEXTS


def _kept_messages(messages: list[Message]) -> list[tuple[Message, str]]:
    """Filter noise and collapse semantically duplicate messages."""
    kept: list[tuple[Message, str]] = []
    seen: list[str] = []
    for message in messages:
        if message.sender_type == "system" or message.msg_type == "secret_receipt":
            continue
        text = _clean_text(message.content)
        if not _meaningful(text):
            continue
        key = re.sub(r"\W+", "", text).casefold()
        if any(key == prior or (len(key) >= 8 and (key in prior or prior in key)) for prior in seen):
            continue
        seen.append(key)
        kept.append((message, text))
    return kept


def _artifact_names(messages: list[Message]) -> list[str]:
    """Collect distinct file names mentioned by meaningful messages."""
    names: list[str] = []
    for message in messages:
        for match in _FILE_RE.findall(message.content or ""):
            name = match.replace("\\", "/").split("/")[-1]
            if name not in names:
                names.append(name)
    return names


def _participants(messages: list[Message]) -> list[str]:
    """Collect distinct human/agent senders in first-seen order."""
    names: list[str] = []
    for message in messages:
        if message.sender_name and message.sender_name not in names:
            names.append(message.sender_name)
    return names


def _source_ids(raw: str) -> list[int]:
    """Decode a source message id list defensively."""
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [item for item in value if isinstance(item, int)] if isinstance(value, list) else []


def context_item_to_dict(item: ContextItem) -> dict:
    """Serialize a context item without exposing ORM state."""
    return {
        "id": item.id,
        "channel_id": item.channel_id,
        "thread_id": item.thread_id,
        "agent_id": item.agent_id,
        "kind": item.kind,
        "content": item.content,
        "trust": item.trust,
        "source_message_ids": _source_ids(item.source_message_ids_json),
        "superseded_by": item.superseded_by,
        "pinned": item.pinned,
        "created_at": item.created_at,
    }


def message_to_dict(message: Message) -> dict:
    """Serialize a message using the public message contract."""
    return {
        "id": message.id,
        "channel_id": message.channel_id,
        "thread_id": message.thread_id,
        "sender_type": message.sender_type,
        "sender_id": message.sender_id,
        "sender_name": message.sender_name,
        "msg_type": message.msg_type,
        "content": message.content,
        "mentions": message.mentions,
        "task_id": message.task_id,
        "hop_count": message.hop_count,
        "meta": message.meta,
        "created_at": message.created_at,
    }


def _task_summary(task: Task) -> dict:
    """Serialize the minimum active-task fields needed by an agent."""
    return {
        "id": task.id,
        "title": task.title,
        "status": task.status,
        "assignee_agent_id": task.assignee_agent_id,
        "priority": task.priority,
        "progress": task.progress,
        "current_step": task.current_step,
        "updated_at": task.updated_at,
    }


def _thread_condition(thread_id: int | None):
    """Build the exact thread filter for messages or context items."""
    return Message.thread_id.is_(None) if thread_id is None else Message.thread_id == thread_id


def _context_thread_condition(thread_id: int | None):
    """Build the exact thread filter for context items."""
    return ContextItem.thread_id.is_(None) if thread_id is None else ContextItem.thread_id == thread_id


def _tier1(db: Session, channel_id: int) -> list[dict]:
    """Return active, non-superseded Tier 1 items with trusted pins first."""
    statement = (
        select(ContextItem)
        .where(ContextItem.channel_id == channel_id, ContextItem.superseded_by.is_(None))
        .order_by(
            case((ContextItem.trust == "high", 0), else_=1),
            ContextItem.pinned.desc(),
            ContextItem.id.desc(),
        )
        .limit(50)
    )
    return [context_item_to_dict(item) for item in db.scalars(statement).all()]


def _tier2(db: Session, channel_id: int) -> list[dict]:
    """Return active tasks for one channel only."""
    statement = (
        select(Task)
        .where(Task.channel_id == channel_id, Task.status.in_(ACTIVE_TASK_STATUSES))
        .order_by(Task.priority.desc(), Task.id.desc())
        .limit(20)
    )
    return [_task_summary(task) for task in db.scalars(statement).all()]


def _tier3(db: Session, channel_id: int, thread_id: int | None, limit: int) -> list[dict]:
    """Return the most recent message window in chronological order."""
    conditions = [Message.channel_id == channel_id, _thread_condition(thread_id)]
    ids = select(Message.id).where(*conditions).order_by(Message.id.desc()).limit(limit).subquery()
    statement = select(Message).where(Message.id.in_(select(ids.c.id))).order_by(Message.id.asc())
    return [message_to_dict(message) for message in db.scalars(statement).all()]


def _active_summary(db: Session, channel_id: int, thread_id: int | None) -> ContextItem | None:
    """Find the current active thread summary for a channel/thread."""
    statement = (
        select(ContextItem)
        .where(
            ContextItem.channel_id == channel_id,
            ContextItem.kind == "thread_summary",
            ContextItem.superseded_by.is_(None),
            _context_thread_condition(thread_id),
        )
        .order_by(ContextItem.id.desc())
        .limit(1)
    )
    return db.scalar(statement)


def get_context(db: Session, channel_id: int, thread_id: int | None = None) -> dict:
    """Assemble Tier 1 memory, Tier 2 active tasks and Tier 3 messages."""
    channel = channel_service.get_channel(db, channel_id)
    summary = _active_summary(db, channel_id, thread_id)
    from app.services import personal_memory_service

    return {
        "channel_id": channel.id,
        "channel_type": channel.channel_type,
        "thread_id": thread_id,
        "summary": context_item_to_dict(summary) if summary else None,
        "tier1": _tier1(db, channel_id),
        "tier2": _tier2(db, channel_id),
        "tier3": _tier3(db, channel_id, thread_id, settings.context_window_messages),
        "personal_memory": personal_memory_service.list_memories(db),
    }


def _summary_content(messages: list[Message]) -> str:
    """Build a crisp, sentence-complete structured summary from the message window."""
    first, last = messages[0].id, messages[-1].id
    header = f"### 阶段要点（消息 #{first}–#{last} · 提炼自 {len(messages)} 条对话）"
    kept = _kept_messages(messages)
    if not kept:
        return header + "\n- 关键结论：本阶段以系统通知与寒暄为主。\n- 产物文件：暂无\n- 参与成员：暂无"
    kept_messages = [message for message, _ in kept]
    highlights = _rank_key_points(kept, limit=3)
    bullets = "\n".join(
        f"  {i}. 【@{msg.sender_name.lstrip('@')}】{_first_sentence(text, 72)}"
        for i, (msg, text) in enumerate(highlights, start=1)
    )
    files = "、".join(_artifact_names(kept_messages)[:4])[:80] or "暂无"
    people = "、".join("@" + name.lstrip("@") for name in _participants(kept_messages)[:6])[:80] or "暂无"
    text = f"{header}\n- 关键结论：\n{bullets}\n- 产物文件：{files}\n- 参与成员：{people}"
    return text[:450]


def _latest_window(db: Session, channel_id: int, thread_id: int | None, limit: int) -> list[Message]:
    """Return the most recent messages of one thread in chronological order."""
    conditions = [Message.channel_id == channel_id, _thread_condition(thread_id)]
    ids = select(Message.id).where(*conditions).order_by(Message.id.desc()).limit(limit).subquery()
    return list(
        db.scalars(select(Message).where(Message.id.in_(select(ids.c.id))).order_by(Message.id.asc())).all()
    )


def _replace_active_summary(db: Session, channel_id: int, thread_id: int | None, messages: list[Message]) -> dict:
    """Create a new thread summary and supersede the active one."""
    previous = _active_summary(db, channel_id, thread_id)
    item = ContextItem(
        channel_id=channel_id,
        thread_id=thread_id,
        kind="thread_summary",
        content=_summary_content(messages),
        trust="low",
        pinned=False,
        source_message_ids_json=json.dumps([message.id for message in messages]),
        agent_id=None,
    )
    db.add(item)
    db.flush()
    if previous is not None:
        previous.superseded_by = item.id
    db.commit()
    db.refresh(item)
    return context_item_to_dict(item)


def summarize_thread_now(db: Session, channel_id: int, thread_id: int | None = None) -> dict:
    """Regenerate the active summary immediately, even with fewer than a window."""
    from app.core.exceptions import ConflictError

    channel_service.get_channel(db, channel_id)
    messages = _latest_window(db, channel_id, thread_id, settings.context_window_messages)
    if not messages:
        raise ConflictError("频道暂无消息可总结")
    return _replace_active_summary(db, channel_id, thread_id, messages)


def update_context_item(db: Session, channel_id: int, item_id: int, payload) -> dict:
    """Edit a human decision/fact entry while keeping summaries immutable."""
    from app.core.exceptions import ConflictError, NotFoundError

    channel_service.get_channel(db, channel_id)
    item = db.get(ContextItem, item_id)
    if item is None or item.channel_id != channel_id:
        raise NotFoundError("记忆条目不存在")
    if item.kind not in ("decision", "fact"):
        raise ConflictError("仅支持编辑 decision 或 fact 记忆")
    if payload.kind is not None:
        item.kind = payload.kind
    if payload.content is not None:
        item.content = payload.content
    db.commit()
    db.refresh(item)
    return context_item_to_dict(item)


def list_summary_history(db: Session, channel_id: int, thread_id: int | None = None, limit: int = 20) -> list[dict]:
    """Return historical thread summaries newest first."""
    channel_service.get_channel(db, channel_id)
    statement = (
        select(ContextItem)
        .where(
            ContextItem.channel_id == channel_id,
            ContextItem.kind == "thread_summary",
            _context_thread_condition(thread_id),
        )
        .order_by(ContextItem.id.desc())
        .limit(min(max(limit, 1), 20))
    )
    return [context_item_to_dict(item) for item in db.scalars(statement).all()]


def maybe_compress_thread(db: Session, channel_id: int, thread_id: int | None = None) -> dict | None:
    """Create a new thread summary every full context window of new messages."""
    channel_service.get_channel(db, channel_id)
    conditions = [Message.channel_id == channel_id, _thread_condition(thread_id)]
    total = int(db.scalar(select(func.count()).select_from(Message).where(*conditions)) or 0)
    window = settings.context_window_messages
    if total < window or total % window != 0:
        return None
    messages = _latest_window(db, channel_id, thread_id, window)
    latest_id = messages[-1].id if messages else None
    previous = _active_summary(db, channel_id, thread_id)
    if previous is not None and latest_id in _source_ids(previous.source_message_ids_json):
        return None
    return _replace_active_summary(db, channel_id, thread_id, messages)


def pin_context(db: Session, channel_id: int, payload: ContextPinCreate) -> dict:
    """Create a human-pinned decision or fact in Tier 1 memory."""
    channel_service.get_channel(db, channel_id)
    item = ContextItem(
        channel_id=channel_id,
        thread_id=payload.thread_id,
        kind=payload.kind,
        content=payload.content,
        trust=payload.trust,
        pinned=payload.pinned,
        source_message_ids_json="[]",
        agent_id=None,
        created_at=utcnow(),
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return context_item_to_dict(item)


def delete_context_item(db: Session, channel_id: int, item_id: int) -> None:
    """Delete one pinned memory or summary item from a channel."""
    from app.core.exceptions import NotFoundError

    channel_service.get_channel(db, channel_id)
    item = db.get(ContextItem, item_id)
    if item is None or item.channel_id != channel_id:
        raise NotFoundError("记忆条目不存在")
    db.delete(item)
    db.commit()


def search_channel_memory(db: Session, channel_id: int, query: str, limit: int = 20) -> dict:
    """Layered on-demand search: conclusion ledger, summaries, raw messages.

    Nothing here is injected by default; agents pull only what a question
    needs (L1 ledger first, then L2 summaries, then L3 raw history).
    """
    channel_service.get_channel(db, channel_id)
    needle = f"%{(query or '').strip()}%"
    if needle == "%%":
        return {"channel_id": channel_id, "query": query, "ledger": [], "summaries": [], "messages": []}
    items = db.scalars(
        select(ContextItem).where(
            ContextItem.channel_id == channel_id,
            ContextItem.superseded_by.is_(None),
            ContextItem.content.ilike(needle),
        ).order_by(ContextItem.id.desc()).limit(limit)
    ).all()
    messages = db.scalars(
        select(Message).where(
            Message.channel_id == channel_id,
            Message.msg_type != "secret_receipt",
            Message.content.ilike(needle),
        ).order_by(Message.id.desc()).limit(limit)
    ).all()
    return {
        "channel_id": channel_id,
        "query": query,
        "ledger": [context_item_to_dict(i) for i in items if i.kind != "thread_summary"],
        "summaries": [context_item_to_dict(i) for i in items if i.kind == "thread_summary"],
        "messages": [message_to_dict(m) for m in messages],
    }


def record_task_conclusion(db: Session, task: Task, actor: str) -> ContextItem | None:
    """Write a finished task's outcome into the channel conclusion ledger once."""
    summary = (task.result_summary or "").strip()
    if not summary:
        return None
    marker = f"任务 #{task.id}《{task.title}》已完成："
    exists = db.scalar(select(ContextItem.id).where(
        ContextItem.channel_id == task.channel_id,
        ContextItem.kind == "decision",
        ContextItem.content.like(f"{marker}%"),
    ).limit(1))
    if exists is not None:
        return None
    item = ContextItem(
        channel_id=task.channel_id, thread_id=task.thread_id,
        agent_id=task.assignee_agent_id, kind="decision",
        content=marker + summary[:1000], trust="high", pinned=False,
        source_message_ids_json=json.dumps(
            [task.source_message_id] if task.source_message_id else []
        ),
    )
    db.add(item)
    db.flush()
    return item
