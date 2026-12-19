"""Unified run state machine (#34): CAS transition, events, current_run_id,
terminal non-resurrection, explicit rejected, per-run cancellation."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, AgentRunEvent, Channel, ChannelMember, Message, Task
from app.schemas.bridge import TaskCompleteIn
from app.schemas.task import TaskReviewRequest
from app.services import bridge_service, channel_service, run_service, task_service
from app.services import task_ticket_service as tickets
from app.services.muse_direct import cancellation


def _setup(agent_factory):
    agent = agent_factory(handle=f"sm-{uuid.uuid4().hex[:6]}")
    with SessionLocal() as db:
        channel = Channel(slug=f"sm-{uuid.uuid4().hex[:8]}", name="状态机")
        db.add(channel)
        db.flush()
        db.add(ChannelMember(channel_id=channel.id, agent_id=agent["id"], auto_reply=True))
        trigger = Message(
            channel_id=channel.id, sender_type="human", sender_name="admin",
            msg_type="chat", content="干活", mentions_json="[]", hop_count=0,
        )
        db.add(trigger)
        db.commit()
        return agent["id"], channel.id, trigger.id


def _queue(db, agent_id, channel_id, trigger_id, **kw):
    return run_service.queue_run(
        db, channel_id=channel_id, trigger_message_id=trigger_id,
        agent_id=agent_id, trigger_type="mention", hop_count=0, **kw)


def test_transition_cas_event_and_current_run_link(agent_factory):
    agent_id, channel_id, trigger_id = _setup(agent_factory)
    with SessionLocal() as db:
        run = _queue(db, agent_id, channel_id, trigger_id)
        db.commit()
        # Wrong expected status loses the CAS without touching the row.
        assert run_service.transition(db, run, "done", expected="running") is None
        moved = run_service.transition(db, run, "running", expected="queued", actor="test")
        assert moved is not None and moved.status == "running"
        db.commit()
        assert db.get(Agent, agent_id).current_run_id == run.id
        assert run_service.transition(db, run, "done", actor="test") is not None
        db.commit()
        assert db.get(Agent, agent_id).current_run_id is None
        events = list(db.scalars(select(AgentRunEvent).where(
            AgentRunEvent.run_id == run.id).order_by(AgentRunEvent.id)).all())
        assert [(e.from_status, e.to_status) for e in events] == [
            (None, "queued"), ("queued", "running"), ("running", "done")]


def test_terminal_runs_never_resurrect(agent_factory):
    agent_id, channel_id, trigger_id = _setup(agent_factory)
    with SessionLocal() as db:
        for terminal in run_service.TERMINAL_STATUSES:
            run = _queue(db, agent_id, channel_id, trigger_id)
            db.commit()
            assert run_service.transition(db, run, terminal, actor="test") is not None
            db.commit()
            for target in ("queued", "running", "done", "waiting_approval"):
                assert run_service.transition(db, run, target) is None
            db.refresh(run)
            assert run.status == terminal


def test_active_unique_but_terminal_history_allows_fresh_run(agent_factory):
    agent_id, channel_id, trigger_id = _setup(agent_factory)
    with SessionLocal() as db:
        first = _queue(db, agent_id, channel_id, trigger_id)
        db.commit()
        with pytest.raises(IntegrityError):
            _queue(db, agent_id, channel_id, trigger_id)
            db.commit()
        db.rollback()
        run_service.transition(db, first, "failed", reason="boom")
        db.commit()
        second = _queue(db, agent_id, channel_id, trigger_id)
        db.commit()
        assert second.id != first.id and second.status == "queued"
        assert db.get(AgentRun, first.id).status == "failed"


def test_successor_owns_current_run_pointer(agent_factory):
    agent_id, channel_id, trigger_id = _setup(agent_factory)
    with SessionLocal() as db:
        old = _queue(db, agent_id, channel_id, trigger_id)
        db.commit()
        run_service.transition(db, old, "running")
        db.commit()
        trigger2 = Message(
            channel_id=channel_id, sender_type="human", sender_name="admin",
            msg_type="chat", content="下一条", mentions_json="[]", hop_count=0)
        db.add(trigger2)
        db.flush()
        new = _queue(db, agent_id, channel_id, trigger2.id)
        db.commit()
        # Old run finishing clears the pointer; successor claim takes it.
        run_service.transition(db, old, "cancelled", reason="user_stopped")
        run_service.transition(db, new, "running")
        db.commit()
        assert db.get(Agent, agent_id).current_run_id == new.id
        # A late duplicate finish of the old run cannot clear the successor.
        assert run_service.transition(db, old, "done") is None
        db.commit()
        assert db.get(Agent, agent_id).current_run_id == new.id
        assert not run_service.owns_agent(db, agent_id, old.id)
        assert run_service.owns_agent(db, agent_id, new.id)


def test_rejected_is_explicit_and_claimable(agent_factory):
    agent_id, channel_id, trigger_id = _setup(agent_factory)
    with SessionLocal() as db:
        task = Task(
            channel_id=channel_id, title="打回单", instruction="改",
            assignee_agent_id=agent_id, status="waiting_human",
            review_mode="human", created_by="test",
            result_summary="v1", current_step="待主管审查")
        db.add(task)
        db.flush()
        card = Message(
            channel_id=channel_id, sender_type="human", sender_name="admin",
            msg_type="task_card", content="卡", mentions_json="[]",
            task_id=task.id, hop_count=0)
        db.add(card)
        db.commit()
        reviewed, runs, _ = task_service.review_task(
            db, task.id, TaskReviewRequest(action="reject", note="补证据"),
            actor="boss")
        assert reviewed.status == "rejected"
        assert tickets.ticket_status(reviewed) == "rejected"
        assert runs and runs[0].status == "queued"
        claimed, _token = task_service.claim_task(db, task.id, agent_id)
        assert claimed.status == "running"


def test_bridge_complete_never_resurrects_cancelled_run(agent_factory):
    agent_id, channel_id, trigger_id = _setup(agent_factory)
    with SessionLocal() as db:
        task = Task(
            channel_id=channel_id, title="迟到完成", instruction="x",
            assignee_agent_id=agent_id, status="running", created_by="test",
            lease_token="lease-1")
        db.add(task)
        db.flush()
        run = _queue(db, agent_id, channel_id, trigger_id, task_id=task.id)
        db.commit()
        run_service.transition(db, run, "running")
        run_service.transition(db, run, "cancelled", reason="user_stopped")
        db.commit()
        agent = db.get(Agent, agent_id)
        bridge_service.complete_task(
            db, task.id, agent,
            TaskCompleteIn(lease_token="lease-1", status="done",
                           result_summary="迟到结果"))
        db.refresh(run)
        assert run.status == "cancelled"


def test_cancel_registry_is_per_run():
    first = cancellation.register_cancel_event(900001, 42)
    second = cancellation.register_cancel_event(900002, 42)
    try:
        assert cancellation.interrupt_run(900001) is True
        assert first.is_set() and not second.is_set()
        cancellation.clear_cancel_event(900001, first)
        assert cancellation.interrupt_run(900001) is False
        assert not second.is_set()
    finally:
        cancellation.clear_cancel_event(900001, first)
        cancellation.clear_cancel_event(900002, second)


def test_stop_confirms_runs_and_links_task(agent_factory):
    agent_id, channel_id, trigger_id = _setup(agent_factory)
    with SessionLocal() as db:
        task = Task(
            channel_id=channel_id, title="停止联动", instruction="x",
            assignee_agent_id=agent_id, status="running", created_by="test")
        db.add(task)
        db.flush()
        run = _queue(db, agent_id, channel_id, trigger_id, task_id=task.id)
        db.commit()
        run_service.transition(db, run, "running")
        db.commit()
        queued, snapshots = channel_service.stop_generating(db, channel_id, agent_id)
        assert [item["run_id"] for item in snapshots] == [run.id]
        assert db.get(AgentRun, run.id).status == "cancelled"
        assert db.get(Task, task.id).status == "cancelled"
        assert db.get(Agent, agent_id).current_run_id is None
