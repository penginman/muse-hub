"""Lightweight task tickets: markers, status flow and ticket APIs."""

from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models import Agent, AgentRun, Channel, Message, Task
from app.schemas.bridge import AgentMessageIn
from app.services import bridge_service, hosted_runner, task_ticket_service as tickets
from app.services.muse_direct_runtime import prompting
from app.services.muse_direct_runtime.prompting import DEFAULT_TEAM_RULES, _open_tickets_block


_CREATED_AGENT_IDS: list[int] = []


@pytest.fixture(autouse=True)
def _cleanup_created_agents():
    """Leave no queued runs behind for later runner tests to drain."""
    yield
    if _CREATED_AGENT_IDS:
        with SessionLocal() as db:
            db.execute(update(AgentRun).where(
                AgentRun.agent_id.in_(_CREATED_AGENT_IDS),
                AgentRun.status.in_(("queued", "running")),
            ).values(status="cancelled", error_detail="test_cleanup"))
            db.execute(update(Agent).where(
                Agent.id.in_(_CREATED_AGENT_IDS)).values(status="offline"))
            db.commit()
        _CREATED_AGENT_IDS.clear()


def _data(response, status=(200, 201)):
    assert response.status_code in status, response.text
    return response.json()["data"]


def _setup(client, headers, agent_factory):
    boss = agent_factory(handle=f"boss-{uuid.uuid4().hex[:6]}", role="coordinator")
    worker = agent_factory(handle=f"work-{uuid.uuid4().hex[:6]}")
    slug = f"ticket-{uuid.uuid4().hex[:8]}"
    channel = _data(client.post(
        "/api/channels", json={"slug": slug, "name": "任务单群"}, headers=headers))
    for agent, role in ((boss, "supervisor"), (worker, "member")):
        response = client.post(
            f"/api/channels/{channel['id']}/members",
            json={"agent_id": agent["id"], "auto_reply": True, "channel_role": role},
            headers=headers,
        )
        assert response.status_code == 201, response.text
    _CREATED_AGENT_IDS.extend([boss["id"], worker["id"]])
    with SessionLocal() as db:
        for agent in (boss, worker):
            db.get(Agent, agent["id"]).status = "idle"
        db.commit()
    return boss, worker, channel


def _post_as(agent_id, channel_id, content):
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        message, result = bridge_service.post_message(
            db, agent, channel_id, AgentMessageIn(content=content))
        return message.id, result


def _create_via_marker(boss, worker, channel, title="右栏精简 A"):
    content = (
        f"@{worker['handle']} 开工\n"
        "【任务单】\n"
        f"标题：{title}\n"
        f"负责人：@{worker['handle']}\n"
        "详情：\n做 **A** 部分\n- 要点一\n"
        "【/任务单】"
    )
    message_id, result = _post_as(boss["id"], channel["id"], content)
    assert len(result["ticket_updates"]) == 1
    return message_id, result["ticket_updates"][0]


def test_marker_create_injects_card_and_queues_assignee(
    client, admin_headers, agent_factory
):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    message_id, ticket = _create_via_marker(boss, worker, channel)
    assert ticket["status"] == "todo"
    assert ticket["assignee_handle"] == worker["handle"]
    assert "做 **A** 部分" in ticket["detail"]
    assert ticket["source_message_id"] == message_id
    assert ticket["card_message_id"]
    with SessionLocal() as db:
        card = db.get(Message, ticket["card_message_id"])
        assert card.msg_type == "task_card"
        assert f"@{worker['handle']}" in card.content
        assert "做 **A** 部分" in card.content
        runs = list(db.scalars(select(AgentRun).where(
            AgentRun.channel_id == channel["id"],
            AgentRun.agent_id == worker["id"],
        )).all())
        task_runs = [r for r in runs if r.task_id == ticket["id"]]
        assert len(task_runs) == 1
        assert task_runs[0].status == "queued"
        assert task_runs[0].trigger_message_id == card.id
        # The plain @mention run from the supervisor message is deduped.
        mention_runs = [r for r in runs if r.task_id is None]
        assert mention_runs and all(r.status == "cancelled" for r in mention_runs)
        task = db.get(Task, ticket["id"])
        assert task.review_mode == "human"
    listed = _data(client.get(
        f"/api/channels/{channel['id']}/tickets", headers=admin_headers))
    assert [item["id"] for item in listed["items"]] == [ticket["id"]]


