"""Admin channel, membership, DM, mute and message endpoints."""

import asyncio
import logging
from types import SimpleNamespace
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.exceptions import ConflictError, NotFoundError
from app.models import Agent, AgentRun, ChannelMember, Message, User
from app.realtime.hub import manager
from app.routes.deps import bearer_scheme, require_admin
from app.schemas.channel import (
    ChannelCreate,
    ChannelMemberAdd,
    ChannelMemberOut,
    ChannelMuteOut,
    ChannelMuteRequest,
    ChannelOut,
    ChannelType,
    ChannelUpdate,
    ChannelMemberUpdate,
    ClearMessagesRequest,
    StopGeneratingRequest,
    ThreadCreate,
    ThreadOut,
    ThreadUpdate,
)
from app.schemas.common import Data, DeletedOut, Page
from app.schemas.message import MentionReadRequest, MessageCreate, MessageCreated, MessageOut, MessagePage, MessageRetryRequest, ReactionRequest
from app.schemas.secret import SecretDispatchCreate
from app.schemas.task import TicketAction, TicketCreate
from app.services import (
    admin_mention_service, agent_memory_service, agent_service, bridge_service, channel_service, context_service, export_service, live_status_service,
    message_service, muse_direct_client, native_ops_service, router_service, secret_service, task_service,
    shared_workspace_service, task_ticket_service,
)

logger = logging.getLogger("muse.channels")

router = APIRouter(
    prefix="/api/channels", tags=["channels"], dependencies=[Depends(require_admin)]
)


def _channel_out(db: Session, channel) -> ChannelOut:
    """Convert a channel row into its DTO."""
    return ChannelOut.model_validate(channel_service.channel_to_dict(db, channel))


def _message_out(message: Message) -> MessageOut:
    """Convert a message row into its DTO."""
    return MessageOut.model_validate(message)


@router.get("", response_model=Data[Page[ChannelOut]])
def list_channels(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    channel_type: ChannelType | None = Query(default=None),
    db: Session = Depends(get_db),
) -> dict:
    """List channels, optionally filtered by group/dm type."""
    channels, total = channel_service.list_channels(db, page, page_size, channel_type)
    items = [ChannelOut.model_validate(item) for item in channel_service.channels_to_dicts(db, channels)]
    return {"data": {"items": items, "total": total, "page": page, "page_size": page_size}}


@router.post("", response_model=Data[ChannelOut], status_code=201)
def create_channel(payload: ChannelCreate, db: Session = Depends(get_db)) -> dict:
    """Create a group channel."""
    channel = channel_service.create_channel(db, payload)
    return {"data": _channel_out(db, channel)}


@router.post("/dm/{agent_id}", response_model=Data[ChannelOut])
def get_or_create_dm(agent_id: int, db: Session = Depends(get_db)) -> dict:
    """Get or lazily create the 1v1 DM with an agent."""
    channel = channel_service.get_or_create_dm(db, agent_id)
    return {"data": _channel_out(db, channel)}


@router.post("/{channel_id}/members", response_model=Data[ChannelMemberOut], status_code=201)
async def add_member(
    channel_id: int, payload: ChannelMemberAdd, db: Session = Depends(get_db)
) -> dict:
    """Add an agent to a channel."""
    member = channel_service.add_member(db, channel_id, payload.agent_id, payload.auto_reply, payload.channel_role)
    agent = agent_service.get_agent(db, payload.agent_id)
    data = ChannelMemberOut(
        id=member.id, agent_id=agent.id, handle=agent.handle,
        display_name=agent.display_name, auto_reply=member.auto_reply,
        channel_role=member.channel_role, joined_at=member.joined_at,
    )
    await manager.broadcast(channel_id, "member.updated", data.model_dump(mode="json"))
    return {"data": data}


@router.delete("/{channel_id}/members/{agent_id}", response_model=Data[DeletedOut])
async def remove_member(channel_id: int, agent_id: int, db: Session = Depends(get_db)) -> dict:
    """Remove an agent from a channel."""
    channel_service.remove_member(db, channel_id, agent_id)
    await manager.broadcast(channel_id, "member.updated", {"channel_id": channel_id, "agent_id": agent_id, "removed": True})
    return {"data": DeletedOut(id=agent_id)}


