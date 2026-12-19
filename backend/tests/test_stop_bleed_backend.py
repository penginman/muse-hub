"""Stop-bleed batch: placeholder secrets, passwordless scope, delete-agent
FK, extension MIME + SVG attachment, ticket API honesty/idempotency,
scheduler atomic claim + zoneinfo, bounded avatar read."""

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.config import Settings, settings
from app.core.db import SessionLocal
from app.models import AgentApiToken, Message, ScheduledJob, Task
from app.routes.auth import _passwordless_client_is_loopback
from app.services import media_service, scheduler_service
from tests.test_agent_api import _auth, _rotate
from tests.test_agent_avatar import PNG
from tests.test_task_ticket import _setup

STRONG_JWT = "9f2c7a1e5b8d4306a1c2e3f405162738495a6b7c8d9e0f1a2b3c4d5e6f708192"
STRONG_PASSWORD = "Str0ng!Passw0rd-xyz-123456"


def test_production_refuses_placeholder_secrets():
    with pytest.raises(ValidationError):
        Settings(environment="production",
                 jwt_secret="replace-with-a-long-random-secret-value",
                 admin_password=STRONG_PASSWORD)
    with pytest.raises(ValidationError):
        Settings(environment="production", jwt_secret=STRONG_JWT,
                 admin_password="please-change-this-admin-password")
    with pytest.raises(ValidationError):
        Settings(environment="production", jwt_secret=STRONG_JWT,
                 admin_password="password123")
    with pytest.raises(ValidationError):
        Settings(environment="production", jwt_secret=STRONG_JWT,
                 admin_password=STRONG_JWT)
    ok = Settings(environment="production", jwt_secret=STRONG_JWT,
                  admin_password=STRONG_PASSWORD)
    assert ok.environment == "production"
    # Development/test keep working with local placeholder values.
    Settings(environment="development",
             jwt_secret="replace-with-a-long-random-secret-value",
             admin_password="please-change-this-admin-password")


def test_dockerfile_runtime_defaults_to_production():
    # The image itself (not only compose) must default to production, so
    # running it directly still gets the placeholder-secret startup guard.
    # The runtime env lives in the base image; the app image inherits it by
    # building FROM the base (see test_docker_base_image.py).
    deploy = Path(__file__).resolve().parents[2] / "deploy"
    base = (deploy / "Dockerfile.base").read_text(encoding="utf-8")
    runtime_stage = base.split("FROM debian:12-slim", 1)[1]
    assert "ENVIRONMENT=production" in runtime_stage
    dockerfile = (deploy / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM ${BASE_IMAGE}" in dockerfile


def _fake_request(peer, forwarded=None):
    headers = {"x-forwarded-for": forwarded} if forwarded else {}
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)


def test_passwordless_loopback_scope():
    assert _passwordless_client_is_loopback(_fake_request("127.0.0.1"))
    assert _passwordless_client_is_loopback(_fake_request("::1"))
    assert not _passwordless_client_is_loopback(_fake_request("203.0.113.9"))
    # Public client behind the local reverse proxy is still public.
    assert not _passwordless_client_is_loopback(
        _fake_request("127.0.0.1", "203.0.113.9"))
    # Spoofed loopback XFF from a LAN peer does not fake locality.
    assert not _passwordless_client_is_loopback(
        _fake_request("192.168.1.5", "127.0.0.1"))
    # Local browser through the local proxy stays loopback.
    assert _passwordless_client_is_loopback(
        _fake_request("127.0.0.1", "127.0.0.1"))


def test_passwordless_login_refuses_forwarded_public_client(client, monkeypatch):
    monkeypatch.setattr(settings, "enable_passwordless_login", True)
    headers = {"X-Forwarded-For": "203.0.113.9"}
    response = client.post("/api/auth/passwordless-login", headers=headers)
    assert response.status_code == 403, response.text
    options = client.get("/api/auth/login-options", headers=headers)
    assert options.json()["data"]["passwordless"] is False


