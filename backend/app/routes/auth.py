"""Login and current-user endpoints with lightweight brute-force protection."""

import ipaddress
import time
from collections import defaultdict
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.core.exceptions import AppError, ForbiddenError, UnauthorizedError
from app.core.logging_config import audit
from app.core.security import create_access_token, hash_password, verify_password
from app.models import User
from app.routes.deps import get_current_user
from app.schemas.auth import ChangePasswordRequest, LoginData, LoginOptionsOut, LoginRequest, UserOut
from app.schemas.common import Data
from app.services import ticket_service

router = APIRouter(prefix="/api/auth", tags=["auth"])
LOGIN_WINDOW_SECONDS = 60.0
LOGIN_MAX_FAILURES = 10
USER_MAX_FAILURES = 20
_MAX_RATE_KEYS = 2048
_login_failures: dict[str, list[float]] = defaultdict(list)
_user_failures: dict[str, list[float]] = defaultdict(list)


def _is_trusted_proxy(host: str) -> bool:
    if host in ("testclient", "localhost", "127.0.0.1", "::1"):
        return True
    try:
        addr = ipaddress.ip_address(host)
        return addr.is_loopback or addr.is_private
    except ValueError:
        return False


def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if not _is_trusted_proxy(peer):
        return peer
    raw = request.headers.get("x-forwarded-for", "")
    hops = [item.strip() for item in raw.split(",") if item.strip()]
    for hop in reversed(hops):
        if not _is_trusted_proxy(hop):
            return hop
    return hops[0] if hops else peer


def _prune_bucket(store: dict[str, list[float]], key: str, now: float) -> list[float]:
    if len(store) > _MAX_RATE_KEYS:
        stale = [k for k, vals in store.items() if not vals or now - vals[-1] >= LOGIN_WINDOW_SECONDS]
        for k in stale:
            store.pop(k, None)
        while len(store) > _MAX_RATE_KEYS:
            store.pop(next(iter(store)), None)
    recent = [ts for ts in store.get(key, ()) if now - ts < LOGIN_WINDOW_SECONDS]
    if recent:
        store[key] = recent
    else:
        store.pop(key, None)
    return recent


_PROXY_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))


def _is_proxy_hop(host: str) -> bool:
    """Loopback/RFC1918/ULA hops may be our reverse proxy; nothing else.

    Deliberately narrower than ip.is_private, which also covers
    documentation and other non-routable ranges.
    """
    if host in ("testclient", "localhost"):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return addr.is_loopback or any(addr in net for net in _PROXY_NETWORKS)


def _passwordless_client_is_loopback(request: Request) -> bool:
    """True only when the effective client is on this machine.

    Behind the reverse proxy every peer looks local, so a forwarded
    public client must still be refused; conversely a spoofed
    X-Forwarded-For from a non-loopback peer must not fake locality,
    so an all-trusted forwarded chain falls back to the peer itself.
    """
    peer = request.client.host if request.client else "unknown"
    if not _is_proxy_hop(peer):
        effective = peer
    else:
        raw = request.headers.get("x-forwarded-for", "")
        hops = [item.strip() for item in raw.split(",") if item.strip()]
        effective = peer
        for hop in reversed(hops):
            if not _is_proxy_hop(hop):
                effective = hop
                break
    if effective in ("testclient", "localhost"):
        return True
    try:
        return ipaddress.ip_address(effective).is_loopback
    except ValueError:
        return False


def _check_login_rate(ip: str, username: str = "") -> None:
    now = time.monotonic()
    ip_recent = _prune_bucket(_login_failures, ip, now)
    user_key = username.strip().lower()
    user_recent = _prune_bucket(_user_failures, user_key, now) if user_key else []
    if len(ip_recent) >= LOGIN_MAX_FAILURES or len(user_recent) >= USER_MAX_FAILURES:
        raise HTTPException(status_code=429, detail="登录失败次数过多，请 1 分钟后再试")


@router.get("/login-options", response_model=Data[LoginOptionsOut])
def login_options(request: Request) -> dict:
    """Report passwordless login only where it would actually be allowed."""
    allowed = settings.enable_passwordless_login and _passwordless_client_is_loopback(request)
    return {"data": LoginOptionsOut(passwordless=allowed)}


@router.post("/passwordless-login", response_model=Data[LoginData])
def passwordless_login(request: Request, db: Session = Depends(get_db)) -> dict:
    """Issue the admin token without a password, loopback clients only."""
    if not settings.enable_passwordless_login:
        raise ForbiddenError("免密登录未开启")
    if not _passwordless_client_is_loopback(request):
        raise ForbiddenError("免密登录仅限本机访问")
    user = db.scalar(select(User).where(User.username == settings.admin_username))
    if user is None:
        raise UnauthorizedError("管理员账号不存在")
    audit("auth.passwordless_login", actor=user.username)
    token = create_access_token(str(user.id), user.role)
    data = LoginData(access_token=token, user=UserOut.model_validate(user))
    return {"data": data}


@router.post("/login", response_model=Data[LoginData])
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    """Verify credentials and issue a JWT access token."""
    ip = _client_ip(request)
    user_key = payload.username.strip().lower()
    _check_login_rate(ip, user_key)
    user = db.scalar(select(User).where(User.username == payload.username))
    if user is None or not verify_password(payload.password, user.password_hash):
        now = time.monotonic()
        _login_failures[ip].append(now)
        if user_key:
            _user_failures[user_key].append(now)
        audit("auth.login_failed", actor=user_key or "unknown", client_ip=ip)
        raise UnauthorizedError("用户名或密码错误")
    _login_failures.pop(ip, None)
    if user_key:
        _user_failures.pop(user_key, None)
    audit("auth.login", actor=user.username, client_ip=ip)
    token = create_access_token(str(user.id), user.role)
    data = LoginData(access_token=token, user=UserOut.model_validate(user))
    return {"data": data}


class TicketRequest(BaseModel):
    purpose: Literal["ws", "download"] = "ws"


@router.post("/ticket", response_model=Data[dict])
def create_ticket(payload: TicketRequest, current_user: User = Depends(get_current_user)) -> dict:
    """Issue a short-lived scoped ticket so URLs never carry long-lived admin JWTs."""
    ttl = (ticket_service.DOWNLOAD_TTL_SECONDS if payload.purpose == "download"
           else ticket_service.DEFAULT_TTL_SECONDS)
    ticket = ticket_service.issue_ticket(
        current_user.id, current_user.role, payload.purpose, ttl_seconds=ttl)
    return {"data": {"ticket": ticket, "purpose": payload.purpose,
                     "expires_in_seconds": int(ttl)}}


@router.get("/me", response_model=Data[UserOut])
def me(current_user: User = Depends(get_current_user)) -> dict:
    """Return the authenticated user's public profile."""
    return {"data": UserOut.model_validate(current_user)}


@router.post("/change-password", response_model=Data[dict])
def change_password(payload: ChangePasswordRequest, db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_user)) -> dict:
    """Change the signed-in user's password after verifying the old one."""
    if not verify_password(payload.old_password, current_user.password_hash):
        raise AppError("旧密码不正确")
    current_user.password_hash = hash_password(payload.new_password)
    db.commit()
    audit("auth.password_changed", actor=current_user.username)
    return {"data": {"changed": True}}
