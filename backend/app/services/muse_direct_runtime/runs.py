"""Execution lifecycle for one direct Muse agent run."""

import asyncio
import inspect
import json
from contextlib import suppress
from types import SimpleNamespace

from sqlalchemy import select, update

from app.core.db import SessionLocal, release_connection
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.models import Agent, AgentRun, Channel, ChannelMember, Message, Task
from app.models.base import utcnow
from app.realtime.hub import manager
from app.schemas.bridge import AgentMessageIn, TaskCompleteIn
from app.services import agent_memory_service, bridge_service, context_service, discussion_service, error_text, muse_direct_client, notification_service, rules_service, run_service, session_binding_service, shared_workspace_service, task_service, task_ticket_service
from app.services.muse_direct_runtime.attachments import _save_vm_attachments, _stage_trigger_attachments, sniff_reply_vm_files
from app.services.muse_direct_runtime.helpers import _add_step, _ensure_channel_session, _ensure_member, _progress_callback, _reply_rich, _send_direct
from app.services.muse_direct_runtime.prompting import _bootstrap_hash, _build_prompt, _channel_roster, interrupted_instruction
from app.services.muse_direct_runtime.state import _session_seen_seq, logger


def _prepare_run(db, run: AgentRun, agent: Agent) -> tuple[object, str, Message | None, dict, str] | None:
    """CAS-claim a queued run and mark it running; return None if already claimed."""
    claim = run_service.transition(
        db, run, "running", expected="queued", actor="direct_runner")
    if claim is None:
        db.rollback()
        return None
    trigger = db.get(Message, run.trigger_message_id)
    if run.task_id is None:
        task = SimpleNamespace(id=None, title="回复频道消息", instruction=trigger.content if trigger else "")
        lease_token = ""
    else:
        try:
            task, lease_token = task_service.claim_task(db, run.task_id, agent.id)
        except (ConflictError, ForbiddenError):
            db.rollback()
            task_service.cancel_run_after_claim_loss(db, run.id, agent.id)
            return None
    _ensure_member(db, run.channel_id, agent.id)
    member = _member_for(db, run.channel_id, agent.id)
    read_cursor = int(member.last_read_message_id or 0) if member is not None else 0
    if member is not None and trigger is not None:
        # Read is marked when the run starts, not after the reply lands.
        member.last_read_message_id = max(read_cursor, trigger.id)
    agent.status = "working"
    agent.current_task_id = task.id
    agent.current_step = "正在思考回复"
    agent.progress = 15
    context = context_service.get_context(db, run.channel_id, trigger.thread_id if trigger else None)
    context["read_cursor"] = read_cursor
    context["interrupted_instruction"] = interrupted_instruction(db, run)
    channel = db.get(Channel, run.channel_id)
    context["rules"] = rules_service.prompt_layers(db, channel)
    if channel is not None and channel.channel_type == "group":
        context["shared_workspace"] = shared_workspace_service.prompt_context(db, channel, agent.id)
        context["open_tickets"] = task_ticket_service.open_tickets_summary(db, channel, agent.id)
    roster = _channel_roster(db, run.channel_id)
    _add_step(db, run.id, "context", {
        "channel_id": run.channel_id, "transport": "muse_direct",
        "tier1": len(context["tier1"]), "tier2": len(context["tier2"]), "tier3": len(context["tier3"]),
    })
    db.commit()
    agent_memory_service.add_seen_reaction(db, agent, trigger)
    return task, lease_token, trigger, context, roster

def _prompt_session_key(agent: Agent, session_id: str | None) -> str:
    """Identify the Muse conversation that will receive this prompt."""
    mode = getattr(agent, "session_mode", "side_chat") or "side_chat"
    if mode == "main":
        return "main"
    return str(session_id or "").strip()


def _member_for(db, channel_id: int, agent_id: int) -> ChannelMember | None:
    return db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent_id
    ))


