"""Long-running agents must not be falsely reported as failed."""

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, Channel, ChannelMember, Message
from app.services import muse_direct_client
from app.services.muse_direct import chat as chat_mod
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
