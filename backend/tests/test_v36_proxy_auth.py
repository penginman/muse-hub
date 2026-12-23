"""Regression tests for authenticated HTTP proxies in cloud-browser flows."""

import asyncio

from app.services import cloud_login_cdp


def test_split_proxy_credentials_strips_url_userinfo_for_chromium():
    clean, credentials = cloud_login_cdp.split_proxy_credentials(
        "http://user:p%40ss@10.0.0.7:3128"
    )
    assert clean == "http://10.0.0.7:3128"
    assert credentials == ("user", "p@ss")


def test_split_proxy_credentials_leaves_plain_proxy_unchanged():
    clean, credentials = cloud_login_cdp.split_proxy_credentials("http://10.0.0.7:3128")
    assert clean == "http://10.0.0.7:3128"
    assert credentials is None


def test_fetch_auth_reply_provides_proxy_credentials():
    reply = cloud_login_cdp._fetch_auth_reply(
        {"method": "Fetch.authRequired",
         "params": {"requestId": "r1", "authChallenge": {"source": "Proxy"}}},
        "user", "pass",
    )
    assert reply == {
        "method": "Fetch.continueWithAuth",
        "params": {
            "requestId": "r1",
            "authChallengeResponse": {
                "response": "ProvideCredentials", "username": "user", "password": "pass",
            },
        },
    }


def test_fetch_auth_reply_does_not_use_proxy_credentials_for_site_auth():
    reply = cloud_login_cdp._fetch_auth_reply(
        {"method": "Fetch.authRequired",
         "params": {"requestId": "r2", "authChallenge": {"source": "Server"}}},
        "user", "pass",
    )
    assert reply["method"] == "Fetch.continueWithAuth"
    assert reply["params"]["authChallengeResponse"] == {"response": "Default"}


def test_fetch_request_paused_is_continued():
    reply = cloud_login_cdp._fetch_auth_reply(
        {"method": "Fetch.requestPaused", "params": {"requestId": "r3"}}, "user", "pass"
    )
    assert reply == {"method": "Fetch.continueRequest", "params": {"requestId": "r3"}}


def test_proxy_auth_listener_answers_proxy_challenge(monkeypatch):
    sent = []

    class FakeWs:
        async def send(self, raw):
            sent.append(raw)

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class FakeConnect:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return FakeWs()

        async def __aexit__(self, *args):
            return False

    async def wait_ws(_port, attempts=20):
        return "ws://fake"

    monkeypatch.setattr(cloud_login_cdp, "_wait_page_ws_url", wait_ws)
    monkeypatch.setattr(cloud_login_cdp.websockets, "connect", FakeConnect)

    async def run():
        task = asyncio.create_task(cloud_login_cdp.run_cdp_proxy_auth(9222, "u", "p"))
        await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    assert any("Fetch.enable" in item for item in sent)
