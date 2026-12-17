"""Read-only pull endpoints for external agents (raw token or scoped JWT)."""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import Agent
from app.routes.deps import get_current_agent
from app.schemas.agent_memory import AgentChannelRead, AgentMemoryCreate
from app.schemas.common import Data
from app.services import agent_memory_service, agent_pull_service, context_service

router = APIRouter(tags=["agent-bridge"])


@router.get("/api/agent-bridge/channels", response_model=Data[list[dict]])
def list_channels(
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """List channels the authenticated agent has joined."""
    return {"data": agent_pull_service.list_channels_for_agent(db, agent)}


@router.get("/api/agent-bridge/channels/{channel_id}/messages", response_model=Data[dict])
def channel_messages(
    channel_id: int,
    limit: int = Query(default=15, ge=1, le=50),
    before_id: int | None = Query(default=None, ge=1),
    since_id: int | None = Query(default=None, ge=0),
    unread_only: bool = Query(default=False),
    q: str | None = Query(default=None, max_length=200),
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Return filtered channel messages for the authenticated agent."""
    data = agent_pull_service.query_channel_messages(
        db,
        agent,
        channel_id,
        limit=limit,
        before_id=before_id,
        since_id=since_id,
        unread_only=unread_only,
        q=q,
    )
    return {"data": data}


@router.get("/api/agent-bridge/channels/{channel_id}/memory", response_model=Data[dict])
def channel_memory(
    channel_id: int,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Return the channel memory overview and this agent's read cursor."""
    return {"data": agent_memory_service.channel_memory_snapshot(db, agent, channel_id)}


@router.get("/api/agent-bridge/channels/{channel_id}/memory/search", response_model=Data[dict])
def search_channel_memory(
    channel_id: int,
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Layered ledger/summary/message search for a channel member agent."""
    agent_memory_service.channel_memory_snapshot(db, agent, channel_id)
    return {"data": context_service.search_channel_memory(db, channel_id, q, limit)}


@router.post(
    "/api/agent-bridge/channels/{channel_id}/memory",
    response_model=Data[dict],
    status_code=201,
)
def create_channel_memory(
    channel_id: int,
    payload: AgentMemoryCreate,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Let a member agent record a source-backed low-trust memory item."""
    data = agent_memory_service.create_agent_memory(db, agent, channel_id, payload)
    return {"data": data}


@router.post(
    "/api/agent-bridge/channels/{channel_id}/messages/{message_id}/reactions",
    response_model=Data[dict],
)
def react_to_message(
    channel_id: int, message_id: int, payload: dict,
    agent: Agent = Depends(get_current_agent), db: Session = Depends(get_db),
) -> dict:
    """Toggle this agent's emoji reaction: acknowledge without a text reply."""
    return {"data": agent_memory_service.toggle_reaction(
        db, agent, channel_id, message_id, str(payload.get("emoji") or "👍"))}


@router.post("/api/agent-bridge/channels/{channel_id}/read", response_model=Data[dict])
def mark_channel_read(
    channel_id: int,
    payload: AgentChannelRead,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Advance this agent's channel read cursor to a visible message id."""
    data = agent_memory_service.mark_channel_read(db, agent, channel_id, payload.message_id)
    return {"data": data}


@router.get("/api/agent-bridge/dm/messages", response_model=Data[dict])
def dm_messages(
    limit: int = Query(default=15, ge=1, le=50),
    before_id: int | None = Query(default=None, ge=1),
    q: str | None = Query(default=None, max_length=200),
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Return this agent's own 1v1 DM only."""
    data = agent_pull_service.query_dm_messages(
        db, agent, limit=limit, before_id=before_id, q=q
    )
    return {"data": data}


@router.get("/api/agent-bridge/tasks", response_model=Data[list[dict]])
def list_tasks(
    channel_id: int | None = Query(default=None, ge=1),
    status: str | None = Query(default=None, max_length=24),
    limit: int = Query(default=20, ge=1, le=100),
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """List tasks visible through the agent's channel memberships."""
    data = agent_pull_service.query_tasks_for_agent(
        db, agent, channel_id=channel_id, status=status, limit=limit
    )
    return {"data": data}


@router.get("/api/agent-bridge/tasks/{task_id}", response_model=Data[dict])
def task_detail(
    task_id: int,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Return one task detail after a channel-membership check."""
    return {"data": agent_pull_service.get_task_for_agent(db, agent, task_id)}


@router.get("/api/agent-bridge/media/{file_id}")
def media(
    file_id: str,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> FileResponse:
    """Stream media only when a visible joined-channel message cites it."""
    path, metadata = agent_pull_service.get_media_for_agent(db, agent, file_id)
    return FileResponse(
        path,
        media_type=str(metadata.get("mime") or "application/octet-stream"),
        filename=str(metadata.get("filename") or path.name),
        headers={"X-Content-Type-Options": "nosniff"},
    )
