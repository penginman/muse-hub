"""Three-stage message routing, DM dispatch and loop guards."""

import json
import re
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import Agent, AgentRun, Channel, ChannelMember, Message, RoutingDecision, Task, User
from app.models.base import utcnow
from app.schemas.message import MessageCreate
from app.services import channel_service, media_service
from app.services.muse_direct.cancellation import interrupt_agent

MENTION_RE = re.compile(r"(?<![\w@])@([a-zA-Z0-9][a-zA-Z0-9_-]*)")
PURE_ACK_RE = re.compile(
    r"^(?:收到|好的|好哒|明白|了解|知道了|辛苦了?|没问题|同意|确认|已同步|已收到|谢谢|感谢|ok|okay|got it|roger|thanks|ack)+"
    r"(?:[，,。.！!~\s]*(?:收到|好的|明白|了解|辛苦了?|没问题|同意|确认|谢谢|ok|got it))*$",
    re.I,
)
COOLDOWN_SECONDS = 3
ADMIN_HANDLE = "admin"  # human owner mention: recorded, never routed to an agent


FENCED_CODE_RE = re.compile(r"(?ms)^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n.*?^[ \t]{0,3}\1[ \t]*$|^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n.*\Z")
INLINE_CODE_RE = re.compile(r"(`+)(.+?)\1", re.S)
ESCAPED_MENTION_RE = re.compile(r"(?<!\\)((?:\\\\)*)\\@")


def _mention_scan_text(content: str) -> str:
    r"""Blank code spans/fences and \@ escapes so discussing a handle never wakes it."""
    text = FENCED_CODE_RE.sub(lambda m: "\n" * m.group(0).count("\n"), content or "")
    text = INLINE_CODE_RE.sub(" ", text)
    return ESCAPED_MENTION_RE.sub(r"\1 ", text)


def _is_pure_ack(content: str) -> bool:
    """Detect short courtesy-only agent acknowledgments that should not wake mentioned peers."""
    if "?" in (content or "") or "？" in (content or ""):
        return False
    stripped = MENTION_RE.sub("", _mention_scan_text(content))
    cleaned = re.sub(r"^[\s,，:：。.!！~\-]+|[\s,，:：。.!！~\-]+$", "", stripped)
    return 0 < len(cleaned) <= 18 and bool(PURE_ACK_RE.fullmatch(cleaned))
MAX_AUTO_TARGETS = 2
AUTO_CONTINUATION_TRIGGER_TYPES = ("mention", "router", "discuss")


def parse_mentions(content: str) -> list[str]:
    r"""Extract unique lowercase @handles, keeping the special @all token.

    Handles inside code fences/spans and \@-escaped handles are discussion,
    not mentions, and never route or record.
    """
    handles: list[str] = []
    for raw in MENTION_RE.findall(_mention_scan_text(content)):
        handle = raw.lower()
        if handle not in handles:
            handles.append(handle)
    return handles


def _active_pairs(db: Session, channel_id: int, auto_only: bool = False) -> list[tuple[Agent, ChannelMember]]:
    """Return active channel members, optionally restricted to auto_reply."""
    excluded = ("pending_handshake", "offline", "auth_expired") if auto_only else ("pending_handshake", "offline")
    statement = (
        select(Agent, ChannelMember)
        .join(ChannelMember, ChannelMember.agent_id == Agent.id)
        .where(
            ChannelMember.channel_id == channel_id,
            Agent.status.not_in(excluded),
        )
        .order_by(ChannelMember.id.asc())
    )
    if auto_only:
        statement = statement.where(ChannelMember.auto_reply.is_(True))
    return list(db.execute(statement).all())


