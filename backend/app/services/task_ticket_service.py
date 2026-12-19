"""Lightweight task tickets on top of the existing Task table.

Preferred channel is the agent API (/api/agent-api/tickets …). The marker
fallback taught to agents is the bare format (simple, tolerant, never
swallows text):

    标题：右栏精简 A
    负责人：@muse-26ty
    详情：Markdown 详情……

    任务完成 #12
    结果 Markdown……

    任务审查 #12 通过
    审查意见……

打回把「通过」换成「打回」。Legacy bracket / start-end markers are still
parsed for compatibility but no longer taught. Unparseable blocks are
ignored and the message is delivered untouched.

Status mapping onto Task.status:
    todo=pending, in_progress=running, in_review=waiting_human,
    done=done, cancelled=cancelled, failed=failed, and rejected is a
    pending task carrying a review rejection (until its run starts again).
"""

from __future__ import annotations

import json
import logging
import re

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError
from app.core.logging_config import audit
from app.models import Agent, AgentRun, Channel, ChannelMember, Message, Task
from app.models.base import utcnow
from app.schemas.task import TaskReviewRequest
from app.services import shared_workspace_service, supervisor_service, task_service

logger = logging.getLogger(__name__)

# Two marker styles: bracketed (original) and plain-text lines. The plain
# style avoids system-marker-looking text that appears to be stripped
# before replies reach Hub (live evidence 2026-12-18).
_CREATE_RE = re.compile(
    r"(?:【任务单】|任务单开始\s*\n)(.*?)"
    r"(?:【/任务单】|【任务单结束】|任务单结束|(?=【任务(?:单|完成|审查))|(?=任务(?:单|完成|审查)开始)|$)",
    re.DOTALL,
)
_COMPLETE_RE = re.compile(
    r"(?:【任务完成\s*#?\s*(\d+)\s*】|任务完成开始\s*#?\s*(\d+)\s*\n)(.*?)"
    r"(?:【/任务完成】|任务完成结束|(?=【任务(?:单|完成|审查))|(?=任务(?:单|完成|审查)开始)|$)",
    re.DOTALL,
)
_REVIEW_RE = re.compile(
    r"(?:【任务审查\s*#?\s*(\d+)\s*(通过|批准|打回|驳回|approve|reject)\s*】"
    r"|任务审查开始\s*#?\s*(\d+)\s*(通过|批准|打回|驳回|approve|reject)\s*\n)"
    r"(.*?)(?:【/任务审查】|任务审查结束|(?=【任务(?:单|完成|审查))|(?=任务(?:单|完成|审查)开始)|$)",
    re.DOTALL | re.IGNORECASE,
)
_APPROVE_WORDS = {"通过", "批准", "approve"}
_STATUS_ORDER = {
    "in_progress": 0, "in_review": 1, "rejected": 2, "todo": 3,
    "done": 4, "cancelled": 5, "failed": 6,
}
OPEN_RAW_STATUSES = ("pending", "running", "waiting_human")


def ticket_status(task: Task) -> str:
    """Map a Task row onto the lightweight ticket status vocabulary."""
    if task.status == "pending":
        if (task.current_step or "").startswith("已打回"):
            return "rejected"
        return "todo"
    return {
        "running": "in_progress",
        "waiting_human": "in_review",
        "done": "done",
        "cancelled": "cancelled",
        "failed": "failed",
    }.get(task.status, task.status)


def _card_message_id(db: Session, task_id: int) -> int | None:
    return db.scalar(
        select(Message.id)
        .where(Message.task_id == task_id, Message.msg_type == "task_card")
        .order_by(Message.id.asc())
        .limit(1)
    )


