"""P0-2: approvals bind task_id / run_id / thread_id; interactions filter by task."""

import time
import uuid

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import (
    Agent, AgentRun, AgentSessionBinding, Channel, ChannelMember, InteractionRequest, Message, Task, Thread,
)
from app.services import muse_direct_client, muse_direct_runner

from tests.e2e_support import channel as make_channel, data, member


def _agent(agent_factory, **overrides):
    overrides.setdefault("transport", "muse_direct")
    overrides.setdefault("muse_cookie", "hatch_sess=p0-2")
    return agent_factory(**overrides)


def _thread(client, headers, channel_id, title="p0-2 thread"):
    response = client.post(
        f"/api/channels/{channel_id}/threads", json={"title": title}, headers=headers
    )
    assert response.status_code == 201, response.text
    return data(response)


def _approval_row(external_id, session_id="sess-x"):
    row = {
        "id": external_id,
        "title": "读取本地文件",
        "action": "files.read",
        "summary": "Muse 想读取工作区文件",
        "details": {"path": "/workspace/report.md"},
        "expires_at_ms": int(time.time() * 1000) + 60000,
        "revision": 1,
        "options": [
            {"kind": "allow_once", "label": "允许一次", "scope": None},
            {"kind": "deny", "label": "拒绝", "scope": None},
        ],
    }
    if session_id is not None:
        row["session_id"] = session_id
    return row


def _setup_context(client, headers, agent_factory, *, with_task=True, with_thread=True):
    """Create channel/thread/(task)/trigger/running run for one direct agent."""
    agent = _agent(agent_factory)
    ch = make_channel(client, headers, "p02")
    member(client, headers, ch["id"], agent["id"])
    thread = _thread(client, headers, ch["id"]) if with_thread else None
    with SessionLocal() as db:
        trigger = Message(
            channel_id=ch["id"], thread_id=thread["id"] if thread else None,
            sender_type="human", sender_name="admin", msg_type="chat",
            content="hi", mentions_json="[]", hop_count=0,
        )
        db.add(trigger); db.flush()
        task = None
        if with_task:
            task = Task(
                channel_id=ch["id"], thread_id=thread["id"] if thread else None,
                title="审批任务", instruction="做", status="running",
                assignee_agent_id=agent["id"], created_by="admin",
            )
            db.add(task); db.flush()
        run = AgentRun(
            channel_id=ch["id"], trigger_message_id=trigger.id, agent_id=agent["id"],
            trigger_type="mention", status="running", hop_count=0,
            task_id=task.id if task is not None else None,
        )
        db.add(run); db.flush()
        row = db.get(Agent, agent["id"])
        row.current_run_id = run.id
        if task is not None:
            row.current_task_id = task.id
        db.commit()
        ids = {
            "agent": agent["id"], "channel": ch["id"],
            "thread": thread["id"] if thread else None,
            "task": task.id if task is not None else None, "run": run.id,
            "trigger": trigger.id,
        }
    return ids


def test_migration_adds_interaction_context_columns(tmp_path, monkeypatch):
    """v6 adds both interaction correlation columns and the cookie refresh column."""
    from sqlalchemy import create_engine, text

    from app.core import db as db_module

    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(db_module, "engine", engine)
    db_module.init_db()
    assert db_module.current_schema_version() == db_module.LATEST_SCHEMA_VERSION == 6
    with engine.connect() as conn:
        columns = {row[1] for row in conn.execute(text("PRAGMA table_info(interaction_requests)"))}
        assert {"run_id", "thread_id"} <= columns
        agent_columns = {row[1] for row in conn.execute(text("PRAGMA table_info(agents)"))}
        assert "cookie_refresh_json" in agent_columns
        indexes = {row[0] for row in conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='interaction_requests'")
        )}
        assert {
            "ix_interaction_requests_task_id", "ix_interaction_requests_task_id_status",
            "ix_interaction_requests_run_id", "ix_interaction_requests_thread_id",
        } <= indexes
    # Idempotent re-run.
    db_module.init_db()
    assert db_module.current_schema_version() == 6