@router.post("/{channel_id}/mute", response_model=Data[ChannelMuteOut])
async def mute_channel(
    channel_id: int, payload: ChannelMuteRequest, db: Session = Depends(get_db)
) -> dict:
    """Mute a channel and cancel its queued runs immediately."""
    channel, cancelled = channel_service.set_muted(db, channel_id, payload.muted)
    data = ChannelMuteOut(**channel_service.channel_to_dict(db, channel), cancelled_runs=len(cancelled))
    await manager.broadcast(
        channel.id, "channel.muted",
        {"is_muted": channel.is_muted, "cancelled_runs": len(cancelled), "cancelled_run_ids": cancelled},
    )
    return {"data": data}


@router.get("/{channel_id}/messages", response_model=Data[MessagePage])
def list_messages(
    channel_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    thread_id: int | None = Query(default=None, gt=0),
    after_id: int | None = Query(default=None, gt=0),
    before_id: int | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
) -> dict:
    """List messages with after_id priority, before_id lookback or latest page."""
    messages, total, has_more = channel_service.list_messages(
        db, channel_id, page, page_size, thread_id, after_id, before_id)
    items = [_message_out(message) for message in messages]
    return {"data": {"items": items, "total": total, "page": page,
                     "page_size": page_size, "has_more": has_more}}


def _remote_snapshot(db: Session, channel_id: int, agent_id: int) -> dict | None:
    """Snapshot the fields remote cancellation needs, without holding ORM rows."""
    agent = db.get(Agent, agent_id)
    if agent is None:
        return None
    member = db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent.id
    ))
    return {
        "agent_id": agent.id, "handle": agent.handle, "transport": agent.transport,
        "has_cookie": bool(agent.muse_cookie_enc),
        "muse_cookie_enc": agent.muse_cookie_enc, "muse_proxy_url": agent.muse_proxy_url,
        "muse_session_id": (member.meta_session_id if member is not None else None)
        or agent.muse_session_id,
    }


async def _cancel_interrupted_remote(db: Session, channel_id: int, interrupted: list[dict]) -> None:
    """Remote-cancel interrupted supervisor runs and broadcast their state."""
    for item in interrupted:
        snapshot = _remote_snapshot(db, channel_id, item["agent_id"])
        if snapshot is not None:
            await _cancel_remote_run(snapshot)
        await manager.broadcast(channel_id, "agent.run", {
            "id": item["run_id"], "agent_id": item["agent_id"], "status": "interrupted",
        })


