"""Hosted agent runner: consume queued runs and call the wb2api chat endpoint."""

import asyncio
import base64
import json
import logging
from types import SimpleNamespace

import httpx
from sqlalchemy import or_, select, update

from app.core.config import settings
from app.core.db import SessionLocal, release_connection
from app.core.exceptions import ConflictError, ForbiddenError
from app.core.security import decrypt_secret
from app.models import Agent, AgentRun, AgentRunStep, Channel, ChannelMember, Message, Task
from app.models.base import utcnow
from app.realtime.hub import manager
from app.schemas.bridge import AgentMessageIn, TaskCompleteIn
from app.services import (
    agent_memory_service, bridge_service, channel_service, context_service,
    discussion_service, error_text, llm_connectivity_service, media_service,
    rules_service, run_service, task_service, task_ticket_service,
)

logger = logging.getLogger("muse.hosted_runner")
HOSTED_IMAGE_MAX_BYTES = 4 * 1024 * 1024
HOSTED_IMAGE_MAX_COUNT = 4


def _hosted_agents(db) -> list[Agent]:
    """Return hosted agents eligible for queued work."""
    statement = select(Agent).where(Agent.transport == "hosted", Agent.status.in_(("idle", "thinking")))
    return list(db.scalars(statement).all())


def _next_queued_run(db, agent_id: int) -> AgentRun | None:
    """Find a queued run that is a pending task or a plain chat mention."""
    statement = (
        select(AgentRun)
        .outerjoin(Task, Task.id == AgentRun.task_id)
        .where(
            AgentRun.agent_id == agent_id,
            AgentRun.status == "queued",
            or_(AgentRun.task_id.is_(None), Task.status.in_(("pending", "rejected"))),
        )
        .order_by(AgentRun.priority.desc(), AgentRun.id.asc())
        .limit(1)
    )
    run = db.scalar(statement)
    if run is not None and not discussion_service.discussion_turn_ready(db, run):
        return None
    return run


def _ensure_member(db, channel_id: int, agent_id: int) -> None:
    """Add the hosted agent to the channel only when it is missing."""
    exists = db.scalar(
        select(ChannelMember.id).where(
            ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent_id
        )
    )
    if exists is None:
        db.add(ChannelMember(channel_id=channel_id, agent_id=agent_id, auto_reply=True))
        db.flush()


def _add_step(db, run_id: int, kind: str, detail: dict) -> None:
    """Append one ordered step to a run."""
    current = db.execute(
        select(AgentRunStep.step_no).where(AgentRunStep.run_id == run_id).order_by(AgentRunStep.step_no.desc())
    ).scalar()
    db.add(AgentRunStep(run_id=run_id, step_no=int(current or 0) + 1, kind=kind,
                        detail_json=json.dumps(detail, ensure_ascii=False, default=str)))


