"""Queue interrupt: admin interjection, merged reply, queue controls."""

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.core.exceptions import ConflictError
from app.models import Agent, AgentRun, ChannelMember, Message, Task
from app.schemas.bridge import AgentMessageIn
from app.services import bridge_service, hosted_runner, muse_direct_client
from app.services.muse_direct_runtime import helpers, proactive
from app.services.muse_direct_runtime import runs as direct_runs


def _data(response):
    assert response.status_code in (200, 201), response.text
    return response.json()["data"]


def _channel(client, headers):
    slug = f"qi-{uuid.uuid4().hex[:8]}"
    return _data(client.post(
        "/api/channels", json={"slug": slug, "name": f"#{slug}", "topic": "queue"},
        headers=headers,
    ))


def _member(client, headers, channel_id, agent_id, role="member"):
    response = client.post(
        f"/api/channels/{channel_id}/members",
        json={"agent_id": agent_id, "auto_reply": True, "channel_role": role},
        headers=headers,
    )
    assert response.status_code == 201, response.text


_CREATED_AGENT_IDS: list[int] = []


@pytest.fixture(autouse=True)
def _cleanup_created_agents():
    """Leave no queued direct runs behind for later runner tests to drain."""
    yield
    if _CREATED_AGENT_IDS:
        with SessionLocal() as db:
            db.execute(
                update(AgentRun)
                .where(
                    AgentRun.agent_id.in_(_CREATED_AGENT_IDS),
                    AgentRun.status.in_(("queued", "running")),
                )
                .values(status="cancelled", error_detail="test_cleanup")
            )
            db.execute(
                update(Agent)
                .where(Agent.id.in_(_CREATED_AGENT_IDS))
                .values(status="offline")
            )
            db.commit()
        _CREATED_AGENT_IDS.clear()


def _direct(agent_factory, role="worker"):
    handle = f"qi-{uuid.uuid4().hex[:6]}"
    agent = agent_factory(
        handle=handle, display_name=handle, role=role,
        transport="muse_direct", muse_cookie="hatch_sess=qi",
    )
    _CREATED_AGENT_IDS.append(agent["id"])
    return agent


def _run(channel_id, agent_id, content, status="queued", task_id=None, trigger_type="mention"):
    with SessionLocal() as db:
        message = Message(
            channel_id=channel_id, sender_type="human", sender_name="admin",
            msg_type="chat", content=content, mentions_json="[]", hop_count=0,
        )
        db.add(message)
        db.flush()
        run = AgentRun(
            channel_id=channel_id, trigger_message_id=message.id, agent_id=agent_id,
            task_id=task_id, trigger_type=trigger_type, status=status, hop_count=0,
        )
        db.add(run)
        db.commit()
        return message.id, run.id


def _task(channel_id, agent_id, status="running"):
    with SessionLocal() as db:
        task = Task(
            channel_id=channel_id, title="worker 任务", instruction="做任务",
            assignee_agent_id=agent_id, status=status, created_by="admin",
        )
        db.add(task)
        db.commit()
        return task.id


