"""Unified agent-run state machine: the only writer of AgentRun.status.

Every status change goes through :func:`transition`, which CAS-updates on
the observed status, appends an ``agent_run_events`` audit row and keeps
``agent.current_run_id`` pointing at the run actually executing.  Terminal
states (done/failed/cancelled/interrupted) have no outgoing transitions:
a retry or requeue creates a fresh run, history is never rewritten.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import Agent, AgentRun, AgentRunEvent
from app.models.base import utcnow

RUN_STATUSES = (
    "queued", "running", "waiting_approval",
    "done", "failed", "cancelled", "interrupted",
)
ACTIVE_STATUSES = ("queued", "running", "waiting_approval")
TERMINAL_STATUSES = ("done", "failed", "cancelled", "interrupted")
ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "queued": ("running", "waiting_approval", "done", "cancelled", "failed", "interrupted"),
    "running": ("waiting_approval", "done", "failed", "cancelled", "interrupted"),
    "waiting_approval": ("running", "done", "failed", "cancelled", "interrupted"),
    "done": (),
    "failed": (),
    "cancelled": (),
    "interrupted": (),
}
_UNSET = object()


def _record_event(db: Session, run_id: int, from_status: str | None,
                  to_status: str, actor: str, detail: dict | None) -> None:
    db.add(AgentRunEvent(
        run_id=run_id, from_status=from_status, to_status=to_status,
        actor=(actor or "system")[:64],
        detail_json=json.dumps(detail or {}, ensure_ascii=False, default=str),
    ))


def queue_run(db: Session, *, actor: str = "system", **fields) -> AgentRun:
    """Create one queued run and its birth event; caller commits."""
    fields.pop("status", None)
    run = AgentRun(status="queued", **fields)
    db.add(run)
    db.flush()
    _record_event(db, run.id, None, "queued", actor,
                  {"trigger_type": run.trigger_type, "task_id": run.task_id})
    db.flush()
    return run


def _link_agent(db: Session, run: AgentRun, to_status: str) -> None:
    """Point agent.current_run_id at the executing run; owner-only clear."""
    agent = db.get(Agent, run.agent_id)
    if agent is None:
        return
    if to_status in ("running", "waiting_approval"):
        current = agent.current_run_id
        if current is not None and current != run.id:
            other = db.get(AgentRun, current)
            if other is not None and other.status in ("running", "waiting_approval"):
                return  # a live successor owns the pointer; do not steal it
        db.execute(update(Agent).where(Agent.id == agent.id)
                   .values(current_run_id=run.id)
                   .execution_options(synchronize_session=False))
    else:
        db.execute(update(Agent)
                   .where(Agent.id == agent.id, Agent.current_run_id == run.id)
                   .values(current_run_id=None)
                   .execution_options(synchronize_session=False))
    db.expire(agent, ["current_run_id"])


def _transition_values(from_status: str, to_status: str, reason: str | None,
                       error_detail: object) -> dict:
    values: dict[str, object] = {"status": to_status}
    if to_status == "running" and from_status == "queued":
        values["started_at"] = utcnow()
        values["finished_at"] = None
    if to_status in TERMINAL_STATUSES:
        values["finished_at"] = utcnow()
    if error_detail is not _UNSET:
        values["error_detail"] = error_detail
    elif to_status in ("failed", "cancelled", "interrupted") and reason:
        values["error_detail"] = reason
    elif to_status in ("running", "done"):
        values["error_detail"] = None
    return values


def transition(
    db: Session, run: AgentRun | int, to_status: str, *,
    expected: str | Iterable[str] | None = None,
    actor: str = "system", reason: str | None = None,
    error_detail: object = _UNSET, detail: dict | None = None,
    commit: bool = False,
) -> AgentRun | None:
    """CAS one run to ``to_status``; None when illegal or the race was lost.

    The update is guarded on the exact status observed, so a terminal run
    can never be revived and a late finisher cannot overwrite a cancel.
    A lost race leaves the caller's transaction untouched (no rollback).
    """
    row = db.get(AgentRun, run.id if isinstance(run, AgentRun) else run)
    if row is None:
        return None
    from_status = row.status
    if to_status not in ALLOWED_TRANSITIONS.get(from_status, ()):
        return None
    if expected is not None:
        allowed = (expected,) if isinstance(expected, str) else tuple(expected)
        if from_status not in allowed:
            return None
    values = _transition_values(from_status, to_status, reason, error_detail)
    result = db.execute(
        update(AgentRun)
        .where(AgentRun.id == row.id, AgentRun.status == from_status)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if not result.rowcount:
        db.expire(row, ["status"])
        return None
    _link_agent(db, row, to_status)
    _record_event(db, row.id, from_status, to_status, actor,
                  {"reason": reason, **(detail or {})})
    db.flush()
    db.expire(row, ["status", "started_at", "finished_at", "error_detail"])
    if commit:
        db.commit()
    return row


def transition_many(
    db: Session, run_ids: Iterable[int], to_status: str, **kwargs
) -> list[int]:
    """Transition each run independently; return the ids that moved."""
    moved = []
    for run_id in run_ids:
        if transition(db, run_id, to_status, **kwargs) is not None:
            moved.append(run_id)
    return moved


def transition_where(db: Session, conditions: list, to_status: str,
                     **kwargs) -> list[int]:
    """Transition every run matching ``conditions``; return moved ids."""
    run_ids = list(db.scalars(select(AgentRun.id).where(*conditions)).all())
    return transition_many(db, run_ids, to_status, **kwargs)


def owns_agent(db: Session, agent_id: int, run_id: int) -> bool:
    """True when this run is the agent's current one (or none is recorded).

    Late finishers of a superseded run must not reset agent state that a
    successor run now owns.
    """
    agent = db.get(Agent, agent_id)
    return agent is None or agent.current_run_id in (None, run_id)


class RunService:
    """Namespace facade so callers read ``RunService.transition(...)``."""

    transition = staticmethod(transition)
    transition_many = staticmethod(transition_many)
    transition_where = staticmethod(transition_where)
    queue_run = staticmethod(queue_run)
    owns_agent = staticmethod(owns_agent)
