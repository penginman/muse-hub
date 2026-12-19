"""Task board model."""

import json
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin, utcnow


class Task(IdMixin, CreatedAtMixin, Base):
    """A unit of work dispatched to an agent, guarded by lease and CAS status."""

    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'waiting_human', 'rejected', 'done', 'failed', 'cancelled')",
            name="ck_tasks_status",
        ),
        CheckConstraint(
            "priority IN ('low', 'normal', 'high', 'urgent')", name="ck_tasks_priority"
        ),
        CheckConstraint("progress BETWEEN 0 AND 100", name="ck_tasks_progress"),
        Index("ix_tasks_channel_id_status", "channel_id", "status"),
        Index(
            "ux_tasks_idempotency", "channel_id", "created_by", "idempotency_key",
            unique=True, sqlite_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    channel_id: Mapped[int] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), nullable=False
    )
    thread_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    source_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    parent_task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    depends_on_task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), index=True, nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    instruction: Mapped[str] = mapped_column(Text, nullable=False)
    expected_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    acceptance_criteria_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    review_mode: Mapped[str] = mapped_column(String(16), default="auto", nullable=False)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    artifacts_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    required_tags_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    assignee_agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), index=True, nullable=True
    )
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    priority: Mapped[str] = mapped_column(String(16), default="normal", nullable=False)
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    current_step: Mapped[str | None] = mapped_column(String(255), nullable=True)
    result_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    checkpoint_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lease_token: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by: Mapped[str] = mapped_column(String(64), default="system", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    @property
    def acceptance_criteria(self) -> list[str]:
        """Decode acceptance_criteria_json for response DTOs."""
        try:
            value = json.loads(self.acceptance_criteria_json or "[]")
        except (TypeError, ValueError):
            return []
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []

    @property
    def required_tags(self) -> list[str]:
        """Decode required_tags_json for response DTOs."""
        try:
            value = json.loads(self.required_tags_json or "[]")
        except (TypeError, ValueError):
            return []
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []

    @property
    def artifacts(self) -> list[dict]:
        """Decode artifacts_json into at most 20 normalized artifact entries."""
        try:
            value = json.loads(self.artifacts_json or "[]")
        except (TypeError, ValueError):
            return []
        if not isinstance(value, list):
            return []
        return [
            {
                "name": str(item.get("name", ""))[:120],
                "url": str(item.get("url", ""))[:500],
                "kind": str(item.get("kind", "file"))[:24],
            }
            for item in value[:20]
            if isinstance(item, dict)
        ]
