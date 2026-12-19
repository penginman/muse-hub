"""Smoke scenarios 11-14: persona burn, side-chat isolation, device guard, schedules."""

from __future__ import annotations

from smoke_scenarios_c import _memory_gateway, _restore

from smoke_support import Skipped, require


def check_persona(smoke) -> str:
    """Burn three persona files, verify slim preview and USER/AGENTS sync backups."""
    if not smoke.local:
        raise Skipped("persona burn needs a local DB and VM stub")
    from app.services import workspace_service

    channel_id = smoke.channel("smoke-persona")
    agent = smoke.agent("smoke-persona-a", system_prompt="旧提示词" * 400)
    smoke.member(channel_id, agent["id"])
    state, originals = _memory_gateway(workspace_service)
    try:
        burned = smoke.request("POST", f"/api/agents/{agent['id']}/burn-persona", json={
            "label": "冒烟角色", "role": "worker", "tagline": "只做冒烟",
            "prompt": "你负责端到端冒烟验证。", "write_team_rules": True, "backup_before_burn": True,
        })
        preview = smoke.request("GET", f"/api/agents/{agent['id']}/prompt-preview?channel_id={channel_id}")
        synced = smoke.request("POST", "/api/agents/sync-user-profile", json={
            "content": "主人偏好：简洁中文", "target_file": "AGENTS.md",
            "backup_before_burn": True, "agent_ids": [agent["id"]],
        })
        user_md = smoke.request("POST", "/api/agents/sync-user-profile", json={
            "content": "USER-PROFILE-SMOKE", "target_file": "USER.md",
            "backup_before_burn": False, "agent_ids": [agent["id"]],
        })
    finally:
        _restore(workspace_service, originals)
    # Fork divergence: write_team_rules kept, so burn also writes AGENTS.md.
    require(set(burned["written_files"]) == {"SOUL.md", "IDENTITY.md", "AGENTS.md"},
            "persona files incomplete")
    require("【你的专属职责】" not in preview["prompt"], "preview still inlines full persona")
    require(synced["synced_agent_ids"] == [agent["id"]], "AGENTS.md sync target mismatch")
    require(synced["backups"], "AGENTS.md sync did not back up")
    require(user_md["synced_agent_ids"] == [agent["id"]], "USER.md sync failed")
    require(any(name.startswith("AGENTS.md.") for name, _sub, _data in state["backups"]), "missing AGENTS backup")
    return "3 persona files, slim preview, USER.md/AGENTS.md sync + backup"


def check_side_chat(smoke) -> str:
    """session_mode and proactive_target round-trip, then resolve run sessions."""
    if not smoke.local:
        raise Skipped("session routing probe is local-only")
    from app.models import Agent, ChannelMember
    from app.services import muse_direct_client, muse_direct_runner

    channel_id = smoke.channel("smoke-session")
    agent = smoke.agent("smoke-session-a")
    smoke.member(channel_id, agent["id"])
    for mode in ["main", "custom", "side_chat"]:
        updated = smoke.request("PATCH", f"/api/agents/{agent['id']}",
                                json={"session_mode": mode, "muse_session_id": "muse-custom-smoke"})
        require(updated["session_mode"] == mode, f"session_mode {mode} not saved")
    for target in ["dm", "general", "off"]:
        updated = smoke.request("PATCH", f"/api/agents/{agent['id']}", json={"proactive_target": target})
        require(updated["proactive_target"] == target, f"proactive_target {target} not saved")
    original = muse_direct_client.list_meta_sessions
    muse_direct_client.list_meta_sessions = lambda _agent: [{"session_id": "meta-1", "title": "官方会话"}]
    try:
        sessions = smoke.request("GET", f"/api/agents/{agent['id']}/meta-sessions")
    finally:
        muse_direct_client.list_meta_sessions = original
    require(sessions["sessions"][0]["session_id"] == "meta-1", "meta sessions probe failed")
    run_id, _ = smoke.add_run(channel_id, agent["id"], status="queued")
    with smoke.session() as db:
        db.get(Agent, agent["id"]).session_mode = "main"
        db.commit()
    require(muse_direct_runner._ensure_channel_session(run_id, agent["id"]) is None, "main mode not isolated")
    with smoke.session() as db:
        db.get(Agent, agent["id"]).session_mode = "custom"
        db.commit()
    require(muse_direct_runner._ensure_channel_session(run_id, agent["id"]) == "muse-custom-smoke", "custom mode")
    original_create = muse_direct_client.create_session
    muse_direct_client.create_session = lambda *_a, **_k: "side-session-smoke"
    try:
        with smoke.session() as db:
            db.get(Agent, agent["id"]).session_mode = "side_chat"
            db.commit()
        require(muse_direct_runner._ensure_channel_session(run_id, agent["id"]) == "side-session-smoke", "side chat")
        with smoke.session() as db:
            member = db.query(ChannelMember).filter_by(channel_id=channel_id, agent_id=agent["id"]).one()
            require(member.meta_session_id == "side-session-smoke", "member session not persisted")
    finally:
        muse_direct_client.create_session = original_create
    return "mode main/custom/side_chat + target dm/general/off + meta-sessions"


