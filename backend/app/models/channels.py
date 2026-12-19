"""Channel and channel-membership models."""

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin, utcnow


class Channel(IdMixin, CreatedAtMixin, Base):
    """A group room or a one-to-one DM shared by humans and agents."""

    __tablename__ = "channels"
    __table_args__ = (
        CheckConstraint("max_hops BETWEEN 1 AND 50", name="ck_channels_max_hops"),
        CheckConstraint("channel_type IN ('group', 'dm')", name="ck_channels_type"),
    )

    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    topic: Mapped[str] = mapped_column(Text, default="", nullable=False)
    channel_type: Mapped[str] = mapped_column(String(16), default="group", nullable=False)
    dm_agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), unique=True, nullable=True
    )
    default_agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    is_muted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    max_hops: Mapped[int] = mapped_column(Integer, default=6, nullable=False)


class ChannelMember(IdMixin, Base):
    """Agent membership and auto-reply switch for one channel."""

    __tablename__ = "channel_members"
    __table_args__ = (
        UniqueConstraint("channel_id", "agent_id", name="uq_channel_members_channel_agent"),
        CheckConstraint(
            "channel_role IN ('supervisor', 'member', 'reviewer', 'observer')",
            name="ck_channel_members_role",
        ),
        # At most one supervisor per channel, enforced in the DB as well
        # as in supervisor_service.designate_supervisor.
        Index(
            "ux_channel_members_one_supervisor", "channel_id", unique=True,
            sqlite_where=text("channel_role = 'supervisor'"),
        ),
    )

    channel_id: Mapped[int] = mapped_column(
        ForeignKey("channels.id", ondelete="CASCADE"), index=True, nullable=False
    )
    agent_id: Mapped[int] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    auto_reply: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    channel_role: Mapped[str] = mapped_column(String(16), default="member", nullable=False)
    meta_session_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_session_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_context_hash: Mapped[str | None] = mapped_column(String(160), nullable=True)
    last_read_message_id: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
