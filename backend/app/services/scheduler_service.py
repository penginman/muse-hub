"""Second-level scheduler for reminders and agent prompts."""

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.models import Agent, AgentRun, ChannelMember, Message, ScheduledJob
from app.models.base import utcnow
from app.realtime.hub import manager
from app.services import channel_service, context_service, notification_service, router_service, task_service
from app.services.error_text import _safe_error_summary

logger = logging.getLogger("muse.scheduler")
DAILY_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
SCHEDULE_FIELDS = {"schedule_type", "run_at", "interval_seconds", "daily_time", "timezone", "delay_seconds"}


def _as_utc(value: datetime | None) -> datetime | None:
    """Normalize a possibly naive datetime to aware UTC."""
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _tzinfo(name: str):
    """Resolve an IANA timezone with real DST rules via zoneinfo.

    Unknown names fall back to Asia/Shanghai so one legacy row cannot
    crash the scheduler loop; create/update validation rejects them.
    """
    try:
        return ZoneInfo((name or "Asia/Shanghai").strip())
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Asia/Shanghai")


def _validate_timezone(name: str) -> None:
    """Reject timezone names zoneinfo cannot resolve."""
    try:
        ZoneInfo((name or "").strip())
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise AppError(f"未知时区：{name}") from exc


def _parse_daily(value: str | None) -> tuple[int, int]:
    """Parse HH:MM and reject anything outside 00:00-23:59."""
    if not value or not DAILY_RE.fullmatch(value):
        raise AppError("daily_time 必须为 HH:MM 格式")
    hour, minute = value.split(":")
    return int(hour), int(minute)


def _next_daily(job: ScheduledJob, now: datetime) -> datetime:
    """Compute the next local daily wall-clock time in UTC."""
    hour, minute = _parse_daily(job.daily_time)
    local_now = now.astimezone(_tzinfo(job.timezone))
    candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local_now:
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc)


def _initial_next_run(job: ScheduledJob, now: datetime) -> datetime | None:
    """Derive the first due time from the schedule definition."""
    if job.schedule_type == "once":
        return _as_utc(job.run_at)
    if job.schedule_type == "interval":
        return now + timedelta(seconds=job.interval_seconds or 10)
    return _next_daily(job, now)


def _validate_schedule(job: ScheduledJob) -> None:
    """Reject incomplete or unsafe schedule definitions."""
    if job.schedule_type == "once" and job.run_at is None:
        raise AppError("一次性任务必须提供 run_at 或 delay_seconds")
    if job.schedule_type == "interval" and (job.interval_seconds is None or job.interval_seconds < 10):
        raise AppError("interval_seconds 不能小于 10")
    if job.schedule_type == "daily":
        _parse_daily(job.daily_time)
    _validate_timezone(job.timezone)


def job_to_dict(job: ScheduledJob) -> dict:
    """Serialize a scheduled job for API responses."""
    return {
        "id": job.id, "channel_id": job.channel_id, "target_agent_id": job.target_agent_id,
        "destination_type": job.destination_type or "main",
        "destination_channel_id": job.destination_channel_id,
        "title": job.title, "prompt": job.prompt, "schedule_type": job.schedule_type,
        "run_at": job.run_at, "interval_seconds": job.interval_seconds,
        "daily_time": job.daily_time, "timezone": job.timezone, "enabled": job.enabled,
        "next_run_at": job.next_run_at, "last_run_at": job.last_run_at,
        "last_status": job.last_status, "last_error": job.last_error, "created_at": job.created_at,
    }


def _load_job(db: Session, job_id: int) -> ScheduledJob:
    """Load a scheduled job or raise a 404."""
    job = db.get(ScheduledJob, job_id)
    if job is None:
        raise NotFoundError("定时任务不存在")
    return job


