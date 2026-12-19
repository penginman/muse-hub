"""Per-agent API token with a permission whitelist (hash only stored)."""

import json
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin

API_PERMISSIONS = (
    "tickets.create", "tickets.read", "tickets.complete",
    "tickets.review", "avatar.upload", "rules.write",
)


def default_permissions(supervisor: bool = False, reviewer: bool = False) -> dict:
    """Least privilege by channel role.

    Supervisor: create/review/rules.write. Reviewer: review plus complete
    (their own review tickets), no create, no rules. Member: complete.
    """
    return {
        "tickets.create": supervisor,
        "tickets.read": True,
        "tickets.complete": not supervisor,
        "tickets.review": supervisor or reviewer,
        "avatar.upload": True,
        "rules.write": supervisor,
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
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    @property
    def permissions(self) -> dict:
        try:
            stored = json.loads(self.permissions_json or "{}")
        except (TypeError, ValueError):
            stored = {}
        return {name: bool(stored.get(name, False)) for name in API_PERMISSIONS}
