"""Sync Meta Muse Secure Store credential-capture cards into Hub interactions."""

import json
from datetime import timedelta

from sqlalchemy import select

from app.models import Agent, Channel, ChannelMember, InteractionRequest, Message
from app.models.base import utcnow
from app.services import muse_direct_client
from app.services.muse_direct_runtime.helpers import _agent_channel
from app.services.muse_direct_runtime.state import logger

_CREDENTIAL_TYPE = "credentials_vault"


def _clean_text(value: object) -> str:
    return str(value or "").replace("\u2066", "").replace("\u2069", "").strip()


def _credential_card(event: dict) -> dict | None:
    """Return the card fields from a credentials_vault presentation delta."""
    payload = event.get("payload") or {}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            return None
    if not isinstance(payload, dict):
        return None
    data = payload.get("data") or {}
    if not isinstance(data, dict) or data.get("type") != _CREDENTIAL_TYPE:
        return None
    body = data.get("data") if isinstance(data.get("data"), dict) else {}
    url = str(body.get("url") or data.get("url") or "")
    external_id = str(data.get("id") or event.get("message_id") or "")[:128]
    if not url or not external_id:
        return None
    state = payload.get("state") if isinstance(payload.get("state"), dict) else {}
    state_data = state.get("data") if isinstance(state.get("data"), dict) else {}
    return {
        "external_id": external_id,
        "title": _clean_text(data.get("title")) or "Secure Store",
        "subtitle": _clean_text(data.get("subtitle")) or "Muse 安全登录",
        "url": url,
        "completed": bool(state_data.get("credential_capture_completed")),
        "method": _clean_text(state_data.get("credential_capture_method")),
    }


def _create_credential_card(db, agent: Agent, channel: Channel, card: dict) -> InteractionRequest:
    """Persist one Secure Store login card and its visible message."""
    description = f"{card['subtitle']}\n请在 Muse Secure Store 完成登录；完成后此卡会自动更新。"
    message = Message(
        channel_id=channel.id,
        sender_type="agent",
        sender_id=agent.id,
        sender_name=agent.handle,
        msg_type="approval",
        content=f"🔐 安全登录卡：{card['title']}\n{description}"[:5000],
        mentions_json="[]",
        hop_count=0,
    )
    db.add(message)
    db.flush()
    interaction = InteractionRequest(
        channel_id=channel.id,
        message_id=message.id,
        agent_id=agent.id,
        kind="external_action",
        external_approval_id=card["external_id"],
        choices_json="[]",
        title=f"安全登录卡 · {card['title']}"[:200],
        description=description,
        action_url=card["url"],
        status="pending",
        expires_at=(utcnow() + timedelta(days=1)).replace(tzinfo=None),
    )
    db.add(interaction)
    db.flush()
    return interaction


def _mark_completed(interaction: InteractionRequest, card: dict) -> bool:
    """Close a pending login card once Muse reports the capture completed."""
    if not card["completed"] or interaction.status != "pending":
        return False
    interaction.status = "continued"
    interaction.decision_choice = card["method"] or "secure_store"
    interaction.decision_note = "Muse Secure Store 登录已完成"
    interaction.resolved_by = "muse"
    interaction.resolved_at = utcnow()
    return True


def _credential_sources(db, agent: Agent) -> list[tuple[str | None, Channel]]:
    """Return channel-scoped Muse sessions plus the legacy single-session fallback."""
    sources: list[tuple[str | None, Channel]] = []
    seen: set[str] = set()
    members = db.scalars(
        select(ChannelMember)
        .where(ChannelMember.agent_id == agent.id)
        .order_by(ChannelMember.channel_id)
    ).all()
    for member in members:
        session_id = member.meta_session_id
        channel = db.get(Channel, member.channel_id)
        if session_id and channel is not None and session_id not in seen:
            seen.add(session_id)
            sources.append((session_id, channel))
    if not sources:
        channel = _agent_channel(db, agent)
        if channel is not None:
            sources.append((agent.muse_session_id or None, channel))
    return sources


def _credential_events(agent: Agent, session_id: str | None) -> list[dict]:
    """Fetch one session's recent events, treating a stale auth as empty."""
    try:
        return muse_direct_client.list_chat_events(
            agent, session_id=session_id, limit=200
        ) or []
    except muse_direct_client.MuseAuthError:
        return []
    except Exception as error:  # noqa: BLE001
        logger.warning(
            "credential card sync failed for %s: %s", agent.handle, error
        )
        return []


def sync_agent_credential_cards(db, agent: Agent) -> tuple[list[InteractionRequest], list[InteractionRequest]]:
    """Sync an agent's Secure Store cards from every channel-scoped session."""
    if agent.status == "auth_expired" or not agent.muse_cookie_enc:
        return [], []
    created: list[InteractionRequest] = []
    resolved: list[InteractionRequest] = []
    for session_id, channel in _credential_sources(db, agent):
        for event in _credential_events(agent, session_id):
            card = _credential_card(event)
            if card is None:
                continue
            existing = db.scalar(select(InteractionRequest).where(
                InteractionRequest.agent_id == agent.id,
                InteractionRequest.external_approval_id == card["external_id"],
            ))
            if existing is not None:
                if _mark_completed(existing, card):
                    resolved.append(existing)
                continue
            if card["completed"]:
                continue
            created.append(_create_credential_card(db, agent, channel, card))
    if created or resolved:
        db.commit()
    return created, resolved


__all__ = ["_credential_card", "sync_agent_credential_cards"]
