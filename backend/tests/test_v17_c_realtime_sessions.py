"""Tests for v1.7 Subagent C realtime push, VM wake and cloud session management."""

import contextlib
import json
import uuid
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.db import SessionLocal
from app.core.exceptions import AppError, register_exception_handlers
from app.core.security import hash_password
from app.models import User
from app.services import realtime_sessions_service
from app.services.muse_direct import realtime_sessions


class FakeGateway:
    """Gateway double covering JSON calls and bounded subscriptions."""

    def __init__(self, responses=None, records=None):
        self.calls: list[tuple[str, dict]] = []
        self.responses = responses or {}
        self.records = records or []

    def call_json(self, method, path_params=None, body=None, query=None, timeout=None):
        self.calls.append(
            (method, {"path_params": path_params or {}, "body": body or {}, "query": query or {}})
        )
        value = self.responses.get(method, {})
        if isinstance(value, Exception):
            raise value
        return value

    def subscribe_raw(
        self, method, path_params=None, body=None, query=None,
        max_records=100, idle_timeout=10, overall_timeout=120, on_record=None,
    ):
        self.calls.append(
            (
                method,
                {
                    "max_records": max_records,
                    "idle_timeout": idle_timeout,
                    "overall_timeout": overall_timeout,
                },
            )
        )
        return list(self.records)[:max_records]


@contextlib.contextmanager
def fake_session(gateway):
    yield gateway


@pytest.fixture()
def v17c_client(client, admin_headers):
    """Mount only Subagent C's router on a local app against the shared test DB."""
    app = FastAPI()
    register_exception_handlers(app)
    from app.routes import realtime_sessions as routes

    app.include_router(routes.router)
    with TestClient(app) as local_client:
        yield local_client


@pytest.fixture()
def v17c_agent(agent_factory):
    return agent_factory(transport="muse_direct", muse_cookie="hatch_sess=fake-cookie-123")


@pytest.fixture(autouse=True)
def clean_slots():
    realtime_sessions_service.reset_stream_slots()
    yield
    realtime_sessions_service.reset_stream_slots()


def _patch_gateway(monkeypatch, gateway):
    monkeypatch.setattr(realtime_sessions, "_session", lambda *_args, **_kwargs: fake_session(gateway))


def _member_headers(client):
    username = f"member-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(User(username=username, password_hash=hash_password("member-password"), role="member"))
        db.commit()
    login = client.post("/api/auth/login", json={"username": username, "password": "member-password"})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['data']['access_token']}"}


