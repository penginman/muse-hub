"""Read-only aggregation for the global command deck."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Agent, AgentRun, AgentRunStep, Channel, InteractionRequest, ScheduledJob, Task
from app.models.base import utcnow
from app.services.error_text import safe_user_error
from app.services.live_status_service import STALLED_SECONDS

ACTIVE_TASK_STATUSES = ("pending", "running", "waiting_human", "rejected")
WORKING_STATUSES = ("thinking", "working", "discussing", "waiting_human")
OFFLINE_STATUSES = ("offline", "pending_handshake", "auth_expired")
LOW_QUOTA_LIMIT = 20.0


def _as_utc(value: datetime) -> datetime:
    """Normalize SQLite's naive datetimes for safe comparisons."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _low_quota_filter():
    """Build the shared SQL predicate for direct accounts below 20%."""
    return (
        Agent.transport == "muse_direct",
        Agent.quota_percent_used.is_not(None),
        Agent.quota_percent_used > 100.0 - LOW_QUOTA_LIMIT,
        func.coalesce(Agent.quota_topup_balance, 0) <= 0,
    )


def get_agents_summary(db: Session) -> dict:
    """Aggregate fleet status counters in one grouped query."""
    rows = db.execute(select(Agent.status, func.count(Agent.id)).group_by(Agent.status)).all()
    counts = {str(status): int(count) for status, count in rows}
    total = sum(counts.values())
    online = total - sum(counts.get(status, 0) for status in OFFLINE_STATUSES)
    working = sum(counts.get(status, 0) for status in WORKING_STATUSES)
    low_quota = int(db.scalar(select(func.count(Agent.id)).where(*_low_quota_filter())) or 0)
    return {
        "total": total,
        "online": max(0, online),
        "working": working,
        "auth_expired": counts.get("auth_expired", 0),
        "low_quota": low_quota,
    }


def get_quota_summary(db: Session) -> dict:
    """Aggregate cached direct-Muse allowance without per-row queries."""
    row = db.execute(
        select(
            func.avg(Agent.quota_percent_used),
            func.count(Agent.quota_percent_used),
            func.coalesce(func.sum(Agent.quota_topup_balance), 0),
        ).where(Agent.transport == "muse_direct")
    ).one()
    average_used, checked_count, topup = row
    remaining = None if average_used is None else round(100.0 - float(average_used), 1)
    return {
        "average_remaining_percent": remaining,
        "total_topup_balance": int(topup or 0),
        "checked_count": int(checked_count or 0),
    }


def get_tasks_summary(db: Session) -> dict:
    """Aggregate task status counters and today's terminal outcomes."""
    rows = db.execute(select(Task.status, func.count(Task.id)).group_by(Task.status)).all()
    counts = {str(status): int(count) for status, count in rows}
    now = utcnow()
    day_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    done_today = int(db.scalar(select(func.count(Task.id)).where(
        Task.status == "done", Task.updated_at >= day_start
    )) or 0)
    failed_today = int(db.scalar(select(func.count(Task.id)).where(
        Task.status == "failed", Task.updated_at >= day_start
    )) or 0)
    return {
        "pending": counts.get("pending", 0),
        "running": counts.get("running", 0),
        "waiting_human": counts.get("waiting_human", 0),
        "rejected": counts.get("rejected", 0),
        "done_today": done_today,
        "failed_today": failed_today,
    }


def get_active_tasks(db: Session) -> list[dict]:
    """Load the latest ten active tasks with channel and assignee names."""
    rows = db.execute(
        select(Task, Channel.name, Agent.handle)
        .join(Channel, Channel.id == Task.channel_id)
        .outerjoin(Agent, Agent.id == Task.assignee_agent_id)
        .where(Task.status.in_(ACTIVE_TASK_STATUSES))
        .order_by(Task.updated_at.desc(), Task.id.desc())
        .limit(10)
    ).all()
    return [{
        "id": task.id,
        "channel_id": task.channel_id,
        "channel_name": channel_name,
        "title": task.title,
        "status": task.status,
        "priority": task.priority,
        "progress": task.progress,
        "assignee_agent_id": task.assignee_agent_id,
        "assignee_handle": handle,
        "current_step": task.current_step,
        "updated_at": task.updated_at,
    } for task, channel_name, handle in rows]