def test_native_approval_binds_task_run_thread_by_session_binding(
    client, admin_headers, agent_factory, monkeypatch
):
    ids = _setup_context(client, admin_headers, agent_factory)
    with SessionLocal() as db:
        db.add(AgentSessionBinding(
            agent_id=ids["agent"], channel_id=ids["channel"], scope_type="task",
            scope_id=ids["task"], meta_session_id="sess-task-1",
        ))
        db.commit()
    monkeypatch.setattr(
        muse_direct_client, "list_pending_approvals",
        lambda _a: [_approval_row("appr-task-1", "sess-task-1")],
    )
    with SessionLocal() as db:
        created = muse_direct_runner.sync_agent_approvals(db, db.get(Agent, ids["agent"]))
        assert len(created) == 1
        card = created[0]
        assert card.task_id == ids["task"]
        assert card.run_id == ids["run"]
        assert card.thread_id == ids["thread"]
        assert card.channel_id == ids["channel"]
        message = db.get(Message, card.message_id)
        assert message.task_id == ids["task"] and message.thread_id == ids["thread"]
        card_id = card.id

    response = client.get(
        "/api/interactions",
        params={"task_id": ids["task"], "status": "pending"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    payload = data(response)
    assert payload["total"] == 1
    item = payload["items"][0]
    assert item["id"] == card_id
    assert item["run_id"] == ids["run"] and item["thread_id"] == ids["thread"]


def test_native_approval_binds_thread_scope_run(client, admin_headers, agent_factory, monkeypatch):
    ids = _setup_context(client, admin_headers, agent_factory, with_task=False)
    with SessionLocal() as db:
        db.add(AgentSessionBinding(
            agent_id=ids["agent"], channel_id=ids["channel"], scope_type="thread",
            scope_id=ids["thread"], meta_session_id="sess-thread-1",
        ))
        db.commit()
    monkeypatch.setattr(
        muse_direct_client, "list_pending_approvals",
        lambda _a: [_approval_row("appr-thread-1", "sess-thread-1")],
    )
    with SessionLocal() as db:
        card = muse_direct_runner.sync_agent_approvals(db, db.get(Agent, ids["agent"]))[0]
        assert card.thread_id == ids["thread"]
        assert card.run_id == ids["run"]
        assert card.task_id is None


def test_native_approval_falls_back_to_current_run_without_session(
    client, admin_headers, agent_factory, monkeypatch
):
    ids = _setup_context(client, admin_headers, agent_factory)
    monkeypatch.setattr(
        muse_direct_client, "list_pending_approvals",
        lambda _a: [_approval_row("appr-nosession", None)],
    )
    with SessionLocal() as db:
        card = muse_direct_runner.sync_agent_approvals(db, db.get(Agent, ids["agent"]))[0]
        assert card.task_id == ids["task"]
        assert card.run_id == ids["run"]
        assert card.thread_id == ids["thread"]


def test_native_approval_main_session_falls_back_to_current_run(
    client, admin_headers, agent_factory, monkeypatch
):
    ids = _setup_context(client, admin_headers, agent_factory)
    with SessionLocal() as db:
        db.get(Agent, ids["agent"]).muse_session_id = "main-sess"
        db.commit()
    monkeypatch.setattr(
        muse_direct_client, "list_pending_approvals",
        lambda _a: [_approval_row("appr-main", "main-sess")],
    )
    with SessionLocal() as db:
        card = muse_direct_runner.sync_agent_approvals(db, db.get(Agent, ids["agent"]))[0]
        assert card.task_id == ids["task"]
        assert card.run_id == ids["run"]
        assert card.thread_id == ids["thread"]


def test_native_approval_unmatched_session_does_not_cross_bind(
    client, admin_headers, agent_factory, monkeypatch
):
    ids = _setup_context(client, admin_headers, agent_factory, with_task=False)
    monkeypatch.setattr(
        muse_direct_client, "list_pending_approvals",
        lambda _a: [_approval_row("appr-unknown", "sess-not-bound")],
    )
    with SessionLocal() as db:
        created = muse_direct_runner.sync_agent_approvals(db, db.get(Agent, ids["agent"]))
        assert len(created) == 1
        card = created[0]
        assert card.task_id is None
        assert card.run_id is None
        assert card.thread_id is None
        assert card.channel_id is not None  # falls back to _agent_channel (DM)


def test_native_approval_without_context_stays_unbound(client, admin_headers, agent_factory, monkeypatch):
    agent = _agent(agent_factory)
    ch = make_channel(client, admin_headers, "p02-noc")
    member(client, admin_headers, ch["id"], agent["id"])
    monkeypatch.setattr(
        muse_direct_client, "list_pending_approvals",
        lambda _a: [_approval_row("appr-nocontext", None)],
    )
    with SessionLocal() as db:
        created = muse_direct_runner.sync_agent_approvals(db, db.get(Agent, agent["id"]))
        assert len(created) == 1
        card = created[0]
        assert (card.task_id, card.run_id, card.thread_id) == (None, None, None)
        assert card.channel_id is not None


def test_create_interaction_derives_task_run_thread(client, admin_headers, agent_factory):
    agent = _agent(agent_factory)
    ch = make_channel(client, admin_headers, "p02-create")
    member(client, admin_headers, ch["id"], agent["id"])
    thread = _thread(client, admin_headers, ch["id"])
    response = client.post(
        "/api/tasks",
        json={
            "channel_id": ch["id"], "title": "审批任务", "instruction": "做",
            "assignee_agent_id": agent["id"], "thread_id": thread["id"],
            "review_mode": "auto",
        },
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    task = data(response)
    run_id = task["agent_runs"][0]["id"]

    response = client.post(
        "/api/agent-bridge/interactions",
        json={
            "channel_id": ch["id"], "task_id": task["id"], "kind": "approval",
            "title": "需要批准", "description": "请确认",
        },
        headers={"Authorization": f"Bearer {agent['agent_token']}"},
    )
    assert response.status_code == 201, response.text
    card = data(response)
    assert card["task_id"] == task["id"]
    assert card["run_id"] == run_id
    assert card["thread_id"] == thread["id"]
    with SessionLocal() as db:
        message = db.get(Message, card["message_id"])
        assert message.thread_id == thread["id"]
        assert db.get(AgentRun, run_id).status == "waiting_approval"
        assert db.get(Task, task["id"]).status == "waiting_human"


def test_interactions_list_filters_by_task_id(client, admin_headers, agent_factory):
    agent = _agent(agent_factory)
    ch = make_channel(client, admin_headers, "p02-filter")
    member(client, admin_headers, ch["id"], agent["id"])
    cards = []
    for title in ("任务甲", "任务乙"):
        response = client.post(
            "/api/tasks",
            json={
                "channel_id": ch["id"], "title": title, "instruction": "做",
                "assignee_agent_id": agent["id"], "review_mode": "auto",
            },
            headers=admin_headers,
        )
        assert response.status_code == 201, response.text
        task = data(response)
        response = client.post(
            "/api/agent-bridge/interactions",
            json={
                "channel_id": ch["id"], "task_id": task["id"], "kind": "approval",
                "title": f"{title}审批", "description": "请确认",
            },
            headers={"Authorization": f"Bearer {agent['agent_token']}"},
        )
        assert response.status_code == 201, response.text
        cards.append((task["id"], data(response)["id"]))

    task_a, card_a = cards[0]
    response = client.get(
        "/api/interactions", params={"task_id": task_a}, headers=admin_headers
    )
    assert response.status_code == 200, response.text
    payload = data(response)
    assert payload["total"] == 1
    assert [item["id"] for item in payload["items"]] == [card_a]


def test_respond_native_reject_tolerates_stale_task(client, admin_headers, agent_factory, monkeypatch):
    ids = _setup_context(client, admin_headers, agent_factory)
    with SessionLocal() as db:
        task = db.get(Task, ids["task"])
        task.status = "done"
        db.add(AgentSessionBinding(
            agent_id=ids["agent"], channel_id=ids["channel"], scope_type="task",
            scope_id=ids["task"], meta_session_id="sess-stale",
        ))
        db.commit()
    monkeypatch.setattr(
        muse_direct_client, "list_pending_approvals",
        lambda _a: [_approval_row("appr-stale", "sess-stale")],
    )
    monkeypatch.setattr(
        muse_direct_client, "decide_approval",
        lambda _a, _eid, _choice, **_kw: {"ok": True},
    )
    with SessionLocal() as db:
        card = muse_direct_runner.sync_agent_approvals(db, db.get(Agent, ids["agent"]))[0]
        card_id = card.id
    response = client.post(
        f"/api/interactions/{card_id}/respond",
        json={"action": "decide", "choice_id": "deny"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert data(response)["status"] == "rejected"
    with SessionLocal() as db:
        assert db.get(Task, ids["task"]).status == "done"
        events = db.scalars(select(Message.id).where(Message.channel_id == ids["channel"])).all()
        assert events  # sanity: channel still intact
