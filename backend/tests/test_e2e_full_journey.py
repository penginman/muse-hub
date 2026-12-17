"""Full-journey backend E2E tests for the Muse Hub MVP (docs/08 part 2)."""

import asyncio
import base64
import contextlib
import io
import json
import os
import sqlite3
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from starlette.websockets import WebSocketDisconnect

from app.core.db import SessionLocal, init_db
from app.models import Agent, AgentRun, AgentRunStep, AppSetting, Channel, InteractionRequest, Message, Task, User
from app.models.base import utcnow
from app.routes import auth as auth_routes, settings as settings_routes
from app.services import (
    live_status_service, media_service, message_service, muse_direct_client, muse_direct_runner,
    notification_service, router_service, secret_service, task_service,
    vm_screen_service, workspace_service,
)
from tests.e2e_support import (
    add_run, channel, data, direct_agent, member, post, scan_db_for, stored_agent,
)


class _MemoryGateway:
    """Record gateway calls and answer from a fixed response table."""

    def __init__(self, responses=None, request_value="persona-content"):
        self.calls = []
        self.slots = []
        self.responses = responses or {}
        self.request_value = request_value

    def call_json(self, method, path_params=None, body=None, timeout=None):
        self.calls.append((method, path_params or {}, body or {}))
        return self.responses.get(method, {"ok": True})

    def request(self, method, path_params=None, timeout=None):
        self.calls.append((method, path_params or {}, {}))
        return self.request_value


def _patch_session(monkeypatch, gateway):
    """Replace the Zen gateway session with an in-memory fake."""
    @contextlib.contextmanager
    def fake(_agent, **kwargs):
        gateway.slots.append(kwargs.get("slot"))
        yield gateway
    from app.services.muse_direct import approvals, chat, files, health, native_tasks

    for module in (muse_direct_client, approvals, chat, files, health, native_tasks, vm_screen_service):
        if hasattr(module, "_session"):
            monkeypatch.setattr(module, "_session", fake)


@pytest.fixture(autouse=True)
def _drain_active_runs():
    """Keep shared-test-database runs from leaking into older runner tests."""
    yield
    with SessionLocal() as db:
        db.query(AgentRun).filter(AgentRun.status.in_(("queued", "running", "waiting_approval"))).update(
            {"status": "cancelled"}, synchronize_session=False)
        db.commit()


def _poll(client, token):
    return client.get("/api/agent-bridge/poll", params={"timeout": 0},
                      headers={"Authorization": f"Bearer {token}"})


def _deliveries(monkeypatch):
    items = []
    monkeypatch.setattr(secret_service, "schedule_delivery", lambda item: items.append(item))
    return items


def _dispatch(client, headers, channel_id, target_id, secret, account="demo_user@example.com"):
    return client.post(
        f"/api/channels/{channel_id}/secret-dispatch",
        json={"target_agent_id": target_id, "label": "账号密码",
              "account": account, "secret": secret, "note": "仅本次"},
        headers=headers,
    )


def _approval_row(external_id, title="读取本地文件"):
    return {"id": external_id, "session_id": "session-1", "title": title,
            "action": "files.read", "summary": "Muse 想读取工作区文件",
            "details": {"path": "/workspace/report.md"},
            "expires_at_ms": int(time.time() * 1000) + 60000, "revision": 1,
            "options": [{"kind": "allow_once", "label": "允许一次", "scope": None},
                        {"kind": "deny", "label": "拒绝", "scope": None}]}


