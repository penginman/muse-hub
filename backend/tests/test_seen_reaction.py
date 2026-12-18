"""Seen reaction: auto-ack at run start + leading-emoji reply split."""

import json
import uuid

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, Message
from app.schemas.bridge import AgentMessageIn
from app.services import agent_memory_service, bridge_service
from app.services.hosted_runner import _prepare_run as hosted_prepare
from app.services.muse_direct_runtime.prompting import DEFAULT_TEAM_RULES
from app.services.muse_direct_runtime.runs import _prepare_run as direct_prepare


def _setup(client, headers, agent_factory):
    worker = agent_factory(handle=f"seen-{uuid.uuid4().hex[:6]}")
    slug = f"seen-{uuid.uuid4().hex[:8]}"
    channel = client.post(
        "/api/channels", json={"slug": slug, "name": "示意群"},
        headers=headers).json()["data"]
    response = client.post(
        f"/api/channels/{channel['id']}/members",
        json={"agent_id": worker["id"], "auto_reply": True}, headers=headers)
    assert response.status_code == 201, response.text
    with SessionLocal() as db:
        db.get(Agent, worker["id"]).status = "idle"
        db.commit()
    return worker, channel


def _human_message(client, headers, channel, worker, content="干活了"):
    response = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"content": f"@{worker['handle']} {content}"}, headers=headers)
    assert response.status_code == 201, response.text
    with SessionLocal() as db:
        message = db.scalar(select(Message).where(
            Message.channel_id == channel["id"],
            Message.sender_type == "human").order_by(Message.id.desc()))
        run = db.scalar(select(AgentRun).where(
            AgentRun.trigger_message_id == message.id,
            AgentRun.agent_id == worker["id"]))
        return message.id, run.id


def _reactions(message_id):
    with SessionLocal() as db:
        return db.get(Message, message_id).meta.get("reactions") or []


def test_run_start_adds_seen_reaction(client, admin_headers, agent_factory):
    worker, channel = _setup(client, admin_headers, agent_factory)
    message_id, run_id = _human_message(client, admin_headers, channel, worker)
    assert _reactions(message_id) == []
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        agent = db.get(Agent, worker["id"])
        assert direct_prepare(db, run, agent) is not None
    reactions = _reactions(message_id)
    assert reactions == [{
        "emoji": "👀", "by": worker["handle"], "agent_id": worker["id"]}]
    # No bubble created for the ack.
    with SessionLocal() as db:
        bubbles = list(db.scalars(select(Message).where(
            Message.channel_id == channel["id"],
            Message.sender_type == "agent")).all())
        assert bubbles == []


def test_hosted_run_start_and_signature_emoji(client, admin_headers, agent_factory):
    worker, channel = _setup(client, admin_headers, agent_factory)
    with SessionLocal() as db:
        agent = db.get(Agent, worker["id"])
        agent.client_meta_json = json.dumps({"seen_emoji": "🪨"})
        db.commit()
    message_id, run_id = _human_message(client, admin_headers, channel, worker)
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        agent = db.get(Agent, worker["id"])
        assert hosted_prepare(db, run, agent) is not None
    assert _reactions(message_id)[0]["emoji"] == "🪨"


def test_leading_emoji_becomes_reaction_body_posts(
    client, admin_headers, agent_factory
):
    worker, channel = _setup(client, admin_headers, agent_factory)
    message_id, run_id = _human_message(client, admin_headers, channel, worker)
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        run.status = "running"
        db.commit()
        agent = db.get(Agent, worker["id"])
        message, result = bridge_service.post_message(
            db, agent, channel["id"],
            AgentMessageIn(content="🫡\n收到，干完了，分支 abc"), run_id=run_id)
        assert message.content == "收到，干完了，分支 abc"
        assert result["seen_reaction_message_id"] == message_id
    assert _reactions(message_id) == [{
        "emoji": "🫡", "by": worker["handle"], "agent_id": worker["id"]}]


def test_split_leading_emoji_edges():
    split = agent_memory_service.split_leading_emoji
    assert split("👀\n正文") == (["👀"], "正文")
    assert split("👀") == ([], "👀")  # emoji-only untouched
    assert split("正文\n👀") == ([], "正文\n👀")
    assert split("👀 好的\n正文") == ([], "👀 好的\n正文")
    assert "先表情示意" in DEFAULT_TEAM_RULES
