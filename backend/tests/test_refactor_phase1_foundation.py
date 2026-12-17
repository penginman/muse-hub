"""Phase-1 refactor: threads, session bindings, supervisor routing."""

import uuid

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Agent, AgentSessionBinding, Channel, ChannelMember, Message, Task, Thread
from app.services import session_binding_service


def _data(response):
    assert set(response.json()) == {"data"}, response.text
    return response.json()["data"]


def test_supervisor_routing_thread_and_task_links(client, admin_headers, agent_factory):
    boss = agent_factory(handle=f"boss-{uuid.uuid4().hex[:6]}", role="coordinator")
    worker = agent_factory(handle=f"work-{uuid.uuid4().hex[:6]}", role="worker")
    slug = f"ref-{uuid.uuid4().hex[:8]}"
    channel = _data(client.post(
        "/api/channels", json={"slug": slug, "name": "重构", "topic": "t"}, headers=admin_headers
    ))
    for agent, role in ((boss, "supervisor"), (worker, "member")):
        r = client.post(f"/api/channels/{channel['id']}/members", headers=admin_headers,
                        json={"agent_id": agent["id"], "channel_role": role})
        assert r.status_code == 201, r.text
        assert _data(r)["channel_role"] == role
    with SessionLocal() as db:
        for a in (boss, worker):
            db.get(Agent, a["id"]).status = "idle"
        db.commit()
    r = client.patch(f"/api/channels/{channel['id']}", headers=admin_headers,
                     json={"default_agent_id": boss["id"]})
    assert _data(r)["default_agent_id"] == boss["id"]
    # No @ -> default supervisor, even though worker spoke last in old logic.
    msg = _data(client.post(f"/api/channels/{channel['id']}/messages", headers=admin_headers,
                            json={"content": "安排一下这个活"}))
    assert msg["triggered_agent_ids"] == [boss["id"]]
    thread = _data(client.post(f"/api/channels/{channel['id']}/threads", headers=admin_headers,
                               json={"title": "安排", "root_message_id": msg["id"]}))
    assert thread["status"] == "open" and thread["root_message_id"] == msg["id"]
    task = _data(client.post("/api/tasks", headers=admin_headers, json={
        "channel_id": channel["id"], "title": "活", "instruction": "做",
        "assignee_agent_id": worker["id"], "thread_id": thread["id"],
        "source_message_id": msg["id"],
    }))
    assert task["thread_id"] == thread["id"] and task["source_message_id"] == msg["id"]
    with SessionLocal() as db:
        assert db.get(Thread, thread["id"]).task_id == task["id"]
        card = db.scalar(select(Message).where(Message.task_id == task["id"]))
        assert card.thread_id == thread["id"]
    listed = _data(client.get(f"/api/channels/{channel['id']}/threads", headers=admin_headers))
    assert listed["total"] == 1


def test_session_binding_scopes_are_isolated(client, admin_headers, agent_factory):
    agent = agent_factory(handle=f"bind-{uuid.uuid4().hex[:6]}")
    with SessionLocal() as db:
        channel = Channel(slug=f"b-{uuid.uuid4().hex[:8]}", name="B", channel_type="group")
        db.add(channel); db.flush()
        db.add(ChannelMember(channel_id=channel.id, agent_id=agent["id"],
                             meta_session_id="chan-sess"))
        db.commit()
        chan = session_binding_service.get_or_create_binding(
            db, agent["id"], channel.id, "channel", channel.id)
        task_b = session_binding_service.get_or_create_binding(
            db, agent["id"], channel.id, "task", 999)
        db.commit()
        assert chan.meta_session_id == "chan-sess"  # seeded from legacy member
        assert task_b.meta_session_id is None       # task scope starts clean
        assert session_binding_service.scope_for_run(
            type("R", (), {"channel_id": channel.id})(),
            type("T", (), {"id": 7})(), None) == ("task", 7)
