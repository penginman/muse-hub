"""Regression tests for applying one role card to several direct Muse agents."""

from app.services import muse_direct_client, workspace_service


def _payload(agent_ids: list[int]) -> dict:
    return {
        "agent_ids": agent_ids,
        "label": "代码评审官",
        "role": "worker",
        "tagline": "专注发现回归问题",
        "prompt": "你负责审查改动并给出可复现的结论。",
    }


def _direct_agent(agent_factory, **extra):
    return agent_factory(transport="muse_direct", muse_cookie="session=test-cookie", **extra)


def _stub_burn_io(monkeypatch) -> list[tuple[int, str, str]]:
    writes: list[tuple[int, str, str]] = []
    monkeypatch.setattr(muse_direct_client, "read_workspace_file", lambda agent, name: f"old {agent.id} {name}")
    monkeypatch.setattr(
        muse_direct_client, "write_workspace_file",
        lambda agent, name, content: writes.append((agent.id, name, content)) or {"ok": True},
    )
    monkeypatch.setattr(workspace_service, "_reindex_after_write", lambda agent: None)
    # Fork divergence: burn-persona no longer installs hubctl, so
    # workspace_service has no hubctl_service attribute to stub.
    monkeypatch.setattr(
        workspace_service, "hubctl_service",
        type("S", (), {"install_hubctl_to_vm": staticmethod(lambda agent: {"installed": True})}),
        raising=False,
    )
    return writes


def test_bulk_apply_role_updates_all_direct_agents(client, admin_headers, agent_factory, monkeypatch):
    first = _direct_agent(agent_factory)
    second = _direct_agent(agent_factory)
    writes = _stub_burn_io(monkeypatch)

    response = client.post("/api/role-presets/apply", headers=admin_headers, json=_payload([first["id"], second["id"]]))

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["count"] == 2
    assert set(data["applied_agent_ids"]) == {first["id"], second["id"]}
    assert any(agent_id == first["id"] and name == "SOUL.md" for agent_id, name, _ in writes)
    assert any(agent_id == second["id"] and name == "IDENTITY.md" for agent_id, name, _ in writes)
    assert client.get(f"/api/agents/{first['id']}", headers=admin_headers).json()["data"]["role"] == "worker"


def test_bulk_apply_role_rolls_back_after_partial_failure(client, admin_headers, agent_factory, monkeypatch):
    first = _direct_agent(agent_factory)
    second = _direct_agent(agent_factory)
    _stub_burn_io(monkeypatch)
    original_burn = workspace_service.burn_persona_files
    calls: list[int] = []

    def failing_burn(db, agent, *args, **kwargs):
        calls.append(agent.id)
        if agent.id == second["id"]:
            raise RuntimeError("upstream write failed")
        return original_burn(db, agent, *args, **kwargs)

    monkeypatch.setattr(workspace_service, "burn_persona_files", failing_burn)
    response = client.post("/api/role-presets/apply", headers=admin_headers, json=_payload([first["id"], second["id"]]))

    assert response.status_code == 400, response.text
    assert response.json()["detail"].startswith("批量应用失败，已回滚：")
    assert calls == [first["id"], second["id"]]
    restored = client.get(f"/api/agents/{first['id']}", headers=admin_headers).json()["data"]
    assert restored["role"] == "worker"


def test_bulk_apply_rejects_non_direct_agent(client, admin_headers, agent_factory):
    hosted = agent_factory()
    response = client.post("/api/role-presets/apply", headers=admin_headers, json=_payload([hosted["id"]]))
    assert response.status_code == 409, response.text