def _bootstrap_level(db, run, agent, session_key, context_hash, scope=("channel", 0)):
    """Return (level, changed_rule_layers) for this session's next prompt.

    Levels: full (new session / identity change), context (dynamic context
    moved), rules (only rule layers moved), none.  Changed layers are the
    per-layer fingerprint diff, so only the edited layer is re-sent.
    Synced agents carry baseline+global in their VM persona files, so a
    first-seen session trusts those two; the channel's project layer is
    not in the persona files, so it is always sent at least once.  A
    legacy pre-layering hash re-sends all three layers once.
    """
    synced = getattr(agent, "persona_synced_at", None) is not None
    binding = session_binding_service.get_binding(
        db, agent.id, scope[0], scope[1] or run.channel_id) if session_key else None
    previous = str(binding.prompt_context_hash or "") if binding is not None else ""
    changed = rules_service.changed_rule_layers(previous, context_hash)
    if not session_key or binding is None or binding.prompt_session_id != session_key:
        if synced and not previous:
            changed = ("project",)
        elif synced:
            # New session for a synced agent: baseline+global are trusted
            # from the persona files, but this session has never seen the
            # channel project layer, so it goes out even if unchanged.
            changed = tuple(
                name for name in rules_service.RULE_LAYERS
                if name in changed or name == "project")
        else:
            changed = rules_service.RULE_LAYERS
        return "full", changed
    if previous == context_hash:
        return "none", ()
    prev_parts = rules_service.parse_bootstrap_hash(previous)
    curr_parts = rules_service.parse_bootstrap_hash(context_hash)
    if prev_parts is None or curr_parts is None or prev_parts["static"] != curr_parts["static"]:
        return "full", (changed if synced else rules_service.RULE_LAYERS)
    if changed and prev_parts["dynamic"] != curr_parts["dynamic"]:
        return "context", changed
    if changed:
        return "rules", changed
    return "context", ()


def _mark_bootstrap_sent(db, run, agent, session_key, context_hash, scope=("channel", 0)) -> None:
    """Remember bootstrap delivery only after Muse accepted the message."""
    if not session_key:
        return
    binding = session_binding_service.get_or_create_binding(
        db, agent.id, run.channel_id, scope[0], scope[1] or run.channel_id
    )
    binding.prompt_session_id = session_key
    binding.prompt_context_hash = context_hash
    if scope[0] == "channel":
        member = _member_for(db, run.channel_id, agent.id)
        if member is not None:
            member.prompt_session_id = session_key
            member.prompt_context_hash = context_hash
    db.commit()


async def _broadcast_status(db, agent: Agent, task, run: AgentRun) -> None:
    """Broadcast task, agent and run changes after a direct transition."""
    if task.id is not None:
        current = db.get(Task, task.id)
        if current is not None:
            await manager.broadcast(run.channel_id, "task.updated", task_service.task_to_dict(current))
    await manager.broadcast(run.channel_id, "agent.status", {
        "agent_id": agent.id, "handle": agent.handle, "status": agent.status,
        "current_task_id": agent.current_task_id, "current_step": agent.current_step,
        "progress": agent.progress,
    })
    await manager.broadcast(run.channel_id, "agent.run", task_service.run_to_dict(run))

def _sync_shared_workspace(agent_id: int, channel_id: int, *, pull: bool = False) -> None:
    """Sync the channel workspace in before a run / pull supervisor edits after.

    Runs in a worker thread with its own session; the service records the
    outcome for the UI and never raises, so chat is never blocked.
    """
    try:
        with SessionLocal() as db:
            agent = db.get(Agent, agent_id)
            channel = db.get(Channel, channel_id)
            if agent is None or channel is None or channel.channel_type != "group":
                return
            if pull:
                shared_workspace_service.pull_from_vm(db, agent, channel)
            else:
                shared_workspace_service.sync_to_vm(db, agent, channel)
    except Exception:  # noqa: BLE001 - workspace sync must never block a reply
        logger.warning("shared workspace sync failed for agent %s", agent_id, exc_info=True)


async def _rich_reply_meta(agent: Agent, rich: dict) -> dict:
    """Persist Meta files locally and include media the model only named in text."""
    files = list(rich.get("files") or [])
    missing = await asyncio.to_thread(
        sniff_reply_vm_files, agent, str(rich.get("text") or ""), files
    )
    attachments = await asyncio.to_thread(_save_vm_attachments, agent, [*files, *missing])
    meta: dict = {"choices": rich.get("choices") or []}
    native_message_id = str(rich.get("native_message_id") or "").strip()
    if native_message_id:
        meta["native_message_id"] = native_message_id
    if rich.get("session_id"):
        meta["muse_session_id"] = str(rich["session_id"])
    if attachments:
        meta["attachments"] = attachments
    if rich.get("card"):
        meta["card"] = rich["card"]
    return meta

def _renew_task_lease_once(task_id: int, lease_token: str) -> None:
    """Renew a claimed task lease from a fresh session while Muse is still working."""
    with SessionLocal() as db:
        task_service.renew_lease(db, task_id, lease_token)


