"""Tests for P0-3: cookie refresh backoff, global Chromium lock, and error classification."""

import asyncio
import json
import time
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.engine import create_engine

from muse_cli.gateway import AuthError, GatewayError

from app.core import db as db_module
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.exceptions import AppError
from app.core.security import encrypt_secret
from app.models import Agent, AgentRun
from app.services import (
    cloud_login_cdp,
    cloud_login_service,
    muse_direct_client,
    notification_service,
)
from app.services import backup_service
from app.services.muse_direct import chat as chat_mod
from app.services.muse_direct import transport
from app.services.muse_direct.errors import (
    MuseAuthError,
    MuseChallengeError,
    MuseDirectError,
    MuseRateLimitError,
)
from app.services.muse_direct_runtime import approvals as approvals_mod
from app.services.muse_direct_runtime import proactive as proactive_mod
from app.services.muse_direct_runtime import refresh as refresh_mod
from app.services.muse_direct_runtime import runs as runs_mod
from app.routes import openai_compat


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch):
    monkeypatch.setattr(cloud_login_cdp, "find_chromium_binary", lambda: "/fake/chromium")
    monkeypatch.setattr(cloud_login_cdp, "has_profile", lambda _aid: True)
    monkeypatch.setattr(cloud_login_service, "get_status", lambda _aid: {"active": False, "status": "idle"})
    monkeypatch.setattr(cloud_login_cdp, "_HEADLESS_REFRESH_LOCK", asyncio.Lock())
    monkeypatch.setattr(settings, "muse_cookie_auto_refresh_enabled", True)
    monkeypatch.setattr(settings, "muse_cookie_refresh_backoff_seconds", "120,300,900,1800")
    monkeypatch.setattr(settings, "muse_cookie_refresh_headless_timeout_seconds", 25.0)

    real_popen = cloud_login_cdp.subprocess.Popen

    def _forbid_popen(args, *a, **k):
        cmd = args[0] if isinstance(args, (list, tuple)) and args else args
        if "chrom" in str(cmd).lower():
            raise AssertionError(f"unexpected real Chromium launch: {cmd}")
        return real_popen(args, *a, **k)

    monkeypatch.setattr(cloud_login_cdp.subprocess, "Popen", _forbid_popen)


@pytest.fixture()
def direct_factory(client):
    def _make(transport_name="muse_direct", cookie="hatch_sess=test-only"):
        handle = f"p03-{uuid.uuid4().hex[:8]}"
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
        for k, v in fields.items():
            setattr(agent, k, v)
        db.commit()
        db.refresh(agent)
        db.expunge(agent)
        return agent


def _get_agent(agent_id):
    with SessionLocal() as db:
        return db.get(Agent, agent_id)


# ---------------------------------------------------------------------------
# A. Error classification
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("message,expected", [
    ('auth/check -> 401 {"error":"unauthorized"} (cookies expired? re-export)', "auth"),
    ("api/session -> 401 (cookies expired? re-export)", "auth"),
    ("hatch/token -> 401 Unauthorized", "auth"),
    ("auth/check -> 429 Too Many Requests (cookies expired? re-export)", "rate_limited"),
    ('hatch/token -> 429 {"error":"rate_limit"}', "rate_limited"),
    ("api/session -> 429 (cookies expired? re-export)", "rate_limited"),
    ("auth/check -> 502 Bad Gateway (cookies expired? re-export)", "upstream_error"),
    ("hatch/token -> 503 Service Unavailable", "upstream_error"),
    ("api/session -> 500 Internal Server Error (cookies expired? re-export)", "upstream_error"),
    ("auth/check -> 403 <!DOCTYPE html><html><head><title>Just a moment...</title> (cookies expired? re-export)", "challenge"),
    ("hatch/token -> 403 <html>cloudflare cf-ray challenge-platform</html>", "challenge"),
    ("api/session -> 403 (cookies expired? re-export)", "challenge"),
    ("hatch/token -> 403 Forbidden", "challenge"),
    ("api/session returned non-JSON ('<!DOCTYPE html><html>...cf-chl...')", "challenge"),
    ("api/session returned non-JSON ('{\"weird\": 1')", "upstream_error"),
    ("auth/check returned no access_token", "auth"),
    ("Your muse.ai login was refused. Sign in again.", "auth"),
    ("could not parse cookies file /tmp/x.txt", "auth"),
    ("expired", "auth"),
])
def test_classify_autherror_templates(message, expected):
    exc = AuthError(message)
    assert transport.classify_muse_error(exc) == expected
    assert transport._is_auth_error(exc) is (expected == "auth")