def _recent_agent_run(db: Session, channel_id: int, agent_id: int) -> bool:
    """Enforce the per-agent 3-second auto-reply cooldown."""
    cutoff = utcnow() - timedelta(seconds=COOLDOWN_SECONDS)
    return db.scalar(
        select(AgentRun.id)
        .where(
            AgentRun.channel_id == channel_id,
            AgentRun.agent_id == agent_id,
            AgentRun.status.in_(("running", "waiting_approval", "done")),
            AgentRun.created_at >= cutoff,
        )
        .limit(1)
    ) is not None


def _create_runs(
    db: Session, channel: Channel, message: Message, agents: list[Agent], trigger_type: str
) -> list[AgentRun]:
    """Create deduplicated queued runs, filtering self-mentions and cooldowns."""
    created: list[AgentRun] = []
    for agent in agents:
        if message.sender_type == "agent" and (
            agent.id == message.sender_id or agent.handle.lower() == message.sender_name.lower().lstrip("@")
        ):
            continue
        exists = db.scalar(
            select(AgentRun.id).where(
                AgentRun.trigger_message_id == message.id, AgentRun.agent_id == agent.id
            )
        )
        cooling_down = message.sender_type == "agent" and _recent_agent_run(db, channel.id, agent.id)
        if exists is not None or cooling_down:
            continue
        run = AgentRun(
            channel_id=channel.id,
            trigger_message_id=message.id,
            agent_id=agent.id,
            trigger_type=trigger_type,
            status="queued",
            hop_count=message.hop_count,
        )
        db.add(run)
        created.append(run)
    if created:
        db.flush()
    return created


def _write_decision(
    db: Session,
    channel: Channel,
    message: Message,
    strategy: str,
    candidates: list[str],
    selected: list[int],
    reason: str,
) -> RoutingDecision:
    """Persist the audit trail for one routing decision."""
    decision = RoutingDecision(
        channel_id=channel.id,
        message_id=message.id,
        strategy=strategy,
        candidates_json=json.dumps(candidates, ensure_ascii=False),
        selected_agent_ids_json=json.dumps(selected),
        reason=reason,
    )
    db.add(decision)
    db.flush()
    return decision


def _system_notice(db: Session, channel: Channel, message: Message, content: str) -> Message:
    """Append a system notice to the channel."""
    notice = Message(
        channel_id=channel.id,
        sender_type="system",
        sender_id=None,
        sender_name="system",
        msg_type="system",
        content=content,
        mentions_json="[]",
        hop_count=message.hop_count,
    )
    db.add(notice)
    db.flush()
    return notice


def _cancel_auto_continuations(db: Session, channel: Channel) -> list[int]:
    """Cancel queued auto-reply runs without touching task runs."""
    return channel_service.cancel_queued_runs(
        db,
        channel.id,
        "human_priority",
        commit=False,
        trigger_types=AUTO_CONTINUATION_TRIGGER_TYPES,
    )


def _supervisor_agent_id(db: Session, channel: Channel) -> int | None:
    """Resolve the channel supervisor: default agent, supervisor role, coordinator."""
    if channel.default_agent_id is not None:
        member = db.scalar(select(ChannelMember.id).where(
            ChannelMember.channel_id == channel.id,
            ChannelMember.agent_id == channel.default_agent_id,
        ))
        if member is not None:
            return channel.default_agent_id
    member = db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel.id,
        ChannelMember.channel_role == "supervisor",
    ).order_by(ChannelMember.id.asc()).limit(1))
    if member is not None:
        return member.agent_id
    if channel.channel_type == "dm" and channel.dm_agent_id is not None:
        agent = db.get(Agent, channel.dm_agent_id)
        if agent is not None and (agent.role or "").lower() == "coordinator":
            return agent.id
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
    return agent_id


