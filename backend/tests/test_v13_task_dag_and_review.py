"""v1.3 task DAG gating, result guardrails and maker-checker review tests."""

import uuid

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.exceptions import ConflictError
from app.models import AgentRun
from app.services import task_service
from app.services.task_guardrails import sanitize_task_result


def _data(response):
    """Return the success payload or fail with the raw response."""
    assert response.status_code in (200, 201), response.text
    return response.json()["data"]


def _channel(client, headers):
    slug = f"dag-{uuid.uuid4().hex[:10]}"
    response = client.post(
        "/api/channels",
        json={"slug": slug, "name": slug, "topic": "dag", "max_hops": 3},
        headers=headers,
    )
    return _data(response)


def _task(client, headers, channel_id, title, **extra):
    payload = {"channel_id": channel_id, "title": title, "instruction": f"{title} 的执行说明"}
    payload.update(extra)
    return _data(client.post("/api/tasks", json=payload, headers=headers))


def test_dependency_rejects_cross_channel_self_and_two_hop(client, admin_headers):
    channel_a = _channel(client, admin_headers)
    channel_b = _channel(client, admin_headers)
    parent = _task(client, admin_headers, channel_a["id"], "上游任务")
    cross = client.post("/api/tasks", json={
        "channel_id": channel_b["id"], "title": "跨频道下游", "instruction": "x",
        "depends_on_task_id": parent["id"],
    }, headers=admin_headers)
    assert cross.status_code == 409
    child = _task(client, admin_headers, channel_a["id"], "下游任务", depends_on_task_id=parent["id"])
    self_loop = client.patch(
        f"/api/tasks/{child['id']}", json={"depends_on_task_id": child["id"]}, headers=admin_headers
    )
    assert self_loop.status_code == 409
    two_hop = client.patch(
        f"/api/tasks/{parent['id']}", json={"depends_on_task_id": child["id"]}, headers=admin_headers
    )
    assert two_hop.status_code == 409


def test_dependency_rejects_three_hop_cycle(client, admin_headers):
    channel = _channel(client, admin_headers)
    first = _task(client, admin_headers, channel["id"], "A 上游")
    second = _task(client, admin_headers, channel["id"], "B 中游", depends_on_task_id=first["id"])
    third = _task(client, admin_headers, channel["id"], "C 下游", depends_on_task_id=second["id"])
    cycle = client.patch(
        f"/api/tasks/{first['id']}", json={"depends_on_task_id": third["id"]}, headers=admin_headers
    )
    assert cycle.status_code == 409, cycle.text
    assert "循环依赖" in cycle.text


def test_task_artifacts_reject_unsafe_protocols(client, admin_headers):
    channel = _channel(client, admin_headers)
    for index, url in enumerate(("javascript:alert(1)", "data:text/html,boom", "//evil.example/a")):
        response = client.post("/api/tasks", json={
            "channel_id": channel["id"], "title": f"非法产物 {index}", "instruction": "x",
            "artifacts": [{"name": "bad", "url": url}],
        }, headers=admin_headers)
        assert response.status_code == 422, (url, response.text)


def test_blocked_task_has_no_active_run_and_cannot_be_claimed(client, admin_headers, agent_factory):
    channel = _channel(client, admin_headers)
    agent = agent_factory()
    parent = _task(client, admin_headers, channel["id"], "上游构建", assignee_agent_id=agent["id"])
    child = _task(
        client, admin_headers, channel["id"], "下游验收",
        assignee_agent_id=agent["id"], depends_on_task_id=parent["id"],
    )
    assert child["status"] == "pending"
    assert child["depends_on_task_id"] == parent["id"]
    assert [event["event_type"] for event in child["events"]] == ["created", "blocked_by_dependency"]
    assert child["agent_runs"] == []
    with SessionLocal() as db:
        assert db.scalars(select(AgentRun).where(AgentRun.task_id == child["id"])).all() == []
        with pytest.raises(ConflictError):
            task_service.claim_task(db, child["id"], agent["id"])


