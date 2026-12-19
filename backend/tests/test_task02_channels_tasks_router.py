"""Task card #2 acceptance tests: channels, routing, tasks, leases and realtime."""

import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.core.db import SessionLocal
from app.core.exceptions import ConflictError, ForbiddenError
from app.core.security import hash_password
from app.models import Agent, AgentRun, AgentRunStep, Channel, Message, RoutingDecision, Task, User
from app.models.base import utcnow
from app.services import router_service, task_service


def assert_envelope(response):
    """Assert the strict success/error envelope."""
    body = response.json()
    assert isinstance(body, dict), body
    assert set(body) in ({"data"}, {"detail"}), body
    return body["data"] if "data" in body else body["detail"]


def _create_channel(client, headers, max_hops=6):
    slug = f"team-{uuid.uuid4().hex[:10]}"
    response = client.post(
        "/api/channels",
        json={"slug": slug, "name": slug, "topic": "测试频道", "max_hops": max_hops},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return assert_envelope(response)


def _add_member(client, headers, channel_id, agent_id, auto_reply=True):
    response = client.post(
        f"/api/channels/{channel_id}/members",
        json={"agent_id": agent_id, "auto_reply": auto_reply},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return assert_envelope(response)


def _post_message(client, headers, channel_id, content, **extra):
    payload = {"content": content, **extra}
    return client.post(f"/api/channels/{channel_id}/messages", json=payload, headers=headers)


def _create_task(client, headers, channel_id, agent_id=None, title=None):
    payload = {
        "channel_id": channel_id,
        "title": title or f"任务-{uuid.uuid4().hex[:6]}",
        "instruction": "执行验收测试指令",
        "assignee_agent_id": agent_id,
        "required_tags": ["coding", "test"],
        "priority": "normal",
    }
    response = client.post("/api/tasks", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return assert_envelope(response)


def _active_agent(agent_factory, **overrides):
    return agent_factory(transport="hosted", **overrides)


def test_channel_crud_and_membership_lifecycle(client, admin_headers, agent_factory):
    agent = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers, max_hops=5)
    assert channel["channel_type"] == "group"
    assert channel["members"] == []
    listed = assert_envelope(
        client.get("/api/channels", params={"channel_type": "group"}, headers=admin_headers)
    )
    assert any(item["id"] == channel["id"] for item in listed["items"])

    member = _add_member(client, admin_headers, channel["id"], agent["id"])
    assert member["agent_id"] == agent["id"]
    detail = assert_envelope(client.get(f"/api/channels/{channel['id']}", headers=admin_headers))
    assert [item["agent_id"] for item in detail["members"]] == [agent["id"]]

    patched = assert_envelope(
        client.patch(
            f"/api/channels/{channel['id']}",
            json={"topic": "新主题", "max_hops": 9},
            headers=admin_headers,
        )
    )
    assert patched["topic"] == "新主题" and patched["max_hops"] == 9

    duplicate = client.post(
        f"/api/channels/{channel['id']}/members",
        json={"agent_id": agent["id"]},
        headers=admin_headers,
    )
    assert duplicate.status_code == 409
    assert isinstance(assert_envelope(duplicate), str)

    removed = client.delete(
        f"/api/channels/{channel['id']}/members/{agent['id']}", headers=admin_headers
    )
    assert removed.status_code == 200
    detail = assert_envelope(client.get(f"/api/channels/{channel['id']}", headers=admin_headers))
    assert detail["members"] == []


def test_dm_is_lazy_created_and_strictly_isolated(client, admin_headers, agent_factory):
    agent_a = _active_agent(agent_factory)
    agent_b = _active_agent(agent_factory)
    dm = assert_envelope(client.post(f"/api/channels/dm/{agent_a['id']}", headers=admin_headers))
    assert dm["channel_type"] == "dm" and dm["dm_agent_id"] == agent_a["id"]
    assert [item["agent_id"] for item in dm["members"]] == [agent_a["id"]]
    again = assert_envelope(client.post(f"/api/channels/dm/{agent_a['id']}", headers=admin_headers))
    assert again["id"] == dm["id"]

    foreign = client.post(
        f"/api/channels/{dm['id']}/members",
        json={"agent_id": agent_b["id"]},
        headers=admin_headers,
    )
    assert foreign.status_code == 409

    response = _post_message(client, admin_headers, dm["id"], "私聊你好")
    assert response.status_code == 201, response.text
    sent = assert_envelope(response)
    assert sent["routing_strategy"] == "dm"
    assert sent["triggered_agent_ids"] == [agent_a["id"]]

    dm_messages = assert_envelope(
        client.get(f"/api/channels/{dm['id']}/messages", headers=admin_headers)
    )
    assert dm_messages["total"] == 1 and dm_messages["items"][0]["content"] == "私聊你好"

    group = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, group["id"], agent_a["id"])
    assert _post_message(client, admin_headers, group["id"], "群聊消息").status_code == 201
    dm_messages = assert_envelope(
        client.get(f"/api/channels/{dm['id']}/messages", headers=admin_headers)
    )
    assert dm_messages["total"] == 1

    with SessionLocal() as db:
        runs = list(
            db.scalars(select(AgentRun).where(AgentRun.trigger_message_id == sent["id"])).all()
        )
    assert len(runs) == 1 and runs[0].agent_id == agent_a["id"] and runs[0].channel_id == dm["id"]


def test_group_mention_routes_only_named_agent(client, admin_headers, agent_factory):
    agent_a = _active_agent(agent_factory)
    agent_b = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent_a["id"])
    _add_member(client, admin_headers, channel["id"], agent_b["id"])

    response = _post_message(client, admin_headers, channel["id"], f"@{agent_a['handle']} 请处理")
    assert response.status_code == 201, response.text
    sent = assert_envelope(response)
    assert sent["triggered_agent_ids"] == [agent_a["id"]]
    assert sent["routing_strategy"] == "mention"
    with SessionLocal() as db:
        runs = list(
            db.scalars(select(AgentRun).where(AgentRun.trigger_message_id == sent["id"])).all()
        )
        decision = db.scalar(
            select(RoutingDecision).where(RoutingDecision.message_id == sent["id"])
        )
        assert len(runs) == 1 and runs[0].agent_id == agent_a["id"]
        assert decision is not None and decision.strategy == "mention"
        assert json.loads(decision.selected_agent_ids_json) == [agent_a["id"]]

    everyone = assert_envelope(
        _post_message(client, admin_headers, channel["id"], "@all 集合")
    )
    assert set(everyone["triggered_agent_ids"]) == {agent_a["id"], agent_b["id"]}
    nobody = assert_envelope(
        _post_message(client, admin_headers, channel["id"], "@not-a-member 你好")
    )
    assert nobody["triggered_agent_ids"] == [] and nobody["routing_strategy"] == "mention"


