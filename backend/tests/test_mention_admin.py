"""@admin mentions: recorded for the owner, never routed to an agent."""

import json
import uuid

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, Channel, Message
from app.services import router_service
from app.services.muse_direct_runtime.prompting import DEFAULT_TEAM_RULES


def _data(response):
    assert response.status_code in (200, 201), response.text
    return response.json()["data"]


def _channel_with_members(client, headers, agent_ids):
    slug = f"mention-{uuid.uuid4().hex[:8]}"
    channel = _data(client.post(
        "/api/channels", json={"slug": slug, "name": f"#{slug}"}, headers=headers
    ))
    for agent_id in agent_ids:
        response = client.post(
            f"/api/channels/{channel['id']}/members",
            json={"agent_id": agent_id, "auto_reply": True}, headers=headers,
        )
        assert response.status_code == 201, response.text
    return channel


def _agent_message(channel_id, agent, content, mentions=None):
    with SessionLocal() as db:
        message = Message(
            channel_id=channel_id, sender_type="agent", sender_id=agent["id"],
            sender_name=agent["handle"], msg_type="chat", content=content,
            mentions_json=json.dumps(
                mentions if mentions is not None
                else router_service.parse_mentions(content),
                ensure_ascii=False,
            ),
            meta_json="{}", hop_count=1,
        )
        db.add(message)
        db.commit()
        return message.id


def test_admin_mention_listed_with_unread_and_marked_read(
    client, admin_headers, agent_factory
):
    agent = agent_factory(handle=f"ma-{uuid.uuid4().hex[:6]}", display_name="阿枢")
    channel = _channel_with_members(client, admin_headers, [agent["id"]])
    first = _agent_message(channel["id"], agent, "@admin 结果好了，请验收")
    second = _agent_message(channel["id"], agent, "@admin 需要你拍板：方案 A 还是 B")
    _agent_message(channel["id"], agent, "普通进度同步，没有提及主人")
    # Legacy row: mentions_json empty, content still carries @admin.
    legacy = _agent_message(channel["id"], agent, "@admin 旧消息也算", mentions=[])

    payload = _data(client.get(
        f"/api/channels/{channel['id']}/mentions/me", headers=admin_headers
    ))
    assert payload["unread_count"] == 3
    assert [item["message_id"] for item in payload["items"]] == [legacy, second, first]
    assert payload["items"][0]["sender_name"] == "阿枢"
    assert "@admin" in payload["items"][0]["summary"]
    assert all(item["read"] is False for item in payload["items"])

    marked = _data(client.post(
        f"/api/channels/{channel['id']}/mentions/me/read",
        json={"message_id": second}, headers=admin_headers,
    ))
    assert marked["read"] is True
    assert marked["unread_count"] == 2

    # Idempotent: marking again does not error or double-count.
    again = _data(client.post(
        f"/api/channels/{channel['id']}/mentions/me/read",
        json={"message_id": second}, headers=admin_headers,
    ))
    assert again["unread_count"] == 2

    payload = _data(client.get(
        f"/api/channels/{channel['id']}/mentions/me", headers=admin_headers
    ))
    read_flags = {item["message_id"]: item["read"] for item in payload["items"]}
    assert read_flags[second] is True
    assert read_flags[first] is False


def test_mark_read_rejects_message_outside_channel(
    client, admin_headers, agent_factory
):
    agent = agent_factory(handle=f"mb-{uuid.uuid4().hex[:6]}")
    channel = _channel_with_members(client, admin_headers, [agent["id"]])
    other = _channel_with_members(client, admin_headers, [agent["id"]])
    foreign = _agent_message(other["id"], agent, "@admin 别频道的")
    response = client.post(
        f"/api/channels/{channel['id']}/mentions/me/read",
        json={"message_id": foreign}, headers=admin_headers,
    )
    assert response.status_code == 404, response.text


