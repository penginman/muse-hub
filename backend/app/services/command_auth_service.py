"""Unified command authorization: one gate for every agent command path.

Before this module the permission whitelist governed only the agent API.
The same capability exercised through a chat marker, the external bridge
or MCP skipped the whitelist entirely, so disabling a permission -- or
revoking the token outright -- could be bypassed by switching transport
(audit P0, 2026-12-19). Every entry path now calls :func:`authorize`:

- agent API routes (``/api/agent-api/...``),
- ticket/avatar markers inside agent replies (any transport that posts
  a reply funnels into the marker processors),
- bridge service task claim/progress/complete and bridge/MCP message
  posting, bridge/MCP task reads.

Revocation is checked first; after that a denial reports the identity
reason when identity also fails (it names who *can* act, which is the
actionable part), otherwise the whitelist reason:

1. Unknown action: denied (fail closed).
2. A revoked API token denies every action on every transport.
3. Whitelist actions (``API_PERMISSIONS``) need the permission open.
   Agents never issued a token fall back to the role defaults the admin
   panel shows for them, so legacy/external agents keep working under
   exactly the policy the panel advertises.
4. Identity/role: supervisor-only create, supervisor-or-reviewer review
   (reviewer never own ticket, never force-close an open one),
   assignee-only complete, member-only read/post, own-only avatar,
   supervisor-anywhere rules write. Granting a whitelist permission
   never overrides these; it only lifts the cap in step 3.

Admin actions (panel, admin ticket close/cancel, avatar override) are
not agent commands and do not pass through here.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError
from app.core.logging_config import audit
from app.models import API_PERMISSIONS, Agent, Channel, ChannelMember, Task
from app.models.agent_api import default_permissions
from app.services import agent_api_service, supervisor_service

# Bridge-only commands with no whitelist key: revocation and identity
# still apply, so a revoked agent cannot claim/progress/post externally.
BRIDGE_ACTIONS = ("tasks.claim", "tasks.progress", "messages.post")
ACTIONS = (*API_PERMISSIONS, *BRIDGE_ACTIONS)


def _deny(actor: Agent, action: str, channel: Channel | None, reason: str):
    audit("command.denied", actor=actor.handle, command_action=action,
          channel_id=channel.id if channel is not None else None,
          reason=reason)
    raise ForbiddenError(reason)


def _effective_permissions(db: Session, actor: Agent) -> dict:
    """Stored whitelist, or the panel's role defaults when no token row."""
    row = agent_api_service.get_token_row(db, actor.id)
    if row is None:
        return default_permissions(
            supervisor_service.is_supervisor_anywhere(db, actor),
            supervisor_service.is_reviewer_anywhere(db, actor))
    agent_api_service.backfill_permission_defaults(db, row, actor)
    return row.permissions


def is_revoked(db: Session, actor: Agent) -> bool:
    """Whether admin revoked this agent's API token (all transports)."""
    row = agent_api_service.get_token_row(db, actor.id)
    return row is not None and row.revoked


def _member(db: Session, channel: Channel, actor: Agent) -> bool:
    return db.scalar(select(ChannelMember.id).where(
        ChannelMember.channel_id == channel.id,
        ChannelMember.agent_id == actor.id,
    )) is not None


def _check_identity(db, actor, action, channel, task, target_agent):
    """Role/ownership rules; returns a denial reason or None."""
    if action == "tickets.create":
        if channel is None or not supervisor_service.is_channel_supervisor(
                db, channel, actor.id):
            supervisor = (supervisor_service.channel_supervisor(db, channel)
                          if channel is not None else None)
            who = f"@{supervisor.handle}" if supervisor else "（未设置）"
            return f"只有频道主管 {who} 能建单"
    elif action == "tickets.review":
        if channel is None:
            return "只有频道主管或审查者能审查"
        if supervisor_service.is_channel_supervisor(db, channel, actor.id):
            return None
        if task is not None and (
                not supervisor_service.can_review_ticket(
                    db, channel, actor, task)
                or task.status != "waiting_human"):
            return ("只有频道主管或审查者能审查"
                    "（审查者不能审自己的单，也不能关未待审查的单）")
        if task is None and not supervisor_service.is_channel_reviewer(
                db, channel, actor.id):
            return "只有频道主管或审查者能审查"
    elif action == "tickets.complete":
        if task is not None and task.assignee_agent_id != actor.id:
            return (f"#{task.id} 的负责人不是 @{actor.handle}，"
                    "只能回写自己的任务单")
    elif action in ("tickets.read", "messages.post"):
        if channel is not None and not _member(db, channel, actor):
            return "不是该频道成员"
    elif action in ("tasks.claim", "tasks.progress"):
        if task is not None and task.assignee_agent_id not in (None, actor.id):
            return "任务已指派给其他智能体"
        if channel is not None and not _member(db, channel, actor):
            return "不是该频道成员"
    elif action == "avatar.upload":
        if target_agent is not None and target_agent.id != actor.id:
            return "只能改自己的头像"
    elif action == "rules.write":
        if not supervisor_service.is_supervisor_anywhere(db, actor):
            return "只有频道主管能改全局规则"
    return None


def authorize(
    db: Session, actor: Agent, action: str,
    channel: Channel | None = None, *, task: Task | None = None,
    target_agent: Agent | None = None,
) -> None:
    """Allow one agent command or raise ForbiddenError with the reason.

    ``channel``/``task`` scope the identity check; omit ``task`` for a
    generic capability probe (e.g. marker format feedback) and pass it
    whenever a concrete ticket is being acted on.
    """
    if action not in ACTIONS:
        _deny(actor, action, channel, f"未知命令 {action}，已拒绝")
    if is_revoked(db, actor):
        _deny(actor, action, channel,
              f"智能体权限已被吊销，{action} 在所有通道均被拒绝")
    reason = _check_identity(db, actor, action, channel, task, target_agent)
    if action in API_PERMISSIONS and not _effective_permissions(
            db, actor).get(action, False):
        _deny(actor, action, channel,
              reason or f"权限白名单未开放 {action}")
    if reason is not None:
        _deny(actor, action, channel, reason)
