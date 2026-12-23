"""Human approval and external-action interaction cards."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin


class InteractionRequest(IdMixin, CreatedAtMixin, Base):
    """A lightweight card that pauses an agent until a human responds."""

    __tablename__ = "interaction_requests"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('approval', 'external_action', 'muse_native_approval')",
            name="ck_interaction_requests_kind",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'continued', 'expired')",
            name="ck_interaction_requests_status",
        ),
        UniqueConstraint(
            "agent_id", "external_approval_id", name="uq_interaction_agent_external_approval"
        ),
        Index("ix_interaction_requests_agent_id_status", "agent_id", "status"),
        Index("ix_interaction_requests_task_id", "task_id"),
        Index("ix_interaction_requests_task_id_status", "task_id", "status"),
        Index("ix_interaction_requests_run_id", "run_id"),
        Index("ix_interaction_requests_thread_id", "thread_id"),
    )

    channel_id: Mapped[int] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[int] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True
    )
    # Plain integer like Task.thread_id / Message.thread_id: no FK so SQLite
    # never needs a table rebuild to add it.
    thread_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    agent_id: Mapped[int] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    external_approval_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    choices_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    action_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    decision_choice: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