def test_admin_mention_does_not_route_to_agents(
    client, admin_headers, agent_factory
):
    supervisor = agent_factory(handle=f"mc-{uuid.uuid4().hex[:6]}", transport="hosted")
    worker = agent_factory(handle=f"md-{uuid.uuid4().hex[:6]}", transport="hosted")
    channel = _channel_with_members(
        client, admin_headers, [supervisor["id"], worker["id"]]
    )
    with SessionLocal() as db:
        channel_row = db.get(Channel, channel["id"])
        supervisor_row = db.get(Agent, supervisor["id"])
        # Agent reports to @admin only: nobody is woken.
        message, result = router_service.post_agent_message(
            db, channel_row, supervisor_row, "@admin 部署完成，请验收"
        )
        assert "admin" in message.mentions
        assert result["triggered_agent_ids"] == []
        # @admin beside a worker mention: only the worker is woken.
        _message, result = router_service.post_agent_message(
            db, channel_row, supervisor_row,
            f"@{worker['handle']} 继续跟进，@admin 同步一下进度",
        )
        assert result["triggered_agent_ids"] == [worker["id"]]
        runs = db.query(AgentRun).filter(
            AgentRun.channel_id == channel["id"]
        ).all()
        assert [run.agent_id for run in runs] == [worker["id"]]


def test_human_admin_mention_does_not_wake_supervisor(
    client, admin_headers, agent_factory
):
    supervisor = agent_factory(handle=f"me-{uuid.uuid4().hex[:6]}", transport="hosted")
    channel = _channel_with_members(client, admin_headers, [supervisor["id"]])
    created = _data(client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"content": "@admin 这条是记给自己的"},
        headers=admin_headers,
    ))
    assert created["triggered_agent_ids"] == []
    assert "admin" in created["mentions"]


def test_team_rules_include_admin_mention_habit():
    assert "@admin" in DEFAULT_TEAM_RULES
    assert "汇报结果或需要 admin 拍板" in DEFAULT_TEAM_RULES
    assert "派活给成员时不要 @admin" in DEFAULT_TEAM_RULES


def test_read_all_clears_unread_and_old_mentions_expire(
    client, admin_headers, agent_factory
):
    from datetime import timedelta

    from app.models.base import utcnow

    agent = agent_factory(handle=f"ra-{uuid.uuid4().hex[:6]}", display_name="玄磐")
    channel = _channel_with_members(client, admin_headers, [agent["id"]])
    _agent_message(channel["id"], agent, "@admin 第一条汇报")
    _agent_message(channel["id"], agent, "@admin 第二条汇报")
    old_id = _agent_message(channel["id"], agent, "@admin 很久以前的汇报")
    with SessionLocal() as db:
        message = db.get(Message, old_id)
        message.created_at = utcnow() - timedelta(days=30)
        db.commit()

    payload = _data(client.get(
        f"/api/channels/{channel['id']}/mentions/me", headers=admin_headers))
    # The 30-day-old mention no longer counts and reads as auto-read.
    assert payload["unread_count"] == 2
    old_item = next(i for i in payload["items"] if i["message_id"] == old_id)
    assert old_item["read"] is True

    cleared = _data(client.post(
        f"/api/channels/{channel['id']}/mentions/me/read-all",
        headers=admin_headers))
    assert cleared["marked_read"] == 3
    assert cleared["unread_count"] == 0
    payload = _data(client.get(
        f"/api/channels/{channel['id']}/mentions/me", headers=admin_headers))
    assert payload["unread_count"] == 0
    assert all(item["read"] for item in payload["items"])

    # Idempotent: a second read-all marks nothing new.
    again = _data(client.post(
        f"/api/channels/{channel['id']}/mentions/me/read-all",
        headers=admin_headers))
    assert again == {"marked_read": 0, "unread_count": 0}
    assert client.post(
        f"/api/channels/{channel['id']}/mentions/me/read-all").status_code == 401
