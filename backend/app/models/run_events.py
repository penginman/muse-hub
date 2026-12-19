"""Append-only agent run lifecycle events (the state-machine audit trail)."""

from sqlalchemy import ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin


class AgentRunEvent(IdMixin, CreatedAtMixin, Base):
    """One immutable record of a run status transition."""

    __tablename__ = "agent_run_events"
    __table_args__ = (Index("ix_agent_run_events_run_id_id", "run_id", "id"),)

    run_id: Mapped[int] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False
    )
    from_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    to_status: Mapped[str] = mapped_column(String(24), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), default="system", nullable=False)
    detail_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
