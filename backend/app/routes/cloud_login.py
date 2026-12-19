"""Admin routes and noVNC WebSocket bridge for cloud isolated Muse login."""

import asyncio
import contextlib

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from app.core.exceptions import ConflictError
from app.models import User
from app.routes.deps import require_admin
from app.schemas.common import Data
from app.services import cloud_login_cdp, cloud_login_service

router = APIRouter(tags=["cloud-login"])


@router.post("/api/agents/{agent_id}/cloud-login/start", response_model=Data[dict])
async def start_cloud_login(
    agent_id: int,
    mode: str = "login",
    reset_profile: bool = False,
    url: str | None = None,
    _admin: User = Depends(require_admin),
):
    """Spawn an isolated Chromium + noVNC session ('login' or persistent 'browse')."""
    return {"data": await cloud_login_service.start_session(agent_id, mode=mode, reset_profile=reset_profile, start_url=url)}


@router.get("/api/agents/{agent_id}/cloud-login/status", response_model=Data[dict])
def cloud_login_status(agent_id: int, _admin: User = Depends(require_admin)):
    """Check whether a cloud login session is active or has captured cookies."""
    return {"data": cloud_login_service.get_status(agent_id)}


@router.post("/api/agents/{agent_id}/cloud-login/stop", response_model=Data[dict])
async def stop_cloud_login(agent_id: int, _admin: User = Depends(require_admin)):
    """Close an active cloud login browser window."""
    return {"data": await cloud_login_service.stop_session(agent_id)}


class CloudTypeIn(BaseModel):
    text: str = Field(min_length=1, max_length=512)
    press_enter: bool = False


@router.post("/api/agents/{agent_id}/cloud-login/type", response_model=Data[dict])
async def type_cloud_login(agent_id: int, payload: CloudTypeIn, _admin: User = Depends(require_admin)):
    """Type text directly into the active cloud Chromium input box."""
    return {"data": await cloud_login_service.type_text(agent_id, payload.text, payload.press_enter)}


@router.post("/api/agents/{agent_id}/cloud-login/refresh", response_model=Data[dict])
async def refresh_cloud_login(agent_id: int, _admin: User = Depends(require_admin)):
    """Attempt headless cookie renewal from the agent's saved Chromium profile."""
    ok = await cloud_login_cdp.headless_refresh(agent_id)
    if not ok:
        raise ConflictError("无头续期未拿到有效 Cookie，请点击「云端登录」重新登录一次")
    return {"data": {"ok": True, "agent_id": agent_id}}


async def _pipe_ws_to_tcp(websocket: WebSocket, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await websocket.receive_bytes()
            writer.write(data)
            await writer.drain()
    except (WebSocketDisconnect, asyncio.CancelledError, OSError):
        pass


async def _pipe_tcp_to_ws(reader: asyncio.StreamReader, websocket: WebSocket) -> None:
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            await websocket.send_bytes(chunk)
    except (WebSocketDisconnect, asyncio.CancelledError, OSError):
        pass


@router.websocket("/api/cloud-login/ws/{session_token}")
async def cloud_login_vnc_ws(websocket: WebSocket, session_token: str):
    """Token-gated RFB binary WebSocket proxy to the agent's localhost x11vnc."""
    session = cloud_login_service.get_session_by_token(session_token)
    if session is None:
        await websocket.close(code=4401)
        return
    requested = websocket.headers.get("sec-websocket-protocol", "")
    subprotocol = "binary" if "binary" in [p.strip() for p in requested.split(",")] else None
    await websocket.accept(subprotocol=subprotocol)
    reader = writer = None
    for _ in range(15):
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", session.vnc_port)
            break
        except OSError:
            await asyncio.sleep(0.25)
    if reader is None or writer is None:
        await websocket.close(code=1011)
        return
    t1 = asyncio.create_task(_pipe_ws_to_tcp(websocket, writer))
    t2 = asyncio.create_task(_pipe_tcp_to_ws(reader, websocket))
    try:
        await asyncio.wait([t1, t2], return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (t1, t2):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
