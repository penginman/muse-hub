"""Unified command authorization across API / marker / bridge / MCP.

The whitelist used to govern only the agent API; the same capability via
a chat marker, the bridge or MCP bypassed it, and revoking the token
closed only one transport. These tests pin every path to authorize().
"""

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.exceptions import ForbiddenError
from app.models import Agent, Channel, Message, Task
from app.schemas.bridge import AgentMessageIn, TaskCompleteIn
from app.services import (
    agent_api_service, bridge_service, command_auth_service, media_service,
)
from tests.test_agent_avatar import PNG
from tests.test_task_ticket import _feedback_texts, _post_as, _setup


def _grant(agent_id, **permissions):
    """Ensure a token row, then apply explicit whitelist toggles.

    Creation already issues the unified token, so do not rotate here:
    that would invalidate the creation token the bridge headers use.
    """
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        if agent_api_service.get_token_row(db, agent_id) is None:
            agent_api_service.rotate_token(db, agent)
        if permissions:
            agent_api_service.set_permissions(db, agent, permissions)


def _revoke(agent_id):
    with SessionLocal() as db:
        agent_api_service.revoke_token(db, db.get(Agent, agent_id))


def _bridge_headers(agent):
    return {"Authorization": f"Bearer {agent['agent_token']}"}


def _make_ticket(boss, worker, channel, title="统一授权单"):
    _post_as(boss["id"], channel["id"],
             f"标题：{title}\n负责人：@{worker['handle']}\n详情：做事")
    with SessionLocal() as db:
        task = db.scalar(select(Task).where(
            Task.channel_id == channel["id"], Task.title == title))
        assert task is not None
        return task.id