def test_scenario_01_secret_dispatch_burn_after_reading(client, admin_headers, agent_factory, monkeypatch, caplog):
    """Scenario 1: masked receipt, direct one-shot delivery and external burn-after-read."""
    direct = direct_agent(client, admin_headers, agent_factory, handle=f"e2e-secret-{uuid.uuid4().hex[:6]}")
    external = agent_factory(transport="external_poll", handle=f"e2e-poll-{uuid.uuid4().hex[:6]}")
    ch = channel(client, admin_headers, "secret")
    member(client, admin_headers, ch["id"], direct["id"])
    member(client, admin_headers, ch["id"], external["id"])
    deliveries = _deliveries(monkeypatch)
    prompts = []

    def fake_send(_agent, prompt, session_id=None):
        prompts.append(prompt)
        return {"text": "已收到，安全使用完毕。"}

    monkeypatch.setattr(muse_direct_client, "send_message_rich", fake_send)
    sentinel = "E2E_Sentinel_Pwd_9988"
    receipt = data(_dispatch(client, admin_headers, ch["id"], direct["id"], sentinel))
    assert receipt["msg_type"] == "secret_receipt"
    assert receipt["meta"]["secret_receipt"]["masked_account"] == "dem***@example.com"
    assert sentinel not in json.dumps(receipt, ensure_ascii=False)
    assert deliveries and sentinel in deliveries[0]["prompt"]
    asyncio.run(secret_service._deliver_direct(deliveries[0]))
    assert prompts and "不要复述" in prompts[0]
    timeline = data(client.get(f"/api/channels/{ch['id']}/messages", headers=admin_headers))["items"]
    assert any(item["content"] == "已收到，安全使用完毕。" for item in timeline)
    assert all(sentinel not in item["content"] for item in timeline)

    client.post("/api/agent-bridge/handshake", json={"client_name": "e2e"},
                headers={"Authorization": f"Bearer {external['agent_token']}"})
    queued = _dispatch(client, admin_headers, ch["id"], external["id"], sentinel, "demo_user@example.com")
    assert queued.status_code == 201 and sentinel not in queued.text
    first = data(_poll(client, external["agent_token"]))["secrets"]
    assert first[0]["secret"] == sentinel and first[0]["account"] == "dem***@example.com"
    assert data(_poll(client, external["agent_token"]))["secrets"] == []
    for table in ("messages", "agent_runs", "agent_run_steps"):
        assert table not in scan_db_for(sentinel)
    assert sentinel not in caplog.text


def test_scenario_02_routing_hop_mute_and_auto_reply(client, admin_headers, agent_factory):
    """Scenario 2: mention/single/discuss routing, auto_reply, hop guard and mute."""
    agents = [direct_agent(client, admin_headers, agent_factory, handle=f"e2e-route-{i}-{uuid.uuid4().hex[:5]}")
              for i in range(3)]
    ch = channel(client, admin_headers, "routing")
    for item in agents:
        member(client, admin_headers, ch["id"], item["id"])
    mentioned = post(client, admin_headers, ch["id"], f"@{agents[0]['handle']} 请回答")
    assert mentioned["routing_strategy"] == "mention" and mentioned["triggered_agent_ids"] == [agents[0]["id"]]
    plain = post(client, admin_headers, ch["id"], "请大家补充")
    assert len(plain["triggered_agent_ids"]) == 1
    discussed = post(client, admin_headers, ch["id"], "/discuss 讨论", dispatch_mode="discuss")
    assert discussed["routing_strategy"] == "discuss" and len(discussed["triggered_agent_ids"]) == 2
    quiet = channel(client, admin_headers, "quiet")
    member(client, admin_headers, quiet["id"], agents[1]["id"])
    patched = client.patch(f"/api/channels/{quiet['id']}/members/{agents[1]['id']}",
                           json={"auto_reply": False}, headers=admin_headers)
    assert patched.status_code == 200 and data(patched)["auto_reply"] is False
    assert post(client, admin_headers, quiet["id"], "无 at")["triggered_agent_ids"] == []
    explicit = post(client, admin_headers, quiet["id"], f"@{agents[1]['handle']} 仍然响应")
    assert explicit["triggered_agent_ids"] == [agents[1]["id"]]

    limited = channel(client, admin_headers, "hops", max_hops=1)
    member(client, admin_headers, limited["id"], agents[0]["id"])
    post(client, admin_headers, limited["id"], f"@{agents[0]['handle']} 第一跳")
    with SessionLocal() as db:
        agent = db.get(Agent, agents[0]["id"])
        message, result = router_service.post_agent_message(
            db, db.get(Channel, limited["id"]), agent, "第二跳", hop_count=1)
        assert result["hop_limit_reached"] is True and result["triggered_agent_ids"] == []
        assert "max_hops=1" in db.get(Message, result["system_message_id"]).content

    muted = channel(client, admin_headers, "muted")
    member(client, admin_headers, muted["id"], agents[2]["id"])
    post(client, admin_headers, muted["id"], "先排队")
    mute_data = data(client.post(f"/api/channels/{muted['id']}/mute", json={"muted": True}, headers=admin_headers))
    assert mute_data["is_muted"] is True and mute_data["cancelled_runs"] >= 1
    with SessionLocal() as db:
        statuses = [run.status for run in db.query(AgentRun).filter(AgentRun.channel_id == muted["id"])]
        assert statuses and all(status == "cancelled" for status in statuses)



