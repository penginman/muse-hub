"""Task card #8: stop-generating, retries, recovery and channel sessions."""

import asyncio
import uuid
from types import SimpleNamespace

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, AgentSessionBinding, Channel, ChannelMember, Message
from app.services import muse_direct_client, muse_direct_runner


def _data(response):
    assert set(response.json()) == {"data"}, response.text
    return response.json()["data"]


def _agent_headers(agent):
    return {"Authorization": f"Bearer {agent['agent_token']}"}


def _channel(client, headers):
    slug = f"run-{uuid.uuid4().hex[:8]}"
    response = client.post(
        "/api/channels", json={"slug": slug, "name": f"#{slug}", "topic": "runs"}, headers=headers
    )
    assert response.status_code == 201, response.text
    return _data(response)


def _member(client, headers, channel_id, agent_id):
    response = client.post(
        f"/api/channels/{channel_id}/members",
        json={"agent_id": agent_id, "auto_reply": True},
        headers=headers,
    )
    assert response.status_code == 201, response.text


def _direct(agent_factory, name):
    return agent_factory(handle=name, display_name=name, transport="muse_direct", muse_cookie="hatch_sess=x")


def _queued(channel_id, agent_id):
    with SessionLocal() as db:
        message = Message(
            channel_id=channel_id, sender_type="human", sender_name="admin", msg_type="chat",
            content="请回复", mentions_json="[]", hop_count=0,
        )
        db.add(message)
        db.flush()
        run = AgentRun(
            channel_id=channel_id, trigger_message_id=message.id, agent_id=agent_id,
            trigger_type="mention", status="queued", hop_count=0,
        )
        db.add(run)
        db.commit()
        return message.id, run.id


def test_stop_generating_cancels_queued_runs(client, admin_headers, agent_factory):
    agent = _direct(agent_factory, f"stop-q-{uuid.uuid4().hex[:6]}")
    channel = _channel(client, admin_headers)
    _member(client, admin_headers, channel["id"], agent["id"])
    _message_id, run_id = _queued(channel["id"], agent["id"])
    response = client.post(
        f"/api/channels/{channel['id']}/stop-generating", json={}, headers=admin_headers
    )
    assert response.status_code == 200, response.text
    assert run_id in _data(response)["cancelled_run_ids"]
    with SessionLocal() as db:
        assert db.get(AgentRun, run_id).status == "cancelled"
        assert db.get(Agent, agent["id"]).status == "idle"


def test_stop_generating_cancels_running_direct_and_calls_remote(client, admin_headers, agent_factory, monkeypatch):
    agent = _direct(agent_factory, f"stop-r-{uuid.uuid4().hex[:6]}")
    channel = _channel(client, admin_headers)
    _member(client, admin_headers, channel["id"], agent["id"])
    _message_id, run_id = _queued(channel["id"], agent["id"])
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        run.status = "running"
        row = db.get(Agent, agent["id"])
        row.status = "working"
        db.commit()
    called = []
    monkeypatch.setattr(muse_direct_client, "cancel_chat", lambda snapshot, session_id=None: called.append(snapshot.id))
    response = client.post(
        f"/api/channels/{channel['id']}/stop-generating", json={"agent_id": agent["id"]}, headers=admin_headers
    )
    assert response.status_code == 200, response.text
    assert called == [agent["id"]]
    with SessionLocal() as db:
        assert db.get(AgentRun, run_id).status == "cancelled"
        assert db.get(Agent, agent["id"]).status == "idle"


def test_stop_generating_cancels_waiting_approval_run(client, admin_headers, agent_factory, monkeypatch):
    agent = _direct(agent_factory, f"stop-a-{uuid.uuid4().hex[:6]}")
    channel = _channel(client, admin_headers)
    _member(client, admin_headers, channel["id"], agent["id"])
    _message_id, run_id = _queued(channel["id"], agent["id"])
    with SessionLocal() as db:
        db.get(AgentRun, run_id).status = "waiting_approval"
        db.get(Agent, agent["id"]).status = "waiting_human"
        db.commit()
    called = []
    monkeypatch.setattr(muse_direct_client, "cancel_chat", lambda snapshot, session_id=None: called.append(snapshot.id))
    response = client.post(
        f"/api/channels/{channel['id']}/stop-generating", json={}, headers=admin_headers
    )
    assert response.status_code == 200, response.text
    assert run_id in _data(response)["cancelled_run_ids"]
    assert called == [agent["id"]]
    with SessionLocal() as db:
        assert db.get(AgentRun, run_id).status == "cancelled"
        assert db.get(Agent, agent["id"]).status == "idle"


