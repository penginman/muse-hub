"""Phase 1: hosted OpenAI-compatible streaming and parameter passthrough."""

import asyncio
import json
from types import SimpleNamespace

import httpx

from app.routes import openai_compat


class _FakeStreamResponse:
    status_code = 200

    async def aiter_lines(self):
        yield 'data: {"choices":[{"delta":{"content":"你"}}]}'
        yield 'data: {"choices":[{"delta":{"content":"好"}}]}'
        yield "data: [DONE]"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


def test_hosted_stream_yields_deltas_and_passes_whitelisted_options(monkeypatch):
    captured = {}

    def fake_stream(_self, method, url, **kwargs):
        captured.update(method=method, url=url, **kwargs)
        return _FakeStreamResponse()

    monkeypatch.setattr(httpx.AsyncClient, "stream", fake_stream)
    agent = SimpleNamespace(
        id=1, handle="hosted", model_id="my-model", llm_base_url="https://llm.example.com/v1",
        llm_api_key_enc=None, muse_proxy_url=None,
    )
    messages = [openai_compat.ChatMessage(role="user", content="hi")]
    request = openai_compat.ChatCompletionRequest(
        model="muse:hosted", messages=messages, temperature=0.2, max_tokens=16, bad=1,
    )
    options = openai_compat._completion_options(request)

    async def collect():
        return [
            chunk async for chunk in openai_compat._stream_hosted_completion(
                "muse:hosted", agent, messages, options,
            )
        ]

    chunks = asyncio.run(collect())
    contents = [
        json.loads(chunk[6:])["choices"][0]["delta"].get("content")
        for chunk in chunks if chunk.startswith("data: {")
    ]
    assert contents == ["", "你", "好", None]
    assert chunks[-1] == "data: [DONE]\n\n"
    assert captured["json"]["stream"] is True
    assert captured["json"]["temperature"] == 0.2
    assert captured["json"]["max_tokens"] == 16
    assert "bad" not in captured["json"]
    assert options == {"temperature": 0.2, "max_tokens": 16}