def test_complete_and_review_flow(client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    _message_id, ticket = _create_via_marker(boss, worker, channel)
    tid = ticket["id"]
    # Simulate the task run starting (pending -> running = in_progress).
    with SessionLocal() as db:
        task = db.get(Task, tid)
        task.status = "running"
        db.commit()
        summary = tickets.open_tickets_summary(
            db, db.get(Channel, channel["id"]), boss["id"])
        assert summary and summary[0]["id"] == tid
        assert summary[0]["status"] == "in_progress"
        assert tickets.open_tickets_summary(
            db, db.get(Channel, channel["id"]), worker["id"]) == []
    assert f"#{tid}" in _open_tickets_block({"open_tickets": summary})

    _post_as(worker["id"], channel["id"],
             f"@{boss['handle']} 做好了\n【任务完成 #{tid}】\n分支 abc123，测试全过\n【/任务完成】")
    detail = _data(client.get(
        f"/api/channels/{channel['id']}/tickets/{tid}", headers=admin_headers))
    assert detail["status"] == "in_review"
    assert detail["result"] == "分支 abc123，测试全过"

    # Supervisor rejects: back to assignee, rejected status, run re-queued.
    _post_as(boss["id"], channel["id"],
             f"【任务审查 #{tid} 打回】\n还差夜间模式\n【/任务审查】")
    detail = _data(client.get(
        f"/api/channels/{channel['id']}/tickets/{tid}", headers=admin_headers))
    assert detail["status"] == "rejected"
    assert detail["review_note"] == "还差夜间模式"
    with SessionLocal() as db:
        queued = list(db.scalars(select(AgentRun).where(
            AgentRun.task_id == tid, AgentRun.status == "queued")).all())
        assert queued

    _post_as(worker["id"], channel["id"],
             f"【任务完成 #{tid}】夜间模式补好了【/任务完成】")
    detail = _data(client.get(
        f"/api/channels/{channel['id']}/tickets/{tid}", headers=admin_headers))
    assert detail["status"] == "in_review"
    assert detail["result"] == "夜间模式补好了"

    _post_as(boss["id"], channel["id"],
             f"【任务审查 #{tid} 通过】\n合并了，辛苦\n【/任务审查】")
    detail = _data(client.get(
        f"/api/channels/{channel['id']}/tickets/{tid}", headers=admin_headers))
    assert detail["status"] == "done"
    assert detail["review_note"] == "合并了，辛苦"


def test_bad_markers_never_swallow_message(client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    # Missing title/detail, unknown assignee, non-supervisor creating.
    bad = "【任务单】\n负责人：@nobody-here\n【/任务单】\n这条消息要保留"
    message_id, result = _post_as(boss["id"], channel["id"], bad)
    assert "ticket_updates" not in result
    _post_as(worker["id"], channel["id"],
             "【任务单】\n标题：越权单\n负责人：@" + boss["handle"]
             + "\n详情：不该建\n【/任务单】")
    listed = _data(client.get(
        f"/api/channels/{channel['id']}/tickets", headers=admin_headers))
    assert listed["items"] == []
    with SessionLocal() as db:
        message = db.get(Message, message_id)
        assert message is not None and "这条消息要保留" in message.content
    # Completion by non-assignee is ignored.
    _mid, ticket = _create_via_marker(boss, worker, channel, title="正经单")
    _post_as(boss["id"], channel["id"],
             f"【任务完成 #{ticket['id']}】我替他完成【/任务完成】")
    detail = _data(client.get(
        f"/api/channels/{channel['id']}/tickets/{ticket['id']}",
        headers=admin_headers))
    assert detail["status"] == "todo"


def test_manual_ticket_apis(client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    created = _data(client.post(
        f"/api/channels/{channel['id']}/tickets",
        json={"title": "手动单", "detail": "界面上建的",
              "assignee_agent_id": worker["id"]},
        headers=admin_headers))
    assert created["status"] == "todo"
    assert created["assignee"]["handle"] == worker["handle"]
    assert created["card_message_id"]

    by_handle = _data(client.post(
        f"/api/channels/{channel['id']}/tickets",
        json={"title": "第二单", "detail": "按 handle",
              "assignee_handle": worker["handle"]},
        headers=admin_headers))
    cancelled = _data(client.post(
        f"/api/channels/{channel['id']}/tickets/{by_handle['id']}/cancel",
        json={"note": "不做了"}, headers=admin_headers))
    assert cancelled["status"] == "cancelled"

    # Manual reject only from review; manual close force-closes open ticket.
    rejected = client.post(
        f"/api/channels/{channel['id']}/tickets/{created['id']}/reject",
        json={"note": "x"}, headers=admin_headers)
    assert rejected.status_code == 409, rejected.text
    closed = _data(client.post(
        f"/api/channels/{channel['id']}/tickets/{created['id']}/close",
        json={"note": "主管手动关单"}, headers=admin_headers))
    assert closed["status"] == "done"
    assert closed["review_note"] == "主管手动关单"

    listed = _data(client.get(
        f"/api/channels/{channel['id']}/tickets", headers=admin_headers))
    assert {item["status"] for item in listed["items"]} == {"done", "cancelled"}
    only_done = _data(client.get(
        f"/api/channels/{channel['id']}/tickets?status=done",
        headers=admin_headers))
    assert [item["id"] for item in only_done["items"]] == [created["id"]]
    missing = client.get(
        f"/api/channels/{channel['id']}/tickets/99999999", headers=admin_headers)
    assert missing.status_code == 404
    no_assignee = client.post(
        f"/api/channels/{channel['id']}/tickets",
        json={"title": "无主单", "detail": "x"}, headers=admin_headers)
    assert no_assignee.status_code == 409


def test_marker_parsing_tolerance_and_rules():
    blocks = tickets.parse_create_blocks(
        "【任务单】标题:甲\n负责人: muse-a\n详情:做甲\n【任务单】\n"
        "标题：乙\n负责人：@muse-b\n详情：\n做乙")
    assert blocks == [
        {"title": "甲", "handle": "muse-a", "detail": "做甲"},
        {"title": "乙", "handle": "muse-b", "detail": "做乙"},
    ]
    assert tickets.parse_complete_blocks("【任务完成 7】好了") == [(7, "好了")]
    assert tickets.parse_review_blocks("【任务审查 #7 驳回】不行") == [(7, False, "不行")]
    assert "任务完成 #单号" in DEFAULT_TEAM_RULES
    assert "任务审查 #单号" in DEFAULT_TEAM_RULES
    assert "首选接口" in DEFAULT_TEAM_RULES
    assert "/api/agent-api/tickets" in DEFAULT_TEAM_RULES
    assert "标记备用" in DEFAULT_TEAM_RULES
    for legacy in ("任务单开始", "任务完成开始", "任务审查开始",
                   "【任务单】", "【任务完成", "【任务审查"):
        assert legacy not in DEFAULT_TEAM_RULES


def _feedback_texts(channel_id):
    with SessionLocal() as db:
        return [
            m.content for m in db.scalars(
                select(Message).where(
                    Message.channel_id == channel_id,
                    Message.sender_type == "system",
                ).order_by(Message.id)
            ).all()
            if (m.meta or {}).get("ticket_marker_feedback")
        ]


def test_marker_failures_are_visible_in_channel(
    client, admin_headers, agent_factory
):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    # Format error: missing assignee/detail labels.
    _post_as(boss["id"], channel["id"], "【任务单】\n标题：只有标题\n【/任务单】")
    # Unknown assignee.
    _post_as(boss["id"], channel["id"],
             "【任务单】\n标题：找人\n负责人：@nobody-here\n详情：做事\n【/任务单】")
    # Non-supervisor trying to create.
    _post_as(worker["id"], channel["id"],
             f"【任务单】\n标题：越权\n负责人：@{worker['handle']}\n详情：做事\n【/任务单】")
    # Completion for a nonexistent ticket.
    _post_as(worker["id"], channel["id"], "【任务完成 #999999】\n结果\n【/任务完成】")
    texts = _feedback_texts(channel["id"])
    assert len(texts) == 4, texts
    assert "缺少负责人、详情" in texts[0]
    assert "三行块" in texts[0] and "/api/agent-api/tickets" in texts[0]
    assert "【任务单】" not in texts[0]
    assert "@nobody-here 不存在" in texts[1]
    assert "只有频道主管" in texts[2]
    assert "#999999 不存在" in texts[3]
    with SessionLocal() as db:
        assert db.scalar(select(Task).where(
            Task.channel_id == channel["id"])) is None


def test_malformed_review_and_complete_markers_feedback(
    client, admin_headers, agent_factory
):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    _post_as(boss["id"], channel["id"], "【任务审查 #12】\n忘了写通过打回\n【/任务审查】")
    _post_as(worker["id"], channel["id"], "【任务完成】\n忘了写单号\n【/任务完成】")
    texts = _feedback_texts(channel["id"])
    assert len(texts) == 2, texts
    assert "任务审查标记未生效" in texts[0] and "通过" in texts[0]
    assert "任务审查 #单号 通过" in texts[0]
    assert "/api/agent-api/tickets/{id}/review" in texts[0]
    assert "任务完成标记未生效" in texts[1] and "#单号" in texts[1]
    assert "任务完成 #单号" in texts[1]
    assert "/api/agent-api/tickets/{id}/complete" in texts[1]
    assert "【任务审查" not in texts[0] and "【任务完成" not in texts[1]


def test_bare_block_without_marker_creates_for_role_supervisor(
    client, admin_headers, agent_factory
):
    """One supervisor determination: legacy divergence fails visibly.

    Default agent elsewhere + supervisor role here used to create via a
    ticket-only union while routing/workspace obeyed the default. Now
    the marker is refused with a notice naming the one supervisor, and
    re-designating through the API (which syncs both) restores it.
    """
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    with SessionLocal() as db:
        # Legacy divergence, as stored before designations were synced.
        db.get(Channel, channel["id"]).default_agent_id = worker["id"]
        db.commit()
    _post_as(boss["id"], channel["id"],
             f"实测建单：\n\n\n标题：裸块任务\n负责人：@{worker['handle']}\n"
             "详情：标记行被剥掉也要建单。")
    with SessionLocal() as db:
        assert db.scalar(select(Task).where(
            Task.channel_id == channel["id"])) is None
        notices = list(db.scalars(select(Message).where(
            Message.channel_id == channel["id"],
            Message.sender_type == "system")).all())
        assert any("只有频道主管" in n.content and worker["handle"] in n.content
                   for n in notices)
    # Admin re-designates boss; both designations sync and create works.
    response = client.patch(
        f"/api/channels/{channel['id']}",
        json={"default_agent_id": boss["id"]}, headers=admin_headers)
    assert response.status_code == 200, response.text
    _post_as(boss["id"], channel["id"],
             f"实测建单：\n\n\n标题：裸块任务\n负责人：@{worker['handle']}\n"
             "详情：标记行被剥掉也要建单。")
    with SessionLocal() as db:
        task = db.scalar(select(Task).where(Task.channel_id == channel["id"]))
        assert task is not None and task.title == "裸块任务"
        assert task.assignee_agent_id == worker["id"]


def test_bare_complete_review_and_dedupe(client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    block = (f"标题：裸格式单\n负责人：@{worker['handle']}\n详情：做事")
    _post_as(boss["id"], channel["id"], block)
    _post_as(boss["id"], channel["id"], f"复述一下：\n{block}")
    with SessionLocal() as db:
        tasks = list(db.scalars(select(Task).where(
            Task.channel_id == channel["id"])).all())
        assert len(tasks) == 1  # same title+assignee open ticket deduped
        ticket_id = tasks[0].id
    # Quoted discussion must not complete it.
    _post_as(worker["id"], channel["id"],
             f"引用讨论：\n> 任务完成 #{ticket_id}\n> 假结果")
    with SessionLocal() as db:
        assert db.get(Task, ticket_id).status in ("pending", "running")
    _post_as(worker["id"], channel["id"], f"任务完成 #{ticket_id}\n真结果")
    with SessionLocal() as db:
        assert db.get(Task, ticket_id).status == "waiting_human"
    _post_as(boss["id"], channel["id"], f"任务审查 #{ticket_id} 通过\n好")
def test_plain_text_marker_format(client, admin_headers, agent_factory):
    boss, worker, channel = _setup(client, admin_headers, agent_factory)
    _post_as(boss["id"], channel["id"],
             f"任务单开始\n标题：纯文本单\n负责人：@{worker['handle']}\n"
             "详情：避开系统标记样式\n任务单结束")
    with SessionLocal() as db:
        task = db.scalar(select(Task).where(Task.channel_id == channel["id"]))
        assert task is not None and task.title == "纯文本单"
        ticket_id = task.id
    _post_as(worker["id"], channel["id"],
             f"任务完成开始 #{ticket_id}\n结果说明\n任务完成结束")
    with SessionLocal() as db:
        assert db.get(Task, ticket_id).status == "waiting_human"
    _post_as(boss["id"], channel["id"],
             f"任务审查开始 #{ticket_id} 通过\n好\n任务审查结束")
    with SessionLocal() as db:
        assert db.get(Task, ticket_id).status == "done"


def test_ticket_wording_teaches_api_first_bare_fallback():
    """Rules + task prompts (direct & hosted) teach one format only."""
    task = SimpleNamespace(id=42, title="文案单", instruction="统一文案")
    direct = prompting._task_prompt(task)
    agent = SimpleNamespace(handle="boss", system_prompt="", model_id="mock")
    hosted_system = hosted_runner._system_prompt(agent, {})
    hosted_task = hosted_runner._build_messages(
        agent, task, {"tier1": [], "tier3": []})[-1]["content"]
    for text in (DEFAULT_TEAM_RULES, hosted_system):
        assert "首选接口" in text and "标记备用" in text
        assert "标题：/负责人：@handle/详情：" in text
        assert "任务完成 #单号" in text and "任务审查 #单号" in text
    for text in (direct, hosted_task):
        assert "/api/agent-api/tickets/42/complete" in text
        assert "任务完成 #42" in text
    for text in (DEFAULT_TEAM_RULES, direct, hosted_system, hosted_task):
        for legacy in ("任务单开始", "任务完成开始", "任务审查开始",
                       "任务单结束", "任务完成结束", "任务审查结束",
                       "【任务单】", "【任务完成", "【任务审查"):
            assert legacy not in text, (legacy, text)
