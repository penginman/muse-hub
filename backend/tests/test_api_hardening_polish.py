"""Acceptance tests for API hardening and polish batches."""

import uuid

import httpx

from app.services import muse_direct_client, workspace_service


def _hosted_agent(client, admin_headers, **extra):
    handle = f"hosted-{uuid.uuid4().hex[:8]}"
    payload = {
        "handle": handle,
        "display_name": handle,
        "role": "worker",
        "system_prompt": "You are a hosted test agent.",
        "transport": "hosted",
        "model_id": "my-model",
        "capabilities": ["chat"],
    }
    payload.update(extra)
    response = client.post("/api/agents", json=payload, headers=admin_headers)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _muse_direct_agent(agent_factory):
    return agent_factory(transport="muse_direct", muse_cookie="session=test-cookie")


def _rotate_key(client, admin_headers):
    response = client.post("/api/settings/rotate-api-key", headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]["openai_api_key"]


def _fake_response(status_code=200, content="OK"):
    class Response:
        def __init__(self):
            self.status_code = status_code

        def json(self):
            return {"choices": [{"message": {"content": content}}]}

    return Response()


def test_workspace_and_burn_errors_are_redacted(client, admin_headers, agent_factory, monkeypatch):
    agent = _muse_direct_agent(agent_factory)
    error = "boom at https://internal-secret/path?token=sk-muse-secret"

    def fail_read(_agent):
        raise RuntimeError(error)

    monkeypatch.setattr(workspace_service, "read_workspace", fail_read)
    read = client.get(f"/api/agents/{agent['id']}/workspace-files", headers=admin_headers)
    assert read.status_code == 400
    assert read.json()["detail"].startswith("读取工作区失败：")
    assert "internal-secret" not in read.text and "sk-muse-secret" not in read.text

    def fail_burn(*_args, **_kwargs):
        raise RuntimeError(error)

    monkeypatch.setattr(workspace_service, "burn_persona_files", fail_burn)
    burn = client.post(
        f"/api/agents/{agent['id']}/burn-persona",
        json={"label": "Test", "role": "worker", "prompt": "prompt"},
        headers=admin_headers,
    )
    assert burn.status_code == 400
    assert burn.json()["detail"].startswith("烧录角色文件失败：")
    assert "internal-secret" not in burn.text and "Traceback" not in burn.text


def test_native_task_error_is_redacted(client, admin_headers, agent_factory, monkeypatch):
    agent = _muse_direct_agent(agent_factory)

    def fail_control(*_args, **_kwargs):
        raise RuntimeError("upstream failed at https://internal-secret/job")

    monkeypatch.setattr(muse_direct_client, "control_native_task", fail_control)
    response = client.post(
        f"/api/tasks/muse-native/{agent['id']}/job-1/pause", headers=admin_headers,
    )
    assert response.status_code == 409
    assert response.json()["detail"].startswith("操作 Meta 原生任务失败：")
    assert "internal-secret" not in response.text


def test_models_lists_configured_hosted_agents(client, admin_headers):
    token = _rotate_key(client, admin_headers)
    agent = _hosted_agent(client, admin_headers, llm_base_url="https://llm.example.com/v1")
    unconfigured = _hosted_agent(client, admin_headers)
    response = client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200, response.text
    ids = [row["id"] for row in response.json()["data"]]
    assert f"muse:{agent['handle']}" in ids
    assert f"muse:{unconfigured['handle']}" not in ids


def test_chat_completions_routes_hosted_agent_through_its_llm(
    client, admin_headers, monkeypatch,
):
    token = _rotate_key(client, admin_headers)
    agent = _hosted_agent(
        client, admin_headers, llm_base_url="https://llm.example.com/v1",
        llm_api_key="sk-agent-own", model_id="my-model",
    )
    captured = {}

    async def fake_post(_self, url, **kwargs):
        captured.update(url=url, **kwargs)
        return _fake_response(200, "来自 hosted 的回复")

    class FakeStreamResponse:
        status_code = 200

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"来自 hosted 的回复"}}]}'
            yield "data: [DONE]"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    streamed_capture = {}

    def fake_stream(_self, method, url, **kwargs):
        streamed_capture.update(method=method, url=url, **kwargs)
        return FakeStreamResponse()

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    monkeypatch.setattr(httpx.AsyncClient, "stream", fake_stream)
    payload = {
        "model": f"muse:{agent['handle']}",
        "messages": [{"role": "user", "content": "hello hosted"}],
        "temperature": 0.4,
        "max_tokens": 64,
    }
    response = client.post(
        "/v1/chat/completions", headers={"Authorization": f"Bearer {token}"}, json=payload,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == "来自 hosted 的回复"
    assert captured["url"] == "https://llm.example.com/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer sk-agent-own"
    assert captured["json"]["model"] == "my-model"
    assert captured["json"]["messages"] == payload["messages"]
    assert captured["json"]["temperature"] == 0.4
    assert captured["json"]["max_tokens"] == 64

    streamed = client.post(
        "/v1/chat/completions", headers={"Authorization": f"Bearer {token}"},
        json={**payload, "stream": True},
    )
    assert streamed.status_code == 200
    assert "data: [DONE]" in streamed.text and "来自 hosted 的回复" in streamed.text
    assert streamed_capture["json"]["stream"] is True
    assert streamed_capture["json"]["temperature"] == 0.4


def test_hosted_llm_upstream_error_is_sanitized(client, admin_headers, monkeypatch):
    token = _rotate_key(client, admin_headers)
    agent = _hosted_agent(client, admin_headers, llm_base_url="https://llm.example.com/v1")

    async def fake_post(_self, url, **kwargs):
        return _fake_response(401)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {token}"},
        json={"model": f"muse:{agent['handle']}", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 502
    assert response.json()["detail"] == "API Key 无效或余额不足 (HTTP 401)"