def test_v17c_sessions_list_normalizes_native_shape(v17c_client, v17c_agent, admin_headers, monkeypatch):
    gateway = FakeGateway(
        responses={
            "sessions.list": {
                "sessions": [
                    {
                        "id": "s-1",
                        "title": "主线对话",
                        "channel": "primary",
                        "pinned": True,
                        "archived": False,
                        "is_primary": True,
                        "is_thread": False,
                        "created_at_ms": 1_700_000_000_000,
                        "updated_at_ms": 1_700_000_100_000,
                    },
                    {"id": "", "title": "坏数据"},
                ]
            }
        }
    )
    _patch_gateway(monkeypatch, gateway)
    response = v17c_client.get(f"/api/agents/{v17c_agent['id']}/cloud-sessions", headers=admin_headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["total"] == 1
    row = data["sessions"][0]
    assert row["id"] == "s-1"
    assert row["pinned"] is True and row["archived"] is False
    assert row["channel"] == "primary" and row["is_primary"] is True
    assert row["created_at"].endswith("+00:00") and row["updated_at_ms"] == 1_700_000_100_000


def test_v17c_session_action_rejects_unknown_action(v17c_client, v17c_agent, admin_headers, monkeypatch):
    gateway = FakeGateway()
    _patch_gateway(monkeypatch, gateway)
    response = v17c_client.post(
        f"/api/agents/{v17c_agent['id']}/cloud-sessions/s-1/action",
        json={"action": "explode"},
        headers=admin_headers,
    )
    assert response.status_code == 400, response.text
    assert "不支持" in response.json()["detail"]
    assert gateway.calls == []


def test_v17c_session_action_rename_and_pin(v17c_client, v17c_agent, admin_headers, monkeypatch):
    gateway = FakeGateway()
    _patch_gateway(monkeypatch, gateway)
    pin = v17c_client.post(
        f"/api/agents/{v17c_agent['id']}/cloud-sessions/s-1/action",
        json={"action": "pin"},
        headers=admin_headers,
    )
    assert pin.status_code == 200, pin.text
    assert pin.json()["data"]["action"] == "pin"
    rename = v17c_client.post(
        f"/api/agents/{v17c_agent['id']}/cloud-sessions/s-1/action",
        json={"action": "rename", "title": "新的标题"},
        headers=admin_headers,
    )
    assert rename.status_code == 200, rename.text
    assert gateway.calls[0][0] == "session.pin"
    assert gateway.calls[1][0] == "session.rename"
    assert gateway.calls[1][1]["body"]["title"] == "新的标题"


def test_v17c_wake_never_leaks_tokens(v17c_client, v17c_agent, admin_headers, monkeypatch):
    def fake_control(method, path, cookies, proxy, bearer="", body=None):
        if path == "/api/session":
            assert method == "GET"
            return 200, {"vm_id": "vm-123", "access_token": "stale-session-token"}
        if path == "/api/auth/check":
            assert method == "POST"
            return 200, {"access_token": "control-token"}
        assert path == "/api/hatch/vm/wake"
        assert bearer == "control-token"
        assert body == {"vm_id": "vm-123", "retry_count": 0}
        return 200, {"status": "awake", "access_token": "wake-token", "cookie": "hatch_sess=leak"}

    monkeypatch.setattr(realtime_sessions, "_control_request", fake_control)
    response = v17c_client.post(f"/api/agents/{v17c_agent['id']}/vm/wake", json={}, headers=admin_headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data == {
        "agent_id": v17c_agent["id"],
        "vm_id": "vm-123",
        "status": "awake",
        "awake": True,
        "retryable": False,
        "detail": "",
    }
    body = json.dumps(response.json())
    assert "access_token" not in body and "hatch_sess" not in body and "control-token" not in body


def test_v17c_wake_marks_gateway_502_retryable(v17c_client, v17c_agent, admin_headers, monkeypatch):
    def fake_control(method, path, cookies, proxy, bearer="", body=None):
        if path == "/api/session":
            return 200, {"vm_id": "vm-123"}
        if path == "/api/auth/check":
            return 200, {"access_token": "control-token"}
        return 502, {"message": "vm is still starting"}

    monkeypatch.setattr(realtime_sessions, "_control_request", fake_control)
    response = v17c_client.post(
        f"/api/agents/{v17c_agent['id']}/vm/wake",
        json={"retry_count": 2},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["awake"] is False and data["retryable"] is True
    assert data["detail"] == "vm is still starting"


def test_v17c_subscription_rejects_unknown_topic(v17c_client, v17c_agent, admin_headers):
    response = v17c_client.get(
        f"/api/agents/{v17c_agent['id']}/realtime-stream?topic=pods", headers=admin_headers
    )
    assert response.status_code == 400, response.text
    assert "不支持" in response.json()["detail"]


def test_v17c_subscription_stops_at_max_events(monkeypatch):
    records = [json.dumps({"kind": "tick", "n": index}).encode() for index in range(50)]
    gateway = FakeGateway(records=records)
    _patch_gateway(monkeypatch, gateway)
    events = realtime_sessions.poll_subscription_events(
        SimpleNamespace(id=1), "activity", max_events=3, max_seconds=5.0
    )
    assert len(events) == 3
    assert [event["seq"] for event in events] == [0, 1, 2]
    assert events[0]["data"] == {"kind": "tick", "n": 0}
    assert gateway.calls[0] == (
        "activity.subscribe",
        {"max_records": 3, "idle_timeout": 3.0, "overall_timeout": 5.0},
    )


def test_v17c_subscription_clamps_window(monkeypatch):
    gateway = FakeGateway(records=[json.dumps({"kind": "tick"}).encode()])
    _patch_gateway(monkeypatch, gateway)
    realtime_sessions.poll_subscription_events(SimpleNamespace(id=1), "fs", max_events=0, max_seconds=99)
    assert gateway.calls[0][1]["max_records"] == 20
    assert gateway.calls[0][1]["overall_timeout"] == 25.0
    realtime_sessions.poll_subscription_events(SimpleNamespace(id=1), "fs", max_events=5000, max_seconds=0.1)
    assert gateway.calls[1][1]["max_records"] == realtime_sessions._MAX_EVENTS
    assert gateway.calls[1][1]["overall_timeout"] == 0.5


def test_v17c_stream_requires_two_slots_per_agent(v17c_client, v17c_agent, admin_headers):
    agent_id = v17c_agent["id"]
    assert realtime_sessions_service.acquire_stream_slot(agent_id) is True
    assert realtime_sessions_service.acquire_stream_slot(agent_id) is True
    response = v17c_client.get(f"/api/agents/{agent_id}/realtime-stream?topic=activity", headers=admin_headers)
    assert response.status_code == 429, response.text
    assert "并发" in response.json()["detail"]


def test_v17c_stream_emits_sse_and_releases_slot(
    v17c_client, v17c_agent, admin_headers, monkeypatch
):
    agent_id = v17c_agent["id"]
    monkeypatch.setattr(realtime_sessions_service, "MAX_STREAM_SECONDS", 0.05)
    monkeypatch.setattr(
        realtime_sessions,
        "poll_subscription_events",
        lambda *_args, **_kwargs: [
            {"seq": 0, "topic": "activity", "kind": "tick", "received_at": "t", "data": {"n": 1}}
        ],
    )
    response = v17c_client.get(f"/api/agents/{agent_id}/realtime-stream?topic=activity", headers=admin_headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    assert '"type":"open"' in response.text
    assert '"type":"event"' in response.text
    assert '"type":"closed"' in response.text
    assert realtime_sessions_service.acquire_stream_slot(agent_id) is True
    realtime_sessions_service.release_stream_slot(agent_id)


def test_v17c_all_endpoints_reject_non_admin(v17c_client, v17c_agent, client):
    headers = _member_headers(client)
    agent_id = v17c_agent["id"]
    calls = [
        ("get", f"/api/agents/{agent_id}/cloud-sessions", None),
        ("post", f"/api/agents/{agent_id}/cloud-sessions/s-1/action", {"action": "pin"}),
        ("post", f"/api/agents/{agent_id}/cloud-sessions/poke", {}),
        ("post", f"/api/agents/{agent_id}/native-reactions", {"message_id": "m-1", "emoji": "👍"}),
        ("post", f"/api/agents/{agent_id}/vm/wake", {}),
        ("get", f"/api/agents/{agent_id}/realtime-stream?topic=activity", None),
    ]
    for method, url, body in calls:
        response = getattr(v17c_client, method)(url, json=body, headers=headers) if body is not None else getattr(
            v17c_client, method
        )(url, headers=headers)
        assert response.status_code == 403, f"{url}: {response.text}"
    unauthenticated = v17c_client.get(f"/api/agents/{agent_id}/cloud-sessions")
    assert unauthenticated.status_code == 401, unauthenticated.text


def test_v17c_reaction_rejects_overlong_emoji(v17c_client, v17c_agent, admin_headers, monkeypatch):
    gateway = FakeGateway()
    _patch_gateway(monkeypatch, gateway)
    response = v17c_client.post(
        f"/api/agents/{v17c_agent['id']}/native-reactions",
        json={"message_id": "m-1", "emoji": "x" * 17},
        headers=admin_headers,
    )
    assert response.status_code == 400, response.text
    assert "16" in response.json()["detail"]


def test_v17c_session_action_maps_archive_and_delete(v17c_client, v17c_agent, admin_headers, monkeypatch):
    gateway = FakeGateway()
    _patch_gateway(monkeypatch, gateway)
    for action in ("archive", "unarchive", "delete", "unpin"):
        response = v17c_client.post(
            f"/api/agents/{v17c_agent['id']}/cloud-sessions/s-2/action",
            json={"action": action},
            headers=admin_headers,
        )
        assert response.status_code == 200, response.text
    assert [call[0] for call in gateway.calls] == [
        "session.archive",
        "session.unarchive",
        "session.delete",
        "session.unpin",
    ]


def test_v17c_poke_uses_empty_body_without_session(v17c_client, v17c_agent, admin_headers, monkeypatch):
    gateway = FakeGateway()
    _patch_gateway(monkeypatch, gateway)
    response = v17c_client.post(
        f"/api/agents/{v17c_agent['id']}/cloud-sessions/poke", json={}, headers=admin_headers
    )
    assert response.status_code == 200, response.text
    assert gateway.calls[0][0] == "chat.poke"
    assert gateway.calls[0][1]["body"] == {}
    assert response.json()["data"]["session_id"] is None


def test_v17c_reaction_returns_and_persists_meta_reactions(v17c_client, v17c_agent, admin_headers, monkeypatch):
    import json
    from app.core.db import SessionLocal
    from app.models import Channel, Message

    class _ReactionGateway(FakeGateway):
        def call_json(self, method, *, path_params=None, body=None, timeout=None):
            self.calls.append((method, {"path_params": path_params, "body": body}))
            return {"ok": True, "reactions": [{"emoji": "👍"}, {"emoji": "❤️"}]}

    db = SessionLocal()
    try:
        ch = db.query(Channel).first()
        msg = Message(
            channel_id=ch.id,
            sender_type="agent",
            sender_id=v17c_agent["id"],
            sender_name="muse",
            msg_type="chat",
            content="hi",
            meta_json=json.dumps({"native_message_id": "assistant-msg-test-1"}),
        )
        db.add(msg)
        db.commit()
        msg_id = msg.id
    finally:
        db.close()

    _patch_gateway(monkeypatch, _ReactionGateway())
    response = v17c_client.post(
        f"/api/agents/{v17c_agent['id']}/native-reactions",
        json={"message_id": "assistant-msg-test-1", "emoji": "❤️"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["reactions"] == [
        {"emoji": "👍", "by": "", "agent_id": None},
        {"emoji": "❤️", "by": "", "agent_id": None},
    ]

    db = SessionLocal()
    try:
        saved = db.query(Message).filter(Message.id == msg_id).first()
        assert saved.meta["reactions"] == [
            {"emoji": "👍", "by": "", "agent_id": None},
            {"emoji": "❤️", "by": "", "agent_id": None},
        ]
    finally:
        db.close()
