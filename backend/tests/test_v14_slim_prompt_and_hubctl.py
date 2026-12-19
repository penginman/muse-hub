"""Tests for the slim synced prompt path (hubctl deleted in #37)."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.services import workspace_service
from app.services.muse_direct_runner import DEFAULT_TEAM_RULES
from app.services.muse_direct_runtime import prompting


def _agent(**overrides):
    data = {
        "id": 1, "handle": "alice", "display_name": "Alice", "role": "worker",
        "system_prompt": "负责后端", "transport": "muse_direct",
        "persona_synced_at": datetime.now(timezone.utc),
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def _msg(msg_id, sender_id, name, content, sender_type="agent"):
    return {
        "id": msg_id, "sender_type": sender_type, "sender_id": sender_id,
        "sender_name": name, "msg_type": "text", "content": content,
    }


def _trigger(content="在吗", msg_id=99, channel_id=7):
    return SimpleNamespace(
        id=msg_id, content=content, sender_name="主人",
        channel_id=channel_id, thread_id=None,
    )


def _trigger_msg(content="在吗", msg_id=99):
    return _msg(msg_id, 0, "主人", content, "human")


def test_synced_group_prompt_includes_compact_context(monkeypatch):
    monkeypatch.setattr(settings, "context_pull_enabled", False)
    agent = _agent()
    old = [_msg(i, 2, "队友", f"旧消息{i}") for i in range(1, 6)]
    old.append(_msg(6, 2, "队友", "📋 任务 #4：给我生成个美女视频"))
    trigger = _trigger("在吗")
    context = {
        "channel_id": 7, "channel_name": "研发群", "channel_type": "group",
        "summary": {"content": "阶段摘要正文"},
        "tier2": [{"status": "running"}], "tier3": old + [_trigger_msg()],
    }
    prompt = prompting._build_prompt(agent, SimpleNamespace(id=None), trigger, context)
    assert "【频道阶段摘要】" in prompt and "阶段摘要正文" in prompt
    assert "【期间队友新消息】" in prompt
    assert "【最近群聊上下文】" in prompt
    assert "给我生成个美女视频" in prompt
    assert "hubctl" not in prompt
    assert prompt.startswith("[研发群·7] 主人：在吗")


def test_synced_group_prompt_recent_window_keeps_messages_before_self(monkeypatch):
    monkeypatch.setattr(settings, "context_pull_enabled", False)
    agent = _agent()
    context = {
        "channel_id": 7, "channel_name": "研发群", "channel_type": "group",
        "tier2": [], "tier3": [
            _msg(10, 0, "主人", "谁连接着我的github的", "human"),
            _msg(11, 1, "Alice", "旧答复"),
            _msg(12, 0, "主人", "？", "human"),
        ],
    }
    prompt = prompting._build_prompt(
        agent, SimpleNamespace(id=None), _trigger("在吗"), context
    )
    assert "【最近群聊上下文】" in prompt
    assert "谁连接着我的github的" in prompt
    assert "旧答复" in prompt


def test_synced_group_prompt_is_single_natural_line(monkeypatch):
    monkeypatch.setattr(settings, "context_pull_enabled", False)
    agent = _agent()
    trigger = _trigger("在吗")
    context = {
        "channel_id": 7, "channel_name": "研发群", "channel_type": "group",
        "tier2": [], "tier3": [_trigger_msg()],
    }
    prompt = prompting._build_prompt(agent, SimpleNamespace(id=None), trigger, context)
    assert len(prompt.splitlines()) == 1
    assert "hubctl.py" not in prompt
    assert prompt == "[研发群·7] 主人：在吗"


def test_synced_dm_prompt_is_body_only():
    agent = _agent()
    trigger = _trigger("私聊一下", msg_id=5, channel_id=8)
    context = {
        "channel_id": 8, "channel_type": "dm", "tier2": [],
        "tier3": [_msg(1, 2, "队友", "很久以前的流水账"), _trigger_msg("私聊一下", 5)],
    }
    prompt = prompting._build_prompt(agent, SimpleNamespace(id=None), trigger, context)
    assert prompt == "私聊一下"


def test_synced_task_prompt_is_isolated_from_chat():
    agent = _agent()
    task = SimpleNamespace(id=42, title="生成视频", instruction="输出 30 秒 mp4")
    context = {
        "channel_id": 7, "channel_type": "group", "tier2": [],
        "tier3": [_msg(1, 2, "队友", "旧任务正文")],
    }
    prompt = prompting._build_prompt(agent, task, _trigger("继续"), context)
    assert prompt.startswith("【指派给你的任务单 #42】生成视频")
    assert "POST /api/agent-api/tickets/42/complete" in prompt
    assert "任务完成 #42" in prompt
    assert "任务完成开始" not in prompt and "任务完成结束" not in prompt
    assert "要求：输出 30 秒 mp4" in prompt
    assert "旧任务正文" not in prompt and "【期间队友新消息】" not in prompt


def test_unsynced_prompt_keeps_full_role_rules_and_history():
    agent = _agent(transport="external_mcp", persona_synced_at=None)
    trigger = _trigger("继续")
    context = {
        "channel_id": 7, "channel_name": "研发群", "channel_type": "group",
        "summary": {"content": "阶段摘要正文"}, "tier1": [], "tier2": [],
        "tier3": [_msg(1, 2, "队友", "队友刚才说了重要结论"), _trigger_msg("继续")],
    }
    prompt = prompting._build_prompt(agent, SimpleNamespace(id=None), trigger, context)
    assert DEFAULT_TEAM_RULES in prompt
    assert "【你的专属职责】" in prompt and "负责后端" in prompt
    assert "【频道阶段摘要】" in prompt and "阶段摘要正文" in prompt
    assert "【期间队友新消息】" in prompt and "队友刚才说了重要结论" in prompt


class _FakeDB:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1


def test_burn_persona_files_writes_persona_only(monkeypatch):
    agent = _agent()
    db = _FakeDB()
    written = []
    monkeypatch.setattr(
        workspace_service.muse_direct_client, "write_workspace_file",
        lambda agent, name, content: written.append(name),
    )
    result = workspace_service.burn_persona_files(
        db, agent, "Alice", "worker", "do work",
        backup_before_burn=False,
    )
    assert "hubctl_installed" not in result
    # Fork divergence: burn-persona still writes AGENTS.md team rules.
    assert set(written) == {"SOUL.md", "IDENTITY.md", "AGENTS.md"}
    assert db.commits == 1
