"""Native Muse operations behind the admin side-chat hygiene endpoints."""

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models import AgentSessionBinding, ChannelMember
from app.services import workspace_service
from app.services.muse_direct import session_activity

logger = logging.getLogger("muse.native_ops")


def reset_side_chat(db: Session, channel_id: int, agent_id: int) -> dict:
    """Archive the bound side-chat, then detach it from the channel membership."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    member = db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel_id,
        ChannelMember.agent_id == agent_id,
    ))
    if member is None:
        raise NotFoundError("该智能体不在本频道")
    previous = (member.meta_session_id or "").strip()
    if previous:
        session_activity.session_op(agent, "archive", previous)
    member.meta_session_id = None
    member.prompt_session_id = None
    member.prompt_context_hash = None
    for binding in db.scalars(select(AgentSessionBinding).where(
        AgentSessionBinding.channel_id == channel_id,
        AgentSessionBinding.agent_id == agent_id,
        AgentSessionBinding.scope_type == "channel",
    )).all():
        binding.meta_session_id = None
        binding.prompt_session_id = None
        binding.prompt_context_hash = None
    db.commit()
    return {
        "channel_id": channel_id,
        "agent_id": agent_id,
        "archived_session_id": previous or None,
        "reset": True,
    }


def archive_meta_session(db: Session, agent_id: int, session_id: str, action: str) -> dict:
    """Apply an archive lifecycle action to one official Meta Muse session."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    result = session_activity.session_op(agent, action, session_id)
    return {"session_id": session_id, "action": action, "result": result}


def rename_meta_session(db: Session, agent_id: int, session_id: str, title: str) -> dict:
    """Rename one official Meta Muse side-chat session."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    result = session_activity.rename_session(agent, session_id, title)
    return {"session_id": session_id, "title": str(title or "").strip()[:80], "result": result}


def delete_turn(db: Session, agent_id: int, message_id: str, session_id: str | None) -> dict:
    """Remove a single derailed turn from a side-chat session."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    result = session_activity.delete_chat_turn(agent, message_id, session_id)
    return {"message_id": message_id, "session_id": session_id, "result": result}


def load_activity(db: Session, agent_id: int, limit: int = 30) -> dict:
    """Read the official activity timeline plus the sub-agent roster."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    return {
        "activity": session_activity.list_activity(agent, limit=limit),
        "subagents": session_activity.list_subagents(agent),
    }


def load_goals(db: Session, agent_id: int) -> list[dict]:
    """List official goals so stale reminders can be audited and pruned."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    return session_activity.list_goals(agent)


def remove_goal(db: Session, agent_id: int, goal_id: str) -> dict:
    """Delete one official goal by id."""
    agent = workspace_service.get_direct_agent(db, agent_id)
    result = session_activity.delete_goal(agent, goal_id)
    return {"id": goal_id, "deleted": True, "result": result}


__all__ = [
    "reset_side_chat",
    "archive_meta_session",
    "rename_meta_session",
    "delete_turn",
    "load_activity",
    "load_goals",
    "remove_goal",
]