async def _lease_heartbeat(task_id: int, lease_token: str) -> None:
    """Keep a long-running direct task alive until the Meta call returns."""
    while True:
        await asyncio.sleep(30)
        try:
            await asyncio.to_thread(_renew_task_lease_once, task_id, lease_token)
        except (ConflictError, ForbiddenError, NotFoundError):
            return
        except Exception:  # noqa: BLE001 - one DB hiccup must not kill the run
            logger.warning("task lease heartbeat failed for task %s", task_id, exc_info=True)


def _mark_reply_seq(db, agent: Agent, channel_id: int, seq: int) -> None:
    """Advance both agent and channel side-chat cursors so follow-up sync never duplicates."""
    if seq <= 0:
        return
    if seq > agent.last_seen_seq:
        agent.last_seen_seq = seq
    member = db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent.id
    ))
    sid = (member.meta_session_id or "").strip() if member is not None else ""
    if sid:
        key = (agent.id, sid)
        _session_seen_seq[key] = max(_session_seen_seq.get(key, 0), seq)


def _advance_read_cursor(db, agent_id: int, channel_id: int, message_id: int) -> None:
    """Advance this member's channel read cursor so unread pulls never replay already-handled chats."""
    member = db.scalar(select(ChannelMember).where(
        ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent_id
    ))
    if member is not None and message_id > int(member.last_read_message_id or 0):
        member.last_read_message_id = message_id

async def _finish_success(db, run: AgentRun, agent: Agent, task, lease_token: str, reply) -> None:
    """Publish the real Meta reply with rich metadata and close the task/run."""
    db.refresh(run)
    if run.status in ("cancelled", "interrupted"):
        # Superseded by an admin interjection: the late reply must not surface.
        _mark_reply_seq(db, agent, run.channel_id, int(_reply_rich(reply).get("seq") or 0))
        db.commit()
        return
    release_connection(db)  # attachment downloads below must not hold a pooled connection
    rich = _reply_rich(reply)
    text = str(rich.get("text") or "").strip() or "（已收到 Muse 回复）"
    emojis = (
        agent_memory_service.emoji_only_reactions(text)
        if not rich.get("files") and not rich.get("choices") and not rich.get("card")
        else []
    )
    meta = {"choices": []} if emojis else await _rich_reply_meta(agent, rich)
    _mark_reply_seq(db, agent, run.channel_id, int(rich.get("seq") or 0))
    if task.id is not None:
        db.execute(update(Task).where(Task.id == task.id).values(
            progress=80, current_step="正在发布回复", updated_at=utcnow()
        ))
    agent.progress = 80
    agent.current_step = "正在发布回复"
    _add_step(db, run.id, "progress", {"progress": 80, "current_step": "正在发布回复"})
    db.commit()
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
            AgentMessageIn(content=text, task_id=task.id, thread_id=thread_id),
            meta=meta, run_id=run.id,
        )
        await bridge_service.broadcast_message_result(db, message, result)
    _advance_read_cursor(db, agent.id, run.channel_id, message.id)
    if task.id is not None:
        bridge_service.complete_task(
            db, task.id, agent,
            TaskCompleteIn(lease_token=lease_token, status="done", result_summary=text[:2000]),
        )
    elif run_service.owns_agent(db, agent.id, run.id):
        agent.status = "idle"
        agent.current_task_id = None
        agent.current_step = "回复完成"
        agent.progress = 100
    # post_message already claimed done for text replies; emoji-only
    # replies close here.  Either way the CAS is the single writer.
    run_service.transition(
        db, run, "done", expected="running", actor="direct_runner")
    _add_step(db, run.id, "message", {
        "message_id": message.id, "transport": "muse_direct",
        "choices": len(meta.get("choices") or []), "attachments": len(meta.get("attachments") or []),
    })
    db.commit()
    db.refresh(run)
    await _broadcast_status(db, agent, task, run)
    await manager.broadcast(run.channel_id, "muse.tasks.updated", {"agent_id": agent.id, "handle": agent.handle})

def _failure_notice(db, run: AgentRun, agent: Agent, detail: str = "") -> Message | None:
    """Write the retryable system notice required after a final failure."""
    trigger = db.get(Message, run.trigger_message_id)
    if trigger is None:
        return None
    reason = ""
    clean = error_text.safe_user_error(detail)
    if clean and clean != "muse_auth_expired":
        reason = f"：{clean}"
    elif clean == "muse_auth_expired":
        reason = "：Muse Cookie 已失效，请重新云端登录"
    notice = Message(
        channel_id=run.channel_id, sender_type="system", sender_name="system", msg_type="system",
        content=f"⚠️ @{agent.handle} 本次回复失败{reason}（可点击重试）。", mentions_json="[]", hop_count=0,
        meta_json=json.dumps({
            "retry_message_id": trigger.id, "failed_agent_id": agent.id,
        }, ensure_ascii=False),
    )
    db.add(notice)
    db.flush()
    return notice

