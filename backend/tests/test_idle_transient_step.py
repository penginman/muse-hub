"""WO-20261224-21: background transient errors must not dirty idle current_step."""

import json
import uuid
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.security import encrypt_secret
from app.models import Agent
from app.services import muse_direct_client, notification_service
from app.services.muse_direct import approvals as direct_approvals
from app.services.muse_direct.errors import (
    MuseChallengeError,
    MuseDirectError,
    MuseRateLimitError,
)
from app.services.muse_direct_runtime import approvals as approvals_mod
from app.services.muse_direct_runtime import proactive as proactive_mod
from app.services.muse_direct_runtime import refresh as refresh_mod

TRANSIENT_STEPS = (
    "Meta 限流（429），保留登录态稍后重试",
    "Meta 网关验证挑战，保留登录态稍后重试",
    "Meta 上游暂不可用，保留登录态稍后重试",
    "Meta 暂态异常，保留登录态稍后重试",
)


@pytest.fixture()
def direct_factory(client):
    def _make(transport_name="muse_direct", cookie="hatch_sess=test-only"):
        handle = f"wo21-{uuid.uuid4().hex[:8]}"
        with SessionLocal() as db:
            row = Agent(
                handle=handle,
                display_name=handle,
                token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                transport=transport_name,
                muse_cookie_enc=encrypt_secret(cookie) if cookie else None,
                status="idle",
            )
            db.add(row)
            db.commit()
            db.refresh(row)
            return {"id": row.id, "handle": row.handle}

    return _make


def _set_agent(agent_id, **fields):
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        for key, value in fields.items():
            setattr(agent, key, value)
        db.commit()
        db.refresh(agent)
        db.expunge(agent)
        return agent


def _get_agent(agent_id):
    with SessionLocal() as db:
        return db.get(Agent, agent_id)


@pytest.mark.parametrize("error", [
    MuseDirectError("Meta Muse 通信失败：连接 Meta 超时，建议去系统设置做网络测速或检查代理"),
    MuseRateLimitError("Meta 服务限流（HTTP 429），请稍后重试"),
    MuseChallengeError("Meta 网关返回验证挑战或拒绝页面，登录态保留、稍后重试"),
])
def test_idle_approval_sync_transient_error_keeps_step_and_state(
    client, direct_factory, monkeypatch, error
):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    state = {"fail_count": 2, "next_attempt_at": 12345.0, "last_error": "old"}
    _set_agent(
        aid, status="idle", current_step="空闲",
        cookie_refresh_json=json.dumps(state),
    )

    def raise_error(_agent):
        raise error

    webhooks = []
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", raise_error)
    monkeypatch.setattr(notification_service, "notify_webhook", lambda *a, **k: webhooks.append(a))

    with SessionLocal() as db:
        assert approvals_mod.sync_agent_approvals(db, db.get(Agent, aid)) == []

    stored = _get_agent(aid)
    assert stored.status == "idle"
    assert stored.current_step == "空闲"
    assert json.loads(stored.cookie_refresh_json) == state
    assert not any(w and w[0] == "auth_expired" for w in webhooks)


@pytest.mark.parametrize("error", [
    MuseDirectError("Meta Muse 通信失败：Meta 服务暂时不可用，请稍后重试"),
    MuseRateLimitError("Meta 服务限流（HTTP 429），请稍后重试"),
    MuseChallengeError("Meta 网关返回验证挑战或拒绝页面，登录态保留、稍后重试"),
])
def test_idle_proactive_transient_error_keeps_step(
    client, direct_factory, monkeypatch, error
):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="idle", current_step="空闲", session_mode="main")

    def raise_error(*_a, **_k):
        raise error

    monkeypatch.setattr(muse_direct_client, "list_chat_events", raise_error)
    monkeypatch.setattr(
        proactive_mod, "_proactive_channel", lambda _db, _agent: SimpleNamespace(id=1)
    )
    assert proactive_mod._proactive_agent(aid) == (False, [])
    stored = _get_agent(aid)
    assert stored.status == "idle"
    assert stored.current_step == "空闲"


