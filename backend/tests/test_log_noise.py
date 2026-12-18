"""Polling access logs filtered; errors and business logs kept."""

import logging

from app.core.log_filters import PollingAccessLogFilter, install_log_filters


def _record(method, path, status):
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1234", method, path, "1.1", status), None)


def test_polling_get_success_dropped():
    f = PollingAccessLogFilter()
    for path in (
        "/api/health", "/api/channels/1/live-status",
        "/api/channels/1/mentions/me",
        "/api/tasks/muse-native?channel_id=1",
    ):
        assert f.filter(_record("GET", path, 200)) is False, path


def test_errors_writes_and_business_kept():
    f = PollingAccessLogFilter()
    assert f.filter(_record("GET", "/api/health", 500)) is True
    assert f.filter(_record("GET", "/api/channels/1/live-status", 404)) is True
    assert f.filter(_record("POST", "/api/channels/1/messages", 201)) is True
    assert f.filter(_record("GET", "/api/channels/1/messages", 200)) is True
    assert f.filter(_record("GET", "/api/channels/1/mentions/me/read-all", 200)) is True


def test_install_is_idempotent_and_quiets_httpx():
    install_log_filters()
    install_log_filters()
    access = logging.getLogger("uvicorn.access")
    assert sum(isinstance(x, PollingAccessLogFilter) for x in access.filters) == 1
    assert logging.getLogger("httpx").level == logging.WARNING


def test_httpx_level_follows_log_level():
    install_log_filters("DEBUG")
    assert logging.getLogger("httpx").level == logging.DEBUG
    install_log_filters("INFO")
    assert logging.getLogger("httpx").level == logging.WARNING
    install_log_filters()
    assert logging.getLogger("httpx").level == logging.WARNING