def ticket_to_dict(db: Session, task: Task) -> dict:
    """Serialize one ticket with only the lightweight fields exposed."""
    assignee = db.get(Agent, task.assignee_agent_id) if task.assignee_agent_id else None
    return {
        "id": task.id,
        "channel_id": task.channel_id,
        "title": task.title,
        "detail": task.instruction,
        "result": task.result_summary,
        "review_note": task.review_note,
        "status": ticket_status(task),
        "raw_status": task.status,
        "assignee_agent_id": task.assignee_agent_id,
        "assignee_handle": assignee.handle if assignee else None,
        "assignee": (
            {"id": assignee.id, "handle": assignee.handle,
             "display_name": assignee.display_name}
            if assignee else None
        ),
        "created_by": task.created_by,
        "source_message_id": task.source_message_id,
        "card_message_id": _card_message_id(db, task.id),
        "created_at": task.created_at,
        "updated_at": task.updated_at,
    }


def list_tickets(
    db: Session, channel_id: int, status: str | None = None, limit: int = 200
) -> list[dict]:
    """Channel tickets, active groups first, newest update first inside."""
    rows = list(db.scalars(
        select(Task).where(Task.channel_id == channel_id)
        .order_by(Task.updated_at.desc(), Task.id.desc()).limit(limit)
    ).all())
    tickets = [ticket_to_dict(db, task) for task in rows]
    if status:
        tickets = [item for item in tickets if item["status"] == status]
    tickets.sort(key=lambda item: _STATUS_ORDER.get(item["status"], 99))
    return tickets


def get_ticket(db: Session, channel_id: int, ticket_id: int) -> Task:
    """Fetch one ticket scoped to its channel."""
    task = db.get(Task, ticket_id)
    if task is None or task.channel_id != channel_id:
        raise NotFoundError("任务单不存在")
    return task


def _member_agent(db: Session, channel: Channel, agent: Agent) -> bool:
    return db.scalar(select(ChannelMember.id).where(
        ChannelMember.channel_id == channel.id,
        ChannelMember.agent_id == agent.id,
        ChannelMember.channel_role != "observer",
    )) is not None


def _existing_ticket_parts(db: Session, existing: Task):
    """Return (task, card, run, False) for a deduped ticket."""
    card = db.get(Message, _card_message_id(db, existing.id))
    run = db.scalar(select(AgentRun).where(
        AgentRun.task_id == existing.id
    ).order_by(AgentRun.id.desc()))
    return existing, card, run, False


def _idempotent_existing(db: Session, channel: Channel, created_by: str,
                         key: str | None) -> Task | None:
    """Find the ticket a previous Idempotency-Key already created."""
    if key is None:
        return None
    return db.scalar(select(Task).where(
        Task.channel_id == channel.id,
        Task.created_by == created_by[:64],
        Task.idempotency_key == key,
    ))


