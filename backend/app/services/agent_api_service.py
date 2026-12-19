"""The unified per-agent token: issue/rotate/revoke, scopes, VM sync.

One ``hubagt_`` token per agent authenticates every external
transport (agent API, bridge, MCP, pull, agent WebSocket). The old
raw bridge token and hubctl bridge JWT were deleted in #37;
``agents.token_hash`` is kept only as a mirror of this row's hash so
rolling back to pre-unification code does not strand agents.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging_config import audit
from app.core.exceptions import AppError, NotFoundError
from app.models import API_PERMISSIONS, Agent, AgentApiToken
from app.models.agent_api import default_permissions
from app.models.base import utcnow
from app.services import supervisor_service

logger = logging.getLogger(__name__)
TOKEN_PREFIX = "hubagt_"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def get_token_row(db: Session, agent_id: int) -> AgentApiToken | None:
    return db.scalar(select(AgentApiToken).where(
        AgentApiToken.agent_id == agent_id))


def is_supervisor_anywhere(db: Session, agent: Agent) -> bool:
    """Canonical determination: designated supervisor of some channel."""
    return supervisor_service.is_supervisor_anywhere(db, agent)


def is_reviewer_anywhere(db: Session, agent: Agent) -> bool:
    return supervisor_service.is_reviewer_anywhere(db, agent)


def _stored_permissions(row: AgentApiToken) -> dict:
    try:
        stored = json.loads(row.permissions_json or "{}")
    except (TypeError, ValueError):
        stored = {}
    return stored if isinstance(stored, dict) else {}


def effective_permissions(db: Session, row: AgentApiToken, agent: Agent) -> dict:
    """Stored scopes over role defaults, computed fresh every time.

    Only explicit admin toggles are stored. A scope the row does not
    mention follows the agent's current channel role, so promotion to
    supervisor/reviewer (or demotion) takes effect without a rotate,
    and rows issued before a scope existed get its default. This is
    what lets create_agent issue the unified token before the agent
    has any channel role.
    """
    defaults = default_permissions(
        is_supervisor_anywhere(db, agent), is_reviewer_anywhere(db, agent))
    stored = _stored_permissions(row)
    return {name: bool(stored.get(name, defaults[name]))
            for name in API_PERMISSIONS}


def _panel_permissions(row: AgentApiToken, supervisor: bool,
                       reviewer: bool) -> dict:
    """Effective scopes for the panel: stored toggles over role defaults."""
    defaults = default_permissions(supervisor, reviewer)
    stored = _stored_permissions(row)
    return {name: bool(stored.get(name, defaults[name]))
            for name in API_PERMISSIONS}


def panel_dict(row: AgentApiToken | None, supervisor: bool = False,
               reviewer: bool = False) -> dict:
    """Admin panel view: masked hash only, never the plaintext token."""
    if row is None:
        return {
            "exists": False, "token_hash_masked": None,
            "permissions": default_permissions(supervisor, reviewer),
            "last_used_at": None,
            "created_at": None, "rotated_at": None, "revoked": False,
            "expires_at": None, "expired": False,
        }
    return {
        "exists": True,
        "token_hash_masked": f"{row.token_hash[:8]}…{row.token_hash[-4:]}",
        "permissions": _panel_permissions(row, supervisor, reviewer),
        "last_used_at": row.last_used_at,
        "created_at": row.created_at,
        "rotated_at": row.rotated_at,
        "revoked": row.revoked,
        "expires_at": row.expires_at,
        "expired": row.expired,
    }


def _expiry():
    """Deadline for a freshly issued token; None when TTL is disabled."""
    if settings.agent_token_ttl_days <= 0:
        return None
    return utcnow() + timedelta(days=settings.agent_token_ttl_days)


def stage_token(db: Session, agent: Agent) -> tuple[str, AgentApiToken]:
    """Stage a fresh unified token on the session; caller commits.

    Rotation is also the migration path for pre-unification agents:
    the new token replaces whatever credential they held, the legacy
    ``agents.token_hash`` mirror follows it, and an expiry is stamped.
    """
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    row = get_token_row(db, agent.id)
    if row is None:
        # No stored toggles: every scope follows role defaults until
        # admin explicitly flips one in the panel.
        row = AgentApiToken(
            agent_id=agent.id, token_hash=_hash(token),
            permissions_json="{}")
        db.add(row)
    else:
        row.token_hash = _hash(token)
        row.rotated_at = utcnow()
    row.revoked = False
    row.expires_at = _expiry()
    agent.token_hash = row.token_hash
    return token, row


def rotate_token(db: Session, agent: Agent) -> tuple[str, AgentApiToken]:
    """Issue a fresh token (plaintext returned once) and sync it to the VM."""
    token, row = stage_token(db, agent)
    db.commit()
    db.refresh(row)
    audit("agent_api.token_rotated", actor="admin", agent_id=agent.id,
          agent_handle=agent.handle)
    sync_vm_config(agent, token)
    return token, row


def revoke_token(db: Session, agent: Agent) -> AgentApiToken | None:
    row = get_token_row(db, agent.id)
    if row is not None:
        row.revoked = True
        db.commit()
        db.refresh(row)
        audit("agent_api.token_revoked", actor="admin", agent_id=agent.id,
              agent_handle=agent.handle)
        _clear_vm_config(agent)
    return row


def set_permissions(db: Session, agent: Agent, permissions: dict) -> AgentApiToken:
    row = get_token_row(db, agent.id)
    if row is None:
        raise NotFoundError("该智能体还没有 API 令牌，请先轮换生成")
    stored = _stored_permissions(row)
    for name, enabled in (permissions or {}).items():
        if name in API_PERMISSIONS:
            stored[name] = bool(enabled)
    row.permissions_json = json.dumps(stored)
    db.commit()
    db.refresh(row)
    audit("agent_api.permissions_changed", actor="admin", agent_id=agent.id,
          agent_handle=agent.handle,
          permissions={k: bool(v) for k, v in (permissions or {}).items()
                       if k in API_PERMISSIONS})
    return row


def resolve_token(db: Session, token: str) -> tuple[Agent, AgentApiToken] | None:
    """Resolve a presented unified token, or None when it does not hold.

    Revoked and expired tokens do not resolve on any transport. The
    caller decides how to report the failure (401 vs WS close).
    """
    if not token or not token.startswith(TOKEN_PREFIX):
        return None
    row = db.scalar(select(AgentApiToken).where(
        AgentApiToken.token_hash == _hash(token)))
    if row is None or row.revoked or row.expired:
        return None
    agent = db.get(Agent, row.agent_id)
    if agent is None:
        return None
    return agent, row


def authenticate(db: Session, authorization: str | None) -> tuple[Agent, AgentApiToken]:
    """Resolve a Bearer hubagt_ token to its agent; 401 on failure."""
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token.startswith(TOKEN_PREFIX):
        raise AppError("缺少智能体 API 令牌", status_code=401)
    resolved = resolve_token(db, token)
    if resolved is None:
        row = db.scalar(select(AgentApiToken).where(
            AgentApiToken.token_hash == _hash(token)))
        if row is not None and row.expired and not row.revoked:
            raise AppError("令牌已过期，请管理员轮换", status_code=401)
        raise AppError("令牌无效或已吊销", status_code=401)
    agent, row = resolved
    row.last_used_at = utcnow()
    db.commit()
    return agent, row


def _clear_vm_config(agent: Agent) -> None:
    """Remove hub-api.json from the VM on revoke, best-effort.

    The token is already dead server-side; this just stops a stale
    plaintext copy lingering in the VM workspace.
    """
    if agent.transport != "muse_direct":
        return
    try:
        from app.services import muse_direct_client

        muse_direct_client.delete_workspace_file(agent, "workspace/hub-api.json")
    except Exception:  # noqa: BLE001 - revoke must not fail on VM cleanup
        logger.warning("hub-api config clear failed for @%s", agent.handle,
                       exc_info=True)


def sync_vm_config(agent: Agent, token: str) -> None:
    """Write hub-api.json (base URL + token) into the agent VM, best-effort."""
    if agent.transport != "muse_direct":
        return
    try:
        from app.services import muse_direct_client

        payload = json.dumps({
            "base_url": settings.public_base_url.rstrip("/"),
            "token": token,
            "handle": agent.handle,
        }, ensure_ascii=False).encode()
        muse_direct_client.upload_workspace_bytes(
            agent, "hub-api.json", payload, subdir="workspace")
    except Exception:  # noqa: BLE001 - panel rotate must not fail on VM sync
        logger.warning("hub-api config sync failed for @%s", agent.handle,
                       exc_info=True)
