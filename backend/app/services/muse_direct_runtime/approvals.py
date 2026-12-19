"""Meta Sentinel approval synchronization and decision cards."""

import asyncio
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.db import SessionLocal, release_connection
from app.models import Agent, AgentRun, Channel, InteractionRequest, Message
from app.models.base import utcnow
from app.realtime.hub import manager
from app.services import bridge_service, context_service, muse_direct_client, notification_service
from app.services.muse_direct_runtime.credential_cards import sync_agent_credential_cards
from app.services.muse_direct_runtime.helpers import _agent_channel, _try_auto_refresh
from app.services.muse_direct_runtime.state import logger


def _approval_expiry(row: dict) -> datetime:
    """Convert a Sentinel millisecond deadline into a naive UTC datetime."""
    value = row.get("expires_at_ms")
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).replace(tzinfo=None)
    return (utcnow() + timedelta(minutes=10)).replace(tzinfo=None)

def _choice_options(row: dict) -> list[dict]:
    """Normalize native options into the API choice shape."""
    options = row.get("options") if isinstance(row.get("options"), list) else []
    result = []
    for option in options:
        if not isinstance(option, dict) or not option.get("kind"):
            continue
        result.append({
            "choice_id": str(option["kind"]),
            "label": str(option.get("label") or option["kind"]),
            "kind": str(option["kind"]),
            "scope": option.get("scope") if isinstance(option.get("scope"), (str, dict)) else None,
        })
    return result or [
        {"choice_id": "allow_once", "label": "允许一次", "kind": "allow_once", "scope": None},
        {"choice_id": "deny", "label": "拒绝", "kind": "deny", "scope": None},
    ]

def _approval_description(row: dict) -> str:
    """Build the human-readable card body, including useful details."""
    parts = [str(row.get("summary") or "").strip()]
    details = row.get("details")
    if isinstance(details, dict) and details:
        parts.append(json.dumps(details, ensure_ascii=False, default=str)[:4000])
    elif isinstance(details, list) and details:
        rows = [
            f"{item.get('label')}: {item.get('value')}"
            for item in details
            if isinstance(item, dict) and item.get("label") and item.get("value")
        ]
        if rows:
            parts.append("\n".join(rows)[:4000])
    return "\n".join(part for part in parts if part) or "Meta Muse 请求一次敏感操作授权。"

def _new_native_card(db, agent: Agent, row: dict, channel: Channel, **values) -> InteractionRequest:
    """Persist one native approval card and its visible message."""
    status = values.get("status", "pending")
    title = str(row.get("title") or row.get("action") or "Meta Muse 审批")[:200]
    icon = "🛡️ YOLO 自动放行" if status == "approved" else "🔐 Meta Sentinel 审批"
    message = Message(
        channel_id=channel.id,
        sender_type="agent",
        sender_id=agent.id,
        sender_name=agent.handle,
        msg_type="approval",
        content=f"{icon}：{title}\n{_approval_description(row)}"[:5000],
        mentions_json="[]",
        hop_count=0,
    )
    db.add(message)
    db.flush()
    interaction = InteractionRequest(
        channel_id=channel.id,
        message_id=message.id,
        agent_id=agent.id,
        kind="muse_native_approval",
        external_approval_id=str(row.get("id") or ""),
        choices_json=json.dumps(_choice_options(row), ensure_ascii=False),
        title=title,
        description=_approval_description(row),
        status=status,
        decision_choice=values.get("decision_choice"),
        decision_note=values.get("decision_note"),
        resolved_by=values.get("resolved_by"),
        resolved_at=utcnow() if status != "pending" else None,
        expires_at=_approval_expiry(row),
    )
    db.add(interaction)
    if status == "pending":
        agent.status = "waiting_human"
        agent.current_step = f"等待 Meta 原生审批：{title}"
    db.flush()
    return interaction

def _yolo_choice(row: dict) -> str:
    """Prefer a one-shot allow when YOLO is enabled."""
    kinds = [str(option.get("kind")) for option in row.get("options") or [] if isinstance(option, dict)]
    for candidate in ("allow_once", "allow_always"):
        if candidate in kinds:
            return candidate
    return "allow_once"

def _yolo_scope(row: dict, choice: str) -> str | None:
    """Return a matching allow_always scope for the YOLO decision."""
    for option in row.get("options") or []:
        if not isinstance(option, dict) or option.get("kind") != choice:
            continue
        scope = option.get("scope")
        return scope if isinstance(scope, str) and scope else None
    return None

def _mark_auth_expired(db, agent: Agent, detail: str) -> None:
    """Persist the auth-expired alert state and notify once per transition."""
    was_expired = agent.status == "auth_expired"
    agent.status = "auth_expired"
    agent.current_step = detail[:200]
    db.commit()
    if not was_expired:
        notification_service.notify_webhook(
            "auth_expired", f"@{agent.handle} 登录已失效", detail[:500]
        )

def _decide_yolo(db, agent: Agent, external_id: str, choice: str, kwargs: dict) -> str:
    """Apply one YOLO approval without holding a pooled DB connection."""
    release_connection(db)
    try:
        muse_direct_client.decide_approval(agent, external_id, choice, **kwargs)
    except muse_direct_client.MuseAuthError:
        _mark_auth_expired(db, agent, "Muse Cookie 已失效，YOLO 审批失败")
        return "auth_expired"
    except Exception as error:  # noqa: BLE001
        logger.warning("yolo decide failed for %s: %s", external_id, error)
        return "error"
    return "ok"