def create_ticket(
    db: Session, channel: Channel, *, title: str, detail: str, assignee: Agent,
    created_by: str, source_message_id: int | None = None,
    sender_type: str = "human", sender_id: int | None = None,
    sender_name: str = "admin", idempotency_key: str | None = None,
) -> tuple[Task, Message, AgentRun, bool]:
    """Create one ticket, publish its @assignee card and queue the task run."""
    title = title.strip()[:200]
    detail = detail.strip()[:20000]
    if not title or not detail:
        raise ConflictError("任务单标题和详情不能为空")
    if not _member_agent(db, channel, assignee):
        raise ConflictError(f"负责人 @{assignee.handle} 不是本频道成员")
    key = (idempotency_key or "").strip() or None
    if key is not None and len(key) > 128:
        raise ConflictError("Idempotency-Key 不能超过 128 字符")
    existing = _idempotent_existing(db, channel, created_by, key)
    if existing is not None:
        return _existing_ticket_parts(db, existing)
    if source_message_id is not None:
        existing = db.scalar(select(Task).where(
            Task.source_message_id == source_message_id,
            Task.title == title,
            Task.assignee_agent_id == assignee.id,
        ))
        if existing is None:
            # Bare-block quote/repeat guard: same title+assignee still open
            # in this channel is the same ticket, not a new one.
            existing = db.scalar(select(Task).where(
                Task.channel_id == channel.id,
                Task.title == title,
                Task.assignee_agent_id == assignee.id,
                Task.status.in_(OPEN_RAW_STATUSES),
            ).order_by(Task.id.desc()))
        if existing is not None:
            return _existing_ticket_parts(db, existing)
    task = Task(
        channel_id=channel.id, title=title, instruction=detail,
        assignee_agent_id=assignee.id, status="pending", review_mode="human",
        source_message_id=source_message_id, created_by=created_by[:64],
        current_step="待负责人开始", idempotency_key=key,
    )
    db.add(task)
    try:
        db.flush()
    except IntegrityError:
        # Concurrent retry with the same Idempotency-Key won the race.
        db.rollback()
        existing = _idempotent_existing(db, channel, created_by, key)
        if existing is None:
            raise
        return _existing_ticket_parts(db, existing)
    task_service.record_event(db, task.id, "ticket_created", created_by, {
        "assignee_agent_id": assignee.id, "source_message_id": source_message_id,
    })
    card = Message(
        channel_id=channel.id, sender_type=sender_type, sender_id=sender_id,
        sender_name=sender_name, msg_type="task_card",
        content=f"📋 任务单 #{task.id}：{title}\n@{assignee.handle}\n\n{detail}",
        mentions_json=json.dumps([assignee.handle], ensure_ascii=False),
        task_id=task.id, hop_count=0,
        meta_json=json.dumps({"task_ticket": True}, ensure_ascii=False),
    )
    db.add(card)
    db.flush()
    run = AgentRun(
        channel_id=channel.id, trigger_message_id=card.id, task_id=task.id,
        agent_id=assignee.id, trigger_type="task", status="queued", hop_count=0,
    )
    db.add(run)
    db.commit()
    audit("ticket.created", actor=created_by, channel_id=channel.id,
          ticket_id=task.id, assignee_agent_id=assignee.id)
    db.refresh(task)
    db.refresh(card)
    db.refresh(run)
    return task, card, run, True


def parse_create_blocks(content: str) -> list[dict]:
    """Extract {title, handle, detail} from 任务单 blocks; skip bad blocks."""
    blocks = []
    for match in _CREATE_RE.finditer(content or ""):
        parsed = _parse_create_block(match.group(1))
        if parsed is not None:
            blocks.append(parsed)
    return blocks


def _parse_create_block(body: str) -> dict | None:
    title = ""
    handle = ""
    detail_lines: list[str] = []
    in_detail = False
    for line in body.strip().splitlines():
        stripped = line.strip()
        if not in_detail:
            title_match = re.match(r"标题\s*[:：]\s*(.+)", stripped)
            owner_match = re.match(
                r"(?:负责人|指派给|assignee)\s*[:：]\s*@?([A-Za-z0-9][A-Za-z0-9_-]*)",
                stripped, re.IGNORECASE,
            )
            detail_match = re.match(r"(?:详情|要求|说明)\s*[:：]\s*(.*)", stripped)
            if title_match and not title:
                title = title_match.group(1).strip()
                continue
            if owner_match and not handle:
                handle = owner_match.group(1).strip()
                continue
            if detail_match:
                in_detail = True
                if detail_match.group(1).strip():
                    detail_lines.append(detail_match.group(1))
                continue
        detail_lines.append(line)
    detail = "\n".join(detail_lines).strip()
    if not title or not handle or not detail:
        return None
    return {"title": title, "handle": handle, "detail": detail}


_BARE_CREATE_RE = re.compile(
    r"(?:^|\n)\s*标题\s*[:：]\s*(.+)\n\s*(?:负责人|指派给|assignee)\s*[:：]\s*@?([A-Za-z0-9][A-Za-z0-9_-]*)\s*\n\s*(?:详情|要求|说明)\s*[:：]\s*(.+?)(?=\n\s*\n|$)",
    re.DOTALL | re.IGNORECASE,
)


