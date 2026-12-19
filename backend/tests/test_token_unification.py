"""Token unification (#37): one scoped, expiring token; hubctl gone.

The hubagt_ token issued at agent creation authenticates the agent
API, bridge/MCP/pull and the agent WebSocket. The raw muse_ bridge
token and hubctl bridge JWT no longer authenticate, bridge scopes
gate the external transports, and expiry closes every channel until
admin rotates.
"""

from datetime import timedelta

import pytest
from fastapi import WebSocketDisconnect

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Agent
from app.models.base import utcnow
from app.services import agent_api_service
from tests.test_task_ticket import _setup


def _auth(agent):
    return {"Authorization": f"Bearer {agent['agent_token']}"}


def _set_scope(client, admin_headers, agent_id, key, enabled):
    response = client.put(
        f"/api/agents/{agent_id}/api-access/permissions",
        headers=admin_headers, json={"key": key, "enabled": enabled})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _expire(agent_id, when):
    with SessionLocal() as db:
        row = agent_api_service.get_token_row(db, agent_id)
        row.expires_at = when
        db.commit()


def test_one_token_for_api_bridge_and_ws(client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    assert worker["agent_token"].startswith("hubagt_")
    # Bridge transport with the creation token.
    listed = client.get("/api/agent-bridge/channels", headers=_auth(worker))
    assert listed.status_code == 200, listed.text
    assert channel["id"] in [row["id"] for row in listed.json()["data"]]
    # Agent API with the same token.
    tickets = client.get(
        f"/api/agent-api/tickets?channel_id={channel['id']}",
        headers=_auth(worker))
    assert tickets.status_code == 200, tickets.text
    # Agent WebSocket with the same token.
    with client.websocket_connect(
            f"/api/ws/agent?token={worker['agent_token']}") as websocket:
        assert websocket.receive_json()["type"] == "ready"
    # Panel: expiry stamped from the configured TTL, bridge scopes open.
    panel = client.get(f"/api/agents/{worker['id']}/api-access",
                       headers=admin_headers).json()["data"]
    assert panel["exists"] and panel["expired"] is False
    assert panel["expires_at"] is not None
    for scope in ("bridge.connect", "tasks.claim", "tasks.progress",
                  "messages.post"):
        assert panel["permissions"][scope] is True
    with SessionLocal() as db:
        row = agent_api_service.get_token_row(db, worker["id"])
        expected = utcnow() + timedelta(days=settings.agent_token_ttl_days)
        expires = row.expires_at
        if expires.tzinfo is None:  # SQLite returns naive UTC
            from datetime import timezone

            expires = expires.replace(tzinfo=timezone.utc)
        assert abs((expires - expected).total_seconds()) < 3600
        # Legacy mirror follows the unified token (rollback safety).
        assert db.get(Agent, worker["id"]).token_hash == row.token_hash
    assert boss["agent_token"] != worker["agent_token"]


def test_bridge_scopes_gate_transport_and_commands(
        client, admin_headers, agent_factory):
    _boss, worker, channel = _setup(client, admin_headers, agent_factory)
    # messages.post off: transport connects, posting is refused.
    _set_scope(client, admin_headers, worker["id"], "messages.post", False)
    assert client.get("/api/agent-bridge/channels",
                      headers=_auth(worker)).status_code == 200
    denied = client.post(
        f"/api/agent-bridge/channels/{channel['id']}/messages",
        headers=_auth(worker), json={"content": "不该发出去"})
    assert denied.status_code == 403, denied.text
    assert "messages.post" in denied.json()["detail"]
    # bridge.connect off: whole external transport closes, API stays.
    _set_scope(client, admin_headers, worker["id"], "bridge.connect", False)
    closed = client.get("/api/agent-bridge/channels", headers=_auth(worker))
    assert closed.status_code == 403, closed.text
    assert "bridge.connect" in closed.json()["detail"]
    assert client.get(
        f"/api/agent-api/tickets?channel_id={channel['id']}",
        headers=_auth(worker)).status_code == 200
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect(
                f"/api/ws/agent?token={worker['agent_token']}"):
            pass
    assert error.value.code == 4401
    # Re-opening restores the transport without a rotate.
    _set_scope(client, admin_headers, worker["id"], "bridge.connect", True)
    _set_scope(client, admin_headers, worker["id"], "messages.post", True)
    assert client.get("/api/agent-bridge/channels",
                      headers=_auth(worker)).status_code == 200


def test_expired_token_closes_every_channel_until_rotate(
        client, admin_headers, agent_factory):
    _boss, worker, channel = _setup(client, admin_headers, agent_factory)
    _expire(worker["id"], utcnow() - timedelta(days=1))
    bridge = client.get("/api/agent-bridge/channels", headers=_auth(worker))
    assert bridge.status_code == 401, bridge.text
    api = client.get(f"/api/agent-api/tickets?channel_id={channel['id']}",
                     headers=_auth(worker))
    assert api.status_code == 401, api.text
    assert "过期" in api.json()["detail"]
    panel = client.get(f"/api/agents/{worker['id']}/api-access",
                       headers=admin_headers).json()["data"]
    assert panel["expired"] is True
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
                f"/api/ws/agent?token={worker['agent_token']}"):
            pass
    # Marker commands are denied too (authorize sees the expiry).
    from app.core.exceptions import ForbiddenError
    from app.models import Channel
    from app.services import command_auth_service

    with SessionLocal() as db:
        with pytest.raises(ForbiddenError, match="已过期"):
            command_auth_service.authorize(
                db, db.get(Agent, worker["id"]), "tickets.read",
                db.get(Channel, channel["id"]))
    # Rotate revives with a fresh deadline; old token stays dead.
    rotated = client.post(f"/api/agents/{worker['id']}/rotate-token",
                          headers=admin_headers)
    assert rotated.status_code == 200, rotated.text
    new_token = rotated.json()["data"]["agent_token"]
    assert new_token.startswith("hubagt_") and new_token != worker["agent_token"]
    assert client.get("/api/agent-bridge/channels",
                      headers=_auth(worker)).status_code == 401
    assert client.get(
        "/api/agent-bridge/channels",
        headers={"Authorization": f"Bearer {new_token}"}).status_code == 200


