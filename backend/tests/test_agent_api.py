"""Agent API token, whitelist, ticket/avatar endpoints, admin panel."""

import uuid

from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models import Agent, AgentApiToken, AgentRun, Task
from tests.test_agent_avatar import PNG
from tests.test_task_ticket import _setup


def _rotate(client, headers, agent_id):
    # Rotate via service for the plaintext (panel never returns it).
    from app.services import agent_api_service

    response = client.post(
        f"/api/agents/{agent_id}/api-access/rotate", headers=headers)
    assert response.status_code == 200, response.text
    assert "token" not in response.json()["data"]
    with SessionLocal() as db:
        token, _row = agent_api_service.rotate_token(
            db, db.get(Agent, agent_id))
    return {"token": token}


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_agent_api_ticket_flow_and_whitelist(client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    boss_token = _rotate(client, admin_headers, boss["id"])["token"]
    worker_token = _rotate(client, admin_headers, worker["id"])["token"]
    assert boss_token.startswith("hubagt_")
    # Panel shows masked hash only.
    panel = client.get(
        f"/api/agents/{boss['id']}/api-access", headers=admin_headers
    ).json()["data"]
    assert panel["exists"] and "…" in panel["token_hash_masked"]
    assert boss_token not in str(panel)
    assert panel["permissions"] == {
        "tickets.create": True, "tickets.read": True,
        "tickets.complete": True, "tickets.review": True,
        "avatar.upload": True, "rules.write": True,
        "bridge.connect": True, "tasks.claim": True,
        "tasks.progress": True, "messages.post": True}
    worker_panel = client.get(
        f"/api/agents/{worker['id']}/api-access", headers=admin_headers
    ).json()["data"]
    assert worker_panel["permissions"] == {
        "tickets.create": False, "tickets.read": True,
        "tickets.complete": True, "tickets.review": False,
        "avatar.upload": True, "rules.write": False,
        "bridge.connect": True, "tasks.claim": True,
        "tasks.progress": True, "messages.post": True}
    # Worker cannot create (not supervisor).
    denied = client.post("/api/agent-api/tickets", headers=_auth(worker_token),
                         json={"channel_id": channel["id"], "title": "越权",
                               "detail": "x", "assignee_handle": worker["handle"]})
    assert denied.status_code == 403, denied.text
    # Supervisor creates; worker completes own; supervisor reviews.
    created = client.post("/api/agent-api/tickets", headers=_auth(boss_token),
                          json={"channel_id": channel["id"], "title": "接口单",
                                "detail": "用接口干活",
                                "assignee_handle": worker["handle"]})
    assert created.status_code == 201, created.text
    ticket_id = created.json()["data"]["id"]
    listed = client.get("/api/agent-api/tickets", headers=_auth(worker_token),
                        params={"channel_id": channel["id"]})
    assert [t["id"] for t in listed.json()["data"]["items"]] == [ticket_id]
    done = client.post(f"/api/agent-api/tickets/{ticket_id}/complete",
                       headers=_auth(worker_token), json={"result": "接口结果"})
    assert done.status_code == 200, done.text
    assert done.json()["data"]["status"] == "in_review"
    reviewed = client.post(f"/api/agent-api/tickets/{ticket_id}/review",
                           headers=_auth(boss_token),
                           json={"approved": True, "note": "好"})
    assert reviewed.json()["data"]["status"] == "done"
    # Whitelist off -> 403; revoke -> 401; last_used recorded.
    client.put(f"/api/agents/{worker['id']}/api-access/permissions",
               headers=admin_headers,
               json={"key": "tickets.read", "enabled": False})
    blocked = client.get("/api/agent-api/tickets", headers=_auth(worker_token),
                         params={"channel_id": channel["id"]})
    assert blocked.status_code == 403
    panel = client.get(f"/api/agents/{worker['id']}/api-access",
                       headers=admin_headers).json()["data"]
    assert panel["last_used_at"] is not None
    client.post(f"/api/agents/{worker['id']}/api-access/revoke",
                headers=admin_headers)
    revoked = client.get("/api/agent-api/tickets", headers=_auth(worker_token),
                         params={"channel_id": channel["id"]})
    assert revoked.status_code == 401
    # No token / panel without admin.
    assert client.get("/api/agent-api/tickets",
                      params={"channel_id": channel["id"]}).status_code == 401
    assert client.get(
        f"/api/agents/{boss['id']}/api-access").status_code == 401


def test_agent_api_avatar_upload_own_only(client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    token = _rotate(client, admin_headers, worker["id"])["token"]
    response = client.post(
        "/api/agent-api/avatar", headers=_auth(token),
        files={"file": ("me.png", PNG, "image/png")})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["hub_avatar_url"]
    with SessionLocal() as db:
        assert db.get(Agent, worker["id"]).custom_avatar_file_id
        assert not db.get(Agent, boss["id"]).custom_avatar_file_id
