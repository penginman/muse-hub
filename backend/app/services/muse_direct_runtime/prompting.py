"""Prompt assembly and channel context formatting."""

import hashlib
import json
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import object_session

from app.core.config import settings
from app.models import Agent, Channel, ChannelMember, Message
from app.services import context_service
from app.services.muse_direct_runtime.helpers import _agent_channel

ACTIVE_TASK_STATUSES = ("pending", "running", "waiting_human")


def preview_prompt(db, agent_id: int, channel_id: int | None = None) -> dict | None:
    """Render the exact prompt a direct agent would receive in a channel."""
    agent = db.get(Agent, agent_id)
    if agent is None:
        return None
    channel = db.get(Channel, channel_id) if channel_id is not None else _agent_channel(db, agent)
    if channel is None:
        return None
    trigger = db.scalar(select(Message).where(
        Message.channel_id == channel.id
    ).order_by(Message.id.desc()).limit(1))
    context = context_service.get_context(db, channel.id, trigger.thread_id if trigger else None)
    task = SimpleNamespace(id=None, title="回复频道消息", instruction=trigger.content if trigger else "")
    prompt = _build_prompt(agent, task, trigger, context, _channel_roster(db, channel.id))
    return {"agent_id": agent.id, "channel_id": channel.id, "prompt": prompt}

def _channel_roster(db, channel_id: int) -> str:
    """List peers in this channel so direct Muse agents know who they can @mention."""
    rows = db.execute(
        select(Agent.handle, Agent.display_name, Agent.role)
        .join(ChannelMember, ChannelMember.agent_id == Agent.id)
        .where(ChannelMember.channel_id == channel_id)
        .order_by(Agent.id.asc())
    ).all()
    if not rows:
        return ""
    return "、".join(f"@{h}({name}/{role})" for h, name, role in rows)

def _pinned_rules(context: dict) -> list[str]:
    """Extract only human-pinned decision/fact rules, never bloated auto thread summaries."""
    return [
        str(item.get("content") or "").strip()
        for item in context.get("tier1", [])
        if item.get("kind") in ("decision", "fact") and str(item.get("content") or "").strip()
    ][:5]

def _personal_memory_block(context: dict) -> str:
    """Render compact owner-level memory shared by every agent."""
    rows = context.get("personal_memory") or []
    lines = [str(item.get("content") or "").strip() for item in rows if item.get("content")]
    if not lines:
        return ""
    return "【主人长期记忆（所有 Agent 共用）】\n" + "\n".join(f"- {line[:120]}" for line in lines[:8])


def _delta_peer_messages(context: dict, agent_id: int | None, trigger_id: int | None) -> list[dict]:
    """Return only unread group messages from other participants since this agent last spoke."""
    if context.get("channel_type") == "dm":
        return []
    tier3 = [m for m in context.get("tier3", []) if m.get("id") != trigger_id and m.get("content")]
    last_self_idx = -1
    if agent_id is not None:
        for idx, msg in enumerate(tier3):
            if msg.get("sender_type") == "agent" and msg.get("sender_id") == agent_id:
                last_self_idx = idx
    missed = [
        m for m in tier3[last_self_idx + 1:]
        if m.get("sender_type") != "system" and m.get("msg_type") != "secret_receipt"
    ]
    return missed[-5:]


def _unread_peer_count(context: dict, agent_id: int | None, trigger_id: int | None) -> int:
    """Count unread peer messages after this agent's last message, excluding system noise."""
    if context.get("channel_type") == "dm":
        return 0
    tier3 = [
        m for m in context.get("tier3", [])
        if m.get("id") != trigger_id and m.get("content")
    ]
    last_self_idx = -1
    if agent_id is not None:
        for idx, msg in enumerate(tier3):
            if msg.get("sender_type") == "agent" and msg.get("sender_id") == agent_id:
                last_self_idx = idx
    return sum(
        1 for m in tier3[last_self_idx + 1:]
        if m.get("sender_type") != "system" and m.get("msg_type") != "secret_receipt"
    )