async def _fail_run(db, run_id: int, agent_id: int, detail: str, auth_failed: bool = False, *, current_step: str | None = None) -> None:
    """CAS-mark an active run failed without overwriting manually cancelled runs."""
    run = db.get(AgentRun, run_id)
    agent = db.get(Agent, agent_id)
    if run is None or agent is None:
        return
    safe_detail = error_text.safe_user_error(detail, limit=240)
    owns = run_service.owns_agent(db, agent.id, run.id)
    res = run_service.transition(
        db, run, "failed", expected=("queued", "running"),
        actor="direct_runner", error_detail=safe_detail)
    if res is None:
        db.rollback()
        return
    was_auth_expired = agent.status == "auth_expired"
    if run.task_id is not None:
        task = db.get(Task, run.task_id)
        if task is not None and task.status == "running":
            task_service.cas_task_transition(
                db, task.id, "running", "failed", error_detail=safe_detail,
                lease_token=None, lease_expires_at=None,
            )
    notice = _failure_notice(db, run, agent, safe_detail)
    if owns or auth_failed:
        agent.status = "auth_expired" if auth_failed else "idle"
        agent.current_task_id = None
        agent.current_step = "Muse Cookie 已失效" if auth_failed else (current_step or "执行失败")[:200]
    db.commit()
    db.refresh(run)
    await manager.broadcast(run.channel_id, "agent.run", task_service.run_to_dict(run))
    if notice is not None:
        await manager.broadcast(run.channel_id, "message.created", context_service.message_to_dict(notice))
    if auth_failed and not was_auth_expired:
        notification_service.notify_webhook("auth_expired", f"@{agent.handle} 登录已失效", safe_detail)
    await bridge_service.broadcast_agent_status(db, agent)

async def _background_timeout(db, run_id: int, agent_id: int) -> None:
    """Wait budget exhausted but the session may still be working.

    Keep the run alive (proactive sync delivers the final reply), tell the
    channel it is still running instead of falsely reporting failure, and
    never resend the prompt.
    """
    run = db.get(AgentRun, run_id)
    agent = db.get(Agent, agent_id)
    if run is None or agent is None or run.status != "running":
        return
    run.error_detail = "background_timeout"
    agent.status = "working"
    agent.current_step = "仍在后台执行，完成后自动同步"
    notice = Message(
        channel_id=run.channel_id, sender_type="system", sender_name="system",
        msg_type="system", mentions_json="[]", hop_count=0,
        content=f"⏳ @{agent.handle} 仍在后台执行（已超过等待窗口），不是失败；完成后会自动同步到这里，无需重试。",
        meta_json=json.dumps({"background_run_id": run.id, "agent_id": agent.id}, ensure_ascii=False),
    )
    db.add(notice)
    db.commit()
    await manager.broadcast(run.channel_id, "message.created", context_service.message_to_dict(notice))
    await bridge_service.broadcast_agent_status(db, agent)


async def _prepare_prompt(db, run, agent, task, trigger, context, roster):
    """Ensure the Muse session, then build bootstrap-or-delta prompt for it."""
    discussion = discussion_service.build_turn_block(db, run, trigger)
    release_connection(db)  # session creation is network work; do not hold a connection
    scope = session_binding_service.scope_for_run(run, task, trigger)
    session_id = await asyncio.to_thread(
        _ensure_channel_session, run.id, agent.id, scope[0], scope[1]
    )
    session_key = _prompt_session_key(agent, session_id)
    context_hash = _bootstrap_hash(agent, context, roster)
    level, changed_layers = _bootstrap_level(
        db, run, agent, session_key, context_hash, scope)
    prompt = _build_prompt(
        agent, task, trigger, context, roster, discussion=discussion,
        bootstrap_level=level, rules_layers=changed_layers,
    )
    release_connection(db)  # prompt is built; release before attachment network work
    attachments = await asyncio.to_thread(_stage_trigger_attachments, agent, trigger)
    if attachments:
        prompt = f"{prompt}\n\n【主人附件】\n{attachments}"
    return prompt, session_id, session_key, context_hash, scope


