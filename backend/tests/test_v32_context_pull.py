"""Regression tests for context pulling and channel memory."""

from datetime import datetime, timezone
from types import SimpleNamespace

from app.core.config import settings
from app.services import hubctl_service
from app.services.muse_direct_runtime import prompting


def _body(response):
    assert set(response.json()) == {"data"}, response.text
    return response.json()["data"]


def _agent_headers(agent):
    return {"Authorization": f"Bearer {agent['agent_token']}"}


def _channel(client, admin_headers, name="context-pull"):
    response = client.post(
        "/api/channels",
        json={"slug": name, "name": name, "topic": "context pull", "max_hops": 6},
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    return _body(response)


def _add_member(client, admin_headers, channel_id, agent_id):
    response = client.post(
        f"/api/channels/{channel_id}/members",
        json={"agent_id": agent_id, "auto_reply": True},
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text


def _post(client, admin_headers, channel_id, content):
    response = client.post(
        f"/api/channels/{channel_id}/messages",
        json={"content": content},
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    return _body(response)


def test_message_cursor_and_read_marker(client, admin_headers, agent_factory):
    agent = agent_factory()
    channel = _channel(client, admin_headers, name="cursor-channel")
    _add_member(client, admin_headers, channel["id"], agent["id"])
    _post(client, admin_headers, channel["id"], "第一条")
    latest = _post(client, admin_headers, channel["id"], "第二条")
    path = f"/api/agent-bridge/channels/{channel['id']}/messages"
    headers = _agent_headers(agent)

    before = _body(client.get(path, headers=headers))
    assert before["cursor"] == 0
    assert before["next_cursor"] == latest["id"]
    assert before["unread_count"] >= 2

    marked = client.post(
        f"/api/agent-bridge/channels/{channel['id']}/read",
        json={"message_id": latest["id"]},
        headers=headers,
    )
    assert marked.status_code == 200, marked.text
    assert _body(marked)["last_read_message_id"] == latest["id"]

    after = _body(client.get(path, headers=headers))
    assert after["cursor"] == latest["id"]
    assert after["unread_count"] == 0
    incremental = _body(client.get(path, params={"unread_only": "true"}, headers=headers))
    assert incremental["messages"] == []


def test_agent_memory_write_then_read(client, admin_headers, agent_factory):
    agent = agent_factory()
    channel = _channel(client, admin_headers, name="memory-channel")
    _add_member(client, admin_headers, channel["id"], agent["id"])
    message = _post(client, admin_headers, channel["id"], "决定周五发布")
    headers = _agent_headers(agent)
    path = f"/api/agent-bridge/channels/{channel['id']}/memory"

    created = client.post(
        path,
        json={
            "kind": "decision",
            "content": "周五发布",
            "source_message_ids": [message["id"]],
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    item = _body(created)
    assert item["kind"] == "decision" and item["content"] == "周五发布"
    assert item["trust"] == "low" and item["source_message_ids"] == [message["id"]]

    snapshot = _body(client.get(path, headers=headers))
    assert snapshot["items"][0]["id"] == item["id"]
    assert snapshot["cursor"] == 0


def test_agent_memory_rejects_foreign_source(client, admin_headers, agent_factory):
    agent = agent_factory()
    channel = _channel(client, admin_headers, name="memory-source")
    other = _channel(client, admin_headers, name="memory-source-other")
    _add_member(client, admin_headers, channel["id"], agent["id"])
    foreign = _post(client, admin_headers, other["id"], "别人的消息")
    path = f"/api/agent-bridge/channels/{channel['id']}/memory"
    response = client.post(
        path,
        json={"kind": "fact", "content": "不可引用", "source_message_ids": [foreign["id"]]},
        headers=_agent_headers(agent),
    )
    assert response.status_code == 409, response.text


def test_agent_memory_is_members_only(client, admin_headers, agent_factory):
    agent = agent_factory()
    channel = _channel(client, admin_headers, name="memory-private")
    path = f"/api/agent-bridge/channels/{channel['id']}/memory"
    assert client.get(path, headers=_agent_headers(agent)).status_code == 403
    assert client.post(
        path, json={"kind": "fact", "content": "x"}, headers=_agent_headers(agent)
    ).status_code == 403


def test_context_pull_prompt_skips_recent_window(monkeypatch):
    agent = SimpleNamespace(
        id=1,
        handle="alice",
        display_name="Alice",
        role="worker",
        system_prompt="负责后端",
        transport="muse_direct",
        persona_synced_at=datetime.now(timezone.utc),
    )
    trigger = SimpleNamespace(
        id=99, content="在吗", sender_name="主人", channel_id=7, thread_id=None
    )
    context = {
        "channel_id": 7,
        "channel_name": "研发群",
        "channel_type": "group",
        "summary": {"content": "阶段摘要正文"},
        "tier2": [],
        "tier3": [
            {
                "id": 6,
                "sender_type": "agent",
                "sender_id": 2,
                "sender_name": "队友",
                "msg_type": "text",
                "content": "很长的旧群聊" * 100,
            },
        ],
    }
    monkeypatch.setattr(settings, "context_pull_enabled", True)
    prompt = prompting._build_prompt(agent, SimpleNamespace(id=None), trigger, context)
    assert prompt.startswith("[研发群·7] 主人：在吗")
    assert "hubctl" not in prompt
    assert "hubctl" not in prompting.DEFAULT_TEAM_RULES
    assert "workspace/hub-shared/channel-<频道ID>/" in prompting.DEFAULT_TEAM_RULES
    assert "【最近群聊上下文】" not in prompt
    # Unread increment is attached (capped), no pull tool / message tail.
    assert "【期间队友新消息】" in prompt
    assert prompt.count("很长的旧群聊") <= 30
    assert "阶段摘要正文" not in prompt
    assert "频道长期规则" not in prompt


def test_context_pull_prompt_idle_signal_when_no_unread(monkeypatch):
    agent = SimpleNamespace(
        id=1, handle="alice", display_name="Alice", role="worker", system_prompt="",
        transport="muse_direct", persona_synced_at=datetime.now(timezone.utc),
    )
    trigger = SimpleNamespace(id=99, content="干啥呢", sender_name="主人", channel_id=7, thread_id=None)
    context = {"channel_id": 7, "channel_name": "研发群", "channel_type": "group", "tier2": [], "tier3": []}
    monkeypatch.setattr(settings, "context_pull_enabled", True)
    prompt = prompting._build_prompt(agent, SimpleNamespace(id=None), trigger, context)
    assert prompt == "[研发群·7] 主人：干啥呢"
    assert "hubctl.py" not in prompt
    assert len(prompt) < 40


def test_context_pull_prompt_applies_to_unsynced_muse_direct(monkeypatch):
    agent = SimpleNamespace(
        id=1,
        handle="alice",
        display_name="Alice",
        role="researcher",
        system_prompt="你是研究员",
        transport="muse_direct",
        persona_synced_at=None,
    )
    trigger = SimpleNamespace(
        id=99, content="在吗", sender_name="主人", channel_id=7, thread_id=None
    )
    context = {
        "channel_id": 7,
        "channel_name": "研发群",
        "channel_type": "group",
        "summary": {"content": "阶段摘要正文"},
        "tier2": [],
        "tier3": [{
            "id": 6, "sender_type": "agent", "sender_id": 2, "sender_name": "队友",
            "msg_type": "text", "content": "很长的旧群聊" * 100,
        }],
    }
    monkeypatch.setattr(settings, "context_pull_enabled", True)
    prompt = prompting._build_prompt(agent, SimpleNamespace(id=None), trigger, context)
    assert prompt.startswith("[研发群·7] 主人：在吗")
    assert "【你的专属职责】" in prompt and "你是研究员" in prompt
    assert "hubctl.py" not in prompt
    assert "【团队协作与系统守则】" not in prompt
    assert "【最近群聊上下文】" not in prompt
    assert "【期间队友新消息】" in prompt
    assert len(prompt) < 2000


def test_context_pull_is_enabled_by_default():
    assert settings.context_pull_enabled is True


def test_hubctl_exposes_context_pull_commands(tmp_path):
    namespace = {"__name__": "hubctl_test", "__file__": str(tmp_path / "hubctl.py")}
    exec(compile(hubctl_service.render_hubctl_script(), "hubctl.py", "exec"), namespace)
    parser = namespace["build_parser"]()
    assert parser.parse_args(["brief", "7"]).handler.__name__ == "cmd_brief"
    assert parser.parse_args(["memory", "7"]).handler.__name__ == "cmd_memory"
    add = parser.parse_args([
        "memory-add", "7", "--kind", "decision", "--content", "x", "--sources", "1,2"
    ])
    assert add.handler.__name__ == "cmd_memory_add" and add.sources == "1,2"
    assert parser.parse_args(["seen", "7", "--to", "99"]).to == 99


def test_router_skips_pure_agent_ack_echo(client, admin_headers, agent_factory):
    from app.core.db import SessionLocal
    from app.models import Agent, Channel
    from app.services import router_service

    a1 = agent_factory(handle="ack1", transport="hosted")
    a2 = agent_factory(handle="ack2", transport="hosted")
    ch = _channel(client, admin_headers, name="anti-echo")
    _add_member(client, admin_headers, ch["id"], a1["id"])
    _add_member(client, admin_headers, ch["id"], a2["id"])
    with SessionLocal() as db:
        channel = db.get(Channel, ch["id"])
        sender = db.get(Agent, a1["id"])
        _m1, res_ack = router_service.post_agent_message(db, channel, sender, "@ack2 收到，辛苦了")
        assert res_ack["triggered_agent_ids"] == []
        _m2, res_real = router_service.post_agent_message(db, channel, sender, "@ack2 请核对接口并返回结果")
        assert res_real["triggered_agent_ids"] == [a2["id"]]
