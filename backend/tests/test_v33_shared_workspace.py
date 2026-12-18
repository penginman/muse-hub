"""Phase-1 shared workspace: service, sync, prompt, attachments, emoji."""

import asyncio
import subprocess
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Agent, AgentRun, Channel, ChannelMember, ContextItem, Message
from app.services import agent_memory_service, shared_workspace_service as sws
from app.services.muse_direct_runtime import attachments, prompting, runs


@pytest.fixture()
def workspace_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "shared_workspace_dir", str(tmp_path / "shared"))
    return tmp_path / "shared"


def _channel(client, admin_headers, supervisor, member=None):
    slug = f"sw-{uuid.uuid4().hex[:8]}"
    res = client.post(
        "/api/channels",
        json={"slug": slug, "name": "共享群", "topic": "", "max_hops": 6},
        headers=admin_headers,
    )
    assert res.status_code == 201, res.text
    channel = res.json()["data"]
    for agent, role in [(supervisor, "supervisor"), (member, "member")]:
        if agent is None:
            continue
        res = client.post(
            f"/api/channels/{channel['id']}/members",
            json={"agent_id": agent["id"], "auto_reply": True, "channel_role": role},
            headers=admin_headers,
        )
        assert res.status_code == 201, res.text
    return channel


def _git_log(directory):
    out = subprocess.run(
        ["git", "-C", str(directory), "log", "--format=%an <%ae> %s"],
        capture_output=True, text=True, check=True,
    )
    return out.stdout


def test_api_contract_seeds_memory_from_ledger(
    client, admin_headers, agent_factory, workspace_dir
):
    boss = agent_factory(handle=f"boss-{uuid.uuid4().hex[:6]}", display_name="主管")
    channel = _channel(client, admin_headers, boss)
    with SessionLocal() as db:
        db.add(ContextItem(
            channel_id=channel["id"], kind="decision", content="周五发布",
            trust="high", pinned=True, source_message_ids_json="[]",
        ))
        db.add(ContextItem(
            channel_id=channel["id"], kind="fact", content="仓库在 GitHub",
            trust="low", pinned=False, source_message_ids_json="[]",
        ))
        db.commit()
    res = client.get(
        f"/api/channels/{channel['id']}/shared-workspace", headers=admin_headers
    )
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert [f["name"] for f in data["files"]] == list(sws.WORKSPACE_FILES)
    assert all(set(f) == {"name", "content", "updated_at"} for f in data["files"])
    memory = data["files"][1]["content"]
    assert "周五发布" in memory and "仓库在 GitHub" in memory
    assert "周五发布" in data["files"][3]["content"]
    assert data["sync"] == {"status": "never", "last_synced_at": None, "error": None}
    log = _git_log(sws.channel_dir(channel["id"]))
    assert f"<{boss['handle']}@muse-hub.local>" in log
    # Second access must not overwrite supervisor edits.
    status_path = sws.channel_dir(channel["id"]) / "STATUS.md"
    status_path.write_text("# 主管改的状态\n", encoding="utf-8")
    again = client.get(
        f"/api/channels/{channel['id']}/shared-workspace", headers=admin_headers
    ).json()["data"]
    assert again["files"][2]["content"] == "# 主管改的状态\n"
    missing = client.get("/api/channels/999999/shared-workspace", headers=admin_headers)
    assert missing.status_code == 404
    anon = client.get(f"/api/channels/{channel['id']}/shared-workspace")
    assert anon.status_code == 401


