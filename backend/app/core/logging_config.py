"""Structured logging: dictConfig JSON lines, request ids, audit events.

Every log line is one JSON object (``LOG_FORMAT=text`` restores the plain
format for local reading) carrying ``ts``/``level``/``logger``/``message``
plus ``request_id`` when the line was emitted while handling a request and
any structured ``extra`` fields the caller attached. Key actions go through
:func:`audit` so they are greppable as ``"event": "audit"`` with a stable
``action`` name; audit fields carry ids and handles only, never secrets or
message bodies.
"""

from __future__ import annotations

import json
import logging
import logging.config
import re
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.log_filters import is_polling_request

request_id_var: ContextVar[str] = ContextVar("request_id", default="")

_audit_logger = logging.getLogger("muse.audit")
_access_logger = logging.getLogger("muse.access")

# LogRecord attributes that are machinery, not caller-supplied fields.
_STANDARD_ATTRS = frozenset(logging.LogRecord(
    "", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def current_request_id() -> str:
    """Request id bound to this context, or "" outside a request."""
    return request_id_var.get()


def audit(action: str, actor: str = "", **fields: object) -> None:
    """Record one key action as a structured audit event.

    ``fields`` must stay secret-free: ids, handles, statuses, counts.
    """
    _audit_logger.info(
        "audit %s", action,
        extra={"event": "audit", "action": action, "actor": actor, **fields},
    )


class JsonFormatter(logging.Formatter):
    """Render a record as one JSON line, extras included."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(
                record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = current_request_id()
        if request_id:
            payload["request_id"] = request_id
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and key not in payload:
                payload[key] = value
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO", log_format: str = "json") -> None:
    """Install the logging configuration via dictConfig.

    Uvicorn applies its own dictConfig before importing the app, so this
    runs second and wins for the uvicorn loggers too: their lines become
    JSON like everything else. ``uvicorn.access`` is silenced because
    :class:`RequestIdMiddleware` emits the structured access line (with
    request_id and duration) instead of duplicating it.
    """
    level_name = str(level or "INFO").upper()
    if level_name not in logging.getLevelNamesMapping():
        level_name = "INFO"
    formatter = (
        {"()": JsonFormatter}
        if str(log_format or "json").lower() != "text"
        else {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}
    )
    logging.config.dictConfig({
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"console": formatter},
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "formatter": "console",
            },
        },
        "loggers": {
            "uvicorn": {"handlers": ["console"], "level": level_name,
                        "propagate": False},
            "uvicorn.error": {"handlers": ["console"], "level": level_name,
                              "propagate": False},
            "uvicorn.access": {"handlers": [], "level": level_name,
                               "propagate": False},
        },
        "root": {"handlers": ["console"], "level": level_name},
    })


class RequestIdMiddleware:
    """Bind a request id to the context and log one structured access line.

    An inbound ``X-Request-ID`` is honoured when it is short and tame so a
    reverse proxy's id can be followed end to end; otherwise a fresh uuid
    is minted. The id is echoed on the response. Successful polling GETs
    stay out of the access log, matching the old uvicorn filter.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        inbound = headers.get(b"x-request-id", b"").decode("latin1").strip()
        request_id = inbound if _SAFE_REQUEST_ID.match(inbound) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        status = 500
        started = time.monotonic()

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message.get("status") or 500)
                response_headers = list(message.get("headers") or [])
                if not any(k.lower() == b"x-request-id" for k, _ in response_headers):
                    response_headers.append(
                        (b"x-request-id", request_id.encode("latin1")))
                message["headers"] = response_headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            if scope["type"] == "http":
                method = str(scope.get("method") or "")
                path = str(scope.get("path") or "")
                if not is_polling_request(method, path, status):
                    _access_logger.info(
                        "%s %s %s", method, path, status,
                        extra={
                            "event": "http.request", "method": method,
                            "path": path, "status_code": status,
                            "duration_ms": round(
                                (time.monotonic() - started) * 1000, 1),
                        },
                    )
            request_id_var.reset(token)