def check_device_guard(smoke) -> str:
    """Official App events from a foreign device are flagged before proactive pushes."""
    if not smoke.local:
        raise Skipped("device guard probe is local-only")
    from app.models import Agent
    from app.services import muse_direct_runner

    listing = smoke.request("GET", "/api/channels", params={"page": 1, "page_size": 100})
    existing = next((item for item in listing["items"] if item["slug"] == "general"), None)
    if existing is None:
        general = smoke.request("POST", "/api/channels", json={
            "slug": "general", "name": "General", "topic": "smoke", "max_hops": 6,
        })
        general_id = int(general["id"])
        smoke.channels.append(general_id)
    else:
        general_id = int(existing["id"])
    agent = smoke.agent("smoke-device-a", proactive_target="general")
    external_user = {"event_name": "message.user", "payload": {
        "chat_context": {"device_id": "official-app-device"},
        "metadata": {"root_message_execution_id": "exec-foreign-1"}}}
    assistant = {"event_name": "message.assistant", "payload": {
        "chat_context": {"device_id": "official-app-device"},
        "metadata": {"root_message_execution_id": "exec-foreign-1"}}}
    local = {"event_name": "message.assistant", "payload": {
        "chat_context": {"device_id": "hub-node-smoke"}, "metadata": {}}}
    exec_ids = muse_direct_runner._external_exec_ids([external_user], "hub-node-smoke")
    require(exec_ids == {"exec-foreign-1"}, "external exec id not collected")
    require(muse_direct_runner._is_external_client_event(assistant, "hub-node-smoke", exec_ids), "foreign event passed")
    require(not muse_direct_runner._is_external_client_event(local, "hub-node-smoke", exec_ids), "local event rejected")
    with smoke.session() as db:
        target = muse_direct_runner._proactive_channel(db, db.get(Agent, agent["id"]))
    require(target is not None and target.id == general_id, "#general target not resolved")
    return "foreign exec/device flagged, local event kept, #general resolved"


def check_scheduled(smoke) -> str:
    """Create/patch/enable/run-now/delete a job with a live WS broadcast."""
    channel_id = smoke.channel("smoke-schedule")
    job = smoke.request("POST", "/api/scheduled-jobs", json={
        "channel_id": channel_id, "title": "冒烟提醒", "prompt": "该做冒烟了",
        "schedule_type": "once", "delay_seconds": 3600,
    })
    updated = smoke.request("PATCH", f"/api/scheduled-jobs/{job['id']}",
                            json={"title": "冒烟提醒改", "enabled": True})
    require(updated["title"] == "冒烟提醒改", "schedule patch failed")
    with smoke.client.websocket_connect(f"/api/ws?token={smoke.token}") as websocket:
        websocket.send_json({"type": "subscribe", "channel_id": channel_id})
        websocket.receive_json()
        ran = smoke.request("POST", f"/api/scheduled-jobs/{job['id']}/run-now")
        require(ran["last_status"] == "ok" and ran["last_run_at"], "run-now status missing")
        kinds = []
        for _ in range(3):
            event = websocket.receive_json()
            kinds.append(event.get("event", {}).get("kind"))
            if event.get("event", {}).get("kind") == "message.created":
                require("⏰" in event["event"]["payload"]["content"], "reminder content missing")
                break
        require("message.created" in kinds, "run-now did not broadcast")
    listed = smoke.request("GET", f"/api/scheduled-jobs?channel_id={channel_id}")
    require(listed["total"] == 1, "schedule list mismatch")
    native = smoke.request("GET", "/api/tasks/muse-native")
    require(isinstance(native["items"], list), "muse-native list invalid")
    smoke.request("DELETE", f"/api/scheduled-jobs/{job['id']}")
    return "create/patch/run-now WS broadcast/delete + muse-native list"
