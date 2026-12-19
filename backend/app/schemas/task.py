"""Task board DTOs."""

from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

from app.schemas.run import AgentRunOut

TaskStatus = Literal["pending", "running", "waiting_human", "rejected", "done", "failed", "cancelled"]
TaskPriority = Literal["low", "normal", "high", "urgent"]
ReviewMode = Literal["auto", "human"]


class TaskArtifact(BaseModel):
    """One result artifact reference attached to a task."""

    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=1, max_length=500)
    kind: str = Field(default="file", max_length=24)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        """Allow only HTTP(S) or site-relative API media links."""
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("链接包含非法控制字符")
        if value.startswith("/"):
            if value.startswith("/api/media/"):
                return value
            raise ValueError("仅允许 /api/media/ 站内链接")
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("仅允许 http:// 或 https:// 链接")
        return value


class TaskCreate(BaseModel):
    channel_id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=200)
    instruction: str = Field(min_length=1, max_length=20000)
    expected_output: str | None = Field(default=None, max_length=4000)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=20)
    idempotency_key: str | None = Field(
        default=None, min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    )
    assignee_agent_id: int | None = Field(default=None, gt=0)
    thread_id: int | None = Field(default=None, gt=0)
    source_message_id: int | None = Field(default=None, gt=0)
    required_tags: list[str] = Field(default_factory=list, max_length=20)
    priority: TaskPriority = "normal"
    depends_on_task_id: int | None = Field(default=None, gt=0)
    review_mode: ReviewMode = "auto"
    artifacts: list[TaskArtifact] = Field(default_factory=list, max_length=20)


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    instruction: str | None = Field(default=None, min_length=1, max_length=20000)
    expected_output: str | None = Field(default=None, max_length=4000)
    acceptance_criteria: list[str] | None = Field(default=None, max_length=20)
    assignee_agent_id: int | None = Field(default=None, gt=0)
    priority: TaskPriority | None = None
    status: TaskStatus | None = None
    depends_on_task_id: int | None = Field(default=None, gt=0)
    result_summary: str | None = Field(default=None, max_length=50000)
    artifacts: list[TaskArtifact] | None = Field(default=None, max_length=20)


class TaskReviewRequest(BaseModel):
    """Maker-checker decision for a task waiting for human acceptance."""

    action: Literal["approve", "reject"]
    note: str | None = Field(default=None, max_length=4000)
    assignee_agent_id: int | None = Field(default=None, gt=0)


class TaskRequeue(BaseModel):
    assignee_agent_id: int | None = Field(default=None, gt=0)


class TaskCheckpointRequest(BaseModel):
    """A resumable checkpoint saved by a long-running task."""

    summary: str = Field(min_length=1, max_length=2000)
    progress: int | None = Field(default=None, ge=0, le=100)
    current_step: str | None = Field(default=None, max_length=255)


class TaskAssignRequest(BaseModel):
    """One-click assignment of a pending task to a concrete agent."""

    assignee_agent_id: int = Field(gt=0)


class DispatchPreviewRequest(BaseModel):
    channel_id: int = Field(gt=0)
    required_tags: list[str] = Field(default_factory=list, max_length=20)


class DispatchCandidateOut(BaseModel):
    agent_id: int
    handle: str
    display_name: str
    role: str
    transport: str
    status: str
    eligible: bool
    score: float
    matched_tags: list[str]
    queued_runs: int
    quota_percent_used: float | None = None
    quota_remaining_percent: float | None = None
    quota_status: str | None = None
    quota_topup_balance: int | None = None
    quota_state: str
    quota_stale: bool = False
    reasons: list[str]


class DispatchPreviewOut(BaseModel):
    channel_id: int
    required_tags: list[str]
    recommended_agent_id: int | None
    candidates: list[DispatchCandidateOut]


class SchedulerBlockerOut(BaseModel):
    """One unresolved ancestor in a blocked task's dependency chain."""

    id: int
    title: str
    status: str
    depth: int


class SchedulerTaskBriefOut(BaseModel):
    """One compact task row in the channel's scheduler plan."""

    id: int
    title: str
    priority: str
    required_tags: list[str]
    assignee_agent_id: int | None = None
    depends_on_task_id: int | None = None
    blocked_by: list[SchedulerBlockerOut] = Field(default_factory=list)


class SchedulerPlanOut(BaseModel):
    """Read-only next-move view for the team scheduler."""

    channel_id: int
    counts: dict[str, int]
    next_task: SchedulerTaskBriefOut | None = None
    ready: list[SchedulerTaskBriefOut] = Field(default_factory=list)
    blocked: list[SchedulerTaskBriefOut] = Field(default_factory=list)
    recommended_agent_id: int | None = None
    candidates: list[DispatchCandidateOut] = Field(default_factory=list)
    hint: str


class SchedulerChannelSummaryOut(BaseModel):
    """One channel row in the cross-channel scheduler queue."""

    channel_id: int
    channel_name: str
    channel_type: str
    counts: dict[str, int]
    next_task: SchedulerTaskBriefOut | None = None
    recommended_agent_id: int | None = None
    hint: str


class SchedulerOverviewOut(BaseModel):
    """Cross-channel next-move summary sorted by actionable load."""

    total_ready: int
    total_blocked: int
    total_waiting_review: int = 0
    channels: list[SchedulerChannelSummaryOut] = Field(default_factory=list)


class TaskEventOut(BaseModel):
    id: int
    task_id: int
    event_type: str
    actor: str
    detail: dict[str, Any]
    created_at: datetime


class TaskOut(BaseModel):
    id: int
    channel_id: int
    thread_id: int | None = None
    source_message_id: int | None = None
    parent_task_id: int | None
    depends_on_task_id: int | None
    title: str
    instruction: str
    expected_output: str | None
    acceptance_criteria: list[str]
    required_tags: list[str]
    assignee_agent_id: int | None
    status: str
    priority: str
    progress: int
    current_step: str | None
    result_summary: str | None
    error_detail: str | None
    lease_expires_at: datetime | None
    review_mode: str
    review_note: str | None
    artifacts: list[TaskArtifact]
    checkpoint: dict = Field(default_factory=dict)
    attempt_count: int = 0
    created_by: str
    created_at: datetime
    updated_at: datetime


class TaskDetail(TaskOut):
    agent_runs: list[AgentRunOut] = Field(default_factory=list)
    events: list[TaskEventOut] = Field(default_factory=list)


class TicketCreate(BaseModel):
    """Lightweight manual ticket: title + assignee + detail only."""

    title: str = Field(min_length=1, max_length=200)
    detail: str = Field(min_length=1, max_length=20000)
    assignee_agent_id: int | None = Field(default=None, gt=0)
    assignee_handle: str | None = Field(default=None, max_length=64)


class TicketAction(BaseModel):
    note: str = Field(default="", max_length=4000)
