"""External Muse bridge endpoints (Bearer agent_token)."""

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import SessionLocal, get_db
from app.models import Agent, Channel, ChannelMember
from app.realtime.hub import manager
from app.routes.deps import get_current_agent
from app.schemas.bridge import AgentMessageIn, HandshakeIn, HeartbeatIn, TaskCompleteIn, TaskProgressIn
from app.schemas.common import Data
from app.schemas.interaction import InteractionCreate, InteractionOut
from app.schemas.message import MessageCreated, MessageOut
from app.services import bridge_service, command_auth_service, context_service, interaction_service

router = APIRouter(tags=["agent-bridge"])


async def _broadcast_message_result(db: Session, message, result: dict) -> None:
    """Delegate to the shared message/runs/system-notice broadcast helper."""
    await bridge_service.broadcast_message_result(db, message, result)


def _message_created(message, result: dict) -> MessageCreated:
    """Build the public DTO returned by message posting endpoints."""
    return MessageCreated(
        **MessageOut.model_validate(message).model_dump(),
        triggered_agent_ids=result["triggered_agent_ids"],
        routing_strategy=result["routing_strategy"],
        hop_limit_reached=result["hop_limit_reached"],
    )


@router.post("/api/agent-bridge/handshake", response_model=Data[dict])
async def handshake(
    payload: HandshakeIn | None = None,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Complete first contact and report the agent into #general."""
    data = bridge_service.handshake(db, agent, payload or HandshakeIn())
    await bridge_service.broadcast_handshake(db, agent.id, data)
    return {"data": data}


@router.post("/api/agent-bridge/heartbeat", response_model=Data[dict])
async def heartbeat(
    payload: HeartbeatIn,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Persist liveness/progress and broadcast agent.status."""
    data = bridge_service.heartbeat(db, agent, payload)
    db.refresh(agent)
    await bridge_service.broadcast_agent_status(db, agent)
    return {"data": data}


@router.get("/api/agent-bridge/inbox", response_model=Data[dict])
async def inbox(
    limit: int = Query(default=10, ge=1, le=50),
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Immediately return queued runs with their layered context."""
    interaction_service.expire_stale(db)
    data = bridge_service.inbox(db, agent, limit)
    await bridge_service.broadcast_seen_reactions(
        db, data.pop("_seen_message_ids", []))
    return {"data": data}


@router.get("/api/agent-bridge/poll", response_model=Data[dict])
async def poll(
    timeout: float = Query(default=25, ge=0, le=30),
    limit: int = Query(default=10, ge=1, le=50),
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Long-poll until a run or resolved interaction arrives, or timeout."""
    interaction_service.expire_stale(db)
    return {"data": await bridge_service.poll(db, agent, timeout, limit)}


@router.post("/api/agent-bridge/tasks/{task_id}/claim", response_model=Data[dict])
async def claim_task(
    task_id: int,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """CAS-claim a task and return its TTL lease."""
    data = bridge_service.claim_task(db, task_id, agent)
    await manager.broadcast(data["channel_id"], "task.updated", data)
    await bridge_service.broadcast_agent_status(db, agent)
    return {"data": data}


@router.post("/api/agent-bridge/tasks/{task_id}/progress", response_model=Data[dict])
async def report_progress(
    task_id: int,
    payload: TaskProgressIn,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Renew a task lease and report progress."""
    data = bridge_service.report_progress(db, task_id, agent, payload)
    await manager.broadcast(data["channel_id"], "task.updated", data)
    await bridge_service.broadcast_agent_status(db, agent)
    return {"data": data}


@router.post("/api/agent-bridge/tasks/{task_id}/complete", response_model=Data[dict])
async def complete_task(
    task_id: int,
    payload: TaskCompleteIn,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Complete a leased task with a terminal or waiting-human status."""
    data = bridge_service.complete_task(db, task_id, agent, payload)
    await manager.broadcast(data["channel_id"], "task.updated", data)
    await bridge_service.broadcast_agent_status(db, agent)
    return {"data": data}


@router.post("/api/agent-bridge/interactions", response_model=Data[InteractionOut], status_code=201)
async def create_interaction(
    payload: InteractionCreate,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Create an approval or external-action card and pause the agent."""
    interaction, message = interaction_service.create_interaction(db, agent, payload)
    data = InteractionOut.model_validate(interaction_service.interaction_to_dict(interaction))
    await manager.broadcast(interaction.channel_id, "message.created", context_service.message_to_dict(message))
    await bridge_service.broadcast_agent_status(db, agent)
    return {"data": data}


@router.get("/api/agent-bridge/interactions/{interaction_id}", response_model=Data[InteractionOut])
def get_interaction(
    interaction_id: int,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Return a card only to the agent that created it."""
    interaction_service.expire_stale(db)
    interaction = interaction_service.get_for_agent(db, interaction_id, agent)
    return {"data": InteractionOut.model_validate(interaction_service.interaction_to_dict(interaction))}


@router.post("/api/agent-bridge/channels/{channel_id}/messages", response_model=Data[MessageCreated], status_code=201)
async def post_message(
    channel_id: int,
    payload: AgentMessageIn,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Post an agent reply into a group or DM and route any new mentions."""
    command_auth_service.authorize(
        db, agent, "messages.post", db.get(Channel, channel_id))
    message, result = bridge_service.post_message(db, agent, channel_id, payload)
    data = _message_created(message, result)
    await _broadcast_message_result(db, message, result)
    return {"data": data}


def _agent_from_token(token: str) -> Agent | None:
    """Validate the unified token for a WebSocket handshake.

    Revoked/expired tokens and tokens without bridge.connect do not
    connect, same as the HTTP bridge transports.
    """
    if not token:
        return None
    from app.services import agent_api_service

    with SessionLocal() as db:
        resolved = agent_api_service.resolve_token(db, token)
        if resolved is None:
            return None
        agent, row = resolved
        scopes = agent_api_service.effective_permissions(db, row, agent)
        if not scopes.get("bridge.connect", False):
            return None
        return agent


@router.websocket("/api/ws/agent")
async def agent_ws(websocket: WebSocket, token: str = Query(default="")) -> None:
    """Accept a long-lived agent socket and answer heartbeat pings."""
    agent = _agent_from_token(token)
    if agent is None:
        await websocket.close(code=4401)
        return
    await manager.connect(websocket)
    try:
        with SessionLocal() as db:
            channel_ids = list(
                db.scalars(select(ChannelMember.channel_id).where(ChannelMember.agent_id == agent.id)).all()
            )
        for channel_id in channel_ids:
            await manager.subscribe(websocket, channel_id)
        manager.send(websocket, {"type": "ready", "agent_id": agent.id, "epoch": manager.epoch})
        while True:
            data = await websocket.receive_json()
            if isinstance(data, dict) and data.get("type") == "ping":
                manager.send(websocket, {"type": "pong"})
    except (WebSocketDisconnect, ValueError, RuntimeError):
        pass
    finally:
        manager.disconnect(websocket)