def test_authorize_unknown_revoked_and_grant_never_overrides_identity(
        client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    with SessionLocal() as db:
        row = db.get(Channel, channel["id"])
        worker_row = db.get(Agent, worker["id"])
        with pytest.raises(ForbiddenError, match="未知命令"):
            command_auth_service.authorize(db, worker_row, "tickets.delete", row)
        # No token row: role defaults apply (member cannot create);
        # the denial names the identity reason, who can act.
        with pytest.raises(ForbiddenError, match="只有频道主管"):
            command_auth_service.authorize(db, worker_row, "tickets.create", row)
    # Granting the whitelist cap never overrides the supervisor identity.
    _grant(worker["id"], **{"tickets.create": True})
    with SessionLocal() as db:
        with pytest.raises(ForbiddenError, match="只有频道主管"):
            command_auth_service.authorize(
                db, db.get(Agent, worker["id"]), "tickets.create",
                db.get(Channel, channel["id"]))
    _revoke(worker["id"])
    with SessionLocal() as db:
        with pytest.raises(ForbiddenError, match="已被吊销"):
            command_auth_service.authorize(
                db, db.get(Agent, worker["id"]), "tickets.read",
                db.get(Channel, channel["id"]))


def test_marker_create_and_complete_respect_whitelist(
        client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    # Supervisor with tickets.create toggled off cannot create by marker.
    _grant(boss["id"], **{"tickets.create": False})
    _post_as(boss["id"], channel["id"],
             f"标题：被拦单\n负责人：@{worker['handle']}\n详情：做事")
    with SessionLocal() as db:
        assert db.scalar(select(Task).where(
            Task.channel_id == channel["id"])) is None
    assert any("权限白名单未开放 tickets.create" in text
               for text in _feedback_texts(channel["id"]))
    # Re-open create, make a ticket, then block the worker's completion.
    _grant(boss["id"], **{"tickets.create": True})
    ticket_id = _make_ticket(boss, worker, channel)
    _grant(worker["id"], **{"tickets.complete": False})
    _post_as(worker["id"], channel["id"], f"任务完成 #{ticket_id}\n做完了")
    with SessionLocal() as db:
        assert db.get(Task, ticket_id).status in ("pending", "running")
    assert any("权限白名单未开放 tickets.complete" in text
               for text in _feedback_texts(channel["id"]))


def test_marker_review_and_avatar_respect_whitelist_and_revocation(
        client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    ticket_id = _make_ticket(boss, worker, channel)
    _post_as(worker["id"], channel["id"], f"任务完成 #{ticket_id}\n做完了")
    # Supervisor review toggled off: marker review is refused visibly.
    _grant(boss["id"], **{"tickets.review": False})
    _post_as(boss["id"], channel["id"], f"任务审查 #{ticket_id} 通过\n好")
    with SessionLocal() as db:
        assert db.get(Task, ticket_id).status == "waiting_human"
    assert any("权限白名单未开放 tickets.review" in text
               for text in _feedback_texts(channel["id"]))
    # Avatar marker with avatar.upload off: notice, avatar unchanged.
    _grant(worker["id"], **{"avatar.upload": False})
    image = media_service.save_bytes(PNG, "face.png", "image/png")
    with SessionLocal() as db:
        agent = db.get(Agent, worker["id"])
        _message, result = bridge_service.post_message(
            db, agent, channel["id"], AgentMessageIn(content="【设置头像】"),
            meta={"attachments": [image]})
        assert "agent_avatar_update" not in result
        assert db.get(Agent, worker["id"]).custom_avatar_file_id is None
        notices = list(db.scalars(select(Message).where(
            Message.channel_id == channel["id"],
            Message.sender_type == "system")).all())
        assert any("设置头像标记未生效" in n.content for n in notices)
    # Revoked supervisor cannot review by marker either.
    _grant(boss["id"], **{"tickets.review": True})
    _revoke(boss["id"])
    _post_as(boss["id"], channel["id"], f"任务审查 #{ticket_id} 通过\n好")
    with SessionLocal() as db:
        assert db.get(Task, ticket_id).status == "waiting_human"
    assert any("已被吊销" in text for text in _feedback_texts(channel["id"]))


def test_bridge_and_mcp_complete_and_read_respect_whitelist(
        client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    ticket_id = _make_ticket(boss, worker, channel)
    # Claim through the bridge, then complete with the permission off.
    claimed = client.post(
        f"/api/agent-bridge/tasks/{ticket_id}/claim",
        headers=_bridge_headers(worker))
    assert claimed.status_code == 200, claimed.text
    lease = claimed.json()["data"]["lease_token"]
    _grant(worker["id"], **{"tickets.complete": False, "tickets.read": False})
    denied = client.post(
        f"/api/agent-bridge/tasks/{ticket_id}/complete",
        headers=_bridge_headers(worker),
        json={"lease_token": lease, "status": "done",
              "result_summary": "桥完成"})
    assert denied.status_code == 403, denied.text
    # MCP complete_task hits the same gate (tool error, not success).
    mcp = client.post("/mcp", headers=_bridge_headers(worker), json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "complete_task", "arguments": {
            "task_id": ticket_id, "lease_token": lease, "status": "done",
            "result_summary": "MCP完成"}}})
    assert mcp.json()["result"]["isError"] is True
    assert "tickets.complete" in mcp.json()["result"]["content"][0]["text"]
    # Task reads via bridge pull and MCP list respect tickets.read.
    listed = client.get("/api/agent-bridge/tasks",
                        params={"channel_id": channel["id"]},
                        headers=_bridge_headers(worker))
    assert listed.status_code == 403, listed.text
    mcp_list = client.post("/mcp", headers=_bridge_headers(worker), json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "list_channel_tasks",
                   "arguments": {"channel_id": channel["id"]}}})
    assert mcp_list.json()["result"]["isError"] is True
    with SessionLocal() as db:
        assert db.get(Task, ticket_id).status == "running"


def test_revocation_closes_bridge_and_mcp_transports(
        client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    ticket_id = _make_ticket(boss, worker, channel)
    _grant(worker["id"])
    _revoke(worker["id"])
    headers = _bridge_headers(worker)
    for response in (
        client.get("/api/agent-bridge/inbox", headers=headers),
        client.post(f"/api/agent-bridge/tasks/{ticket_id}/claim",
                    headers=headers),
        client.post(f"/api/agent-bridge/channels/{channel['id']}/messages",
                    headers=headers, json={"content": "还在吗"}),
        client.get("/api/agent-bridge/tasks", headers=headers),
        client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "post_message", "arguments": {
                "channel_id": channel["id"], "content": "MCP还在吗"}}}),
    ):
        # The revoked token itself no longer authenticates (401);
        # service-level calls below still hit the authorize gate.
        assert response.status_code == 401, response.text
    # Service-level claim/complete are gated too (internal callers that
    # bypass HTTP cannot resurrect a revoked agent).
    with SessionLocal() as db:
        agent = db.get(Agent, worker["id"])
        with pytest.raises(ForbiddenError, match="已被吊销"):
            bridge_service.claim_task(db, ticket_id, agent)
        with pytest.raises(ForbiddenError, match="已被吊销"):
            bridge_service.complete_task(
                db, ticket_id, agent,
                TaskCompleteIn(lease_token="x", status="done",
                               result_summary="x"))