def _interrupt_supervisor_chat(
    db: Session, channel: Channel, runs: list[AgentRun]
) -> list[dict]:
    """Interrupt the supervisor's running chat run when admin interjects.

    Only a non-task run in this same channel is interrupted; worker task
    runs and runs in other channels keep going. The new run links back to
    the interrupted one so its prompt can merge both instructions, and it
    jumps the agent's queue. Local cancellation is signalled by the caller
    after commit; remote cancellation is the route layer's job.
    """
    supervisor_id = _supervisor_agent_id(db, channel)
    new_run = next((run for run in runs if run.agent_id == supervisor_id), None)
    if supervisor_id is None or new_run is None:
        return []
    running = list(db.scalars(
        select(AgentRun).where(
            AgentRun.channel_id == channel.id,
            AgentRun.agent_id == supervisor_id,
            AgentRun.status == "running",
            AgentRun.task_id.is_(None),
            AgentRun.trigger_type.in_(AUTO_CONTINUATION_TRIGGER_TYPES),
            AgentRun.id != new_run.id,
        ).order_by(AgentRun.id.asc())
    ).all())
    snapshots: list[dict] = []
    for run in running:
        claimed = db.execute(
            update(AgentRun)
            .where(AgentRun.id == run.id, AgentRun.status == "running")
            .values(
                status="interrupted", finished_at=utcnow(),
                error_detail="interrupted_by_admin",
            )
        )
        if claimed.rowcount:
            snapshots.append({
                "run_id": run.id, "agent_id": run.agent_id,
                "trigger_message_id": run.trigger_message_id,
            })
    if not snapshots:
        return []
    new_run.interrupted_run_id = snapshots[-1]["run_id"]
    queued_max = db.scalar(select(func.max(AgentRun.priority)).where(
        AgentRun.agent_id == supervisor_id,
        AgentRun.status == "queued",
        AgentRun.id != new_run.id,
    ))
    new_run.priority = max(int(queued_max or 0) + 1, 1)
    agent = db.get(Agent, supervisor_id)
    if agent is not None:
        agent.status = "working"
        agent.current_task_id = None
        agent.current_step = "已收到插话，合并处理中"
        agent.progress = 15
    return snapshots


def _existing_result(db: Session, message: Message) -> dict | None:
    """Return the prior routing outcome when a message is replayed."""
    decision = db.scalar(select(RoutingDecision).where(RoutingDecision.message_id == message.id))
    if decision is None:
        return None
    return {
        "triggered_agent_ids": decision.selected_agent_ids,
        "routing_strategy": decision.strategy,
        "hop_limit_reached": decision.strategy == "hop_limit",
        "cancelled_run_ids": [],
    }


def _route_dm(db: Session, channel: Channel, message: Message, human_interrupt: bool = False) -> dict:
    """DM messages trigger their target agent directly without an @ mention."""
    target = db.get(Agent, channel.dm_agent_id) if channel.dm_agent_id else None
    cancelled = _cancel_auto_continuations(db, channel) if message.sender_type == "human" else []
    targets = [target] if target is not None and message.sender_type == "human" else []
    runs = _create_runs(db, channel, message, targets, "router")
    interrupted = (
        _interrupt_supervisor_chat(db, channel, runs) if human_interrupt else []
    )
    decision = _write_decision(
        db, channel, message, "dm", [target.handle] if target else [], [run.agent_id for run in runs],
        "私聊消息直达目标智能体",
    )
    db.commit()
    for item in interrupted:
        interrupt_agent(item["agent_id"])
    return {
        "triggered_agent_ids": [run.agent_id for run in runs],
        "routing_strategy": "dm",
        "hop_limit_reached": False,
        "cancelled_run_ids": cancelled,
        "interrupted_runs": interrupted,
        "routing_decision_id": decision.id,
    }


def _label_mentioned(content: str, label: str) -> bool:
    """Match plain-text names with word boundaries so short handles don't hit substrings."""
    label = (label or "").strip()
    if not label:
        return False
    if re.fullmatch(r"[A-Za-z0-9_-]+", label):
        return bool(re.search(rf"(?<!\w){re.escape(label)}(?!\w)", content, re.I))
    return label.lower() in (content or "").lower()


