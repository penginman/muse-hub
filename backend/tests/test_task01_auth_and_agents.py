"""Task card #1 acceptance tests: auth, agent registry and engineering red lines."""

import ast
import uuid
from pathlib import Path

from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.security import hash_agent_token, hash_password, verify_agent_token, verify_password
from app.models import Agent, Base, Channel, User

BACKEND_DIR = Path(__file__).resolve().parents[1]


def assert_envelope(response):
    """Assert the strict {"data": ...} / {"detail": "..."} contract."""
    body = response.json()
    assert isinstance(body, dict), body
    assert set(body) in ({"data"}, {"detail"}), body
    if "data" in body:
        return body["data"]
    assert isinstance(body["detail"], str) and body["detail"].strip(), body
    return body["detail"]


def _walk_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from _walk_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_keys(child)


def assert_no_secret_fields(payload):
    """Ensure token/password hashes never appear in response DTOs."""
    keys = set(_walk_keys(payload))
    assert "token_hash" not in keys
    assert "password_hash" not in keys


def test_health_returns_ok(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert assert_envelope(response) == {"status": "ok", "version": settings.app_version}


def test_login_success_returns_jwt_and_user(client):
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "admin-test-password"},
    )
    assert response.status_code == 200
    data = assert_envelope(response)
    assert data["token_type"] == "bearer"
    assert data["access_token"].count(".") == 2
    assert data["user"]["username"] == "admin"
    assert data["user"]["role"] == "admin"
    assert "password_hash" not in response.text


def test_login_wrong_password_returns_401(client):
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "definitely-wrong"},
    )
    assert response.status_code == 401
    assert assert_envelope(response) == "用户名或密码错误"


def test_login_unknown_user_returns_401(client):
    response = client.post(
        "/api/auth/login",
        json={"username": "ghost", "password": "whatever-password"},
    )
    assert response.status_code == 401
    assert assert_envelope(response) == "用户名或密码错误"


def test_agents_without_token_returns_401(client):
    response = client.get("/api/agents")
    assert response.status_code == 401
    assert_envelope(response)
    assert response.headers.get("www-authenticate") == "Bearer"


def test_agents_with_invalid_token_returns_401(client):
    response = client.get("/api/agents", headers={"Authorization": "Bearer not-a-jwt"})
    assert response.status_code == 401
    assert_envelope(response)


def test_auth_me_returns_current_user(client, admin_headers):
    response = client.get("/api/auth/me", headers=admin_headers)
    assert response.status_code == 200
    data = assert_envelope(response)
    assert data["username"] == "admin"
    assert data["role"] == "admin"
    assert "password_hash" not in response.text


def test_create_agent_returns_plaintext_token_once(client, admin_headers, agent_factory):
    created = agent_factory(handle=f"scout-{uuid.uuid4().hex[:6]}")
    assert created["agent_token"].startswith("hubagt_")
    assert created["agent_token"] in created["bootstrap_snippet"]
    assert created["status"] == "pending_handshake"
    assert created["capabilities"] == ["chat", "coding"]
    assert_no_secret_fields(created)
    with SessionLocal() as db:
        stored = db.scalar(select(Agent).where(Agent.handle == created["handle"]))
        assert stored is not None
        assert stored.token_hash == hash_agent_token(created["agent_token"])
    assert "token_hash" not in client.get("/api/agents", headers=admin_headers).text


def test_create_agent_duplicate_handle_returns_409(client, admin_headers, agent_factory):
    created = agent_factory()
    response = client.post(
        "/api/agents",
        json={"handle": created["handle"], "display_name": "Duplicate"},
        headers=admin_headers,
    )
    assert response.status_code == 409
    assert_envelope(response)


def test_create_agent_invalid_handle_returns_422(client, admin_headers):
    response = client.post(
        "/api/agents",
        json={"handle": "Bad Handle", "display_name": "Invalid"},
        headers=admin_headers,
    )
    assert response.status_code == 422
    detail = assert_envelope(response)
    assert "handle" in detail


def test_list_agents_paginates_and_hides_secrets(client, admin_headers, agent_factory):
    for _ in range(3):
        agent_factory()
    response = client.get("/api/agents?page=1&page_size=2", headers=admin_headers)
    assert response.status_code == 200
    data = assert_envelope(response)
    assert set(data) == {"items", "total", "page", "page_size"}
    assert data["page"] == 1 and data["page_size"] == 2
    assert len(data["items"]) == 2
    assert data["total"] >= 3
    assert "token_hash" not in response.text
    assert "agent_token" not in response.text
    assert_no_secret_fields(data)


