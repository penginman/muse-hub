"""Shared workspace must sync files even when the server has no git."""

import uuid

import pytest

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Agent, Channel
from app.services import shared_workspace_service as sws


@pytest.fixture()
def workspace_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "shared_workspace_dir", str(tmp_path / "shared"))
    monkeypatch.setattr(sws, "_git_missing", False)
    yield tmp_path / "shared"
    sws._git_missing = False


def _channel(client, headers, supervisor):
    slug = f"wg-{uuid.uuid4().hex[:8]}"
    channel = client.post(
        "/api/channels", json={"slug": slug, "name": "无 git 群"}, headers=headers
    ).json()["data"]
    response = client.post(
        f"/api/channels/{channel['id']}/members",
        json={"agent_id": supervisor["id"], "auto_reply": True,
              "channel_role": "supervisor"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return channel


def test_missing_git_degrades_to_file_only_sync(
    client, admin_headers, agent_factory, workspace_dir, monkeypatch
):
    boss = agent_factory(handle=f"boss-{uuid.uuid4().hex[:6]}")
    channel = _channel(client, admin_headers, boss)
    # Simulate the deployed image without git, incl. a stale failure state.
    sws.record_sync(
        channel["id"], ok=False,
        error="[Errno 2] No such file or directory: 'git'",
    )
    monkeypatch.setattr(sws.shutil, "which", lambda _name: None)

    data = client.get(
        f"/api/channels/{channel['id']}/shared-workspace", headers=admin_headers
    ).json()["data"]
    assert [f["name"] for f in data["files"]] == list(sws.WORKSPACE_FILES)
    assert all(f["content"] for f in data["files"])
    assert data["sync"]["status"] == "ok"
    assert data["sync"]["error"] is None
    assert "无版本历史" in data["sync"]["note"]
    assert not (sws.channel_dir(channel["id"]) / ".git").exists()

    uploads = []
    monkeypatch.setattr(
        sws.muse_direct_client, "upload_workspace_bytes",
        lambda _agent, name, payload, subdir: uploads.append((name, payload)),
    )
    with SessionLocal() as db:
        agent = db.get(Agent, boss["id"])
        ch = db.get(Channel, channel["id"])
        result = sws.sync_to_vm(db, agent, ch)
        assert result["ok"] and len(uploads) == len(sws.WORKSPACE_FILES)
        assert result["sync"]["status"] == "ok"
        assert result["sync"]["error"] is None
        assert result["sync"]["last_synced_at"]
        assert "无版本历史" in result["sync"]["note"]

        monkeypatch.setattr(
            sws.muse_direct_client, "download_vm_file",
            lambda _agent, path: (
                "# 主管在无 git 时改的状态\n".encode()
                if path.endswith("STATUS.md")
                else (sws.channel_dir(channel["id"]) / path.rsplit("/", 1)[-1]).read_bytes()
            ),
        )
        pulled = sws.pull_from_vm(db, agent, ch)
        assert pulled["ok"] and pulled["changed"]
        assert pulled["sync"]["status"] == "ok"
        assert pulled["sync"]["error"] is None
    status = (sws.channel_dir(channel["id"]) / "STATUS.md").read_text(encoding="utf-8")
    assert "无 git 时改的状态" in status


def test_git_binary_vanishing_mid_commit_degrades(
    client, admin_headers, agent_factory, workspace_dir, monkeypatch
):
    boss = agent_factory(handle=f"boss-{uuid.uuid4().hex[:6]}")
    channel = _channel(client, admin_headers, boss)
    monkeypatch.setattr(sws.shutil, "which", lambda _name: "/usr/bin/git")

    def _raise_missing(*_args, **_kwargs):
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.setattr(sws.subprocess, "run", _raise_missing)
    with SessionLocal() as db:
        directory = sws.ensure_workspace(db, db.get(Channel, channel["id"]))
    assert all((directory / name).exists() for name in sws.WORKSPACE_FILES)
    assert sws.git_history_available() is False
    state = sws.record_sync(channel["id"], ok=True)
    assert state["status"] == "ok" and state["error"] is None
    assert "无版本历史" in state["note"]
