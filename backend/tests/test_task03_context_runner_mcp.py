"""Task card #3 acceptance tests: context, bridge, interactions, MCP and runner."""

import asyncio
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, AgentRunStep, Channel, InteractionRequest, Message, Task
from app.services import hosted_runner


def assert_envelope(response):
    """Assert the strict success/error envelope."""
    body = response.json()
    assert isinstance(body, dict), body
    assert set(body) in ({"data"}, {"detail"}), body
    return body["data"] if "data" in body else body["detail"]


def _create_channel(client, headers, max_hops=6):
    slug = f"t3-{uuid.uuid4().hex[:10]}"
    response = client.post(
        "/api/channels",
        json={"slug": slug, "name": slug, "topic": "任务卡三", "max_hops": max_hops},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return assert_envelope(response)


def _add_member(client, headers, channel_id, agent_id, auto_reply=True):
    response = client.post(
        f"/api/channels/{channel_id}/members",
        json={"agent_id": agent_id, "auto_reply": auto_reply},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return assert_envelope(response)


def _create_task(client, headers, channel_id, agent_id=None):
    response = client.post(
        "/api/tasks",
        json={
            "channel_id": channel_id,
            "title": f"任务-{uuid.uuid4().hex[:6]}",
            "instruction": "请执行任务卡三验收",
            "assignee_agent_id": agent_id,
            "required_tags": ["coding"],
            "priority": "normal",
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return assert_envelope(response)


def _agent_headers(agent):
    return {"Authorization": f"Bearer {agent['agent_token']}"}


def _handshake(client, agent):
    response = client.post(
        "/api/agent-bridge/handshake",
        json={"client_name": "pytest", "client_version": "1.0", "capabilities": ["chat"], "greeting": "报到"},
        headers=_agent_headers(agent),
    )
    assert response.status_code == 200, response.text
    data = assert_envelope(response)
    nested = data.get("agent", data)
    return {**data, **nested, "agent": nested, "agent_token": agent["agent_token"]}


def _post_message(client, headers, channel_id, content, **extra):
    return client.post(
        f"/api/channels/{channel_id}/messages", json={"content": content, **extra}, headers=headers
    )


def _general_id(client, admin_headers):
    # Channels list newest-first; #general is the oldest, so page through
    # instead of assuming it still fits on the first page.
    page = 1
    while True:
        data = assert_envelope(client.get(
            "/api/channels",
            params={"channel_type": "group", "page": page, "page_size": 100},
            headers=admin_headers))
        for item in data["items"]:
            if item["slug"] == "general":
                return item["id"]
        if page * 100 >= data["total"]:
            raise AssertionError("general channel not found")
        page += 1


def test_handshake_updates_agent_reports_and_broadcasts(client, admin_headers, agent_factory):
    agent = agent_factory(transport="external_mcp")
    assert agent["status"] == "pending_handshake"
    general_id = _general_id(client, admin_headers)
    token = admin_headers["Authorization"].split(" ", 1)[1]
    with client.websocket_connect(f"/api/ws?token={token}") as websocket:
        websocket.send_json({"type": "subscribe", "channel_id": general_id})
        assert websocket.receive_json()["type"] == "ack"
        data = _handshake(client, agent)
        assert data["agent"]["status"] == "idle"
        assert data["agent"]["handshaked_at"] is not None
        assert data["heartbeat_interval_sec"] == 30
        assert data["poll_timeout_sec"] == 25
        assert any(channel["id"] == general_id for channel in data["channels"])
        event = websocket.receive_json()
        assert event["type"] == "event" and event["channel_id"] == general_id
        assert event["event"]["kind"] in ("agent.handshaked", "message.created")
    with SessionLocal() as db:
        stored = db.get(Agent, agent["id"])
        assert stored.status == "idle" and stored.handshaked_at is not None
        report = db.scalar(
            select(Message).where(Message.channel_id == general_id, Message.sender_id == agent["id"])
        )
        assert report is not None and "报到" in report.content


def test_poll_returns_queued_run_with_layered_context(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    task = _create_task(client, admin_headers, channel["id"], agent["id"])
    response = client.get(
        "/api/agent-bridge/poll", params={"timeout": 0.2, "limit": 10}, headers=_agent_headers(agent)
    )
    assert response.status_code == 200, response.text
    data = assert_envelope(response)
    assert data["items"] and data["items"][0]["run"]["task_id"] == task["id"]
    assert data["items"][0]["channel_type"] == "group"
    assert data["items"][0]["context"]["channel_id"] == channel["id"]
    assert data["items"][0]["context"]["tier2"][0]["id"] == task["id"]
    with SessionLocal() as db:
        run = db.scalar(select(AgentRun).where(AgentRun.task_id == task["id"]))
        assert run.status == "running"



def test_poll_wakes_when_task_arrives(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    headers = _agent_headers(agent)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            client.get, "/api/agent-bridge/poll", params={"timeout": 3, "limit": 10}, headers=headers
        )
        time.sleep(0.5)
        task = _create_task(client, admin_headers, channel["id"], agent["id"])
        data = assert_envelope(future.result(timeout=6))
    assert any(item["run"]["task_id"] == task["id"] for item in data["items"])


def test_context_strictly_isolated_between_dm_and_group(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    group = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, group["id"], agent["id"])
    dm = assert_envelope(client.post(f"/api/channels/dm/{agent['id']}", headers=admin_headers))
    _post_message(client, admin_headers, group["id"], "GROUP-SECRET")
    _post_message(client, admin_headers, dm["id"], "DM-SECRET")
    group_context = assert_envelope(
        client.get(f"/api/channels/{group['id']}/context", headers=admin_headers)
    )
    dm_context = assert_envelope(
        client.get(f"/api/channels/{dm['id']}/context", headers=admin_headers)
    )
    assert any("GROUP-SECRET" in item["content"] for item in group_context["tier3"])
    assert not any("DM-SECRET" in item["content"] for item in group_context["tier3"])
    assert any("DM-SECRET" in item["content"] for item in dm_context["tier3"])
    assert not any("GROUP-SECRET" in item["content"] for item in dm_context["tier3"])



def test_agent_bridge_message_posts_and_closes_delivered_run(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    posted = _post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 请回复")
    trigger_id = assert_envelope(posted)["id"]
    inbox = assert_envelope(client.get("/api/agent-bridge/inbox", headers=_agent_headers(agent)))
    assert any(item["run"]["trigger_message_id"] == trigger_id for item in inbox["items"])
    response = client.post(
        f"/api/agent-bridge/channels/{channel['id']}/messages",
        json={"content": "这是外部 Agent 的回复"},
        headers=_agent_headers(agent),
    )
    assert response.status_code == 201, response.text
    data = assert_envelope(response)
    assert data["content"] == "这是外部 Agent 的回复"
    with SessionLocal() as db:
        run = db.scalar(select(AgentRun).where(AgentRun.trigger_message_id == trigger_id))
        assert run.status == "done"


def test_dm_agent_reply_does_not_requeue_itself(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    dm = assert_envelope(client.post(f"/api/channels/dm/{agent['id']}", headers=admin_headers))
    posted = assert_envelope(_post_message(client, admin_headers, dm["id"], "私聊请回复"))
    assert posted["triggered_agent_ids"] == [agent["id"]]
    _ = assert_envelope(client.get("/api/agent-bridge/inbox", headers=_agent_headers(agent)))
    response = client.post(
        f"/api/agent-bridge/channels/{dm['id']}/messages",
        json={"content": "私聊回复"},
        headers=_agent_headers(agent),
    )
    assert response.status_code == 201, response.text
    with SessionLocal() as db:
        runs = list(db.scalars(select(AgentRun).where(AgentRun.channel_id == dm["id"], AgentRun.agent_id == agent["id"])).all())
        assert len(runs) == 1
        assert runs[0].status == "done"


def test_context_pin_is_visible_in_tier1(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    pinned = client.post(
        f"/api/channels/{channel['id']}/context",
        json={"kind": "decision", "content": "决定：使用 SQLite WAL", "trust": "high"},
        headers=admin_headers,
    )
    assert pinned.status_code == 201, pinned.text
    item = assert_envelope(pinned)
    bundle = assert_envelope(client.get(f"/api/channels/{channel['id']}/context", headers=admin_headers))
    assert bundle["tier1"][0]["id"] == item["id"]


def test_unjoined_agent_gets_403(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    channel = _create_channel(client, admin_headers)
    response = client.post(
        "/api/agent-bridge/interactions",
        json={"channel_id": channel["id"], "kind": "approval", "title": "越权", "description": "不应通过"},
        headers=_agent_headers(agent),
    )
    assert response.status_code == 403
    assert isinstance(assert_envelope(response), str)


def test_approval_approve_and_reject_restore_task_and_agent(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    task = _create_task(client, admin_headers, channel["id"], agent["id"])
    created = client.post(
        "/api/agent-bridge/interactions",
        json={"channel_id": channel["id"], "task_id": task["id"], "kind": "approval",
              "title": "请批准", "description": "需要批准", "ttl_seconds": 600},
        headers=_agent_headers(agent),
    )
    assert created.status_code == 201, created.text
    interaction = assert_envelope(created)
    assert interaction["status"] == "pending"
    listed = assert_envelope(
        client.get("/api/interactions", params={"status": "pending", "channel_id": channel["id"]}, headers=admin_headers)
    )
    assert any(item["id"] == interaction["id"] for item in listed["items"])
    approved = assert_envelope(
        client.post(f"/api/interactions/{interaction['id']}/respond", json={"action": "approve", "note": "同意"}, headers=admin_headers)
    )
    assert approved["status"] == "approved" and approved["decision_note"] == "同意"
    with SessionLocal() as db:
        assert db.get(Task, task["id"]).status == "running"
        assert db.get(Agent, agent["id"]).status == "working"
    duplicate = client.post(
        f"/api/interactions/{interaction['id']}/respond", json={"action": "approve"}, headers=admin_headers
    )
    assert duplicate.status_code == 409


def test_external_action_continue_and_ownership(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    other = _handshake(client, agent_factory())
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    created = client.post(
        "/api/agent-bridge/interactions",
        json={"channel_id": channel["id"], "kind": "external_action", "title": "去 App 确认",
              "description": "手动操作", "action_url": "https://example.test/action"},
        headers=_agent_headers(agent),
    )
    assert created.status_code == 201, created.text
    interaction = assert_envelope(created)
    forbidden = client.get(
        f"/api/agent-bridge/interactions/{interaction['id']}", headers=_agent_headers(other)
    )
    assert forbidden.status_code == 403
    own = assert_envelope(
        client.get(f"/api/agent-bridge/interactions/{interaction['id']}", headers=_agent_headers(agent))
    )
    assert own["id"] == interaction["id"]
    continued = assert_envelope(
        client.post(f"/api/interactions/{interaction['id']}/respond", json={"action": "continue"}, headers=admin_headers)
    )
    assert continued["status"] == "continued"


def test_mcp_tools_list_and_calls(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    headers = _agent_headers(agent)
    init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, headers=headers)
    assert init.status_code == 200 and init.json()["result"]["serverInfo"]["name"] == "muse-hub"
    listed = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=headers)
    tools = listed.json()["result"]["tools"]
    assert len(tools) == 14 and {tool["name"] for tool in tools} >= {"handshake", "claim_task", "request_interaction", "read_channel_messages", "read_dm_messages", "list_channel_tasks", "get_task_detail"}
    called = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_channels", "arguments": {}}},
        headers=headers,
    )
    result = called.json()["result"]
    assert result["isError"] is False
    assert any(item["id"] == channel["id"] for item in result["structuredContent"])
    context = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 4, "method": "tools/call",
              "params": {"name": "get_channel_context", "arguments": {"channel_id": channel["id"]}}},
        headers=headers,
    )
    assert context.json()["result"]["structuredContent"]["channel_id"] == channel["id"]


def test_invalid_agent_token_is_401(client):
    assert client.get("/api/agent-bridge/inbox").status_code == 401
    response = client.get("/api/agent-bridge/inbox", headers={"Authorization": "Bearer not-a-real-token"})
    assert response.status_code == 401


def test_agent_websocket_rejects_invalid_and_accepts_ping(client, agent_factory):
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("/api/ws/agent?token=bad"):
            pass
    assert error.value.code == 4401
    agent = agent_factory()
    with client.websocket_connect(f"/api/ws/agent?token={agent['agent_token']}") as websocket:
        assert websocket.receive_json()["type"] == "ready"
        websocket.send_json({"type": "ping"})
        assert websocket.receive_json() == {"type": "pong"}


def test_agent_websocket_receives_channel_events(client, admin_headers, agent_factory):
    agent = _handshake(client, agent_factory())
    general_id = _general_id(client, admin_headers)
    with client.websocket_connect(f"/api/ws/agent?token={agent['agent_token']}") as websocket:
        assert websocket.receive_json()["type"] == "ready"
        response = _post_message(client, admin_headers, general_id, "Agent WS 事件测试")
        assert response.status_code == 201, response.text
        event = websocket.receive_json()
        assert event["type"] == "event" and event["channel_id"] == general_id
        assert event["event"]["kind"] in ("message.created", "agent.run", "agent.status")


def test_hosted_runner_calls_wb2api_and_posts_reply(client, admin_headers, agent_factory, monkeypatch):
    agent = agent_factory(transport="hosted", model_id="mock-model")
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    task = _create_task(client, admin_headers, channel["id"], agent["id"])
    calls = []

    async def fake_wb2api(agent_obj, task_obj, context):
        calls.append((agent_obj.id, task_obj.id, context["channel_id"]))
        return "这是 hosted 回复"

    monkeypatch.setattr(hosted_runner, "_call_wb2api", fake_wb2api)
    processed = asyncio.run(hosted_runner.run_once(limit_per_agent=3))
    assert processed >= 1 and any(call[1] == task["id"] for call in calls)
    with SessionLocal() as db:
        stored = db.get(Task, task["id"])
        assert stored.status == "done" and stored.result_summary == "这是 hosted 回复"
        messages = list(db.scalars(select(Message).where(Message.channel_id == channel["id"], Message.sender_type == "agent")).all())
        assert any(message.content == "这是 hosted 回复" for message in messages)
        steps = list(db.scalars(select(AgentRunStep).where(AgentRunStep.run_id == db.scalar(select(AgentRun.id).where(AgentRun.task_id == task["id"])))).all())
        assert {step.kind for step in steps} >= {"context", "message"}


def test_handshake_accepts_empty_body(client, agent_factory):
    agent = agent_factory(transport="external_mcp")
    response = client.post("/api/agent-bridge/handshake", headers=_agent_headers(agent))
    assert response.status_code == 200, response.text
    data = assert_envelope(response)
    assert data["status"] == "idle" and data["handshaked_at"] is not None


def test_hosted_runner_processes_plain_group_chat_run(client, admin_headers, agent_factory, monkeypatch):
    agent = agent_factory(transport="hosted", model_id="mock-model")
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    posted = _post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 你好")
    assert posted.status_code == 201, posted.text
    calls = []

    async def fake_wb2api(agent_obj, task_obj, context):
        calls.append((agent_obj.id, task_obj.id, context["channel_id"]))
        return "这是群聊 hosted 回复"

    monkeypatch.setattr(hosted_runner, "_call_wb2api", fake_wb2api)
    processed = asyncio.run(hosted_runner.run_once(limit_per_agent=3))
    assert processed >= 1 and any(call[0] == agent["id"] and call[1] is None for call in calls)
    with SessionLocal() as db:
        runs = list(db.scalars(select(AgentRun).where(AgentRun.agent_id == agent["id"])).all())
        assert any(run.status == "done" for run in runs)
        messages = list(db.scalars(select(Message).where(Message.channel_id == channel["id"])).all())
        assert any(message.content == "这是群聊 hosted 回复" for message in messages)


def test_context_summarizes_every_twenty_messages(client, admin_headers):
    channel = _create_channel(client, admin_headers)
    for index in range(20):
        response = _post_message(client, admin_headers, channel["id"], f"摘要测试消息 {index}")
        assert response.status_code == 201, response.text
    bundle = assert_envelope(client.get(f"/api/channels/{channel['id']}/context", headers=admin_headers))
    assert bundle["summary"] is not None
    assert bundle["summary"]["kind"] == "thread_summary"
    assert len(bundle["summary"]["source_message_ids"]) == 20
    assert any(item["kind"] == "thread_summary" for item in bundle["tier1"])


def test_poll_delivers_resolved_interaction_only_once(client, admin_headers, agent_factory):
    """A resolved card must wake /poll once, then stay silent for later polls."""
    agent = _handshake(client, agent_factory())
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    created = client.post(
        "/api/agent-bridge/interactions",
        json={"channel_id": channel["id"], "kind": "external_action",
              "title": "只提醒一次", "description": "处理后继续"},
        headers=_agent_headers(agent),
    )
    assert created.status_code == 201, created.text
    interaction = assert_envelope(created)
    resolved = client.post(
        f"/api/interactions/{interaction['id']}/respond",
        json={"action": "continue"}, headers=admin_headers,
    )
    assert resolved.status_code == 200, resolved.text
    first = assert_envelope(client.get(
        "/api/agent-bridge/poll", params={"timeout": 0.3}, headers=_agent_headers(agent)
    ))
    assert [item["id"] for item in first["interactions"]] == [interaction["id"]]
    with SessionLocal() as db:
        assert db.get(InteractionRequest, interaction["id"]).notified_at is not None
    second = assert_envelope(client.get(
        "/api/agent-bridge/poll", params={"timeout": 0.3}, headers=_agent_headers(agent)
    ))
    assert second["timeout"] is True
    assert second["interactions"] == []


def test_approval_preserves_lease_for_progress_and_complete(client, admin_headers, agent_factory):
    """Approval must keep the original lease usable until completion."""
    agent = _handshake(client, agent_factory())
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    task = _create_task(client, admin_headers, channel["id"], agent["id"])
    claimed = client.post(
        f"/api/agent-bridge/tasks/{task['id']}/claim", headers=_agent_headers(agent)
    )
    assert claimed.status_code == 200, claimed.text
    claimed_data = assert_envelope(claimed)
    lease_token = claimed_data["lease_token"]
    assert lease_token

    created = client.post(
        "/api/agent-bridge/interactions",
        json={"channel_id": channel["id"], "task_id": task["id"], "kind": "approval",
              "title": "审批后继续", "description": "保留租约"},
        headers=_agent_headers(agent),
    )
    assert created.status_code == 201, created.text
    interaction = assert_envelope(created)
    approved = client.post(
        f"/api/interactions/{interaction['id']}/respond",
        json={"action": "approve"}, headers=admin_headers,
    )
    assert approved.status_code == 200, approved.text
    progress = client.post(
        f"/api/agent-bridge/tasks/{task['id']}/progress",
        json={"lease_token": lease_token, "progress": 60, "current_step": "继续执行"},
        headers=_agent_headers(agent),
    )
    assert progress.status_code == 200, progress.text
    completed = client.post(
        f"/api/agent-bridge/tasks/{task['id']}/complete",
        json={"lease_token": lease_token, "status": "done", "result_summary": "审批闭环完成"},
        headers=_agent_headers(agent),
    )
    assert completed.status_code == 200, completed.text
    with SessionLocal() as db:
        stored = db.get(Task, task["id"])
        assert stored.status == "done" and stored.lease_token is None
        assert db.get(Agent, agent["id"]).status == "idle"


def test_hosted_runner_cancels_run_after_task_assignment_conflict(client, admin_headers, agent_factory):
    owner = agent_factory(transport="hosted", model_id="mock-model")
    loser = agent_factory(transport="hosted", model_id="mock-model")
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], owner["id"])
    _add_member(client, admin_headers, channel["id"], loser["id"])
    task = _create_task(client, admin_headers, channel["id"], owner["id"])

    with SessionLocal() as db:
        card = db.scalar(
            select(Message).where(Message.task_id == task["id"], Message.msg_type == "task_card")
        )
        run = AgentRun(
            channel_id=channel["id"],
            trigger_message_id=card.id,
            task_id=task["id"],
            agent_id=loser["id"],
            trigger_type="task",
            status="queued",
            hop_count=0,
        )
        db.add(run)
        db.commit()
        assert hosted_runner._prepare_run(db, run, db.get(Agent, loser["id"])) is None
        stored = db.get(AgentRun, run.id)
        assert stored.status == "cancelled" and stored.error_detail == "task_claimed_by_other"

    assert_envelope(
        client.patch(f"/api/tasks/{task['id']}", json={"status": "cancelled"}, headers=admin_headers)
    )


def test_hosted_runner_pool_task_executes_once(client, admin_headers, agent_factory, monkeypatch):
    first = agent_factory(transport="hosted", model_id="mock-model")
    second = agent_factory(transport="hosted", model_id="mock-model")
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], first["id"])
    _add_member(client, admin_headers, channel["id"], second["id"])
    task = _create_task(client, admin_headers, channel["id"])
    calls = []

    async def fake_wb2api(agent_obj, task_obj, context):
        calls.append((agent_obj.id, task_obj.id))
        return "抢单池唯一回复"

    monkeypatch.setattr(hosted_runner, "_call_wb2api", fake_wb2api)
    processed = asyncio.run(hosted_runner.run_once(limit_per_agent=3))
    assert processed >= 1
    assert len(calls) == 1
    assert calls[0][1] == task["id"]
    with SessionLocal() as db:
        stored = db.get(Task, task["id"])
        assert stored.status == "done" and stored.assignee_agent_id in (first["id"], second["id"])
        runs = list(db.scalars(select(AgentRun).where(AgentRun.task_id == task["id"])).all())
        assert sorted(run.status for run in runs) == ["cancelled", "done"]


def test_hosted_runner_broadcasts_message_created_in_realtime(client, admin_headers, agent_factory, monkeypatch):
    """The hosted reply must be visible to browser WebSocket subscribers immediately."""
    agent = agent_factory(transport="hosted", model_id="mock-model")
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    posted = _post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 实时回复")
    assert posted.status_code == 201, posted.text

    async def fake_wb2api(agent_obj, task_obj, context):
        return "托管实时回复"

    monkeypatch.setattr(hosted_runner, "_call_wb2api", fake_wb2api)
    token = admin_headers["Authorization"].split(" ", 1)[1]
    with client.websocket_connect(f"/api/ws?token={token}") as websocket:
        websocket.send_json({"type": "subscribe", "channel_id": channel["id"]})
        assert websocket.receive_json()["type"] == "ack"
        processed = asyncio.run(hosted_runner.run_once(limit_per_agent=3))
        assert processed >= 1
        # Seen-reaction message.updated lands first; drain to the reply.
        event = websocket.receive_json()
        while event["event"]["kind"] != "message.created":
            assert event["event"]["kind"] in ("message.updated", "agent.status", "agent.run")
            event = websocket.receive_json()
        assert event["type"] == "event" and event["channel_id"] == channel["id"]
        assert event["event"]["payload"]["content"] == "托管实时回复"
