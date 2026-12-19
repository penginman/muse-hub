"""Read-only overview DTOs for the global command deck."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class AgentsSummaryOut(BaseModel):
    """Fleet health counters."""

    total: int = 0
    online: int = 0
    working: int = 0
    auth_expired: int = 0
    low_quota: int = 0


class QuotaSummaryOut(BaseModel):
    """Aggregated direct-Muse allowance."""

    average_remaining_percent: float | None = None
    total_topup_balance: int = 0
    checked_count: int = 0


class TasksSummaryOut(BaseModel):
    """Task board counters."""

    pending: int = 0
    running: int = 0
    waiting_human: int = 0
    rejected: int = 0
    done_today: int = 0
    failed_today: int = 0


class OverviewTaskOut(BaseModel):
    """One active task row in the overview feed."""

    id: int
    channel_id: int
    channel_name: str
    title: str
    status: str
    priority: str
    progress: int
    assignee_agent_id: int | None = None
    assignee_handle: str | None = None
    current_step: str | None = None
    updated_at: datetime


class OverviewJobOut(BaseModel):
    """One upcoming scheduled job row."""

    id: int
    channel_id: int
    title: str
    target_agent_id: int | None = None
    next_run_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None


class OverviewAlertOut(BaseModel):
    """One actionable anomaly."""

    kind: Literal["auth_expired", "stalled", "job_error", "low_quota"]
    severity: Literal["high", "medium"]
    title: str
    detail: str
    agent_id: int | None = None
    channel_id: int | None = None


class OverviewOut(BaseModel):
    """Single read-only payload for the overview page."""

    agents_summary: AgentsSummaryOut = Field(default_factory=AgentsSummaryOut)
    quota_summary: QuotaSummaryOut = Field(default_factory=QuotaSummaryOut)
    tasks_summary: TasksSummaryOut = Field(default_factory=TasksSummaryOut)
    pending_approvals_count: int = 0
    active_tasks: list[OverviewTaskOut] = Field(default_factory=list)
    upcoming_jobs: list[OverviewJobOut] = Field(default_factory=list)
    alerts: list[OverviewAlertOut] = Field(default_factory=list)