def _text_mentioned_target(pairs: list[tuple[Agent, ChannelMember]], content: str) -> Agent | None:
    """Pick the longest online handle/display-name clearly named in the message text."""
    matches: list[tuple[int, Agent]] = []
    for agent, _member in pairs:
        for label in (agent.handle, agent.display_name):
            if _label_mentioned(content, label):
                matches.append((len(label), agent))
                break
    return max(matches, key=lambda item: item[0])[1] if matches else None


def _recent_task_target(db: Session, channel_id: int, pairs: list[tuple[Agent, ChannelMember]]) -> Agent | None:
    """Return the assignee of a task active in this channel within 15 minutes."""
    online = {agent.id: agent for agent, _member in pairs}
    cutoff = utcnow() - timedelta(minutes=15)
    agent_id = db.scalar(
        select(Task.assignee_agent_id)
        .where(
            Task.channel_id == channel_id,
            Task.status.in_(("pending", "running", "waiting_human")),
            Task.updated_at >= cutoff,
            Task.assignee_agent_id.is_not(None),
        )
        .order_by(Task.updated_at.desc())
        .limit(1)
    )
    return online.get(agent_id) if agent_id else None


def _last_speaker_target(db: Session, channel_id: int, pairs: list[tuple[Agent, ChannelMember]]) -> Agent | None:
    """Return the most recent agent speaker active within 10 minutes."""
    online = {agent.id: agent for agent, _member in pairs}
    cutoff = utcnow() - timedelta(minutes=10)
    agent_id = db.scalar(
        select(Message.sender_id)
        .where(
            Message.channel_id == channel_id,
            Message.sender_type == "agent",
            Message.sender_id.is_not(None),
            Message.created_at >= cutoff,
        )
        .order_by(Message.id.desc())
        .limit(1)
    )
    return online.get(agent_id) if agent_id else None


def _single_target(
    db: Session, channel: Channel, message: Message, pairs: list[tuple[Agent, ChannelMember]]
) -> tuple[Agent | None, str]:
    """Choose one online member for an unmentioned message.

    A channel supervisor (default agent first, then supervisor role) always
    answers unmentioned messages: a member name appearing in the text is
    discussion, not a summons, and must not steal routing from the
    supervisor. Only supervisor-less channels fall back to smart picking:
    name > active task > last speaker > idle coordinator > idle RR.
    """
    filtered = [
        (agent, member) for agent, member in pairs
        if member.channel_role != "observer"
        and not (message.sender_type == "agent" and agent.id == message.sender_id)
    ]
    if channel.default_agent_id is not None:
        for agent, _member in filtered:
            if agent.id == channel.default_agent_id:
                return agent, "频道默认主管接话"
    for agent, member in filtered:
        if member.channel_role == "supervisor":
            return agent, "频道主管接话"
    if target := _text_mentioned_target(filtered, message.content):
        return target, "文本提及成员名"
    if target := _recent_task_target(db, channel.id, filtered):
        return target, "延续活跃任务负责人"
    if target := _last_speaker_target(db, channel.id, filtered):
        return target, "延续最近发言成员"
    idle_agents = [agent for agent, _member in filtered if agent.status == "idle"]
    idle_coord = next((agent for agent in idle_agents if (agent.role or "").lower() == "coordinator"), None)
    if idle_coord is not None:
        return idle_coord, "总管统筹优先"
    pool = idle_agents or [agent for agent, _member in filtered]
    rotated = _round_robin(db, channel.id, pool, limit=1)
    reason = "空闲成员轮询" if idle_agents else "在线成员轮询"
    return (rotated[0], reason) if rotated else (None, "无可用成员")


