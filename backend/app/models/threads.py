"""Thread and agent-session binding models.

A channel is the long-lived room. A thread is one focused discussion inside
it, optionally attached to a task. An agent session binding records which
Muse conversation serves one agent for one scope (channel, thread or task),
so execution context no longer has to live on the channel membership row.
"""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin, utcnow


class Thread(IdMixin, CreatedAtMixin, Base):
    """One focused discussion inside a channel, optionally bound to a task."""

    __tablename__ = "threads"
    __table_args__ = (
        CheckConstraint("status IN ('open', 'resolved', 'archived')", name="ck_threads_status"),
        Index("ix_threads_channel_id_status", "channel_id", "status"),
    )

    channel_id: Mapped[int] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), index=True, nullable=False
    )
    root_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), index=True, nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="open", nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), default="system", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class AgentSessionBinding(IdMixin, CreatedAtMixin, Base):
    """Which Muse conversation serves one agent for one channel/thread/task scope."""

    __tablename__ = "agent_session_bindings"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('channel', 'thread', 'task')", name="ck_session_bindings_scope"
        ),
        UniqueConstraint(
            "agent_id", "scope_type", "scope_id", name="uq_session_bindings_agent_scope"
        ),
        Index("ix_session_bindings_channel_agent", "channel_id", "agent_id"),
    )

    agent_id: Mapped[int] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    channel_id: Mapped[int] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), index=True, nullable=False
    )
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[int] = mapped_column(Integer, nullable=False)
    meta_session_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_session_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_context_hash: Mapped[str | None] = mapped_column(String(160), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
