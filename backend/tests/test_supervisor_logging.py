"""One supervisor determination, reviewer wiring, structured logging."""

import json
import logging
import uuid

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, _migrate_one_supervisor_per_channel
from app.core.logging_config import (
    JsonFormatter, audit, configure_logging, request_id_var,
)
from app.models import Agent, Channel, ChannelMember, Task
from app.models.agent_api import default_permissions
from app.services import (
    agent_api_service, shared_workspace_service, supervisor_service,
    task_ticket_service as tickets,
)
from tests.test_task_ticket import _post_as, _setup


def _channel_with(client, headers, members):
    slug = f"sup-{uuid.uuid4().hex[:8]}"
    channel = client.post(
        "/api/channels", json={"slug": slug, "name": "主管判定群"},
        headers=headers).json()["data"]
    for agent, role in members:
        response = client.post(
            f"/api/channels/{channel['id']}/members",
            json={"agent_id": agent["id"], "auto_reply": True,
                  "channel_role": role},
            headers=headers)
        assert response.status_code == 201, response.text
    return channel


def _member_role(channel_id, agent_id):
    with SessionLocal() as db:
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel_id,
            ChannelMember.agent_id == agent_id))
        channel = db.get(Channel, channel_id)
        return member.channel_role, channel.default_agent_id


def test_designations_stay_in_sync(client, admin_headers, agent_factory):
    first = agent_factory()
    second = agent_factory()
    channel = _channel_with(
        client, admin_headers, [(first, "supervisor"), (second, "member")])
    # Adding as supervisor also sets the default.
    assert _member_role(channel["id"], first["id"]) == ("supervisor", first["id"])
    # Promoting the second demotes the first and moves the default.
    response = client.patch(
        f"/api/channels/{channel['id']}/members/{second['id']}",
        json={"channel_role": "supervisor"}, headers=admin_headers)
    assert response.status_code == 200, response.text
    assert _member_role(channel["id"], first["id"]) == ("member", second["id"])
    assert _member_role(channel["id"], second["id"]) == ("supervisor", second["id"])
    # Setting the default back syncs the role the other way.
    response = client.patch(
        f"/api/channels/{channel['id']}",
        json={"default_agent_id": first["id"]}, headers=admin_headers)
    assert response.status_code == 200, response.text
    assert _member_role(channel["id"], first["id"]) == ("supervisor", first["id"])
    assert _member_role(channel["id"], second["id"])[0] == "member"
    # Demoting the supervisor clears the default too.
    client.patch(
        f"/api/channels/{channel['id']}/members/{first['id']}",
        json={"channel_role": "member"}, headers=admin_headers)
    assert _member_role(channel["id"], first["id"]) == ("member", None)
    with SessionLocal() as db:
        assert supervisor_service.channel_supervisor(
            db, db.get(Channel, channel["id"])) is None


def test_one_supervisor_enforced_in_db(client, admin_headers, agent_factory):
    first = agent_factory()
    second = agent_factory()
    channel = _channel_with(
        client, admin_headers, [(first, "supervisor"), (second, "member")])
    with SessionLocal() as db:
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel["id"],
            ChannelMember.agent_id == second["id"]))
        member.channel_role = "supervisor"
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_legacy_divergence_and_coordinator(client, admin_headers, agent_factory):
    boss = agent_factory(role="coordinator")
    worker = agent_factory()
    channel = _channel_with(
        client, admin_headers, [(boss, "member"), (worker, "member")])
    with SessionLocal() as db:
        row = db.get(Channel, channel["id"])
        # Coordinator persona alone confers no supervisor rights...
        assert supervisor_service.channel_supervisor(db, row) is None
        assert not agent_api_service.is_supervisor_anywhere(
            db, db.get(Agent, boss["id"]))
        # ...but remains the interrupt-merge fallback target.
        fallback = supervisor_service.channel_supervisor(
            db, row, coordinator_fallback=True)
        assert fallback.id == boss["id"]
        # Legacy divergence: default and role point at different people.
        # Every consumer now agrees on the default agent.
        row.default_agent_id = worker["id"]
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel["id"],
            ChannelMember.agent_id == boss["id"]))
        member.channel_role = "supervisor"
        db.commit()
        assert supervisor_service.channel_supervisor(db, row).id == worker["id"]
        assert shared_workspace_service.supervisor_agent(db, row).id == worker["id"]
        assert tickets._is_ticket_supervisor(db, row, db.get(Agent, worker["id"]))
        assert not tickets._is_ticket_supervisor(db, row, db.get(Agent, boss["id"]))


