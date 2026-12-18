"""Channel message model."""

import json

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin


def normalize_reactions(value) -> list[dict]:
    """Normalize stored reactions to [{emoji, by, agent_id}] entries.

    Legacy rows stored a plain string list (["👍"]); those read back as
    entries with unknown source (by="", agent_id=None). Duplicate
    (emoji, by, agent_id) triples collapse, order is preserved, and the
    same emoji from different people stays as separate entries.
    """
    if not isinstance(value, list):
        return []
    normalized: list[dict] = []
    seen: set[tuple] = set()
    for item in value:
        if isinstance(item, str):
            entry = {"emoji": item.strip(), "by": "", "agent_id": None}
        elif isinstance(item, dict):
            emoji = str(item.get("emoji") or "").strip()
            by = str(item.get("by") or "").strip()
            raw_agent_id = item.get("agent_id")
            agent_id = raw_agent_id if isinstance(raw_agent_id, int) else None
            entry = {"emoji": emoji, "by": by, "agent_id": agent_id}
        else:
            continue
        if not entry["emoji"]:
            continue
        key = (entry["emoji"], entry["by"], entry["agent_id"])
        if key in seen:
            continue
        seen.add(key)
        normalized.append(entry)
    return normalized


class Message(IdMixin, CreatedAtMixin, Base):
    """A chat, task card, progress note or system notice in a channel."""

    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("sender_type IN ('human', 'agent', 'system')", name="ck_messages_sender_type"),
        CheckConstraint(
            "msg_type IN ('chat', 'task_card', 'progress', 'approval', 'system', 'secret_receipt')",
            name="ck_messages_msg_type",
        ),
        Index("ix_messages_channel_id_id", "channel_id", "id"),
    )

    channel_id: Mapped[int] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), nullable=False
    )
    thread_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    sender_type: Mapped[str] = mapped_column(String(16), nullable=False)
    sender_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sender_name: Mapped[str] = mapped_column(String(64), nullable=False)
    msg_type: Mapped[str] = mapped_column(String(16), default="chat", nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    mentions_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    meta_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    hop_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    @property
    def mentions(self) -> list[str]:
        """Decode mentions_json for response DTOs."""
        try:
            value = json.loads(self.mentions_json or "[]")
        except (TypeError, ValueError):
            return []
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []

    @property
    def meta(self) -> dict:
        """Decode structured metadata (choices, attachments, receipts) for DTOs."""
        try:
            value = json.loads(self.meta_json or "{}")
        except (TypeError, ValueError):
            return {}
        if not isinstance(value, dict):
            return {}
        if "reactions" in value:
            value = {**value, "reactions": normalize_reactions(value.get("reactions"))}
        return value
