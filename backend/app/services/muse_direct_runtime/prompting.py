"""Prompt assembly and channel context formatting."""

import hashlib
import json
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import object_session

from app.core.config import settings
from app.models import Agent, AgentRun, Channel, ChannelMember, Message
from app.services import context_service, shared_workspace_service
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
    context["shared_workspace"] = shared_workspace_service.prompt_context(db, channel, agent.id)
    member = db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel.id, ChannelMember.agent_id == agent.id
    ))
    context["read_cursor"] = int(member.last_read_message_id or 0) if member else 0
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


MAX_UNREAD_DELTA_MESSAGES = 5
MAX_UNREAD_DELTA_CHARS = 180


def _unread_peer_rows(context: dict, agent_id: int | None, trigger_id: int | None) -> list[dict]:
    """Unread peer messages since the read cursor / own last message.

    The cursor captured before the run starts is authoritative; the agent's
    own last message is a floor so already-answered chatter never replays.
    """
    if context.get("channel_type") == "dm":
        return []
    tier3 = [m for m in context.get("tier3", []) if m.get("id") != trigger_id and m.get("content")]
    marker = int(context.get("read_cursor") or 0)
    if agent_id is not None:
        own = [int(m["id"]) for m in tier3
               if m.get("sender_type") == "agent" and m.get("sender_id") == agent_id and m.get("id")]
        marker = max(marker, max(own, default=0))
    return [
        m for m in tier3
        if int(m.get("id") or 0) > marker
        and not (m.get("sender_type") == "agent" and m.get("sender_id") == agent_id)
        and m.get("sender_type") != "system" and m.get("msg_type") != "secret_receipt"
    ]


def _delta_peer_messages(context: dict, agent_id: int | None, trigger_id: int | None) -> list[dict]:
    """Return the capped tail of unread peer messages attached to the prompt."""
    return _unread_peer_rows(context, agent_id, trigger_id)[-MAX_UNREAD_DELTA_MESSAGES:]


def _unread_peer_count(context: dict, agent_id: int | None, trigger_id: int | None) -> int:
    """Count unread peer messages in the current context window."""
    return len(_unread_peer_rows(context, agent_id, trigger_id))


def _delta_peer_block(context: dict, trigger_id: int | None, agent_id: int | None) -> str:
    """Format the capped unread increment; no pull tool is needed to see it."""
    rows = _unread_peer_rows(context, agent_id, trigger_id)
    if not rows:
        return ""
    missed = rows[-MAX_UNREAD_DELTA_MESSAGES:]
    header = "【期间队友新消息】"
    if len(rows) > len(missed):
        header = f"【期间队友新消息】（未读 {len(rows)} 条，显示最近 {len(missed)} 条）"
    lines = [
        f"{m.get('sender_name')}: {str(m.get('content'))[:MAX_UNREAD_DELTA_CHARS]}"
        for m in missed
    ]
    return header + "\n" + "\n".join(lines)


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


def _shared_workspace_block(context: dict) -> str:
    """Tell the agent where the channel workspace is and who may write it."""
    info = context.get("shared_workspace") or {}
    path = str(info.get("path") or "").strip()
    if not path or context.get("channel_type") == "dm":
        return ""
    if info.get("is_supervisor"):
        return (
            f"【频道共享工作区】{path}/（README.md、MEMORY.md、STATUS.md、decisions.md）"
            "已同步到你的 VM，你是主管、唯一写入者：结论拍板、状态变化时直接更新对应文件，"
            "回复后系统会拉回服务器并自动提交；不要把频道结论只留在聊天里。"
        )
    supervisor = str(info.get("supervisor_handle") or "").strip()
    writer = f"主管 @{supervisor}" if supervisor else "频道主管"
    return (
        f"【频道共享工作区】{path}/ 是只读快照，由{writer}单写维护；"
        "需要沉淀结论时在群里建议记什么，不要直接改这些文件（改动不会被回收）。"
    )