def test_migration_demotes_duplicate_supervisors(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/legacy.db")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE channel_members (id INTEGER PRIMARY KEY, "
            "channel_id INTEGER, agent_id INTEGER, channel_role VARCHAR(16))"))
        conn.execute(text(
            "CREATE TABLE channels (id INTEGER PRIMARY KEY, "
            "default_agent_id INTEGER)"))
        # Channel 7: default agent 12, supervisor role held by 10 (and a
        # duplicate 11) -- role aligns to the default. Channel 8 agrees.
        conn.execute(text(
            "INSERT INTO channels VALUES (7, 12), (8, 11)"))
        conn.execute(text(
            "INSERT INTO channel_members VALUES "
            "(1, 7, 10, 'supervisor'), (2, 7, 11, 'supervisor'), "
            "(3, 7, 12, 'member'), (4, 8, 11, 'supervisor')"))
        _migrate_one_supervisor_per_channel(conn)
        roles = conn.execute(text(
            "SELECT id, channel_role FROM channel_members ORDER BY id")
        ).fetchall()
        assert roles == [(1, "member"), (2, "member"),
                         (3, "supervisor"), (4, "supervisor")]
        with pytest.raises(IntegrityError):
            conn.execute(text(
                "INSERT INTO channel_members VALUES (5, 7, 13, 'supervisor')"))


def _rotate(client, headers, agent_id):
    client.post(f"/api/agents/{agent_id}/api-access/rotate", headers=headers)
    with SessionLocal() as db:
        token, _row = agent_api_service.rotate_token(
            db, db.get(Agent, agent_id))
    return {"Authorization": f"Bearer {token}"}