def test_list_agents_rejects_page_size_over_100(client, admin_headers):
    response = client.get("/api/agents?page_size=101", headers=admin_headers)
    assert response.status_code == 422
    detail = assert_envelope(response)
    assert "page_size" in detail


def test_get_agent_detail(client, admin_headers, agent_factory):
    created = agent_factory()
    response = client.get(f"/api/agents/{created['id']}", headers=admin_headers)
    assert response.status_code == 200
    data = assert_envelope(response)
    assert data["id"] == created["id"]
    assert_no_secret_fields(data)


def test_patch_agent_updates_fields(client, admin_headers, agent_factory):
    created = agent_factory()
    response = client.patch(
        f"/api/agents/{created['id']}",
        json={
            "display_name": "Updated Agent",
            "role": "reviewer",
            "system_prompt": "Review everything.",
            "model_id": "model-x",
            "capabilities": ["review"],
        },
        headers=admin_headers,
    )
    assert response.status_code == 200
    data = assert_envelope(response)
    assert data["display_name"] == "Updated Agent"
    assert data["role"] == "reviewer"
    assert data["system_prompt"] == "Review everything."
    assert data["model_id"] == "model-x"
    assert data["capabilities"] == ["review"]


def test_rotate_token_replaces_stored_hash(client, admin_headers, agent_factory):
    created = agent_factory()
    response = client.post(
        f"/api/agents/{created['id']}/rotate-token", headers=admin_headers
    )
    assert response.status_code == 200
    data = assert_envelope(response)
    new_token = data["agent_token"]
    assert new_token.startswith("hubagt_")
    assert new_token != created["agent_token"]
    assert "token_hash" not in response.text
    with SessionLocal() as db:
        stored = db.get(Agent, created["id"])
        assert stored is not None
        assert stored.token_hash == hash_agent_token(new_token)
        assert verify_agent_token(new_token, stored.token_hash)
        assert not verify_agent_token(created["agent_token"], stored.token_hash)


def test_delete_agent_removes_it(client, admin_headers, agent_factory):
    created = agent_factory()
    response = client.delete(f"/api/agents/{created['id']}", headers=admin_headers)
    assert response.status_code == 200
    assert assert_envelope(response) == {"id": created["id"], "deleted": True}
    missing = client.get(f"/api/agents/{created['id']}", headers=admin_headers)
    assert missing.status_code == 404
    assert_envelope(missing)


def test_member_cannot_manage_agents(client):
    username = f"member-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(User(username=username, password_hash=hash_password("member-password"), role="member"))
        db.commit()
    login = client.post(
        "/api/auth/login", json={"username": username, "password": "member-password"}
    )
    headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
    assert client.get("/api/agents", headers=headers).status_code == 403
    response = client.post(
        "/api/agents", json={"handle": "forbidden-one", "display_name": "No"}, headers=headers
    )
    assert response.status_code == 403
    assert_envelope(response)


def test_startup_bootstraps_admin_and_general_channel(client):
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        general = db.scalar(select(Channel).where(Channel.slug == "general"))
        assert admin is not None and admin.role == "admin"
        assert admin.password_hash != "admin-test-password"
        assert verify_password("admin-test-password", admin.password_hash)
        assert general is not None and general.name == "#general"


def test_all_core_tables_are_registered():
    expected = {
        "users",
        "agents",
        "channels",
        "channel_members",
        "messages",
        "tasks",
        "agent_runs",
        "agent_run_steps",
        "agent_run_events",
        "context_items",
        "routing_decisions",
        "interaction_requests",
        "task_events",
        "personal_memories",
        "threads",
        "agent_session_bindings",
        "admin_mention_reads",
        "agent_api_tokens",
        "global_rules",
    }
    assert set(Base.metadata.tables) == expected


def test_unknown_route_uses_detail_envelope(client):
    response = client.get("/api/not-found")
    assert response.status_code == 404
    assert assert_envelope(response) == "Not Found"


def test_every_app_function_is_at_most_80_lines():
    offenders = []
    for path in sorted((BACKEND_DIR / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                length = node.end_lineno - node.lineno + 1
                if length > 80:
                    offenders.append(f"{path.name}:{node.name}={length}")
    assert not offenders, offenders


def test_sqlite_uses_wal_and_foreign_keys():
    from app.core.db import engine

    with engine.connect() as connection:
        journal_mode = connection.exec_driver_sql("PRAGMA journal_mode").scalar()
        foreign_keys = connection.exec_driver_sql("PRAGMA foreign_keys").scalar()
    assert str(journal_mode).lower() == "wal"
    assert int(foreign_keys) == 1