def _open_tickets_block(context: dict) -> str:
    """Open ticket summary attached when the supervisor is triggered."""
    rows = (context or {}).get("open_tickets") or []
    if not rows:
        return ""
    labels = {"todo": "待办", "in_progress": "进行中", "in_review": "待审查",
              "rejected": "已打回"}
    lines = []
    for row in rows[:20]:
        line = (f"- #{row.get('id')}《{row.get('title')}》"
                f"{labels.get(row.get('status'), row.get('status'))}"
                f" 负责人 @{row.get('assignee_handle') or '?'}")
        if row.get("result"):
            line += f" 结果：{str(row['result'])[:200]}"
        lines.append(line)
    return "【本频道未结任务单】审查时引用单号：\n" + "\n".join(lines)

def interrupted_instruction(db, run) -> str:
    """Original instruction of the run this run superseded, if any."""
    interrupted_id = getattr(run, "interrupted_run_id", None)
    if not interrupted_id:
        return ""
    interrupted = db.get(AgentRun, interrupted_id)
    if interrupted is None:
        return ""
    trigger = db.get(Message, interrupted.trigger_message_id)
    return str(trigger.content or "").strip() if trigger is not None else ""


def _interrupted_block(context: dict, trigger: Message | None) -> str:
    """Merged-instruction block after admin interjected mid-reply.

    The interrupted run's original instruction rides along so the new run
    answers both in a single reply instead of losing the first request.
    """
    original = str((context or {}).get("interrupted_instruction") or "").strip()
    if not original:
        return ""
    new = str(getattr(trigger, "content", "") or "").strip()
    return (
        "【插话合并】主人刚刚打断了你上一条正在生成的回复，并补充了新指令。"
        "请把下面两条合并处理，只回复一条，不要分别回复，也不要提及打断或系统机制。\n"
        f"被打断的原指令：{original[:4000]}\n"
        f"新指令：{new[:4000]}"
    )


def _synced_context_blocks(
    context: dict, trigger_id: int | None, agent_id: int, *, bootstrap_level: str = "full"
) -> list[str]:
    """Bootstrap once per session; every message carries the unread increment."""
    if settings.context_pull_enabled:
        delta = _delta_peer_block(context, trigger_id, agent_id)
        return [delta] if delta else []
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
    "7. 频道共享工作区：群聊消息格式为 [#频道名·频道ID] 发送者：内容，未读队友消息增量会随消息附带，无需再跑任何拉取工具。每个频道有共享工作区 workspace/hub-shared/channel-<频道ID>/（README.md、MEMORY.md、STATUS.md、decisions.md），由频道主管单写维护：主管在结论拍板、状态变化时更新对应文件，其他成员只读快照、只在群里建议记录什么，不要直接改这些文件。\n"
    "8. 表情示意：收到消息先表情示意已收到、再继续工作——Hub 会在你开始处理时自动给触发消息加示意表情；只需示意收到时只回一个贴合语境的表情（不限定种类，可以有趣味有灵性），不要发文字客套；回复首行单独一个表情加正文时，表情会转成 reaction、正文照常发出。\n"
    "9. 任务单：首选接口通道——用 workspace/hub-api.json 里的 base_url 与令牌（Authorization: Bearer，令牌勿外泄或复述）调 POST /api/agent-api/tickets 建单、GET /api/agent-api/tickets 查单、POST /api/agent-api/tickets/{id}/complete 回写完成、POST /api/agent-api/tickets/{id}/review 审查；接口不可用时才用标记备用：主管派活写「标题：/负责人：@handle/详情：Markdown」三行块（一单一人，不要另外 @负责人，Hub 会建单并触发他），成员完成单独一行写「任务完成 #单号」后跟结果并 @主管，主管审查单独一行写「任务审查 #单号 通过」或「任务审查 #单号 打回」后跟意见。不要用【】括号标记或起止行标记，会被系统吞掉。\n"
    "10. @admin 习惯：向 admin 汇报结果或需要 admin 拍板时带 @admin（会高亮并进入 admin 的「@我的」列表）；派活给成员时不要 @admin，避免打扰。"
    "11. 只是讨论某个 handle 或提及功能本身、不想唤醒对方时，把 handle 放进反引号代码里或写成 \\@handle 转义；代码内和转义的 @ 不会触发路由。"
    "12. 想换自己在 Hub 的头像时，回复带图片附件并写【设置头像】标记，Hub 会存为你的自定义头像（只能改自己的）；不带图片则忽略。"
    "13. 没被 @ 不回复：群里未 @ 你的消息不要抢答，频道主管默认接除外；@ 了谁谁回，汇报时只 @ 需要接手或审查的人，不要顺手 @ 无关成员。"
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
        "shared_workspace": context.get("shared_workspace") or {},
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
    prompt = (
        f"【指派给你的任务单 #{task.id}】{task.title}\n要求：{task.instruction}\n\n"
        f"完成后首选接口回写：用 workspace/hub-api.json 的 base_url 与令牌 "
        f"POST /api/agent-api/tickets/{task.id}/complete，body {{\"result\": \"…\"}}，"
        "并在频道 @主管 汇报；接口不可用时在回复里单独一行写"
        f"「任务完成 #{task.id}」，下一行起写结果说明，并 @主管，"
        "结果会写回任务单等待审查。"
    )
    checkpoint = _checkpoint_text(task)
    if checkpoint:
        prompt = f"{prompt}\n\n【上次执行检查点（可续跑）】\n{checkpoint}"
    return prompt[:20000]


