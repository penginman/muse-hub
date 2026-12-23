"""Gateway session, proxy isolation and warm-pool transport for Meta Muse."""

import contextlib
import os
import re
import threading
import time
from typing import Any, Iterator

from app.core.config import settings
from app.core.security import decrypt_secret
from app.services.error_text import _friendly_error
from app.services.muse_direct.constants import GW_TTL_SECONDS, NO_PROXY_KEYS, PROXY_KEYS
from app.services.muse_direct.cookies import normalize_cookies
from app.services.muse_direct.errors import (
    MuseAuthError,
    MuseChallengeError,
    MuseDirectError,
    MuseRateLimitError,
    MuseTimeoutError,
)
from app.services.muse_direct.state import _GW_POOL, _POOL_LOCK, PROXY_LOCK


_CLOSED_ERROR_NAMES = {"WebSocketClosed", "WebSocketError", "WebSocketProtocolError"}


def _is_connection_closed(error: BaseException) -> bool:
    """Detect a dead pooled socket across direct and translated exceptions."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if type(current).__name__ in _CLOSED_ERROR_NAMES:
            return True
        current = current.__cause__ or current.__context__
    return False


def _gateway_closed(gateway: Any) -> bool:
    """Check the websocket flag when a Gateway exposes one."""
    ws = getattr(gateway, "ws", None)
    return bool(getattr(ws, "closed", False) or getattr(gateway, "closed", False))


@contextlib.contextmanager
def _proxy_environment(proxy: str) -> Iterator[None]:
    """Temporarily isolate proxy variables so accounts never share an IP."""
    with PROXY_LOCK:
        previous = {key: os.environ.get(key) for key in (*PROXY_KEYS, *NO_PROXY_KEYS)}
        try:
            for key in PROXY_KEYS:
                if proxy:
                    os.environ[key] = proxy
                else:
                    os.environ.pop(key, None)
            for key in NO_PROXY_KEYS:
                os.environ.pop(key, None)
            yield
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

_CHALLENGE_MARKERS = (
    "<!doctype html", "<html", "<head", "cloudflare", "just a moment",
    "cf-ray", "cf-chl", "cf-mitigated", "challenge-platform", "/cdn-cgi/",
    "turnstile", "verify you are human", "captcha-delivery", "attention required",
)
_STATUS_RE = re.compile(r"\b(?:auth/check|hatch/token|api/session)\s*->\s*(\d{3})\b", re.I)
_HTTP_STATUS_RE = re.compile(r"\bHTTP (\d{3})\b", re.I)


def _chain_items(error: BaseException):
    seen: set[int] = set()
    cur: BaseException | None = error
    while cur is not None and id(cur) not in seen and len(seen) < 8:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ or cur.__context__


def classify_muse_error(error: BaseException) -> str:
    """Classify transport failures into auth/rate_limited/upstream_error/challenge.

    Only explicit 401 or explicit Muse login-refusal templates map to "auth".
    429/5xx go to transient buckets; bare 403 and HTML challenge pages never
    mark auth_expired.
    """
    if isinstance(error, MuseAuthError):
        return "auth"
    if isinstance(error, MuseRateLimitError):
        return "rate_limited"
    if isinstance(error, MuseChallengeError):
        return "challenge"
    if isinstance(error, MuseTimeoutError):
        return "upstream_error"
    if isinstance(error, MuseDirectError):
        return "upstream_error"

    items = list(_chain_items(error))
    msg = str(error or "")
    low = msg.lower()
    status: int | None = None
    has_gw_err = False
    for item in items:
        if type(item).__name__ == "GatewayError":
            has_gw_err = True
            st = getattr(item, "status", None)
            if isinstance(st, int):
                status = st
                break
        st = getattr(item, "status", None)
        if isinstance(st, int) and st != 200:
            status = st
            break
    if status is None:
        m = _STATUS_RE.search(msg) or _HTTP_STATUS_RE.search(msg)
        if m:
            status = int(m.group(1))

    # Explicit login-refusal templates (win over 403 / fallback rules)
    if (
        "your muse.ai login was refused" in low
        or "auth/check returned no " in low
        or "hatch/token returned no " in low
        or "could not parse cookies file" in low
        or ("no cookies at " in low)
        or ("cookies file " in low and " is empty" in low)
    ):
        return "auth"

    is_challenge_text = any(marker in low for marker in _CHALLENGE_MARKERS)

    if status is not None:
        if status == 401:
            return "auth"
        if status == 429:
            return "rate_limited"
        if 500 <= status < 600 or (status == -1 and has_gw_err):
            return "upstream_error"
        if status == 403:
            return "challenge"
        return "challenge" if is_challenge_text else "upstream_error"

    if "api/session returned non-json" in low:
        return "challenge" if is_challenge_text else "upstream_error"
    if is_challenge_text:
        return "challenge"
    if any(type(item).__name__ == "AuthError" for item in items):
        return "auth"
    return "upstream_error"


def _is_auth_error(error: Exception) -> bool:
    """Recognize only genuine credential-expiry failures across muse-cli versions."""
    return classify_muse_error(error) == "auth"

def _translate(error: Exception) -> None:
    """Convert muse-cli exceptions into the small bridge error surface."""
    if isinstance(error, MuseDirectError):
        raise error
    kind = classify_muse_error(error)
    if kind == "auth":
        raise MuseAuthError("Muse 登录已失效，请更新 Cookie") from error
    if kind == "rate_limited":
        raise MuseRateLimitError("Meta 服务限流（HTTP 429），请稍后重试") from error
    if kind == "challenge":
        raise MuseChallengeError("Meta 网关返回验证挑战或拒绝页面，登录态保留、稍后重试") from error
    raise MuseDirectError(f"Meta Muse 通信失败：{_friendly_error(error)}") from error

def _open_gateway(cookies: str, proxy: str) -> Any:
    """Create one fresh authenticated muse-cli Gateway under the account proxy."""
    with _proxy_environment(proxy):
        from muse_cli.gateway import Gateway

        return Gateway(cookies)

def _acquire_pooled(key: tuple, cookies: str, proxy: str) -> tuple[threading.Lock, Any]:
    """Return a warm Gateway for key or open a fresh one when missing/expired."""
    now = time.time()
    with _POOL_LOCK:
        entry = _GW_POOL.get(key)
        if entry is not None and (now - entry[2]) < GW_TTL_SECONDS and not _gateway_closed(entry[1]):
            return entry[0], entry[1]
        if entry is not None:
            _GW_POOL.pop(key, None)
            with contextlib.suppress(Exception):
                entry[1].close()
    gw = _open_gateway(cookies, proxy)
    lock = threading.Lock()
    with _POOL_LOCK:
        _GW_POOL[key] = (lock, gw, time.time())
    return lock, gw

def _evict_pooled(key: tuple) -> None:
    """Drop and close a broken cached Gateway."""
    with _POOL_LOCK:
        entry = _GW_POOL.pop(key, None)
    if entry is not None:
        with contextlib.suppress(Exception):
            entry[1].close()

def clear_gateway_pool() -> int:
    """Close idle cached Gateways safely without interrupting in-flight libcurl calls."""
    with _POOL_LOCK:
        entries = list(_GW_POOL.values())
        _GW_POOL.clear()
    for lock, gateway, _created in entries:
        if lock.acquire(timeout=2.0):
            try:
                with contextlib.suppress(Exception):
                    gateway.close()
            finally:
                lock.release()
    return len(entries)

def _default_proxy() -> str:
    """Read the hot-reloaded DB proxy without making client imports cyclic."""
    try:
        from app.services import notification_service

        return notification_service.get_default_proxy()
    except Exception:  # noqa: BLE001 - proxy lookup is optional
        return ""

@contextlib.contextmanager
def _session(agent, slot: str = "approval", use_pool: bool = True) -> Iterator[Any]:
    """Reuse a warm per-agent Gateway when possible; evict cleanly on failure."""
    if not getattr(agent, "muse_cookie_enc", None):
        raise MuseAuthError("该智能体尚未配置 Muse Cookie")
    try:
        cookies = normalize_cookies(decrypt_secret(agent.muse_cookie_enc))
    except ValueError as error:
        raise MuseAuthError("Muse Cookie 密文无法解密") from error
    proxy = getattr(agent, "muse_proxy_url", None) or _default_proxy() or settings.muse_default_proxy
    agent_id = getattr(agent, "id", None)
    if not use_pool or agent_id is None:
        gateway = None
        try:
            gateway = _open_gateway(cookies, proxy)
            yield gateway
        except MuseDirectError:
            raise
        except Exception as error:  # noqa: BLE001
            _translate(error)
        finally:
            if gateway is not None:
                with contextlib.suppress(Exception):
                    gateway.close()
        return
    key = (agent_id, slot, agent.muse_cookie_enc, proxy)
    try:
        lock, gateway = _acquire_pooled(key, cookies, proxy)
        with lock:
            yield gateway
    except MuseDirectError:
        _evict_pooled(key)
        raise
    except Exception as error:  # noqa: BLE001
        _evict_pooled(key)
        _translate(error)


__all__ = [
    "_proxy_environment",
    "classify_muse_error",
    "_is_auth_error",
    "_is_connection_closed",
    "_translate",
    "_open_gateway",
    "_acquire_pooled",
    "_evict_pooled",
    "clear_gateway_pool",
    "_default_proxy",
    "_session",
]