def test_admin_interjection_interrupts_supervisor_and_merges_reply(
    client, admin_headers, agent_factory, monkeypatch
):
    supervisor = _direct(agent_factory, role="coordinator")
    worker = _direct(agent_factory)
    channel = _channel(client, admin_headers)
    _member(client, admin_headers, channel["id"], supervisor["id"], role="supervisor")
    _member(client, admin_headers, channel["id"], worker["id"])
    _old_msg, old_run_id = _run(
        channel["id"], supervisor["id"], "原指令：总结本周进展", status="running"
    )
    worker_task_id = _task(channel["id"], worker["id"], status="pending")
    _w_msg, worker_run_id = _run(
        channel["id"], worker["id"], "任务触发", task_id=worker_task_id,
        trigger_type="task",
    )
    with SessionLocal() as db:
        db.get(Agent, supervisor["id"]).status = "working"
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel["id"],
            ChannelMember.agent_id == supervisor["id"],
        ))
        member.meta_session_id = "sess-supervisor"
        db.commit()
    remote_cancelled = []
    monkeypatch.setattr(
        muse_direct_client, "cancel_chat",
        lambda snapshot, session_id=None: remote_cancelled.append((snapshot.id, session_id)),
    )

    posted = _data(client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"content": f"@{supervisor['handle']} 新指令：改成只列风险"},
        headers=admin_headers,
    ))
    assert posted["triggered_agent_ids"] == [supervisor["id"]]
    assert remote_cancelled == [(supervisor["id"], "sess-supervisor")]
    with SessionLocal() as db:
        old_run = db.get(AgentRun, old_run_id)
        assert old_run.status == "interrupted"
        assert old_run.error_detail == "interrupted_by_admin"
        new_run = db.scalar(select(AgentRun).where(
            AgentRun.trigger_message_id == posted["id"],
            AgentRun.agent_id == supervisor["id"],
        ))
        assert new_run.status == "queued"
        assert new_run.interrupted_run_id == old_run_id
        assert new_run.priority >= 1
        new_run_id = new_run.id
        # Worker task run is not interrupted or cancelled by the interjection.
        assert db.get(AgentRun, worker_run_id).status == "queued"

    prompts = []

    async def fake_send(snapshot, prompt, session_id, on_progress=None):
        prompts.append(prompt)
        return "合并回复：进展与风险"

    monkeypatch.setattr(direct_runs, "_send_direct", fake_send)
    monkeypatch.setattr(
        direct_runs, "_ensure_channel_session", lambda *args: "sess-supervisor"
    )
    monkeypatch.setattr(direct_runs, "_sync_shared_workspace", lambda *args, **kwargs: None)
    asyncio.run(direct_runs.process_run(new_run_id, supervisor["id"]))

    assert "原指令：总结本周进展" in prompts[0]
    assert "新指令：改成只列风险" in prompts[0]
    assert "只回复一条" in prompts[0]
    with SessionLocal() as db:
        replies = list(db.scalars(select(Message).where(
            Message.channel_id == channel["id"], Message.sender_type == "agent",
        )).all())
        assert [reply.content for reply in replies] == ["合并回复：进展与风险"]
        assert db.get(AgentRun, new_run_id).status == "done"

    _assert_late_reply_hidden(channel["id"], supervisor["id"], old_run_id)


def _assert_late_reply_hidden(channel_id, supervisor_id, old_run_id):
    """The interrupted run's late reply must not surface afterwards."""
    with SessionLocal() as db:
        old_run = db.get(AgentRun, old_run_id)
        agent = db.get(Agent, supervisor_id)
        task = SimpleNamespace(id=None)
        asyncio.run(direct_runs._finish_success(db, old_run, agent, task, "", "迟到回复"))
        with pytest.raises(ConflictError):
            bridge_service.post_message(
                db, agent, channel_id, AgentMessageIn(content="迟到回复"),
                run_id=old_run_id,
            )
        db.rollback()
        replies = list(db.scalars(select(Message).where(
            Message.channel_id == channel_id, Message.sender_type == "agent",
        )).all())
        assert [reply.content for reply in replies] == ["合并回复：进展与风险"]


def test_task_run_other_channel_and_worker_chat_are_not_interrupted(
    client, admin_headers, agent_factory, monkeypatch
):
    supervisor = _direct(agent_factory, role="coordinator")
    worker = _direct(agent_factory)
    channel = _channel(client, admin_headers)
    other = _channel(client, admin_headers)
    for channel_id in (channel["id"], other["id"]):
        _member(client, admin_headers, channel_id, supervisor["id"], role="supervisor")
        _member(client, admin_headers, channel_id, worker["id"])
    _m, other_run_id = _run(other["id"], supervisor["id"], "别频道", status="running")
    task_id = _task(channel["id"], worker["id"], status="running")
    _m, task_run_id = _run(
        channel["id"], worker["id"], "任务", status="running",
        task_id=task_id, trigger_type="task",
    )
    cancelled = []
    monkeypatch.setattr(
        muse_direct_client, "cancel_chat",
        lambda snapshot, session_id=None: cancelled.append(snapshot.id),
    )
    _data(client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"content": f"@{supervisor['handle']} 插话"},
        headers=admin_headers,
    ))
    with SessionLocal() as db:
        assert db.get(AgentRun, other_run_id).status == "running"
        assert db.get(AgentRun, task_run_id).status == "running"
    assert cancelled == []

    # A worker's running chat reply is not interrupted by admin either.
    _m, worker_chat_id = _run(channel["id"], worker["id"], "worker 聊天", status="running")
    _data(client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"content": f"@{worker['handle']} 补充一句"},
        headers=admin_headers,
    ))
    with SessionLocal() as db:
        assert db.get(AgentRun, worker_chat_id).status == "running"
    assert cancelled == []