def test_legacy_row_without_expiry_works_until_rotate(
        client, admin_headers, agent_factory):
    _boss, worker, _channel = _setup(client, admin_headers, agent_factory)
    _expire(worker["id"], None)  # pre-unification row: no deadline
    assert client.get("/api/agent-bridge/channels",
                      headers=_auth(worker)).status_code == 200
    panel = client.get(f"/api/agents/{worker['id']}/api-access",
                       headers=admin_headers).json()["data"]
    assert panel["expires_at"] is None and panel["expired"] is False
    client.post(f"/api/agents/{worker['id']}/api-access/rotate",
                headers=admin_headers)
    panel = client.get(f"/api/agents/{worker['id']}/api-access",
                       headers=admin_headers).json()["data"]
    assert panel["expires_at"] is not None and panel["expired"] is False


def test_hubctl_endpoints_are_gone(client, admin_headers, agent_factory):
    worker = agent_factory()
    for method, path in (
            ("get", f"/api/agents/{worker['id']}/hubctl-status"),
            ("post", f"/api/agents/{worker['id']}/hubctl-repair")):
        response = getattr(client, method)(path, headers=admin_headers)
        assert response.status_code in (404, 405), response.text


def test_revoke_clears_vm_config(client, admin_headers, agent_factory, monkeypatch):
    from app.services import muse_direct_client

    _boss, worker, _channel = _setup(client, admin_headers, agent_factory)
    with SessionLocal() as db:
        db.get(Agent, worker["id"]).transport = "muse_direct"
        db.commit()
    deleted = []
    monkeypatch.setattr(
        muse_direct_client, "delete_workspace_file",
        lambda agent, path: deleted.append((agent.id, path)) or {"ok": True})
    response = client.post(
        f"/api/agents/{worker['id']}/api-access/revoke", headers=admin_headers)
    assert response.status_code == 200, response.text
    assert deleted == [(worker["id"], "workspace/hub-api.json")]