def parse_bare_create_blocks(content: str) -> list[dict]:
    """Ticket blocks whose marker line was stripped before reaching Hub.

    Live evidence 2026-12-18: supervisor ticket messages arrived with the
    marker line missing (blank line, then 标题/负责人/详情), so neither
    creation nor feedback triggered. A bare labelled block from the
    supervisor is unambiguous enough to create from.
    """
    return [
        {"title": m.group(1).strip(), "handle": m.group(2).strip(),
         "detail": m.group(3).strip()}
        for m in _BARE_CREATE_RE.finditer(content or "")
        if m.group(1).strip() and m.group(3).strip()
    ]


_BARE_COMPLETE_RE = re.compile(
    r"(?:^|\n)任务完成\s*#\s*(\d+)\s*\n(.*?)(?=\n任务(?:完成|审查)\s*#|\n【任务|$)",
    re.DOTALL,
)
_BARE_REVIEW_RE = re.compile(
    r"(?:^|\n)任务审查\s*#\s*(\d+)\s*(通过|批准|打回|驳回|approve|reject)\s*(?:\n(.*))?(?=\n任务(?:完成|审查)\s*#|\n【任务|$)",
    re.DOTALL | re.IGNORECASE,
)
_FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)


def _unquoted(content: str) -> str:
    """Drop fenced code and quoted lines so discussion never triggers."""
    text = _FENCE_RE.sub("", content or "")
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith(">"))


def parse_bare_complete_blocks(content: str) -> list[tuple[int, str]]:
    """Plain `任务完成 #id` line + result, when bracket markers are stripped."""
    return [
        (int(m.group(1)), m.group(2).strip())
        for m in _BARE_COMPLETE_RE.finditer(_unquoted(content))
    ]


def parse_bare_review_blocks(content: str) -> list[tuple[int, bool, str]]:
    """Plain `任务审查 #id 通过|打回` line + note."""
    return [
        (int(m.group(1)), m.group(2).lower() in _APPROVE_WORDS,
         (m.group(3) or "").strip())
        for m in _BARE_REVIEW_RE.finditer(_unquoted(content))
    ]


def _is_ticket_supervisor(db: Session, channel: Channel, agent: Agent) -> bool:
    """Only the channel's one supervisor may create tickets.

    Designations are kept in sync on write (see supervisor_service), so
    the old "default OR supervisor role" union -- two people holding
    ticket rights while routing/workspace obeyed only one -- is gone.
    """
    return supervisor_service.is_channel_supervisor(db, channel, agent.id)


def _can_review(db: Session, channel: Channel, agent: Agent, task: Task) -> bool:
    """Supervisor, or reviewer role (never own ticket)."""
    return supervisor_service.can_review_ticket(db, channel, agent, task)


def parse_complete_blocks(content: str) -> list[tuple[int, str]]:
    return [
        (int(m.group(1) or m.group(2)), m.group(3).strip())
        for m in _COMPLETE_RE.finditer(content or "")
    ]


def parse_review_blocks(content: str) -> list[tuple[int, bool, str]]:
    return [
        (
            int(m.group(1) or m.group(3)),
            (m.group(2) or m.group(4)).lower() in _APPROVE_WORDS,
            m.group(5).strip(),
        )
        for m in _REVIEW_RE.finditer(content or "")
    ]


def _cancel_duplicate_mentions(db: Session, message_id: int, agent_ids: set[int]) -> None:
    """The ticket card/run already wakes the assignee; drop plain @ runs."""
    if not agent_ids:
        return
    db.execute(
        update(AgentRun)
        .where(
            AgentRun.trigger_message_id == message_id,
            AgentRun.agent_id.in_(agent_ids),
            AgentRun.task_id.is_(None),
            AgentRun.status == "queued",
        )
        .values(status="cancelled", finished_at=utcnow(),
                error_detail="superseded_by_ticket")
    )
    db.commit()


