"""Agent API (per-agent token + permission whitelist) and admin panel."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Header, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.logging_config import audit
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.models import Agent, Channel, ChannelMember, Message, Task, User
from app.routes.deps import require_admin
from app.schemas.common import Data
from app.services import (
    agent_api_service, agent_avatar_service, bridge_service, channel_service,
    media_service, rules_service, task_service, task_ticket_service as tickets,
)
from app.schemas.task import TaskReviewRequest

router = APIRouter(tags=["agent-api"])


class TicketCreateIn(BaseModel):
    channel_id: int
    title: str
    detail: str
    assignee_handle: str


class TicketCompleteIn(BaseModel):
    result: str


class TicketReviewIn(BaseModel):
    approved: bool
    note: str = ""


class GlobalRulesIn(BaseModel):
    content: str


class PermissionsIn(BaseModel):
    permissions: dict | None = None
    key: str | None = None
    enabled: bool | None = None


def _auth(db: Session, authorization: str | None, permission: str):
    agent, row = agent_api_service.authenticate(db, authorization)
    agent_api_service.require_permission(row, permission)
    return agent


def _member_channel(db: Session, channel_id: int, agent: Agent) -> Channel:
    channel = channel_service.get_channel(db, channel_id)
    member = db.scalar(select(ChannelMember.id).where(
        ChannelMember.channel_id == channel_id,
        ChannelMember.agent_id == agent.id,
        ChannelMember.channel_role != "observer",
    ))
    if member is None:
        raise ForbiddenError("不是该频道成员")
    return channel


@router.post("/api/agent-api/tickets", response_model=Data[dict], status_code=201)
async def create_ticket(
    payload: TicketCreateIn,
    authorization: str | None = Header(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict:
    """Supervisor creates a ticket; card + queued run like the marker path.

    Retries carrying the same Idempotency-Key return the original
    ticket (created=false) instead of queueing duplicate work.
    """
    agent = _auth(db, authorization, "tickets.create")
    channel = _member_channel(db, payload.channel_id, agent)
    if not tickets._is_ticket_supervisor(db, channel, agent):
        raise ForbiddenError("只有频道主管能建单")
    assignee = db.scalar(select(Agent).where(
        Agent.handle == payload.assignee_handle.lstrip("@")))
    if assignee is None:
        raise ConflictError(f"负责人 @{payload.assignee_handle} 不存在")
    task, card, run, created = tickets.create_ticket(
        db, channel, title=payload.title, detail=payload.detail,
        assignee=assignee, created_by=f"agent:{agent.handle}",
        sender_type="agent", sender_id=agent.id, sender_name=agent.handle,
        idempotency_key=idempotency_key)
    if created:
        await bridge_service.broadcast_message_result(
            db, card, {"ticket_updates": [tickets.ticket_to_dict(db, task)],
                       "ticket_run_ids": [run.id]})
    return {"data": {**tickets.ticket_to_dict(db, task), "created": created}}


@router.get("/api/agent-api/tickets", response_model=Data[dict])
def list_tickets(
    channel_id: int,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    agent = _auth(db, authorization, "tickets.read")
    _member_channel(db, channel_id, agent)
    return {"data": {"items": tickets.list_tickets(db, channel_id)}}


@router.post("/api/agent-api/tickets/{ticket_id}/complete", response_model=Data[dict])
async def complete_ticket(
    ticket_id: int,
    payload: TicketCompleteIn,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    """Assignee writes back their own ticket result."""
    agent = _auth(db, authorization, "tickets.complete")
    task = db.get(Task, ticket_id)
    if task is None:
        raise NotFoundError("任务单不存在")
    if task.assignee_agent_id != agent.id:
        raise ForbiddenError("只能回写自己的任务单")
    if task.status not in ("pending", "running", "rejected"):
        # Never report success for a completion that cannot take effect.
        raise ConflictError(
            f"任务单当前状态 {task.status}，不在可完成状态")
    channel = channel_service.get_channel(db, task.channel_id)
    message = Message(
        channel_id=channel.id, sender_type="agent", sender_id=agent.id,
        sender_name=agent.handle, msg_type="chat",
        content=f"任务完成 #{ticket_id}\n{payload.result}",
        mentions_json="[]", hop_count=1, meta_json="{}")
    db.add(message)
    db.commit()
    outcome = {"created": [], "updated": [], "card_message_ids": [],
               "run_ids": [], "feedback_message_ids": [], "errors": []}
    tickets._complete_ticket(db, channel, message, agent, ticket_id,
                             payload.result, outcome)
    await bridge_service.broadcast_message_result(db, message, {
        "ticket_updates": outcome["updated"],
        "ticket_run_ids": outcome["run_ids"],
        "ticket_feedback_message_ids": outcome["feedback_message_ids"],
    })
    if not any(item.get("id") == ticket_id for item in outcome["updated"]):
        # Lost a race / validation inside _complete_ticket: the ticket
        # did not move, so the API must not claim success.
        db.expire_all()
        current = tickets.get_ticket(db, channel.id, ticket_id)
        raise ConflictError(
            f"任务单当前状态 {current.status}，完成回写未生效")
    return {"data": tickets.ticket_to_dict(db, tickets.get_ticket(
        db, channel.id, ticket_id))}


@router.post("/api/agent-api/tickets/{ticket_id}/review", response_model=Data[dict])
async def review_ticket(
    ticket_id: int,
    payload: TicketReviewIn,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    """Supervisor or reviewer approves/rejects a ticket in review."""
    agent = _auth(db, authorization, "tickets.review")
    task = db.get(Task, ticket_id)
    if task is None:
        raise NotFoundError("任务单不存在")
    channel = channel_service.get_channel(db, task.channel_id)
    if not tickets._can_review(db, channel, agent, task):
        raise ForbiddenError("只有频道主管或审查者能审查（审查者不能审自己的单）")
    if task.status != "waiting_human":
        raise ConflictError(f"任务单当前状态 {task.status}，不在可审查状态")
    reviewed, runs, _woken = task_service.review_task(
        db, task.id,
        TaskReviewRequest(
            action="approve" if payload.approved else "reject",
            note=payload.note),
        actor=agent.handle)
    if payload.note and payload.approved:
        reviewed.review_note = payload.note
        db.commit()
    audit("ticket.reviewed", actor=agent.handle, channel_id=channel.id,
          ticket_id=task.id, approved=payload.approved)
    return {"data": tickets.ticket_to_dict(db, reviewed)}


@router.post("/api/agent-api/avatar", response_model=Data[dict])
async def upload_avatar(
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    """Upload own avatar image; identity is token-bound, own only."""
    agent = _auth(db, authorization, "avatar.upload")
    # Bounded read: never pull an unbounded upload into memory.
    data = await file.read(media_service.MAX_UPLOAD_BYTES + 1)
    saved = media_service.save_bytes(
        data, file.filename or "avatar.png", file.content_type or "")
    if saved.get("kind") != "image":
        raise ConflictError("头像必须是图片文件")
    result = agent_avatar_service.set_avatar(db, agent, saved["file_id"])
    await bridge_service.broadcast_agent_updated(db, agent)
    return {"data": result}


@router.get("/api/agent-api/rules", response_model=Data[dict])
def read_global_rules(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    """Supervisor reads the global layer before editing it (rules.write)."""
    _auth(db, authorization, "rules.write")
    return {"data": rules_service.global_rules_dict(db)}


@router.put("/api/agent-api/rules", response_model=Data[dict])
def write_global_rules(
    payload: GlobalRulesIn,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    """Channel supervisor updates the global layer; members are refused.

    Permission whitelist first, then identity: even a member granted
    rules.write by admin cannot write unless they supervise a channel.
    The system baseline is code-only and never part of this payload.
    """
    agent = _auth(db, authorization, "rules.write")
    if not agent_api_service.is_supervisor_anywhere(db, agent):
        raise ForbiddenError("只有频道主管能改全局规则")
    rules_service.update_global_rules(db, payload.content, f"agent:{agent.handle}")
    return {"data": rules_service.global_rules_dict(db)}


# --- admin panel -----------------------------------------------------------

def _agent_or_404(db: Session, agent_id: int) -> Agent:
    agent = db.get(Agent, agent_id)
    if agent is None:
        raise NotFoundError("智能体不存在")
    return agent


@router.get("/api/agents/{agent_id}/api-access", response_model=Data[dict])
def panel_token(
    agent_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    agent = _agent_or_404(db, agent_id)
    return {"data": agent_api_service.panel_dict(
        agent_api_service.get_token_row(db, agent_id),
        agent_api_service.is_supervisor_anywhere(db, agent),
        agent_api_service.is_reviewer_anywhere(db, agent))}


@router.put("/api/agents/{agent_id}/api-access/permissions", response_model=Data[dict])
def panel_permissions(
    agent_id: int,
    payload: PermissionsIn,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    agent = _agent_or_404(db, agent_id)
    changes = dict(payload.permissions or {})
    if payload.key is not None and payload.enabled is not None:
        changes[payload.key] = payload.enabled
    row = agent_api_service.set_permissions(db, agent, changes)
    return {"data": agent_api_service.panel_dict(
        row, agent_api_service.is_supervisor_anywhere(db, agent),
        agent_api_service.is_reviewer_anywhere(db, agent))}


@router.post("/api/agents/{agent_id}/api-access/rotate", response_model=Data[dict])
def panel_rotate(
    agent_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    """Rotate: plaintext goes only to the VM config, never to the browser."""
    agent = _agent_or_404(db, agent_id)
    _token, row = agent_api_service.rotate_token(db, agent)
    return {"data": agent_api_service.panel_dict(
        row, agent_api_service.is_supervisor_anywhere(db, agent),
        agent_api_service.is_reviewer_anywhere(db, agent))}


@router.post("/api/agents/{agent_id}/api-access/revoke", response_model=Data[dict])
def panel_revoke(
    agent_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    agent = _agent_or_404(db, agent_id)
    row = agent_api_service.revoke_token(db, agent)
    return {"data": agent_api_service.panel_dict(
        row, agent_api_service.is_supervisor_anywhere(db, agent),
        agent_api_service.is_reviewer_anywhere(db, agent))}