def test_interrupted_late_reply_is_dropped_by_proactive_sync(agent_factory, monkeypatch):
    supervisor = _direct(agent_factory, role="coordinator")
    with SessionLocal() as db:
        from app.models import Channel

        channel = Channel(
            slug=f"qi-{uuid.uuid4().hex[:8]}", name="QI", channel_type="group"
        )
        db.add(channel)
        db.flush()
        db.add(ChannelMember(
            channel_id=channel.id, agent_id=supervisor["id"],
            channel_role="supervisor", meta_session_id="sess-late",
        ))
        channel_id = channel.id
        db.commit()
    _m, old_run_id = _run(channel_id, supervisor["id"], "原指令", status="interrupted")
    _m, new_run_id = _run(channel_id, supervisor["id"], "新指令")
    with SessionLocal() as db:
        db.get(AgentRun, new_run_id).interrupted_run_id = old_run_id
        agent = db.get(Agent, supervisor["id"])
        agent.status = "working"
        agent.last_seen_seq = 5
        db.commit()
    monkeypatch.setattr(
        muse_direct_client, "list_chat_events",
        lambda *_a, **_k: [{"seq": 6, "event_name": "message.assistant"}],
    )
    monkeypatch.setattr(
        muse_direct_client, "rich_message",
        lambda event: {"text": "迟到回复", "choices": [], "files": [],
                       "final": True, "seq": event["seq"]},
    )
    changed, ids = proactive._proactive_agent(supervisor["id"])
    assert changed is False and ids == []
    with SessionLocal() as db:
        assert db.scalar(select(Message).where(
            Message.channel_id == channel_id, Message.content == "迟到回复",
        )) is None
        assert db.get(Agent, supervisor["id"]).last_seen_seq == 6


def test_queue_cancel_prioritize_isolated_by_agent_and_channel(
    client, admin_headers, agent_factory
):
    agent_a = _direct(agent_factory)
    agent_b = _direct(agent_factory)
    channel = _channel(client, admin_headers)
    other = _channel(client, admin_headers)
    for channel_id in (channel["id"], other["id"]):
        _member(client, admin_headers, channel_id, agent_a["id"])
        _member(client, admin_headers, channel_id, agent_b["id"])
    _m, run1 = _run(channel["id"], agent_a["id"], "一")
    _m, run2 = _run(channel["id"], agent_a["id"], "二")
    _m, run3 = _run(channel["id"], agent_a["id"], "三")
    _m, other_run = _run(other["id"], agent_a["id"], "别频道")
    _m, peer_run = _run(channel["id"], agent_b["id"], "队友")

    prioritized = _data(client.post(
        f"/api/channels/{channel['id']}/runs/{run3}/prioritize", headers=admin_headers
    ))
    assert prioritized["queue_position"] == 1
    assert prioritized["priority"] >= 1
    with SessionLocal() as db:
        assert helpers._next_queued_run(db, agent_a["id"]).id == run3
        assert db.get(AgentRun, other_run).priority == 0
        assert db.get(AgentRun, peer_run).priority == 0

    cancelled = _data(client.post(
        f"/api/channels/{channel['id']}/runs/{run2}/cancel", headers=admin_headers
    ))
    assert cancelled["status"] == "cancelled"
    with SessionLocal() as db:
        assert db.get(AgentRun, run1).status == "queued"
        assert db.get(AgentRun, other_run).status == "queued"
        assert db.get(AgentRun, peer_run).status == "queued"

    live = _data(client.get(
        f"/api/channels/{channel['id']}/live-status", headers=admin_headers
    ))
    positions = {item["run_id"]: item["queue_position"] for item in live["items"]}
    assert positions[run3] == 1 and positions[run1] == 2 and positions[peer_run] == 1
    live_other = _data(client.get(
        f"/api/channels/{other['id']}/live-status", headers=admin_headers
    ))
    assert {item["run_id"]: item["queue_position"] for item in live_other["items"]} == {
        other_run: 1
    }

    # Wrong channel is a 404; terminal runs conflict instead of mutating.
    wrong = client.post(
        f"/api/channels/{other['id']}/runs/{run1}/cancel", headers=admin_headers
    )
    assert wrong.status_code == 404, wrong.text
    again = client.post(
        f"/api/channels/{channel['id']}/runs/{run2}/prioritize", headers=admin_headers
    )
    assert again.status_code == 409, again.text


def test_hosted_prompt_merges_interrupted_instruction():
    agent = SimpleNamespace(
        handle="boss", system_prompt="", model_id="mock",
    )
    task = SimpleNamespace(id=None, instruction="新指令")
    messages = hosted_runner._build_messages(
        agent, task, {"tier1": [], "tier3": [], "interrupted_instruction": "原指令"}
    )
    assert "原指令" in messages[-1]["content"]
    assert "新指令" in messages[-1]["content"]
    assert "只回复一条" in messages[-1]["content"]
