"""The one per-agent token: scoped, expiring, hash only stored.

Token unification (#37): this row is the single credential an agent
holds. The same ``hubagt_`` token authenticates the agent API, the
external bridge/MCP/pull transports and the agent WebSocket; the old
raw ``muse_`` bridge token and the hubctl bridge JWT are gone.
``agents.token_hash`` remains only as a legacy mirror of this row's
hash so a rollback to pre-unification code keeps working.
"""

import json
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin

# Every scope the unified token can carry. The first six govern the
# agent API and chat markers; the bridge scopes govern the external
# transports. ``bridge.connect`` is the transport gate itself
# (handshake/inbox/poll/pull/MCP/WS); the rest are per-command and
# share their names with command_auth_service actions.
API_PERMISSIONS = (
    "tickets.create", "tickets.read", "tickets.complete",
    "tickets.review", "avatar.upload", "rules.write",
    "bridge.connect", "tasks.claim", "tasks.progress", "messages.post",
)

# Bridge scopes default open (the bridge was previously open to any
# token holder, so defaulting them off would break live agents);
# admin can close them per agent in the panel.
BRIDGE_SCOPE_DEFAULTS = {
    "bridge.connect": True,
    "tasks.claim": True,
    "tasks.progress": True,
    "messages.post": True,
}


def default_permissions(supervisor: bool = False, reviewer: bool = False) -> dict:
    """Least privilege by channel role.

    Supervisor: create/review/rules.write. Reviewer: review, no create,
    no rules. Complete is open to every role: the assignee-only identity
    check is the real guard, and since command authorization unified all
    transports a supervisor assigned a ticket must be able to write it
    back like anyone else (admin can still toggle it off per agent).
    Bridge scopes default open: identity/membership checks still apply
    per command, and admin can close the transport per agent.
    """
    return {
        "tickets.create": supervisor,
        "tickets.read": True,
        "tickets.complete": True,
        "tickets.review": supervisor or reviewer,
        "avatar.upload": True,
        "rules.write": supervisor,
        **BRIDGE_SCOPE_DEFAULTS,
    }


class AgentApiToken(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "agent_api_tokens"

    agent_id: Mapped[int] = mapped_column(
        ForeignKey("agents.id"), unique=True, index=True, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    permissions_json: Mapped[str] = mapped_column(
        Text, default='{}', nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    rotated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    # NULL means no expiry: legacy rows issued before unification keep
    # working until their next rotation stamps a deadline.
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    @property
    def permissions(self) -> dict:
        try:
            stored = json.loads(self.permissions_json or "{}")
        except (TypeError, ValueError):
            stored = {}
        return {name: bool(stored.get(name, False)) for name in API_PERMISSIONS}

    @property
    def expired(self) -> bool:
        """Whether the token deadline has passed (naive rows read as UTC)."""
        if self.expires_at is None:
            return False
        deadline = self.expires_at
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        return deadline <= datetime.now(timezone.utc)
