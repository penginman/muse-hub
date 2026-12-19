"""Three-layer rules: baseline / global DB row / project RULES.md (#18)."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.exceptions import ConflictError
from app.models import Agent, Channel, GlobalRules
from app.services import (
    agent_api_service, hosted_runner, rules_service,
    shared_workspace_service as sws,
)
from app.services.muse_direct_runtime import prompting, runs
from tests.test_task_ticket import _setup


@pytest.fixture()
def workspace_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "shared_workspace_dir", str(tmp_path / "shared"))
    return tmp_path / "shared"


@pytest.fixture()
def restore_global_rules(client, admin_headers):
    """Global rules are a shared singleton; always put the original back."""
    original = client.get(
        "/api/overview/global-rules", headers=admin_headers).json()["data"]["content"]
    yield original
    client.put("/api/overview/global-rules", headers=admin_headers,
               json={"content": original})


def _token(agent_id):
    with SessionLocal() as db:
        token, _row = agent_api_service.rotate_token(db, db.get(Agent, agent_id))
    return {"Authorization": f"Bearer {token}"}


def test_default_layers_content_and_order():
    layers = rules_service.default_layers(project="项目专属规则甲")
    assert "安全红线" in layers["system"]
    assert "敏感凭证零复述" in layers["system"]
    assert "没被 @ 不回复" in layers["system"]
    global_rules = layers["global"]
    assert "只有需行动/被提问者回文字，其余表情示意" in global_rules
    assert "职位分工" in global_rules and "主管负责拆分/派发任务" in global_rules
    assert "@习惯" in global_rules and "@admin" in global_rules
    assert "首选接口" in global_rules and "标记备用" in global_rules
    assert "任务完成 #单号" in global_rules
    # Avatar rule teaches the API first, marker only as fallback (#28).
    assert "POST /api/agent-api/avatar" in global_rules
    assert global_rules.index("POST /api/agent-api/avatar") < global_rules.index(
        "【设置头像】")
    assert "接口不可用时才用标记备用" in global_rules
    composed = rules_service.compose_rules(layers)
    assert composed.index("系统底线") < composed.index("全局规则") < composed.index("项目专属规则甲")
    # Baseline is not part of the editable global layer.
    assert "【系统底线（代码内，不可改）】" not in global_rules


def test_admin_global_rules_contract(client, admin_headers, restore_global_rules):
    anon = client.get("/api/overview/global-rules")
    assert anon.status_code == 401
    data = client.get(
        "/api/overview/global-rules", headers=admin_headers).json()["data"]
    assert data["content"] == restore_global_rules
    assert "安全红线" in data["system_baseline"]
    assert set(data["fingerprints"]) == {"system", "global", "project"}
    assert data["max_length"] == rules_service.MAX_GLOBAL_RULES_CHARS

    updated = client.put(
        "/api/overview/global-rules", headers=admin_headers,
        json={"content": "管理员新全局规则"})
    assert updated.status_code == 200, updated.text
    body = updated.json()["data"]
    assert body["content"] == "管理员新全局规则"
    assert body["updated_by"].startswith("admin:")
    assert body["fingerprints"]["global"] != data["fingerprints"]["global"]
    assert body["fingerprints"]["system"] == data["fingerprints"]["system"]

    empty = client.put("/api/overview/global-rules", headers=admin_headers,
                       json={"content": "   "})
    assert empty.status_code == 422
    too_long = client.put(
        "/api/overview/global-rules", headers=admin_headers,
        json={"content": "x" * (rules_service.MAX_GLOBAL_RULES_CHARS + 1)})
    assert too_long.status_code == 422


def test_supervisor_writes_global_rules_member_refused(
    client, admin_headers, agent_factory, restore_global_rules
):
    boss, worker, _channel = _setup(client, admin_headers, agent_factory)
    boss_auth, worker_auth = _token(boss["id"]), _token(worker["id"])
    # Default whitelist: rules.write on for supervisor, off for member.
    for agent, expected in ((boss, True), (worker, False)):
        panel = client.get(f"/api/agents/{agent['id']}/api-access",
                           headers=admin_headers).json()["data"]
        assert panel["permissions"]["rules.write"] is expected

    denied = client.put("/api/agent-api/rules", headers=worker_auth,
                        json={"content": "成员越权改规则"})
    assert denied.status_code == 403, denied.text
    assert client.get("/api/agent-api/rules", headers=worker_auth).status_code == 403

    read = client.get("/api/agent-api/rules", headers=boss_auth)
    assert read.status_code == 200, read.text
    written = client.put("/api/agent-api/rules", headers=boss_auth,
                         json={"content": "主管总结的通用规则"})
    assert written.status_code == 200, written.text
    assert written.json()["data"]["updated_by"] == f"agent:{boss['handle']}"
    assert client.get(
        "/api/overview/global-rules", headers=admin_headers
    ).json()["data"]["content"] == "主管总结的通用规则"

    # Even if admin grants a member rules.write, identity still blocks them.
    client.put(f"/api/agents/{worker['id']}/api-access/permissions",
               headers=admin_headers, json={"key": "rules.write", "enabled": True})
    still_denied = client.put("/api/agent-api/rules", headers=worker_auth,
                              json={"content": "成员仍越权"})
    assert still_denied.status_code == 403
    client.put(f"/api/agents/{worker['id']}/api-access/permissions",
               headers=admin_headers, json={"key": "rules.write", "enabled": False})


def test_legacy_token_rules_write_defaults_by_role(
    client, admin_headers, agent_factory, restore_global_rules
):
    boss, worker, _channel = _setup(client, admin_headers, agent_factory)
    boss_auth, worker_auth = _token(boss["id"]), _token(worker["id"])
    with SessionLocal() as db:  # simulate pre-#18 stored permissions
        for agent in (boss, worker):
            row = agent_api_service.get_token_row(db, agent["id"])
            stored = json.loads(row.permissions_json)
            stored.pop("rules.write", None)
            row.permissions_json = json.dumps(stored)
        db.commit()
    panel = client.get(f"/api/agents/{boss['id']}/api-access",
                       headers=admin_headers).json()["data"]
    assert panel["permissions"]["rules.write"] is True
    assert client.get("/api/agent-api/rules", headers=boss_auth).status_code == 200
    assert client.get("/api/agent-api/rules", headers=worker_auth).status_code == 403
    # Missing scope stays unstored and follows the role dynamically,
    # so a later promotion/demotion needs no rotate or toggle.
    with SessionLocal() as db:
        boss_row = agent_api_service.get_token_row(db, boss["id"])
        assert "rules.write" not in json.loads(boss_row.permissions_json)


def test_project_rules_md_supervisor_single_writer(
    client, admin_headers, agent_factory, workspace_dir, monkeypatch
):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    data = client.get(f"/api/channels/{channel['id']}/shared-workspace",
                      headers=admin_headers).json()["data"]
    assert [f["name"] for f in data["files"]] == list(sws.WORKSPACE_FILES)
    assert data["files"][-1]["name"] == "RULES.md"
    with SessionLocal() as db:
        ch = db.get(Channel, channel["id"])
        # Seed placeholder counts as "no project rules" for injection.
        assert rules_service.project_rules(db, ch) == ""

    edited = {name: f"# {name}\n".encode() for name in sws.WORKSPACE_FILES}
    edited["RULES.md"] = "# 项目规则\n\n本频道只用中文汇报。\n".encode()
    monkeypatch.setattr(
        sws.muse_direct_client, "download_vm_file",
        lambda agent, path: edited[path.rsplit("/", 1)[-1]])
    with SessionLocal() as db:
        ch = db.get(Channel, channel["id"])
        member_result = sws.pull_from_vm(db, db.get(Agent, worker["id"]), ch)
        assert member_result["skipped"] is True
        assert rules_service.project_rules(db, ch) == ""
        boss_result = sws.pull_from_vm(db, db.get(Agent, boss["id"]), ch)
        assert boss_result["ok"] and boss_result["changed"]
        assert "本频道只用中文汇报" in rules_service.project_rules(db, ch)
        layers = rules_service.prompt_layers(db, ch)
        assert "本频道只用中文汇报" in layers["project"]
        assert layers["system"] == rules_service.SYSTEM_BASELINE_RULES


def _agent(synced=False):
    return SimpleNamespace(
        id=1, handle="alice", display_name="Alice", role="worker",
        system_prompt="负责后端", transport="external_mcp",
        persona_synced_at=datetime.now(timezone.utc) if synced else None)


def _context(global_rules="全局甲", project="项目甲"):
    return {
        "channel_id": 7, "channel_name": "研发群", "channel_type": "group",
        "summary": {"content": "摘要"}, "tier1": [], "tier2": [], "tier3": [],
        "personal_memory": [],
        "rules": {"system": "系统甲", "global": global_rules, "project": project},
    }


def test_layered_fingerprint_only_changed_layer_resent():
    agent = _agent()
    trigger = SimpleNamespace(id=99, content="在吗", sender_name="admin", channel_id=7)
    task = SimpleNamespace(id=None)
    first = prompting._bootstrap_hash(agent, _context(), "@alice")
    second = prompting._bootstrap_hash(agent, _context(global_rules="全局乙"), "@alice")
    assert len(first.split(":")) == 5
    assert rules_service.changed_rule_layers(first, second) == ("global",)
    third = prompting._bootstrap_hash(agent, _context(project="项目乙"), "@alice")
    assert rules_service.changed_rule_layers(first, third) == ("project",)
    assert rules_service.changed_rule_layers("legacy:hash", first) == rules_service.RULE_LAYERS

    update = prompting._build_prompt(
        agent, task, trigger, _context(global_rules="全局乙"),
        bootstrap_level="rules", rules_layers=("global",))
    assert "全局乙" in update and "系统甲" not in update and "项目甲" not in update
    assert "守则更新" in update

    full = prompting._build_prompt(agent, task, trigger, _context(), bootstrap_level="full")
    assert full.index("系统甲") < full.index("全局甲") < full.index("项目甲")

    cleared = prompting._build_prompt(
        agent, task, trigger, _context(project=""),
        bootstrap_level="rules", rules_layers=("project",))
    assert "暂无项目规则" in cleared and "全局甲" not in cleared


def test_bootstrap_plan_levels_and_synced_trust(monkeypatch):
    agent = _agent(synced=True)
    run = SimpleNamespace(channel_id=7)
    context = _context()
    current = prompting._bootstrap_hash(agent, context, "@alice")
    changed_global = prompting._bootstrap_hash(
        agent, _context(global_rules="全局乙"), "@alice")

    def plan(previous, session="sess-1", who=None):
        binding = None if previous is None else SimpleNamespace(
            prompt_session_id=session, prompt_context_hash=previous)
        monkeypatch.setattr(
            runs.session_binding_service, "get_binding",
            lambda *args: binding)
        return runs._bootstrap_level(
            None, run, who or agent, "sess-1", changed_global, ("channel", 7))

    assert plan(current) == ("rules", ("global",))
    assert plan(changed_global) == ("none", ())
    assert plan("legacy:hash") == ("full", rules_service.RULE_LAYERS)
    # Synced persona files carry baseline+global, never the channel
    # project layer: a first-seen session gets at least project.
    assert plan(None) == ("full", ("project",))
    # Same for a fresh session whose predecessor saw identical rules.
    assert plan(changed_global, session="sess-old") == ("full", ("project",))
    assert plan(None, who=_agent(synced=False)) == ("full", rules_service.RULE_LAYERS)


def test_hosted_system_prompt_carries_three_layers():
    agent = SimpleNamespace(handle="boss", system_prompt="", model_id="mock")
    text = hosted_runner._system_prompt(agent, {"rules": {
        "system": "系统甲", "global": "全局甲", "project": "项目甲"}})
    assert text.index("系统甲") < text.index("全局甲") < text.index("项目甲")
    default = hosted_runner._system_prompt(agent, {})
    assert "只有需行动/被提问者回文字" in default and "安全红线" in default


def test_frontend_version_contract_and_409(client, admin_headers, restore_global_rules):
    """Merged editor (#19) speaks GET/PUT /api/rules/global with version."""
    assert client.get("/api/rules/global").status_code == 401
    data = client.get("/api/rules/global", headers=admin_headers).json()["data"]
    assert data["content"] == restore_global_rules
    assert isinstance(data["version"], int) and data["version"] >= 1
    stale = client.put("/api/rules/global", headers=admin_headers,
                       json={"content": "过期编辑", "version": data["version"] + 99})
    assert stale.status_code == 409, stale.text
    saved = client.put("/api/rules/global", headers=admin_headers,
                       json={"content": "编辑器保存的规则", "version": data["version"]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["version"] == data["version"] + 1
    assert saved.json()["data"]["content"] == "编辑器保存的规则"


def test_seed_row_is_committed_on_first_read(restore_global_rules):
    """The seed must survive the reading session closing without a commit."""
    with SessionLocal() as db:
        row = db.get(GlobalRules, 1)
        if row is not None:
            db.delete(row)
            db.commit()
    with SessionLocal() as db:  # read-only session: no explicit commit
        seeded = rules_service.get_global_rules(db)
        assert seeded.content == rules_service.DEFAULT_GLOBAL_RULES
    with SessionLocal() as db:
        row = db.get(GlobalRules, 1)
        assert row is not None
        assert row.content == rules_service.DEFAULT_GLOBAL_RULES
        assert row.version == 1


def test_version_guard_is_atomic_against_concurrent_save(restore_global_rules):
    """A session holding a stale snapshot loses with 409, never overwrites."""
    with SessionLocal() as stale_db, SessionLocal() as winner_db:
        stale_version = rules_service.get_global_rules(stale_db).version
        winner = rules_service.update_global_rules(
            winner_db, "并发先保存的规则", "admin:test",
            expected_version=stale_version)
        assert winner.version == stale_version + 1
        with pytest.raises(ConflictError):
            rules_service.update_global_rules(
                stale_db, "过期会话的覆盖", "admin:test",
                expected_version=stale_version)
    with SessionLocal() as db:
        row = rules_service.get_global_rules(db)
        assert row.content == "并发先保存的规则"
        assert row.version == stale_version + 1