def _group_targets(
    db: Session, channel: Channel, message: Message, mentions: list[str], dispatch_mode: str
) -> tuple[list[Agent], str, list[str], str]:
    """Resolve explicit mentions first, otherwise smart single-target or discuss routing."""
    pairs = _active_pairs(db, channel.id, auto_only=False)
    by_handle = {
        agent.handle.lower(): agent for agent, member in pairs
        if member.channel_role != "observer"
    }
    if mentions:
        if "all" in mentions:
            selected = [
                agent for agent, member in pairs
                if member.auto_reply and member.channel_role != "observer"
                and agent.status != "auth_expired"
            ]
            return _dedupe_agents(selected), "mention", list(by_handle), "全体成员提及"
        selected = [by_handle[handle] for handle in mentions if handle in by_handle]
        return _dedupe_agents(selected), "mention", list(by_handle), "显式 @提及"
    auto_pairs = _active_pairs(db, channel.id, auto_only=True)
    auto_agents = [agent for agent, _member in auto_pairs]
    if dispatch_mode == "discuss" or "/discuss" in message.content.lower():
        selected = _round_robin(db, channel.id, auto_agents)
        return selected, "discuss", [agent.handle for agent in auto_agents], "多智能体讨论轮询"
    supervisor = _channel_supervisor(db, channel)
    if supervisor is not None:
        # No-mention, no-reply: with a supervisor present, unmentioned
        # messages queue for the supervisor alone -- even when they are
        # offline or auto_reply is off -- never smart-pick someone else.
        if message.sender_type == "agent" and message.sender_id == supervisor.id:
            return [], "router", [supervisor.handle], "主管自己的未@消息不触发"
        return [supervisor], "router", [supervisor.handle], "频道主管接话（未@只给主管排队）"
    target, reason = _single_target(db, channel, message, auto_pairs)
    return ([target] if target else []), "router", [agent.handle for agent in auto_agents], reason


def _channel_supervisor(db: Session, channel: Channel) -> Agent | None:
    """Channel supervisor regardless of online/auto_reply state, if any."""
    if channel.default_agent_id is not None:
        member = db.scalar(select(ChannelMember).where(
            ChannelMember.channel_id == channel.id,
            ChannelMember.agent_id == channel.default_agent_id,
            ChannelMember.channel_role != "observer",
        ))
        if member is not None:
            return db.get(Agent, channel.default_agent_id)
    member = db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel.id,
        ChannelMember.channel_role == "supervisor",
    ).order_by(ChannelMember.id.asc()).limit(1))
    return db.get(Agent, member.agent_id) if member is not None else None


def _dedupe_agents(agents: list[Agent]) -> list[Agent]:
    """Keep the first occurrence of every agent."""
    seen: set[int] = set()
    result: list[Agent] = []
    for agent in agents:
        if agent.id not in seen:
            seen.add(agent.id)
            result.append(agent)
    return result


def _round_robin(
    db: Session, channel_id: int, agents: list[Agent], limit: int = MAX_AUTO_TARGETS
) -> list[Agent]:
    """Pick at most two agents, rotating the start by previous decision count."""
    if not agents:
        return []
    seen_count = int(
        db.scalar(select(func.count()).select_from(RoutingDecision).where(RoutingDecision.channel_id == channel_id)) or 0
    )
    start = seen_count % len(agents)
    count = min(limit, len(agents))
    return [agents[(start + offset) % len(agents)] for offset in range(count)]


