"""Regression tests for hosted-agent image attachments in chat context."""

import asyncio
import uuid
from types import SimpleNamespace

import httpx

from app.services import hosted_runner


def _upload_png(client, admin_headers):
    response = client.post(
        "/api/media/upload",
        files={"file": ("photo.png", b"\x89PNG\r\n\x1a\n", "image/png")},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_hosted_build_messages_sends_trigger_image_as_data_url(client, admin_headers):
    uploaded = _upload_png(client, admin_headers)
    context = {
        "tier1": [], "tier3": [], "personal_memory": [], "trigger_message_id": 7,
        "trigger_attachments": [uploaded],
    }
    agent = SimpleNamespace(id=1, handle="bot", system_prompt="你是测试助手")
    task = SimpleNamespace(id=None, title="", instruction="这张图是什么")
    messages = hosted_runner._build_messages(agent, task, context)
    content = messages[-1]["content"]
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "这张图是什么"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_hosted_build_messages_keeps_plain_text_without_images(client):
    context = {"tier1": [], "tier3": [], "personal_memory": [], "trigger_attachments": []}
    agent = SimpleNamespace(id=1, handle="bot", system_prompt="你是测试助手")
    task = SimpleNamespace(id=None, title="", instruction="普通消息")
    messages = hosted_runner._build_messages(agent, task, context)
    assert messages[-1]["content"] == "普通消息"


def test_hosted_run_forwards_trigger_attachment_to_upstream(client, admin_headers, monkeypatch):
    handle = f"vision-{uuid.uuid4().hex[:6]}"
    agent = client.post(
        "/api/agents",
        json={"handle": handle, "display_name": "Vision", "transport": "hosted",
              "model_id": "vision-model", "llm_base_url": "https://llm.example.com/v1",
              "llm_api_key": "sk-test"},
        headers=admin_headers,
    ).json()["data"]
    channel = client.post(
        "/api/channels",
        json={"slug": f"vision-{uuid.uuid4().hex[:6]}", "name": "vision"},
        headers=admin_headers,
    ).json()["data"]
    client.post(f"/api/channels/{channel['id']}/members",
                json={"agent_id": agent["id"], "auto_reply": True}, headers=admin_headers)
    uploaded = _upload_png(client, admin_headers)
    client.post(
        f"/api/channels/{channel['id']}/messages",
        json={"content": f"@{handle} 看图", "attachment_ids": [uploaded["file_id"]]},
        headers=admin_headers,
    )
    captured = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"choices": [{"message": {"content": "OK"}}]}

    async def fake_post(self, url, **kwargs):
        captured.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    asyncio.run(hosted_runner.run_once(limit_per_agent=3))
    content = captured["json"]["messages"][-1]["content"]
    assert isinstance(content, list) and content[1]["type"] == "image_url"