def test_sync_in_pull_back_and_member_snapshot(
    client, admin_headers, agent_factory, workspace_dir, monkeypatch
):
    boss = agent_factory(handle=f"boss-{uuid.uuid4().hex[:6]}")
    worker = agent_factory(handle=f"work-{uuid.uuid4().hex[:6]}")
    channel = _channel(client, admin_headers, boss, worker)
    uploads = []
    monkeypatch.setattr(
        sws.muse_direct_client, "upload_workspace_bytes",
        lambda agent, name, data, subdir: uploads.append((agent.id, name, subdir, data)),
    )
    with SessionLocal() as db:
        ch = db.get(Channel, channel["id"])
        result = sws.sync_to_vm(db, db.get(Agent, boss["id"]), ch)
        assert result["ok"] and result["sync"]["status"] == "ok"
        assert result["sync"]["last_synced_at"]
        assert [u[1] for u in uploads] == list(sws.WORKSPACE_FILES)
        assert {u[2] for u in uploads} == {f"workspace/hub-shared/channel-{channel['id']}"}
        # Member snapshot uploads too, but its failure must not mask state.
        def boom(*_args, **_kwargs):
            raise RuntimeError("vm down")
        monkeypatch.setattr(sws.muse_direct_client, "upload_workspace_bytes", boom)
        member_result = sws.sync_to_vm(db, db.get(Agent, worker["id"]), ch)
        assert member_result["ok"] is False
        assert member_result["sync"]["status"] == "ok"
        # Supervisor failure is recorded, last success time is preserved.
        boss_result = sws.sync_to_vm(db, db.get(Agent, boss["id"]), ch)
        assert boss_result["sync"]["status"] == "error"
        assert "vm down" in boss_result["sync"]["error"]
        assert boss_result["sync"]["last_synced_at"] == result["sync"]["last_synced_at"]
        # Pull back supervisor edits and auto-commit as the supervisor.
        edited = {name: f"# {name} 主管版\n".encode() for name in sws.WORKSPACE_FILES}
        monkeypatch.setattr(
            sws.muse_direct_client, "download_vm_file",
            lambda agent, ref: edited[ref.rsplit("/", 1)[-1]],
        )
        pulled = sws.pull_from_vm(db, db.get(Agent, boss["id"]), ch)
        assert pulled["ok"] and pulled["changed"] and pulled["sync"]["status"] == "ok"
        assert (sws.channel_dir(channel["id"]) / "MEMORY.md").read_text(
            encoding="utf-8") == "# MEMORY.md 主管版\n"
        assert "supervisor update" in _git_log(sws.channel_dir(channel["id"]))
        # Member edits are never collected.
        skipped = sws.pull_from_vm(db, db.get(Agent, worker["id"]), ch)
        assert skipped["skipped"] is True


def _prompt_agent(agent_id=1):
    return SimpleNamespace(
        id=agent_id, handle="alice", display_name="Alice", role="worker",
        system_prompt="", transport="muse_direct",
        persona_synced_at=datetime.now(timezone.utc),
    )


def _peer(msg_id, content):
    return {
        "id": msg_id, "sender_type": "agent", "sender_id": 2,
        "sender_name": "队友", "msg_type": "text", "content": content,
    }


def test_prompt_workspace_roles_and_capped_unread(monkeypatch):
    monkeypatch.setattr(settings, "context_pull_enabled", True)
    assert "hubctl" not in prompting.DEFAULT_TEAM_RULES
    assert "workspace/hub-shared/channel-<频道ID>/" in prompting.DEFAULT_TEAM_RULES
    trigger = SimpleNamespace(
        id=99, content="开工", sender_name="主人", channel_id=7, thread_id=None
    )
    context = {
        "channel_id": 7, "channel_name": "研发群", "channel_type": "group",
        "read_cursor": 0, "tier2": [],
        "tier3": [_peer(i, f"队友消息{i}") for i in range(1, 9)],
        "shared_workspace": {
            "path": "workspace/hub-shared/channel-7",
            "is_supervisor": True, "supervisor_handle": "alice",
        },
    }
    prompt = prompting._build_prompt(_prompt_agent(), SimpleNamespace(id=None), trigger, context)
    assert "hubctl" not in prompt and "brief" not in prompt
    assert "workspace/hub-shared/channel-7/" in prompt and "唯一写入者" in prompt
    assert "未读 8 条，显示最近 5 条" in prompt
    assert "队友消息8" in prompt and "队友消息1" not in prompt
    context["shared_workspace"]["is_supervisor"] = False
    member_prompt = prompting._build_prompt(
        _prompt_agent(), SimpleNamespace(id=None), trigger, context
    )
    assert "只读快照" in member_prompt and "建议记什么" in member_prompt
    # Already-read peer messages do not replay.
    context["read_cursor"] = 8
    read_prompt = prompting._build_prompt(
        _prompt_agent(), SimpleNamespace(id=None), trigger, context
    )
    assert "期间队友新消息" not in read_prompt


