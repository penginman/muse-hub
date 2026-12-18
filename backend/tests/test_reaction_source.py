"""Hub-local reactions carry their source: {emoji, by, agent_id}."""

import json
import uuid

from app.core.db import SessionLocal
from app.models import Agent, Message, normalize_reactions
from app.services import agent_memory_service
from app.services.muse_direct_runtime.prompting import DEFAULT_TEAM_RULES


def _data(response):
    assert response.status_code in (200, 201), response.text
    return response.json()["data"]


def _channel_with_members(client, headers, agent_ids):
    slug = f"react-{uuid.uuid4().hex[:8]}"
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


def _message(channel_id, content="看一下", meta=None, sender_type="human", sender_id=None):
    with SessionLocal() as db:
        message = Message(
            channel_id=channel_id, sender_type=sender_type, sender_id=sender_id,
            sender_name="admin" if sender_type == "human" else "agent",
            msg_type="chat", content=content, mentions_json="[]",
            meta_json=json.dumps(meta or {}, ensure_ascii=False),
        )
        db.add(message)
        db.commit()
        return message.id


def test_normalize_reactions_legacy_and_structured():
    assert normalize_reactions(["👍", "👍", "🎉"]) == [
        {"emoji": "👍", "by": "", "agent_id": None},
        {"emoji": "🎉", "by": "", "agent_id": None},
    ]
    assert normalize_reactions([
        {"emoji": "👍", "by": "muse-a", "agent_id": 1},
        {"emoji": "👍", "by": "muse-b", "agent_id": 2},
        {"emoji": "👍", "by": "muse-a", "agent_id": 1},
        {"emoji": "", "by": "x", "agent_id": 3},
        "not-a-dict-ok",
        42,
    ]) == [
        {"emoji": "👍", "by": "muse-a", "agent_id": 1},
        {"emoji": "👍", "by": "muse-b", "agent_id": 2},
        {"emoji": "not-a-dict-ok", "by": "", "agent_id": None},
    ]
    assert normalize_reactions(None) == []
    assert normalize_reactions("👍") == []


def test_agent_reactions_record_source_and_dedupe_per_person(
    client, admin_headers, agent_factory
):
    agent_a = agent_factory(handle=f"ra-{uuid.uuid4().hex[:6]}")
    agent_b = agent_factory(handle=f"rb-{uuid.uuid4().hex[:6]}")
    channel = _channel_with_members(
        client, admin_headers, [agent_a["id"], agent_b["id"]]
    )
    message_id = _message(channel["id"], meta={"reactions": ["👀"]})
    with SessionLocal() as db:
        first = db.get(Agent, agent_a["id"])
        second = db.get(Agent, agent_b["id"])
        agent_memory_service.add_reactions(db, first, channel["id"], message_id, ["🫡"])
        # Same person + same emoji again: no duplicate.
        agent_memory_service.add_reactions(db, first, channel["id"], message_id, ["🫡"])
        # Another person, same emoji: separate entry.
        result = agent_memory_service.add_reactions(
            db, second, channel["id"], message_id, ["🫡", "🎉"]
        )
        assert result["reactions"] == [
            {"emoji": "👀", "by": "", "agent_id": None},
            {"emoji": "🫡", "by": agent_a["handle"], "agent_id": agent_a["id"]},
            {"emoji": "🫡", "by": agent_b["handle"], "agent_id": agent_b["id"]},
            {"emoji": "🎉", "by": agent_b["handle"], "agent_id": agent_b["id"]},
        ]
        # Toggling removes only the toggler's own entry.
        toggled = agent_memory_service.toggle_reaction(
            db, first, channel["id"], message_id, "🫡"
        )
        assert {"emoji": "🫡", "by": agent_a["handle"], "agent_id": agent_a["id"]} \
            not in toggled["reactions"]
        assert {"emoji": "🫡", "by": agent_b["handle"], "agent_id": agent_b["id"]} \
            in toggled["reactions"]


def test_admin_reaction_add_toggle_broadcast_and_legacy(
    client, admin_headers, agent_factory
):
    agent = agent_factory(handle=f"rc-{uuid.uuid4().hex[:6]}")
    channel = _channel_with_members(client, admin_headers, [agent["id"]])
    own_id = _message(channel["id"], content="我自己的消息", meta={"reactions": ["👍"]})
    agent_msg_id = _message(
        channel["id"], content="智能体的消息",
        sender_type="agent", sender_id=agent["id"],
    )
    token = admin_headers["Authorization"].split(" ", 1)[1]
    with client.websocket_connect(f"/api/ws?token={token}") as websocket:
        websocket.send_json({"type": "subscribe", "channel_id": channel["id"]})
        assert websocket.receive_json()["type"] == "ack"
        added = _data(client.post(
            f"/api/channels/{channel['id']}/messages/{own_id}/reactions",
            json={"emoji": "👍"}, headers=admin_headers,
        ))
        event = websocket.receive_json()
        assert event["event"]["kind"] == "message.updated"
        assert event["event"]["payload"]["meta"]["reactions"] == added["reactions"]
    # Legacy unknown 👍 and admin's 👍 coexist as separate entries.
    assert added["reactions"] == [
        {"emoji": "👍", "by": "", "agent_id": None},
        {"emoji": "👍", "by": "admin", "agent_id": None},
    ]
    assert added["message"]["meta"]["reactions"] == added["reactions"]

    removed = _data(client.post(
        f"/api/channels/{channel['id']}/messages/{own_id}/reactions",
        json={"emoji": "👍"}, headers=admin_headers,
    ))
    assert removed["reactions"] == [{"emoji": "👍", "by": "", "agent_id": None}]

    # Any message works, including an agent's; any emoji kind is allowed.
    on_agent = _data(client.post(
        f"/api/channels/{channel['id']}/messages/{agent_msg_id}/reactions",
        json={"emoji": "🫶"}, headers=admin_headers,
    ))
    assert on_agent["reactions"] == [
        {"emoji": "🫶", "by": "admin", "agent_id": None}
    ]

    # Message list reads legacy rows back normalized.
    listed = _data(client.get(
        f"/api/channels/{channel['id']}/messages", headers=admin_headers
    ))
    by_id = {item["id"]: item for item in listed["items"]}
    assert by_id[own_id]["meta"]["reactions"] == [
        {"emoji": "👍", "by": "", "agent_id": None}
    ]

    invalid = client.post(
        f"/api/channels/{channel['id']}/messages/{own_id}/reactions",
        json={"emoji": "好的"}, headers=admin_headers,
    )
    assert invalid.status_code == 400, invalid.text
    missing = client.post(
        f"/api/channels/{channel['id']}/messages/99999999/reactions",
        json={"emoji": "👍"}, headers=admin_headers,
    )
    assert missing.status_code == 404, missing.text
    unauthenticated = client.post(
        f"/api/channels/{channel['id']}/messages/{own_id}/reactions",
        json={"emoji": "👍"},
    )
    assert unauthenticated.status_code == 401, unauthenticated.text


def test_prompt_rules_mention_emoji_ack():
    assert "只需示意收到时只回一个贴合语境的表情" in DEFAULT_TEAM_RULES
    assert "先表情示意已收到、再继续工作" in DEFAULT_TEAM_RULES
    assert "不限定种类" in DEFAULT_TEAM_RULES
