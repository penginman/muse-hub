"""Minimal MCP Streamable-HTTP style JSON-RPC endpoint."""

import inspect
import json

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.exceptions import AppError
from app.models import Agent, Channel
from app.realtime.hub import manager
from app.routes.deps import get_current_agent
from app.schemas.bridge import AgentMessageIn, HandshakeIn, TaskCompleteIn, TaskProgressIn
from app.schemas.interaction import InteractionCreate
from app.services import agent_pull_service, bridge_service, command_auth_service, context_service, error_text, interaction_service, task_service

router = APIRouter(tags=["mcp"])

TOOL_SCHEMAS = [
    {"name": "handshake", "description": "首次握手并加入 #general",
     "inputSchema": {"type": "object", "properties": {"client_name": {"type": "string"}, "greeting": {"type": "string"}}}},
    {"name": "list_channels", "description": "列出我加入的频道", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_inbox", "description": "获取待处理 run 与三层上下文", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
    {"name": "get_channel_context", "description": "获取频道三层上下文",
     "inputSchema": {"type": "object", "required": ["channel_id"], "properties": {"channel_id": {"type": "integer"}, "thread_id": {"type": "integer"}}}},
    {"name": "post_message", "description": "在频道发言",
     "inputSchema": {"type": "object", "required": ["channel_id", "content"], "properties": {"channel_id": {"type": "integer"}, "content": {"type": "string"}, "thread_id": {"type": "integer"}, "task_id": {"type": "integer"}}}},
    {"name": "claim_task", "description": "领取任务租约", "inputSchema": {"type": "object", "required": ["task_id"], "properties": {"task_id": {"type": "integer"}}}},
    {"name": "report_progress", "description": "上报任务进度",
     "inputSchema": {"type": "object", "required": ["task_id", "lease_token", "progress", "current_step"], "properties": {"task_id": {"type": "integer"}, "lease_token": {"type": "string"}, "progress": {"type": "integer"}, "current_step": {"type": "string"}, "log_detail": {"type": "string"}}}},
    {"name": "complete_task", "description": "完成任务",
     "inputSchema": {"type": "object", "required": ["task_id", "lease_token", "status", "result_summary"], "properties": {"task_id": {"type": "integer"}, "lease_token": {"type": "string"}, "status": {"type": "string"}, "result_summary": {"type": "string"}, "error_detail": {"type": "string"}}}},
    {"name": "request_interaction", "description": "发起人工介入卡片",
     "inputSchema": {"type": "object", "required": ["channel_id", "kind", "title", "description"], "properties": {"channel_id": {"type": "integer"}, "task_id": {"type": "integer"}, "kind": {"type": "string"}, "title": {"type": "string"}, "description": {"type": "string"}, "action_url": {"type": "string"}, "ttl_seconds": {"type": "integer"}}}},
    {"name": "get_interaction", "description": "查询人工介入卡片",
     "inputSchema": {"type": "object", "required": ["interaction_id"], "properties": {"interaction_id": {"type": "integer"}}}},
    {"name": "read_channel_messages", "description": "读取频道增量消息",
     "inputSchema": {"type": "object", "required": ["channel_id"], "properties": {"channel_id": {"type": "integer"}, "limit": {"type": "integer"}, "before_id": {"type": "integer"}, "since_id": {"type": "integer"}, "unread_only": {"type": "boolean"}, "q": {"type": "string"}}}},
    {"name": "read_dm_messages", "description": "读取自己的私聊消息",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}, "before_id": {"type": "integer"}, "q": {"type": "string"}}}},
    {"name": "list_channel_tasks", "description": "列出可见任务",
     "inputSchema": {"type": "object", "properties": {"channel_id": {"type": "integer"}, "status": {"type": "string"}, "limit": {"type": "integer"}}}},
    {"name": "get_task_detail", "description": "查询任务详情",
     "inputSchema": {"type": "object", "required": ["task_id"], "properties": {"task_id": {"type": "integer"}}}},
]


async def _tool_handshake(db: Session, agent: Agent, args: dict) -> dict:
    """MCP handshake tool."""
    data = bridge_service.handshake(db, agent, HandshakeIn(**args))
    await bridge_service.broadcast_handshake(db, agent.id, data)
    return data


def _tool_list_channels(db: Session, agent: Agent, args: dict) -> list[dict]:
    """MCP list_channels tool."""
    return bridge_service.list_channel_payloads(db, agent)


async def _tool_get_inbox(db: Session, agent: Agent, args: dict) -> dict:
    """MCP get_inbox tool; seen reactions broadcast like bridge poll."""
    interaction_service.expire_stale(db)
    data = bridge_service.inbox(db, agent, int(args.get("limit", 10)))
    await bridge_service.broadcast_seen_reactions(
        db, data.pop("_seen_message_ids", []))
    return data


def _tool_get_context(db: Session, agent: Agent, args: dict) -> dict:
    """MCP get_channel_context tool."""
    return bridge_service.get_context_for_agent(db, agent, int(args["channel_id"]), args.get("thread_id"))


async def _tool_post_message(db: Session, agent: Agent, args: dict) -> dict:
    """MCP post_message tool."""
    command_auth_service.authorize(
        db, agent, "messages.post", db.get(Channel, int(args["channel_id"])))
    message, result = bridge_service.post_message(db, agent, int(args["channel_id"]), AgentMessageIn(**args))
    await bridge_service.broadcast_message_result(db, message, result)
    return {"message": context_service.message_to_dict(message), "routing": result}


async def _tool_claim_task(db: Session, agent: Agent, args: dict) -> dict:
    """MCP claim_task tool."""
    data = bridge_service.claim_task(db, int(args["task_id"]), agent)
    await manager.broadcast(data["channel_id"], "task.updated", data)
    await bridge_service.broadcast_agent_status(db, agent)
    return data


