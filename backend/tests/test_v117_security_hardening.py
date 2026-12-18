"""v1.1.7 security and reliability hardening regression tests."""

import asyncio
import uuid

from app.core.db import SessionLocal
from app.models import AgentRun
from app.routes import auth as auth_routes
from app.services import error_text, muse_direct_runner, ticket_service


def test_rotating_xff_cannot_bypass_username_rate_limit(client):
    user = f"victim-{uuid.uuid4().hex[:6]}"
    try:
        for idx in range(auth_routes.USER_MAX_FAILURES):
            res = client.post(
                "/api/auth/login",
                headers={"X-Forwarded-For": f"198.51.100.{idx + 1}"},
                json={"username": user, "password": "wrong-password-1"},
            )
            assert res.status_code == 401
        blocked = client.post(
            "/api/auth/login",
            headers={"X-Forwarded-For": "198.51.100.250"},
            json={"username": user, "password": "wrong-password-1"},
        )
        assert blocked.status_code == 429
    finally:
        auth_routes._user_failures.pop(user, None)
        for idx in range(auth_routes.USER_MAX_FAILURES + 1):
            auth_routes._login_failures.pop(f"198.51.100.{idx + 1}", None)
        auth_routes._login_failures.pop("198.51.100.250", None)


def test_fail_run_does_not_overwrite_cancelled_run(client, admin_headers, agent_factory):
    agent = agent_factory(transport="muse_direct", muse_cookie="hatch_sess=cas-test")
    ch = client.post("/api/channels", headers=admin_headers, json={"slug": f"cas-{uuid.uuid4().hex[:6]}", "name": "cas"}).json()["data"]
    client.post(f"/api/channels/{ch['id']}/members", headers=admin_headers, json={"agent_id": agent["id"]})
    client.post(f"/api/channels/{ch['id']}/messages", headers=admin_headers, json={"content": f"@{agent['handle']} hi"})
    with SessionLocal() as db:
        run = db.query(AgentRun).filter(AgentRun.agent_id == agent["id"]).order_by(AgentRun.id.desc()).first()
        run.status = "cancelled"
        db.commit()
        asyncio.run(muse_direct_runner._fail_run(db, run.id, agent["id"], "late upstream error"))
        db.refresh(run)
        assert run.status == "cancelled"


def test_safe_user_error_redacts_urls_hosts_and_secrets():
    raw = "ConnectError to socks5h://user:pass@10.0.0.5:7897 with hatch_sess=abc123\nTraceback line 2"
    clean = error_text.safe_user_error(raw)
    assert "10.0.0.5" not in clean
    assert "abc123" not in clean
    assert "socks5h://" not in clean
    assert "Traceback" not in clean


def test_scoped_ticket_ws_single_use_and_download_scope(client, admin_headers):
    ws_res = client.post("/api/auth/ticket", headers=admin_headers, json={"purpose": "ws"})
    assert ws_res.status_code == 200
    ws_ticket = ws_res.json()["data"]["ticket"]
    with client.websocket_connect(f"/api/ws?ticket={ws_ticket}") as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
    # Single-use: second verification must fail
    assert ticket_service.verify_ticket(ws_ticket, "ws", single_use=True) is None

    dl_res = client.post("/api/auth/ticket", headers=admin_headers, json={"purpose": "download"})
    assert dl_res.status_code == 200
    dl_ticket = dl_res.json()["data"]["ticket"]
    ch = client.post("/api/channels", headers=admin_headers, json={"slug": f"dl-{uuid.uuid4().hex[:6]}", "name": "dl"}).json()["data"]
    exp = client.get(f"/api/channels/{ch['id']}/export?format=markdown&ticket={dl_ticket}")
    assert exp.status_code == 200
    # Cross-purpose misuse rejected
    assert ticket_service.verify_ticket(dl_ticket, "ws", single_use=True) is None


def test_webhook_ssrf_guard_blocks_private_targets_but_allows_local_proxy(client, admin_headers):
    for bad in ("http://127.0.0.1:8080/hook", "http://169.254.169.254/latest/meta-data", "http://192.168.1.2/x", "http://localhost/hook"):
        res = client.put("/api/settings", headers=admin_headers, json={"webhook_url": bad})
        assert res.status_code == 400, f"expected 400 for {bad}, got {res.status_code}"
    ok_proxy = client.put("/api/settings", headers=admin_headers, json={"default_proxy": "http://127.0.0.1:7897"})
    assert ok_proxy.status_code == 200
    client.put("/api/settings", headers=admin_headers, json={"default_proxy": ""})


def test_video_audio_archive_media_and_html_download_disposition(client, admin_headers):
    mp4 = client.post(
        "/api/media/upload", headers=admin_headers,
        files={"file": ("clip.mp4", b"\x00\x00\x00\x18ftypmp42", "video/mp4")},
    )
    assert mp4.status_code == 200, mp4.text
    assert mp4.json()["data"]["kind"] == "video"
    z = client.post(
        "/api/media/upload", headers=admin_headers,
        files={"file": ("bundle.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")},
    )
    assert z.status_code == 200 and z.json()["data"]["kind"] == "file"
    html = client.post(
        "/api/media/upload", headers=admin_headers,
        files={"file": ("report.html", b"<h1>hi</h1>", "text/html")},
    )
    assert html.status_code == 200
    fid = html.json()["data"]["file_id"]
    dl = client.get(f"/api/media/{fid}", headers=admin_headers)
    assert dl.status_code == 200
    assert dl.headers.get("x-content-type-options") == "nosniff"
    assert "attachment" in (dl.headers.get("content-disposition") or "")