def test_classify_gateway_errors():
    assert transport.classify_muse_error(
        GatewayError(403, {"error": "Muse's gateway refused the WebSocket connection (HTTP 403)."})
    ) == "challenge"
    assert transport._is_auth_error(GatewayError(403, "ws refused")) is False
    assert transport.classify_muse_error(GatewayError(401, "...")) == "auth"
    assert transport.classify_muse_error(GatewayError(429, "rate")) == "rate_limited"
    assert transport.classify_muse_error(GatewayError(502, "...")) == "upstream_error"
    assert transport.classify_muse_error(GatewayError(503, "...")) == "upstream_error"
    assert transport.classify_muse_error(
        GatewayError(-1, "VM unavailable ({'status': 'unavailable'}); retry shortly")
    ) == "upstream_error"
    err404 = GatewayError(404, "not found")
    assert transport.classify_muse_error(err404) == "upstream_error"
    assert transport._is_auth_error(err404) is False

    try:
        try:
            raise GatewayError(429, "rate")
        except GatewayError as inner:
            raise RuntimeError("wrapper") from inner
    except RuntimeError as outer:
        assert transport.classify_muse_error(outer) == "rate_limited"

    fake_auth_cls = type("AuthError", (RuntimeError,), {})
    assert transport.classify_muse_error(fake_auth_cls("custom expiry text")) == "auth"


def test_classify_plain_exceptions_not_auth():
    for exc in (TimeoutError("timed out"), ConnectionError("reset"), RuntimeError("boom")):
        assert transport.classify_muse_error(exc) != "auth"
        with pytest.raises(MuseDirectError) as caught:
            transport._translate(exc)
        assert not isinstance(caught.value, MuseAuthError)


def test_translate_mapping_and_cause():
    cases = [
        (AuthError("auth/check -> 401 unauthorized"), MuseAuthError),
        (AuthError("auth/check -> 429 too many"), MuseRateLimitError),
        (AuthError("api/session returned non-JSON ('<!doctype html>...')"), MuseChallengeError),
        (AuthError("hatch/token -> 503 unavailable"), MuseDirectError),
    ]
    for exc, cls in cases:
        with pytest.raises(cls) as caught:
            transport._translate(exc)
        assert caught.value.__cause__ is exc
        if cls is not MuseAuthError:
            assert not isinstance(caught.value, MuseAuthError)
        assert isinstance(caught.value, MuseDirectError)

    passthrough = MuseAuthError("Muse Cookie 密文无法解密")
    with pytest.raises(MuseAuthError) as caught2:
        transport._translate(passthrough)
    assert caught2.value is passthrough


def test_session_pool_translates_429_without_caching(monkeypatch):
    monkeypatch.setattr(transport, "decrypt_secret", lambda _s: "hatch_sess=fake")
    monkeypatch.setattr(transport, "normalize_cookies", lambda c: c)
    fake_agent = SimpleNamespace(id=987654, muse_cookie_enc="enc-fake", muse_proxy_url=None)

    def open_429(cookies, proxy):
        raise AuthError("auth/check -> 429 Too Many Requests")

    monkeypatch.setattr(transport, "_open_gateway", open_429)
    with pytest.raises(MuseRateLimitError):
        with transport._session(fake_agent, slot="test-p0"):
            pass
    assert not any(k[0] == 987654 for k in transport._GW_POOL)

    def open_401(cookies, proxy):
        raise AuthError("auth/check -> 401 Unauthorized")

    monkeypatch.setattr(transport, "_open_gateway", open_401)
    with pytest.raises(MuseAuthError):
        with transport._session(fake_agent, slot="test-p0"):
            pass
    assert not any(k[0] == 987654 for k in transport._GW_POOL)


# ---------------------------------------------------------------------------
# B. Business layer does not mis-mark auth_expired
# ---------------------------------------------------------------------------