def route_message(
    db: Session, channel: Channel, message: Message, dispatch_mode: str = "chat",
    human_interrupt: bool = False,
) -> dict:
    """Route one message through mention, discuss/router and guard stages."""
    existing = _existing_result(db, message)
    if existing is not None:
        return existing
    if channel.is_muted:
        _write_decision(db, channel, message, "muted", [], [], "频道已静音")
        db.commit()
        return {"triggered_agent_ids": [], "routing_strategy": "muted", "hop_limit_reached": False, "cancelled_run_ids": []}
    if channel.channel_type == "dm":
        return _route_dm(db, channel, message, human_interrupt=human_interrupt)
    cancelled = _cancel_auto_continuations(db, channel) if message.sender_type == "human" else []
    raw_mentions = parse_mentions(message.content)
    # @admin addresses the human owner; it must not wake any agent (not even
    # an agent that happens to use the handle), alone or beside agent mentions.
    mentions = [handle for handle in raw_mentions if handle != ADMIN_HANDLE]
    if message.sender_type == "agent" and message.sender_name:
        own_handle = message.sender_name.lower().lstrip("@")
        mentions = [handle for handle in mentions if handle != own_handle]
        if mentions and _is_pure_ack(message.content):
            mentions = []
    if message.hop_count >= channel.max_hops:
        notice = _system_notice(db, channel, message, f"⚠️ 已触发最大接力深度（max_hops={channel.max_hops}），自动路由停止。")
        decision = _write_decision(db, channel, message, "hop_limit", mentions, [], "达到 hop 上限")
        db.commit()
        return {
            "triggered_agent_ids": [],
            "routing_strategy": "hop_limit",
            "hop_limit_reached": True,
            "cancelled_run_ids": cancelled,
            "system_message_id": notice.id,
            "routing_decision_id": decision.id,
        }
    if not mentions and (message.sender_type == "agent" or raw_mentions):
        selected, strategy, candidates, reason = [], "mention", [], "跳过自提及或纯礼貌确认"
    else:
        selected, strategy, candidates, reason = _group_targets(db, channel, message, mentions, dispatch_mode)
    trigger_type = "discuss" if strategy == "discuss" else ("mention" if strategy == "mention" else "router")
    runs = _create_runs(db, channel, message, selected, trigger_type)
    interrupted = (
        _interrupt_supervisor_chat(db, channel, runs) if human_interrupt else []
    )
    decision = _write_decision(db, channel, message, strategy, candidates, [run.agent_id for run in runs], reason)
    db.commit()
    for item in interrupted:
        interrupt_agent(item["agent_id"])
    return {
        "triggered_agent_ids": [run.agent_id for run in runs],
        "routing_strategy": strategy,
        "hop_limit_reached": False,
        "cancelled_run_ids": cancelled,
        "interrupted_runs": interrupted,
        "routing_decision_id": decision.id,
    }


def post_human_message(db: Session, channel: Channel, user: User, payload: MessageCreate) -> tuple[Message, dict]:
    """Persist a human message and immediately route it."""
    attachments = media_service.attachment_meta(payload.attachment_ids)
    meta_json = json.dumps({"attachments": attachments} if attachments else {}, ensure_ascii=False)
    message = Message(
        channel_id=channel.id,
        thread_id=payload.thread_id,
        sender_type="human",
        sender_id=user.id,
        sender_name=user.username,
        msg_type="chat",
        content=payload.content,
        mentions_json=json.dumps(parse_mentions(payload.content), ensure_ascii=False),
        meta_json=meta_json,
        hop_count=0,
    )
    db.add(message)
    db.flush()
    result = route_message(db, channel, message, payload.dispatch_mode, human_interrupt=True)
    db.refresh(message)
    return message, result


def post_agent_message(
    db: Session, channel: Channel, agent: Agent, content: str, hop_count: int = 1,
    thread_id: int | None = None, meta: dict | None = None
) -> tuple[Message, dict]:
    """Persist an agent reply (used by tests and the future bridge)."""
    message = Message(
        channel_id=channel.id,
        thread_id=thread_id,
        sender_type="agent",
        sender_id=agent.id,
        sender_name=agent.handle,
        msg_type="chat",
        content=content,
        mentions_json=json.dumps(parse_mentions(content), ensure_ascii=False),
        meta_json=json.dumps(meta or {}, ensure_ascii=False),
        hop_count=hop_count,
    )
    db.add(message)
    db.flush()
    result = route_message(db, channel, message, "chat")
    db.refresh(message)
    return message, result
