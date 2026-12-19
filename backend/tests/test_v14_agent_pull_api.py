"""V14 agent pull API and MCP tool acceptance tests."""

import io
import uuid

from app.core.db import SessionLocal
from app.main import app
from app.models import Agent, Task
from app.routes.agent_pull import router as agent_pull_router


def _mount_pull_router() -> None:
    """Mount the new read-only router when main.py has not integrated it yet."""
    paths = {(getattr(route, "path", ""), "GET" in getattr(route, "methods", set())) for route in app.routes}
    if ("/api/agent-bridge/channels", True) not in paths:
        app.router.routes[0:0] = list(agent_pull_router.routes)


_mount_pull_router()


def _body(response):
    assert set(response.json()) == {"data"}, response.text
    return response.json()["data"]


def _detail(response):
    assert set(response.json()) == {"detail"}, response.text
    return response.json()["detail"]


def _agent_headers(agent):
    return {"Authorization": f"Bearer {agent['agent_token']}"}


def _channel(client, headers):
    slug = f"pull-{uuid.uuid4().hex[:10]}"
    response = client.post(
        "/api/channels",
        json={"slug": slug, "name": slug, "topic": "pull test", "max_hops": 6},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return _body(response)


def _add_member(client, headers, channel_id, agent_id):
    response = client.post(
        f"/api/channels/{channel_id}/members",
        json={"agent_id": agent_id, "auto_reply": True},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return _body(response)


def _post(client, headers, channel_id, content, **extra):
    response = client.post(
        f"/api/channels/{channel_id}/messages",
        json={"content": content, **extra},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return _body(response)


def _task(client, headers, channel_id, agent_id=None, **extra):
    payload = {
        "channel_id": channel_id,
        "title": f"pull-task-{uuid.uuid4().hex[:6]}",
        "instruction": "pull api acceptance",
        "assignee_agent_id": agent_id,
        "required_tags": ["test"],
        "priority": "normal",
        **extra,
    }
    response = client.post("/api/tasks", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return _body(response)


def _dm(client, headers, agent_id):
    response = client.post(f"/api/channels/dm/{agent_id}", headers=headers)
    assert response.status_code == 200, response.text
    return _body(response)


def _upload(client, headers, name="pull.txt", data=b"pull-bytes", mime="text/plain"):
    response = client.post("/api/media/upload", files={"file": (name, data, mime)}, headers=headers)
    assert response.status_code == 200, response.text
    return _body(response)


def test_unified_token_authenticates_and_rotation_revokes(client, admin_headers, agent_factory):
    agent = agent_factory()
    channel = _channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    token = agent["agent_token"]
    headers = {"Authorization": f"Bearer {token}"}
    listed = _body(client.get("/api/agent-bridge/channels", headers=headers))
    assert [item["id"] for item in listed] == [channel["id"]]
    assert client.get("/api/agent-bridge/channels").status_code == 401
    # Legacy credentials no longer authenticate (#37): neither the raw
    # muse_ bridge token nor a JWT-shaped bridge token.
    for legacy in ("muse_" + "x" * 32, "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"):
        legacy_headers = {"Authorization": f"Bearer {legacy}"}
        assert client.get("/api/agent-bridge/channels", headers=legacy_headers).status_code == 401
    rotated = client.post(f"/api/agents/{agent['id']}/rotate-token", headers=admin_headers)
    assert rotated.status_code == 200, rotated.text
    assert client.get("/api/agent-bridge/channels", headers=headers).status_code == 401


def test_agent_token_cannot_impersonate_admin(client, agent_factory):
    agent = agent_factory()
    headers = _agent_headers(agent)
    assert client.get("/api/soul-proposals", headers=headers).status_code == 401
    assert client.get("/api/fleet/emails", headers=headers).status_code == 401


def test_non_member_cannot_read_messages_or_tasks(client, admin_headers, agent_factory):
    agent = agent_factory()
    channel = _channel(client, admin_headers)
    _post(client, admin_headers, channel["id"], "members only")
    task = _task(client, admin_headers, channel["id"])
    headers = _agent_headers(agent)
    messages = client.get(f"/api/agent-bridge/channels/{channel['id']}/messages", headers=headers)
    assert messages.status_code == 403
    assert "不是该频道成员" in _detail(messages)
    detail = client.get(f"/api/agent-bridge/tasks/{task['id']}", headers=headers)
    assert detail.status_code == 403
    listed = client.get("/api/agent-bridge/tasks", params={"channel_id": channel["id"]}, headers=headers)
    assert listed.status_code == 403



def test_secret_receipt_is_filtered_from_group_and_dm(client, admin_headers, agent_factory):
    agent = agent_factory(transport="external_poll")
    group = _channel(client, admin_headers)
    _add_member(client, admin_headers, group["id"], agent["id"])
    _post(client, admin_headers, group["id"], "GROUP-VISIBLE")
    secret = {"target_agent_id": agent["id"], "label": "邮箱", "account": "demo@example.com", "secret": "TOP-SECRET-VALUE"}
    assert client.post(f"/api/channels/{group['id']}/secret-dispatch", json=secret, headers=admin_headers).status_code == 201
    dm = _dm(client, admin_headers, agent["id"])
    _post(client, admin_headers, dm["id"], "DM-VISIBLE")
    assert client.post(f"/api/channels/{dm['id']}/secret-dispatch", json=secret, headers=admin_headers).status_code == 201
    headers = _agent_headers(agent)
    group_body = client.get(f"/api/agent-bridge/channels/{group['id']}/messages", headers=headers)
    assert "GROUP-VISIBLE" in group_body.text and "TOP-SECRET-VALUE" not in group_body.text
    assert all(item["msg_type"] != "secret_receipt" for item in _body(group_body)["messages"])
    dm_body = client.get("/api/agent-bridge/dm/messages", headers=headers)
    assert "DM-VISIBLE" in dm_body.text and "TOP-SECRET-VALUE" not in dm_body.text
    assert all(item["msg_type"] != "secret_receipt" for item in _body(dm_body)["messages"])


def test_unread_only_returns_increment_with_live_task_status(client, admin_headers, agent_factory):
    agent = agent_factory(transport="external_mcp")
    channel = _channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    _post(client, admin_headers, channel["id"], "BEFORE-OWN")
    own = client.post(
        f"/api/agent-bridge/channels/{channel['id']}/messages",
        json={"content": "OWN-MARKER"},
        headers=_agent_headers(agent),
    )
    assert own.status_code == 201, own.text
    task = _task(client, admin_headers, channel["id"], agent["id"])
    with SessionLocal() as db:
        stored = db.get(Task, task["id"])
        stored.status = "done"
        db.commit()
    _post(client, admin_headers, channel["id"], "AFTER-OWN")
    data = _body(
        client.get(
            f"/api/agent-bridge/channels/{channel['id']}/messages",
            params={"unread_only": "true", "limit": 50},
            headers=_agent_headers(agent),
        )
    )
    contents = [item["content"] for item in data["messages"]]
    assert "BEFORE-OWN" not in contents and "AFTER-OWN" in contents
    cards = [item for item in data["messages"] if item["task_id"] == task["id"]]
    assert cards and cards[0]["task_status"] == "done"



def test_keyword_search_and_before_id_pagination(client, admin_headers, agent_factory):
    agent = agent_factory()
    channel = _channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    first = _post(client, admin_headers, channel["id"], "alpha first")
    second = _post(client, admin_headers, channel["id"], "beta second")
    third = _post(client, admin_headers, channel["id"], "alpha third")
    headers = _agent_headers(agent)
    found = _body(
        client.get(f"/api/agent-bridge/channels/{channel['id']}/messages", params={"q": "ALPHA"}, headers=headers)
    )
    assert [item["id"] for item in found["messages"]] == [first["id"], third["id"]]
    page = _body(
        client.get(
            f"/api/agent-bridge/channels/{channel['id']}/messages",
            params={"before_id": third["id"], "limit": 2},
            headers=headers,
        )
    )
    assert [item["id"] for item in page["messages"]] == [first["id"], second["id"]]
    assert page["has_more"] is False
    older = _body(
        client.get(
            f"/api/agent-bridge/channels/{channel['id']}/messages",
            params={"before_id": third["id"], "limit": 1},
            headers=headers,
        )
    )
    assert [item["id"] for item in older["messages"]] == [second["id"]]
    assert older["has_more"] is True


def test_dm_pull_is_isolated_to_current_agent_owner(client, admin_headers, agent_factory):
    agent_a = agent_factory()
    agent_b = agent_factory()
    dm_a = _dm(client, admin_headers, agent_a["id"])
    dm_b = _dm(client, admin_headers, agent_b["id"])
    _post(client, admin_headers, dm_a["id"], "A-ONLY")
    _post(client, admin_headers, dm_b["id"], "B-ONLY")
    data_a = _body(client.get("/api/agent-bridge/dm/messages", headers=_agent_headers(agent_a)))
    data_b = _body(client.get("/api/agent-bridge/dm/messages", headers=_agent_headers(agent_b)))
    assert data_a["channel_id"] == dm_a["id"] and "A-ONLY" in data_a["messages"][0]["content"]
    assert "B-ONLY" not in str(data_a)
    assert data_b["channel_id"] == dm_b["id"] and "B-ONLY" in data_b["messages"][0]["content"]
    assert "A-ONLY" not in str(data_b)



def _mcp_call(client, headers, request_id, name, arguments):
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is False, result
    return result["structuredContent"]


def test_media_download_requires_same_channel_attachment(client, admin_headers, agent_factory):
    agent = agent_factory()
    channel_a = _channel(client, admin_headers)
    channel_b = _channel(client, admin_headers)
    _add_member(client, admin_headers, channel_a["id"], agent["id"])
    payload = b"\x89PNG\r\n\x1a\npull-media"
    file_a = _upload(client, admin_headers, "a.png", payload, "image/png")
    file_b = _upload(client, admin_headers, "b.png", payload, "image/png")
    _post(client, admin_headers, channel_a["id"], "with attachment", attachment_ids=[file_a["file_id"]])
    _post(client, admin_headers, channel_b["id"], "foreign attachment", attachment_ids=[file_b["file_id"]])
    headers = _agent_headers(agent)
    response = client.get(f"/api/agent-bridge/media/{file_a['file_id']}", headers=headers)
    assert response.status_code == 200, response.text
    assert response.content == payload
    assert response.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"/api/agent-bridge/media/{file_b['file_id']}", headers=headers).status_code == 403


def test_mcp_pull_tools_return_structured_results(client, admin_headers, agent_factory):
    agent = agent_factory()
    channel = _channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    _post(client, admin_headers, channel["id"], "MCP-VISIBLE")
    task = _task(client, admin_headers, channel["id"])
    headers = _agent_headers(agent)
    listed = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)
    names = {tool["name"] for tool in listed.json()["result"]["tools"]}
    assert {"read_channel_messages", "read_dm_messages", "list_channel_tasks", "get_task_detail"} <= names
    messages = _mcp_call(client, headers, 2, "read_channel_messages", {"channel_id": channel["id"], "limit": 10})
    assert messages["channel_id"] == channel["id"]
    assert any(item["content"] == "MCP-VISIBLE" for item in messages["messages"])
    tasks = _mcp_call(client, headers, 3, "list_channel_tasks", {"channel_id": channel["id"]})
    assert any(item["id"] == task["id"] for item in tasks)
