"""P0-1: agent replies must carry the thread_id (and task_id) of their trigger."""

import asyncio
import uuid

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.exceptions import ConflictError
from app.models import Agent, AgentRun, Channel, ChannelMember, Message, Task, Thread
from app.schemas.bridge import AgentMessageIn
from app.services import bridge_service, muse_direct_client, muse_direct_runner
from app.services.muse_direct_runtime import proactive

from tests.e2e_support import channel as make_channel, data, member, post


def _direct_agent(client, headers, agent_factory):
    return agent_factory(
        transport="muse_direct",
        muse_cookie="hatch_sess=p0-1",
        display_name="P0-1 Direct",
    )


def _thread(client, headers, channel_id, title="p0-1 thread"):
    response = client.post(
        f"/api/channels/{channel_id}/threads", json={"title": title}, headers=headers
    )
    assert response.status_code == 201, response.text
    return data(response)


def _messages(client, headers, channel_id, **params):
    response = client.get(
        f"/api/channels/{channel_id}/messages", params=params, headers=headers
    )
    assert response.status_code == 200, response.text
    return data(response)["items"]


def test_direct_reply_inherits_trigger_thread_id(client, admin_headers, agent_factory, monkeypatch):
    agent = _direct_agent(client, admin_headers, agent_factory)
    ch = make_channel(client, admin_headers, "p01-thread")
    member(client, admin_headers, ch["id"], agent["id"])
    thread = _thread(client, admin_headers, ch["id"])
    post(client, admin_headers, ch["id"], f"@{agent['handle']} 请回复", thread_id=thread["id"])
    monkeypatch.setattr(muse_direct_client, "send_message", lambda *_a, **_k: "线程内回复")
    assert asyncio.run(muse_direct_runner.run_once()) >= 1

    items = _messages(client, admin_headers, ch["id"], thread_id=thread["id"])
    replies = [item for item in items if item["sender_name"] == agent["handle"]]
    assert len(replies) == 1
    assert replies[0]["content"] == "线程内回复"
    assert replies[0]["thread_id"] == thread["id"]

    threads = data(client.get(f"/api/channels/{ch['id']}/threads", headers=admin_headers))["items"]
    matched = next(t for t in threads if t["id"] == thread["id"])
    assert matched["message_count"] == 2  # human trigger + agent reply


