"""Read markers for @admin mentions (the human owner's inbox)."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, utcnow


class AdminMentionRead(IdMixin, Base):
    """One row per @admin message the admin has opened from the inbox."""

    __tablename__ = "admin_mention_reads"
    __table_args__ = (
        UniqueConstraint("message_id", name="uq_admin_mention_reads_message_id"),
    )

    message_id: Mapped[int] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel_id: Mapped[int] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    read_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
