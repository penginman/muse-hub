"""Scoped Muse session bindings: channel, thread or task."""

import logging
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Agent, AgentSessionBinding, Channel, ChannelMember

logger = logging.getLogger("muse.session_bindings")


def scope_for_run(run, task, trigger) -> tuple[str, int]:
    """Pick the execution scope: task first, then thread, then the channel."""
    if task is not None and getattr(task, "id", None) is not None:
        return "task", int(task.id)
    thread_id = getattr(trigger, "thread_id", None) if trigger is not None else None
    if thread_id:
        return "thread", int(thread_id)
    return "channel", int(run.channel_id)


def get_binding(
    db: Session, agent_id: int, scope_type: str, scope_id: int
) -> AgentSessionBinding | None:
    return db.scalar(select(AgentSessionBinding).where(
        AgentSessionBinding.agent_id == agent_id,
        AgentSessionBinding.scope_type == scope_type,
        AgentSessionBinding.scope_id == scope_id,
    ))


def get_or_create_binding(
    db: Session, agent_id: int, channel_id: int, scope_type: str, scope_id: int
) -> AgentSessionBinding:
    binding = get_binding(db, agent_id, scope_type, scope_id)
    if binding is None:
        binding = AgentSessionBinding(
            agent_id=agent_id, channel_id=channel_id,
            scope_type=scope_type, scope_id=scope_id,
        )
        # Seed a channel binding from the legacy membership row when present.
        if scope_type == "channel":
            member = db.scalar(select(ChannelMember).where(
                ChannelMember.channel_id == channel_id,
                ChannelMember.agent_id == agent_id,
            ))
            if member is not None:
                binding.meta_session_id = member.meta_session_id
                binding.prompt_session_id = member.prompt_session_id
                binding.prompt_context_hash = member.prompt_context_hash
        db.add(binding)
        db.flush()
    return binding


def ensure_meta_session(db: Session, agent: Agent, channel: Channel, binding) -> str | None:
    """Return the bound Muse session, creating a side chat when missing."""
    if binding.meta_session_id:
        return binding.meta_session_id
    from app.services import muse_direct_client

    snapshot = SimpleNamespace(
        id=agent.id, handle=agent.handle, muse_cookie_enc=agent.muse_cookie_enc,
        muse_proxy_url=agent.muse_proxy_url, muse_session_id=agent.muse_session_id,
    )
    label = {"channel": channel.name, "thread": f"{channel.name} · 话题",
             "task": f"{channel.name} · 任务"}.get(binding.scope_type, channel.name)
    try:
        created = muse_direct_client.create_session(snapshot, f"Muse Hub · {label}"[:80])
    except Exception as error:  # noqa: BLE001 - fall back cleanly
        logger.warning("session creation failed for @%s: %s", agent.handle, error)
        return agent.muse_session_id or None
    if created:
        binding.meta_session_id = created
        if binding.scope_type == "channel":
            member = db.scalar(select(ChannelMember).where(
                ChannelMember.channel_id == channel.id,
                ChannelMember.agent_id == agent.id,
            ))
            if member is not None:
                member.meta_session_id = created
        db.commit()
    return created or agent.muse_session_id or None
