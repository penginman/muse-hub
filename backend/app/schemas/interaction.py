"""Interaction request request/response DTOs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

InteractionKind = Literal["approval", "external_action", "muse_native_approval"]
InteractionStatus = Literal["pending", "approved", "rejected", "continued", "expired"]
InteractionAction = Literal["approve", "reject", "continue", "decide"]


class InteractionCreate(BaseModel):
    """Create an approval or external-action card."""

    channel_id: int = Field(gt=0)
    task_id: int | None = Field(default=None, gt=0)
    run_id: int | None = Field(default=None, gt=0)
    thread_id: int | None = Field(default=None, gt=0)
    kind: InteractionKind
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=5000)
    action_url: str | None = Field(default=None, max_length=512)
    ttl_seconds: int = Field(default=600, ge=1, le=86400)


class InteractionChoice(BaseModel):
    """One native Meta Sentinel option exposed to the web UI."""

    choice_id: str
    label: str
    kind: str | None = None
    scope: str | dict | None = None


class InteractionRespond(BaseModel):
    """Admin decision for one pending interaction card."""

    action: InteractionAction
    choice_id: str | None = Field(default=None, max_length=128)
    note: str | None = Field(default=None, max_length=2000)
    pin: str | None = Field(default=None, max_length=64)


class InteractionOut(BaseModel):
    """Safe interaction card representation (never contains ORM objects)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    channel_id: int
    message_id: int
    task_id: int | None = None
    run_id: int | None = None
    thread_id: int | None = None
    agent_id: int
    kind: str
    external_approval_id: str | None = None
    choices: list[InteractionChoice] = Field(default_factory=list)
    title: str
    description: str
    action_url: str | None = None
    status: str
    decision_choice: str | None = None
    decision_note: str | None = None
    expires_at: datetime
    resolved_by: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime
