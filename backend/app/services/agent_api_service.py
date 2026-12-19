"""Agent API tokens: issue/rotate/revoke, whitelist checks, VM config sync."""

from __future__ import annotations

import hashlib
import json
import logging
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging_config import audit
from app.core.exceptions import AppError, ForbiddenError, NotFoundError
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


def backfill_permission_defaults(db: Session, row: AgentApiToken, agent: Agent) -> None:
    """Give pre-rules.write tokens the role default (supervisor on, member off).

    Only a missing key is filled; an explicit admin toggle is never undone.
    """
    stored = _stored_permissions(row)
    if "rules.write" in stored:
        return
    stored["rules.write"] = is_supervisor_anywhere(db, agent)
    row.permissions_json = json.dumps(stored)
    db.commit()


def panel_dict(row: AgentApiToken | None, supervisor: bool = False,
               reviewer: bool = False) -> dict:
    """Admin panel view: masked hash only, never the plaintext token."""
    if row is None:
        return {
            "exists": False, "token_hash_masked": None,
            "permissions": default_permissions(supervisor, reviewer),
            "last_used_at": None,
            "created_at": None, "rotated_at": None, "revoked": False,
        }
    permissions = row.permissions
    if "rules.write" not in _stored_permissions(row):
        permissions["rules.write"] = supervisor
    return {
        "exists": True,
        "token_hash_masked": f"{row.token_hash[:8]}…{row.token_hash[-4:]}",
        "permissions": permissions,
        "last_used_at": row.last_used_at,
        "created_at": row.created_at,
        "rotated_at": row.rotated_at,
        "revoked": row.revoked,
    }


def rotate_token(db: Session, agent: Agent) -> tuple[str, AgentApiToken]:
    """Issue a fresh token (plaintext returned once) and sync it to the VM."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    row = get_token_row(db, agent.id)
    if row is None:
        row = AgentApiToken(
            agent_id=agent.id, token_hash=_hash(token),
            permissions_json=json.dumps(default_permissions(
                is_supervisor_anywhere(db, agent),
                is_reviewer_anywhere(db, agent))))
        db.add(row)
    else:
        row.token_hash = _hash(token)
        row.rotated_at = utcnow()
        stored = _stored_permissions(row)
        if "rules.write" not in stored:
            stored["rules.write"] = is_supervisor_anywhere(db, agent)
            row.permissions_json = json.dumps(stored)
    row.revoked = False
    db.commit()
    db.refresh(row)
    audit("agent_api.token_rotated", actor="admin", agent_id=agent.id,
          agent_handle=agent.handle)
    _sync_vm_config(agent, token)
    return token, row


def revoke_token(db: Session, agent: Agent) -> AgentApiToken | None:
    row = get_token_row(db, agent.id)
    if row is not None:
        row.revoked = True
        db.commit()
        db.refresh(row)
        audit("agent_api.token_revoked", actor="admin", agent_id=agent.id,
              agent_handle=agent.handle)
    return row


def set_permissions(db: Session, agent: Agent, permissions: dict) -> AgentApiToken:
    row = get_token_row(db, agent.id)
    if row is None:
        raise NotFoundError("该智能体还没有 API 令牌，请先轮换生成")
    backfill_permission_defaults(db, row, agent)
    merged = row.permissions
    for name, enabled in (permissions or {}).items():
        if name in API_PERMISSIONS:
            merged[name] = bool(enabled)
    row.permissions_json = json.dumps(merged)
    db.commit()
    db.refresh(row)
    audit("agent_api.permissions_changed", actor="admin", agent_id=agent.id,
          agent_handle=agent.handle,
          permissions={k: bool(v) for k, v in (permissions or {}).items()
                       if k in API_PERMISSIONS})
    return row


def authenticate(db: Session, authorization: str | None) -> tuple[Agent, AgentApiToken]:
    """Resolve a Bearer hubagt_ token to its agent; 401/403 on failure."""
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token.startswith(TOKEN_PREFIX):
        raise AppError("缺少智能体 API 令牌", status_code=401)
    row = db.scalar(select(AgentApiToken).where(
        AgentApiToken.token_hash == _hash(token)))
    if row is None or row.revoked:
        raise AppError("令牌无效或已吊销", status_code=401)
    agent = db.get(Agent, row.agent_id)
    if agent is None:
        raise AppError("令牌对应的智能体不存在", status_code=401)
    backfill_permission_defaults(db, row, agent)
    row.last_used_at = utcnow()
    db.commit()
    return agent, row


def require_permission(row: AgentApiToken, permission: str) -> None:
    if not row.permissions.get(permission, False):
        raise ForbiddenError(f"权限白名单未开放 {permission}")


def _sync_vm_config(agent: Agent, token: str) -> None:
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
