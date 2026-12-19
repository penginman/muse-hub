"""Agent run and run-step models."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin


class AgentRun(IdMixin, CreatedAtMixin, Base):
    """One agent execution triggered by a specific message and agent pair."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        # One live run per (trigger, agent); terminal runs stay as history
        # and a retry/requeue creates a fresh run instead of reviving one.
        Index(
            "ux_agent_runs_trigger_agent_active",
            "trigger_message_id", "agent_id", unique=True,
            sqlite_where=text(
                "status IN ('queued', 'running', 'waiting_approval')"
            ),
        ),
        CheckConstraint(
            "trigger_type IN ('mention', 'router', 'discuss', 'task')",
            name="ck_agent_runs_trigger_type",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'waiting_approval', 'done', 'failed', 'cancelled', 'interrupted')",
            name="ck_agent_runs_status",
        ),
    )

    channel_id: Mapped[int] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), nullable=False
    )
    trigger_message_id: Mapped[int] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    agent_id: Mapped[int] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )
    trigger_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="queued", nullable=False)
    hop_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    interrupted_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True
    )
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentRunStep(IdMixin, CreatedAtMixin, Base):
    """A fine-grained progress entry inside an agent run."""

    __tablename__ = "agent_run_steps"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('context', 'progress', 'tool_call', 'message', 'error')",
            name="ck_agent_run_steps_kind",
        ),
        Index("ix_agent_run_steps_run_id_step_no", "run_id", "step_no"),
    )

    run_id: Mapped[int] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False
    )
    step_no: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    detail_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