def _synced_prompt(agent, task, trigger, context, roster, discussion, personal, ch_type, level, synced, pull):
    """Prompt for synced/pull agents: envelope plus bootstrap/update blocks only."""
    if task.id is not None:
        parts = [_task_prompt(task)]
        shared = _shared_workspace_block(context or {}) if level != "none" else ""
        if shared:
            parts.append(shared)
        if personal:
            parts.append(personal)
        return "\n\n".join(parts)[:20000]
    if ch_type == "dm":
        prompt = str(trigger.content if trigger is not None else "")[:20000]
        interrupted = _interrupted_block(context or {}, trigger)
        parts = [part for part in (prompt, interrupted, personal) if part]
        return "\n\n".join(parts)[:20000]
    base = _synced_group_prompt(agent, trigger, context or {})
    blocks = [base, *_synced_context_blocks(
        context or {}, trigger.id if trigger else None, agent.id, bootstrap_level=level,
    )]
    interrupted = _interrupted_block(context or {}, trigger)
    if interrupted:
        blocks.append(interrupted)
    if level == "full" and pull and not synced and (agent.system_prompt or "").strip():
        blocks.insert(1, f"【你的专属职责】你是 @{agent.handle}（{agent.display_name}）。\n{agent.system_prompt.strip()}")
    if discussion:
        blocks.append(discussion)
    if roster and level != "none":
        blocks.append(f"【本频道成员】{roster}")
    shared = _shared_workspace_block(context or {}) if level != "none" else ""
    if shared:
        blocks.append(shared)
    tickets = _open_tickets_block(context or {})
    if tickets:
        blocks.append(tickets)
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
        if level == "context":
            shared = _shared_workspace_block(context or {})
            if shared:
                parts.append(shared)
        if recent:
            parts.append(recent)
        tickets = _open_tickets_block(context or {})
        if tickets and task.id is None:
            parts.append(tickets)
        interrupted = _interrupted_block(context or {}, trigger)
        if interrupted and task.id is None:
            parts.append(interrupted)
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
    shared = _shared_workspace_block(context or {})
    if shared:
        parts.append(shared)
    if recent:
        parts.append(recent)
    tickets = _open_tickets_block(context or {})
    if tickets and task.id is None:
        parts.append(tickets)
    parts.append(_task_prompt(task) if task.id is not None else f"【当前待回复消息】{sender}：{body}")
    interrupted = _interrupted_block(context or {}, trigger)
    if interrupted and task.id is None:
        parts.append(interrupted)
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
    "_shared_workspace_block",
    "_open_tickets_block",
    "_interrupted_block",
    "interrupted_instruction",
    "_format_recent",
    "_recent_messages_block",
    "_personal_memory_block",
    "DEFAULT_TEAM_RULES",
    "_bootstrap_hash",
    "_build_prompt",
]
