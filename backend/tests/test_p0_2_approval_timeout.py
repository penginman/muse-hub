"""P0-2: approval TTL expiry settles task/run/agent into explicit terminal states."""

import asyncio
import json
from datetime import timedelta

from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, Channel, ChannelMember, InteractionRequest, Message, Task, TaskEvent, Thread
from app.models.base import utcnow
from app.services import interaction_service, muse_direct_client, muse_direct_runner, task_service

from tests.e2e_support import channel as make_channel, data, member


def _agent(agent_factory, **overrides):
    overrides.setdefault("transport", "muse_direct")
    overrides.setdefault("muse_cookie", "hatch_sess=p0-2-timeout")
    return agent_factory(**overrides)


def _thread(client, headers, channel_id, title="timeout thread"):
    response = client.post(
        f"/api/channels/{channel_id}/threads", json={"title": title}, headers=headers
    )
    assert response.status_code == 201, response.text
    return data(response)


def _card(db, *, agent_id, channel_id, message_id, task_id=None, run_id=None,
          thread_id=None, expires_at=None, kind="approval", status="pending",
          external_id=None, title="审批"):
    interaction = InteractionRequest(
        channel_id=channel_id, message_id=message_id, agent_id=agent_id,
        task_id=task_id, run_id=run_id, thread_id=thread_id, kind=kind,
        external_approval_id=external_id, title=title, description="需要确认",
        choices_json="[]", status=status,
        expires_at=expires_at or (utcnow() - timedelta(minutes=1)),
    )
    db.add(interaction)
    db.flush()
    return interaction


def _isolate_pending(db, keep_ids):
    """Push other tests' pending cards far into the future so counts are stable."""
    db.execute(
        update(InteractionRequest)
        .where(InteractionRequest.status == "pending",
               InteractionRequest.id.notin_(list(keep_ids)))
        .values(expires_at=utcnow() + timedelta(days=1))
    )


def _make_world(client, headers, agent_factory, *, task_status="running",
                run_status="running", agent_status="waiting_human", with_task=True):
    """Agent + channel + thread + optional task + run + pending expired card."""
    agent = _agent(agent_factory)
    ch = make_channel(client, headers, "p02t")
    member(client, headers, ch["id"], agent["id"])
    thread = _thread(client, headers, ch["id"])
    with SessionLocal() as db:
        message = Message(
            channel_id=ch["id"], thread_id=thread["id"], sender_type="human",
            sender_name="admin", msg_type="chat", content="trigger",
            mentions_json="[]", hop_count=0,
        )
        db.add(message); db.flush()
        task = None
        if with_task:
            task = Task(
                channel_id=ch["id"], thread_id=thread["id"], title="审批超时任务",
                instruction="做", status=task_status, assignee_agent_id=agent["id"],
                created_by="admin", lease_token="lease-x",
                lease_expires_at=utcnow() + timedelta(minutes=5),
            )
            db.add(task); db.flush()
        run = AgentRun(
            channel_id=ch["id"], trigger_message_id=message.id, agent_id=agent["id"],
            trigger_type="mention", status=run_status, hop_count=0,
            task_id=task.id if task is not None else None,
        )
        db.add(run); db.flush()
        card = _card(
            db, agent_id=agent["id"], channel_id=ch["id"], message_id=message.id,
            task_id=task.id if task is not None else None, run_id=run.id,
            thread_id=thread["id"], title="超时审批",
        )
        row = db.get(Agent, agent["id"])
        row.status = agent_status
        row.current_task_id = task.id if task is not None else None
        row.current_run_id = run.id
        db.commit()
        return {
            "agent": agent["id"], "channel": ch["id"], "thread": thread["id"],
            "task": task.id if task is not None else None, "run": run.id,
            "card": card.id, "message": message.id, "trigger": message.id,
        }