def _validate_destination(db: Session, job: ScheduledJob) -> None:
    """Reject incomplete or unreachable destinations before saving."""
    destination = job.destination_type or "main"
    if destination == "dm":
        if job.target_agent_id is None:
            raise AppError("私聊目的地需要先选择目标智能体")
        return
    if destination != "group":
        return
    if job.destination_channel_id is None:
        raise AppError("所选群聊目的地需要指定频道")
    channel = channel_service.get_channel(db, job.destination_channel_id)
    if channel.channel_type != "group":
        raise AppError("所选目的地必须是群聊")
    if job.target_agent_id is not None and db.scalar(select(ChannelMember.id).where(
        ChannelMember.channel_id == channel.id, ChannelMember.agent_id == job.target_agent_id
    )) is None:
        raise AppError("目标智能体不在所选群聊")


def _destination_channel(db: Session, job: ScheduledJob):
    """Resolve the channel that should receive this job's message."""
    destination = job.destination_type or "main"
    if destination == "dm":
        return channel_service.get_or_create_dm(db, job.target_agent_id)
    if destination == "group":
        return channel_service.get_channel(db, job.destination_channel_id)
    return channel_service.get_channel(db, job.channel_id)


def create_job(db: Session, payload) -> dict:
    """Create a scheduled job and compute its first due time."""
    channel_service.get_channel(db, payload.channel_id)
    if payload.target_agent_id is not None and db.get(Agent, payload.target_agent_id) is None:
        raise NotFoundError("目标智能体不存在")
    now = utcnow()
    run_at = _as_utc(payload.run_at)
    if payload.delay_seconds is not None:
        run_at = now + timedelta(seconds=payload.delay_seconds)
    job = ScheduledJob(
        channel_id=payload.channel_id, target_agent_id=payload.target_agent_id,
        destination_type=payload.destination_type, destination_channel_id=payload.destination_channel_id,
        title=payload.title, prompt=payload.prompt, schedule_type=payload.schedule_type,
        run_at=run_at, interval_seconds=payload.interval_seconds,
        daily_time=payload.daily_time, timezone=payload.timezone,
        enabled=payload.enabled,
    )
    _validate_schedule(job)
    _validate_destination(db, job)
    job.next_run_at = _initial_next_run(job, now) if job.enabled else None
    db.add(job)
    db.commit()
    db.refresh(job)
    return job_to_dict(job)


def update_job(db: Session, job_id: int, payload) -> dict:
    """Patch a scheduled job and recompute due time when its schedule changes."""
    job = _load_job(db, job_id)
    patch = payload.model_dump(exclude_unset=True)
    if "destination_type" in patch and patch["destination_type"] is None:
        patch["destination_type"] = "main"
    if "delay_seconds" in patch:
        patch["run_at"] = utcnow() + timedelta(seconds=patch.pop("delay_seconds") or 0)
    elif "run_at" in patch:
        patch["run_at"] = _as_utc(patch["run_at"])
    if patch.get("target_agent_id") is not None and db.get(Agent, patch["target_agent_id"]) is None:
        raise NotFoundError("目标智能体不存在")
    for key, value in patch.items():
        if hasattr(job, key):
            setattr(job, key, value)
    _validate_schedule(job)
    _validate_destination(db, job)
    if patch.keys() & SCHEDULE_FIELDS or (job.enabled and job.next_run_at is None):
        job.next_run_at = _initial_next_run(job, utcnow()) if job.enabled else None
    db.commit()
    db.refresh(job)
    return job_to_dict(job)


