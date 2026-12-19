"""Regression tests for the docs/09 UX optimizations."""

import asyncio
import threading
import time
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Agent, AgentRunStep, ScheduledJob
from app.routes import openai_compat
from app.services import context_service, muse_direct_client, muse_direct_runner, scheduler_service
from app.services.error_text import _friendly_error, _safe_error_summary
from tests.e2e_support import add_run, channel, data, direct_agent, stored_agent


def _handle(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _scheduled_once(client, headers, channel_id: int) -> dict:
    response = client.post(
        "/api/scheduled-jobs",
        headers=headers,
        json={"channel_id": channel_id, "title": "UX 巡检", "prompt": "整理今日进展",
              "schedule_type": "once", "delay_seconds": 3600},
    )
    assert response.status_code == 201, response.text
    return data(response)


def test_friendly_error_translates_and_never_echoes_secrets():
    sentinel = "hatch_sess=SECRET-COOKIE"
    timeout = httpx.ReadTimeout(sentinel)
    assert _friendly_error(timeout) == "连接 Meta 超时，建议去系统设置做网络测速或检查代理"
    assert "代理" in _friendly_error(httpx.ProxyError(sentinel))
    assert "无法连接" in _friendly_error(httpx.ConnectError(sentinel))
    assert "响应异常" in _friendly_error(httpx.RemoteProtocolError(sentinel))
    summary = _safe_error_summary(timeout)
    assert summary.startswith("ReadTimeout：")
    assert sentinel not in summary and len(summary) <= 200


def test_context_cleaner_strips_mentions_and_repeated_prefixes():
    cleaned = context_service._clean_text("@alice @alice 进度：进度：已完成 [[hatch_widget:x]]")
    assert cleaned == "进度：已完成"
    assert context_service._clean_text("＠bob 收到") == "收到"


def test_clear_gateway_pool_closes_every_gateway():
    class FakeGateway:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    gateways = [FakeGateway(), FakeGateway()]
    try:
        for index, gateway in enumerate(gateways):
            muse_direct_client._GW_POOL[("ux-test", index)] = (threading.Lock(), gateway, time.time())
        cleared = muse_direct_client.clear_gateway_pool()
        assert cleared >= 2
        assert all(gateway.closed for gateway in gateways)
        assert not muse_direct_client._GW_POOL
    finally:
        muse_direct_client._GW_POOL.clear()


def test_default_proxy_change_clears_gateway_pool(client, admin_headers, monkeypatch):
    calls = []
    monkeypatch.setattr(muse_direct_client, "clear_gateway_pool", lambda: calls.append(True) or 0)
    client.put("/api/settings", headers=admin_headers, json={"default_proxy": ""})
    calls.clear()
    first = client.put("/api/settings", headers=admin_headers,
                       json={"default_proxy": "socks5://127.0.0.1:7890"})
    assert first.status_code == 200, first.text
    assert calls == [True]
    second = client.put("/api/settings", headers=admin_headers,
                        json={"default_proxy": "socks5://127.0.0.1:7890"})
    assert second.status_code == 200, second.text
    assert calls == [True]


def test_scheduler_failure_stores_safe_last_error(client, admin_headers, monkeypatch):
    target = channel(client, admin_headers, name="ux-scheduler")
    job = _scheduled_once(client, admin_headers, target["id"])

    def boom(db, stored_job, now):
        raise httpx.ReadTimeout("Cookie=SECRET-COOKIE")

    monkeypatch.setattr(scheduler_service, "_execute_job", boom)
    with SessionLocal() as db:
        with pytest.raises(httpx.ReadTimeout):
            scheduler_service.run_job_now_with_payload(db, job["id"])
    with SessionLocal() as db:
        stored = db.get(ScheduledJob, job["id"])
        assert stored.last_status == "error"
        assert stored.last_error.startswith("ReadTimeout：")
        assert "连接 Meta 超时" in stored.last_error
        assert "SECRET-COOKIE" not in stored.last_error
    listed = data(client.get(f"/api/scheduled-jobs?channel_id={target['id']}", headers=admin_headers))
    assert listed["items"][0]["last_error"].startswith("ReadTimeout：")


def test_muse_pool_fails_over_to_next_online_member(client, admin_headers, agent_factory, monkeypatch):
    openai_compat._POOL_FAILURES.clear()
    first = direct_agent(client, admin_headers, agent_factory, handle=_handle("ux-a"), display_name="UX A")
    second = direct_agent(client, admin_headers, agent_factory, handle=_handle("ux-b"), display_name="UX B")
    ids = [first["id"], second["id"]]
    monkeypatch.setattr(openai_compat, "_online_query",
                        lambda: select(Agent).where(Agent.id.in_(ids)))
    monkeypatch.setattr(openai_compat, "_next_pool_agent", lambda agents: agents[0])
    key = data(client.post("/api/settings/rotate-api-key", headers=admin_headers))["openai_api_key"]
    calls = []

    def fake_send(agent, prompt, session_id=None, **kwargs):
        calls.append(agent.handle)
        if agent.handle == first["handle"]:
            raise muse_direct_client.MuseAuthError("Muse 登录已失效，请更新 Cookie")
        return {"text": "备用成员已回复"}

    monkeypatch.setattr(muse_direct_client, "send_message_rich", fake_send)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "muse-pool", "messages": [{"role": "user", "content": "你好"}]},
    )
    assert response.status_code == 200, response.text
    assert calls == [first["handle"], second["handle"]]
    assert stored_agent(first["id"]).status == "auth_expired"
    openai_compat._POOL_FAILURES.clear()


