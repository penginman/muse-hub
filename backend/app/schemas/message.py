"""Message send/receive DTOs."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DispatchMode = Literal["chat", "discuss", "task"]


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=20000)
    thread_id: int | None = Field(default=None, gt=0)
    dispatch_mode: DispatchMode = "chat"
    attachment_ids: list[str] = Field(default_factory=list, max_length=6)


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    channel_id: int
    thread_id: int | None
    sender_type: str
    sender_id: int | None
    sender_name: str
    msg_type: str
    content: str
    mentions: list[str]
    task_id: int | None
    hop_count: int
    meta: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class MessageCreated(MessageOut):
    triggered_agent_ids: list[int] = Field(default_factory=list)
    routing_strategy: str | None = None
    hop_limit_reached: bool = False


class MessageChooseRequest(BaseModel):
    widget_id: str | None = Field(default=None, max_length=128)
    option: str = Field(min_length=1, max_length=200)


class MessageRetryRequest(BaseModel):
    agent_id: int | None = Field(default=None, gt=0)


class MessagePage(BaseModel):
    """Message list payload with cursor pagination state."""

    items: list[MessageOut]
    total: int
    page: int
    page_size: int
    has_more: bool = False


class ReactionRequest(BaseModel):
    emoji: str = Field(min_length=1, max_length=32)


class MentionReadRequest(BaseModel):
    message_id: int = Field(gt=0)