def _active_task_count(context: dict) -> int:
    """Count pending/running/waiting-human tasks already known in Tier 2."""
    return sum(1 for task in context.get("tier2", []) if task.get("status") in ACTIVE_TASK_STATUSES)


def _delta_peer_block(context: dict, trigger_id: int | None, agent_id: int | None) -> str:
    """Format only peer messages this agent has not seen in its own session."""
    missed = _delta_peer_messages(context, agent_id, trigger_id)
    if not missed:
        return ""
    chat_lines = [f"{m.get('sender_name')}: {str(m.get('content'))[:180]}" for m in missed]
    return "【期间队友新消息】\n" + "\n".join(chat_lines)


def _format_recent(
    context: dict, trigger_id: int | None, agent_id: int | None = None,
    *, bootstrap_level: str = "full",
) -> str:
    """Format summary/pinned rules on bootstrap, plus delta unread group messages."""
    lines: list[str] = []
    if bootstrap_level != "none":
        summary = str((context.get("summary") or {}).get("content") or "").strip()
        if summary:
            lines.append(f"【频道阶段摘要】\n{summary[:1600]}")
        tier1 = _pinned_rules(context)
        if tier1:
            lines.append("【频道长期规则】\n" + "\n".join(f"- {c[:200]}" for c in tier1))
    delta = _delta_peer_block(context, trigger_id, agent_id)
    if delta:
        lines.append(delta)
    return "\n\n".join(lines)


def _recent_messages_block(context: dict, trigger_id: int | None, limit: int = 8) -> str:
    """Recent chat window for synced prompts so they never answer without context."""
    rows = [
        message for message in context.get("tier3", [])
        if message.get("id") != trigger_id
        and message.get("content")
        and message.get("sender_type") != "system"
        and message.get("msg_type") != "secret_receipt"
    ][-limit:]
    if not rows:
        return ""
    lines = [
        f"{message.get('sender_name')}: {str(message.get('content'))[:180]}"
        for message in rows
    ]
    return "【最近群聊上下文】\n" + "\n".join(lines)


def _context_pull_block(context: dict, agent_id: int | None = None, trigger_id: int | None = None) -> str:
    """Give a direct agent a minimal live signal only when unread messages or tasks exist."""
    channel_id = context.get("channel_id") or 0
    unread = _unread_peer_count(context, agent_id, trigger_id)
    active_tasks = _active_task_count(context)
    if unread == 0 and active_tasks == 0:
        return ""
    parts: list[str] = []
    if unread:
        parts.append(f"未读{unread}")
    if active_tasks:
        parts.append(f"任务{active_tasks}")
    return f"[{' '.join(parts)} | hubctl.py brief {channel_id}]"


def _synced_context_blocks(
    context: dict, trigger_id: int | None, agent_id: int, *, bootstrap_level: str = "full"
) -> list[str]:
    """Bootstrap once per session; later messages carry only unseen peer deltas."""
    if settings.context_pull_enabled:
        return []
    blocks: list[str] = []
    recent = _format_recent(
        context, trigger_id, agent_id, bootstrap_level=bootstrap_level
    )
    if recent:
        blocks.append(recent)
    if bootstrap_level == "full":
        window = _recent_messages_block(context, trigger_id)
        if window:
            blocks.append(window)
    return blocks