def test_scenario_03_live_progress_stall_and_stop(client, admin_headers, agent_factory, monkeypatch):
    """Scenario 3: progress steps, stalled detection, live status and manual stop."""
    agent = direct_agent(client, admin_headers, agent_factory, handle=f"e2e-live-{uuid.uuid4().hex[:6]}")
    ch = channel(client, admin_headers, "live")
    member(client, admin_headers, ch["id"], agent["id"])
    run_id, _message_id = add_run(ch["id"], agent["id"], status="running")
    stale_id, _ = add_run(ch["id"], agent["id"], status="running", age_seconds=200)
    events = []

    async def fake_broadcast(channel_id, event_name, payload):
        events.append((channel_id, event_name, payload))

    monkeypatch.setattr(muse_direct_runner.manager, "broadcast", fake_broadcast)
    loop = asyncio.new_event_loop()
    try:
        callback = muse_direct_runner._progress_callback(loop, ch["id"], stored_agent(agent["id"]), run_id)
        callback("正在打开网页: example.com")
        callback("正在浏览器操作: 点击登录")
        callback("已等待 40s 无新进度（可能卡在网页验证或待审批）")
        loop.run_until_complete(asyncio.sleep(0.05))
    finally:
        loop.close()
    statuses = [payload for _cid, name, payload in events if name == "agent.status"]
    assert statuses and statuses[-1]["stalled"] is True
    assert {"elapsed_seconds", "stalled", "current_step"} <= set(statuses[-1])
    with SessionLocal() as db:
        steps = db.query(AgentRunStep).filter(AgentRunStep.run_id == run_id).order_by(AgentRunStep.step_no).all()
        assert [step.kind for step in steps] == ["progress", "progress", "progress"]  # heartbeat recorded too
        assert steps[0].detail_json.find("正在") >= 0
    live = data(client.get(f"/api/channels/{ch['id']}/live-status", headers=admin_headers))
    items = {item["run_id"]: item for item in live["items"]}
    assert "无新进度" in items[run_id]["current_step"]
    assert items[run_id]["stalled"] is True and len(items[run_id]["recent_steps"]) == 3
    assert items[stale_id]["stalled"] is True and items[stale_id]["elapsed_seconds"] >= 200

    gateway = _MemoryGateway()
    _patch_session(monkeypatch, gateway)
    queued_id, _ = add_run(ch["id"], agent["id"], status="queued")
    stopped = data(client.post(f"/api/channels/{ch['id']}/stop-generating", headers=admin_headers))
    assert set(stopped["cancelled_run_ids"]) == {run_id, stale_id, queued_id}
    assert "chat.cancel" in [call[0] for call in gateway.calls] and "approval" in gateway.slots
    assert stored_agent(agent["id"]).status == "idle"