def test_expire_stale_fails_task_run_and_releases_agent(client, admin_headers, agent_factory):
    agent = _agent(agent_factory)
    ch = make_channel(client, admin_headers, "p02t-main")
    member(client, admin_headers, ch["id"], agent["id"])
    thread = _thread(client, admin_headers, ch["id"])
    response = client.post(
        "/api/tasks",
        json={
            "channel_id": ch["id"], "title": "审批超时任务", "instruction": "做",
            "assignee_agent_id": agent["id"], "thread_id": thread["id"],
            "review_mode": "auto",
        },
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    task = data(response)
    run_id = task["agent_runs"][0]["id"]

    with SessionLocal() as db:
        task_row = db.get(Task, task["id"])
        task_row.status = "running"
        task_row.lease_token = "lease-x"
        run_row = db.get(AgentRun, run_id)
        run_row.status = "running"
        agent_row = db.get(Agent, agent["id"])
        agent_row.status = "waiting_human"
        agent_row.current_task_id = task["id"]
        agent_row.current_run_id = run_id
        card_message_id = db.scalar(select(Message.id).where(
            Message.task_id == task["id"], Message.msg_type == "task_card"
        ))
        assert card_message_id is not None
        card = _card(
            db, agent_id=agent["id"], channel_id=ch["id"], message_id=card_message_id,
            task_id=task["id"], run_id=run_id, thread_id=thread["id"], title="超时审批",
        )
        card_id = card.id
        db.commit()

    with SessionLocal() as db:
        _isolate_pending(db, {card_id})
        db.commit()
        assert interaction_service.expire_stale(db) == 1

    with SessionLocal() as db:
        card = db.get(InteractionRequest, card_id)
        assert card.status == "expired"
        assert card.resolved_at is not None
        assert card.decision_note == "approval_expired"
        assert card.resolved_by == "system"
        task_row = db.get(Task, task["id"])
        assert task_row.status == "failed"
        assert task_row.error_detail == "approval_expired"
        assert task_row.current_step == "审批超时"
        assert task_row.lease_token is None
        run_row = db.get(AgentRun, run_id)
        assert run_row.status == "failed"
        assert run_row.error_detail == "approval_expired"
        agent_row = db.get(Agent, agent["id"])
        assert agent_row.status == "idle"
        assert agent_row.current_task_id is None
        events = list(db.scalars(select(TaskEvent).where(
            TaskEvent.task_id == task["id"], TaskEvent.event_type == "status_changed"
        )).all())
        assert events
        detail = json.loads(events[-1].detail_json)
        assert detail["reason"] == "approval_expired"
        assert detail["interaction_id"] == card_id
        assert detail["run_id"] == run_id
        assert detail["thread_id"] == thread["id"]
        # Idempotent: a second sweep does not re-settle or duplicate events.
        assert interaction_service.expire_stale(db) == 0
        task_service.requeue_task(db, task["id"], assignee_agent_id=agent["id"])
        assert db.get(Task, task["id"]).status == "pending"
        # Cancel the requeued run so it cannot leak into later runner tests.
        from app.services import run_service
        run_service.transition_where(
            db, [AgentRun.task_id == task["id"]], "cancelled", actor="test",
        )
        db.commit()


def test_respond_after_expiry_settles_and_409(client, admin_headers, agent_factory):
    ids = _make_world(client, admin_headers, agent_factory)
    with SessionLocal() as db:
        _isolate_pending(db, {ids["card"]})
        db.commit()
    response = client.post(
        f"/api/interactions/{ids['card']}/respond",
        json={"action": "approve"},
        headers=admin_headers,
    )
    assert response.status_code == 409, response.text
    assert "交互卡片已过期" in response.text
    with SessionLocal() as db:
        assert db.get(InteractionRequest, ids["card"]).status == "expired"
        assert db.get(Task, ids["task"]).status == "failed"
        assert db.get(Task, ids["task"]).error_detail == "approval_expired"
        assert db.get(AgentRun, ids["run"]).status == "failed"
        assert db.scalar(select(TaskEvent.id).where(
            TaskEvent.task_id == ids["task"], TaskEvent.event_type == "status_changed"
        )) is not None


def test_expire_stale_only_waiting_run_when_no_task(client, admin_headers, agent_factory):
    first = _make_world(
        client, admin_headers, agent_factory, with_task=False,
        run_status="running", agent_status="working",
    )
    second = _make_world(
        client, admin_headers, agent_factory, with_task=False,
        run_status="waiting_approval", agent_status="waiting_human",
    )
    with SessionLocal() as db:
        _isolate_pending(db, {first["card"], second["card"]})
        db.commit()
        expired = interaction_service.expire_stale_cards(db)
        assert {c.id for c in expired} == {first["card"], second["card"]}
    with SessionLocal() as db:
        assert db.get(AgentRun, first["run"]).status == "running"  # chat run untouched
        assert db.get(AgentRun, second["run"]).status == "failed"


def test_expire_stale_preserves_other_task_and_agent(client, admin_headers, agent_factory):
    agent = _agent(agent_factory)
    ch = make_channel(client, admin_headers, "p02t-other")
    member(client, admin_headers, ch["id"], agent["id"])
    thread = _thread(client, admin_headers, ch["id"])
    with SessionLocal() as db:
        message = Message(
            channel_id=ch["id"], thread_id=thread["id"], sender_type="human",
            sender_name="admin", msg_type="chat", content="trigger",
            mentions_json="[]", hop_count=0,
        )
        db.add(message); db.flush()
        task_a = Task(channel_id=ch["id"], thread_id=thread["id"], title="A",
                      instruction="a", status="running", assignee_agent_id=agent["id"],
                      created_by="admin")
        task_b = Task(channel_id=ch["id"], thread_id=thread["id"], title="B",
                      instruction="b", status="running", assignee_agent_id=agent["id"],
                      created_by="admin")
        db.add_all([task_a, task_b]); db.flush()
        message_b = Message(
            channel_id=ch["id"], thread_id=thread["id"], sender_type="human",
            sender_name="admin", msg_type="chat", content="trigger b",
            mentions_json="[]", hop_count=0,
        )
        db.add(message_b); db.flush()
        run_a = AgentRun(channel_id=ch["id"], trigger_message_id=message.id, agent_id=agent["id"],
                         trigger_type="mention", status="running", task_id=task_a.id, hop_count=0)
        run_b = AgentRun(channel_id=ch["id"], trigger_message_id=message_b.id, agent_id=agent["id"],
                         trigger_type="mention", status="running", task_id=task_b.id, hop_count=0)
        db.add_all([run_a, run_b]); db.flush()
        card = _card(db, agent_id=agent["id"], channel_id=ch["id"], message_id=message.id,
                     task_id=task_a.id, run_id=run_a.id, thread_id=thread["id"])
        row = db.get(Agent, agent["id"])
        row.status = "working"
        row.current_task_id = task_b.id
        row.current_run_id = run_b.id
        db.commit()
        ids = {"agent": agent["id"], "task_a": task_a.id, "task_b": task_b.id,
               "run_a": run_a.id, "run_b": run_b.id, "card": card.id}
    with SessionLocal() as db:
        _isolate_pending(db, {ids["card"]})
        db.commit()
        assert interaction_service.expire_stale(db) == 1
    with SessionLocal() as db:
        assert db.get(Task, ids["task_a"]).status == "failed"
        assert db.get(Task, ids["task_b"]).status == "running"
        assert db.get(AgentRun, ids["run_b"]).status == "running"
        agent_row = db.get(Agent, ids["agent"])
        assert agent_row.status == "working"
        assert agent_row.current_task_id == ids["task_b"]


def test_expire_stale_skips_terminal_task(client, admin_headers, agent_factory):
    ids = _make_world(client, admin_headers, agent_factory, task_status="done")
    with SessionLocal() as db:
        _isolate_pending(db, {ids["card"]})
        db.commit()
        assert interaction_service.expire_stale(db) == 1
    with SessionLocal() as db:
        assert db.get(InteractionRequest, ids["card"]).status == "expired"
        assert db.get(Task, ids["task"]).status == "done"
        events = list(db.scalars(select(TaskEvent).where(
            TaskEvent.task_id == ids["task"], TaskEvent.event_type == "status_changed"
        )).all())
        assert events == []


def test_external_disappeared_card_keeps_task_running(client, admin_headers, agent_factory, monkeypatch):
    ids = _make_world(client, admin_headers, agent_factory)
    with SessionLocal() as db:
        card = db.get(InteractionRequest, ids["card"])
        card.kind = "muse_native_approval"
        card.external_approval_id = "appr-gone"
        db.commit()
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", lambda _a: [])
    with SessionLocal() as db:
        assert muse_direct_runner.sync_agent_approvals(db, db.get(Agent, ids["agent"])) == []
        card = db.get(InteractionRequest, ids["card"])
        assert card.status == "expired" and card.resolved_by == "external"
        assert db.get(Task, ids["task"]).status == "running"
        assert db.get(AgentRun, ids["run"]).status == "running"


def test_expire_interactions_once_broadcasts(client, admin_headers, agent_factory, monkeypatch):
    from app.realtime.hub import manager

    ids = _make_world(client, admin_headers, agent_factory)
    with SessionLocal() as db:
        _isolate_pending(db, {ids["card"]})
        db.commit()
    events = []

    async def fake_broadcast(channel_id, kind, payload):
        events.append((channel_id, kind, payload))

    monkeypatch.setattr(manager, "broadcast", fake_broadcast)
    assert asyncio.run(interaction_service.expire_interactions_once()) == 1

    kinds = [kind for _cid, kind, _payload in events]
    resolved = next(p for _c, k, p in events if k == "interaction.resolved")
    assert resolved["status"] == "expired"
    assert resolved["action"] == "expire"
    assert resolved["reason"] == "approval_expired"
    assert resolved["task_id"] == ids["task"]
    assert resolved["run_id"] == ids["run"]
    assert resolved["thread_id"] == ids["thread"]
    task_events = [p for _c, k, p in events if k == "task.updated"]
    assert task_events and task_events[0]["status"] == "failed"
    agent_events = [p for _c, k, p in events if k == "agent.status"]
    assert agent_events and agent_events[0]["status"] == "idle"
    assert "interaction.resolved" in kinds


def test_get_interactions_is_read_only(client, admin_headers, agent_factory, monkeypatch):
    ids = _make_world(client, admin_headers, agent_factory)

    def forbidden(*_a, **_k):
        raise AssertionError("GET /api/interactions must not expire cards")

    monkeypatch.setattr(interaction_service, "expire_stale_cards", forbidden)
    response = client.get("/api/interactions", params={"status": "pending"}, headers=admin_headers)
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        assert db.get(InteractionRequest, ids["card"]).status == "pending"
