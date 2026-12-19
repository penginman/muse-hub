"""Install the stdlib hubctl.py client and sync local pull caches into a Muse VM."""

from __future__ import annotations

import ipaddress
import json
import logging
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import security
from app.core.config import settings
from app.models import Agent, Channel, ChannelMember, Message, Task
from app.services import muse_direct_client

logger = logging.getLogger(__name__)

ACTIVE_TASK_STATUSES = ("pending", "running", "waiting_human", "rejected")
CACHE_LIMIT_BYTES = 64 * 1024
_HUB_DIR = "your_files/.hub"
_CACHE_DIR = "your_files/.hub/cache"


def _private_host(host: str) -> bool:
    """Return True for loopback, unspecified and RFC1918-style hosts."""
    clean = (host or "").strip().strip("[]").rstrip(".").lower()
    if not clean or clean == "localhost" or clean.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(clean)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified or address.is_private


def is_public_hub_url(url: str | None = None) -> bool:
    """Return whether the hub URL is a public http(s) endpoint reachable from a VM."""
    parsed = urlparse((url or settings.public_base_url or "").strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return False
    return not _private_host(parsed.hostname)


def _bridge_token(agent: Agent) -> str:
    """Issue a scoped bridge JWT bound to the agent's current token hash."""
    return str(security.create_agent_bridge_jwt(agent.id, agent.token_hash))


def install_hubctl_to_vm(agent: Agent) -> dict:
    """Upload hubctl.py plus its scoped config into the VM .hub directory."""
    config = {
        "hub_url": settings.public_base_url.rstrip("/"),
        "token": _bridge_token(agent),
        "timeout": 15,
    }
    script = muse_direct_client.upload_workspace_bytes(
        agent, "hubctl.py", render_hubctl_script().encode("utf-8"), subdir=_HUB_DIR
    )
    cfg = muse_direct_client.upload_workspace_bytes(
        agent, "config.json", json.dumps(config, ensure_ascii=False).encode("utf-8"), subdir=_HUB_DIR
    )
    return {
        "installed": True,
        "hubctl_path": script.get("path"),
        "config_path": cfg.get("path"),
        "public_hub": is_public_hub_url(),
    }


def _iso(value) -> str | None:
    """Serialize a datetime defensively for cache JSON."""
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _message_row(message: Message, agent_id: int, task_status: str | None) -> dict:
    """Serialize one message using the pull-API-compatible shape."""
    if message.sender_type == "system":
        sender_role = "system"
    elif message.sender_type == "human":
        sender_role = "owner"
    elif message.sender_id == agent_id:
        sender_role = "self"
    else:
        sender_role = "peer"
    attachments = []
    for item in (message.meta or {}).get("attachments") or []:
        if isinstance(item, dict):
            attachments.append({
                "file_id": str(item.get("file_id") or ""),
                "filename": str(item.get("filename") or ""),
                "kind": str(item.get("kind") or "file"),
                "size": int(item.get("size") or 0),
            })
    return {
        "id": message.id, "sender_type": message.sender_type, "sender_role": sender_role,
        "sender_name": message.sender_name, "msg_type": message.msg_type,
        "content": str(message.content or "")[:2000], "created_at": _iso(message.created_at),
        "task_id": message.task_id, "task_status": task_status, "attachments": attachments,
    }


def _task_status_map(db: Session, messages: list[Message]) -> dict[int, str]:
    """Load live statuses for task-linked messages in one query."""
    ids = {message.task_id for message in messages if message.task_id is not None}
    if not ids:
        return {}
    rows = db.execute(select(Task.id, Task.status).where(Task.id.in_(ids))).all()
    return {int(task_id): str(status) for task_id, status in rows}


def _message_payload(db: Session, channel: Channel, agent_id: int, limit: int) -> dict:
    """Serialize a recent message window with secret receipts always filtered out."""
    rows = list(db.scalars(
        select(Message)
        .where(Message.channel_id == channel.id, Message.msg_type != "secret_receipt")
        .order_by(Message.id.desc()).limit(max(1, limit))
    ).all())
    rows.reverse()
    statuses = _task_status_map(db, rows)
    return {
        "channel_id": channel.id, "channel_name": channel.name,
        "channel_type": channel.channel_type, "has_more": len(rows) >= limit,
        "messages": [_message_row(m, agent_id, statuses.get(m.task_id)) for m in rows],
    }

def _channel_unread_count(db: Session, channel: Channel, agent: Agent) -> int:
    """Count messages after this agent's last speech, excluding system/secret noise."""
    last_self = db.scalar(select(func.max(Message.id)).where(
        Message.channel_id == channel.id, Message.sender_type == "agent", Message.sender_id == agent.id
    ))
    conditions = [
        Message.channel_id == channel.id,
        Message.sender_type != "system",
        Message.msg_type != "secret_receipt",
    ]
    if last_self is not None:
        conditions.append(Message.id > last_self)
    total = db.scalar(select(func.count()).select_from(Message).where(*conditions))
    return min(int(total or 0), 99)


def _channel_row(db: Session, channel: Channel, agent: Agent) -> dict:
    """Build the channels.json row for one accessible channel."""
    last_message_id = db.scalar(select(func.max(Message.id)).where(
        Message.channel_id == channel.id, Message.msg_type != "secret_receipt"
    ))
    active = db.scalar(select(func.count()).select_from(Task).where(
        Task.channel_id == channel.id, Task.status.in_(ACTIVE_TASK_STATUSES)
    ))
    return {
        "id": channel.id, "slug": channel.slug, "name": channel.name, "topic": channel.topic,
        "channel_type": channel.channel_type,
        "unread_count": _channel_unread_count(db, channel, agent),
        "active_task_count": int(active or 0), "last_message_id": last_message_id,
    }

def _channels_payload(db: Session, agent: Agent) -> list[dict]:
    """List only channels this agent actually belongs to."""
    channels = list(db.scalars(
        select(Channel).join(ChannelMember, ChannelMember.channel_id == Channel.id)
        .where(ChannelMember.agent_id == agent.id).order_by(Channel.id.asc())
    ).all())
    return [_channel_row(db, channel, agent) for channel in channels]


def _task_row(task: Task, handle: str = "") -> dict:
    """Serialize one active task using the pull-API task shape."""
    return {
        "id": task.id, "channel_id": task.channel_id, "title": task.title, "status": task.status,
        "priority": task.priority, "progress": task.progress, "assignee_handle": handle,
        "depends_on_task_id": task.depends_on_task_id, "review_mode": task.review_mode,
        "current_step": task.current_step, "result_summary": str(task.result_summary or "")[:1500],
        "artifacts": task.artifacts, "updated_at": _iso(task.updated_at),
    }

def _tasks_payload(db: Session, channel_id: int) -> list[dict]:
    """Return active tasks for one channel with assignee handles resolved."""
    tasks = list(db.scalars(
        select(Task).where(Task.channel_id == channel_id, Task.status.in_(ACTIVE_TASK_STATUSES))
        .order_by(Task.id.desc()).limit(50)
    ).all())
    ids = {task.assignee_agent_id for task in tasks if task.assignee_agent_id is not None}
    handles: dict[int, str] = {}
    if ids:
        rows = db.execute(select(Agent.id, Agent.handle).where(Agent.id.in_(ids))).all()
        handles = {int(agent_id): str(handle) for agent_id, handle in rows}
    return [_task_row(task, handles.get(task.assignee_agent_id, "")) for task in tasks]


def _dm_payload(db: Session, agent: Agent, limit: int) -> dict:
    """Return this agent's own 1v1 DM window, never another agent's private thread."""
    channel = db.scalar(select(Channel).where(
        Channel.channel_type == "dm", Channel.dm_agent_id == agent.id
    ).limit(1))
    if channel is None:
        return {"channel_id": None, "messages": [], "has_more": False}
    return _message_payload(db, channel, agent.id, limit)

def _encode_limited(payload) -> bytes:
    """Serialize cache JSON under 64KB, dropping oldest messages when needed."""
    data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    if len(data) <= CACHE_LIMIT_BYTES:
        return data
    if isinstance(payload, dict) and isinstance(payload.get("messages"), list):
        slim = dict(payload)
        messages = [dict(item) for item in payload["messages"] if isinstance(item, dict)]
        while messages:
            messages.pop(0)
            slim["messages"] = messages
            data = json.dumps(slim, ensure_ascii=False, default=str).encode("utf-8")
            if len(data) <= CACHE_LIMIT_BYTES:
                return data
    if isinstance(payload, list):
        rows = list(payload)
        while rows:
            rows.pop()
            data = json.dumps(rows, ensure_ascii=False, default=str).encode("utf-8")
            if len(data) <= CACHE_LIMIT_BYTES:
                return data
        return b"[]"
    return json.dumps({"error": "cache_too_large", "truncated": True}).encode("utf-8")


def sync_local_pull_cache(db: Session, agent: Agent, channel_id: int) -> dict:
    """Write channels/channel/dm/tasks snapshots into the VM cache, never raising."""
    files: list[str] = []
    errors: list[dict] = []
    try:
        channel = db.get(Channel, channel_id)
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent.id
        ))
        if channel is None or member is None:
            return {"ok": False, "files": [], "errors": [{"error": "无权访问该频道"}]}
        payloads = {
            "channels.json": _channels_payload(db, agent),
            f"channel_{channel_id}.json": _message_payload(db, channel, agent.id, 30),
            "dm.json": _dm_payload(db, agent, 15),
            "tasks.json": _tasks_payload(db, channel.id),
        }
        for name, payload in payloads.items():
            try:
                muse_direct_client.upload_workspace_bytes(
                    agent, name, _encode_limited(payload), subdir=_CACHE_DIR
                )
                files.append(name)
            except Exception as exc:  # noqa: BLE001 - one cache file must not block others
                errors.append({"file": name, "error": str(exc)[:200]})
    except Exception as exc:  # noqa: BLE001 - best-effort cache never raises
        logger.warning("hubctl cache sync failed for agent %s: %s", getattr(agent, "id", "?"), exc)
        return {"ok": False, "files": files, "errors": errors + [{"error": str(exc)[:200]}]}
    return {"ok": not errors, "files": files, "errors": errors}

