"""Regression tests: long context is injected once per Muse session."""

import asyncio
from types import SimpleNamespace

from app.core.db import SessionLocal
from app.models import AgentRun, ChannelMember, Message
from app.services.muse_direct_runtime import prompting, runs as direct_runs


def _agent():
    return SimpleNamespace(
        id=1, handle="alice", display_name="Alice", role="worker",
        system_prompt="负责后端", transport="muse_direct", persona_synced_at=None,
    )


def _context(summary="阶段摘要正文"):
    return {
        "channel_id": 7, "channel_name": "研发群", "channel_type": "dm",
        "summary": {"content": summary}, "tier1": [], "tier2": [],
        "tier3": [], "personal_memory": [],
    }


def _trigger(content="在吗"):
    return SimpleNamespace(
        id=99, content=content, sender_name="admin", channel_id=7, thread_id=None
    )


def test_fallback_prompt_levels():
    agent, task, context = _agent(), SimpleNamespace(id=None), _context()
    full = prompting._build_prompt(agent, task, _trigger(), context, bootstrap_level="full")
    assert prompting.DEFAULT_TEAM_RULES in full
    assert "阶段摘要正文" in full

    slim = prompting._build_prompt(agent, task, _trigger(), context, bootstrap_level="none")
    assert slim == "在吗"

    update = prompting._build_prompt(
        agent, task, _trigger(), _context("新阶段摘要"), bootstrap_level="context"
    )
    assert update.startswith("在吗")
    assert "新阶段摘要" in update
    assert prompting.DEFAULT_TEAM_RULES not in update


def test_bootstrap_hash_splits_static_and_dynamic():
    agent = _agent()
    first = prompting._bootstrap_hash(agent, _context("摘要一"), "@alice")
    second = prompting._bootstrap_hash(agent, _context("摘要二"), "@alice")
    # system:global:project:static:dynamic — only the dynamic part moves.
    assert first.split(":")[:4] == second.split(":")[:4]
    assert first.split(":")[4] != second.split(":")[4]


def _data(response):
    assert response.status_code in (200, 201), response.text
    return response.json()["data"]


def _queued_run(channel_id, agent_id, content):
    with SessionLocal() as db:
        message = Message(
            channel_id=channel_id, sender_type="human", sender_name="admin",
            msg_type="chat", content=content, mentions_json="[]", hop_count=0,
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


def test_direct_run_bootstraps_once_per_session(
    client, admin_headers, agent_factory, monkeypatch
):
    agent = agent_factory(transport="muse_direct", muse_cookie="hatch_sess=ctx-test")
    channel = _data(client.post(
        f"/api/channels/dm/{agent['id']}", headers=admin_headers
    ))
    prompts = []

    async def fake_send(snapshot, prompt, session_id, on_progress=None):
        prompts.append(prompt)
        return "回复"

    monkeypatch.setattr(direct_runs, "_send_direct", fake_send)
    monkeypatch.setattr(
        direct_runs, "_ensure_channel_session", lambda run_id, agent_id, *args: "sess-ctx"
    )
    for content in ("第一条", "第二条"):
        run_id = _queued_run(channel["id"], agent["id"], content)
        asyncio.run(direct_runs.process_run(run_id, agent["id"]))

    assert prompting.DEFAULT_TEAM_RULES in prompts[0]
    assert "第一条" in prompts[0]
    assert prompts[1] == "第二条"
    with SessionLocal() as db:
        member = db.query(ChannelMember).filter_by(
            channel_id=channel["id"], agent_id=agent["id"]
        ).one()
        assert member.prompt_session_id == "sess-ctx"
        assert member.prompt_context_hash