def test_live_status_reports_queue_position_and_queued_step(client, admin_headers, agent_factory):
    target = channel(client, admin_headers, name="ux-live")
    agent = direct_agent(client, admin_headers, agent_factory, handle=_handle("ux-live"))
    running_id, _ = add_run(target["id"], agent["id"], status="running")
    queued_id, _ = add_run(target["id"], agent["id"], status="queued")
    body = data(client.get(f"/api/channels/{target['id']}/live-status", headers=admin_headers))
    items = {item["run_id"]: item for item in body["items"]}
    assert items[running_id]["queue_position"] == 1
    assert items[queued_id]["queue_position"] == 2
    assert items[queued_id]["current_step"] == "排队中（第 2 位）"


def test_progress_callback_updates_agent_current_step(client, admin_headers, agent_factory):
    target = channel(client, admin_headers, name="ux-progress")
    agent = direct_agent(client, admin_headers, agent_factory, handle=_handle("ux-progress"))
    run_id, _ = add_run(target["id"], agent["id"], status="running")
    loop = asyncio.new_event_loop()
    try:
        callback = muse_direct_runner._progress_callback(loop, target["id"], stored_agent(agent["id"]), run_id)
        callback("正在浏览器操作: 点击登录")
        callback("已运行 20s，等待 Muse 返回下一步...")
        loop.run_until_complete(asyncio.sleep(0.1))
    finally:
        loop.close()
    assert stored_agent(agent["id"]).current_step == "正在浏览器操作: 点击登录"
    with SessionLocal() as db:
        steps = list(db.scalars(select(AgentRunStep).where(AgentRunStep.run_id == run_id)).all())
    assert len(steps) == 2  # heartbeat step keeps live status fresh
    assert steps[0].kind == "progress"