def test_delete_agent_with_api_token(client, admin_headers, agent_factory):
    agent = agent_factory()
    _rotate(client, admin_headers, agent["id"])
    with SessionLocal() as db:
        assert db.scalar(select(AgentApiToken).where(
            AgentApiToken.agent_id == agent["id"])) is not None
    response = client.delete(f"/api/agents/{agent['id']}", headers=admin_headers)
    assert response.status_code == 200, response.text
    assert client.get(f"/api/agents/{agent['id']}",
                      headers=admin_headers).status_code == 404
    with SessionLocal() as db:
        assert db.scalar(select(AgentApiToken).where(
            AgentApiToken.agent_id == agent["id"])) is None


def _upload(client, headers, name, data, mime):
    response = client.post("/api/media/upload", headers=headers,
                           files={"file": (name, data, mime)})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_mime_comes_from_extension_not_client(client, admin_headers):
    uploaded = _upload(client, admin_headers, "photo.png", PNG, "text/html")
    assert uploaded["mime"] == "image/png"
    download = client.get(uploaded["url"], headers=admin_headers)
    assert download.headers["content-type"].startswith("image/png")
    assert "attachment" not in download.headers.get("content-disposition", "")


def test_svg_is_stored_but_always_attachment(client, admin_headers):
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    uploaded = _upload(client, admin_headers, "icon.svg", svg, "image/png")
    assert uploaded["mime"] == "image/svg+xml"
    assert uploaded["kind"] == "file"
    download = client.get(uploaded["url"], headers=admin_headers)
    assert download.headers["content-type"].startswith("image/svg+xml")
    assert "attachment" in download.headers["content-disposition"]


def _create_ticket(client, token, channel_id, handle, key=None):
    headers = _auth(token)
    if key:
        headers["Idempotency-Key"] = key
    return client.post("/api/agent-api/tickets", headers=headers, json={
        "channel_id": channel_id, "title": "止血单", "detail": "详情",
        "assignee_handle": handle})