def _complete_ticket(
    db: Session, channel: Channel, message: Message, agent: Agent,
    ticket_id: int, result: str, outcome: dict,
) -> None:
    task = db.get(Task, ticket_id)
    if task is None or task.channel_id != channel.id:
        _feedback(db, channel.id,
                  f"⚠️ 任务完成标记未生效：任务单 #{ticket_id} 不存在。", outcome)
        return
    if task.assignee_agent_id != agent.id:
        _feedback(
            db, channel.id,
            f"⚠️ 任务完成标记未生效：#{ticket_id} 的负责人不是 @{agent.handle}。",
            outcome)
        return
    if task.status not in ("pending", "running"):
        _feedback(
            db, channel.id,
            f"⚠️ 任务完成标记未生效：#{ticket_id} 当前状态 {task.status}，"
            "不在可完成状态。", outcome)
        return
    cleaned = task_service.apply_result_guardrails(db, task, result or "（无结果说明）")
    claimed = db.execute(
        update(Task)
        .where(Task.id == task.id, Task.status.in_(("pending", "running")))
        .values(
            status="waiting_human", result_summary=cleaned[:20000],
            progress=90, current_step="待主管审查",
            lease_token=None, lease_expires_at=None, updated_at=utcnow(),
        )
    )
    if not claimed.rowcount:
        db.rollback()
        return
    task_service.record_event(db, task.id, "ticket_completed", agent.handle, {
        "message_id": message.id,
    })
    db.commit()
    audit("ticket.completed", actor=agent.handle, channel_id=channel.id,
          ticket_id=task.id)
    outcome["updated"].append(ticket_to_dict(db, get_ticket(db, channel.id, task.id)))
    _wake_supervisor_for_review(db, channel, message, agent, outcome)