def test_proactive_sync_ignores_official_muse_app_private_chats():
    our_node = "hub-node-001"
    events = [
        {"seq": 10, "event_name": "message.user", "payload": {
            "chat_context": {"device_id": "phone-app-uuid"},
            "metadata": {"root_message_execution_id": "exec-phone-1"}}},
        {"seq": 11, "event_name": "message.assistant", "payload": {
            "chat_context": {"device_id": "phone-app-uuid"},
            "metadata": {"root_message_execution_id": "exec-phone-1"}, "content": "误触了？"}},
        {"seq": 12, "event_name": "message.assistant", "payload": {
            "chat_context": {"originating_channel": "main"},
            "metadata": {"root_message_execution_id": "exec-push-1"}, "content": "吃药提醒"}},
        {"seq": 13, "event_name": "message.assistant", "payload": {
            "chat_context": {"device_id": our_node},
            "metadata": {"root_message_execution_id": "exec-hub-1"}, "content": "异步截图"}},
    ]
    ext_ids = muse_direct_runner._external_exec_ids(events, our_node)
    assert muse_direct_runner._is_external_client_event(events[1], our_node, ext_ids) is True
    assert muse_direct_runner._is_external_client_event(events[2], our_node, ext_ids) is False
    assert muse_direct_runner._is_external_client_event(events[3], our_node, ext_ids) is False


def test_browser_progress_snapshot_reads_live_vm_step():
    class FakeGw:
        def call_json(self, method, timeout=5):
            assert method == "computer.context"
            return {"tasks": [
                {"owner_kind": "user", "browser_task_id": "u1", "current_site": {"domain": "newtab"}},
                {"owner_kind": "main_agent", "browser_task_id": "b1", "step_count": 4,
                 "activity_title": "Clicking login",
                 "current_site": {"domain": "www.baidu.com", "page_title": "百度一下，你就知道"}},
            ]}

    snap = muse_direct_client._browser_progress_snapshot(FakeGw())
    assert snap is not None
    sig, text, domain = snap
    assert domain == "www.baidu.com"
    assert "第4步" in text and "百度一下" in text and "Clicking login" in text
    assert "汇报当前阶段" in muse_direct_runner.DEFAULT_TEAM_RULES


def test_burn_persona_enables_zero_bloat_dm_and_delta_group_prompts(client, admin_headers, agent_factory, monkeypatch):
    monkeypatch.setattr(settings, "context_pull_enabled", False)
    agent = direct_agent(client, admin_headers, agent_factory, handle=_handle("ux-burn"))
    written = {}
    monkeypatch.setattr(muse_direct_client, "write_workspace_file",
                        lambda _a, name, content: written.setdefault(name, content) or {"ok": True})
    resp = client.post(
        f"/api/agents/{agent['id']}/burn-persona", headers=admin_headers,
        json={"label": "总管", "role": "coordinator", "tagline": "协调分工", "prompt": "你是总管",
              "write_team_rules": True},
    )
    assert resp.status_code == 200, resp.text
    # Fork divergence: write_team_rules is kept (upstream removed it), so
    # burn-persona still writes AGENTS.md with the team rules.
    assert set(written) == {"SOUL.md", "IDENTITY.md", "AGENTS.md"}
    assert "Muse Hub 协作规范" in written["AGENTS.md"]

    burned = stored_agent(agent["id"])
    assert burned.persona_synced_at is not None
    assert burned.system_prompt == "You are a test agent."
    task = type("T", (), {"id": None, "title": "", "instruction": ""})()
    trigger = type("M", (), {"id": 99, "sender_name": "admin", "content": "@as1 撤掉这个提醒"})()
    dm_ctx = {"channel_type": "dm", "tier1": [{"kind": "thread_summary", "content": "古董长摘要"}],
              "tier3": [{"id": 1, "sender_type": "human", "sender_name": "admin", "content": "旧消息"}]}
    dm_prompt = muse_direct_runner._build_prompt(burned, task, trigger, dm_ctx)
    assert dm_prompt == "@as1 撤掉这个提醒"

    grp_ctx = {
        "channel_type": "group",
        "summary": {"kind": "thread_summary", "content": "最近确认了发布计划"},
        "tier1": [
            {"kind": "thread_summary", "content": "古董长摘要绝不应塞入"},
            {"kind": "decision", "content": "默认用北京时间"},
        ],
        "tier3": [
            {"id": 10, "sender_type": "agent", "sender_id": 999, "sender_name": "muse", "content": "旧发言"},
            {"id": 11, "sender_type": "agent", "sender_id": burned.id, "sender_name": burned.handle, "content": "我自己刚说过"},
            {"id": 12, "sender_type": "agent", "sender_id": 999, "sender_name": "muse", "content": "队友新增一句"},
            {"id": 99, "sender_type": "human", "sender_name": "admin", "content": "@as1 撤掉这个提醒"},
        ],
    }
    grp_prompt = muse_direct_runner._build_prompt(burned, task, trigger, grp_ctx, roster="@muse/@as1")
    assert "团队协作守则" not in grp_prompt and "古董长摘要" not in grp_prompt
    assert grp_prompt.startswith("[频道") and "撤掉这个提醒" in grp_prompt
    assert "最近确认了发布计划" in grp_prompt
    assert "旧发言" in grp_prompt and "我自己刚说过" in grp_prompt
    assert "队友新增一句" in grp_prompt and "默认用北京时间" in grp_prompt
    assert "未读" not in grp_prompt and "hubctl.py" not in grp_prompt
    assert grp_prompt.startswith("[频道·0] admin：@as1 撤掉这个提醒")