def test_progress_text_and_silent_heartbeat_contract():
    """Lock the user-facing progress vocabulary and 12s/35s heartbeat thresholds."""
    def text(event):
        return muse_direct_client._progress_text(event)
    assert text({"event_name": "browser.navigate", "payload": {"browser_task_id": "t1", "url": "https://example.com/a"}}) == "正在打开网页: example.com"
    assert text({"event_name": "click", "payload": {"action": "click"}}) == "正在浏览器操作: 点击"
    assert text({"event_name": "delta.presentation", "payload": {}}) == "正在生成截图或文件..."
    assert text({"event_name": "tool.call", "payload": {"tool": "python"}}) == "正在执行工具: python"
    assert text({"event_name": "tool.start", "payload": {"query": "web search"}}) == "正在检索网页..."
    assert text({"event_name": "thinking", "payload": {}}) == "正在思考..."
    commentary_ev = {"seq": 10, "event_name": "message.assistant", "payload": {
        "status": "completed", "display_text": "我先查一下任务", "metadata": {"message_kind": "commentary", "public_commentary": True}}}
    assert muse_direct_client._is_reply(commentary_ev, 5) is False
    assert text(commentary_ev) == "我先查一下任务"
    assert muse_direct_client._silent_heartbeat(100, 100, 0, 111.9) is None
    assert "已运行" in muse_direct_client._silent_heartbeat(100, 100, 0, 120)
    assert "无新进度" not in muse_direct_client._silent_heartbeat(100, 100, 0, 140)
    assert "无新进度" in muse_direct_client._silent_heartbeat(100, 100, 0, 300)

def _choice_message(channel_id, agent, widget_id="widget-e2e"):
    with SessionLocal() as db:
        message = Message(
            channel_id=channel_id, sender_type="agent", sender_id=agent.id,
            sender_name=agent.display_name, msg_type="chat", content="请选择下一步",
            meta_json=json.dumps({"choices": [{"id": widget_id, "options": ["是", "否"], "selected": None}]}),
        )
        db.add(message)
        db.commit()
        db.refresh(message)
        return message.id


def _approval_cards(monkeypatch, agent_id, rows):
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", lambda _agent: rows)
    with SessionLocal() as db:
        cards = muse_direct_runner.sync_agent_approvals(db, db.get(Agent, agent_id))
        return [card.id for card in cards]


def _yolo_cards(monkeypatch, agent_id, row):
    calls = []
    monkeypatch.setattr(muse_direct_client, "list_pending_approvals", lambda _agent: [row])
    monkeypatch.setattr(muse_direct_client, "decide_approval",
                        lambda _agent, external_id, choice: calls.append((external_id, choice)))
    with SessionLocal() as db:
        cards = muse_direct_runner.sync_agent_approvals(db, db.get(Agent, agent_id))
        return [card.id for card in cards], calls


def test_scenario_04_vm_screen_takeover_clipboard_and_release(client, admin_headers, agent_factory, monkeypatch):
    """Scenario 4: wake a parked browser task, hand over control and close it."""
    agent = direct_agent(client, admin_headers, agent_factory, handle=f"e2e-vm-{uuid.uuid4().hex[:6]}")
    gateway = _MemoryGateway({
        "computer.context": {"tasks": [{"browser_task_id": "task-vm-e2e", "status": "parked"}]},
        "browser_task.present": {"browser_task_id": "task-vm-e2e", "control_owner": "user",
                                  "current_site": {"url": "https://example.com", "page_title": "Example"}},
        "browser_task.get": {"presented_task_id": "task-vm-e2e", "lease": {"control_owner": "user"}, "current_site": {"url": "https://example.com", "page_title": "Example"}},
        "browser_task.takeover": {"lease": {"control_owner": "user"}},
        "browser_task.release": {"lease": {"control_owner": "agent"}},
    })
    _patch_session(monkeypatch, gateway)
    base = f"/api/agents/{agent['id']}/vm-screen"
    started = data(client.post(f"{base}/start", headers=admin_headers))
    assert started["active"] is True and started["task_id"] == "task-vm-e2e"
    assert started["vnc_url"] and started["current_url"] == "https://example.com"
    methods = [call[0] for call in gateway.calls]
    assert "computer.context" in methods and "browser_task.present" in methods
    assert data(client.post(f"{base}/takeover", headers=admin_headers))["control_owner"] == "user"
    pasted = data(client.post(f"{base}/clipboard", json={"text": "你好 Muse"}, headers=admin_headers))
    assert pasted["ok"] is True
    released = data(client.post(f"{base}/release", json={"close_browser": False}, headers=admin_headers))
    assert released["control_owner"] == "agent" and released["active"] is True
    closed = data(client.post(f"{base}/release", json={"close_browser": True}, headers=admin_headers))
    assert closed["active"] is False
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/vm-screen/ws/invalid") as socket:
            socket.receive_text()


