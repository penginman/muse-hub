"""Access-log noise filter: polling endpoints stay out of Docker logs."""

from __future__ import annotations

import logging
import re

# Successful GET polling that otherwise floods the log every few seconds.
_POLLING_PATH_RE = re.compile(
    r"^/api/health$"
    r"|^/api/channels/\d+/live-status$"
    r"|^/api/channels/\d+/mentions/me$"
    r"|^/api/tasks/muse-native$"
)


class PollingAccessLogFilter(logging.Filter):
    """Drop 2xx/3xx GET access logs for polling endpoints; keep the rest.

    Errors (>=400), writes, and business endpoints always log, so real
    problems stay visible while health/live-status/mentions polling --
    the bulk of Docker log volume -- disappears.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) < 5:
            return True
        _client, method, full_path, _version, status = args[:5]
        if method != "GET" or not isinstance(status, int) or status >= 400:
            return True
        path = str(full_path).split("?", 1)[0]
        return _POLLING_PATH_RE.match(path) is None


def install_log_filters(log_level: str = "INFO") -> None:
    """Attach the polling filter and quiet httpx request chatter.

    httpx stays at WARNING normally; LOG_LEVEL=DEBUG lowers it to DEBUG
    so outbound request detail is visible while debugging.
    """
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, PollingAccessLogFilter) for f in access_logger.filters):
        access_logger.addFilter(PollingAccessLogFilter())
    httpx_level = (
        logging.DEBUG if str(log_level).upper() == "DEBUG" else logging.WARNING
    )
    logging.getLogger("httpx").setLevel(httpx_level)