def _resolve_llm_config(agent: Agent) -> tuple[str, str]:
    """Resolve one agent's endpoint and key with legacy settings fallback."""
    base_url = (getattr(agent, "llm_base_url", None) or settings.wb2api_base_url or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("未配置 API Base URL")
    if not base_url.endswith("/chat/completions"):
        base_url = f"{base_url}/chat/completions"
    if getattr(agent, "llm_api_key_enc", None):
        api_key = decrypt_secret(agent.llm_api_key_enc) or ""
    else:
        api_key = settings.wb2api_api_key or ""
    return base_url, api_key


def _clip_text(value: object, limit: int) -> str:
    """Collapse whitespace and truncate one prompt line."""
    return " ".join(str(value or "").split())[:limit]


def _history_messages(agent: Agent, context: dict, trigger_id: int | None = None) -> list[dict]:
    """Convert the latest non-system tier3 messages into chat history."""
    messages: list[dict] = []
    for item in (context.get("tier3") or [])[-8:]:
        if trigger_id is not None and item.get("id") == trigger_id:
            continue
        if item.get("msg_type") in ("system", "secret_receipt") or item.get("sender_type") == "system":
            continue
        content = _clip_text(item.get("content"), 800)
        if not content:
            continue
        if item.get("sender_type") == "agent" and item.get("sender_id") == agent.id:
            messages.append({"role": "assistant", "content": content})
        else:
            name = item.get("sender_name") or item.get("sender_id") or "user"
            messages.append({"role": "user", "content": f"{name}: {content}"})
    return messages


def _system_prompt(agent: Agent, context: dict) -> str:
    """System prompt: persona + three rule layers + pinned rules/memory.

    Hosted runs are stateless, so all three layers ride every call in
    system -> global -> project order (no fingerprint to diff against).
    """
    parts = [agent.system_prompt or f"你是 Muse Hub 的智能体 @{agent.handle}，请简洁回答问题。"]
    layers = context.get("rules")
    if not isinstance(layers, dict) or not layers.get("global"):
        layers = rules_service.default_layers()
    parts.append(rules_service.compose_rules(layers))
    rules = [_clip_text(item.get("content"), 120) for item in (context.get("tier1") or [])[:5]]
    if rules:
        parts.append("【长期规则】\n" + "\n".join(f"- {rule}" for rule in rules if rule))
    memories = [_clip_text(item.get("content"), 120) for item in (context.get("personal_memory") or [])[:8]]
    if memories:
        parts.append("【个人记忆】\n" + "\n".join(f"- {memory}" for memory in memories if memory))
    return "\n\n".join(parts)


def _build_messages(agent: Agent, task: Task, context: dict, discussion: str = "") -> list[dict]:
    """Compose a compact chat prompt from the three-tier context."""
    if getattr(task, "id", None) is not None:
        current = (
            f"【任务单 #{task.id}】{task.title}\n要求：{task.instruction}\n\n"
            f"完成后有接口配置时首选 POST /api/agent-api/tickets/{task.id}/complete 回写结果并 @主管 汇报；"
            f"接口不可用时单独一行写「任务完成 #{task.id}」，下一行起写结果说明，并 @主管。"
        )
    else:
        current = str(getattr(task, "instruction", "") or "")
        original = str(context.get("interrupted_instruction") or "").strip()
        if original:
            current = (
                "【插话合并】主人刚刚打断了你上一条正在生成的回复，并补充了新指令。"
                "请把下面两条合并处理，只回复一条，不要分别回复，也不要提及打断或系统机制。\n"
                f"被打断的原指令：{original[:4000]}\n新指令：{current[:4000]}"
            )
    tickets = context.get("open_tickets") or []
    if tickets and getattr(task, "id", None) is None:
        lines = [
            f"- #{row.get('id')}《{row.get('title')}》{row.get('status')} "
            f"负责人 @{row.get('assignee_handle') or '?'}"
            + (f" 结果：{str(row['result'])[:200]}" if row.get("result") else "")
            for row in tickets[:20]
        ]
        current = current + "\n\n【本频道未结任务单】审查时引用单号：\n" + "\n".join(lines)
    if discussion:
        current = f"{current}\n\n{discussion}"
    trigger_id = context.get("trigger_message_id")
    return [
        {"role": "system", "content": _system_prompt(agent, context)},
        *_history_messages(agent, context, trigger_id),
        {"role": "user", "content": _user_message_content(current, context)},
    ]


def _image_data_url(attachment: dict) -> str | None:
    """Return a bounded data URL for a local image attachment, or None when unusable."""
    if not isinstance(attachment, dict) or attachment.get("kind") != "image":
        return None
    try:
        path, metadata = media_service.get_file_path(str(attachment.get("file_id") or ""))
        mime = str(metadata.get("mime") or "")
        if not mime.startswith("image/") or path.stat().st_size > HOSTED_IMAGE_MAX_BYTES:
            return None
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{encoded}"
    except Exception:  # noqa: BLE001
        return None


def _user_message_content(text: str, context: dict) -> str | list[dict]:
    """Build OpenAI multimodal user content when the trigger message has usable images."""
    images = []
    for attachment in (context.get("trigger_attachments") or [])[:HOSTED_IMAGE_MAX_COUNT]:
        url = _image_data_url(attachment)
        if url:
            images.append({"type": "image_url", "image_url": {"url": url}})
    if not images:
        return text[:20000]
    return [{"type": "text", "text": text[:20000]}, *images]


def _llm_error_for_status(status_code: int) -> str:
    """Translate an upstream status without exposing request secrets."""
    if status_code in (401, 402):
        return "API Key 无效或余额不足 (HTTP 401/402)"
    if status_code == 429:
        return "上游触发限流 (HTTP 429)"
    if status_code >= 500:
        return f"上游服务错误 (HTTP {status_code})"
    return f"上游请求失败 (HTTP {status_code})"


def _reply_text(payload: dict) -> str:
    """Extract assistant text from an OpenAI-compatible response."""
    choices = payload.get("choices") or []
    if not choices:
        raise ValueError("wb2api response has no choices")
    content = (choices[0].get("message") or {}).get("content", "")
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content).strip()