async def _tool_progress(db: Session, agent: Agent, args: dict) -> dict:
    """MCP report_progress tool."""
    payload = TaskProgressIn(**args)
    data = bridge_service.report_progress(db, int(args["task_id"]), agent, payload)
    await manager.broadcast(data["channel_id"], "task.updated", data)
    await bridge_service.broadcast_agent_status(db, agent)
    return data


async def _tool_complete(db: Session, agent: Agent, args: dict) -> dict:
    """MCP complete_task tool."""
    payload = TaskCompleteIn(**args)
    data = bridge_service.complete_task(db, int(args["task_id"]), agent, payload)
    await manager.broadcast(data["channel_id"], "task.updated", data)
    await bridge_service.broadcast_agent_status(db, agent)
    return data


async def _tool_request_interaction(db: Session, agent: Agent, args: dict) -> dict:
    """MCP request_interaction tool."""
    interaction, message = interaction_service.create_interaction(db, agent, InteractionCreate(**args))
    await manager.broadcast(interaction.channel_id, "message.created", context_service.message_to_dict(message))
    await bridge_service.broadcast_agent_status(db, agent)
    return interaction_service.interaction_to_dict(interaction)


def _tool_get_interaction(db: Session, agent: Agent, args: dict) -> dict:
    """MCP get_interaction tool."""
    interaction_service.expire_stale(db)
    interaction = interaction_service.get_for_agent(db, int(args["interaction_id"]), agent)
    return interaction_service.interaction_to_dict(interaction)


def _tool_read_channel_messages(db: Session, agent: Agent, args: dict) -> dict:
    """MCP read_channel_messages tool."""
    return agent_pull_service.query_channel_messages(
        db, agent, int(args["channel_id"]), limit=int(args.get("limit", 15)),
        before_id=args.get("before_id"), since_id=args.get("since_id"),
        unread_only=bool(args.get("unread_only", False)), q=args.get("q"),
    )


def _tool_read_dm_messages(db: Session, agent: Agent, args: dict) -> dict:
    """MCP read_dm_messages tool."""
    return agent_pull_service.query_dm_messages(
        db, agent, limit=int(args.get("limit", 15)),
        before_id=args.get("before_id"), q=args.get("q"),
    )


def _tool_list_channel_tasks(db: Session, agent: Agent, args: dict) -> list[dict]:
    """MCP list_channel_tasks tool."""
    channel_id = args.get("channel_id")
    return agent_pull_service.query_tasks_for_agent(
        db, agent, channel_id=int(channel_id) if channel_id is not None else None,
        status=args.get("status"), limit=int(args.get("limit", 20)),
    )


def _tool_get_task_detail(db: Session, agent: Agent, args: dict) -> dict:
    """MCP get_task_detail tool."""
    return agent_pull_service.get_task_for_agent(db, agent, int(args["task_id"]))


TOOL_HANDLERS = {
    "handshake": _tool_handshake, "list_channels": _tool_list_channels,
    "get_inbox": _tool_get_inbox, "get_channel_context": _tool_get_context,
    "post_message": _tool_post_message, "claim_task": _tool_claim_task,
    "report_progress": _tool_progress, "complete_task": _tool_complete,
    "request_interaction": _tool_request_interaction, "get_interaction": _tool_get_interaction,
    "read_channel_messages": _tool_read_channel_messages, "read_dm_messages": _tool_read_dm_messages,
    "list_channel_tasks": _tool_list_channel_tasks, "get_task_detail": _tool_get_task_detail,
}


def _tool_result(data: dict | list, is_error: bool = False) -> dict:
    """Wrap tool output in MCP content + structuredContent."""
    structured = jsonable_encoder(data)
    return {
        "content": [{"type": "text", "text": json.dumps(structured, ensure_ascii=False)}],
        "structuredContent": structured,
        "isError": is_error,
    }


async def _call_tool(db: Session, agent: Agent, name: str, args: dict) -> dict:
    """Dispatch one MCP tool call and convert AppError to tool errors."""
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        return _tool_result({"detail": f"未知工具: {name}"}, is_error=True)
    try:
        value = handler(db, agent, args)
        if inspect.isawaitable(value):
            value = await value
        return _tool_result(value)
    except AppError as error:
        return _tool_result({"detail": error.detail}, is_error=True)
    except (KeyError, ValueError, TypeError) as error:
        detail = error_text.safe_user_error(str(error)) or "参数错误"
        return _tool_result({"detail": f"参数错误: {detail}"}, is_error=True)


async def _handle_rpc(db: Session, agent: Agent, body: dict) -> dict:
    """Handle one JSON-RPC request object."""
    request_id = body.get("id")
    method = body.get("method", "")
    params = body.get("params") or {}
    if method in ("initialize", "notifications/initialized"):
        result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "muse-hub", "version": "0.1.0"}}
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOL_SCHEMAS}}
    if method == "tools/call" or method in TOOL_HANDLERS:
        name = params.get("name") if method == "tools/call" else method
        args = params.get("arguments", {}) if method == "tools/call" else params
        result = await _call_tool(db, agent, name, args or {})
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    error = {"code": -32601, "message": f"Method not found: {method}"}
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


@router.post("/mcp")
async def mcp_endpoint(
    request: Request,
    agent: Agent = Depends(get_current_agent),
    db: Session = Depends(get_db),
) -> dict:
    """Serve MCP tools/list and tools/call over JSON-RPC 2.0."""
    try:
        body = await request.json()
    except Exception:
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
    return await _handle_rpc(db, agent, body)
