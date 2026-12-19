"""Tests for extended VM workspace editing and folders."""

import contextlib
import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.db import SessionLocal
from app.core.exceptions import register_exception_handlers
from app.core.security import hash_password
from app.models import User
from app.services import workspace_ext_service
from app.services.muse_direct import fs_ops_ext


class V16FakeGateway:
    """Gateway double keyed by method and by fs.stat path."""

    def __init__(self, json_by_method=None, stat_by_path=None, raw=b""):
        self.calls: list[tuple[str, dict]] = []
        self.json_by_method = json_by_method or {}
        self.stat_by_path = stat_by_path or {}
        self.raw = raw

    def _record(self, method, path_params, body, query):
        self.calls.append((method, {"path_params": path_params or {}, "body": body or {}, "query": query or {}}))

    def call_json(self, method, path_params=None, body=None, query=None, timeout=None):
        self._record(method, path_params, body, query)
        if method == "fs.stat":
            value = self.stat_by_path.get((body or {}).get("path"), {})
        else:
            value = self.json_by_method.get(method, {})
        if isinstance(value, Exception):
            raise value
        return value

    def request(self, method, path_params=None, body=None, query=None, timeout=None):
        self._record(method, path_params, body, query)
        value = self.json_by_method.get(method, self.raw)
        if isinstance(value, Exception):
            raise value
        return value


@contextlib.contextmanager
def v16_session(gateway):
    yield gateway


@pytest.fixture()
def v16_app_client(client, admin_headers):
    """Mount only Subagent B's router on a local app against the shared test DB."""
    app = FastAPI()
    register_exception_handlers(app)
    from app.routes import workspace_ext as routes

    app.include_router(routes.router)
    with TestClient(app) as local_client:
        yield local_client


@pytest.fixture()
def v16_agent(agent_factory):
    return agent_factory(transport="muse_direct", muse_cookie="hatch_sess=fake-cookie-123")


def _patch_gateway(monkeypatch, gateway):
    monkeypatch.setattr(fs_ops_ext, "_session", lambda *_args, **_kwargs: v16_session(gateway))


def _member_headers(client):
    username = f"member-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(User(username=username, password_hash=hash_password("member-password"), role="member"))
        db.commit()
    login = client.post("/api/auth/login", json={"username": username, "password": "member-password"})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['data']['access_token']}"}


@pytest.mark.parametrize("bad_path", ["../etc/passwd", "/etc/passwd", ".hub/config.json", "a\x00b"])
def test_v16_read_rejects_traversal_and_hidden_paths(
    v16_app_client, v16_agent, admin_headers, monkeypatch, bad_path
):
    gateway = V16FakeGateway()
    _patch_gateway(monkeypatch, gateway)
    response = v16_app_client.get(
        f"/api/agents/{v16_agent['id']}/vm-files/read",
        params={"path": bad_path},
        headers=admin_headers,
    )
    assert response.status_code == 400, response.text
    assert gateway.calls == []


def test_v16_read_rejects_file_over_512kb(v16_app_client, v16_agent, admin_headers, monkeypatch):
    gateway = V16FakeGateway(stat_by_path={"your_files/big.log": {"size": 512 * 1024 + 1, "type": "file"}})
    _patch_gateway(monkeypatch, gateway)
    response = v16_app_client.get(
        f"/api/agents/{v16_agent['id']}/vm-files/read",
        params={"path": "your_files/big.log"},
        headers=admin_headers,
    )
    assert response.status_code == 413, response.text
    assert "512" in response.json()["detail"]