async def _call_wb2api(agent: Agent, task: Task, context: dict) -> str:
    """Call the agent's OpenAI-compatible chat-completions endpoint."""
    url, api_key = _resolve_llm_config(agent)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    discussion = str(context.get("discussion_turn") or "")
    body = {"model": agent.model_id or "default",
            "messages": _build_messages(agent, task, context, discussion)}
    proxy = llm_connectivity_service.resolve_llm_proxy(url, getattr(agent, "muse_proxy_url", None))
    client_kwargs: dict = {"timeout": settings.wb2api_timeout_seconds}
    if proxy:
        client_kwargs["proxy"] = proxy
    async with httpx.AsyncClient(**client_kwargs) as client:
        response = await client.post(url, json=body, headers=headers)
    if response.status_code >= 400:
        raise RuntimeError(_llm_error_for_status(response.status_code))
    return _reply_text(response.json())


def _prepare_run(db, run: AgentRun, agent: Agent) -> tuple[Task, str, dict] | None:
    """CAS-claim the run, claim its task (when present), snapshot context."""
    claim = run_service.transition(
        db, run, "running", expected="queued", actor="hosted_runner")
    if claim is None:
        db.rollback()
        return None
    trigger = db.get(Message, run.trigger_message_id)
    if run.task_id is None:
        task = SimpleNamespace(
            id=None,
            title="回复频道消息",
            instruction=trigger.content if trigger is not None else "",
        )
        lease_token = ""
    else:
        try:
            task, lease_token = task_service.claim_task(db, run.task_id, agent.id)
        except (ConflictError, ForbiddenError):
            db.rollback()
            task_service.cancel_run_after_claim_loss(db, run.id, agent.id)
            return None
    _ensure_member(db, run.channel_id, agent.id)
    member = db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == run.channel_id, ChannelMember.agent_id == agent.id
    ))
    if member is not None and trigger is not None:
        # Read is marked when the run starts, not after the reply lands.
        member.last_read_message_id = max(int(member.last_read_message_id or 0), trigger.id)
    agent.status = "working"
    agent.current_task_id = task.id
    agent.current_step = "构建上下文"
    agent.progress = 5
    thread_id = trigger.thread_id if trigger is not None else None
    context = context_service.get_context(db, run.channel_id, thread_id)
    context["trigger_message_id"] = run.trigger_message_id
    channel = db.get(Channel, run.channel_id)
    context["rules"] = rules_service.prompt_layers(db, channel)
    if channel is not None and channel.channel_type == "group":
        context["open_tickets"] = task_ticket_service.open_tickets_summary(
            db, channel, agent.id)
    if getattr(run, "interrupted_run_id", None):
        interrupted = db.get(AgentRun, run.interrupted_run_id)
        old_trigger = (
            db.get(Message, interrupted.trigger_message_id) if interrupted is not None else None
        )
        context["interrupted_instruction"] = (
            str(old_trigger.content or "").strip() if old_trigger is not None else ""
        )
    context["trigger_attachments"] = list((trigger.meta or {}).get("attachments") or []) if trigger else []
    if run.trigger_type == "discuss":
        context["discussion_turn"] = discussion_service.build_turn_block(db, run, trigger)
    _add_step(db, run.id, "context", {"channel_id": run.channel_id, "tier1": len(context["tier1"]),
                                      "tier2": len(context["tier2"]), "tier3": len(context["tier3"])})
    db.commit()
    agent_memory_service.add_seen_reaction(db, agent, trigger)
    return task, lease_token, context


