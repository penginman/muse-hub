"""Batch 2 overview endpoint tests."""

import uuid
from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import SessionLocal, get_db
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models import Agent, AgentRun, Base, Channel, Message, ScheduledJob, Task, User
from app.models.base import utcnow
from app.services.live_status_service import STALLED_SECONDS


def _seed_overview_rows():
    """Seed one direct fleet, active tasks and an errored job."""
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        channel = Channel(slug=f"ov-{suffix}", name=f"总览频道 {suffix}")
        db.add(channel)
        db.flush()
        low = Agent(
            handle=f"low-{suffix}", display_name="低额度成员", transport="muse_direct",
            status="thinking", token_hash=uuid.uuid4().hex, quota_percent_used=91.0,
            quota_topup_balance=0, current_step="整理候选方案", progress=40,
        )
        expired = Agent(
            handle=f"exp-{suffix}", display_name="过期成员", transport="muse_direct",
            status="auth_expired", token_hash=uuid.uuid4().hex, quota_percent_used=50.0,
        )
        db.add_all([low, expired])
        db.flush()
        running = Task(
            channel_id=channel.id, title="跨频道总览任务", instruction="do it",
            status="running", priority="high", progress=55,
            assignee_agent_id=low.id, current_step="核对数据", updated_at=utcnow(),
        )
        done = Task(
            channel_id=channel.id, title="今日完成任务", instruction="done",
            status="done", priority="normal", progress=100, updated_at=utcnow(),
        )
        db.add_all([running, done])
        job = ScheduledJob(
            channel_id=channel.id, target_agent_id=low.id, title="夜间巡检",
            prompt="check", enabled=True, next_run_at=utcnow() + timedelta(hours=1),
            last_status="error", last_error="proxy http://user:pass@10.1.2.3:8080 failed",
        )
        db.add(job)
        db.commit()
        return {"channel_id": channel.id, "task_id": running.id, "job_id": job.id}


def test_overview_requires_admin(client):
    """Anonymous callers cannot read the command deck."""
    response = client.get("/api/overview")
    assert response.status_code == 401


def test_overview_returns_batched_snapshot(client, admin_headers):
    """The payload aggregates fleet, tasks, jobs and actionable alerts."""
    seeded = _seed_overview_rows()
    response = client.get("/api/overview", headers=admin_headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert set(data) == {
        "agents_summary", "quota_summary", "tasks_summary", "pending_approvals_count",
        "active_tasks", "upcoming_jobs", "alerts",
    }
    assert data["agents_summary"]["total"] >= 2
    assert data["agents_summary"]["auth_expired"] >= 1
    assert data["agents_summary"]["low_quota"] >= 1
    assert data["quota_summary"]["average_remaining_percent"] is not None
    assert data["tasks_summary"]["running"] >= 1
    assert data["tasks_summary"]["done_today"] >= 1
    task_ids = [item["id"] for item in data["active_tasks"]]
    assert seeded["task_id"] in task_ids
    assert all(item["status"] in {"pending", "running", "waiting_human"} for item in data["active_tasks"])
    assert seeded["job_id"] in [item["id"] for item in data["upcoming_jobs"]]
    kinds = {item["kind"] for item in data["alerts"]}
    assert {"auth_expired", "low_quota", "job_error"} <= kinds
    assert "user:pass" not in response.text
    assert "10.1.2.3" not in response.text


def _seed_stalled_run() -> int:
    """Seed a running run whose last activity exceeds the stall threshold."""
    suffix = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        channel = Channel(slug=f"stall-{suffix}", name=f"卡顿频道 {suffix}")
        db.add(channel)
        db.flush()
        agent = Agent(
            handle=f"stall-{suffix}", display_name="卡顿成员", transport="external_mcp",
            status="working", token_hash=uuid.uuid4().hex,
        )
        db.add(agent)
        db.flush()
        message = Message(channel_id=channel.id, sender_type="human", sender_name="tester", content="@stall")
        db.add(message)
        db.flush()
        run = AgentRun(
            channel_id=channel.id, trigger_message_id=message.id, agent_id=agent.id,
            trigger_type="mention", status="running",
            started_at=utcnow() - timedelta(seconds=STALLED_SECONDS + 10),
        )
        db.add(run)
        db.commit()
        return channel.id


def test_overview_empty_database(client):
    """An empty database returns zeroed counters and empty lists."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    ScheduledJob.__table__.create(engine, checkfirst=True)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        admin = User(username="empty-admin", password_hash=hash_password("test"), role="admin")
        db.add(admin)
        db.commit()
        admin_id = admin.id

    def override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    try:
        token = create_access_token(str(admin_id), "admin")
        response = client.get("/api/overview", headers={"Authorization": f"Bearer {token}"})
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["agents_summary"] == {"total": 0, "online": 0, "working": 0, "auth_expired": 0, "low_quota": 0}
    assert data["quota_summary"] == {"average_remaining_percent": None, "total_topup_balance": 0, "checked_count": 0}
    assert data["tasks_summary"] == {"pending": 0, "running": 0, "waiting_human": 0, "rejected": 0, "done_today": 0, "failed_today": 0}
    assert data["pending_approvals_count"] == 0
    assert data["active_tasks"] == data["upcoming_jobs"] == data["alerts"] == []


def test_overview_reports_stalled_run(client, admin_headers):
    """A running run older than the stall threshold raises a high alert."""
    channel_id = _seed_stalled_run()
    response = client.get("/api/overview", headers=admin_headers)
    assert response.status_code == 200, response.text
    alerts = response.json()["data"]["alerts"]
    assert any(item["kind"] == "stalled" and item["channel_id"] == channel_id for item in alerts)
