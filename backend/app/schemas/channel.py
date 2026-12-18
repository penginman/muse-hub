"""Channel, membership and mute DTOs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ChannelType = Literal["group", "dm"]
ChannelRole = Literal["supervisor", "member", "reviewer", "observer"]
ThreadStatus = Literal["open", "resolved", "archived"]


class ChannelCreate(BaseModel):
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    name: str = Field(min_length=1, max_length=128)
    topic: str = Field(default="", max_length=20000)
    max_hops: int = Field(default=6, ge=1, le=50)
    default_agent_id: int | None = Field(default=None, gt=0)


class ChannelUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    topic: str | None = Field(default=None, max_length=20000)
    is_muted: bool | None = None
    max_hops: int | None = Field(default=None, ge=1, le=50)
    default_agent_id: int | None = Field(default=None, gt=0)


class ChannelMemberAdd(BaseModel):
    agent_id: int = Field(gt=0)
    auto_reply: bool = True
    channel_role: ChannelRole = "member"


class ChannelMemberUpdate(BaseModel):
    auto_reply: bool | None = None
    channel_role: ChannelRole | None = None


class ChannelMemberOut(BaseModel):
    id: int
    agent_id: int
    handle: str
    display_name: str
    auto_reply: bool
    channel_role: str = "member"
    hub_avatar_url: str | None = None
    custom_avatar_url: str | None = None
    joined_at: datetime


class ChannelOut(BaseModel):
    id: int
    slug: str
    name: str
    topic: str
    channel_type: str
    dm_agent_id: int | None
    default_agent_id: int | None = None
    is_muted: bool
    max_hops: int
    created_at: datetime
    members: list[ChannelMemberOut] = Field(default_factory=list)


class ChannelMuteRequest(BaseModel):
    muted: bool


class ChannelMuteOut(ChannelOut):
    cancelled_runs: int = 0


class ClearMessagesRequest(BaseModel):
    keep_pinned_context: bool = True


class StopGeneratingRequest(BaseModel):
    agent_id: int | None = Field(default=None, gt=0)


class ThreadCreate(BaseModel):
    title: str = Field(default="", max_length=200)
    root_message_id: int | None = Field(default=None, gt=0)
    task_id: int | None = Field(default=None, gt=0)


class ThreadUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    status: ThreadStatus | None = None
    task_id: int | None = Field(default=None, gt=0)


class ThreadOut(BaseModel):
    id: int
    channel_id: int
    root_message_id: int | None
    task_id: int | None
    title: str
    status: str
    created_by: str
    created_at: datetime
    updated_at: datetime
    message_count: int = 0
