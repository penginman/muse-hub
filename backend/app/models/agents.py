"""Agent registry model."""

import json
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin

TRANSPORT_VALUES = "('hosted', 'muse_direct', 'external_mcp', 'external_poll', 'external_ws')"
STATUS_VALUES = (
    "('pending_handshake', 'idle', 'thinking', 'working', 'discussing', "
    "'waiting_human', 'auth_expired', 'offline')"
)


class Agent(IdMixin, CreatedAtMixin, Base):
    """A hosted or external Muse agent addressable through @handle."""

    __tablename__ = "agents"
    __table_args__ = (
        CheckConstraint(f"transport IN {TRANSPORT_VALUES}", name="ck_agents_transport"),
        CheckConstraint(f"status IN {STATUS_VALUES}", name="ck_agents_status"),
        CheckConstraint("approval_policy IN ('manual', 'yolo')", name="ck_agents_approval_policy"),
        CheckConstraint("progress BETWEEN 0 AND 100", name="ck_agents_progress"),
    )

    handle: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="member", nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    transport: Mapped[str] = mapped_column(String(24), default="hosted", nullable=False)
    model_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    llm_base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    llm_api_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    capabilities_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    muse_cookie_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    muse_proxy_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    muse_session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    session_mode: Mapped[str] = mapped_column(String(16), default="side_chat", nullable=False)
    proactive_target: Mapped[str] = mapped_column(String(16), default="dm", nullable=False)
    proactive_channel_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approval_policy: Mapped[str] = mapped_column(String(16), default="manual", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="idle", nullable=False)
    handshaked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    client_meta_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    cookie_refresh_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    current_task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The run this agent is executing right now (running/waiting_approval);
    # maintained only by run_service.transition, cleared only by its owner.
    current_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True
    )
    current_step: Mapped[str | None] = mapped_column(String(255), nullable=True)
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_seen_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    persona_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    identity_vibe: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    quota_percent_used: Mapped[float | None] = mapped_column(Float, nullable=True)
    quota_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    quota_topup_balance: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quota_resets_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quota_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    custom_avatar_file_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    custom_avatar_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    @property
    def hub_avatar_url(self) -> str | None:
        """Cache-busted Hub avatar URL, or None when using the native avatar."""
        if not self.custom_avatar_file_id:
            return None
        stamp = (
            int(self.custom_avatar_updated_at.timestamp() * 1000)
            if self.custom_avatar_updated_at else 0
        )
        # Millisecond stamp + file id: same-second swaps never serve stale.
        return f"/api/agents/{self.id}/hub-avatar?v={stamp}-{self.custom_avatar_file_id[:8]}"

    @property
    def custom_avatar_url(self) -> str | None:
        """Alias of hub_avatar_url kept for older payloads."""
        return self.hub_avatar_url

    @property
    def capabilities(self) -> list[str]:
        """Decode capabilities_json into a list for response DTOs."""
        try:
            value = json.loads(self.capabilities_json or "[]")
        except (TypeError, ValueError):
            return []
        return value if isinstance(value, list) else []

    @property
    def has_muse_cookie(self) -> bool:
        """Expose only whether a Muse cookie exists, never the ciphertext."""
        return bool(self.muse_cookie_enc)

    @property
    def has_llm_api_key(self) -> bool:
        """Expose only whether an OpenAI-compatible key exists."""
        return bool(self.llm_api_key_enc)