def test_retry_message_queues_fresh_run_preserving_history(client, admin_headers, agent_factory):
    agent = _direct(agent_factory, f"retry-{uuid.uuid4().hex[:6]}")
    channel = _channel(client, admin_headers)
    _member(client, admin_headers, channel["id"], agent["id"])
    _message_id, run_id = _queued(channel["id"], agent["id"])
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        run.status = "failed"
        run.error_detail = "server_restarted"
        db.commit()
    response = client.post(
        f"/api/channels/{channel['id']}/messages/{_message_id}/retry",
        json={"agent_id": agent["id"]}, headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert _data(response)["status"] == "queued"
    assert _data(response)["run_id"] != run_id  # fresh run, terminal one not revived
    with SessionLocal() as db:
        old = db.get(AgentRun, run_id)
        assert old.status == "failed" and old.error_detail == "server_restarted"


def test_recover_orphaned_runs_marks_failed_and_idles_agents(client, admin_headers, agent_factory):
    agent = _direct(agent_factory, f"orphan-{uuid.uuid4().hex[:6]}")
    channel = _channel(client, admin_headers)
    _member(client, admin_headers, channel["id"], agent["id"])
    _message_id, run_id = _queued(channel["id"], agent["id"])
    with SessionLocal() as db:
        db.get(AgentRun, run_id).status = "running"
        db.get(Agent, agent["id"]).status = "working"
        db.commit()
        changed = muse_direct_runner.recover_orphaned_runs(db)
        assert changed >= 1
        assert db.get(AgentRun, run_id).status == "failed"
        assert db.get(AgentRun, run_id).error_detail == "server_restarted"
        assert db.get(Agent, agent["id"]).status == "idle"


def test_muse_prepare_run_cancels_run_after_task_assignment_conflict(client, admin_headers, agent_factory):
    owner = _direct(agent_factory, f"owner-{uuid.uuid4().hex[:6]}")
    loser = _direct(agent_factory, f"loser-{uuid.uuid4().hex[:6]}")
    channel = _channel(client, admin_headers)
    _member(client, admin_headers, channel["id"], owner["id"])
    _member(client, admin_headers, channel["id"], loser["id"])
    response = client.post(
        "/api/tasks",
        json={
            "channel_id": channel["id"],
            "title": "冲突测试任务",
            "instruction": "只允许被指派的代理执行",
            "assignee_agent_id": owner["id"],
            "required_tags": [],
            "priority": "normal",
        },
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    task = _data(response)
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
        assert muse_direct_runner._prepare_run(db, run, db.get(Agent, loser["id"])) is None
        stored = db.get(AgentRun, run.id)
        assert stored.status == "cancelled" and stored.error_detail == "task_claimed_by_other"

    cancelled = client.patch(
        f"/api/tasks/{task['id']}", json={"status": "cancelled"}, headers=admin_headers
    )
    assert cancelled.status_code == 200, cancelled.text


def test_after_id_filter_and_message_delete(client, admin_headers):
    channel = _channel(client, admin_headers)
    first = client.post(
        f"/api/channels/{channel['id']}/messages", json={"content": "第一条"}, headers=admin_headers
    )
    second = client.post(
        f"/api/channels/{channel['id']}/messages", json={"content": "第二条"}, headers=admin_headers
    )
    first_id, second_id = _data(first)["id"], _data(second)["id"]
    page = _data(client.get(
        f"/api/channels/{channel['id']}/messages", params={"after_id": first_id}, headers=admin_headers
    ))
    assert [item["id"] for item in page["items"]] == [second_id]
    deleted = client.delete(f"/api/messages/{second_id}", headers=admin_headers)
    assert deleted.status_code == 200
    remaining = _data(client.get(f"/api/channels/{channel['id']}/messages", headers=admin_headers))
    assert [item["id"] for item in remaining["items"]] == [first_id]


def _clear_bindings(db, channel_id):
    for binding in db.scalars(select(AgentSessionBinding).where(
        AgentSessionBinding.channel_id == channel_id
    )).all():
        binding.meta_session_id = None


def test_dm_uses_isolated_session_and_falls_back_when_creation_fails(client, admin_headers, agent_factory, monkeypatch):
    agent = _direct(agent_factory, f"session-{uuid.uuid4().hex[:6]}")
    with SessionLocal() as db:
        channel = Channel(
            slug=f"dm-{uuid.uuid4().hex[:8]}", name="DM", channel_type="dm", dm_agent_id=agent["id"]
        )
        db.add(channel)
        db.flush()
        db.add(ChannelMember(channel_id=channel.id, agent_id=agent["id"], auto_reply=True))
        trigger = Message(
            channel_id=channel.id, sender_type="human", sender_name="admin", msg_type="chat",
            content="私聊", mentions_json="[]", hop_count=0,
        )
        db.add(trigger)
        db.flush()
        run = AgentRun(
            channel_id=channel.id, trigger_message_id=trigger.id, agent_id=agent["id"],
            trigger_type="mention", status="queued", hop_count=0,
        )
        db.add(run)
        db.commit()
        run_id, channel_id = run.id, channel.id
    monkeypatch.setattr(muse_direct_client, "create_session", lambda _agent, _title: "isolated-1")
    assert muse_direct_runner._ensure_channel_session(run_id, agent["id"]) == "isolated-1"
    with SessionLocal() as db:
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent["id"]
        ))
        assert member.meta_session_id == "isolated-1"
    monkeypatch.setattr(muse_direct_client, "create_session", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("down")))
    with SessionLocal() as db:
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent["id"]
        ))
        member.meta_session_id = None
        _clear_bindings(db, channel_id)
        second_trigger = Message(
            channel_id=channel_id, sender_type="human", sender_name="admin", msg_type="chat",
            content="再次私聊", mentions_json="[]", hop_count=0,
        )
        db.add(second_trigger)
        db.flush()
        second = AgentRun(
            channel_id=channel_id, trigger_message_id=second_trigger.id, agent_id=agent["id"],
            trigger_type="mention", status="queued", hop_count=0,
        )
        db.add(second)
        db.commit()
        second_id = second.id
    assert muse_direct_runner._ensure_channel_session(second_id, agent["id"]) is None


def test_transient_failure_retries_once_with_backoff(monkeypatch):
    calls = []
    def fake_send(_snapshot, _prompt, session_id=None):
        calls.append(session_id)
        if len(calls) == 1:
            raise TimeoutError("temporary")
        return "ok"
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(muse_direct_client, "send_message", fake_send)
    monkeypatch.setattr(muse_direct_runner.asyncio, "sleep", no_sleep)
    assert asyncio.run(muse_direct_runner._send_direct(SimpleNamespace(), "hello", "sess")) == "ok"
    assert len(calls) == 2
