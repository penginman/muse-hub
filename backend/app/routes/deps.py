"""Authentication dependencies for protected routes."""

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.security import decode_access_token
from app.models import Agent, User

bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized() -> UnauthorizedError:
    return UnauthorizedError("未认证或登录凭证无效")


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Resolve the JWT bearer token into a live user row."""
    if credentials is None:
        raise _unauthorized()
    try:
        payload = decode_access_token(credentials.credentials)
    except jwt.PyJWTError as exc:
        raise _unauthorized() from exc
    try:
        user_id = int(payload.get("sub", ""))
    except (TypeError, ValueError) as exc:
        raise _unauthorized() from exc
    user = db.get(User, user_id)
    if user is None:
        raise _unauthorized()
    return user


def get_current_agent(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Agent:
    """Resolve the unified agent token for external bridge endpoints.

    Since token unification (#37) the one ``hubagt_`` token is the only
    external credential: the raw bridge token and hubctl bridge JWT
    no longer authenticate. A revoked/expired token, or one without
    the ``bridge.connect`` scope, closes every external transport
    (bridge, MCP, pull, soul proposals). Hub-dispatched internal runs
    do not pass through here; their commands are gated per action by
    command_auth_service.authorize instead.
    """
    if credentials is None:
        raise _unauthorized()
    from app.services import agent_api_service

    resolved = agent_api_service.resolve_token(db, credentials.credentials)
    if resolved is None:
        raise _unauthorized()
    agent, row = resolved
    scopes = agent_api_service.effective_permissions(db, row, agent)
    if not scopes.get("bridge.connect", False):
        raise ForbiddenError("权限白名单未开放 bridge.connect")
    # resolve_token already rejects revoked/expired; authorize() still
    # re-checks per command for internal paths.
    return agent


def require_admin(user: User = Depends(get_current_user)) -> User:
    """Allow only users with the admin role."""
    if user.role != "admin":
        raise ForbiddenError("需要管理员权限")
    return user