@pytest.mark.parametrize("error,expected", [
    (MuseDirectError("timeout"), "Meta 上游暂不可用，保留登录态稍后重试"),
    (MuseRateLimitError("429"), "Meta 限流（429），保留登录态稍后重试"),
    (MuseChallengeError("challenge"), "Meta 网关验证挑战，保留登录态稍后重试"),
])
def test_auth_expired_transient_error_still_sets_label(
    client, direct_factory, error, expected
):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    state = {"fail_count": 2, "next_attempt_at": 500.0, "last_error": "headless"}
    _set_agent(
        aid, status="auth_expired", current_step="Muse Cookie 已失效",
        cookie_refresh_json=json.dumps(state),
    )
    with SessionLocal() as db:
        agent = db.get(Agent, aid)
        refresh_mod._note_transient_auth_error(db, agent, error)
    stored = _get_agent(aid)
    assert stored.status == "auth_expired"
    assert stored.current_step == expected
    assert json.loads(stored.cookie_refresh_json) == state
    assert refresh_mod.compute_backoff_delay(2) == 300.0


@pytest.mark.parametrize("stale_step", TRANSIENT_STEPS)
def test_approval_sync_success_clears_stale_transient_step(
    client, direct_factory, monkeypatch, stale_step
):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    state = {"fail_count": 1, "next_attempt_at": 100.0}
    _set_agent(
        aid, status="idle", current_step=stale_step,
        cookie_refresh_json=json.dumps(state),
    )
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", lambda _a: [])
    with SessionLocal() as db:
        assert approvals_mod.sync_agent_approvals(db, db.get(Agent, aid)) == []
    stored = _get_agent(aid)
    assert stored.status == "idle"
    assert stored.current_step == "云端同步登录态"
    assert json.loads(stored.cookie_refresh_json) == state


def test_approval_sync_success_preserves_non_transient_step(
    client, direct_factory, monkeypatch
):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="idle", current_step="回复完成")
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", lambda _a: [])
    with SessionLocal() as db:
        approvals_mod.sync_agent_approvals(db, db.get(Agent, aid))
    assert _get_agent(aid).current_step == "回复完成"


def test_approval_sync_success_does_not_override_busy_agent_step(
    client, direct_factory, monkeypatch
):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="working", current_step=TRANSIENT_STEPS[2])
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", lambda _a: [])
    with SessionLocal() as db:
        approvals_mod.sync_agent_approvals(db, db.get(Agent, aid))
    assert _get_agent(aid).current_step == TRANSIENT_STEPS[2]


def test_sync_agent_in_thread_reports_cleared_step_as_status_change(
    client, direct_factory, monkeypatch
):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="idle", current_step=TRANSIENT_STEPS[2])
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", lambda _a: [])
    auth_changed, created_ids, status_changed, resolved_ids = (
        approvals_mod._sync_agent_in_thread(aid)
    )
    assert (auth_changed, created_ids, status_changed, resolved_ids) == (
        False, [], True, []
    )
    assert _get_agent(aid).current_step == "云端同步登录态"


def test_proactive_sync_success_clears_stale_transient_step(
    client, direct_factory, monkeypatch
):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="idle", current_step=TRANSIENT_STEPS[0], session_mode="main")
    monkeypatch.setattr(muse_direct_client, "list_chat_events", lambda *a, **k: [])
    monkeypatch.setattr(
        proactive_mod, "_proactive_channel", lambda _db, _agent: SimpleNamespace(id=1)
    )
    assert proactive_mod._proactive_agent(aid) == (False, [])
    stored = _get_agent(aid)
    assert stored.status == "idle"
    assert stored.current_step == "云端同步登录态"


def test_list_pending_approvals_uses_configured_timeout(monkeypatch):
    seen = {}

    class FakeGateway:
        def call_json(self, method, body=None, timeout=None):
            seen["method"] = method
            seen["timeout"] = timeout
            return {"pending_approvals": []}

    class FakeSession:
        def __enter__(self):
            return FakeGateway()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(settings, "muse_approval_request_timeout_seconds", 42.0)
    monkeypatch.setattr(direct_approvals, "_session", lambda agent, **kw: FakeSession())
    agent = SimpleNamespace(id=1, muse_cookie_enc="enc", muse_proxy_url=None)
    assert direct_approvals.list_pending_approvals(agent) == []
    assert seen == {"method": "egress.approvals", "timeout": 42.0}


def test_approval_request_timeout_default_not_tighter_than_gateway_default():
    assert settings.muse_approval_request_timeout_seconds >= 30.0