def sync_agent_approvals(db, agent: Agent) -> list[InteractionRequest]:
    """Synchronize one agent's Sentinel approvals, deduplicating by external id."""
    if agent.status == "auth_expired" or not agent.muse_cookie_enc:
        return []
    release_connection(db)
    try:
        rows = muse_direct_client.list_pending_approvals(agent)
    except muse_direct_client.MuseAuthError:
        _mark_auth_expired(db, agent, "Muse Cookie 已失效，请热更新")
        return []
    except Exception as error:  # noqa: BLE001
        logger.warning("approval sync failed for @%s: %s", agent.handle, error)
        return []
    channel = _agent_channel(db, agent)
    created = []
    # Reconcile cards resolved outside Hub (e.g. approved in the Muse app):
    # a pending card that vanished from Sentinel is no longer pending, and
    # the agent must not stay waiting_human forever.
    pending_ids = {str(row.get("id") or "") for row in rows}
    stale_cards = list(db.scalars(select(InteractionRequest).where(
        InteractionRequest.agent_id == agent.id,
        InteractionRequest.kind == "muse_native_approval",
        InteractionRequest.status == "pending",
    )).all())
    resolved_externally = False
    for card in stale_cards:
        if card.external_approval_id and card.external_approval_id not in pending_ids:
            card.status = "expired"
            card.decision_note = "已在 Muse 外部处理，不再待审批"
            card.resolved_by = "external"
            card.resolved_at = utcnow()
            resolved_externally = True
    if resolved_externally and agent.status == "waiting_human":
        still_pending = any(
            card.status == "pending" for card in stale_cards
        ) or bool(pending_ids)
        if not still_pending:
            running = db.scalar(select(AgentRun.id).where(
                AgentRun.agent_id == agent.id, AgentRun.status == "running"
            ).limit(1))
            agent.status = "working" if running is not None else "idle"
            agent.current_step = "审批已处理，继续执行" if running is not None else "审批已处理"
    for row in rows:
        external_id = str(row.get("id") or "")
        if not external_id or channel is None:
            continue
        exists = db.scalar(
            select(InteractionRequest.id).where(
                InteractionRequest.agent_id == agent.id,
                InteractionRequest.external_approval_id == external_id,
            )
        )
        if exists is not None:
            continue
        if agent.approval_policy == "yolo":
            choice = _yolo_choice(row)
            scope = _yolo_scope(row, choice)
            kwargs = {"always_scope": scope} if scope else {}
            outcome = _decide_yolo(db, agent, external_id, choice, kwargs)
            if outcome == "auth_expired":
                break
            if outcome != "ok":
                continue
            created.append(_new_native_card(
                db, agent, row, channel, status="approved", decision_choice=choice,
                decision_note="YOLO 自动放行", resolved_by="yolo",
            ))
        else:
            card = _new_native_card(db, agent, row, channel)
            created.append(card)
            notification_service.notify_webhook(
                "approval", f"新的审批请求：@{agent.handle}", _approval_description(row)
            )
    db.commit()
    return created

def _sync_agent_in_thread(agent_id: int) -> tuple[bool, list[int], bool, list[int]]:
    """Run blocking Sentinel poll for one agent in a worker thread with its own session."""
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        if agent is None:
            return False, [], False, []
        was_auth_expired = agent.status == "auth_expired"
        status_before = agent.status
        created = sync_agent_approvals(db, agent)
        credential_cards, resolved_cards = sync_agent_credential_cards(db, agent)
        created.extend(credential_cards)
        auth_changed = agent.status == "auth_expired" and not was_auth_expired
        return (
            auth_changed, [item.id for item in created],
            agent.status != status_before, [item.id for item in resolved_cards],
        )

async def sync_approvals_once() -> int:
    """Poll every direct agent without blocking the asyncio event loop."""
    with SessionLocal() as db:
        agent_ids = list(db.scalars(select(Agent.id).where(
            Agent.transport == "muse_direct", Agent.muse_cookie_enc.is_not(None)
        )).all())
    count = 0
    for idx, agent_id in enumerate(agent_ids):
        if idx > 0:
            await asyncio.sleep(0.4)
        auth_changed, created_ids, status_changed, resolved_ids = await asyncio.to_thread(
            _sync_agent_in_thread, agent_id
        )
        if auth_changed and await _try_auto_refresh(agent_id):
            continue
        if not auth_changed and not created_ids and not status_changed and not resolved_ids:
            continue
        with SessionLocal() as db:
            agent = db.get(Agent, agent_id)
            if agent is None:
                continue
            if auth_changed or status_changed:
                await bridge_service.broadcast_agent_status(db, agent)
            for interaction_id in created_ids:
                interaction = db.get(InteractionRequest, interaction_id)
                if interaction is None:
                    continue
                message = db.get(Message, interaction.message_id)
                if message is not None:
                    await manager.broadcast(
                        message.channel_id, "message.created", context_service.message_to_dict(message)
                    )
                await manager.broadcast(interaction.channel_id, "agent.status", {
                    "agent_id": agent.id, "handle": agent.handle, "status": agent.status,
                    "current_step": agent.current_step, "progress": agent.progress,
                })
            for interaction_id in resolved_ids:
                interaction = db.get(InteractionRequest, interaction_id)
                if interaction is None:
                    continue
                await manager.broadcast(interaction.channel_id, "interaction.resolved", {
                    "interaction_id": interaction.id, "status": interaction.status,
                    "action": "continue", "agent_id": interaction.agent_id,
                    "task_id": interaction.task_id, "decision_note": interaction.decision_note,
                })
            count += len(created_ids)
    return count


__all__ = [
    "_approval_expiry",
    "_choice_options",
    "_approval_description",
    "_new_native_card",
    "_yolo_choice",
    "_yolo_scope",
    "_mark_auth_expired",
    "sync_agent_approvals",
    "_sync_agent_in_thread",
    "sync_approvals_once",
]
