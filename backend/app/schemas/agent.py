"""Agent management DTOs; token_hash is deliberately absent from every output."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Capability = Annotated[str, StringConstraints(min_length=1, max_length=32)]
AgentStatus = Literal[
    "pending_handshake", "idle", "thinking", "working", "discussing",
    "waiting_human", "auth_expired", "offline",
]
Transport = Literal["hosted", "muse_direct", "external_mcp", "external_poll", "external_ws"]
ApprovalPolicy = Literal["manual", "yolo"]
SessionMode = Literal["side_chat", "main", "custom"]
ProactiveTarget = Literal["dm", "general", "selected", "off"]


class AgentCreate(BaseModel):
    handle: str = Field(min_length=2, max_length=32, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    display_name: str = Field(min_length=1, max_length=64)
    role: str = Field(default="member", min_length=1, max_length=32)
    system_prompt: str = Field(default="", max_length=20000)
    transport: Transport = "hosted"
    model_id: str | None = Field(default=None, max_length=128)
    llm_base_url: str | None = Field(default=None, max_length=512)
    llm_api_key: str | None = Field(default=None, max_length=4096)
    capabilities: list[Capability] = Field(default_factory=list, max_length=50)
    muse_cookie: str | None = Field(default=None, max_length=20000)
    muse_proxy_url: str | None = Field(default=None, max_length=512)
    muse_session_id: str | None = Field(default=None, max_length=128)
    session_mode: SessionMode = "side_chat"
    proactive_target: ProactiveTarget = "dm"
    proactive_channel_id: int | None = Field(default=None, gt=0)
    approval_policy: ApprovalPolicy = "manual"


class AgentUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    role: str | None = Field(default=None, min_length=1, max_length=32)
    system_prompt: str | None = Field(default=None, max_length=20000)
    model_id: str | None = Field(default=None, max_length=128)
    llm_base_url: str | None = Field(default=None, max_length=512)
    llm_api_key: str | None = Field(default=None, max_length=4096)
    clear_llm_api_key: bool = False
    capabilities: list[Capability] | None = Field(default=None, max_length=50)
    session_mode: SessionMode | None = None
    proactive_target: ProactiveTarget | None = None
    proactive_channel_id: int | None = Field(default=None, gt=0)
    muse_session_id: str | None = Field(default=None, max_length=128)


class AgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    handle: str
    display_name: str
    role: str
    system_prompt: str
    transport: str
    model_id: str | None
    llm_base_url: str | None = None
    has_llm_api_key: bool = False
    capabilities: list[str]
    status: str
    has_muse_cookie: bool = False
    muse_proxy_url: str | None = None
    muse_session_id: str | None = None
    session_mode: str = "side_chat"
    proactive_target: str = "dm"
    proactive_channel_id: int | None = None
    approval_policy: str = "manual"
    handshaked_at: datetime | None
    current_task_id: int | None
    current_run_id: int | None = None
    current_step: str | None
    progress: int
    last_heartbeat_at: datetime | None
    persona_synced_at: datetime | None = None
    identity_vibe: str = ""
    quota_percent_used: float | None = None
    quota_status: str | None = None
    quota_topup_balance: int | None = None
    quota_resets_at: int | None = None
    quota_checked_at: datetime | None = None
    custom_avatar_file_id: str | None = None
    hub_avatar_url: str | None = None
    custom_avatar_url: str | None = None
    custom_avatar_updated_at: datetime | None = None
    created_at: datetime


class AgentCreated(AgentOut):
    agent_token: str
    bootstrap_snippet: str
    bootstrap_prompt: str


class AgentTokenOut(BaseModel):
    agent_id: int
    agent_token: str
    token_type: str = "bearer"
    bootstrap_prompt: str


class AgentMuseCredentials(BaseModel):
    """Hot-update payload for a muse_direct member; cookie is encrypted at rest."""

    muse_cookie: str | None = Field(default=None, max_length=20000)
    muse_proxy_url: str | None = Field(default=None, max_length=512)
    muse_session_id: str | None = Field(default=None, max_length=128)
    session_mode: SessionMode | None = None
    proactive_target: ProactiveTarget | None = None
    proactive_channel_id: int | None = Field(default=None, gt=0)
    approval_policy: ApprovalPolicy | None = None


class AgentMuseQuota(BaseModel):
    """One direct Muse account's plan and remaining allowance."""

    agent_id: int
    subscription_type: str | None = None
    tier_id: str | None = None
    tier_name: str | None = None
    is_paid: bool = False
    percent_used: float | None = None
    resets_at: int | None = None
    quota_status: str | None = None
    status_subtitle: str | None = None
    usage_row_label: str | None = None
    usage_row_value_label: str | None = None
    topup_balance: int | None = None
    topup_total: int | None = None
    topup_row_label: str | None = None
    topup_row_value_label: str | None = None
    entry_point_cta_label: str | None = None


class AgentMuseQuotaRow(BaseModel):
    """One row in the fleet-wide allowance overview."""

    agent_id: int
    handle: str
    display_name: str
    ok: bool
    error_code: str | None = None
    quota: AgentMuseQuota | None = None


class AgentMuseInviteReward(BaseModel):
    """Reward copy shown after friends redeem an invite code."""

    title: str | None = None
    body: str | None = None


class AgentMuseInvite(BaseModel):
    """One direct Muse account's native invite code and sharing metadata."""

    agent_id: int
    invite_state: str | None = None
    code: str | None = None
    invite_link: str | None = None
    max_uses: int | None = None
    use_count: int | None = None
    uses_remaining: int | None = None
    share_text: str | None = None
    story_share_text: str | None = None
    can_share_to_story: bool = False
    has_redeemed_invite_code: bool = False
    title: str | None = None
    subtitle: str | None = None
    reward: AgentMuseInviteReward | None = None


class AgentMuseInviteRow(BaseModel):
    """One row in the fleet-wide native invite overview."""

    agent_id: int
    handle: str
    display_name: str
    ok: bool
    error_code: str | None = None
    invite: AgentMuseInvite | None = None


class AgentHealthCheckRequest(BaseModel):
    """Optional switches for the bulk VM health probe."""

    model_config = ConfigDict(extra="forbid")

    auto_refresh: bool = False


class LlmTestRequest(BaseModel):
    """Probe one OpenAI-compatible endpoint without exposing its key."""

    llm_base_url: str = Field(min_length=1, max_length=512)
    llm_api_key: str | None = Field(default=None, max_length=4096)
    model_id: str = Field(min_length=1, max_length=128)
    agent_id: int | None = Field(default=None, gt=0)


class LlmTestOut(BaseModel):
    """Sanitized result of an OpenAI-compatible connectivity probe."""

    ok: bool
    latency_ms: int
    reply_preview: str = ""
    error: str | None = None