@router.post("/{channel_id}/messages", response_model=Data[MessageCreated], status_code=201)
async def create_message(
    channel_id: int,
    payload: MessageCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> dict:
    """Post a human message and route it through mentions/DM/discuss logic."""
    channel = channel_service.get_channel(db, channel_id)
    message, result = router_service.post_human_message(db, channel, user, payload)
    await _cancel_interrupted_remote(db, channel.id, result.get("interrupted_runs") or [])
    context_service.maybe_compress_thread(db, channel.id, message.thread_id)
    data = MessageCreated(
        **MessageOut.model_validate(message).model_dump(),
        triggered_agent_ids=result["triggered_agent_ids"],
        routing_strategy=result["routing_strategy"],
        hop_limit_reached=result["hop_limit_reached"],
    )
    await bridge_service.broadcast_message_result(db, message, result)
    return {"data": data}


@router.post("/{channel_id}/messages/{message_id}/reactions", response_model=Data[dict])
async def toggle_admin_reaction(
    channel_id: int, message_id: int, payload: ReactionRequest,
    db: Session = Depends(get_db),
) -> dict:
    """Toggle admin's Hub-local emoji reaction on any message (no native toggle)."""
    channel_service.get_channel(db, channel_id)
    result = agent_memory_service.toggle_admin_reaction(
        db, channel_id, message_id, payload.emoji
    )
    message = result.pop("message")
    await manager.broadcast(
        channel_id, "message.updated", context_service.message_to_dict(message)
    )
    return {"data": {**result, "message": _message_out(message).model_dump(mode="json")}}


async def _broadcast_ticket(db: Session, channel_id: int, ticket: dict) -> None:
    await manager.broadcast(channel_id, "task.updated", ticket)
    await manager.broadcast(channel_id, "ticket.updated", ticket)


@router.get("/{channel_id}/tickets", response_model=Data[dict])
def list_tickets(
    channel_id: int, status: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> dict:
    """Lightweight ticket cards for one channel, active groups first."""
    channel_service.get_channel(db, channel_id)
    return {"data": {"items": task_ticket_service.list_tickets(db, channel_id, status)}}


@router.post("/{channel_id}/tickets", response_model=Data[dict], status_code=201)
async def create_ticket(
    channel_id: int, payload: TicketCreate, db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> dict:
    """Manual ticket (title + assignee + detail); queues the assignee run."""
    channel = channel_service.get_channel(db, channel_id)
    assignee = None
    if payload.assignee_agent_id is not None:
        assignee = db.get(Agent, payload.assignee_agent_id)
    elif payload.assignee_handle:
        assignee = db.scalar(select(Agent).where(
            Agent.handle == payload.assignee_handle.lstrip("@")))
    if assignee is None:
        raise ConflictError("请选择负责人")
    task, card, run, _created = task_ticket_service.create_ticket(
        db, channel, title=payload.title, detail=payload.detail,
        assignee=assignee, created_by=user.username,
        sender_type="human", sender_id=user.id, sender_name=user.username,
    )
    ticket = task_ticket_service.ticket_to_dict(db, task)
    await _broadcast_ticket(db, channel_id, ticket)
    await manager.broadcast(
        channel_id, "message.created", _message_out(card).model_dump(mode="json"))
    await manager.broadcast(channel_id, "agent.run", task_service.run_to_dict(run))
    return {"data": ticket}


@router.get("/{channel_id}/tickets/{ticket_id}", response_model=Data[dict])
def get_ticket(channel_id: int, ticket_id: int, db: Session = Depends(get_db)) -> dict:
    channel_service.get_channel(db, channel_id)
    task = task_ticket_service.get_ticket(db, channel_id, ticket_id)
    return {"data": task_ticket_service.ticket_to_dict(db, task)}


@router.post("/{channel_id}/tickets/{ticket_id}/cancel", response_model=Data[dict])
async def cancel_ticket(
    channel_id: int, ticket_id: int, payload: TicketAction,
    db: Session = Depends(get_db), user: User = Depends(require_admin),
) -> dict:
    channel_service.get_channel(db, channel_id)
    task = task_ticket_service.cancel_ticket(
        db, channel_id, ticket_id, note=payload.note, actor=user.username)
    ticket = task_ticket_service.ticket_to_dict(db, task)
    await _broadcast_ticket(db, channel_id, ticket)
    return {"data": ticket}


@router.post("/{channel_id}/tickets/{ticket_id}/close", response_model=Data[dict])
async def close_ticket(
    channel_id: int, ticket_id: int, payload: TicketAction,
    db: Session = Depends(get_db), user: User = Depends(require_admin),
) -> dict:
    """Supervisor/admin manual close (approve from review or force-close)."""
    channel_service.get_channel(db, channel_id)
    task = task_ticket_service.close_ticket(
        db, channel_id, ticket_id, note=payload.note, actor=user.username)
    ticket = task_ticket_service.ticket_to_dict(db, task)
    await _broadcast_ticket(db, channel_id, ticket)
    return {"data": ticket}


@router.post("/{channel_id}/tickets/{ticket_id}/reject", response_model=Data[dict])
async def reject_ticket(
    channel_id: int, ticket_id: int, payload: TicketAction,
    db: Session = Depends(get_db), user: User = Depends(require_admin),
) -> dict:
    """Manual reject from review; the assignee is re-queued with the note."""
    channel_service.get_channel(db, channel_id)
    task, runs = task_ticket_service.reject_ticket(
        db, channel_id, ticket_id, note=payload.note, actor=user.username)
    ticket = task_ticket_service.ticket_to_dict(db, task)
    await _broadcast_ticket(db, channel_id, ticket)
    for run in runs:
        await manager.broadcast(channel_id, "agent.run", task_service.run_to_dict(run))
    return {"data": ticket}


@router.patch("/{channel_id}", response_model=Data[ChannelOut])
async def update_channel(channel_id: int, payload: ChannelUpdate, db: Session = Depends(get_db)) -> dict:
    """Patch channel metadata or mute state."""
    channel, cancelled = channel_service.update_channel(db, channel_id, payload)
    if "is_muted" in payload.model_dump(exclude_unset=True):
        await manager.broadcast(
            channel.id, "channel.muted",
            {"is_muted": channel.is_muted, "cancelled_runs": len(cancelled), "cancelled_run_ids": cancelled},
        )
    await manager.broadcast(channel.id, "channel.updated", {"id": channel.id})
    return {"data": _channel_out(db, channel)}


@router.delete("/{channel_id}", response_model=Data[DeletedOut])
async def delete_channel(channel_id: int, db: Session = Depends(get_db)) -> dict:
    """Delete a custom channel and broadcast its removal."""
    channel_service.delete_channel(db, channel_id)
    await manager.broadcast(channel_id, "channel.deleted", {"id": channel_id})
    return {"data": DeletedOut(id=channel_id)}


def _prune_meta_sessions(db: Session, channel_id: int) -> int:
    """Archive every member side-chat before clearing a channel timeline."""
    members = db.scalars(select(ChannelMember).where(ChannelMember.channel_id == channel_id)).all()
    pruned = 0
    for member in members:
        if not member.meta_session_id:
            continue
        try:
            native_ops_service.reset_side_chat(db, channel_id, member.agent_id)
            pruned += 1
        except Exception as exc:  # noqa: BLE001 - pruning must never block the clear
            logger.warning("side-chat prune failed for channel %s agent %s: %s", channel_id, member.agent_id, exc)
    return pruned


@router.post("/{channel_id}/clear-messages", response_model=Data[dict])
async def clear_messages(
    channel_id: int,
    payload: ClearMessagesRequest | None = None,
    prune_meta_session: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> dict:
    """Clear a channel timeline, optionally pruning member side-chats."""
    body = payload or ClearMessagesRequest()
    deleted = channel_service.clear_messages(db, channel_id, body.keep_pinned_context)
    pruned = _prune_meta_sessions(db, channel_id) if prune_meta_session else 0
    await manager.broadcast(channel_id, "channel.cleared", {"channel_id": channel_id, "deleted": deleted})
    return {"data": {"channel_id": channel_id, "deleted": deleted, "pruned_meta_sessions": pruned}}


@router.patch("/{channel_id}/members/{agent_id}", response_model=Data[ChannelMemberOut])
async def update_member(
    channel_id: int, agent_id: int, payload: ChannelMemberUpdate, db: Session = Depends(get_db)
) -> dict:
    """Toggle one member auto-reply setting."""
    member = channel_service.update_member_auto_reply(db, channel_id, agent_id, payload.auto_reply, payload.channel_role)
    agent = agent_service.get_agent(db, agent_id)
    data = ChannelMemberOut(
        id=member.id, agent_id=agent.id, handle=agent.handle,
        display_name=agent.display_name, auto_reply=member.auto_reply,
        channel_role=member.channel_role, joined_at=member.joined_at,
    )
    await manager.broadcast(channel_id, "member.updated", data.model_dump(mode="json"))
    return {"data": data}


@router.post("/{channel_id}/stop-generating", response_model=Data[dict])
async def stop_generating(
    channel_id: int, payload: StopGeneratingRequest | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """Cancel queued work and interrupt running direct agents immediately."""
    from app.services import muse_direct_runner

    body = payload or StopGeneratingRequest()
    queued, snapshots = channel_service.stop_generating(db, channel_id, body.agent_id)
    interrupted: set[int] = set()
    for item in snapshots:
        muse_direct_runner.interrupt_agent(item["agent_id"])
        interrupted.add(item["agent_id"])
        await _cancel_remote_run(item)
        await manager.broadcast(channel_id, "agent.run", {
            "id": item["run_id"], "agent_id": item["agent_id"], "status": "cancelled",
        })
        await manager.broadcast(channel_id, "agent.status", {
            "agent_id": item["agent_id"], "status": "idle", "current_step": "已手动停止",
        })
    if body.agent_id is not None and body.agent_id not in interrupted:
        muse_direct_runner.interrupt_agent(body.agent_id)
    elif not snapshots:
        from sqlalchemy import select
        from app.models import ChannelMember

        for aid in db.scalars(select(ChannelMember.agent_id).where(ChannelMember.channel_id == channel_id)).all():
            muse_direct_runner.interrupt_agent(aid)
    cancelled_ids = queued + [snapshot["run_id"] for snapshot in snapshots]
    return {"data": {"channel_id": channel_id, "cancelled_run_ids": cancelled_ids}}


async def _cancel_remote_run(item: dict) -> None:
    """Best-effort remote cancellation for one running direct agent."""
    if item["transport"] != "muse_direct" or not item["has_cookie"]:
        return
    snapshot = SimpleNamespace(
        id=item["agent_id"], handle=item["handle"], muse_cookie_enc=item["muse_cookie_enc"],
        muse_proxy_url=item["muse_proxy_url"], muse_session_id=item["muse_session_id"],
    )
    try:
        await asyncio.to_thread(
            muse_direct_client.cancel_chat, snapshot, session_id=item["muse_session_id"] or None
        )
    except Exception as error:  # pragma: no cover - remote best effort
        logger.warning("cancel_chat failed for agent %s: %s", item["agent_id"], error)


@router.post("/{channel_id}/runs/{run_id}/cancel", response_model=Data[dict])
async def cancel_queued_run(
    channel_id: int, run_id: int, db: Session = Depends(get_db)
) -> dict:
    """Cancel one queued run in this channel (dynamic-tab queue control)."""
    run = channel_service.cancel_queued_run(db, channel_id, run_id)
    data = {**task_service.run_to_dict(run), "queue_position": 0}
    await manager.broadcast(channel_id, "agent.run", data)
    return {"data": data}


@router.post("/{channel_id}/runs/{run_id}/prioritize", response_model=Data[dict])
async def prioritize_queued_run(
    channel_id: int, run_id: int, db: Session = Depends(get_db)
) -> dict:
    """Move one queued run to the front of its agent's queue in this channel."""
    run = channel_service.prioritize_queued_run(db, channel_id, run_id)
    data = {
        **task_service.run_to_dict(run),
        "queue_position": channel_service.queue_position(db, run),
    }
    await manager.broadcast(channel_id, "agent.run", data)
    return {"data": data}


@router.post("/{channel_id}/secret-dispatch", response_model=Data[MessageOut], status_code=201)
async def secret_dispatch(
    channel_id: int, payload: SecretDispatchCreate, db: Session = Depends(get_db)
) -> dict:
    """Send a one-shot secret without persisting its plaintext."""
    channel = channel_service.get_channel(db, channel_id)
    message, delivery = secret_service.create_dispatch(db, channel, payload)
    if message is None:
        raise NotFoundError("目标智能体不存在")
    db.commit()
    db.refresh(message)
    await manager.broadcast(channel_id, "message.created", _message_out(message).model_dump(mode="json"))
    secret_service.schedule_delivery(delivery)
    return {"data": _message_out(message)}


@router.post("/{channel_id}/messages/{message_id}/retry", response_model=Data[dict])
async def retry_message(
    channel_id: int, message_id: int, payload: MessageRetryRequest | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """Requeue a failed run for the agent behind a message."""
    body = payload or MessageRetryRequest()
    run = message_service.retry_message(db, channel_id, message_id, body)
    await manager.broadcast(channel_id, "agent.run", {
        "id": run.id, "agent_id": run.agent_id, "status": "queued", "trigger_message_id": run.trigger_message_id,
    })
    return {"data": {"run_id": run.id, "agent_id": run.agent_id, "status": run.status}}


@router.get("/{channel_id}/mentions/me", response_model=Data[dict])
def list_my_mentions(channel_id: int, db: Session = Depends(get_db)) -> dict:
    """List @admin mentions in this channel with the unread count."""
    return {"data": admin_mention_service.list_admin_mentions(db, channel_id)}


@router.post("/{channel_id}/mentions/me/read", response_model=Data[dict])
def mark_my_mention_read(
    channel_id: int, payload: MentionReadRequest, db: Session = Depends(get_db)
) -> dict:
    """Mark one @admin mention as read (idempotent)."""
    return {
        "data": admin_mention_service.mark_admin_mention_read(
            db, channel_id, payload.message_id
        )
    }


@router.post("/{channel_id}/mentions/me/read-all", response_model=Data[dict])
def mark_all_my_mentions_read(channel_id: int, db: Session = Depends(get_db)) -> dict:
    """Mark all @admin mentions in this channel as read (idempotent)."""
    return {
        "data": admin_mention_service.mark_all_admin_mentions_read(db, channel_id)
    }


@router.get("/{channel_id}/shared-workspace", response_model=Data[dict])
def get_shared_workspace(channel_id: int, db: Session = Depends(get_db)) -> dict:
    """Return the channel shared-workspace files plus sync state."""
    return {"data": shared_workspace_service.get_workspace(db, channel_id)}


@router.get("/{channel_id}/live-status", response_model=Data[dict])
def get_live_status(channel_id: int, db: Session = Depends(get_db)) -> dict:
    """Return queued and running agents with live progress for this channel."""
    return {"data": live_status_service.channel_live_status(db, channel_id)}


@router.get("/{channel_id}/threads", response_model=Data[Page[ThreadOut]])
def list_threads(
    channel_id: int, status: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> dict:
    """List focused discussion threads in a channel."""
    threads = channel_service.list_threads(db, channel_id, status)
    items = [ThreadOut.model_validate(channel_service.thread_to_dict(db, t)) for t in threads]
    return {"data": {"items": items, "total": len(items), "page": 1, "page_size": len(items) or 1}}


@router.post("/{channel_id}/threads", response_model=Data[ThreadOut], status_code=201)
async def create_thread(
    channel_id: int, payload: ThreadCreate, db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> dict:
    """Create a thread, optionally from a root message or bound to a task."""
    thread = channel_service.create_thread(db, channel_id, payload, user.username)
    data = ThreadOut.model_validate(channel_service.thread_to_dict(db, thread))
    await manager.broadcast(channel_id, "thread.updated", data.model_dump(mode="json"))
    return {"data": data}


@router.patch("/{channel_id}/threads/{thread_id}", response_model=Data[ThreadOut])
async def update_thread(
    channel_id: int, thread_id: int, payload: ThreadUpdate, db: Session = Depends(get_db)
) -> dict:
    """Rename, resolve/archive or bind a thread to a task."""
    thread = channel_service.update_thread(db, channel_id, thread_id, payload)
    data = ThreadOut.model_validate(channel_service.thread_to_dict(db, thread))
    await manager.broadcast(channel_id, "thread.updated", data.model_dump(mode="json"))
    return {"data": data}


@router.get("/{channel_id}", response_model=Data[ChannelOut])
def get_channel(channel_id: int, db: Session = Depends(get_db)) -> dict:
    """Return a channel and its members."""
    channel = channel_service.get_channel(db, channel_id)
    return {"data": _channel_out(db, channel)}


export_router = APIRouter(prefix="/api/channels", tags=["channels"])


@export_router.get("/{channel_id}/export")
def export_channel(
    channel_id: int,
    format: str = Query(default="markdown"),
    ticket: str | None = None,
    token: str | None = None,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Response:
    """Export a channel transcript as a Markdown attachment."""
    from app.routes.media import _media_user

    _media_user(token, credentials, db, ticket=ticket)
    if format.lower() != "markdown":
        from app.core.exceptions import AppError

        raise AppError("仅支持 format=markdown")
    content, filename = export_service.build_markdown(db, channel_id)
    encoded = quote(filename)
    headers = {"Content-Disposition": f"attachment; filename=\"{encoded}\"; filename*=UTF-8''{encoded}"}
    return Response(content=content, media_type="text/markdown; charset=utf-8", headers=headers)