def render_hubctl_script() -> str:
    """Return the dependency-free hubctl.py source installed into every VM."""
    return _HUBCTL_SOURCE


_HUBCTL_SOURCE = r'''#!/usr/bin/env python3
"""Muse Hub agent pull CLI: stdlib only, with offline cache fallback."""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class OfflineError(Exception):
    """Raised when the hub cannot be reached."""


def load_config():
    path = os.path.join(BASE_DIR, "config.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def request(method, path, params=None, body=None, raw=False):
    config = load_config()
    base = str(config.get("hub_url") or "").rstrip("/")
    token = str(config.get("token") or "")
    if not base or not token:
        raise OfflineError("config.json missing hub_url/token")
    query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
    url = base + path + (("?" + query) if query else "")
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=float(config.get("timeout") or 15)) as response:
            payload = response.read()
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise OfflineError(str(exc)) from exc
    if raw:
        return payload
    decoded = json.loads(payload.decode("utf-8"))
    return decoded.get("data", decoded) if isinstance(decoded, dict) else decoded

def read_cache(name):
    with open(os.path.join(BASE_DIR, "cache", name), "r", encoding="utf-8") as handle:
        return json.load(handle)


def trim_messages(payload, limit=None, before=None, keyword=None):
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        return payload
    rows = [row for row in payload["messages"] if isinstance(row, dict)]
    if before is not None:
        rows = [row for row in rows if int(row.get("id") or 0) < before]
    if keyword:
        needle = keyword.casefold()
        rows = [row for row in rows if needle in str(row.get("content") or "").casefold()]
    if limit and len(rows) > limit:
        rows = rows[-limit:]
    result = dict(payload)
    result["messages"] = rows
    return result


def cmd_channels(args):
    try:
        return request("GET", "/api/agent-bridge/channels")
    except OfflineError:
        return read_cache("channels.json")


def _unread_increment(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        return payload
    rows = [row for row in payload["messages"] if isinstance(row, dict)]
    last_self = -1
    for index, row in enumerate(rows):
        if row.get("sender_role") == "self":
            last_self = index
    result = dict(payload)
    result["messages"] = [row for row in rows[last_self + 1:] if row.get("sender_role") != "system"]
    return result


def cmd_unread(args):
    path = "/api/agent-bridge/channels/%d/messages" % args.channel_id
    try:
        return request("GET", path, {"unread_only": "true"})
    except OfflineError:
        return _unread_increment(read_cache("channel_%d.json" % args.channel_id))


def cmd_history(args):
    path = "/api/agent-bridge/channels/%d/messages" % args.channel_id
    try:
        return request("GET", path, {"limit": args.limit, "before_id": args.before})
    except OfflineError:
        data = read_cache("channel_%d.json" % args.channel_id)
        return trim_messages(data, limit=args.limit, before=args.before)


def cmd_search(args):
    path = "/api/agent-bridge/channels/%d/messages" % args.channel_id
    try:
        return request("GET", path, {"q": args.keyword, "limit": args.limit})
    except OfflineError:
        data = read_cache("channel_%d.json" % args.channel_id)
        return trim_messages(data, limit=args.limit, keyword=args.keyword)

def cmd_dm(args):
    try:
        return request("GET", "/api/agent-bridge/dm/messages", {"limit": args.limit})
    except OfflineError:
        return trim_messages(read_cache("dm.json"), limit=args.limit)


def cached_tasks():
    rows = read_cache("tasks.json")
    if isinstance(rows, dict):
        rows = rows.get("tasks") or rows.get("items") or []
    return rows if isinstance(rows, list) else []


def cmd_tasks(args):
    params = {"channel_id": args.channel_id} if args.channel_id else None
    try:
        return request("GET", "/api/agent-bridge/tasks", params)
    except OfflineError:
        rows = cached_tasks()
        if args.channel_id:
            rows = [row for row in rows if int(row.get("channel_id") or 0) == args.channel_id]
        return rows


def cmd_task(args):
    try:
        return request("GET", "/api/agent-bridge/tasks/%d" % args.task_id)
    except OfflineError:
        for row in cached_tasks():
            if int(row.get("id") or 0) == args.task_id:
                return row
        raise OfflineError("task not found in cache")


def cmd_fetch(args):
    blob = request("GET", "/api/agent-bridge/media/" + urllib.parse.quote(args.file_id), raw=True)
    dest = args.dest or os.path.basename(args.file_id) or "download.bin"
    with open(dest, "wb") as handle:
        handle.write(blob)
    return {"file_id": args.file_id, "saved": os.path.abspath(dest), "bytes": len(blob)}

def cmd_propose(args):
    with open(args.content_file, "r", encoding="utf-8") as handle:
        content = handle.read()
    return request("POST", "/api/agent-bridge/soul-proposals", body={
        "title": args.title, "reason": args.reason, "proposed_content": content,
        "target_file": args.target,
    })


def cmd_memory(args):
    return request("GET", "/api/agent-bridge/channels/%d/memory" % args.channel_id)


def cmd_memory_search(args):
    import urllib.parse
    q = urllib.parse.quote(args.keyword)
    return request(
        "GET",
        "/api/agent-bridge/channels/%d/memory/search?q=%s&limit=%d"
        % (args.channel_id, q, args.limit),
    )


def cmd_memory_add(args):
    body = {"kind": args.kind, "content": args.content}
    if args.sources:
        body["source_message_ids"] = [
            int(part.strip()) for part in args.sources.split(",") if part.strip()
        ]
    return request("POST", "/api/agent-bridge/channels/%d/memory" % args.channel_id, body=body)


def cmd_react(args):
    return request(
        "POST",
        "/api/agent-bridge/channels/%d/messages/%d/reactions" % (args.channel_id, args.message_id),
        body={"emoji": args.emoji},
    )


def cmd_seen(args):
    return request(
        "POST",
        "/api/agent-bridge/channels/%d/read" % args.channel_id,
        body={"message_id": args.to},
    )


def cmd_brief(args):
    cid = args.channel_id
    unread = cmd_unread(args)
    msgs = unread.get("messages", []) if isinstance(unread, dict) else []
    try:
        mem = request("GET", "/api/agent-bridge/channels/%d/memory" % cid)
    except Exception:
        mem = {}
    try:
        tasks = cmd_tasks(args)
    except Exception:
        tasks = []
    active = [t for t in (tasks if isinstance(tasks, list) else []) if t.get("status") in ("pending", "running", "waiting_human", "rejected")]
    summary = (mem.get("summary") or {}).get("content", "") if isinstance(mem, dict) else ""
    items = mem.get("items", []) if isinstance(mem, dict) else []
    return {
        "channel_id": cid,
        "cursor": unread.get("cursor", 0) if isinstance(unread, dict) else 0,
        "unread_messages": msgs[-10:],
        "active_tasks": active[:10],
        "summary": summary[:600],
        "pinned_rules": [i.get("content", "")[:200] for i in items[:8]],
    }


def add_query_commands(sub):
    parser = sub.add_parser("brief", help="one-shot bundle: unread + active tasks + channel memory")
    parser.add_argument("channel_id", type=int)
    parser.set_defaults(handler=cmd_brief)
    parser = sub.add_parser("channels", help="list accessible channels")
    parser.set_defaults(handler=cmd_channels)
    parser = sub.add_parser("unread", help="show unread channel messages")
    parser.add_argument("channel_id", type=int)
    parser.set_defaults(handler=cmd_unread)
    parser = sub.add_parser("history", help="show channel history")
    parser.add_argument("channel_id", type=int)
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--before", type=int)
    parser.set_defaults(handler=cmd_history)
    parser = sub.add_parser("search", help="search channel messages")
    parser.add_argument("channel_id", type=int)
    parser.add_argument("keyword")
    parser.add_argument("--limit", type=int, default=20)
    parser.set_defaults(handler=cmd_search)
    parser = sub.add_parser("dm", help="show your 1v1 DM")
    parser.add_argument("--limit", type=int, default=15)
    parser.set_defaults(handler=cmd_dm)


def add_action_commands(sub):
    parser = sub.add_parser("tasks", help="list active tasks")
    parser.add_argument("channel_id", nargs="?", type=int)
    parser.set_defaults(handler=cmd_tasks)
    parser = sub.add_parser("task", help="show one task")
    parser.add_argument("task_id", type=int)
    parser.set_defaults(handler=cmd_task)
    parser = sub.add_parser("fetch", help="download an attachment")
    parser.add_argument("file_id")
    parser.add_argument("dest", nargs="?")
    parser.set_defaults(handler=cmd_fetch)
    parser = sub.add_parser("propose-soul", help="submit a SOUL.md proposal")
    parser.add_argument("--title", required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--content-file", required=True)
    parser.add_argument("--target", default="SOUL.md")
    parser.set_defaults(handler=cmd_propose)
    parser = sub.add_parser("memory", help="show channel memory and read cursor")
    parser.add_argument("channel_id", type=int)
    parser.set_defaults(handler=cmd_memory)
    parser = sub.add_parser("memory-search", help="layered search: ledger, summaries, messages")
    parser.add_argument("channel_id", type=int)
    parser.add_argument("keyword")
    parser.add_argument("--limit", type=int, default=20)
    parser.set_defaults(handler=cmd_memory_search)
    parser = sub.add_parser("memory-add", help="record source-backed channel memory")
    parser.add_argument("channel_id", type=int)
    parser.add_argument("--kind", choices=("decision", "fact", "open_question"), default="decision")
    parser.add_argument("--content", required=True)
    parser.add_argument("--sources", default="")
    parser.set_defaults(handler=cmd_memory_add)
    parser = sub.add_parser("react", help="emoji-ack a message without a text reply")
    parser.add_argument("channel_id", type=int)
    parser.add_argument("message_id", type=int)
    parser.add_argument("--emoji", default="👍")
    parser.set_defaults(handler=cmd_react)
    parser = sub.add_parser("seen", help="mark channel messages read through an id")
    parser.add_argument("channel_id", type=int)
    parser.add_argument("--to", dest="to", type=int, required=True)
    parser.set_defaults(handler=cmd_seen)

def build_parser():
    parser = argparse.ArgumentParser(prog="hubctl.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    add_query_commands(sub)
    add_action_commands(sub)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        result = args.handler(args)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        print(json.dumps({"error": "http_error", "status": exc.code, "detail": detail},
                         ensure_ascii=False))
        return 1
    except (OfflineError, OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