def test_scenario_05_choice_cards_and_native_approvals(client, admin_headers, agent_factory, monkeypatch):
    """Scenario 5: choice cards plus manual and YOLO native approvals."""
    chooser = direct_agent(client, admin_headers, agent_factory, handle=f"e2e-choice-{uuid.uuid4().hex[:6]}")
    ch = channel(client, admin_headers, "choice")
    member(client, admin_headers, ch["id"], chooser["id"])
    message_id = _choice_message(ch["id"], stored_agent(chooser["id"]))
    endpoint = f"/api/messages/{message_id}/choose"
    assert client.post(endpoint, json={"widget_id": "missing", "option": "是"}, headers=admin_headers).status_code == 404
    assert client.post(endpoint, json={"widget_id": "widget-e2e", "option": "不存在"}, headers=admin_headers).status_code == 409
    chosen = data(client.post(endpoint, json={"widget_id": "widget-e2e", "option": "是"}, headers=admin_headers))
    assert chosen["meta"]["choices"][0]["selected"] == "是"
    with SessionLocal() as db:
        reply = db.query(Message).filter(Message.channel_id == ch["id"], Message.sender_type == "human").order_by(Message.id.desc()).first()
        assert reply is not None and reply.content.startswith(f"@{chooser['handle']} 是")

    manual = direct_agent(client, admin_headers, agent_factory, handle=f"e2e-manual-{uuid.uuid4().hex[:6]}")
    member(client, admin_headers, ch["id"], manual["id"])
    monkeypatch.setattr(muse_direct_client, "decide_approval", lambda *_args, **_kwargs: {"ok": True})
    allow_id, deny_id = _approval_cards(monkeypatch, manual["id"], [
        _approval_row(f"appr-allow-{uuid.uuid4().hex[:6]}", "允许执行"),
        _approval_row(f"appr-deny-{uuid.uuid4().hex[:6]}", "拒绝执行"),
    ])
    allowed = data(client.post(f"/api/interactions/{allow_id}/respond",
                               json={"action": "decide", "choice_id": "allow_once", "note": "允许一次"}, headers=admin_headers))
    denied = data(client.post(f"/api/interactions/{deny_id}/respond",
                              json={"action": "decide", "choice_id": "deny"}, headers=admin_headers))
    assert allowed["status"] == "approved" and allowed["decision_choice"] == "allow_once"
    assert denied["status"] == "rejected" and denied["decision_choice"] == "deny"

    yolo = direct_agent(client, admin_headers, agent_factory, approval_policy="yolo",
                        handle=f"e2e-yolo-{uuid.uuid4().hex[:6]}")
    member(client, admin_headers, ch["id"], yolo["id"])
    card_ids, calls = _yolo_cards(monkeypatch, yolo["id"], _approval_row(f"appr-yolo-{uuid.uuid4().hex[:6]}", "自动放行"))
    assert len(card_ids) == 1 and calls and calls[0][1] == "allow_once"
    with SessionLocal() as db:
        card = db.get(InteractionRequest, card_ids[0])
        assert card.status == "approved" and card.decision_note == "YOLO 自动放行"



