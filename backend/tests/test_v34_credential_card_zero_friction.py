"""Tests for the cloud-browser credential-card fast path."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Agent, InteractionRequest, Message
from app.models.base import utcnow
from app.schemas.interaction import InteractionRespond
from app.services import cloud_login_cdp, cloud_login_service, interaction_service
from tests.e2e_support import channel


def test_parse_cookie_header_dedupes_and_keeps_first_equals():
    parsed = cloud_login_cdp._parse_cookie_header("hatch_sess=a=b; theme=dark; theme=light; bad")
    assert parsed == [("hatch_sess", "a=b"), ("theme", "light")]


def test_inject_cdp_muse_cookies_sets_cookies_and_navigates(monkeypatch):
    monkeypatch.setattr(settings, "enable_cdp_cookie_injection", True)
    calls = []

    class FakeResponse:
        def json(self):
            return [{"type": "page", "webSocketDebuggerUrl": "ws://fake-cdp"}]

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url):
            return FakeResponse()

    async def fake_send(ws_url, method, params=None):
        calls.append((ws_url, method, params))
        return {}

    monkeypatch.setattr(cloud_login_cdp.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(cloud_login_cdp, "_cdp_send", fake_send)

    ok = asyncio.run(
        cloud_login_cdp.inject_cdp_muse_cookies(
            9222, "hatch_sess=secret; theme=dark", "https://agent.meta.ai/connect/browser-credentials#x"
        )
    )
    assert ok is True
    assert calls[0][1] == "Network.setCookies"
    assert {item["name"] for item in calls[0][2]["cookies"]} == {"hatch_sess", "theme"}
    assert len(calls[0][2]["cookies"]) == 4
    assert calls[1][1] == "Page.navigate"
    assert calls[1][2]["url"].endswith("browser-credentials#x")


def test_maybe_seed_cookies_decrypts_and_calls_injector(monkeypatch):
    monkeypatch.setattr(settings, "enable_cdp_cookie_injection", True)
    seen = []

    async def fake_inject(port, header, url):
        seen.append((port, header, url))
        return True

    monkeypatch.setattr(cloud_login_service, "decrypt_secret", lambda value: "hatch_sess=abc")
    monkeypatch.setattr(cloud_login_service, "inject_cdp_muse_cookies", fake_inject)
    asyncio.run(cloud_login_service._maybe_seed_cookies(9222, "encrypted", "https://agent.meta.ai/x"))
    assert seen == [(9222, "hatch_sess=abc", "https://agent.meta.ai/x")]


def test_maybe_seed_cookies_skips_when_decrypt_fails(monkeypatch):
    monkeypatch.setattr(settings, "enable_cdp_cookie_injection", True)
    async def boom(*args):
        raise AssertionError("injector should not be called")

    def fail_decrypt(value):
        raise ValueError("bad ciphertext")

    monkeypatch.setattr(cloud_login_service, "decrypt_secret", fail_decrypt)
    monkeypatch.setattr(cloud_login_service, "inject_cdp_muse_cookies", boom)
    asyncio.run(cloud_login_service._maybe_seed_cookies(9222, "encrypted", "https://agent.meta.ai/x"))


def test_cdp_cookie_injection_disabled_by_default(monkeypatch):
    """Fork gate: injection is off unless ENABLE_CDP_COOKIE_INJECTION=true."""
    monkeypatch.setattr(settings, "enable_cdp_cookie_injection", False)

    def boom(*args, **kwargs):
        raise AssertionError("CDP endpoint must not be touched while disabled")

    monkeypatch.setattr(cloud_login_cdp.httpx, "AsyncClient", boom)
    ok = asyncio.run(
        cloud_login_cdp.inject_cdp_muse_cookies(9222, "hatch_sess=secret", "https://muse.ai/")
    )
    assert ok is False


def test_maybe_seed_cookies_skips_decrypt_when_disabled(monkeypatch):
    monkeypatch.setattr(settings, "enable_cdp_cookie_injection", False)

    def boom(*args):
        raise AssertionError("cookie must not be decrypted while disabled")

    monkeypatch.setattr(cloud_login_service, "decrypt_secret", boom)
    monkeypatch.setattr(cloud_login_service, "inject_cdp_muse_cookies", boom)
    asyncio.run(cloud_login_service._maybe_seed_cookies(9222, "encrypted", "https://agent.meta.ai/x"))


def test_external_action_reject_sets_rejected_and_agent_idle(agent_factory, admin_headers, client):
    agent = agent_factory()
    group = channel(client, admin_headers, "external-reject")
    with SessionLocal() as db:
        message = Message(
            channel_id=group["id"], sender_type="agent", sender_id=agent["id"],
            sender_name=agent["handle"], msg_type="approval", content="安全登录卡",
            mentions_json="[]", hop_count=1,
        )
        db.add(message)
        db.flush()
        card = InteractionRequest(
            channel_id=group["id"], message_id=message.id, agent_id=agent["id"],
            kind="external_action", title="安全登录卡", description="Sign in",
            action_url="https://agent.meta.ai/connect/browser-credentials#x",
            status="pending", expires_at=utcnow() + timedelta(hours=1),
        )
        db.add(card)
        db.get(Agent, agent["id"]).status = "waiting_human"
        db.commit()
        card_id = card.id
    with SessionLocal() as db:
        payload = InteractionRespond(action="reject")
        result = interaction_service.respond_interaction(
            db, card_id, payload, SimpleNamespace(username="admin")
        )
    assert result.status == "rejected"
    assert result.resolved_by == "admin"
    with SessionLocal() as db:
        assert db.get(Agent, agent["id"]).status == "idle"
