"""Mention escape: code spans/fences and \\@ never wake or record a handle."""

import json
import uuid

import pytest
from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, Message
from app.services import router_service
from app.services.muse_direct_runtime.prompting import DEFAULT_TEAM_RULES
from app.services.router_service import parse_mentions

_CREATED: list[int] = []


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    if _CREATED:
        with SessionLocal() as db:
            db.execute(update(AgentRun).where(
                AgentRun.agent_id.in_(_CREATED),
                AgentRun.status.in_(("queued", "running")),
            ).values(status="cancelled", error_detail="test_cleanup"))
            db.execute(update(Agent).where(
                Agent.id.in_(_CREATED)).values(status="offline"))
            db.commit()
        _CREATED.clear()


@pytest.mark.parametrize("content,expected", [
    ("@muse-26ty 开工", ["muse-26ty"]),
    ("讨论 `@muse-26ty` 这个功能", []),
    ("```\n@muse-26ty\n```\n@muse-2vmj 你来", ["muse-2vmj"]),
    ("~~~python\n@admin\n~~~\n普通同步", []),
    (r"\@muse-26ty 只是举例", []),
    (r"\\@muse-26ty 真提及", ["muse-26ty"]),
    (r"`@admin` 和 \@admin 都不算，@admin 这个算", ["admin"]),
    ("``代码 `@x` 嵌套`` @y", ["y"]),
    ("```python\n@x\n未闭合围栏 @y", []),
    ("邮箱 a@b.com 不算，@all 算", ["all"]),
    ("@Muse-26TY 大小写归一，@muse-26ty 去重", ["muse-26ty"]),
])
def test_parse_mentions_escape_rules(content, expected):
    assert parse_mentions(content) == expected


def test_discussing_handle_does_not_wake_member(client, admin_headers, agent_factory):
    boss = agent_factory(handle=f"esc-boss-{uuid.uuid4().hex[:6]}")
    worker = agent_factory(handle=f"esc-work-{uuid.uuid4().hex[:6]}")
    _CREATED.extend([boss["id"], worker["id"]])
    slug = f"esc-{uuid.uuid4().hex[:8]}"
    channel = client.post(
        "/api/channels", json={"slug": slug, "name": "转义群"},
        headers=admin_headers).json()["data"]
    for agent in (boss, worker):
        response = client.post(
            f"/api/channels/{channel['id']}/members",
            json={"agent_id": agent["id"], "auto_reply": True},
            headers=admin_headers)
        assert response.status_code == 201, response.text
    with SessionLocal() as db:
        for agent in (boss, worker):
            db.get(Agent, agent["id"]).status = "idle"
        db.commit()

    # Admin discusses the @feature: code + escape must not wake the worker,
    # and must not land in admin's own mention inbox either.
    content = (
        f"我只是问情况，`@{worker['handle']}` 和 \\@{worker['handle']} "
        "都别触发，\\@admin 也别进我的列表"
    )
    response = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"content": content}, headers=admin_headers)
    assert response.status_code == 201, response.text
    with SessionLocal() as db:
        message = db.scalar(select(Message).where(
            Message.channel_id == channel["id"],
            Message.sender_type == "human").order_by(Message.id.desc()))
        assert json.loads(message.mentions_json) == []
        runs = list(db.scalars(select(AgentRun).where(
            AgentRun.trigger_message_id == message.id)).all())
        # No mention routing; the smart router may still pick one responder
        # for an unmentioned human message, which is existing behaviour.
        assert all(run.trigger_type != "mention" for run in runs)
    inbox = client.get(
        f"/api/channels/{channel['id']}/mentions/me",
        headers=admin_headers).json()["data"]
    assert inbox["unread_count"] == 0

    # A real mention still routes and records.
    response = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"content": f"@{worker['handle']} 这次是真派活"},
        headers=admin_headers)
    assert response.status_code == 201, response.text
    with SessionLocal() as db:
        message = db.scalar(select(Message).where(
            Message.channel_id == channel["id"],
            Message.sender_type == "human").order_by(Message.id.desc()))
        assert json.loads(message.mentions_json) == [worker["handle"]]
        run = db.scalar(select(AgentRun).where(
            AgentRun.trigger_message_id == message.id,
            AgentRun.agent_id == worker["id"]))
        assert run is not None and run.status == "queued"


def test_team_rules_document_escape():
    assert "反引号" in DEFAULT_TEAM_RULES
    assert r"\@handle" in DEFAULT_TEAM_RULES


def test_unmentioned_message_goes_to_supervisor_not_named_member(
    client, admin_headers, agent_factory
):
    """Admin regression: naming 星火 in prose must not steal routing."""
    boss = agent_factory(handle=f"sup-{uuid.uuid4().hex[:6]}", display_name="阿枢")
    worker = agent_factory(handle=f"named-{uuid.uuid4().hex[:6]}", display_name="星火")
    _CREATED.extend([boss["id"], worker["id"]])
    slug = f"suproute-{uuid.uuid4().hex[:8]}"
    channel = client.post(
        "/api/channels",
        json={"slug": slug, "name": "主管接话群", "default_agent_id": boss["id"]},
        headers=admin_headers).json()["data"]
    for agent, role in ((boss, "supervisor"), (worker, "member")):
        response = client.post(
            f"/api/channels/{channel['id']}/members",
            json={"agent_id": agent["id"], "auto_reply": True,
                  "channel_role": role},
            headers=admin_headers)
        assert response.status_code == 201, response.text
    with SessionLocal() as db:
        for agent in (boss, worker):
            db.get(Agent, agent["id"]).status = "idle"
        db.commit()

    response = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"content": "我其实不是让你把活给星火，只是问你一下情况，"
                          "我可以再加人的，但是你要管理好每个人的定位和分工"},
        headers=admin_headers)
    assert response.status_code == 201, response.text
    with SessionLocal() as db:
        message = db.scalar(select(Message).where(
            Message.channel_id == channel["id"],
            Message.sender_type == "human").order_by(Message.id.desc()))
        runs = list(db.scalars(select(AgentRun).where(
            AgentRun.trigger_message_id == message.id)).all())
        assert [run.agent_id for run in runs] == [boss["id"]]