def test_approvals_429_keeps_status(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="idle", current_step="空闲")

    def raise_429(_a):
        raise MuseRateLimitError("Meta 服务限流（HTTP 429），请稍后重试")

    webhooks = []
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", raise_429)
    monkeypatch.setattr(notification_service, "notify_webhook", lambda *a, **k: webhooks.append(a))

    with SessionLocal() as db:
        agent = db.get(Agent, aid)
        assert approvals_mod.sync_agent_approvals(db, agent) == []
    stored = _get_agent(aid)
    assert stored.status == "idle"
    assert "限流" in (stored.current_step or "")
    assert "保留登录态" in (stored.current_step or "")
    assert not any(w and w[0] == "auth_expired" for w in webhooks)


def test_approvals_401_marks_auth_expired(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="idle")

    def raise_401(_a):
        raise MuseAuthError("Muse 登录已失效，请更新 Cookie")

    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", raise_401)
    monkeypatch.setattr(notification_service, "notify_webhook", lambda *a, **k: None)
    with SessionLocal() as db:
        agent = db.get(Agent, aid)
        approvals_mod.sync_agent_approvals(db, agent)
    stored = _get_agent(aid)
    assert stored.status == "auth_expired"
    assert "Muse Cookie 已失效" in (stored.current_step or "")


def test_proactive_challenge_keeps_idle_status(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="idle", current_step="空闲", session_mode="main")

    def raise_challenge(*_a, **_k):
        raise MuseChallengeError("Meta 网关返回验证挑战或拒绝页面，登录态保留、稍后重试")

    monkeypatch.setattr(muse_direct_client, "list_chat_events", raise_challenge)
    monkeypatch.setattr(
        proactive_mod, "_proactive_channel", lambda _db, _agent: SimpleNamespace(id=1)
    )
    assert proactive_mod._proactive_agent(aid) == (False, [])
    stored = _get_agent(aid)
    assert stored.status == "idle"
    assert "挑战" in (stored.current_step or "")


def test_proactive_skips_already_auth_expired(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="auth_expired")
    monkeypatch.setattr(
        muse_direct_client, "list_chat_events",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not poll expired agent")),
    )
    assert proactive_mod._proactive_agent(aid) == (False, [])


@pytest.mark.parametrize("exc_cls,expected_status,step_marker", [
    (MuseRateLimitError, "idle", "登录态保留"),
    (MuseDirectError, "idle", "登录态保留"),
    (MuseAuthError, "auth_expired", "Muse Cookie 已失效"),
])
def test_process_run_transient_error_keeps_login_status(
    client, admin_headers, direct_factory, monkeypatch, exc_cls, expected_status, step_marker
):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, session_mode="main")
    ch = client.post(
        "/api/channels", headers=admin_headers,
        json={"slug": f"p03-{uuid.uuid4().hex[:6]}", "name": "p03"},
    ).json()["data"]
    client.post(f"/api/channels/{ch['id']}/members", headers=admin_headers, json={"agent_id": aid})
    client.post(
        f"/api/channels/{ch['id']}/messages", headers=admin_headers,
        json={"content": f"@{created['handle']} hi"},
    )
    with SessionLocal() as db:
        run = db.query(AgentRun).filter(AgentRun.agent_id == aid).order_by(AgentRun.id.desc()).first()
        run_id = run.id

    async def fake_send(*_a, **_k):
        raise exc_cls("Meta Muse 通信失败：Meta 服务暂时不可用，请稍后重试")

    webhooks = []
    monkeypatch.setattr(runs_mod, "_send_direct", fake_send)
    monkeypatch.setattr(runs_mod, "_sync_shared_workspace", lambda *a, **k: None)
    monkeypatch.setattr(runs_mod, "_stage_trigger_attachments", lambda *a, **k: [])
    monkeypatch.setattr(notification_service, "notify_webhook", lambda *a, **k: webhooks.append(a))

    asyncio.run(runs_mod.process_run(run_id, aid))
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        assert run.status == "failed"
        agent = db.get(Agent, aid)
        assert agent.status == expected_status
        assert step_marker in (agent.current_step or "")
    if expected_status == "idle":
        assert not any(w and w[0] == "auth_expired" for w in webhooks)
    else:
        assert any(w and w[0] == "auth_expired" for w in webhooks)