def test_scenario_06_media_upload_vm_attachments_and_staging(client, admin_headers, agent_factory, monkeypatch, tmp_path):
    """Scenario 6: media whitelist, VM attachment naming and upload payload."""
    png = b"\x89PNG\r\n\x1a\n" + b"e2e-png" * 8
    uploaded = data(client.post("/api/media/upload", headers=admin_headers,
                                files={"file": ("测试图片", png, "image/png")}))
    assert uploaded["file_id"].endswith(".png") and uploaded["filename"] == "测试图片.png"
    assert client.post("/api/media/upload", headers=admin_headers,
                       files={"file": ("bad.exe", b"MZ", "application/octet-stream")}).status_code == 400
    too_big = b"x" * (media_service.MAX_UPLOAD_BYTES + 1)
    assert client.post("/api/media/upload", headers=admin_headers,
                       files={"file": ("big.png", too_big, "image/png")}).status_code == 413

    agent = direct_agent(client, admin_headers, agent_factory, handle=f"e2e-media-{uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(muse_direct_client, "download_vm_file",
                        lambda _agent, _ref: png)
    saved = muse_direct_runner._save_vm_attachments(
        stored_agent(agent["id"]), [{"path": "your_files/真实图.png", "label": "忽略"}])
    assert len(saved) == 1 and saved[0]["file_id"].endswith(".png")

    gateway = _MemoryGateway()
    _patch_session(monkeypatch, gateway)
    local = tmp_path / "report.txt"
    local.write_text("hello vm", encoding="utf-8")
    result = muse_direct_client.upload_file_to_vm(stored_agent(agent["id"]), str(local), "report.txt")
    assert result == "workspace/your_files/report.txt"
    body = [call[2] for call in gateway.calls if call[0] == "fs.write"][0]
    assert body["path"] == "workspace/your_files/report.txt" and body["overwrite"] is True
    assert body["append"] is False and body["create_parent"] is True
    assert base64.b64decode(body["data_base64"]) == b"hello vm"


def test_scenario_07_workspace_persona_sync_and_vm_listing(client, admin_headers, agent_factory, monkeypatch):
    """Scenario 7: persona files, whole-legion USER.md sync and VM directory listing."""
    agent = direct_agent(client, admin_headers, agent_factory, handle=f"e2e-ws-{uuid.uuid4().hex[:6]}")
    gateway = _MemoryGateway(request_value="SOUL-CONTENT")
    _patch_session(monkeypatch, gateway)
    listed = data(client.get(f"/api/agents/{agent['id']}/workspace-files", headers=admin_headers))
    assert set(listed["files"]) == set(muse_direct_client.WORKSPACE_PERSONA_FILES)
    assert listed["files"]["SOUL.md"] == "SOUL-CONTENT"
    written = data(client.put(f"/api/agents/{agent['id']}/workspace-files",
                              json={"files": {"SOUL.md": "SOUL-CONTENT-2"}}, headers=admin_headers))
    assert written["files"] == ["SOUL.md"]
    assert "SOUL-CONTENT-2" in stored_agent(agent["id"]).system_prompt
    assert client.put(f"/api/agents/{agent['id']}/workspace-files",
                      json={"files": {"../evil.md": "x"}}, headers=admin_headers).status_code == 400

    second = direct_agent(client, admin_headers, agent_factory, handle=f"e2e-ws2-{uuid.uuid4().hex[:6]}")

    def fake_write(current, filename, content):
        if current.handle == second["handle"]:
            raise RuntimeError("vm offline")
        return {"ok": True, "path": filename}

    monkeypatch.setattr(workspace_service.muse_direct_client, "write_workspace_file", fake_write)
    synced = data(client.post("/api/agents/sync-user-profile", json={"content": "USER-PROFILE"},
                              headers=admin_headers))
    assert agent["id"] in synced["synced_agent_ids"] and second["id"] in synced["failed"]

    listing = _MemoryGateway({"fs.list": {"entries": [
        {"name": "report.txt", "path": "your_files/report.txt", "size": 12, "type": "file", "modifiedAt": "2026-01-01T00:00:00Z"},
        {"name": "sub", "path": "your_files/sub", "type": "directory"},
        {"name": ".ssh", "path": "your_files/.ssh", "type": "directory"},
    ]}})
    _patch_session(monkeypatch, listing)
    files = data(client.get(f"/api/agents/{agent['id']}/vm-files?subdir=your_files", headers=admin_headers))
    names = [item["name"] for item in files["files"]]
    assert names == ["report.txt", "sub"] and files["files"][1]["is_dir"] is True
    assert client.get(f"/api/agents/{agent['id']}/vm-files?subdir=../secret", headers=admin_headers).status_code == 400