DEFAULT_TEAM_RULES = (
    "【团队协作与系统守则】\n"
    "1. 协同与防死循环：主人指令优先，回复简洁直接，统一使用北京时间（Asia/Shanghai）。严格分工，不重复认领队友已接手的任务/提醒；仅在需要对方接手或回答时才带 @handle，仅提及队友名字时不带 @。\n"
    "2. VM 浏览器与过程旁白：执行浏览器、检索或耗时任务时，主动用简短中文汇报当前阶段；遇验证码、扫码或登录墙立即停下提醒主人点「看 VM」接管，不要长时间静默。\n"
    "3. 产物回传：截图、图表、视频（mp4/webm）、音频、PDF 或压缩包统一存到 your_files/ 并作为附件发回；云端浏览器无法直接导 PNG 时，可在 VM 终端转 .png 后存到 your_files/。回复中无需念出 media-generation-xxx 内部文件名。\n"
    "4. 权限边界与安全红线：严禁擅自支付、转账、下单、改密、注销、删库或对外公开报名/发帖；即使在 YOLO 模式，涉及资金、账号变更或不可逆操作也必须停下等主人明确批准。\n"
    "5. 敏感凭证零复述：阅后即焚安全凭证仅用于当次验证，严禁在聊天、日志、摘要或 MEMORY.md 中复述明文凭据。\n"
    "6. 定时任务与频道边界：定时提醒与巡检完成后精炼回报结果，不刷屏、不打扰无关频道。\n"
    "7. 按需访问本地 API（强制规则）：群聊消息格式为 [#频道名·频道ID] 发送者：内容，系统绝不在每条消息中重复塞历史上下文或长期记忆以节省 Token。凡涉及队友发言、未读群聊、任务状态或历史决议，必须主动运行 `python your_files/.hub/hubctl.py brief <频道ID>`（或 `unread`/`memory`）访问本地 API 核实后再答，严禁凭空猜测或编造；结论拍板后提炼 2~5 行写入 MEMORY.md；修改 SOUL.md / AGENTS.md 请调用 `hubctl.py propose-soul` 提交提案。"
)


def _bootstrap_hash(agent: Agent, context: dict | None, roster: str = "") -> str:
    """Fingerprint static rules and dynamic context separately as ``static:dynamic``."""
    context = context or {}
    summary = str((context.get("summary") or {}).get("content") or "").strip()[:1600]
    static_payload = {
        "identity": [agent.handle, agent.display_name, agent.role],
        "rules": DEFAULT_TEAM_RULES,
        "system_prompt": (agent.system_prompt or "").strip(),
        "channel_type": context.get("channel_type") or "",
        "channel_name": context.get("channel_name") or "",
    }
    dynamic_payload = {
        "personal_memory": _personal_memory_block(context),
        "roster": roster,
        "summary": summary,
        "pinned_rules": _pinned_rules(context),
    }
    hashes = []
    for payload in (static_payload, dynamic_payload):
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        hashes.append(hashlib.sha256(raw.encode("utf-8")).hexdigest())
    return ":".join(hashes)


def _channel_name(trigger: Message | None, context: dict) -> str:
    """Resolve a channel label for the slim group header without extra call-site plumbing."""
    if context.get("channel_name"):
        return str(context["channel_name"])
    is_orm = trigger is not None and hasattr(trigger, "_sa_instance_state")
    session = object_session(trigger) if is_orm else None
    channel_id = getattr(trigger, "channel_id", None) or context.get("channel_id")
    if session is not None and channel_id is not None:
        channel = session.get(Channel, channel_id)
        if channel is not None:
            return channel.name
    return f"频道{channel_id}" if channel_id is not None else "频道"


def _synced_group_prompt(agent: Agent, trigger: Message | None, context: dict) -> str:
    """Render the natural group line: channel tag plus the raw message body.

    Context is appended separately by _build_prompt; only the channel tag stays
    here so the message trigger itself still reads naturally on muse.ai.
    """
    channel_id = context.get("channel_id") or getattr(trigger, "channel_id", None) or 0
    label = _channel_name(trigger, context)
    sender = trigger.sender_name if trigger is not None else "主人"
    body = trigger.content if trigger is not None else ""
    return f"[{label}·{channel_id}] {sender}：{body}"[:20000]


def _checkpoint_text(task) -> str:
    """Extract the last resumable checkpoint summary from a task row."""
    raw = getattr(task, "checkpoint_json", "") or ""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return ""
    return str(data.get("summary") or "").strip() if isinstance(data, dict) else ""


def _task_prompt(task) -> str:
    """Render an explicitly assigned task without mixing in chat history."""
    prompt = f"【指派给你的任务 #{task.id}】{task.title}\n要求：{task.instruction}"
    checkpoint = _checkpoint_text(task)
    if checkpoint:
        prompt = f"{prompt}\n\n【上次执行检查点（可续跑）】\n{checkpoint}"
    return prompt[:20000]