def test_send_message_rich_no_immediate_retry_on_429(monkeypatch):
    calls = []

    calls = []
    mode = {"exc": MuseRateLimitError("429")}

    def _once(*_a, **_k):
        calls.append(1)
        raise mode["exc"]

    monkeypatch.setattr(chat_mod, "_send_rich_once", _once)
    agent = SimpleNamespace(id=1)
    with pytest.raises(MuseRateLimitError):
        chat_mod.send_message_rich(agent, "hello")
    assert len(calls) == 1

    calls.clear()
    mode["exc"] = MuseChallengeError("challenge")
    with pytest.raises(MuseChallengeError):
        chat_mod.send_message_rich(agent, "hello")
    assert len(calls) == 1

    calls.clear()
    mode["exc"] = MuseDirectError("普通网络错")
    with pytest.raises(MuseDirectError):
        chat_mod.send_message_rich(agent, "hello")
    assert len(calls) == 2


def test_mark_pool_failure_only_marks_explicit_auth():
    agent = SimpleNamespace(id=123456)
    fake_db = SimpleNamespace(get=lambda *_: None, commit=lambda: None)
    openai_compat._mark_pool_failure(fake_db, agent, AppError("Cookie 或服务暂时不可用", status_code=503))
    assert 123456 in openai_compat._POOL_FAILURES
    openai_compat._POOL_FAILURES.pop(123456, None)


# ---------------------------------------------------------------------------
# C. Backoff persistence
# ---------------------------------------------------------------------------

def test_backoff_sequence_and_cap(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="auth_expired", cookie_refresh_json="{}")
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(refresh_mod.time, "time", lambda: clock["t"])
    calls = []

    async def fake_try(agent_id, timeout=25.0, *, wait_lock=False):
        calls.append((agent_id, timeout, wait_lock))
        return False, "failed"

    monkeypatch.setattr(cloud_login_cdp, "try_headless_refresh", fake_try)
    expected = [120, 300, 900, 1800, 1800, 1800]
    for i, delay in enumerate(expected, start=1):
        ok = asyncio.run(refresh_mod.attempt_cookie_refresh(aid, source="scheduler"))
        assert ok is False
        st = json.loads(_get_agent(aid).cookie_refresh_json)
        assert st["fail_count"] == i
        assert st["next_attempt_at"] - st["last_attempt_at"] == pytest.approx(delay)
        assert "重试" in _get_agent(aid).current_step
        clock["t"] = st["next_attempt_at"] + 1
    assert len(calls) == 6
    assert all(c[2] is False for c in calls)
    assert _get_agent(aid).status == "auth_expired"


