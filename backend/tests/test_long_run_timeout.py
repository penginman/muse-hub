"""Long-running agents must not be falsely reported as failed."""

import asyncio
import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, Channel, ChannelMember, InteractionRequest, Message
from app.models.base import utcnow
from app.services import muse_direct_client
from app.services.muse_direct import chat as chat_mod
from app.services.muse_direct_runtime import approvals, helpers, proactive
from app.services.muse_direct_runtime import runs as direct_runs


def test_timeout_is_not_resent(monkeypatch):
    calls = []
    def _once(*_a, **_k):
        calls.append(1)
        raise chat_mod.MuseTimeoutError("等待 Meta Muse 回复超时")
    monkeypatch.setattr(chat_mod, "_send_rich_once", _once)
    monkeypatch.setattr(chat_mod, "_node_id", lambda: "node")
    with pytest.raises(chat_mod.MuseTimeoutError):
        chat_mod.send_message_rich(SimpleNamespace(id=1), "hi", session_id="s", timeout=5)
    assert len(calls) == 1  # session may still be working; never duplicate


def test_background_timeout_keeps_run_alive(agent_factory):
    agent = agent_factory(handle=f"long-{uuid.uuid4().hex[:6]}", transport="muse_direct")
    with SessionLocal() as db:
        channel = Channel(slug=f"l-{uuid.uuid4().hex[:8]}", name="L", channel_type="group")
        db.add(channel); db.flush()
        db.add(ChannelMember(channel_id=channel.id, agent_id=agent["id"]))
        trigger = Message(channel_id=channel.id, sender_type="human", sender_name="admin",
                          msg_type="chat", content="大活", mentions_json="[]", hop_count=0)
        db.add(trigger); db.flush()
        run = AgentRun(channel_id=channel.id, trigger_message_id=trigger.id,
                       agent_id=agent["id"], trigger_type="mention", status="running", hop_count=0)
        db.add(run); db.commit()
        run_id, channel_id = run.id, channel.id
    with SessionLocal() as db:
        asyncio.run(direct_runs._background_timeout(db, run_id, agent["id"]))
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        assert run.status == "running" and run.error_detail == "background_timeout"
        notice = db.scalar(select(Message).where(
            Message.channel_id == channel_id, Message.sender_type == "system"))
        assert "仍在后台执行" in notice.content and "不是失败" in notice.content
        assert db.get(Agent, agent["id"]).status == "working"


def _setup_run(agent_id, *, status="running", error_detail=None, agent_status="working",
               session_id=None, started_at=None):
    with SessionLocal() as db:
        channel = Channel(slug=f"l-{uuid.uuid4().hex[:8]}", name="L", channel_type="group")
        db.add(channel); db.flush()
        db.add(ChannelMember(channel_id=channel.id, agent_id=agent_id,
                             meta_session_id=session_id))
        trigger = Message(channel_id=channel.id, sender_type="human", sender_name="admin",
                          msg_type="chat", content="大活", mentions_json="[]", hop_count=0)
        db.add(trigger); db.flush()
        run = AgentRun(channel_id=channel.id, trigger_message_id=trigger.id,
                       agent_id=agent_id, trigger_type="mention", status=status,
                       error_detail=error_detail, started_at=started_at, hop_count=0)
        db.add(run)
        agent = db.get(Agent, agent_id)
        agent.status = agent_status
        agent.last_seen_seq = 5
        db.commit()
        return run.id, channel.id, trigger.id


def test_background_reply_sync_closes_run_and_releases_agent(agent_factory, monkeypatch):
    """Regression: background-timeout reply must land without manual stop."""
    agent = agent_factory(handle=f"bg-{uuid.uuid4().hex[:6]}", transport="muse_direct")
    run_id, channel_id, _ = _setup_run(
        agent["id"], error_detail="background_timeout",
        session_id=f"sess-{uuid.uuid4().hex[:8]}",
    )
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
        assert db.get(Message, ids[0]).content == "迟到的最终回复"
        assert db.get(Message, ids[0]).channel_id == channel_id
        run = db.get(AgentRun, run_id)
        assert run.status == "done" and run.finished_at is not None
        assert db.get(Agent, agent["id"]).status == "idle"


