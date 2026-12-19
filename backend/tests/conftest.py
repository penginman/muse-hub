"""Shared pytest fixtures for the Muse Hub backend test suite."""

import os
import tempfile
import uuid
from pathlib import Path

TEST_DB_PATH = Path(tempfile.gettempdir()) / f"muse_test_{uuid.uuid4().hex}.db"

os.environ["ENVIRONMENT"] = "test"
os.environ["JWT_SECRET"] = "test-jwt-secret-0123456789abcdef"
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-test-password"
os.environ["DB_PATH"] = str(TEST_DB_PATH)
os.environ["PUBLIC_BASE_URL"] = "http://testserver"
os.environ["ENABLE_HOSTED_RUNNER"] = "false"
os.environ["ENABLE_MUSE_DIRECT_RUNNER"] = "false"
os.environ["ENABLE_SCHEDULER"] = "false"
os.environ["ENABLE_QUOTA_REFRESH"] = "false"
os.environ["ENABLE_BACKUP"] = "false"

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="session")
def client():
    """Start the real application (lifespan included) against a temp SQLite file."""
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client
    from app.core.db import engine

    engine.dispose()
    for suffix in ("", "-wal", "-shm"):
        Path(f"{TEST_DB_PATH}{suffix}").unlink(missing_ok=True)


@pytest.fixture(scope="session")
def admin_headers(client):
    """Authenticate as the bootstrapped default admin."""
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "admin-test-password"},
    )
    assert response.status_code == 200, response.text
    token = response.json()["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def agent_factory(client, admin_headers):
    """Create unique agents on demand through the public API."""

    def create(**overrides):
        handle = overrides.pop("handle", f"agent-{uuid.uuid4().hex[:8]}")
        payload = {
            "handle": handle,
            "display_name": overrides.pop("display_name", handle.title()),
            "role": "worker",
            "system_prompt": "You are a test agent.",
            "transport": "external_mcp",
            "model_id": "test-model",
            "capabilities": ["chat", "coding"],
        }
        payload.update(overrides)
        response = client.post("/api/agents", json=payload, headers=admin_headers)
        assert response.status_code == 201, response.text
        return response.json()["data"]

    return create