def test_session_mode_proactive_target_and_non_destructive_memory_burn(client, admin_headers, agent_factory, monkeypatch):
    agent = direct_agent(client, admin_headers, agent_factory, handle=_handle("ux-mode"))
    assert agent["session_mode"] == "side_chat" and agent["proactive_target"] == "dm"

    # Non-destructive MEMORY.md burn preserves private notes and updates only marked block
    ch = channel(client, admin_headers, name="ux-burn-mem")
    pin = data(client.post(f"/api/channels/{ch['id']}/context", headers=admin_headers,
                           json={"kind": "decision", "content": "每天 18:00 吃药只归 1211 管"}))
    store = {"MEMORY.md": "# 我原本的私人记忆\n- 喜欢喝冰美式\n"}
    monkeypatch.setattr(muse_direct_client, "read_workspace_file", lambda _a, name: store.get(name, ""))
    monkeypatch.setattr(muse_direct_client, "write_workspace_file",
                        lambda _a, name, content: store.__setitem__(name, content) or {"ok": True})
    first = data(client.post(f"/api/channels/{ch['id']}/context/burn-memory", headers=admin_headers,
                             json={"item_ids": [pin["id"]], "include_summary": False, "agent_ids": [agent["id"]]}))
    assert first["burned_agent_ids"] == [agent["id"]] and first["item_count"] == 1
    assert "喜欢喝冰美式" in store["MEMORY.md"] and "吃药只归 1211 管" in store["MEMORY.md"]

    # Second burn replaces only the marked section without duplicating
    second = data(client.post(f"/api/channels/{ch['id']}/context/burn-memory", headers=admin_headers,
                              json={"item_ids": [pin["id"]], "include_summary": False, "agent_ids": [agent["id"]]}))
    assert second["burned_agent_ids"] == [agent["id"]]
    assert store["MEMORY.md"].count("muse-hub-memory:start") == 1
    assert "喜欢喝冰美式" in store["MEMORY.md"]

    # Meta sessions list route + session_mode/proactive_target PATCH
    monkeypatch.setattr(muse_direct_client, "list_meta_sessions",
                        lambda _a: [{"session_id": "s-1", "title": "旧旁聊", "snippet": "你好", "is_primary": False, "updated_at_ms": 1}])
    sessions = data(client.get(f"/api/agents/{agent['id']}/meta-sessions", headers=admin_headers))["sessions"]
    assert sessions and sessions[0]["session_id"] == "s-1"
    patched = data(client.patch(f"/api/agents/{agent['id']}", headers=admin_headers,
                                json={"session_mode": "custom", "muse_session_id": "s-1", "proactive_target": "off"}))
    assert patched["session_mode"] == "custom" and patched["proactive_target"] == "off"
    with SessionLocal() as db:
        assert muse_direct_runner._proactive_channel(db, db.get(Agent, agent["id"])) is None