def test_stale_running_run_releases_queue_and_agent(agent_factory):
    agent = agent_factory(handle=f"stale-{uuid.uuid4().hex[:6]}", transport="muse_direct")
    run_id, channel_id, _ = _setup_run(
        agent["id"], started_at=utcnow() - timedelta(hours=3),
    )
    with SessionLocal() as db:
        trigger = Message(channel_id=channel_id, sender_type="human", sender_name="admin",
                          msg_type="chat", content="下一条", mentions_json="[]", hop_count=0)
        db.add(trigger); db.flush()
        queued = AgentRun(channel_id=channel_id, trigger_message_id=trigger.id,
                          agent_id=agent["id"], trigger_type="mention",
                          status="queued", hop_count=0)
        db.add(queued); db.commit()
        queued_id = queued.id
        nxt = helpers._next_queued_run(db, agent["id"])
        assert nxt is not None and nxt.id == queued_id
        assert db.get(AgentRun, run_id).status == "failed"
        assert db.get(Agent, agent["id"]).status == "idle"


def test_external_approval_resolution_unsticks_waiting_human(agent_factory, monkeypatch):
    agent = agent_factory(handle=f"appr-{uuid.uuid4().hex[:6]}", transport="muse_direct")
    run_id, _channel_id, _ = _setup_run(agent["id"], agent_status="working")
    with SessionLocal() as db:
        row = db.get(Agent, agent["id"])
        row.muse_cookie_enc = "enc-dummy"
        db.commit()
    rows = [{"id": "appr-ext", "title": "推送分支", "summary": "git push"}]
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", lambda _a: rows)
    with SessionLocal() as db:
        created = approvals.sync_agent_approvals(db, db.get(Agent, agent["id"]))
        assert len(created) == 1
        card_id = created[0].id
        assert db.get(Agent, agent["id"]).status == "waiting_human"
    # Admin approves in the Muse app: Sentinel no longer lists it pending.
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", lambda _a: [])
    with SessionLocal() as db:
        assert approvals.sync_agent_approvals(db, db.get(Agent, agent["id"])) == []
        card = db.get(InteractionRequest, card_id)
        assert card.status == "expired" and card.resolved_by == "external"
        agent_row = db.get(Agent, agent["id"])
        assert agent_row.status == "working"
        assert "继续执行" in agent_row.current_step
        assert db.get(AgentRun, run_id).status == "running"


def test_background_reply_mention_routes_to_supervisor(agent_factory, monkeypatch):
    """Regression: a late reply synced after the wait window must still @-route.

    The worker's completion report only appeared as a bubble; because the
    proactive sync bypassed message routing, the mentioned supervisor was
    never triggered.
    """
    worker = agent_factory(handle=f"bgw-{uuid.uuid4().hex[:6]}", transport="muse_direct")
    supervisor = agent_factory(handle=f"bgs-{uuid.uuid4().hex[:6]}", transport="muse_direct")
    run_id, channel_id, _ = _setup_run(
        worker["id"], error_detail="background_timeout",
        session_id=f"sess-{uuid.uuid4().hex[:8]}",
    )
    with SessionLocal() as db:
        db.add(ChannelMember(channel_id=channel_id, agent_id=supervisor["id"],
                             channel_role="supervisor"))
        db.commit()
    monkeypatch.setattr(
        muse_direct_client, "list_chat_events",
        lambda *_a, **_k: [{"seq": 6, "event_name": "message.assistant"}],
    )
    monkeypatch.setattr(
        muse_direct_client, "rich_message",
        lambda event: {"text": f"@{supervisor['handle']} 工作完成，请审查合并。",
                       "choices": [], "files": [], "final": True, "seq": event["seq"]},
    )
    changed, ids = proactive._proactive_agent(worker["id"])
    assert changed is False and len(ids) == 1
    with SessionLocal() as db:
        message = db.get(Message, ids[0])
        assert json.loads(message.mentions_json) == [supervisor["handle"]]
        routed = db.scalar(select(AgentRun).where(
            AgentRun.trigger_message_id == message.id,
            AgentRun.agent_id == supervisor["id"],
        ))
        assert routed is not None
        assert routed.status == "queued" and routed.trigger_type == "mention"
        assert db.get(AgentRun, run_id).status == "done"
