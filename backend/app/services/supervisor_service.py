"""Single point of truth for who supervises (and who reviews) a channel.

Before this module five places each resolved "the supervisor" their own
way -- routing, the shared workspace, ticket markers, the agent API and
permission defaults disagreed whenever ``channels.default_agent_id`` and
the ``supervisor`` channel role pointed at different people, or a
``coordinator``-role agent was present without either designation. Every
consumer now asks :func:`channel_supervisor`:

1. the channel's ``default_agent_id`` when that agent is a non-observer
   member;
2. otherwise the earliest member holding the ``supervisor`` channel role;
3. otherwise nobody -- a ``coordinator`` agent role alone confers no
   supervisor rights (no ticket create/review, no rules write, no
   workspace single-writer). The one caller that may opt into the old
   coordinator fallback is admin-interjection interrupt merging, where it
   only decides whose running chat run merges, never any permission.

Writes keep the two designations in sync (:func:`designate_supervisor`):
designating a supervisor sets both ``default_agent_id`` and the
``supervisor`` role and demotes the previous holder, and a partial unique
index enforces at most one ``supervisor`` role per channel in the DB.

The ``reviewer`` channel role is wired to ticket review: a reviewer may
approve/reject tickets in review (never their own, never create, never
force-close an open ticket), alongside the supervisor.
"""

from __future__ import annotations

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.logging_config import audit
from app.models import Agent, Channel, ChannelMember


def _member(db: Session, channel_id: int, agent_id: int) -> ChannelMember | None:
    return db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel_id,
        ChannelMember.agent_id == agent_id,
    ))


def _coordinator_fallback(db: Session, channel: Channel) -> Agent | None:
    """Legacy interrupt-merge target; confers no supervisor rights."""
    if channel.channel_type == "dm" and channel.dm_agent_id is not None:
        agent = db.get(Agent, channel.dm_agent_id)
        if agent is not None and (agent.role or "").lower() == "coordinator":
            return agent
        return None
    agent_id = db.scalar(
        select(Agent.id)
        .join(ChannelMember, ChannelMember.agent_id == Agent.id)
        .where(
            ChannelMember.channel_id == channel.id,
            func.lower(Agent.role) == "coordinator",
            ChannelMember.channel_role != "observer",
        )
        .order_by(ChannelMember.id.asc()).limit(1)
    )
    return db.get(Agent, agent_id) if agent_id is not None else None


def channel_supervisor(
    db: Session, channel: Channel, *, coordinator_fallback: bool = False
) -> Agent | None:
    """Resolve the one supervisor of a channel, or None if undesignated."""
    if channel.default_agent_id is not None:
        member = _member(db, channel.id, channel.default_agent_id)
        if member is not None and member.channel_role != "observer":
            return db.get(Agent, channel.default_agent_id)
    member = db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel.id,
        ChannelMember.channel_role == "supervisor",
    ).order_by(ChannelMember.id.asc()).limit(1))
    if member is not None:
        return db.get(Agent, member.agent_id)
    if coordinator_fallback:
        return _coordinator_fallback(db, channel)
    return None


def is_channel_supervisor(db: Session, channel: Channel, agent_id: int) -> bool:
    """Whether this agent is the channel's one supervisor."""
    supervisor = channel_supervisor(db, channel)
    return supervisor is not None and supervisor.id == agent_id


def channel_reviewers(db: Session, channel: Channel) -> list[Agent]:
    """Members holding the reviewer role, earliest first."""
    return list(db.scalars(
        select(Agent)
        .join(ChannelMember, ChannelMember.agent_id == Agent.id)
        .where(
            ChannelMember.channel_id == channel.id,
            ChannelMember.channel_role == "reviewer",
        )
        .order_by(ChannelMember.id.asc())
    ).all())


def is_channel_reviewer(db: Session, channel: Channel, agent_id: int) -> bool:
    """Whether this agent holds the reviewer role in the channel."""
    member = _member(db, channel.id, agent_id)
    return member is not None and member.channel_role == "reviewer"


def can_review_ticket(db: Session, channel: Channel, agent: Agent, task) -> bool:
    """Supervisor, or a reviewer who is not the ticket's assignee."""
    if is_channel_supervisor(db, channel, agent.id):
        return True
    return (
        is_channel_reviewer(db, channel, agent.id)
        and task.assignee_agent_id != agent.id
    )


def _candidate_channels(db: Session, agent: Agent) -> list[Channel]:
    ids = set(db.scalars(select(ChannelMember.channel_id).where(
        ChannelMember.agent_id == agent.id)).all())
    ids.update(db.scalars(select(Channel.id).where(
        Channel.default_agent_id == agent.id)).all())
    return [db.get(Channel, channel_id) for channel_id in sorted(ids)]


def is_supervisor_anywhere(db: Session, agent: Agent) -> bool:
    """Whether the agent is the designated supervisor of any channel."""
    return any(
        channel is not None and is_channel_supervisor(db, channel, agent.id)
        for channel in _candidate_channels(db, agent)
    )


def is_reviewer_anywhere(db: Session, agent: Agent) -> bool:
    """Whether the agent holds the reviewer role in any channel."""
    return db.scalar(select(ChannelMember.id).where(
        ChannelMember.agent_id == agent.id,
        ChannelMember.channel_role == "reviewer",
    ).limit(1)) is not None


def designate_supervisor(
    db: Session, channel: Channel, agent_id: int | None, *, actor: str = "admin"
) -> None:
    """Make ``agent_id`` the channel's one supervisor, keeping both
    designations (default agent + supervisor role) in sync.

    The previous holder is demoted to ``member`` first so the partial
    unique index never sees two supervisors. ``agent_id=None`` clears
    both designations. Caller commits.
    """
    previous = channel_supervisor(db, channel)
    db.execute(
        update(ChannelMember)
        .where(
            ChannelMember.channel_id == channel.id,
            ChannelMember.channel_role == "supervisor",
        )
        .values(channel_role="member")
    )
    db.flush()
    channel.default_agent_id = agent_id
    if agent_id is not None:
        member = _member(db, channel.id, agent_id)
        if member is not None:
            member.channel_role = "supervisor"
    db.flush()
    if previous is None or previous.id != agent_id:
        audit(
            "channel.supervisor_designated", actor=actor,
            channel_id=channel.id,
            supervisor_agent_id=agent_id,
            previous_supervisor_agent_id=previous.id if previous else None,
        )
