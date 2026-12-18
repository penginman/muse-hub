"""Task card #13: role presets, VM artifact safety and bulk health checks."""

import uuid
from types import SimpleNamespace

import pytest

from app.services import cloud_login_cdp, muse_direct_client


def test_role_preset_crud(client, admin_headers):
    key = f"role-{uuid.uuid4().hex[:8]}"
    created = client.post(
        "/api/role-presets", headers=admin_headers,
        json={"key": key, "label": "前端工程师", "role": "worker",
              "default_name": "Frontend", "tagline": "负责界面",
              "tags": ["vue", "ui"], "accent": "#123456", "prompt": "你负责前端"},
    )
    assert created.status_code == 201, created.text
    preset = created.json()["data"]
    assert preset["tags"] == ["vue", "ui"]
    listed = client.get("/api/role-presets", headers=admin_headers)
    assert listed.status_code == 200
    assert any(item["key"] == key for item in listed.json()["data"]["items"])
    updated = client.put(f"/api/role-presets/{preset['id']}", headers=admin_headers,
                         json={"label": "高级前端", "tags": ["vue", "ts"]})
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["label"] == "高级前端"
    assert updated.json()["data"]["tags"] == ["vue", "ts"]
    duplicate = client.post("/api/role-presets", headers=admin_headers,
                            json={"key": key, "label": "重复"})
    assert duplicate.status_code == 409
    deleted = client.delete(f"/api/role-presets/{preset['id']}", headers=admin_headers)
    assert deleted.status_code == 200


def _muse_agent(agent_factory):
    return agent_factory(transport="muse_direct", muse_cookie="session=test-cookie")


def test_vm_upload_and_delete_routes(client, admin_headers, agent_factory, monkeypatch):
    agent = _muse_agent(agent_factory)
    captured = {}

    def fake_upload(muse_agent, filename, data, subdir="your_files"):
        captured.update(filename=filename, data=data, subdir=subdir)
        return {"ok": True, "path": f"workspace/your_files/{filename}",
                "name": filename, "size": len(data)}

    def fake_delete(muse_agent, path):
        return {"ok": True, "path": path}

    monkeypatch.setattr(muse_direct_client, "upload_workspace_bytes", fake_upload)
    monkeypatch.setattr(muse_direct_client, "delete_workspace_file", fake_delete)
    response = client.post(
        f"/api/agents/{agent['id']}/vm-files/upload", headers=admin_headers,
        files={"file": ("note.txt", b"hello vm", "text/plain")},
        data={"subdir": "your_files"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["path"].endswith("note.txt")
    assert captured["data"] == b"hello vm"
    deleted = client.delete(f"/api/agents/{agent['id']}/vm-files",
                            headers=admin_headers,
                            params={"path": "workspace/your_files/note.txt"})
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["data"]["deleted"] is True


def test_delete_workspace_file_rejects_persona_and_system_paths():
    agent = SimpleNamespace()
    for path in ("workspace/SOUL.md", "workspace/.git/config", "/etc/passwd", "your_files/../x"):
        with pytest.raises(muse_direct_client.MuseDirectError):
            muse_direct_client.delete_workspace_file(agent, path)


def test_health_check_reports_results_and_refreshes_auth(client, admin_headers, agent_factory, monkeypatch):
    first = _muse_agent(agent_factory)
    second = _muse_agent(agent_factory)

    def fake_probe(agent):
        if agent.id == second["id"]:
            raise muse_direct_client.MuseAuthError("expired")
        return {"ok": True, "latency_ms": 12, "status": "ok"}

    refreshed = []

    async def fake_refresh(agent_id: int) -> bool:
        refreshed.append(agent_id)
        return True

    monkeypatch.setattr(muse_direct_client, "probe_health", fake_probe)
    monkeypatch.setattr(cloud_login_cdp, "headless_refresh", fake_refresh)
    response = client.post("/api/agents/health-check", headers=admin_headers,
                           json={"auto_refresh": True})
    assert response.status_code == 200, response.text
    rows = {row["agent_id"]: row for row in response.json()["data"]["results"]}
    assert rows[first["id"]]["ok"] is True
    assert rows[second["id"]]["status"] == "auth_expired"
    assert rows[second["id"]]["refreshed"] is True
    assert refreshed == [second["id"]]


def test_upload_workspace_bytes_rejects_persona_file():
    with pytest.raises(muse_direct_client.MuseDirectError):
        muse_direct_client.upload_workspace_bytes(SimpleNamespace(), "SOUL.md", b"hijack", "")


def test_role_preset_missing_returns_404(client, admin_headers):
    updated = client.put("/api/role-presets/999999", headers=admin_headers,
                         json={"label": "不存在"})
    assert updated.status_code == 404
    deleted = client.delete("/api/role-presets/999999", headers=admin_headers)
    assert deleted.status_code == 404


def test_vm_upload_rejects_empty_file(client, admin_headers, agent_factory):
    agent = _muse_agent(agent_factory)
    response = client.post(
        f"/api/agents/{agent['id']}/vm-files/upload", headers=admin_headers,
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert response.status_code == 400
    assert "不能为空" in response.json()["detail"]


def test_upload_persona_name_in_subdir_allowed(monkeypatch):
    """Shared-workspace snapshot MEMORY.md must not hit the persona guard."""
    from app.services.muse_direct import files as vm_files

    written = []

    class FakeGateway:
        def call_json(self, method, body=None, timeout=None):
            written.append(body["path"])
            return {"path": body["path"]}

    from contextlib import contextmanager

    @contextmanager
    def fake_session(agent, slot="approval"):
        yield FakeGateway()

    monkeypatch.setattr(vm_files, "_session", fake_session)
    result = vm_files.upload_workspace_bytes(
        SimpleNamespace(), "MEMORY.md", b"# shared\n",
        "workspace/hub-shared/channel-1")
    assert result["ok"]
    assert written == ["workspace/hub-shared/channel-1/MEMORY.md"]
    # All four shared-workspace files pass the real guard (the shipped bug
    # mocked this layer, so MEMORY.md silently never synced).
    from app.services import shared_workspace_service as sws

    for name in sws.WORKSPACE_FILES:
        vm_files.upload_workspace_bytes(
            SimpleNamespace(), name, b"x", "workspace/hub-shared/channel-1")
    assert written[1:] == [
        f"workspace/hub-shared/channel-1/{name}" for name in sws.WORKSPACE_FILES
    ]
    # VM-root and workspace-root persona files stay protected.
    for subdir in ("", "workspace"):
        with pytest.raises(vm_files.MuseDirectError):
            vm_files.upload_workspace_bytes(
                SimpleNamespace(), "MEMORY.md", b"hijack", subdir)