def get_upcoming_jobs(db: Session) -> list[dict]:
    """Load the next eight enabled jobs in one ordered query."""
    jobs = db.scalars(
        select(ScheduledJob)
        .where(ScheduledJob.enabled.is_(True), ScheduledJob.next_run_at.is_not(None))
        .order_by(ScheduledJob.next_run_at.asc(), ScheduledJob.id.asc())
        .limit(8)
    ).all()
    return [{
        "id": job.id,
        "channel_id": job.channel_id,
        "title": job.title,
        "target_agent_id": job.target_agent_id,
        "next_run_at": job.next_run_at,
        "last_status": job.last_status,
        "last_error": safe_user_error(job.last_error or "") or None,
    } for job in jobs]


def _auth_expired_alerts(db: Session) -> list[dict]:
    """Collect agents whose Muse login has expired."""
    agents = db.scalars(select(Agent).where(Agent.status == "auth_expired").limit(20)).all()
    return [{
        "kind": "auth_expired", "severity": "high",
        "title": f"{agent.display_name} 登录已失效",
        "detail": "Muse Cookie 已过期，请执行云端重登后恢复派发",
        "agent_id": agent.id, "channel_id": None,
    } for agent in agents]


def _low_quota_alerts(db: Session) -> list[dict]:
    """Collect direct accounts with no top-up buffer left."""
    agents = db.scalars(select(Agent).where(*_low_quota_filter()).limit(20)).all()
    alerts = []
    for agent in agents:
        remaining = max(0.0, 100.0 - float(agent.quota_percent_used or 0))
        alerts.append({
            "kind": "low_quota", "severity": "high" if remaining <= 5 else "medium",
            "title": f"{agent.display_name} 额度告急",
            "detail": f"周剩余额度仅 {remaining:.1f}%，且没有额外词元",
            "agent_id": agent.id, "channel_id": None,
        })
    return alerts


def _job_error_alerts(db: Session) -> list[dict]:
    """Collect the latest jobs that failed without leaking raw errors."""
    jobs = db.scalars(
        select(ScheduledJob)
        .where(ScheduledJob.last_status == "error")
        .order_by(func.coalesce(ScheduledJob.last_run_at, ScheduledJob.created_at).desc())
        .limit(10)
    ).all()
    return [{
        "kind": "job_error", "severity": "medium",
        "title": f"定时任务「{job.title}」执行失败",
        "detail": safe_user_error(job.last_error or "") or "任务执行失败，请前往频道检查",
        "agent_id": job.target_agent_id, "channel_id": job.channel_id,
    } for job in jobs]


def _stalled_alerts(db: Session) -> list[dict]:
    """Detect running runs whose latest step is older than the stall threshold."""
    runs = db.scalars(
        select(AgentRun).where(AgentRun.status == "running").order_by(AgentRun.id.desc()).limit(50)
    ).all()
    if not runs:
        return []
    run_ids = [run.id for run in runs]
    latest = dict(db.execute(
        select(AgentRunStep.run_id, func.max(AgentRunStep.created_at))
        .where(AgentRunStep.run_id.in_(run_ids)).group_by(AgentRunStep.run_id)
    ).all())
    handles = dict(db.execute(
        select(Agent.id, Agent.handle).where(Agent.id.in_({run.agent_id for run in runs}))
    ).all())
    cutoff = utcnow() - timedelta(seconds=STALLED_SECONDS)
    alerts = []
    for run in runs:
        last_seen = latest.get(run.id) or run.started_at or run.created_at
        if _as_utc(last_seen) >= cutoff:
            continue
        handle = handles.get(run.agent_id, f"agent-{run.agent_id}")
        alerts.append({
            "kind": "stalled", "severity": "high",
            "title": f"@{handle} 运行疑似卡住",
            "detail": f"已超过 {int(STALLED_SECONDS)} 秒没有新进展，建议打开 VM 接管",
            "agent_id": run.agent_id, "channel_id": run.channel_id,
        })
    return alerts


def get_alerts(db: Session) -> list[dict]:
    """Merge every anomaly family with high-severity items first."""
    alerts = _auth_expired_alerts(db) + _stalled_alerts(db) + _job_error_alerts(db) + _low_quota_alerts(db)
    alerts.sort(key=lambda item: 0 if item["severity"] == "high" else 1)
    return alerts


def get_overview(db: Session) -> dict:
    """Build the single overview payload from constant-count batch queries."""
    pending_approvals = int(db.scalar(
        select(func.count(InteractionRequest.id)).where(InteractionRequest.status == "pending")
    ) or 0)
    return {
        "agents_summary": get_agents_summary(db),
        "quota_summary": get_quota_summary(db),
        "tasks_summary": get_tasks_summary(db),
        "pending_approvals_count": pending_approvals,
        "active_tasks": get_active_tasks(db),
        "upcoming_jobs": get_upcoming_jobs(db),
        "alerts": get_alerts(db),
    }