async def _land_cancelled(db, run: AgentRun, agent: Agent) -> None:
    """取消异常落终态: CAS a signalled run cancelled if stop left it active."""
    owns = run_service.owns_agent(db, agent.id, run.id)
    moved = run_service.transition(
        db, run.id, "cancelled", expected=("running", "waiting_approval"),
        reason="user_stopped", actor="direct_runner")
    if moved is None:
        return
    if owns:
        agent.status = "idle"
        agent.current_task_id = None
        agent.current_step = "已手动停止"
        agent.progress = 0
    db.commit()
    await manager.broadcast(run.channel_id, "agent.run",
                            task_service.run_to_dict(moved))
    await bridge_service.broadcast_agent_status(db, agent)


async def process_run(run_id: int, agent_id: int) -> None:
    """Process one direct run end to end without blocking the event loop."""
    with SessionLocal() as db:
        run = db.get(AgentRun, run_id)
        agent = db.get(Agent, agent_id)
        if run is None or agent is None or run.status != "queued":
            return
        cancel_event = None
        try:
            prepared = _prepare_run(db, run, agent)
            if prepared is None:
                return
            # Register the per-run token at claim time so a stop during
            # prompt preparation is seen before anything is sent.
            cancel_event = muse_direct_client.register_cancel_event(run.id, agent.id)
            task, lease_token, trigger, context, roster = prepared
            if trigger is not None:
                db.refresh(trigger)
                await manager.broadcast(
                    run.channel_id, "message.updated",
                    context_service.message_to_dict(trigger))
            await _broadcast_status(db, agent, task, run)
            release_connection(db)
            await asyncio.to_thread(_sync_shared_workspace, agent.id, run.channel_id)
            prompt, session_id, session_key, context_hash, scope = await _prepare_prompt(
                db, run, agent, task, trigger, context, roster
            )
            snapshot = SimpleNamespace(
                id=agent.id, handle=agent.handle, muse_cookie_enc=agent.muse_cookie_enc,
                muse_proxy_url=agent.muse_proxy_url, muse_session_id=agent.muse_session_id,
            )
            on_progress = _progress_callback(asyncio.get_running_loop(), run.channel_id, agent, run.id)
            lease_heartbeat = (
                asyncio.create_task(_lease_heartbeat(task.id, lease_token))
                if task.id is not None and lease_token else None
            )
            # Sending前复查: a stop that landed during preparation must
            # not let this prompt out (DB state + token, either wins).
            db.expire(run, ["status"])
            if run.status != "running" or cancel_event.is_set():
                raise muse_direct_client.MuseCancelledError("已手动停止生成")
            release_connection(db)  # recheck checked a connection back out
            send_kwargs = {"on_progress": on_progress}
            if "cancel_event" in inspect.signature(_send_direct).parameters:
                send_kwargs["cancel_event"] = cancel_event
            try:
                reply = await _send_direct(snapshot, prompt, session_id, **send_kwargs)
            finally:
                if lease_heartbeat is not None:
                    lease_heartbeat.cancel()
                    with suppress(asyncio.CancelledError):
                        await lease_heartbeat
            _mark_bootstrap_sent(db, run, agent, session_key, context_hash, scope)
            await _finish_success(db, run, agent, task, lease_token, reply)
            release_connection(db)
            await asyncio.to_thread(_sync_shared_workspace, agent.id, run.channel_id, pull=True)
        except muse_direct_client.MuseTimeoutError:
            db.rollback()
            await _background_timeout(db, run_id, agent_id)
        except muse_direct_client.MuseCancelledError:
            db.rollback()
            logger.info("muse_direct run %s cancelled cleanly for @%s", run_id, agent.handle)
            await _land_cancelled(db, run, agent)
        except muse_direct_client.MuseAuthError as error:
            db.rollback()
            logger.warning("muse_direct auth expired for @%s: %s", agent.handle, type(error).__name__)
            await _fail_run(db, run_id, agent_id, "muse_auth_expired", auth_failed=True)
        except muse_direct_client.MuseDirectError as error:
            db.rollback()
            logger.warning("muse_direct transient error for @%s (%s)", agent.handle, type(error).__name__)
            safe_text = error_text.safe_user_error(str(error), limit=240)
            await _fail_run(db, run_id, agent_id, safe_text, auth_failed=False,
                            current_step=f"{safe_text[:120]}（登录态保留）")
        except Exception as error:  # noqa: BLE001
            db.rollback()
            logger.exception("muse_direct run %s failed: %s", run_id, error)
            await _fail_run(db, run_id, agent_id, error_text._safe_error_summary(error))
        finally:
            if cancel_event is not None:
                muse_direct_client.clear_cancel_event(run_id, cancel_event)


__all__ = [
    "_prepare_run",
    "_broadcast_status",
    "_rich_reply_meta",
    "_mark_reply_seq",
    "_finish_success",
    "_failure_notice",
    "_fail_run",
    "process_run",
]