def test_attachment_retry_once_then_explicit_error(monkeypatch, tmp_path):
    local = tmp_path / "report.txt"
    local.write_text("hi", encoding="utf-8")
    monkeypatch.setattr(
        attachments.media_service, "get_file_path",
        lambda file_id: (local, {"filename": "report.txt"}),
    )
    trigger = SimpleNamespace(
        sender_type="human",
        meta={"attachments": [{"file_id": "a" * 32 + ".txt", "filename": "report.txt"}]},
    )
    agent = SimpleNamespace(id=1, handle="alice")
    calls = []
    def flaky(_agent, _path, _name):
        calls.append(1)
        return None if len(calls) == 1 else "workspace/your_files/report.txt"
    monkeypatch.setattr(attachments.muse_direct_client, "upload_file_to_vm", flaky)
    assert "已上传到沙箱" in attachments._stage_trigger_attachments(agent, trigger)
    assert len(calls) == 2
    calls.clear()
    monkeypatch.setattr(
        attachments.muse_direct_client, "upload_file_to_vm",
        lambda *_a: calls.append(1) or None,
    )
    failed = attachments._stage_trigger_attachments(agent, trigger)
    assert len(calls) == 2
    assert "投递失败" in failed and "重试一次" in failed
    assert "http" not in failed and "/api/media/" not in failed
    monkeypatch.setattr(
        attachments.media_service, "get_file_path",
        lambda file_id: (_ for _ in ()).throw(FileNotFoundError("gone")),
    )
    missing = attachments._stage_trigger_attachments(agent, trigger)
    assert "投递失败" in missing and "/api/media/" not in missing


def test_emoji_only_detection():
    assert agent_memory_service.emoji_only_reactions("👍") == ["👍"]
    assert agent_memory_service.emoji_only_reactions("❤️ 👍🎉") == ["❤️", "👍", "🎉"]
    assert agent_memory_service.emoji_only_reactions("👨‍👩‍👧") == ["👨‍👩‍👧"]
    assert agent_memory_service.emoji_only_reactions("🇨🇳") == ["🇨🇳"]
    assert agent_memory_service.emoji_only_reactions("👍好的") == []
    assert agent_memory_service.emoji_only_reactions("好的") == []
    assert agent_memory_service.emoji_only_reactions("") == []


def test_emoji_reply_becomes_reaction_and_read_marked_at_start(
    client, admin_headers, agent_factory, workspace_dir
):
    boss = agent_factory(
        handle=f"boss-{uuid.uuid4().hex[:6]}", transport="muse_direct"
    )
    channel = _channel(client, admin_headers, boss)
    posted = client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"content": "收到请确认"}, headers=admin_headers,
    )
    assert posted.status_code == 201, posted.text
    trigger_id = posted.json()["data"]["id"]
    with SessionLocal() as db:
        # Unmentioned admin message queues for the supervisor (boss) alone.
        run = db.scalar(select(AgentRun).where(
            AgentRun.trigger_message_id == trigger_id,
            AgentRun.agent_id == boss["id"]))
        assert run is not None
        agent = db.get(Agent, boss["id"])
        prepared = runs._prepare_run(db, run, agent)
        assert prepared is not None
        member = db.query(ChannelMember).filter_by(
            channel_id=channel["id"], agent_id=boss["id"]
        ).one()
        assert member.last_read_message_id == trigger_id
        task, lease_token, _trigger, _context, _roster = prepared
        before = db.query(Message).filter_by(channel_id=channel["id"]).count()
        asyncio.run(runs._finish_success(db, run, agent, task, lease_token, "👍"))
        after = db.query(Message).filter_by(channel_id=channel["id"]).count()
        assert after == before  # no text bubble
        trigger = db.get(Message, trigger_id)
        # Auto seen 👀 at run start, then the emoji-only reply 👍.
        assert trigger.meta["reactions"] == [
            {"emoji": "👀", "by": boss["handle"], "agent_id": boss["id"]},
            {"emoji": "👍", "by": boss["handle"], "agent_id": boss["id"]},
        ]
        db.refresh(run)
        assert run.status == "done"