def list_jobs(db: Session, channel_id: int | None, page: int, page_size: int) -> tuple[list[ScheduledJob], int]:
    """List scheduled jobs with an optional channel filter."""
    conditions = [] if channel_id is None else [ScheduledJob.channel_id == channel_id]
    total = int(db.scalar(select(func.count()).select_from(ScheduledJob).where(*conditions)) or 0)
    statement = (
        select(ScheduledJob).where(*conditions)
        .order_by(ScheduledJob.next_run_at.is_(None), ScheduledJob.next_run_at.asc(), ScheduledJob.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )
    return list(db.scalars(statement).all()), total


def delete_job(db: Session, job_id: int) -> None:
    """Delete one scheduled job."""
    db.delete(_load_job(db, job_id))
    db.commit()


def _reminder_message(db: Session, job: ScheduledJob, channel) -> tuple[Message, None]:
    """Persist a pure reminder as a system message in the destination channel."""
    message = Message(
        channel_id=channel.id, sender_type="system", sender_name="system",
        msg_type="system", content=f"⏰ {job.title}\n{job.prompt}",
        meta_json=json.dumps({"scheduled_job_id": job.id, "proactive_push": True}, ensure_ascii=False),
        hop_count=0,
    )
    db.add(message)
    db.flush()
    return message, None


def _agent_message(db: Session, job: ScheduledJob, channel) -> tuple[Message, dict]:
    """Persist an @handle prompt and route it to the target agent."""
    agent = db.get(Agent, job.target_agent_id)
    if agent is None:
        raise NotFoundError("目标智能体不存在")
    message = Message(
        channel_id=channel.id, sender_type="human", sender_id=None, sender_name="scheduler",
        msg_type="chat", content=f"@{agent.handle} {job.prompt}",
        mentions_json=json.dumps([agent.handle], ensure_ascii=False),
        meta_json=json.dumps({"scheduled_job_id": job.id, "proactive_push": True}, ensure_ascii=False),
        hop_count=0,
    )
    db.add(message)
    db.flush()
    result = router_service.route_message(db, channel, message, "chat")
    db.refresh(message)
    return message, result


CLAIM_LEASE_SECONDS = 300


def _claim_job(db: Session, job_id: int, now: datetime, *, due_only: bool) -> bool:
    """Atomically claim one job so concurrent loops cannot double-fire.

    The conditional UPDATE is the claim: exactly one caller moves
    claimed_until into the future; everyone else sees rowcount 0.
    A crashed claim expires after the lease and the job fires again.
    """
    conditions = [
        ScheduledJob.id == job_id,
        or_(ScheduledJob.claimed_until.is_(None),
            ScheduledJob.claimed_until <= now),
    ]
    if due_only:
        conditions += [
            ScheduledJob.enabled.is_(True),
            ScheduledJob.next_run_at.is_not(None),
            ScheduledJob.next_run_at <= now,
        ]
    result = db.execute(
        update(ScheduledJob).where(*conditions)
        .values(claimed_until=now + timedelta(seconds=CLAIM_LEASE_SECONDS))
    )
    db.commit()
    return bool(result.rowcount)


def _reschedule_after_run(job: ScheduledJob, now: datetime, status: str) -> None:
    """Advance the schedule after one execution."""
    job.claimed_until = None
    job.last_run_at = now
    job.last_status = status
    if status == "ok":
        job.last_error = None
    if job.schedule_type == "once":
        job.enabled = False
        job.next_run_at = None
    elif job.schedule_type == "interval":
        job.next_run_at = now + timedelta(seconds=job.interval_seconds or 10)
    else:
        job.next_run_at = _next_daily(job, now)


def _execute_job(db: Session, job: ScheduledJob, now: datetime) -> tuple[Message, dict | None]:
    """Dispatch one job, reschedule it and commit both changes."""
    channel = _destination_channel(db, job)
    message, result = _agent_message(db, job, channel) if job.target_agent_id else _reminder_message(db, job, channel)
    _reschedule_after_run(job, now, "ok")
    db.commit()
    db.refresh(message)
    return message, result


def _mark_error(db: Session, job_id: int, now: datetime, error: BaseException) -> None:
    """Persist a bounded, secret-free failure reason and reschedule the job."""
    db.rollback()
    job = db.get(ScheduledJob, job_id)
    if job is None:
        return
    job.claimed_until = None
    job.last_run_at = now
    job.last_status = "error"
    job.last_error = _safe_error_summary(error)
    if job.schedule_type == "once":
        job.enabled = False
        job.next_run_at = None
    else:
        job.next_run_at = _next_daily(job, now) if job.schedule_type == "daily" else now + timedelta(
            seconds=job.interval_seconds or 10
        )
    db.commit()


def run_job_now_with_payload(db: Session, job_id: int) -> tuple[dict, dict]:
    """Execute a scheduled job immediately and return (job_dict, broadcast_payload)."""
    job = _load_job(db, job_id)
    now = utcnow()
    if not _claim_job(db, job_id, now, due_only=False):
        raise ConflictError("定时任务正在执行中，请稍后再试")
    db.refresh(job)
    try:
        message, result = _execute_job(db, job, now)
        payload = _result_payload(db, job, message, result)
    except Exception as exc:  # noqa: BLE001
        _mark_error(db, job_id, now, exc)
        raise
    db.refresh(job)
    return job_to_dict(job), payload


def run_job_now(db: Session, job_id: int) -> dict:
    """Execute a scheduled job immediately, regardless of next_run_at."""
    job_dict, _ = run_job_now_with_payload(db, job_id)
    return job_dict


def _result_payload(db: Session, job: ScheduledJob, message: Message, result: dict | None) -> dict:
    """Build a session-independent payload for broadcasting."""
    runs = list(db.scalars(select(AgentRun).where(AgentRun.trigger_message_id == message.id)).all())
    notice_id = (result or {}).get("system_message_id")
    notice = db.get(Message, notice_id) if notice_id else None
    return {
        "channel_id": message.channel_id,
        "message": context_service.message_to_dict(message),
        "runs": [task_service.run_to_dict(run) for run in runs],
        "notice": context_service.message_to_dict(notice) if notice is not None else None,
        "reminder": job.target_agent_id is None,
        "title": job.title,
        "prompt": job.prompt,
    }


def execute_job_by_id(job_id: int) -> dict | None:
    """Load and execute one due job in its own session."""
    now = utcnow()
    with SessionLocal() as db:
        if not _claim_job(db, job_id, now, due_only=True):
            return None
        job = db.get(ScheduledJob, job_id)
        if job is None:
            return None
        try:
            message, result = _execute_job(db, job, now)
            return _result_payload(db, job, message, result)
        except Exception as exc:  # noqa: BLE001
            logger.warning("scheduled job %s failed: %s", job_id, type(exc).__name__)
            _mark_error(db, job_id, now, exc)
            return None


def _due_job_ids() -> list[int]:
    """Read due job ids without keeping a transaction open across awaits."""
    with SessionLocal() as db:
        statement = (
            select(ScheduledJob.id)
            .where(ScheduledJob.enabled.is_(True), ScheduledJob.next_run_at.is_not(None),
                   ScheduledJob.next_run_at <= utcnow())
            .order_by(ScheduledJob.next_run_at.asc()).limit(20)
        )
        return list(db.scalars(statement).all())


async def broadcast_job_payload(payload: dict) -> None:
    """Push scheduled job messages, runs and webhook notifications to clients."""
    await manager.broadcast(payload["channel_id"], "message.created", payload["message"])
    for run in payload["runs"]:
        await manager.broadcast(payload["channel_id"], "agent.run", run)
    if payload["notice"] is not None:
        await manager.broadcast(payload["channel_id"], "message.created", payload["notice"])
    if payload["reminder"]:
        notification_service.notify_webhook("proactive_push", f"定时提醒：{payload['title']}", payload["prompt"])


async def run_due_jobs_once() -> int:
    """Execute all currently due jobs and push their messages to websockets."""
    count = 0
    for job_id in _due_job_ids():
        payload = await asyncio.to_thread(execute_job_by_id, job_id)
        if payload is None:
            continue
        await broadcast_job_payload(payload)
        count += 1
    return count


async def scheduler_loop(interval_seconds: float = 2.0) -> None:
    """Scan for due jobs every couple of seconds until cancelled."""
    while True:
        try:
            await run_due_jobs_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("scheduler scan failed: %s", type(exc).__name__)
        await asyncio.sleep(interval_seconds)