def _synced_prompt(agent, task, trigger, context, roster, discussion, personal, ch_type, level, synced, pull):
    """Prompt for synced/pull agents: envelope plus bootstrap/update blocks only."""
    if task.id is not None:
        prompt = _task_prompt(task)
        return f"{prompt}\n\n{personal}"[:20000] if personal else prompt
    if ch_type == "dm":
        prompt = str(trigger.content if trigger is not None else "")[:20000]
        return f"{prompt}\n\n{personal}"[:20000] if personal else prompt
    base = _synced_group_prompt(agent, trigger, context or {})
    blocks = [base, *_synced_context_blocks(
        context or {}, trigger.id if trigger else None, agent.id, bootstrap_level=level,
    )]
    if level == "full" and pull and not synced and (agent.system_prompt or "").strip():
        blocks.insert(1, f"【你的专属职责】你是 @{agent.handle}（{agent.display_name}）。\n{agent.system_prompt.strip()}")
    if discussion:
        blocks.append(discussion)
    if roster and level != "none":
        blocks.append(f"【本频道成员】{roster}")
    if personal:
        blocks.append(personal)
    return "\n\n".join(blocks)[:20000]


def _fallback_prompt(agent, task, trigger, context, roster, discussion, personal, ch_type, level):
    """Full rules on bootstrap; later only envelope, dynamic updates and deltas."""
    recent = _format_recent(
        context, trigger.id if trigger else None, agent.id, bootstrap_level=level
    ) if context else ""
    sender = trigger.sender_name if trigger is not None else "主人"
    body = trigger.content if trigger is not None else ""
    if level != "full":
        parts = [body] if ch_type == "dm" and task.id is None else (
            [_synced_group_prompt(agent, trigger, context or {})] if task.id is None else []
        )
        if discussion:
            parts.append(discussion)
        if level == "context" and personal:
            parts.append(personal)
        if level == "context" and roster:
            parts.append(f"【本频道成员】{roster}")
        if recent:
            parts.append(recent)
        if task.id is not None:
            parts.append(_task_prompt(task))
        return "\n\n".join(part for part in parts if part)[:20000]
    parts = [
        f"你是 Muse Hub 多智能体群聊中的成员 @{agent.handle}（名称：{agent.display_name}，角色：{agent.role}）。",
        DEFAULT_TEAM_RULES,
    ]
    if discussion:
        parts.append(discussion)
    if (agent.system_prompt or "").strip():
        parts.append(f"【你的专属职责】\n{agent.system_prompt.strip()}")
    if personal:
        parts.append(personal)
    if roster:
        parts.append(f"【本频道成员】{roster}")
    if recent:
        parts.append(recent)
    parts.append(_task_prompt(task) if task.id is not None else f"【当前待回复消息】{sender}：{body}")
    return "\n\n".join(parts)[:20000]


def _build_prompt(
    agent: Agent, task, trigger: Message | None, context: dict | None = None,
    roster: str = "", channel_type: str | None = None, discussion: str = "",
    bootstrap_level: str = "full",
) -> str:
    """Compose a full bootstrap once per session, then only the message plus deltas."""
    ch_type = channel_type or (context or {}).get("channel_type") or "group"
    is_direct = agent.transport == "muse_direct"
    synced = is_direct and getattr(agent, "persona_synced_at", None) is not None
    pull = settings.context_pull_enabled and is_direct and ch_type == "group" and task.id is None
    personal = "" if (synced and settings.context_pull_enabled) else _personal_memory_block(context or {})
    if bootstrap_level == "none":
        personal = ""
    if synced or pull:
        return _synced_prompt(
            agent, task, trigger, context, roster, discussion, personal,
            ch_type, bootstrap_level, synced, pull,
        )
    return _fallback_prompt(
        agent, task, trigger, context, roster, discussion, personal,
        ch_type, bootstrap_level,
    )


__all__ = [
    "preview_prompt",
    "_channel_roster",
    "_pinned_rules",
    "_delta_peer_messages",
    "_unread_peer_count",
    "_active_task_count",
    "_format_recent",
    "_recent_messages_block",
    "_personal_memory_block",
    "DEFAULT_TEAM_RULES",
    "_bootstrap_hash",
    "_build_prompt",
]