def test_not_due_skips_and_scheduler_due(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    clock = {"t": 2_000_000.0}
    monkeypatch.setattr(refresh_mod.time, "time", lambda: clock["t"])
    _set_agent(aid, status="auth_expired", cookie_refresh_json=json.dumps({
        "fail_count": 1, "next_attempt_at": clock["t"] + 300,
    }))
    calls = []

    async def fake_try(*_a, **_k):
        calls.append(1)
        return False, "failed"

    monkeypatch.setattr(cloud_login_cdp, "try_headless_refresh", fake_try)
    assert asyncio.run(refresh_mod.attempt_cookie_refresh(aid, source="scheduler")) is False
    assert len(calls) == 0
    clock["t"] += 300
    assert asyncio.run(refresh_mod.attempt_cookie_refresh(aid, source="scheduler")) is False
    assert len(calls) == 1


def test_success_resets_backoff(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="auth_expired", cookie_refresh_json=json.dumps({
        "fail_count": 3, "next_attempt_at": 0,
    }))

    async def fake_try(agent_id, timeout=25.0, *, wait_lock=False):
        _set_agent(agent_id, status="idle")
        return True, "ok"

    monkeypatch.setattr(cloud_login_cdp, "try_headless_refresh", fake_try)
    assert asyncio.run(refresh_mod.attempt_cookie_refresh(aid, source="scheduler", now=5000.0)) is True
    stored = _get_agent(aid)
    st = json.loads(stored.cookie_refresh_json)
    assert stored.status == "idle"
    assert st["fail_count"] == 0
    assert st["next_attempt_at"] == 0.0
    assert st["last_error"] is None
    assert st["last_success_at"] == 5000.0


def test_switch_disabled_never_attempts(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="auth_expired", cookie_refresh_json="{}")
    monkeypatch.setattr(settings, "muse_cookie_auto_refresh_enabled", False)
    calls = []

    async def fake_try(*_a, **_k):
        calls.append(1)
        return True, "ok"

    monkeypatch.setattr(cloud_login_cdp, "try_headless_refresh", fake_try)
    assert asyncio.run(refresh_mod.attempt_cookie_refresh(aid, source="scheduler")) is False
    assert asyncio.run(refresh_mod.sync_cookie_refreshes_once()) == 0
    assert calls == []


def test_no_profile_and_busy_backoff_rules(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="auth_expired", cookie_refresh_json=json.dumps({
        "fail_count": 2, "next_attempt_at": 0,
    }))
    result = {"val": (False, "no_profile")}

    async def fake_try(*_a, **_k):
        return result["val"]

    monkeypatch.setattr(cloud_login_cdp, "try_headless_refresh", fake_try)
    asyncio.run(refresh_mod.attempt_cookie_refresh(aid, source="scheduler", now=10_000.0))
    st = json.loads(_get_agent(aid).cookie_refresh_json)
    assert st["fail_count"] == 2
    assert st["next_attempt_at"] - st["last_attempt_at"] == 1800
    assert st["last_error_kind"] == "no_profile"
    assert "重登" in _get_agent(aid).current_step

    _set_agent(aid, cookie_refresh_json=json.dumps({
        "fail_count": 2, "next_attempt_at": 10_000.0,
    }))
    result["val"] = (False, "busy")
    asyncio.run(refresh_mod.attempt_cookie_refresh(aid, source="scheduler", now=10_001.0))
    st2 = json.loads(_get_agent(aid).cookie_refresh_json)
    assert st2["fail_count"] == 2
    assert st2["next_attempt_at"] == 10_000.0


def test_transition_bypasses_old_next_attempt_at_once(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="auth_expired", cookie_refresh_json=json.dumps({
        "fail_count": 0, "next_attempt_at": 999_999.0,
    }))
    calls = []

    async def fake_try(*_a, **_k):
        calls.append(1)
        return False, "failed"

    monkeypatch.setattr(cloud_login_cdp, "try_headless_refresh", fake_try)
    asyncio.run(refresh_mod.attempt_cookie_refresh(aid, source="transition", now=1000.0))
    st = json.loads(_get_agent(aid).cookie_refresh_json)
    assert len(calls) == 1
    assert st["next_attempt_at"] == 1120.0


def test_sync_cookie_refreshes_once_only_expired_due(client, direct_factory, monkeypatch):
    a1 = direct_factory("muse_direct", "hatch_sess=a1")["id"]
    b = direct_factory("muse_direct", "hatch_sess=b1")["id"]
    c = direct_factory("muse_direct", "hatch_sess=c1")["id"]
    d = direct_factory("external_mcp", None)["id"]
    _set_agent(a1, status="auth_expired", cookie_refresh_json="{}")
    _set_agent(b, status="auth_expired", cookie_refresh_json=json.dumps({"next_attempt_at": time.time() + 9999}))
    _set_agent(c, status="idle", cookie_refresh_json="{}")
    _set_agent(d, status="auth_expired", cookie_refresh_json="{}")

    seen = []

    async def fake_try(aid, timeout=25.0, *, wait_lock=False):
        seen.append(aid)
        return False, "failed"

    monkeypatch.setattr(cloud_login_cdp, "try_headless_refresh", fake_try)
    asyncio.run(refresh_mod.sync_cookie_refreshes_once())
    assert a1 in seen
    assert b not in seen and c not in seen and d not in seen


def test_cookie_refresh_loop_cancellable(monkeypatch):
    monkeypatch.setattr(refresh_mod, "_STARTUP_DELAY_SECONDS", 0)
    monkeypatch.setattr(settings, "muse_cookie_refresh_scan_interval_seconds", 5.0)
    monkeypatch.setattr(settings, "muse_cookie_auto_refresh_enabled", True)

    async def main():
        event = asyncio.Event()
        count = {"n": 0}

        async def fake_once():
            count["n"] += 1
            event.set()
            return 0

        monkeypatch.setattr(refresh_mod, "sync_cookie_refreshes_once", fake_once)
        task = asyncio.create_task(refresh_mod.cookie_refresh_loop())
        await asyncio.wait_for(event.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert count["n"] >= 1

    asyncio.run(main())


# ---------------------------------------------------------------------------
# D. Global Chromium mutex with FakeProc
# ---------------------------------------------------------------------------

class _FakeProc:
    instances = []
    live = 0
    max_live = 0

    def __init__(self, args, **kwargs):
        self.args = args
        self.terminated = False
        _FakeProc.instances.append(self)
        _FakeProc.live += 1
        _FakeProc.max_live = max(_FakeProc.max_live, _FakeProc.live)

    def terminate(self):
        if not self.terminated:
            self.terminated = True
            _FakeProc.live -= 1

    def wait(self, timeout=None):
        return 0


@pytest.fixture()
def fake_chromium(monkeypatch):
    _FakeProc.instances = []
    _FakeProc.live = 0
    _FakeProc.max_live = 0
    monkeypatch.setattr(cloud_login_cdp.subprocess, "Popen", _FakeProc)
    monkeypatch.setattr(settings, "muse_default_proxy", "")
    monkeypatch.setattr(notification_service, "get_default_proxy", lambda: "")
    return _FakeProc


def _mk_cookie_agent(direct_factory, tag):
    return direct_factory("muse_direct", f"hatch_sess={tag}")["id"]


def test_concurrent_auto_refresh_never_runs_two_chromiums(client, direct_factory, monkeypatch, fake_chromium):
    aid1 = _mk_cookie_agent(direct_factory, "d1a")
    aid2 = _mk_cookie_agent(direct_factory, "d1b")
    with SessionLocal() as db:
        for aid in (aid1, aid2):
            db.get(Agent, aid).muse_proxy_url = None
        db.commit()

    peak = {"active": 0, "now": 0}

    async def fake_fetch(port):
        peak["now"] += 1
        peak["active"] = max(peak["active"], peak["now"])
        await asyncio.sleep(0.05)
        peak["now"] -= 1
        return "hatch_sess=fresh-fake"

    async def fake_save(aid, cookie, label=""):
        return True

    monkeypatch.setattr(cloud_login_cdp, "fetch_cdp_muse_cookies", fake_fetch)
    monkeypatch.setattr(cloud_login_cdp, "save_captured_cookies", fake_save)

    async def main():
        return await asyncio.gather(
            cloud_login_cdp.try_headless_refresh(aid1, timeout=2),
            cloud_login_cdp.try_headless_refresh(aid2, timeout=2),
        )

    results = asyncio.run(main())
    assert len(fake_chromium.instances) == 1
    assert sorted(r[0] for r in results) == [False, True]
    assert (False, "busy") in results
    assert peak["active"] == 1
    assert fake_chromium.max_live == 1
    assert all(p.terminated for p in fake_chromium.instances)


def test_manual_wait_lock_serializes(client, direct_factory, monkeypatch, fake_chromium):
    aid1 = _mk_cookie_agent(direct_factory, "d2a")
    aid2 = _mk_cookie_agent(direct_factory, "d2b")
    with SessionLocal() as db:
        for aid in (aid1, aid2):
            db.get(Agent, aid).muse_proxy_url = None
        db.commit()

    async def fake_fetch(port):
        await asyncio.sleep(0.05)
        return "hatch_sess=fresh-fake"

    async def fake_save(aid, cookie, label=""):
        return True

    monkeypatch.setattr(cloud_login_cdp, "fetch_cdp_muse_cookies", fake_fetch)
    monkeypatch.setattr(cloud_login_cdp, "save_captured_cookies", fake_save)

    async def main():
        return await asyncio.gather(
            cloud_login_cdp.headless_refresh(aid1, wait_lock=True, timeout=2),
            cloud_login_cdp.headless_refresh(aid2, wait_lock=True, timeout=2),
        )

    assert asyncio.run(main()) == [True, True]
    assert len(fake_chromium.instances) == 2
    assert fake_chromium.max_live == 1
    assert all(p.terminated for p in fake_chromium.instances)


def test_interactive_cloud_session_blocks_headless(client, direct_factory, monkeypatch, fake_chromium):
    aid = _mk_cookie_agent(direct_factory, "d3")
    monkeypatch.setattr(cloud_login_service, "get_status", lambda _aid: {"active": True, "status": "waiting_login"})
    assert asyncio.run(cloud_login_cdp.try_headless_refresh(aid, timeout=2)) == (False, "interactive_session_active")
    assert fake_chromium.instances == []


def test_manual_route_uses_global_lock(client, admin_headers, direct_factory, monkeypatch, fake_chromium):
    aid = _mk_cookie_agent(direct_factory, "d4")
    with SessionLocal() as db:
        db.get(Agent, aid).muse_proxy_url = None
        db.commit()
    state = {"n": 0}

    async def fake_fetch(port):
        state["n"] += 1
        return None if state["n"] == 1 else "hatch_sess=fresh"

    # Patch the 2s loop sleep to avoid slow test
    orig_sleep = asyncio.sleep

    async def fast_sleep(_sec):
        await orig_sleep(0.001)

    async def fake_save(aid, cookie, label=""):
        return True

    monkeypatch.setattr(cloud_login_cdp, "fetch_cdp_muse_cookies", fake_fetch)
    monkeypatch.setattr(cloud_login_cdp, "save_captured_cookies", fake_save)
    monkeypatch.setattr("app.services.cloud_login_cdp.asyncio.sleep", fast_sleep)
    res = client.post(f"/api/agents/{aid}/cloud-login/refresh", headers=admin_headers)
    assert res.status_code == 200, res.text
    assert fake_chromium.instances[0].terminated is True


# ---------------------------------------------------------------------------
# E. auth_expired approval sync behavior
# ---------------------------------------------------------------------------

def test_auth_expired_approval_skips_business_poll(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="auth_expired")
    monkeypatch.setattr(
        muse_direct_client, "list_pending_approvals",
        lambda _a: (_ for _ in ()).throw(AssertionError("should not call Sentinel")),
    )
    with SessionLocal() as db:
        assert approvals_mod.sync_agent_approvals(db, db.get(Agent, aid)) == []


def test_sync_approvals_once_triggers_renewal_entry_for_expired(client, direct_factory, monkeypatch):
    created = direct_factory("muse_direct", "hatch_sess=test-only")
    aid = created["id"]
    _set_agent(aid, status="auth_expired")
    monkeypatch.setattr(approvals_mod, "_sync_agent_in_thread", lambda _aid: (False, [], False, []))
    calls = []

    async def fake_attempt(agent_id, **kwargs):
        calls.append((agent_id, kwargs))
        return False

    monkeypatch.setattr(approvals_mod, "attempt_cookie_refresh", fake_attempt)
    orig_sleep = asyncio.sleep
    monkeypatch.setattr(approvals_mod.asyncio, "sleep", lambda _s: orig_sleep(0))
    asyncio.run(approvals_mod.sync_approvals_once())
    assert (aid, {"source": "scheduler"}) in calls


# ---------------------------------------------------------------------------
# F. Migration v6
# ---------------------------------------------------------------------------

def test_migration_adds_cookie_refresh_json_to_v5_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    monkeypatch.setattr(db_module, "engine", engine)
    snapshots = []
    monkeypatch.setattr(backup_service, "snapshot_before_schema_migration", lambda *a: snapshots.append(a))
    try:
        db_module.init_db()
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE agents DROP COLUMN cookie_refresh_json"))
            conn.execute(text("DELETE FROM schema_version WHERE version = 6"))
        snapshots.clear()

        db_module.init_db()
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(agents)")).fetchall()]
            versions = [r[0] for r in conn.execute(text("SELECT version FROM schema_version ORDER BY version"))]
        assert "cookie_refresh_json" in cols
        assert versions == [m[0] for m in db_module.MIGRATIONS]
        assert db_module.LATEST_SCHEMA_VERSION == 6
        assert db_module.current_schema_version() == 6
        assert snapshots == [(5, 6)]

        db_module.init_db()  # idempotent
        assert db_module.current_schema_version() == 6
    finally:
        engine.dispose()
