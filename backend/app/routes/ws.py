"""Browser WebSocket endpoint with JWT, Origin and channel subscriptions."""

import logging

import jwt
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.security import decode_access_token
from app.models import Channel, User
from app.realtime.hub import manager
from app.services import ticket_service

logger = logging.getLogger("muse.ws")
router = APIRouter()


def _origin_allowed(origin: str | None) -> bool:
    """Allow missing Origin (native clients) or configured browser origins."""
    if not origin:
        return True
    raw = settings.cors_origins.strip()
    allowed = ["*"] if raw in ("", "*") else [item.strip() for item in raw.split(",") if item.strip()]
    return "*" in allowed or origin in allowed


def _authenticate(token: str) -> tuple[int, str] | None:
    """Validate the JWT and return the subject id and current DB role."""
    try:
        payload = decode_access_token(token)
        user_id = int(payload.get("sub", ""))
    except (jwt.PyJWTError, TypeError, ValueError):
        return None
    with SessionLocal() as db:
        user = db.get(User, user_id)
        return (user.id, user.role) if user is not None else None


def _channel_exists(db: Session, channel_id: int) -> bool:
    """Check that a subscription target exists."""
    return db.get(Channel, channel_id) is not None


async def _handle_client_message(websocket: WebSocket, data: dict) -> None:
    """Process subscribe/unsubscribe/ping control frames.

    Subscribe may carry the client's replay cursor (``last_seq``/``epoch``);
    the manager queues any replay or ``resync_required`` frame before the
    ack, which reports the channel's current seq/epoch as the baseline.
    All outbound frames go through the manager's per-connection queue so
    wire order matches enqueue order.
    """
    message_type = data.get("type")
    channel_id = data.get("channel_id")
    if message_type in ("subscribe", "unsubscribe") and isinstance(channel_id, int):
        with SessionLocal() as db:
            exists = _channel_exists(db, channel_id)
        if not exists:
            manager.send(websocket, {"type": "error", "detail": "频道不存在"})
            return
        if message_type == "subscribe":
            last_seq = data.get("last_seq")
            epoch = data.get("epoch")
            ack = await manager.subscribe(
                websocket,
                channel_id,
                last_seq=last_seq if isinstance(last_seq, int) and not isinstance(last_seq, bool) and last_seq >= 0 else None,
                epoch=epoch if isinstance(epoch, str) and epoch else None,
            )
            manager.send(websocket, ack)
        else:
            await manager.unsubscribe(websocket, channel_id)
            manager.send(websocket, {"type": "ack", "action": message_type, "channel_id": channel_id})
    elif message_type == "ping":
        manager.send(websocket, {"type": "pong"})


@router.websocket("/api/ws")
async def browser_ws(
    websocket: WebSocket,
    ticket: str = Query(default=""),
    token: str = Query(default=""),
) -> None:
    """Maintain a browser socket using a short-lived single-use ticket (or legacy JWT)."""
    if not _origin_allowed(websocket.headers.get("origin")):
        await websocket.close(code=4403)
        return
    identity = ticket_service.verify_ticket(ticket, "ws", single_use=True) if ticket else None
    if identity is None and token:
        identity = _authenticate(token)
    if identity is None:
        await websocket.close(code=4401)
        return
    if identity[1] != "admin":
        await websocket.close(code=4403)
        return
    await manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_json()
            if isinstance(data, dict):
                await _handle_client_message(websocket, data)
    except (WebSocketDisconnect, ValueError, RuntimeError):
        pass
    finally:
        manager.disconnect(websocket)