def _wake_supervisor_for_review(
    db: Session, channel: Channel, message: Message, agent: Agent, outcome: dict
) -> None:
    supervisor = shared_workspace_service.supervisor_agent(db, channel)
    if supervisor is None or supervisor.id == agent.id:
        return
    already = db.scalar(select(AgentRun.id).where(
        AgentRun.trigger_message_id == message.id,
        AgentRun.agent_id == supervisor.id,
        AgentRun.status.in_(("queued", "running")),
    ))
    if already is not None:
        return
    run = AgentRun(
        channel_id=channel.id, trigger_message_id=message.id,
        agent_id=supervisor.id, trigger_type="mention", status="queued",
        hop_count=(message.hop_count or 0) + 1,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    outcome["run_ids"].append(run.id)


def _review_ticket(
    db: Session, channel: Channel, message: Message, agent: Agent,
    ticket_id: int, approved: bool, note: str, outcome: dict,
) -> None:
    task = db.get(Task, ticket_id)
    if task is None or task.channel_id != channel.id:
        _feedback(db, channel.id,
                  f"⚠️ 任务审查标记未生效：任务单 #{ticket_id} 不存在。", outcome)
        return
    if task.status == "waiting_human":
        if not _can_review(db, channel, agent, task):
            _feedback(
                db, channel.id,
                f"⚠️ 任务审查标记未生效：@{agent.handle} 不能审查 #{ticket_id}"
                "（只有频道主管或审查者能审查，审查者不能审自己的单）。",
                outcome)
            return
        reviewed, runs, _woken = task_service.review_task(
            db, task.id,
            TaskReviewRequest(action="approve" if approved else "reject", note=note),
            actor=agent.handle,
        )
        if note and approved:
            reviewed.review_note = note
            db.commit()
        outcome["run_ids"].extend(run.id for run in runs)
        outcome["updated"].append(ticket_to_dict(db, reviewed))
        audit("ticket.reviewed", actor=agent.handle, channel_id=channel.id,
              ticket_id=task.id, approved=approved)
        if not approved and reviewed.assignee_agent_id:
            _cancel_duplicate_mentions(db, message.id, {reviewed.assignee_agent_id})
        return
    if approved and task.status in ("pending", "running"):
        if not _is_ticket_supervisor(db, channel, agent):
            _feedback(
                db, channel.id,
                f"⚠️ 任务审查标记未生效：#{ticket_id} 还在进行中，"
                "只有频道主管能关单，审查者只能审查待审查的单。",
                outcome)
            return
        close_ticket(db, channel.id, task.id, note=note, actor=agent.handle)
        outcome["updated"].append(
            ticket_to_dict(db, get_ticket(db, channel.id, task.id))
        )
        return
    _feedback(
        db, channel.id,
        f"⚠️ 任务审查标记未生效：#{ticket_id} 当前状态 {task.status}，"
        "不在可审查状态。", outcome)


def _feedback(db: Session, channel_id: int, text: str, outcome: dict) -> None:
    """Post a visible system notice so marker failures are never silent."""
    notice = Message(
        channel_id=channel_id, sender_type="system", sender_id=None,
        sender_name="system", msg_type="system", content=text,
        mentions_json="[]", hop_count=0,
        meta_json=json.dumps({"ticket_marker_feedback": True}, ensure_ascii=False),
    )
    db.add(notice)
    db.commit()
    outcome.setdefault("feedback_message_ids", []).append(notice.id)
    outcome.setdefault("errors", []).append(text)


def _create_block_problems(content: str) -> list[str]:
    """Explain why each create block failed to parse (empty when all parse)."""
    problems = []
    for match in _CREATE_RE.finditer(content or ""):
        if _parse_create_block(match.group(1)) is not None:
            continue
        body = match.group(1)
        missing = []
        if not re.search(r"标题\s*[:：]\s*\S", body):
            missing.append("标题")
        if not re.search(r"(?:负责人|指派给|assignee)\s*[:：]\s*@?\S", body, re.I):
            missing.append("负责人")
        if not re.search(r"(?:详情|要求|说明)\s*[:：]", body):
            missing.append("详情")
        problems.append(
            "格式不对，缺少" + "、".join(missing) if missing else "格式不对")
    return problems


def _bare_blocks(content: str):
    """Bare fallbacks, only when the bracket marker is absent."""
    return (
        parse_bare_create_blocks(content)
        if "【任务单】" not in content and "任务单开始" not in content else [],
        parse_bare_complete_blocks(content) if "【任务完成" not in content else [],
        parse_bare_review_blocks(content) if "【任务审查" not in content else [],
    )


def _marker_permission_feedback(
    db, channel, agent, supervisor, is_supervisor, is_reviewer,
    wants_create, wants_review, outcome,
) -> None:
    """Visible notice when create/review markers lack the role for them."""
    who = f"@{supervisor.handle}" if supervisor else "（未设置）"
    if wants_create and not is_supervisor:
        _feedback(
            db, channel.id,
            f"⚠️ 任务单标记未生效：只有频道主管 {who} 能建单，"
            f"@{agent.handle} 的标记已忽略。",
            outcome)
    if wants_review and not (is_supervisor or is_reviewer):
        _feedback(
            db, channel.id,
            f"⚠️ 任务审查标记未生效：只有频道主管 {who} 或审查者能审查，"
            f"@{agent.handle} 的标记已忽略。",
            outcome)


def process_message_markers(
    db: Session, channel: Channel, message: Message, agent: Agent
) -> dict:
    """Apply ticket markers; failures post a visible notice, never raise."""
    outcome: dict = {
        "created": [], "updated": [], "card_message_ids": [], "run_ids": [],
        "feedback_message_ids": [], "errors": [],
    }
    if channel.channel_type != "group" or not message.content:
        return outcome
    bare_blocks, bare_complete, bare_review = _bare_blocks(message.content)
    if "【任务" not in message.content and not (
            bare_blocks or bare_complete or bare_review) \
            and "任务单开始" not in message.content \
            and "任务完成开始" not in message.content \
            and "任务审查开始" not in message.content:
        return outcome
    channel_id = channel.id
    try:
        supervisor = shared_workspace_service.supervisor_agent(db, channel)
        is_supervisor = _is_ticket_supervisor(db, channel, agent)
        is_reviewer = supervisor_service.is_channel_reviewer(
            db, channel, agent.id)
        wants_create = (
            "【任务单】" in message.content or "任务单开始" in message.content
            or bool(bare_blocks))
        wants_review = (
            "【任务审查" in message.content or "任务审查开始" in message.content
            or bool(bare_review))
        _marker_permission_feedback(
            db, channel, agent, supervisor, is_supervisor, is_reviewer,
            wants_create, wants_review, outcome)
        if is_supervisor and wants_create:
            for problem in _create_block_problems(message.content):
                _feedback(
                    db, channel_id,
                    f"⚠️ 任务单未创建：{problem}。正确格式：标题：… / "
                    "负责人：@handle / 详情：… 三行块，或首选接口 "
                    "POST /api/agent-api/tickets 建单。",
                    outcome)
            for block in [*parse_create_blocks(message.content), *bare_blocks]:
                _create_from_block(db, channel, message, agent, block, outcome)
        if (is_supervisor or is_reviewer) and wants_review:
            review_blocks = [*parse_review_blocks(message.content), *bare_review]
            if not review_blocks:
                _feedback(
                    db, channel_id,
                    "⚠️ 任务审查标记未生效：格式不对，正确写法：单独一行"
                    "「任务审查 #单号 通过」或「任务审查 #单号 打回」后跟意见，"
                    "或首选接口 POST /api/agent-api/tickets/{id}/review 审查。",
                    outcome)
            for ticket_id, approved, note in review_blocks:
                _review_ticket(db, channel, message, agent, ticket_id,
                               approved, note, outcome)
        if ("【任务完成" in message.content or "任务完成开始" in message.content) \
                and not parse_complete_blocks(message.content):
            _feedback(
                db, channel_id,
                "⚠️ 任务完成标记未生效：格式不对，正确写法：单独一行"
                "「任务完成 #单号」后跟结果，或首选接口 "
                "POST /api/agent-api/tickets/{id}/complete 回写。",
                outcome)
        for ticket_id, result in [
                *parse_complete_blocks(message.content), *bare_complete]:
            _complete_ticket(db, channel, message, agent, ticket_id, result, outcome)
    except Exception as exc:  # noqa: BLE001 - marker failure must not swallow chat
        db.rollback()
        logger.exception("task ticket marker processing failed msg=%s", message.id)
        try:
            _feedback(
                db, channel_id,
                f"⚠️ 任务单标记处理失败：{type(exc).__name__}: {exc}",
                outcome)
        except Exception:  # noqa: BLE001 - feedback is best-effort
            db.rollback()
            logger.exception("ticket marker feedback failed ch=%s", channel_id)
    return outcome


def _create_from_block(db, channel, message, agent, block, outcome) -> None:
    """Create one ticket from a parsed block, with visible failure feedback."""
    assignee = db.scalar(select(Agent).where(Agent.handle == block["handle"]))
    if assignee is None:
        _feedback(
            db, channel.id,
            f"⚠️ 任务单未创建：负责人 @{block['handle']} 不存在。",
            outcome)
        return
    try:
        task, card, run, created = create_ticket(
            db, channel, title=block["title"], detail=block["detail"],
            assignee=assignee, created_by=f"agent:{agent.handle}",
            source_message_id=message.id, sender_type="agent",
            sender_id=agent.id, sender_name=agent.handle,
        )
    except ConflictError as exc:
        db.rollback()
        _feedback(db, channel.id, f"⚠️ 任务单未创建：{exc.detail}", outcome)
        return
    if created:
        outcome["created"].append(ticket_to_dict(db, task))
        outcome["card_message_ids"].append(card.id)
        outcome["run_ids"].append(run.id)
        _cancel_duplicate_mentions(db, message.id, {assignee.id})

def cancel_ticket(
    db: Session, channel_id: int, ticket_id: int, note: str = "",
    actor: str = "admin",
) -> Task:
    task = get_ticket(db, channel_id, ticket_id)
    if task.status in ("done", "cancelled"):
        raise ConflictError("任务单已结束，不能取消")
    claimed = db.execute(
        update(Task)
        .where(Task.id == task.id, Task.status.in_(
            ("pending", "running", "waiting_human", "failed")))
        .values(status="cancelled", current_step="已取消",
                review_note=note or task.review_note,
                lease_token=None, lease_expires_at=None, updated_at=utcnow())
    )
    if not claimed.rowcount:
        db.rollback()
        raise ConflictError("任务单状态已变化，请刷新")
    db.execute(
        update(AgentRun)
        .where(AgentRun.task_id == task.id,
               AgentRun.status.in_(("queued", "waiting_approval")))
        .values(status="cancelled", finished_at=utcnow(),
                error_detail="ticket_cancelled")
    )
    task_service.record_event(db, task.id, "ticket_cancelled", actor, {"note": note})
    db.commit()
    return get_ticket(db, channel_id, ticket_id)


def close_ticket(
    db: Session, channel_id: int, ticket_id: int, note: str = "",
    actor: str = "admin",
) -> Task:
    """Manual close: approve from review, or force-close an open ticket."""
    task = get_ticket(db, channel_id, ticket_id)
    if task.status == "done":
        return task
    if task.status == "cancelled":
        raise ConflictError("已取消的任务单不能关单")
    if task.status == "waiting_human":
        reviewed, _runs, _woken = task_service.review_task(
            db, task.id, TaskReviewRequest(action="approve", note=note), actor=actor,
        )
        if note:
            reviewed.review_note = note
            db.commit()
        return reviewed
    claimed = db.execute(
        update(Task)
        .where(Task.id == task.id, Task.status.in_(("pending", "running", "failed")))
        .values(status="done", progress=100, current_step="主管手动关单",
                review_note=note or task.review_note,
                lease_token=None, lease_expires_at=None, updated_at=utcnow())
    )
    if not claimed.rowcount:
        db.rollback()
        raise ConflictError("任务单状态已变化，请刷新")
    db.execute(
        update(AgentRun)
        .where(AgentRun.task_id == task.id,
               AgentRun.status.in_(("queued", "waiting_approval")))
        .values(status="cancelled", finished_at=utcnow(),
                error_detail="ticket_closed")
    )
    task_service.record_event(db, task.id, "ticket_closed", actor, {"note": note})
    db.commit()
    audit("ticket.closed", actor=actor, channel_id=channel_id,
          ticket_id=task.id)
    return get_ticket(db, channel_id, ticket_id)


def reject_ticket(
    db: Session, channel_id: int, ticket_id: int, note: str = "",
    actor: str = "admin",
) -> tuple[Task, list[AgentRun]]:
    """Manual reject from review: back to the assignee with the note."""
    task = get_ticket(db, channel_id, ticket_id)
    if task.status != "waiting_human":
        raise ConflictError("只有待审查的任务单可以打回")
    reviewed, runs, _woken = task_service.review_task(
        db, task.id, TaskReviewRequest(action="reject", note=note), actor=actor,
    )
    return reviewed, runs


def open_tickets_summary(db: Session, channel: Channel, agent_id: int) -> list[dict]:
    """Open tickets for the supervisor prompt (empty for other members)."""
    supervisor = shared_workspace_service.supervisor_agent(db, channel)
    if supervisor is None or supervisor.id != agent_id:
        return []
    rows = list(db.scalars(
        select(Task)
        .where(Task.channel_id == channel.id, Task.status.in_(OPEN_RAW_STATUSES))
        .order_by(Task.id.asc()).limit(20)
    ).all())
    summary = []
    for task in rows:
        assignee = db.get(Agent, task.assignee_agent_id) if task.assignee_agent_id else None
        summary.append({
            "id": task.id, "title": task.title, "status": ticket_status(task),
            "assignee_handle": assignee.handle if assignee else "",
            "result": (task.result_summary or "")[:200],
        })
    return summary
