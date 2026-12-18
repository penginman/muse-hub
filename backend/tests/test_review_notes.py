"""Review-note cleanup: MCP seen broadcast, avatar version, read-all race."""

import asyncio
import uuid
from types import SimpleNamespace

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import AdminMentionRead, Agent, AgentRun, Message
from app.routes.mcp import _tool_get_inbox
from app.services import admin_mention_service, media_service
from tests.test_agent_avatar import PNG, _channel_with, _post
from tests.test_mention_admin import _agent_message, _channel_with_members
from tests.test_seen_reaction import _human_message, _setup


def test_mcp_get_inbox_broadcasts_seen(client, admin_headers, agent_factory):
    from app.realtime.hub import manager

    worker, channel = _setup(client, admin_headers, agent_factory)
    message_id, _run_id = _human_message(client, admin_headers, channel, worker)
    events = []

    async def fake_broadcast(channel_id, kind, payload):
        events.append((channel_id, kind, payload))

    original = manager.broadcast
    manager.broadcast = fake_broadcast
    try:
        with SessionLocal() as db:
            agent = db.get(Agent, worker["id"])
            data = asyncio.run(_tool_get_inbox(db, agent, {}))
    finally:
        manager.broadcast = original
    assert data["items"] and "_seen_message_ids" not in data
    seen = [e for e in events if e[1] == "message.updated"]
    assert seen and seen[0][2]["id"] == message_id
    assert seen[0][2]["meta"]["reactions"][0]["emoji"] == "👀"


def test_avatar_version_changes_on_same_second_swap(
    client, admin_headers, agent_factory
):
    me = agent_factory(handle=f"ava-v-{uuid.uuid4().hex[:6]}")
    channel = _channel_with(client, admin_headers, [me])
    urls = []
    for name in ("one.png", "two.png"):
        image = media_service.save_bytes(PNG, name, "image/png")
        _post(me["id"], channel["id"], "【设置头像】",
              meta={"attachments": [image]})
        with SessionLocal() as db:
            urls.append(db.get(Agent, me["id"]).hub_avatar_url)
    assert urls[0] != urls[1]
    assert "-00000000" not in urls[0]


class _RacingSession:
    """Session proxy: a twin tab marks read between scan and insert."""

    def __init__(self, db, channel_id, message_id):
        self._db = db
        self._channel_id = channel_id
        self._message_id = message_id
        self._scalars_calls = 0

    def scalars(self, statement):
        self._scalars_calls += 1
        if self._scalars_calls == 2:  # the read_ids query: report stale empty
            self._db.add(AdminMentionRead(
                message_id=self._message_id, channel_id=self._channel_id))
            self._db.commit()
            return SimpleNamespace(all=lambda: [])
        return self._db.scalars(statement)

    def __getattr__(self, name):
        return getattr(self._db, name)


def test_read_all_concurrent_conflict_ignored(client, admin_headers, agent_factory):
    agent = agent_factory(handle=f"race-{uuid.uuid4().hex[:6]}")
    channel = _channel_with_members(client, admin_headers, [agent["id"]])
    message_id = _agent_message(channel["id"], agent, "@admin 并发汇报")
    with SessionLocal() as db:
        racing = _RacingSession(db, channel["id"], message_id)
        result = admin_mention_service.mark_all_admin_mentions_read(
            racing, channel["id"])
    assert result == {"marked_read": 0, "unread_count": 0}
    with SessionLocal() as db:
        rows = list(db.scalars(select(AdminMentionRead).where(
            AdminMentionRead.message_id == message_id)).all())
        assert len(rows) == 1
