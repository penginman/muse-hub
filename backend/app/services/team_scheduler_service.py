"""Read-only team scheduler plan built on the existing dispatch scorer."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Channel, Task
from app.services import channel_service, dispatch_service

_ACTIVE_STATUSES = ("pending", "running", "waiting_human", "rejected")
_PRIORITY_ORDER = {"urgent": 0, "high": 1, "normal": 2, "low": 3}


def _status_counts(db: Session, channel_id: int) -> dict[str, int]:
    """Count every task state for the channel."""
    counts = {key: 0 for key in ("pending", "running", "waiting_human", "rejected", "done", "failed", "cancelled")}
    rows = db.execute(
        select(Task.status, func.count(Task.id))
        .where(Task.channel_id == channel_id)
        .group_by(Task.status)
    ).all()
    for status, count in rows:
        counts[str(status)] = int(count)
    return counts


def _is_blocked(task: Task, done_ids: set[int]) -> bool:
    """A pending task is blocked when its dependency is not finished yet."""
    return (
        task.status == "pending"
        and task.depends_on_task_id is not None
        and task.depends_on_task_id not in done_ids
    )


def _blocked_chain(task: Task, task_by_id: dict[int, Task]) -> list[dict]:
    """Walk a blocked task's dependency ancestors, nearest first."""
    chain: list[dict] = []
    seen = {task.id}
    current = task
    while current.depends_on_task_id is not None:
        parent = task_by_id.get(current.depends_on_task_id)
        if parent is None or parent.id in seen or parent.status == "done":
            break
        seen.add(parent.id)
        chain.append({
            "id": parent.id, "title": parent.title, "status": parent.status, "depth": len(chain) + 1,
        })
        current = parent
    return chain


def _brief(task: Task, blocked_by: list[dict] | None = None) -> dict:
    """Serialize the small scheduler-facing projection of one task."""
    return {
        "id": task.id,
        "title": task.title,
        "priority": task.priority,
        "required_tags": task.required_tags,
        "assignee_agent_id": task.assignee_agent_id,
        "depends_on_task_id": task.depends_on_task_id,
        "blocked_by": blocked_by or [],
    }


def _sort_key(task: Task) -> tuple[int, int]:
    """Order ready work by priority first, then oldest task id first."""
    return (_PRIORITY_ORDER.get(task.priority, 9), task.id)


def _hint(next_task: Task | None, candidates: list[dict], recommended: int | None,
          blocked: list[Task]) -> str:
    """Turn the plan into one plain-language next-step sentence."""
    if next_task is None:
        if blocked:
            return f"{len(blocked)} 个任务等待依赖完成后才可派发"
        return "当前没有待派任务"
    if next_task.assignee_agent_id is not None:
        return f"下一手 #{next_task.id}「{next_task.title}」已指定负责人"
    candidate = next((item for item in candidates if item["agent_id"] == recommended), None)
    if candidate is not None:
        return f"下一手 #{next_task.id}「{next_task.title}」建议 @{candidate['handle']}（{candidate['score']} 分）"
    return f"下一手 #{next_task.id}「{next_task.title}」暂无满足 required_tags 的可用成员"


def _build_plan_payload(db: Session, channel_id: int, counts: dict[str, int],
                        next_task: Task | None, ready: list[Task],
                        blocked: list[Task], blocked_by: dict[int, list[dict]] | None = None) -> dict:
    """Attach candidate scoring and a plain-language hint to the plan."""
    candidates: list[dict] = []
    recommended: int | None = None
    if next_task is not None:
        preview = dispatch_service.preview_dispatch(db, channel_id, next_task.required_tags)
        candidates = preview["candidates"]
        recommended = next_task.assignee_agent_id or preview["recommended_agent_id"]
    blockers = blocked_by or {}
    return {
        "channel_id": channel_id,
        "counts": counts,
        "next_task": _brief(next_task, blockers.get(next_task.id)) if next_task is not None else None,
        "ready": [_brief(task, blockers.get(task.id)) for task in ready],
        "blocked": [_brief(task, blockers.get(task.id)) for task in blocked],
        "recommended_agent_id": recommended,
        "candidates": candidates,
        "hint": _hint(next_task, candidates, recommended, blocked),
    }


def build_scheduler_plan(db: Session, channel_id: int) -> dict:
    """Return the next-move plan for one channel's task board."""
    channel_service.get_channel(db, channel_id)
    tasks = list(db.scalars(select(Task).where(Task.channel_id == channel_id)).all())
    done_ids = {task.id for task in tasks if task.status == "done"}
    active = [task for task in tasks if task.status in _ACTIVE_STATUSES]
    blocked = [task for task in active if _is_blocked(task, done_ids)]
    ready = sorted(
        [task for task in active if task.status == "pending" and not _is_blocked(task, done_ids)],
        key=_sort_key,
    )
    counts = _status_counts(db, channel_id)
    counts["ready"] = len(ready)
    counts["blocked"] = len(blocked)
    next_task = ready[0] if ready else None
    task_by_id = {task.id: task for task in tasks}
    blocked_by = {task.id: _blocked_chain(task, task_by_id) for task in blocked}
    return _build_plan_payload(db, channel_id, counts, next_task, ready, blocked, blocked_by)


def build_scheduler_overview(db: Session) -> dict:
    """Return one cross-channel queue row per channel, busiest first."""
    channels = list(db.scalars(select(Channel).order_by(Channel.id.asc())).all())
    rows = []
    for channel in channels:
        plan = build_scheduler_plan(db, channel.id)
        rows.append({
            "channel_id": channel.id,
            "channel_name": channel.name,
            "channel_type": channel.channel_type,
            "counts": plan["counts"],
            "next_task": plan["next_task"],
            "recommended_agent_id": plan["recommended_agent_id"],
            "hint": plan["hint"],
        })
    rows.sort(
        key=lambda row: (row["counts"].get("ready", 0), row["counts"].get("blocked", 0), -row["channel_id"]),
        reverse=True,
    )
    return {
        "total_ready": sum(row["counts"].get("ready", 0) for row in rows),
        "total_blocked": sum(row["counts"].get("blocked", 0) for row in rows),
        "total_waiting_review": sum(row["counts"].get("waiting_human", 0) for row in rows),
        "channels": rows,
    }


__all__ = ["build_scheduler_plan", "build_scheduler_overview"]