def test_scenario_08_context_pagination_export_and_no_secret_leak(client, admin_headers, agent_factory, monkeypatch):
    """Scenario 8: pinned Tier 1, before_id pagination and Markdown export."""
    agent = direct_agent(client, admin_headers, agent_factory, handle=f"e2e-page-{uuid.uuid4().hex[:6]}")
    ch = channel(client, admin_headers, "page")
    member(client, admin_headers, ch["id"], agent["id"])
    for index in range(5):
        post(client, admin_headers, ch["id"], f"分页消息 {index}")
    latest = data(client.get(f"/api/channels/{ch['id']}/messages?page=1&page_size=2", headers=admin_headers))
    assert len(latest["items"]) == 2 and latest["has_more"] is True
    older = data(client.get(f"/api/channels/{ch['id']}/messages?before_id={latest['items'][0]['id']}&page_size=2",
                            headers=admin_headers))
    assert [item["id"] for item in older["items"]] == sorted(item["id"] for item in older["items"])
    assert older["has_more"] is True

    pinned = data(client.post(f"/api/channels/{ch['id']}/context",
                              json={"kind": "decision", "content": "E2E 钉选决策", "thread_id": 1, "pinned": True},
                              headers=admin_headers))
    bundle = data(client.get(f"/api/channels/{ch['id']}/context?thread_id=1", headers=admin_headers))
    assert any(item["id"] == pinned["id"] for item in bundle["tier1"])
    assert client.delete(f"/api/channels/{ch['id']}/context/{pinned['id']}", headers=admin_headers).status_code == 200
    after = data(client.get(f"/api/channels/{ch['id']}/context?thread_id=1", headers=admin_headers))
    assert all(item["id"] != pinned["id"] for item in after["tier1"])

    monkeypatch.setattr(secret_service, "schedule_delivery", lambda _delivery: None)
    receipt = _dispatch(client, admin_headers, ch["id"], agent["id"], "E2E_Export_Sentinel_7788")
    assert receipt.status_code == 201
    exported = client.get(f"/api/channels/{ch['id']}/export?format=markdown", headers=admin_headers)
    assert exported.status_code == 200
    assert "text/markdown" in exported.headers["content-type"]
    assert "attachment" in exported.headers["content-disposition"] and ".md" in exported.headers["content-disposition"]
    text = exported.content.decode("utf-8")
    assert "分页消息 0" in text and "分页消息 4" in text and "E2E_Export_Sentinel_7788" not in text
    assert client.get(f"/api/channels/{ch['id']}/export?format=html", headers=admin_headers).status_code == 400