def test_reviewer_can_review_not_create_or_self_review(
        client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    reviewer = agent_factory()
    response = client.post(
        f"/api/channels/{channel['id']}/members",
        json={"agent_id": reviewer["id"], "auto_reply": True,
              "channel_role": "reviewer"},
        headers=admin_headers)
    assert response.status_code == 201, response.text
    # Reviewer defaults: review + complete, no create / rules.
    assert default_permissions(reviewer=True) == {
        "tickets.create": False, "tickets.read": True,
        "tickets.complete": True, "tickets.review": True,
        "avatar.upload": True, "rules.write": False,
        "bridge.connect": True, "tasks.claim": True,
        "tasks.progress": True, "messages.post": True}
    panel = client.get(
        f"/api/agents/{reviewer['id']}/api-access",
        headers=admin_headers).json()["data"]
    assert panel["permissions"]["tickets.review"] is True
    assert panel["permissions"]["tickets.create"] is False

    boss_auth = _rotate(client, admin_headers, boss["id"])
    worker_auth = _rotate(client, admin_headers, worker["id"])
    reviewer_auth = _rotate(client, admin_headers, reviewer["id"])
    # Reviewer cannot create.
    denied = client.post(
        "/api/agent-api/tickets", headers=reviewer_auth,
        json={"channel_id": channel["id"], "title": "越权建单",
              "detail": "x", "assignee_handle": worker["handle"]})
    assert denied.status_code == 403, denied.text
    # Supervisor creates for worker; worker completes; reviewer approves.
    created = client.post(
        "/api/agent-api/tickets", headers=boss_auth,
        json={"channel_id": channel["id"], "title": "待审查单",
              "detail": "做事", "assignee_handle": worker["handle"]})
    ticket_id = created.json()["data"]["id"]
    client.post(f"/api/agent-api/tickets/{ticket_id}/complete",
                headers=worker_auth, json={"result": "做完了"})
    reviewed = client.post(
        f"/api/agent-api/tickets/{ticket_id}/review", headers=reviewer_auth,
        json={"approved": True, "note": "审查通过"})
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["data"]["status"] == "done"
    # Reviewer cannot review their own ticket.
    own = client.post(
        "/api/agent-api/tickets", headers=boss_auth,
        json={"channel_id": channel["id"], "title": "审查者自己的单",
              "detail": "做事", "assignee_handle": reviewer["handle"]})
    own_id = own.json()["data"]["id"]
    client.post(f"/api/agent-api/tickets/{own_id}/complete",
                headers=reviewer_auth, json={"result": "自审试探"})
    self_review = client.post(
        f"/api/agent-api/tickets/{own_id}/review", headers=reviewer_auth,
        json={"approved": True, "note": "自己过"})
    assert self_review.status_code == 403, self_review.text
    with SessionLocal() as db:
        assert db.get(Task, own_id).status == "waiting_human"


def test_reviewer_marker_review_and_no_force_close(
        client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    reviewer = agent_factory()
    client.post(
        f"/api/channels/{channel['id']}/members",
        json={"agent_id": reviewer["id"], "auto_reply": True,
              "channel_role": "reviewer"},
        headers=admin_headers)
    with SessionLocal() as db:
        db.get(Agent, reviewer["id"]).status = "idle"
        db.commit()
    boss_auth = _rotate(client, admin_headers, boss["id"])
    created = client.post(
        "/api/agent-api/tickets", headers=boss_auth,
        json={"channel_id": channel["id"], "title": "标记审查单",
              "detail": "做事", "assignee_handle": worker["handle"]})
    ticket_id = created.json()["data"]["id"]
    # Force-closing an open ticket is supervisor-only, with feedback.
    _post_as(reviewer["id"], channel["id"], f"任务审查 #{ticket_id} 通过\n关掉")
    with SessionLocal() as db:
        assert db.get(Task, ticket_id).status == "pending"
    # After completion the reviewer's marker review works.
    _post_as(worker["id"], channel["id"], f"任务完成 #{ticket_id}\n做完了")
    _post_as(reviewer["id"], channel["id"], f"任务审查 #{ticket_id} 通过\n好")
    with SessionLocal() as db:
        assert db.get(Task, ticket_id).status == "done"


def test_json_formatter_fields_and_request_id():
    token = request_id_var.set("req-test-1")
    try:
        record = logging.LogRecord(
            "muse.audit", logging.INFO, __file__, 1, "audit %s",
            ("ticket.created",), None)
        record.event = "audit"
        record.action = "ticket.created"
        record.ticket_id = 42
        payload = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)
    assert payload["level"] == "INFO"
    assert payload["logger"] == "muse.audit"
    assert payload["message"] == "audit ticket.created"
    assert payload["request_id"] == "req-test-1"
    assert payload["action"] == "ticket.created"
    assert payload["ticket_id"] == 42
    assert payload["ts"].endswith("+00:00")


def test_configure_logging_installs_json_and_silences_uvicorn_access():
    configure_logging("INFO", "json")
    root_handlers = logging.getLogger().handlers
    assert root_handlers and isinstance(
        root_handlers[0].formatter, JsonFormatter)
    assert logging.getLogger("uvicorn.access").handlers == []
    configure_logging("INFO", "text")
    assert not isinstance(
        logging.getLogger().handlers[0].formatter, JsonFormatter)
    configure_logging("INFO", "json")  # restore for later tests


def test_request_id_header_and_access_log(client, caplog):
    with caplog.at_level(logging.INFO, logger="muse.access"):
        response = client.get(
            "/api/auth/me", headers={"X-Request-ID": "proxy-abc-123"})
    assert response.headers["x-request-id"] == "proxy-abc-123"
    records = [r for r in caplog.records if r.name == "muse.access"]
    assert records and records[-1].path == "/api/auth/me"
    assert records[-1].status_code == response.status_code
    # Minted when absent or unsafe.
    minted = client.get("/api/auth/me")
    assert len(minted.headers["x-request-id"]) == 32
    unsafe = client.get(
        "/api/auth/me", headers={"X-Request-ID": "bad id with spaces!"})
    assert unsafe.headers["x-request-id"] != "bad id with spaces!"
    # Polling success stays out of the access log.
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="muse.access"):
        assert client.get("/api/health").status_code == 200
    assert not [r for r in caplog.records if r.name == "muse.access"]


def test_audit_events_for_login_and_ticket(client, admin_headers,
                                           agent_factory, caplog):
    with caplog.at_level(logging.INFO, logger="muse.audit"):
        failed = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "wrong-password"})
        assert failed.status_code == 401
        audit("ticket.created", actor="agent:boss", channel_id=1, ticket_id=9)
    actions = [getattr(r, "action", "") for r in caplog.records
               if r.name == "muse.audit"]
    assert "auth.login_failed" in actions
    assert "ticket.created" in actions
    assert all("wrong-password" not in r.getMessage()
               for r in caplog.records)