def test_plain_text_member_match_requires_word_boundaries(client, admin_headers, agent_factory):
    ai = agent_factory(handle="ai", display_name="AI")
    main = agent_factory(handle="main", display_name="Main Bot")
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], ai["id"])
    _add_member(client, admin_headers, channel["id"], main["id"])

    with SessionLocal() as db:
        pairs = [(db.get(Agent, ai["id"]), None), (db.get(Agent, main["id"]), None)]
        assert router_service._text_mentioned_target(pairs, "wait a minute") is None
        assert router_service._text_mentioned_target(pairs, "domain check") is None
        assert router_service._text_mentioned_target(pairs, "please ai help").id == ai["id"]
        assert router_service._text_mentioned_target(pairs, "让 Main Bot 看看").id == main["id"]


def test_group_discuss_round_robin_selects_at_most_two(client, admin_headers, agent_factory):
    agents = [_active_agent(agent_factory) for _ in range(3)]
    channel = _create_channel(client, admin_headers)
    for agent in agents:
        _add_member(client, admin_headers, channel["id"], agent["id"])

    sent = assert_envelope(_post_message(client, admin_headers, channel["id"], "/discuss 讨论一下"))
    assert sent["routing_strategy"] == "discuss"
    assert 1 <= len(sent["triggered_agent_ids"]) <= 2
    with SessionLocal() as db:
        decision = db.scalar(
            select(RoutingDecision).where(RoutingDecision.message_id == sent["id"])
        )
        assert decision is not None
        assert len(json.loads(decision.candidates_json)) == 3
        assert len(json.loads(decision.selected_agent_ids_json)) <= 2


def test_group_hop_limit_breaks_chain_and_writes_notice(client, admin_headers, agent_factory):
    agent_a = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers, max_hops=1)
    _add_member(client, admin_headers, channel["id"], agent_a["id"])
    with SessionLocal() as db:
        stored_channel = db.get(Channel, channel["id"])
        stored_agent = db.get(Agent, agent_a["id"])
        message, result = router_service.post_agent_message(
            db, stored_channel, stored_agent, f"@{agent_a['handle']} 接力", hop_count=1
        )
        assert result["hop_limit_reached"] is True
        assert result["triggered_agent_ids"] == []
        notices = list(
            db.scalars(
                select(Message).where(
                    Message.channel_id == channel["id"], Message.msg_type == "system"
                )
            ).all()
        )
        assert notices and "最大接力深度" in notices[0].content
        assert db.scalar(
            select(AgentRun).where(AgentRun.trigger_message_id == message.id)
        ) is None


