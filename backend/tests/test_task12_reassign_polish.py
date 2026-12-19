"""Task #12 acceptance tests: safe running-task reassignment and failed-run reuse."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, Task
from app.models.base import utcnow


def _create_channel(client, headers):
    slug = f"reassign-{uuid.uuid4().hex[:10]}"
    response = client.post("/api/channels", json={"slug": slug, "name": slug, "max_hops": 6}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _add_member(client, headers, channel_id, agent_id):
    response = client.post(f"/api/channels/{channel_id}/members", json={"agent_id": agent_id}, headers=headers)
    assert response.status_code == 201, response.text


def _create_task(client, headers, channel_id, agent_id):
    response = client.post(
        "/api/tasks",
        json={"channel_id": channel_id, "title": f"转派-{uuid.uuid4().hex[:6]}", "instruction": "测试", "assignee_agent_id": agent_id, "priority": "normal"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _setup(client, admin_headers, agent_factory, agents=2):
    created = [agent_factory(transport="hosted") for _ in range(agents)]
    channel = _create_channel(client, admin_headers)
    for agent in created:
        _add_member(client, admin_headers, channel["id"], agent["id"])
    return created, channel


def test_reassign_running_task_clears_lease_and_cancels_old_run(client, admin_headers, agent_factory):
    [agent_a, agent_b], channel = _setup(client, admin_headers, agent_factory)
    task = _create_task(client, admin_headers, channel["id"], agent_a["id"])
    with SessionLocal() as db:
        row = db.get(Task, task["id"])
        row.status = "running"
        row.lease_token = "old-lease"
        row.lease_expires_at = utcnow() + timedelta(minutes=5)
        row.current_step = "旧负责人处理中"
        old_run = db.scalar(select(AgentRun).where(AgentRun.task_id == task["id"], AgentRun.agent_id == agent_a["id"]))
        old_run.status = "running"
        old_run.started_at = utcnow()
        db.commit()

    response = client.patch(f"/api/tasks/{task['id']}", json={"assignee_agent_id": agent_b["id"]}, headers=admin_headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["status"] == "pending"
    assert data["lease_expires_at"] is None
    assert data["current_step"] == "已转派，等待新负责人接单"

    with SessionLocal() as db:
        runs = db.scalars(select(AgentRun).where(AgentRun.task_id == task["id"]).order_by(AgentRun.id)).all()
        old_run = next(run for run in runs if run.agent_id == agent_a["id"])
        new_run = next(run for run in runs if run.agent_id == agent_b["id"])
        assert old_run.status == "cancelled" and old_run.error_detail == "task_reassigned"
        assert new_run.status == "queued"


def test_reassign_back_to_previously_failed_agent_queues_fresh_run(client, admin_headers, agent_factory):
    [agent_a, agent_b], channel = _setup(client, admin_headers, agent_factory)
    task = _create_task(client, admin_headers, channel["id"], agent_a["id"])
    with SessionLocal() as db:
        old_run = db.scalar(select(AgentRun).where(AgentRun.task_id == task["id"], AgentRun.agent_id == agent_a["id"]))
        old_run.status = "failed"
        old_run.error_detail = "boom"
        old_run.started_at = utcnow()
        old_run.finished_at = utcnow()
        db.commit()

    assert client.patch(f"/api/tasks/{task['id']}", json={"assignee_agent_id": agent_b["id"]}, headers=admin_headers).status_code == 200
    assert client.patch(f"/api/tasks/{task['id']}", json={"assignee_agent_id": agent_a["id"]}, headers=admin_headers).status_code == 200
    with SessionLocal() as db:
        runs = list(db.scalars(select(AgentRun).where(
            AgentRun.task_id == task["id"], AgentRun.agent_id == agent_a["id"]
        ).order_by(AgentRun.id)).all())
        assert [run.status for run in runs] == ["failed", "queued"]
        assert runs[0].error_detail == "boom"  # terminal history preserved
        assert runs[1].error_detail is None and runs[1].started_at is None


@pytest.mark.parametrize("status", ["offline", "auth_expired", "pending_handshake"])
def test_reassign_rejects_unavailable_agent(client, admin_headers, agent_factory, status):
    [agent_a, agent_b], channel = _setup(client, admin_headers, agent_factory)
    task = _create_task(client, admin_headers, channel["id"], agent_a["id"])
    with SessionLocal() as db:
        db.get(Agent, agent_b["id"]).status = status
        db.commit()
    response = client.patch(f"/api/tasks/{task['id']}", json={"assignee_agent_id": agent_b["id"]}, headers=admin_headers)
    assert response.status_code == 409
    assert "不可用" in response.text