def test_v16_read_binary_returns_flag_without_crashing(
    v16_app_client, v16_agent, admin_headers, monkeypatch
):
    gateway = V16FakeGateway(
        json_by_method={"fs.read": {"content": b"\x89PNG\x00binary"}},
        stat_by_path={"your_files/a.png": {"size": 10, "type": "file"}},
    )
    _patch_gateway(monkeypatch, gateway)
    response = v16_app_client.get(
        f"/api/agents/{v16_agent['id']}/vm-files/read",
        params={"path": "your_files/a.png"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["is_binary"] is True
    assert data["content"] == ""


def test_v16_read_text_normalizes_path(v16_app_client, v16_agent, admin_headers, monkeypatch):
    gateway = V16FakeGateway(
        json_by_method={"fs.read": {"content": "你好，Muse"}},
        stat_by_path={"your_files/notes.txt": {"size": 12, "type": "file"}},
    )
    _patch_gateway(monkeypatch, gateway)
    response = v16_app_client.get(
        f"/api/agents/{v16_agent['id']}/vm-files/read",
        params={"path": "your_files/./notes.txt"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["content"] == "你好，Muse"
    assert gateway.calls[0][1]["body"] == {"path": "your_files/notes.txt"}
    assert gateway.calls[1][1]["body"] == {"path": "your_files/notes.txt"}


def test_v16_mkdir_passes_normalized_path(v16_app_client, v16_agent, admin_headers, monkeypatch):
    gateway = V16FakeGateway(json_by_method={"fs.mkdir": {"path": "your_files/资料/新目录"}})
    _patch_gateway(monkeypatch, gateway)
    response = v16_app_client.post(
        f"/api/agents/{v16_agent['id']}/vm-files/mkdir",
        json={"path": "your_files/资料/./新目录"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["path"] == "your_files/资料/新目录"
    method, call = gateway.calls[0]
    assert method == "fs.mkdir"
    assert call["body"] == {"path": "your_files/资料/新目录"}


def test_v16_rename_passes_src_and_dst(v16_app_client, v16_agent, admin_headers, monkeypatch):
    gateway = V16FakeGateway(json_by_method={"fs.rename": {"src": "your_files/a.txt", "dst": "your_files/b.txt"}})
    _patch_gateway(monkeypatch, gateway)
    url = f"/api/agents/{v16_agent['id']}/vm-files/rename"

    response = v16_app_client.post(
        url,
        json={"src_path": "your_files/./a.txt", "dst_path": "your_files/b.txt"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    method, call = gateway.calls[0]
    assert method == "fs.rename"
    assert call["body"] == {"src": "your_files/a.txt", "dst": "your_files/b.txt"}

    blocked = v16_app_client.post(
        url, json={"src_path": "your_files/a.txt", "dst_path": "../escape.txt"}, headers=admin_headers
    )
    assert blocked.status_code == 400
    assert len(gateway.calls) == 1


def test_v16_write_saves_text_and_rejects_persona(
    v16_app_client, v16_agent, admin_headers, monkeypatch
):
    gateway = V16FakeGateway(json_by_method={"fs.write": {"path": "your_files/note.md"}})
    _patch_gateway(monkeypatch, gateway)
    url = f"/api/agents/{v16_agent['id']}/vm-files/write"

    response = v16_app_client.put(
        url, json={"path": "your_files/note.md", "content": "你好世界"}, headers=admin_headers
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["size"] == len("你好世界".encode("utf-8"))
    assert data["saved"] is True
    method, call = gateway.calls[0]
    assert method == "fs.write"
    assert call["body"]["path"] == "your_files/note.md"
    assert call["body"]["text"] == "你好世界"

    blocked = v16_app_client.put(url, json={"path": "SOUL.md", "content": "x"}, headers=admin_headers)
    assert blocked.status_code == 400
    assert "灵魂" in blocked.json()["detail"]
    assert len(gateway.calls) == 1


def test_v16_all_routes_require_admin(v16_app_client, v16_agent, client):
    agent_id = v16_agent["id"]
    cases = [
        ("get", f"/api/agents/{agent_id}/vm-files/read", {"params": {"path": "your_files/a.txt"}}),
        ("put", f"/api/agents/{agent_id}/vm-files/write", {"json": {"path": "your_files/a.txt", "content": "x"}}),
        ("post", f"/api/agents/{agent_id}/vm-files/mkdir", {"json": {"path": "your_files/dir"}}),
        ("post", f"/api/agents/{agent_id}/vm-files/rename", {"json": {"src_path": "your_files/a", "dst_path": "your_files/b"}}),
    ]
    member_headers = _member_headers(client)
    for method, url, kwargs in cases:
        anonymous = getattr(v16_app_client, method)(url, **kwargs)
        assert anonymous.status_code == 401, f"{url}: {anonymous.text}"
        forbidden = getattr(v16_app_client, method)(url, headers=member_headers, **kwargs)
        assert forbidden.status_code == 403, f"{url}: {forbidden.text}"


def test_v16_export_directory_returns_zip_attachment(
    v16_app_client, v16_agent, admin_headers, monkeypatch
):
    gateway = V16FakeGateway(json_by_method={"fs.export": b"PK\x03\x04zip-bytes"})
    _patch_gateway(monkeypatch, gateway)
    response = v16_app_client.get(
        f"/api/agents/{v16_agent['id']}/vm-files/export",
        params={"path": "your_files/reports"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert response.content == b"PK\x03\x04zip-bytes"
    assert response.headers["content-type"] == "application/zip"
    assert "attachment" in response.headers["content-disposition"]
    assert "reports.zip" in response.headers["content-disposition"]
    assert gateway.calls[0][0] == "fs.export"
    assert gateway.calls[0][1]["body"] == {"path": "your_files/reports"}


def test_v16_export_falls_back_to_raw_for_single_file(
    v16_app_client, v16_agent, admin_headers, monkeypatch
):
    gateway = V16FakeGateway(
        json_by_method={"fs.export": RuntimeError("unsupported"), "fs.raw": b"file-bytes"}
    )
    _patch_gateway(monkeypatch, gateway)
    response = v16_app_client.get(
        f"/api/agents/{v16_agent['id']}/vm-files/export",
        params={"path": "your_files/note.txt"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert response.content == b"file-bytes"
    assert "attachment" in response.headers["content-disposition"]
    assert "note.txt" in response.headers["content-disposition"]