def test_save_vm_attachments_supports_video_and_vm_direct_fallback(monkeypatch):
    from types import SimpleNamespace
    from app.services import muse_direct_client

    agent = SimpleNamespace(id=7, handle="demo")
    monkeypatch.setattr(
        muse_direct_client, "download_vm_file",
        lambda _a, ref: b"raw-bytes" if ref.endswith(".mp4") else b"big-mkv-data",
    )
    items = muse_direct_runner._save_vm_attachments(agent, [
        {"path": "your_files/demo.mp4", "mime": "video/mp4"},
        {"path": "your_files/huge.mkv", "mime": "video/x-matroska"},
    ])
    assert len(items) == 2
    assert items[0]["kind"] == "video" and items[0]["url"].startswith("/api/media/")
    assert items[1]["source"] == "vm_direct"
    assert "/api/agents/7/vm-files/download?path=" in items[1]["url"]


def test_interrupt_agent_aborts_await_rich_without_retry(monkeypatch):
    import threading
    import time
    from contextlib import contextmanager
    from types import SimpleNamespace
    import pytest
    from app.services import muse_direct_client
    from app.services.muse_direct import chat as muse_direct_chat

    attempts = []

    class _FakeGw:
        def call_json(self, method, body=None, timeout=15):
            return {"chat_events": []}

        def _open(self, method, body=None):
            attempts.append(method)

    @contextmanager
    def _fake_session(*_a, **_k):
        yield _FakeGw()

    monkeypatch.setattr(muse_direct_chat, "_session", _fake_session)
    agent = SimpleNamespace(id=99, handle="stuck")
    timer = threading.Timer(0.08, muse_direct_client.interrupt_agent, args=(99,))
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(muse_direct_client.MuseCancelledError):
            muse_direct_client.send_message_rich(agent, "hello", timeout=30.0)
    finally:
        timer.cancel()
    assert time.monotonic() - started < 2.0
    assert len(attempts) == 1


def test_side_chat_async_followup_and_adjacent_screenshot_merge(client, admin_headers, agent_factory, monkeypatch):
    from app.models import Agent, AgentRun, ChannelMember, Message
    from app.models.base import utcnow
    from app.services import muse_direct_client

    agent = agent_factory(transport="muse_direct", muse_cookie="hatch_sess=side-followup")
    ch = client.post("/api/channels", headers=admin_headers, json={"slug": f"side-{uuid.uuid4().hex[:6]}", "name": "side"}).json()["data"]
    client.post(f"/api/channels/{ch['id']}/members", headers=admin_headers, json={"agent_id": agent["id"]})
    with SessionLocal() as db:
        ag = db.get(Agent, agent["id"])
        ag.last_seen_seq = 22421
        ag.proactive_target = "dm"
        cm = db.query(ChannelMember).filter_by(channel_id=ch["id"], agent_id=agent["id"]).first()
        cm.meta_session_id = "side-sess-huawei"
        # Async follow-up belongs to a just-finished run in this channel.
        trigger = Message(channel_id=ch["id"], sender_type="human",
                          sender_name="admin", msg_type="chat", content="截图",
                          mentions_json="[]", hop_count=0, meta_json="{}")
        db.add(trigger)
        db.flush()
        db.add(AgentRun(channel_id=ch["id"], agent_id=agent["id"],
                        trigger_message_id=trigger.id, trigger_type="mention",
                        status="done", finished_at=utcnow()))
        db.commit()

    def fake_list(_agent, session_id=None, limit=30):
        if session_id != "side-sess-huawei":
            return []
        return [
            {"seq": 22432, "event_name": "message.assistant", "payload": {"content": "截图来了", "metadata": {"message_kind": "message"}}},
            {"seq": 22433, "event_name": "delta.presentation", "payload": {"data": {"images": [{"path": "your_files/hw.png", "mime": "image/png", "label": "hw"}]}}},
        ]

    monkeypatch.setattr(muse_direct_client, "list_chat_events", fake_list)
    monkeypatch.setattr(muse_direct_client, "list_recent_scheduled_runs", lambda *_a, **_k: [])
    monkeypatch.setattr(muse_direct_client, "download_vm_file", lambda _a, _ref: b"\x89PNG\r\n\x1a\nfake")
    monkeypatch.setattr(muse_direct_client, "rich_message", lambda ev: (
        {"text": "截图来了", "choices": [], "files": [], "card": None, "push": False, "final": True, "seq": 22432}
        if ev["seq"] == 22432 else
        {"text": "", "choices": [], "files": [{"path": "your_files/hw.png", "mime": "image/png"}], "card": None, "push": False, "final": True, "seq": 22433}
    ))
    muse_direct_runner._session_seen_seq.pop((agent["id"], "side-sess-huawei"), None)
    assert asyncio.run(muse_direct_runner.sync_proactive_pushes_once()) == 1
    assert asyncio.run(muse_direct_runner.sync_proactive_pushes_once()) == 0
    with SessionLocal() as db:
        msgs = db.query(Message).filter_by(channel_id=ch["id"], sender_id=agent["id"]).all()
        assert len(msgs) == 1
        assert "截图来了" in msgs[0].content
        assert len((msgs[0].meta or {}).get("attachments") or []) == 1