def test_self_mention_is_filtered_without_auto_fallback(client, admin_headers, agent_factory):
    agent = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    with SessionLocal() as db:
        stored_channel = db.get(Channel, channel["id"])
        stored_agent = db.get(Agent, agent["id"])
        _message, result = router_service.post_agent_message(
            db, stored_channel, stored_agent, f"@{agent['handle']} 自嗨", hop_count=1
        )
        assert result["triggered_agent_ids"] == []
        assert result["routing_strategy"] == "mention"


def test_mute_cancels_queued_runs_and_blocks_new_ones(client, admin_headers, agent_factory):
    agent = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])

    first = assert_envelope(_post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 一"))
    assert first["triggered_agent_ids"] == [agent["id"]]
    second = assert_envelope(_post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 二"))
    assert second["triggered_agent_ids"] == [agent["id"]]
    with SessionLocal() as db:
        first_run = db.scalar(select(AgentRun).where(AgentRun.trigger_message_id == first["id"]))
        assert first_run is not None and first_run.status == "cancelled"

    muted = assert_envelope(
        client.post(
            f"/api/channels/{channel['id']}/mute", json={"muted": True}, headers=admin_headers
        )
    )
    assert muted["is_muted"] is True and muted["cancelled_runs"] >= 1
    with SessionLocal() as db:
        second_run = db.scalar(select(AgentRun).where(AgentRun.trigger_message_id == second["id"]))
        assert second_run is not None and second_run.status == "cancelled"

    blocked = assert_envelope(
        _post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 静音中")
    )
    assert blocked["triggered_agent_ids"] == [] and blocked["routing_strategy"] == "muted"
    unmuted = assert_envelope(
        client.post(
            f"/api/channels/{channel['id']}/mute", json={"muted": False}, headers=admin_headers
        )
    )
    assert unmuted["is_muted"] is False
    after = assert_envelope(
        _post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 恢复")
    )
    assert after["triggered_agent_ids"] == [agent["id"]]


def test_human_message_cancels_only_auto_continuations_not_task_runs(
    client, admin_headers, agent_factory
):
    agent = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    task = _create_task(client, admin_headers, channel["id"], agent["id"])
    _post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 自动续聊一")
    _post_message(client, admin_headers, channel["id"], "人类插话，清空自动续聊")

    with SessionLocal() as db:
        task_run = db.scalar(select(AgentRun).where(AgentRun.task_id == task["id"]))
        auto_run = db.scalar(
            select(AgentRun).where(
                AgentRun.channel_id == channel["id"], AgentRun.trigger_type == "mention"
            )
        )
        assert task_run is not None and task_run.status == "queued"
        assert auto_run is not None and auto_run.status == "cancelled"


def test_task_reassign_queues_new_assignee_and_cancels_old_run(
    client, admin_headers, agent_factory
):
    agent_a = _active_agent(agent_factory)
    agent_b = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent_a["id"])
    _add_member(client, admin_headers, channel["id"], agent_b["id"])
    task = _create_task(client, admin_headers, channel["id"], agent_a["id"])
    response = client.patch(
        f"/api/tasks/{task['id']}",
        headers=admin_headers,
        json={"assignee_agent_id": agent_b["id"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["assignee_agent_id"] == agent_b["id"]
    with SessionLocal() as db:
        runs = db.scalars(
            select(AgentRun).where(AgentRun.task_id == task["id"]).order_by(AgentRun.id)
        ).all()
        assert [run.agent_id for run in runs] == [agent_a["id"], agent_b["id"]]
        assert runs[0].status == "cancelled" and runs[0].error_detail == "task_reassigned"
        assert runs[1].status == "queued"


def test_task_lifecycle_task_card_timeline_and_cas(client, admin_headers, agent_factory):
    agent = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    task = _create_task(client, admin_headers, channel["id"], agent["id"])
    assert task["status"] == "pending"
    assert task["required_tags"] == ["coding", "test"]
    assert len(task["agent_runs"]) == 1 and task["agent_runs"][0]["status"] == "queued"

    with SessionLocal() as db:
        card = db.scalar(select(Message).where(Message.task_id == task["id"]))
        assert card is not None and card.msg_type == "task_card"
        run = db.scalar(select(AgentRun).where(AgentRun.task_id == task["id"]))
        db.add(AgentRunStep(run_id=run.id, step_no=1, kind="progress", detail_json=json.dumps({"note": "ok"})))
        db.commit()

    detail = assert_envelope(client.get(f"/api/tasks/{task['id']}", headers=admin_headers))
    assert detail["agent_runs"][0]["steps"][0]["detail"] == {"note": "ok"}

    started = assert_envelope(
        client.patch(f"/api/tasks/{task['id']}", json={"status": "running"}, headers=admin_headers)
    )
    assert started["status"] == "running"
    done = assert_envelope(
        client.patch(f"/api/tasks/{task['id']}", json={"status": "done"}, headers=admin_headers)
    )
    assert done["status"] == "done"
    illegal = client.patch(
        f"/api/tasks/{task['id']}", json={"status": "cancelled"}, headers=admin_headers
    )
    assert illegal.status_code == 409

    pending = _create_task(client, admin_headers, channel["id"])
    illegal_pending = client.patch(
        f"/api/tasks/{pending['id']}", json={"status": "done"}, headers=admin_headers
    )
    assert illegal_pending.status_code == 409
    assert_envelope(
        client.patch(f"/api/tasks/{pending['id']}", json={"status": "cancelled"}, headers=admin_headers)
    )
    listed = assert_envelope(
        client.get(
            "/api/tasks",
            params={"channel_id": channel["id"], "assignee_agent_id": agent["id"]},
            headers=admin_headers,
        )
    )
    assert all(item["assignee_agent_id"] == agent["id"] for item in listed["items"])


def test_task_lease_claim_renew_and_expire(client, admin_headers, agent_factory):
    agent = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    task = _create_task(client, admin_headers, channel["id"], agent["id"])

    with SessionLocal() as db:
        claimed, lease = task_service.claim_task(db, task["id"], agent["id"])
        assert claimed.status == "running" and lease
        with pytest.raises(ConflictError):
            task_service.claim_task(db, task["id"], agent["id"])
        with pytest.raises(ConflictError):
            task_service.renew_lease(db, task["id"], "wrong-token")
        renewed = task_service.renew_lease(db, task["id"], lease)
        assert renewed.lease_expires_at is not None
        stored = db.get(Task, task["id"])
        stored.lease_expires_at = utcnow() - timedelta(seconds=5)
        db.commit()
        assert task_service.expire_stale_leases(db) == 1
        expired = db.get(Task, task["id"])
        assert expired.status == "failed" and expired.error_detail == "lease_expired"


def test_pool_task_queues_members_and_claim_cancels_losers(client, admin_headers, agent_factory):
    first = _active_agent(agent_factory, capabilities=["coding", "test"])
    second = _active_agent(agent_factory, capabilities=["coding", "test"])
    muted = _active_agent(agent_factory, capabilities=["coding", "test"])
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], first["id"])
    _add_member(client, admin_headers, channel["id"], second["id"])
    _add_member(client, admin_headers, channel["id"], muted["id"], auto_reply=False)

    task = _create_task(client, admin_headers, channel["id"])
    assert task["assignee_agent_id"] is None
    runs = task["agent_runs"]
    assert {run["agent_id"] for run in runs} == {first["id"], second["id"]}
    assert all(run["status"] == "queued" and run["task_id"] == task["id"] for run in runs)

    with SessionLocal() as db:
        claimed, _lease = task_service.claim_task(db, task["id"], first["id"])
        assert claimed.assignee_agent_id == first["id"]
        stored = {
            run.agent_id: run
            for run in db.scalars(select(AgentRun).where(AgentRun.task_id == task["id"])).all()
        }
        assert stored[first["id"]].status == "queued"
        assert stored[second["id"]].status == "cancelled"
        assert stored[second["id"]].error_detail == "task_claimed_by_other"
        with pytest.raises(ForbiddenError):
            task_service.claim_task(db, task["id"], second["id"])

    assert_envelope(
        client.patch(f"/api/tasks/{task['id']}", json={"status": "cancelled"}, headers=admin_headers)
    )


def test_agent_creation_and_rotate_return_complete_bootstrap_prompt(client, admin_headers, agent_factory):
    created = agent_factory(handle=f"prompt-{uuid.uuid4().hex[:8]}")
    assert created["status"] == "pending_handshake"
    assert created["bootstrap_prompt"].find("handshake") >= 0
    assert "/api/agent-bridge/poll?timeout=25" in created["bootstrap_prompt"]
    assert "/api/ws/agent" in created["bootstrap_prompt"]
    rotated = assert_envelope(
        client.post(f"/api/agents/{created['id']}/rotate-token", headers=admin_headers)
    )
    assert rotated["agent_token"] in rotated["bootstrap_prompt"]
    with SessionLocal() as db:
        stored = db.get(Agent, created["id"])
        assert stored.status == "pending_handshake"


def test_websocket_subscribe_receives_message_event(client, admin_headers, agent_factory):
    agent = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    token = admin_headers["Authorization"].split(" ", 1)[1]
    with client.websocket_connect(f"/api/ws?token={token}") as websocket:
        websocket.send_json({"type": "subscribe", "channel_id": channel["id"]})
        ack = websocket.receive_json()
        assert ack["type"] == "ack" and ack["action"] == "subscribe"
        assert ack["channel_id"] == channel["id"]
        assert isinstance(ack["seq"], int) and ack["epoch"]
        response = _post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 实时")
        assert response.status_code == 201
        event = websocket.receive_json()
        assert event["type"] == "event" and event["channel_id"] == channel["id"]
        assert event["event"]["kind"] == "message.created"
        assert event["event"]["payload"]["content"].endswith("实时")
        assert event["seq"] > ack["seq"] and event["epoch"] == ack["epoch"]


def test_websocket_rejects_invalid_token(client):
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("/api/ws?token=not-a-jwt"):
            pass
    assert error.value.code == 4401


def test_websocket_rejects_missing_token(client):
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("/api/ws"):
            pass
    assert error.value.code == 4401


def test_member_cannot_access_admin_channel_or_task_routes(client, admin_headers):
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == "task02-member"))
        if user is None:
            db.add(User(username="task02-member", password_hash=hash_password("member-password"), role="member"))
            db.commit()
    login = client.post(
        "/api/auth/login", json={"username": "task02-member", "password": "member-password"}
    )
    token = assert_envelope(login)["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/channels", headers=headers).status_code == 403
    assert client.get("/api/tasks", headers=headers).status_code == 403
    anonymous = client.get("/api/channels")
    assert anonymous.status_code == 401 and isinstance(assert_envelope(anonymous), str)