async def _broadcast_status(db, agent: Agent, task: Task, run: AgentRun) -> None:
    """Broadcast task and agent status after a runner transition."""
    if task.id is not None:
        await manager.broadcast(run.channel_id, "task.updated", task_service.task_to_dict(task))
    await manager.broadcast(run.channel_id, "agent.status", {
        "agent_id": agent.id, "handle": agent.handle, "status": agent.status,
        "current_task_id": agent.current_task_id, "current_step": agent.current_step,
        "progress": agent.progress,
    })
    await manager.broadcast(run.channel_id, "agent.run", task_service.run_to_dict(run))


async def _finish_success(db, run: AgentRun, agent: Agent, task: Task, lease_token: str, reply: str) -> None:
    """Post the agent reply and close the task, when the run has one."""
    db.refresh(run)
    if run.status in ("cancelled", "interrupted"):
        return  # superseded by an admin interjection; late reply stays hidden
    if task.id is not None:
        task.progress = 80
        task.current_step = "正在发布回复"
    agent.progress = 80
    agent.current_step = "正在发布回复"
    _add_step(db, run.id, "progress", {"progress": 80, "current_step": "正在发布回复"})
    db.commit()
    emojis = agent_memory_service.emoji_only_reactions(reply)
    if emojis and run.trigger_message_id is not None:
        # Emoji-only reply becomes a reaction on the trigger, no text bubble.
        reacted = agent_memory_service.add_reactions(
            db, agent, run.channel_id, run.trigger_message_id, emojis
        )
        message = reacted["message"]
        await manager.broadcast(
            run.channel_id, "message.updated", context_service.message_to_dict(message)
        )
    else:
        trigger = db.get(Message, run.trigger_message_id)
        thread_id = (
            trigger.thread_id
            if trigger is not None and trigger.channel_id == run.channel_id
            else None
        )
        message, result = bridge_service.post_message(
            db, agent, run.channel_id,
            AgentMessageIn(content=reply, task_id=task.id, thread_id=thread_id),
            run_id=run.id,
        )
        await bridge_service.broadcast_message_result(db, message, result)
        if run.trigger_type == "discuss":
            discussion_service.finalize_discussion(db, run, agent, message)
    completed = None
    if task.id is not None:
        payload = TaskCompleteIn(lease_token=lease_token, status="done", result_summary=reply[:2000])
        completed = bridge_service.complete_task(db, task.id, agent, payload)
    elif run_service.owns_agent(db, agent.id, run.id):
        agent.status = "idle"
        agent.current_task_id = None
        agent.current_step = "回复完成"
        agent.progress = 100
    # Emoji-only replies never pass post_message; close the run here so
    # it cannot stay running forever (text replies already claimed done).
    run_service.transition(
        db, run, "done", expected="running", actor="hosted_runner")
    _add_step(db, run.id, "message", {"message_id": message.id})
    db.commit()
    await _broadcast_status(db, agent, task, run)
    return completed


async def process_run(run_id: int, agent_id: int) -> None:
    """Process one queued hosted run end to end."""
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        agent = db.get(Agent, agent_id)
        if run is None or agent is None or run.status != "queued":
            return
        try:
            prepared = _prepare_run(db, run, agent)
            if prepared is None:
                return
            task, lease_token, context = prepared
            trigger = db.get(Message, run.trigger_message_id)
            if trigger is not None:
                await manager.broadcast(
                    run.channel_id, "message.updated",
                    context_service.message_to_dict(trigger))
            discussion = discussion_service.build_turn_block(db, run, trigger)
            if discussion:
                context = {**context, "discussion_turn": discussion}
            db.expire(run, ["status"])  # 发送前复查: stopped runs never call out
            if run.status != "running":
                return
            release_connection(db)  # never hold a pooled connection while waiting on the LLM
            reply = await _call_wb2api(agent, task, context)
            await _finish_success(db, run, agent, task, lease_token, reply)
        except Exception as error:
            db.rollback()
            logger.exception("hosted run %s failed: %s", run_id, error)
            await _fail_run(db, run_id, agent_id, str(error))


