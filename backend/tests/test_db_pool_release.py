"""Regression tests for QueuePool exhaustion during long agent waits."""

import asyncio
import uuid

from app.core.config import settings
from app.core.db import SessionLocal, engine, release_connection
from app.models import AgentRun, Message
from app.services import hosted_runner
from app.services.muse_direct_runtime import runs as direct_runs


def _data(response):
    assert response.status_code in (200, 201), response.text
    return response.json()["data"]


def _channel_with_member(client, headers, agent_id):
    slug = f"pool-{uuid.uuid4().hex[:8]}"
    channel = _data(client.post(
        "/api/channels", json={"slug": slug, "name": f"#{slug}", "topic": "pool"}, headers=headers
    ))
    _data(client.post(
        f"/api/channels/{channel['id']}/members",
        json={"agent_id": agent_id, "auto_reply": True}, headers=headers,
    ))
    return channel


def _queued_run(channel_id, agent_id):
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
        return run.id


def test_engine_pool_is_explicitly_sized():
    assert engine.pool.size() == settings.db_pool_size
    assert engine.pool._max_overflow == settings.db_max_overflow
    assert engine.pool._timeout == settings.db_pool_timeout_seconds


def test_release_connection_returns_connection_to_pool(client):
    with SessionLocal() as db:
        db.execute(Message.__table__.select().limit(1))
        assert engine.pool.checkedout() >= 1
        release_connection(db)
        assert engine.pool.checkedout() == 0


def test_direct_run_releases_connection_while_waiting_for_reply(
    client, admin_headers, agent_factory, monkeypatch
):
    agent = agent_factory(transport="muse_direct", muse_cookie="hatch_sess=pool-test")
    channel = _channel_with_member(client, admin_headers, agent["id"])
    run_id = _queued_run(channel["id"], agent["id"])
    checked_out = []

    async def fake_send(snapshot, prompt, session_id, on_progress=None):
        checked_out.append(engine.pool.checkedout())
        return "direct 回复"

    monkeypatch.setattr(direct_runs, "_send_direct", fake_send)
    monkeypatch.setattr(direct_runs, "_ensure_channel_session", lambda run_id, agent_id, *args: "sess-pool")
    asyncio.run(direct_runs.process_run(run_id, agent["id"]))
    assert checked_out == [0]
    with SessionLocal() as db:
        assert db.get(AgentRun, run_id).status == "done"


def test_hosted_run_releases_connection_while_waiting_for_llm(
    client, admin_headers, agent_factory, monkeypatch
):
    agent = agent_factory(transport="hosted", model_id="mock-model")
    channel = _channel_with_member(client, admin_headers, agent["id"])
    run_id = _queued_run(channel["id"], agent["id"])
    checked_out = []

    async def fake_llm(agent_obj, task_obj, context):
        checked_out.append(engine.pool.checkedout())
        return "hosted 回复"

    monkeypatch.setattr(hosted_runner, "_call_wb2api", fake_llm)
    asyncio.run(hosted_runner.process_run(run_id, agent["id"]))
    assert checked_out == [0]
    with SessionLocal() as db:
        assert db.get(AgentRun, run_id).status == "done"