def _member_headers(client):
    """Create/login the task02 member account and return Bearer headers."""
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == "task02-member"))
        if user is None:
            db.add(User(username="task02-member", password_hash=hash_password("member-password"), role="member"))
            db.commit()
    login = client.post(
        "/api/auth/login", json={"username": "task02-member", "password": "member-password"}
    )
    return {"Authorization": f"Bearer {assert_envelope(login)['access_token']}"}


def test_list_channels_invalid_type_returns_422(client, admin_headers):
    response = client.get("/api/channels", params={"channel_type": "invalid"}, headers=admin_headers)
    assert response.status_code == 422
    assert isinstance(assert_envelope(response), str)


def test_agent_reply_without_mention_does_not_wake_other_agents(client, admin_headers, agent_factory):
    first = _active_agent(agent_factory)
    second = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], first["id"])
    _add_member(client, admin_headers, channel["id"], second["id"])
    with SessionLocal() as db:
        message, result = router_service.post_agent_message(
            db, db.get(Channel, channel["id"]), db.get(Agent, first["id"]), "收到，我已同步进度。"
        )
        assert result["triggered_agent_ids"] == []
        assert result["routing_strategy"] == "mention"
        runs = db.scalars(select(AgentRun).where(AgentRun.trigger_message_id == message.id)).all()
        assert runs == []


def test_human_mentions_are_not_blocked_by_agent_cooldown(client, admin_headers, agent_factory):
    agent = _active_agent(agent_factory)
    channel = _create_channel(client, admin_headers)
    _add_member(client, admin_headers, channel["id"], agent["id"])
    first = _post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 第一条")
    assert first.status_code == 201, first.text
    with SessionLocal() as db:
        run = db.scalar(select(AgentRun).where(
            AgentRun.channel_id == channel["id"], AgentRun.agent_id == agent["id"]
        ).order_by(AgentRun.id.desc()))
        assert run is not None
        run.status = "running"
        run.created_at = utcnow()
        db.commit()
    second = _post_message(client, admin_headers, channel["id"], f"@{agent['handle']} 第二条")
    assert second.status_code == 201, second.text
    with SessionLocal() as db:
        runs = db.scalars(select(AgentRun).where(
            AgentRun.channel_id == channel["id"], AgentRun.agent_id == agent["id"]
        ).order_by(AgentRun.id)).all()
        assert len(runs) == 2


def test_member_websocket_is_rejected_with_4403(client):
    token = _member_headers(client)["Authorization"].split(" ", 1)[1]
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect(f"/api/ws?token={token}"):
            pass
    assert error.value.code == 4403
