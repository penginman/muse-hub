"""Phase-3: layered memory search and task conclusions in the ledger."""

import uuid

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Agent, Channel, ChannelMember, ContextItem, Message, Task
from app.services import context_service


def _data(r):
    assert set(r.json()) == {"data"}, r.text
    return r.json()["data"]


def test_layered_search_and_task_conclusion(client, admin_headers):
    slug = f"mem-{uuid.uuid4().hex[:8]}"
    channel = _data(client.post("/api/channels", headers=admin_headers,
                                json={"slug": slug, "name": "记忆", "topic": ""}))
    _data(client.post(f"/api/channels/{channel['id']}/context", headers=admin_headers,
                      json={"content": "决定：部署走 amd64 镜像", "kind": "decision",
                            "trust": "high", "pinned": True}))
    _data(client.post(f"/api/channels/{channel['id']}/messages", headers=admin_headers,
                      json={"content": "amd64 镜像昨晚构建好了"}))
    found = _data(client.get(
        f"/api/channels/{channel['id']}/context/search?q=amd64", headers=admin_headers))
    assert any("部署走 amd64" in i["content"] for i in found["ledger"])
    assert any("构建好了" in m["content"] for m in found["messages"])
    with SessionLocal() as db:
        task = Task(channel_id=channel["id"], title="构建镜像", instruction="做",
                    status="done", result_summary="amd64 镜像已发布 latest")
        db.add(task); db.flush()
        item = context_service.record_task_conclusion(db, task, "admin")
        db.commit()
        assert item is not None and item.trust == "high"
        assert context_service.record_task_conclusion(db, task, "admin") is None  # once only