def test_complete_twice_is_conflict_not_false_success(
        client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    boss_token = _rotate(client, admin_headers, boss["id"])["token"]
    worker_token = _rotate(client, admin_headers, worker["id"])["token"]
    created = _create_ticket(client, boss_token, channel["id"], worker["handle"])
    assert created.status_code == 201, created.text
    ticket_id = created.json()["data"]["id"]
    done = client.post(f"/api/agent-api/tickets/{ticket_id}/complete",
                       headers=_auth(worker_token), json={"result": "好了"})
    assert done.status_code == 200, done.text
    again = client.post(f"/api/agent-api/tickets/{ticket_id}/complete",
                        headers=_auth(worker_token), json={"result": "再来"})
    assert again.status_code == 409, again.text
    reviewed = client.post(f"/api/agent-api/tickets/{ticket_id}/review",
                           headers=_auth(boss_token),
                           json={"approved": True, "note": "过"})
    assert reviewed.json()["data"]["status"] == "done"
    late = client.post(f"/api/agent-api/tickets/{ticket_id}/complete",
                       headers=_auth(worker_token), json={"result": "迟到"})
    assert late.status_code == 409, late.text


def test_create_ticket_idempotency_key(client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    boss_token = _rotate(client, admin_headers, boss["id"])["token"]
    key = f"stop-bleed-{uuid.uuid4().hex}"
    first = _create_ticket(client, boss_token, channel["id"], worker["handle"], key)
    second = _create_ticket(client, boss_token, channel["id"], worker["handle"], key)
    assert first.status_code == second.status_code == 201
    assert first.json()["data"]["created"] is True
    assert second.json()["data"]["created"] is False
    assert first.json()["data"]["id"] == second.json()["data"]["id"]
    with SessionLocal() as db:
        rows = list(db.scalars(select(Task).where(
            Task.channel_id == channel["id"],
            Task.idempotency_key == key)).all())
        assert len(rows) == 1
    other = _create_ticket(client, boss_token, channel["id"], worker["handle"],
                           f"stop-bleed-{uuid.uuid4().hex}")
    assert other.json()["data"]["id"] != first.json()["data"]["id"]


def test_scheduler_zoneinfo_dst_and_validation(client, admin_headers):
    tz = scheduler_service._tzinfo("America/New_York")
    winter = datetime(2026, 1, 15, 12, tzinfo=tz).utcoffset()
    summer = datetime(2026, 7, 15, 12, tzinfo=tz).utcoffset()
    assert winter == timedelta(hours=-5)
    assert summer == timedelta(hours=-4)
    job = ScheduledJob(daily_time="09:00", timezone="America/New_York")
    summer_next = scheduler_service._next_daily(
        job, datetime(2026, 7, 1, 12, tzinfo=timezone.utc))
    winter_next = scheduler_service._next_daily(
        job, datetime(2026, 1, 1, 12, tzinfo=timezone.utc))
    assert summer_next.hour == 13  # 09:00 EDT
    assert winter_next.hour == 14  # 09:00 EST
    slug = f"tz-{uuid.uuid4().hex[:8]}"
    channel = client.post("/api/channels", headers=admin_headers,
                          json={"slug": slug, "name": slug}).json()["data"]
    bad = client.post("/api/scheduled-jobs", headers=admin_headers, json={
        "channel_id": channel["id"], "title": "坏时区", "prompt": "x",
        "schedule_type": "daily", "daily_time": "09:00",
        "timezone": "Not/AZone"})
    assert bad.status_code == 400, bad.text


def test_scheduler_atomic_claim_prevents_double_fire(client, admin_headers):
    slug = f"claim-{uuid.uuid4().hex[:8]}"
    channel = client.post("/api/channels", headers=admin_headers,
                          json={"slug": slug, "name": slug}).json()["data"]
    created = client.post("/api/scheduled-jobs", headers=admin_headers, json={
        "channel_id": channel["id"], "title": "认领提醒", "prompt": "喝水",
        "delay_seconds": 0})
    assert created.status_code == 201, created.text
    job_id = created.json()["data"]["id"]
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        assert scheduler_service._claim_job(db, job_id, now, due_only=True)
    with SessionLocal() as db:
        assert not scheduler_service._claim_job(db, job_id, now, due_only=True)
    # Claimed by someone else: the due loop must not fire it again.
    assert scheduler_service.execute_job_by_id(job_id) is None
    with SessionLocal() as db:
        job = db.get(ScheduledJob, job_id)
        job.claimed_until = now - timedelta(seconds=1)  # lease expired
        db.commit()
    payload = scheduler_service.execute_job_by_id(job_id)
    assert payload is not None
    assert scheduler_service.execute_job_by_id(job_id) is None
    with SessionLocal() as db:
        job = db.get(ScheduledJob, job_id)
        assert job.enabled is False and job.claimed_until is None
        messages = list(db.scalars(select(Message).where(
            Message.channel_id == channel["id"],
            Message.content.contains("认领提醒"))).all())
        assert len(messages) == 1


def test_avatar_upload_bounded_and_rejects_svg(
        client, admin_headers, agent_factory):
    _boss, worker, _channel = _setup(client, admin_headers, agent_factory)
    token = _rotate(client, admin_headers, worker["id"])["token"]
    huge = client.post("/api/agent-api/avatar", headers=_auth(token), files={
        "file": ("big.png", b"x" * (media_service.MAX_UPLOAD_BYTES + 1),
                 "image/png")})
    assert huge.status_code == 413, huge.text
    svg = client.post("/api/agent-api/avatar", headers=_auth(token), files={
        "file": ("me.svg", b"<svg/>", "image/svg+xml")})
    assert svg.status_code == 409, svg.text


def test_download_ticket_ttl_and_vm_export_auth(client, admin_headers, monkeypatch):
    issued = client.post("/api/auth/ticket", headers=admin_headers,
                         json={"purpose": "download"})
    assert issued.status_code == 200, issued.text
    data = issued.json()["data"]
    assert data["expires_in_seconds"] == 300
    from app.routes import workspace_ext
    from app.services import workspace_ext_service

    async def fake_export(db, agent_id, path):
        return b"zip-bytes", "folder.zip"

    monkeypatch.setattr(workspace_ext_service, "export_vm_path", fake_export)
    ok = client.get("/api/agents/1/vm-files/export",
                    params={"path": "folder", "ticket": data["ticket"]})
    assert ok.status_code == 200 and ok.content == b"zip-bytes"
    bad = client.get("/api/agents/1/vm-files/export",
                     params={"path": "folder", "ticket": "nope"})
    assert bad.status_code == 401
    anon = client.get("/api/agents/1/vm-files/export", params={"path": "f"})
    assert anon.status_code == 401