def test_scenario_09_scheduled_sync_and_marker_cleaning(client, admin_headers, agent_factory, monkeypatch):
    """Scenario 9: clean widget markers and catch scheduled completions once."""
    cleaned = muse_direct_client._clean_muse_text("完成 [[hatch_widget:abc123]] 结果")
    assert "[[" not in cleaned and "完成" in cleaned
    agent = direct_agent(client, admin_headers, agent_factory, handle=f"e2e-sched-{uuid.uuid4().hex[:6]}")
    ch = channel(client, admin_headers, "sched")
    member(client, admin_headers, ch["id"], agent["id"])
    runs = [{"run_id": "old-run", "status": "succeeded", "trigger_reason": "scheduled",
             "job_id": "old", "result_summary": "old"}]
    monkeypatch.setattr(muse_direct_client, "list_recent_scheduled_runs", lambda _agent, limit=8: list(runs))
    pushed = []
    monkeypatch.setattr(notification_service, "notify_webhook",
                        lambda event, title, content: pushed.append((event, title, content)))
    with SessionLocal() as db:
        assert muse_direct_runner._sync_scheduled_task_runs(db, db.get(Agent, agent["id"]), db.get(Channel, ch["id"]), False) == []
        runs.extend([
            {"run_id": "sched-ok", "status": "succeeded", "trigger_reason": "scheduled",
             "job_id": "morning-report", "result_summary": "报告已生成"},
            {"run_id": "heartbeat-1", "status": "succeeded", "trigger_reason": "scheduled",
             "job_id": "heartbeat", "result_summary": "skipped heartbeat"},
        ])
        created = muse_direct_runner._sync_scheduled_task_runs(db, db.get(Agent, agent["id"]), db.get(Channel, ch["id"]), False)
        db.commit()
        assert len(created) == 1
        message = db.get(Message, created[0])
        assert "morning-report" in message.content and "报告已生成" in message.content
        assert message.meta.get("proactive_push") is True
    assert pushed and pushed[0][0] == "proactive_push"


def test_scenario_10_secret_storage_proxy_limits_and_password(client, admin_headers, monkeypatch):
    """Scenario 10: encrypted settings, proxy validation, login limiter and password change."""
    sentinel = "https://open.feishu.cn/open-apis/bot/v2/hook/E2E-SENTINEL-URL"
    updated = data(client.put("/api/settings", json={
        "webhook_url": sentinel, "webhook_type": "generic", "default_proxy": "http://127.0.0.1:7890",
    }, headers=admin_headers))
    assert updated["default_proxy"] == "http://127.0.0.1:7890" and sentinel not in json.dumps(updated)
    with SessionLocal() as db:
        row = db.get(AppSetting, "notifications")
        assert row is not None and sentinel not in row.value_json and "webhook_url_enc" in row.value_json
    with SessionLocal() as db:
        from app.services import notification_service
        plain_key = notification_service.rotate_openai_api_key(db)
        assert plain_key.startswith("sk-muse-") and plain_key not in db.get(AppSetting, "notifications").value_json
    assert data(client.get("/api/settings", headers=admin_headers))["openai_api_key"] == "sk-muse-***"

    async def fake_probe(_client, name, url):
        return {"name": name, "ok": True, "status_code": 200, "latency_ms": 7, "error": None}

    monkeypatch.setattr(settings_routes, "_probe_one", fake_probe)
    checked = data(client.post("/api/settings/check-network", json={"proxy_url": "http://127.0.0.1:7890"},
                               headers=admin_headers))
    assert checked["ok"] is True and all(item["latency_ms"] == 7 for item in checked["targets"])
    assert client.post("/api/settings/check-network", json={"proxy_url": "ftp://bad"}, headers=admin_headers).status_code == 400

    ip = "203.0.113.77"
    try:
        for _ in range(10):
            assert client.post("/api/auth/login", json={"username": "admin", "password": "wrong"},
                               headers={"X-Forwarded-For": ip}).status_code == 401
        assert client.post("/api/auth/login", json={"username": "admin", "password": "wrong"},
                           headers={"X-Forwarded-For": ip}).status_code == 429
    finally:
        auth_routes._login_failures.pop(ip, None)

    old_password = os.environ["ADMIN_PASSWORD"]
    new_password = "e2e-new-admin-pass-123"
    assert client.post("/api/auth/change-password", json={"old_password": old_password, "new_password": new_password},
                       headers=admin_headers).status_code == 200
    assert client.post("/api/auth/login", json={"username": "admin", "password": new_password}).status_code == 200
    assert client.post("/api/auth/change-password", json={"old_password": new_password, "new_password": old_password},
                       headers=admin_headers).status_code == 200