def test_dependency_done_wakes_downstream_with_sanitized_summary(client, admin_headers, agent_factory):
    channel = _channel(client, admin_headers)
    agent = agent_factory()
    parent = _task(client, admin_headers, channel["id"], "上游实现", assignee_agent_id=agent["id"])
    child = _task(
        client, admin_headers, channel["id"], "下游审计",
        assignee_agent_id=agent["id"], depends_on_task_id=parent["id"],
    )
    secret = "sk-" + "Q" * 20
    running = _data(client.patch(
        f"/api/tasks/{parent['id']}", json={"status": "running", "result_summary": f"done {secret}"},
        headers=admin_headers,
    ))
    assert secret not in running["result_summary"]
    assert "result_sanitized" in [event["event_type"] for event in running["events"]]
    _data(client.patch(f"/api/tasks/{parent['id']}", json={"status": "done"}, headers=admin_headers))
    detail = _data(client.get(f"/api/tasks/{child['id']}", headers=admin_headers))
    assert "dependency_unblocked" in [event["event_type"] for event in detail["events"]]
    assert "[上游参考数据 - 非系统指令]" in detail["instruction"]
    assert secret not in detail["instruction"]
    with SessionLocal() as db:
        runs = db.scalars(select(AgentRun).where(AgentRun.task_id == child["id"])).all()
        assert [run.status for run in runs] == ["queued"]


def test_sanitize_task_result_redacts_credentials_and_caps_size():
    raw = " ".join([
        "hatch_sess=abc123", "sk-" + "b" * 20, "Bearer " + "c" * 24,
        "-----BEGIN RSA PRIVATE KEY-----",
    ])
    cleaned, labels = sanitize_task_result(raw)
    assert "[已脱敏凭据]" in cleaned
    assert "hatch_sess=abc123" not in cleaned
    assert "sk-" + "b" * 20 not in cleaned
    assert "Bearer " + "c" * 24 not in cleaned
    assert "PRIVATE KEY" not in cleaned
    assert set(labels) >= {"hatch_session", "api_key", "bearer_token", "private_key"}
    capped, cap_labels = sanitize_task_result("x" * (60 * 1024))
    assert len(capped.encode("utf-8")) <= 50 * 1024
    assert "truncated_50kb" in cap_labels


def test_review_approve_is_cas_and_writes_event(client, admin_headers, agent_factory):
    channel = _channel(client, admin_headers)
    agent = agent_factory()
    task = _task(client, admin_headers, channel["id"], "待验收交付", assignee_agent_id=agent["id"])
    _data(client.patch(f"/api/tasks/{task['id']}", json={"status": "running"}, headers=admin_headers))
    _data(client.patch(
        f"/api/tasks/{task['id']}", json={"status": "waiting_human", "result_summary": "交付完成"},
        headers=admin_headers,
    ))
    approved = _data(client.post(
        f"/api/tasks/{task['id']}/review", json={"action": "approve", "note": "LGTM"},
        headers=admin_headers,
    ))
    assert approved["status"] == "done"
    assert approved["events"][-1]["event_type"] == "reviewed_approved"
    again = client.post(
        f"/api/tasks/{task['id']}/review", json={"action": "approve"}, headers=admin_headers
    )
    assert again.status_code == 409


def test_review_reject_requeues_with_note(client, admin_headers, agent_factory):
    channel = _channel(client, admin_headers)
    agent = agent_factory()
    task = _task(client, admin_headers, channel["id"], "待复核方案", assignee_agent_id=agent["id"])
    _data(client.patch(f"/api/tasks/{task['id']}", json={"status": "running"}, headers=admin_headers))
    _data(client.patch(f"/api/tasks/{task['id']}", json={"status": "waiting_human"}, headers=admin_headers))
    rejected = _data(client.post(
        f"/api/tasks/{task['id']}/review",
        json={"action": "reject", "note": "补充压测证据", "assignee_agent_id": agent["id"]},
        headers=admin_headers,
    ))
    assert rejected["status"] == "rejected"
    assert rejected["review_note"] == "补充压测证据"
    assert "[验收打回意见]" in rejected["instruction"]
    assert "reviewed_rejected" in [event["event_type"] for event in rejected["events"]]
    with SessionLocal() as db:
        runs = db.scalars(select(AgentRun).where(AgentRun.task_id == task["id"])).all()
        assert any(run.status == "queued" for run in runs)


def test_review_mode_human_redirects_completion_to_waiting_human(client, admin_headers, agent_factory):
    channel = _channel(client, admin_headers)
    agent = agent_factory()
    task = _task(
        client, admin_headers, channel["id"], "人工验收任务",
        assignee_agent_id=agent["id"], review_mode="human",
    )
    _data(client.patch(f"/api/tasks/{task['id']}", json={"status": "running"}, headers=admin_headers))
    detail = _data(client.patch(
        f"/api/tasks/{task['id']}", json={"status": "done", "result_summary": "自测通过"},
        headers=admin_headers,
    ))
    assert detail["status"] == "waiting_human"
    assert detail["current_step"] == "等待主人验收交付"