async def _post_failure_notice(db, run: AgentRun, agent: Agent, detail: str) -> None:
    """Post a friendly retryable system notice so chat failures never go silent."""
    safe = error_text.safe_user_error(detail) or "模型调用失败，请稍后重试"
    meta = {"retry_message_id": run.trigger_message_id, "failed_agent_id": agent.id}
    notice = Message(
        channel_id=run.channel_id,
        sender_type="system",
        sender_id=None,
        sender_name="system",
        msg_type="system",
        content=f"⚠️ @{agent.handle} 回复失败：{safe}",
        mentions_json="[]",
        meta_json=json.dumps(meta, ensure_ascii=False),
        hop_count=run.hop_count,
    )
    db.add(notice)
    db.commit()
    db.refresh(notice)
    await manager.broadcast(run.channel_id, "message.created", {
        "id": notice.id, "channel_id": notice.channel_id, "sender_type": "system",
        "sender_id": None, "sender_name": "system", "msg_type": "system",
        "content": notice.content, "mentions": [], "meta": meta,
        "hop_count": notice.hop_count, "created_at": notice.created_at.isoformat(),
    })


async def _fail_run(db, run_id: int, agent_id: int, detail: str) -> None:
    """Mark a failed hosted run and its task failed, broadcasting recovery and retry notice."""
    run = db.get(AgentRun, run_id)
    agent = db.get(Agent, agent_id)
    if run is None or agent is None:
        return
    owns = run_service.owns_agent(db, agent.id, run.id)
    claimed = run_service.transition(
        db, run, "failed", expected=("queued", "running"),
        actor="hosted_runner", error_detail=detail[:2000])
    if claimed is None:
        db.rollback()
        return
    if run.task_id:
        try:
            task = task_service.get_task(db, run.task_id)
            if task.status == "running":
                task_service.cas_task_transition(
                    db, task.id, "running", "failed",
                    error_detail=detail[:2000], lease_token=None, lease_expires_at=None,
                )
        except Exception:
            pass
    if owns:
        agent.status = "idle"
        agent.current_task_id = None
        agent.current_step = "执行失败"
    db.commit()
    if run.task_id:
        task = db.get(Task, run.task_id)
        if task is not None:
            await manager.broadcast(task.channel_id, "task.updated", task_service.task_to_dict(task))
    await manager.broadcast(run.channel_id, "agent.status", {
        "agent_id": agent.id, "handle": agent.handle, "status": "idle",
        "current_task_id": None, "current_step": "执行失败", "progress": 0,
    })
    await manager.broadcast(run.channel_id, "agent.run", task_service.run_to_dict(run))
    await _post_failure_notice(db, run, agent, detail)


async def _drain_agent(agent_id: int, limit: int) -> int:
    """Drain up to limit queued runs sequentially for one hosted agent."""
    count = 0
    for _ in range(limit):
        with SessionLocal() as db:
            run = _next_queued_run(db, agent_id)
        if run is None:
            break
        await process_run(run.id, agent_id)
        count += 1
    return count


async def run_once(limit_per_agent: int = 3) -> int:
    """Process queued runs concurrently across distinct hosted agents."""
    with SessionLocal() as db:
        agent_ids = [agent.id for agent in _hosted_agents(db)]
    if not agent_ids:
        return 0
    counts = await asyncio.gather(*(_drain_agent(aid, limit_per_agent) for aid in agent_ids))
    return sum(counts)


async def hosted_runner_loop(interval_seconds: float = 2.0) -> None:
    """Background loop that continuously drains hosted work."""
    while True:
        try:
            await run_once()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.exception("hosted runner loop error: %s", error)
        await asyncio.sleep(interval_seconds)