def test_direct_reply_in_task_thread_keeps_task_id(client, admin_headers, agent_factory, monkeypatch):
    agent = _direct_agent(client, admin_headers, agent_factory)
    ch = make_channel(client, admin_headers, "p01-task")
    member(client, admin_headers, ch["id"], agent["id"])
    thread = _thread(client, admin_headers, ch["id"], title="task thread")
    response = client.post(
        "/api/tasks",
        json={
            "channel_id": ch["id"],
            "title": "线程任务",
            "instruction": "在线程里回复",
            "assignee_agent_id": agent["id"],
            "thread_id": thread["id"],
            "review_mode": "auto",
        },
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    task = data(response)
    monkeypatch.setattr(muse_direct_client, "send_message", lambda *_a, **_k: "任务线程回复")
    assert asyncio.run(muse_direct_runner.run_once()) >= 1

    with SessionLocal() as db:
        message = db.scalar(select(Message).where(
            Message.channel_id == ch["id"], Message.sender_id == agent["id"],
            Message.content == "任务线程回复",
        ))
        assert message is not None
        assert message.thread_id == thread["id"]
        assert message.task_id == task["id"]
        assert db.get(Task, task["id"]).status == "done"


def test_post_message_backfills_thread_from_run_trigger(agent_factory):
    agent = agent_factory(transport="muse_direct", muse_cookie="hatch_sess=p0-1-svc")
    with SessionLocal() as db:
        ch = Channel(slug=f"p01-{uuid.uuid4().hex[:8]}", name="P01", channel_type="group")
        db.add(ch); db.flush()
        db.add(ChannelMember(channel_id=ch.id, agent_id=agent["id"]))
        thread = Thread(channel_id=ch.id, title="svc", created_by="admin")
        db.add(thread); db.flush()
        trigger = Message(
            channel_id=ch.id, thread_id=thread.id, sender_type="human", sender_name="admin",
            msg_type="chat", content="hi", mentions_json="[]", hop_count=0,
        )
        db.add(trigger); db.flush()
        run = AgentRun(
            channel_id=ch.id, trigger_message_id=trigger.id, agent_id=agent["id"],
            trigger_type="mention", status="running", hop_count=0,
        )
        db.add(run); db.commit()
        message, _ = bridge_service.post_message(
            db, db.get(Agent, agent["id"]), ch.id, AgentMessageIn(content="x"), run_id=run.id,
        )
        assert message.thread_id == thread.id
        assert db.get(Message, message.id).thread_id == thread.id


def test_post_message_rejects_foreign_thread(client, admin_headers, agent_factory):
    agent = agent_factory(transport="muse_direct", muse_cookie="hatch_sess=p0-1-foreign")
    ch_a = make_channel(client, admin_headers, "p01-a")
    ch_b = make_channel(client, admin_headers, "p01-b")
    member(client, admin_headers, ch_a["id"], agent["id"])
    member(client, admin_headers, ch_b["id"], agent["id"])
    thread_b = _thread(client, admin_headers, ch_b["id"])

    with SessionLocal() as db:
        with pytest.raises(ConflictError):
            bridge_service.post_message(
                db, db.get(Agent, agent["id"]), ch_a["id"],
                AgentMessageIn(content="跨频道", thread_id=thread_b["id"]),
            )

    # HTTP route (bridge) must reject the same way and persist nothing.
    response = client.post(
        f"/api/agent-bridge/channels/{ch_a['id']}/messages",
        json={"content": "跨频道", "thread_id": thread_b["id"]},
        headers={"Authorization": f"Bearer {agent['agent_token']}"},
    )
    assert response.status_code == 409, response.text
    assert "话题串不在本频道" in response.text
    with SessionLocal() as db:
        assert db.scalar(select(Message.id).where(
            Message.channel_id == ch_a["id"], Message.content == "跨频道"
        )) is None


def test_post_message_explicit_thread_in_channel_is_honored(client, admin_headers, agent_factory):
    agent = agent_factory(transport="muse_direct", muse_cookie="hatch_sess=p0-1-explicit")
    ch = make_channel(client, admin_headers, "p01-explicit")
    member(client, admin_headers, ch["id"], agent["id"])
    thread = _thread(client, admin_headers, ch["id"])
    with SessionLocal() as db:
        message, _ = bridge_service.post_message(
            db, db.get(Agent, agent["id"]), ch["id"],
            AgentMessageIn(content="显式线程", thread_id=thread["id"]),
        )
        assert message.thread_id == thread["id"]


def test_late_proactive_reply_keeps_thread_and_task(agent_factory, monkeypatch):
    agent = agent_factory(transport="muse_direct", muse_cookie="hatch_sess=p0-1-late")
    with SessionLocal() as db:
        ch = Channel(slug=f"p01l-{uuid.uuid4().hex[:8]}", name="P01L", channel_type="group")
        db.add(ch); db.flush()
        db.add(ChannelMember(channel_id=ch.id, agent_id=agent["id"],
                             meta_session_id=f"sess-{uuid.uuid4().hex[:8]}"))
        thread = Thread(channel_id=ch.id, title="late", created_by="admin")
        db.add(thread); db.flush()
        trigger = Message(
            channel_id=ch.id, thread_id=thread.id, sender_type="human", sender_name="admin",
            msg_type="chat", content="大活", mentions_json="[]", hop_count=0,
        )
        db.add(trigger); db.flush()
        task = Task(
            channel_id=ch.id, thread_id=thread.id, title="迟到任务", instruction="做",
            status="running", assignee_agent_id=agent["id"], created_by="admin",
        )
        db.add(task); db.flush()
        run = AgentRun(
            channel_id=ch.id, trigger_message_id=trigger.id, agent_id=agent["id"],
            trigger_type="mention", status="running", error_detail="background_timeout",
            task_id=task.id, hop_count=0,
        )
        db.add(run)
        agent_row = db.get(Agent, agent["id"])
        agent_row.status = "working"
        agent_row.last_seen_seq = 5
        db.commit()
        run_id, task_id, thread_id, channel_id = run.id, task.id, thread.id, ch.id

    monkeypatch.setattr(
        muse_direct_client, "list_chat_events",
        lambda *_a, **_k: [{"seq": 6, "event_name": "message.assistant"}],
    )
    monkeypatch.setattr(
        muse_direct_client, "rich_message",
        lambda event: {"text": "迟到的最终回复", "choices": [], "files": [],
                       "final": True, "seq": event["seq"]},
    )
    changed, ids = proactive._proactive_agent(agent["id"])
    assert changed is False and len(ids) == 1
    with SessionLocal() as db:
        message = db.get(Message, ids[0])
        assert message.thread_id == thread_id
        assert message.task_id == task_id
        assert db.get(AgentRun, run_id).status == "done"


def test_bridge_post_message_backfills_from_active_run(client, admin_headers, agent_factory):
    agent = agent_factory(transport="muse_direct", muse_cookie="hatch_sess=p0-1-bridge")
    ch = make_channel(client, admin_headers, "p01-bridge")
    member(client, admin_headers, ch["id"], agent["id"])
    thread = _thread(client, admin_headers, ch["id"])
    with SessionLocal() as db:
        trigger = Message(
            channel_id=ch["id"], thread_id=thread["id"], sender_type="human", sender_name="admin",
            msg_type="chat", content="hi", mentions_json="[]", hop_count=0,
        )
        db.add(trigger); db.flush()
        db.add(AgentRun(
            channel_id=ch["id"], trigger_message_id=trigger.id, agent_id=agent["id"],
            trigger_type="mention", status="running", hop_count=0,
        ))
        db.commit()
    response = client.post(
        f"/api/agent-bridge/channels/{ch['id']}/messages",
        json={"content": "bridge 回复"},
        headers={"Authorization": f"Bearer {agent['agent_token']}"},
    )
    assert response.status_code == 201, response.text
    assert data(response)["thread_id"] == thread["id"]
