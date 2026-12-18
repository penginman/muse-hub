"""No-mention-no-reply: supervisor-only queueing, proactive group guard."""

import uuid

from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, Channel, ChannelMember, Message
from app.services import router_service
from app.services.muse_direct_runtime import proactive
from app.services.muse_direct_runtime.prompting import DEFAULT_TEAM_RULES


def _setup(client, headers, agent_factory):
    boss = agent_factory(handle=f"boss-{uuid.uuid4().hex[:6]}", role="coordinator")
    worker = agent_factory(handle=f"work-{uuid.uuid4().hex[:6]}")
    channel = client.post(
        "/api/channels",
        json={"slug": f"nmnr-{uuid.uuid4().hex[:8]}", "name": "抢答群"},
        headers=headers).json()["data"]
    for agent, role in ((boss, "supervisor"), (worker, "member")):
        response = client.post(
            f"/api/channels/{channel['id']}/members",
            json={"agent_id": agent["id"], "auto_reply": True,
                  "channel_role": role},
            headers=headers)
        assert response.status_code == 201, response.text
    return boss, worker, channel


def _cleanup(*agent_ids):
    with SessionLocal() as db:
        db.execute(update(AgentRun).where(
            AgentRun.agent_id.in_(agent_ids),
            AgentRun.status.in_(("queued", "running")),
        ).values(status="cancelled", error_detail="test_cleanup"))
        db.execute(update(Agent).where(
            Agent.id.in_(agent_ids)).values(status="offline"))
        db.commit()


def test_unmentioned_queues_supervisor_even_when_offline(
    client, admin_headers, agent_factory
):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    try:
        with SessionLocal() as db:
            # Supervisor offline + auto_reply off; worker idle and named.
            db.get(Agent, boss["id"]).status = "offline"
            db.get(Agent, worker["id"]).status = "idle"
            member = db.scalar(select(ChannelMember).where(
                ChannelMember.channel_id == channel["id"],
                ChannelMember.agent_id == boss["id"]))
            member.auto_reply = False
            message = Message(
                channel_id=channel["id"], sender_type="human", sender_id=None,
                sender_name="admin", msg_type="chat",
                content=f"{worker['handle']} 最近怎么样，我问问情况",
                mentions_json="[]", hop_count=0, meta_json="{}")
            db.add(message)
            db.flush()
            result = router_service.route_message(
                db, db.get(Channel, channel["id"]), message, "chat")
            assert result["triggered_agent_ids"] == [boss["id"]]
            runs = list(db.scalars(select(AgentRun).where(
                AgentRun.trigger_message_id == message.id)).all())
            assert [run.agent_id for run in runs] == [boss["id"]]
    finally:
        _cleanup(boss["id"], worker["id"])


def test_proactive_group_reply_without_run_not_imported(
    client, admin_headers, agent_factory, monkeypatch
):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    try:
        events = [{"seq": 7, "kind": "final", "text": "自发回复不该进群"}]
        monkeypatch.setattr(
            proactive.muse_direct_client, "list_chat_events",
            lambda agent, session_id, limit=25: events)
        monkeypatch.setattr(
            proactive, "_collect_sync_rich_items",
            lambda ev, cursor, node: [{"text": "自发回复不该进群"}])
        proactive._session_seen_seq.pop((worker["id"], "sid-x"), None)
        with SessionLocal() as db:
            agent = db.get(Agent, worker["id"])
            agent.last_seen_seq = 3
            db.commit()
            created = proactive._sync_channel_session_followups(
                db, agent, db.get(Channel, channel["id"]), "sid-x", "node")
            assert created == []
            assert db.scalar(select(Message).where(
                Message.channel_id == channel["id"],
                Message.content == "自发回复不该进群")) is None
            assert proactive._session_seen_seq[(worker["id"], "sid-x")] == 7
    finally:
        proactive._session_seen_seq.pop((worker["id"], "sid-x"), None)
        _cleanup(boss["id"], worker["id"])


def test_team_rule_no_mention_no_reply():
    assert "没被 @ 不回复" in DEFAULT_TEAM_RULES
