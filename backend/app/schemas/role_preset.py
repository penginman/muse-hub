"""Role preset API DTOs."""

import json
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

ROLE_MD_SCHEMA = "muse.role/v1"


def _clean_tags(value) -> list[str]:
    """Accept a JSON string, comma string or list and return short strings."""
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            value = [part.strip() for part in value.split(",")]
    if not isinstance(value, list):
        raise ValueError("tags 必须是字符串列表")
    return [str(item).strip()[:32] for item in value if str(item).strip()][:20]


class RolePresetCreate(BaseModel):
    """Create a role card."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    label: str = Field(min_length=1, max_length=64)
    role: str = Field(default="member", min_length=1, max_length=32)
    default_name: str = Field(default="", max_length=64)
    tagline: str = Field(default="", max_length=255)
    tags: list[str] = Field(default_factory=list)
    accent: str = Field(default="#7c5cff", max_length=32)
    prompt: str = Field(default="", max_length=20000)

    @field_validator("tags", mode="before")
    @classmethod
    def _parse_tags(cls, value):
        return _clean_tags(value)


class RolePresetUpdate(BaseModel):
    """Patch any editable role-card field."""

    model_config = ConfigDict(extra="forbid")

    key: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    label: str | None = Field(default=None, min_length=1, max_length=64)
    role: str | None = Field(default=None, min_length=1, max_length=32)
    default_name: str | None = Field(default=None, max_length=64)
    tagline: str | None = Field(default=None, max_length=255)
    tags: list[str] | None = None
    accent: str | None = Field(default=None, max_length=32)
    prompt: str | None = Field(default=None, max_length=20000)

    @field_validator("tags", mode="before")
    @classmethod
    def _parse_tags(cls, value):
        return _clean_tags(value)


class RolePresetOut(BaseModel):
    """Serialized role card."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    key: str
    label: str
    role: str
    default_name: str
    tagline: str
    tags: list[str] = Field(default_factory=list)
    accent: str
    prompt: str
    created_at: datetime


class RolePresetImport(BaseModel):
    """Request body for importing a .role.md document."""

    model_config = ConfigDict(extra="forbid")

    markdown: str = Field(min_length=1, max_length=60000)


class RolePresetApplyRequest(BaseModel):
    """Apply one role card to several direct Muse agents."""

    model_config = ConfigDict(extra="forbid")

    agent_ids: list[int] = Field(min_length=1, max_length=50)
    label: str = Field(min_length=1, max_length=64)
    role: str = Field(default="member", min_length=1, max_length=32)
    tagline: str = Field(default="", max_length=255)
    prompt: str = Field(default="", max_length=20000)
    vibe: str = Field(default="", max_length=120)
    backup_before_burn: bool = True


class RolePresetMdOut(BaseModel):
    """Exported .role.md document plus its download filename."""

    schema_: str = Field(default=ROLE_MD_SCHEMA, serialization_alias="schema")
    filename: str
    content: str
