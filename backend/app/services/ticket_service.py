"""Short-lived, purpose-scoped in-memory tickets so admin JWTs stay out of URLs."""

import secrets
import threading
import time

_LOCK = threading.Lock()
_TICKETS: dict[str, tuple[int, str, str, float]] = {}
_MAX_TICKETS = 512
DEFAULT_TTL_SECONDS = 60.0
DOWNLOAD_TTL_SECONDS = 300.0


def _prune_locked(now: float) -> None:
    expired = [k for k, (_uid, _role, _purpose, exp) in _TICKETS.items() if exp <= now]
    for key in expired:
        _TICKETS.pop(key, None)
    while len(_TICKETS) >= _MAX_TICKETS:
        _TICKETS.pop(next(iter(_TICKETS)), None)


def issue_ticket(user_id: int, role: str, purpose: str, ttl_seconds: float = DEFAULT_TTL_SECONDS) -> str:
    """Issue a high-entropy short-lived ticket bound to a single purpose."""
    now = time.monotonic()
    token = secrets.token_urlsafe(24)
    with _LOCK:
        _prune_locked(now)
        _TICKETS[token] = (user_id, role, purpose, now + max(5.0, min(ttl_seconds, 300.0)))
    return token


def verify_ticket(ticket: str, purpose: str, *, single_use: bool = False) -> tuple[int, str] | None:
    """Validate a scoped ticket and optionally burn it on first use."""
    if not ticket:
        return None
    now = time.monotonic()
    with _LOCK:
        entry = _TICKETS.pop(ticket, None) if single_use else _TICKETS.get(ticket)
        if entry is None:
            return None
        user_id, role, bound_purpose, exp = entry
        if exp <= now:
            _TICKETS.pop(ticket, None)
            return None
        if bound_purpose != purpose:
            if single_use:
                _TICKETS[ticket] = entry
            return None
        return user_id, role
