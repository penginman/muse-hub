"""Portable .role.md (muse.role/v1) import and export helpers."""

from __future__ import annotations

import re

import yaml
from pydantic import ValidationError

from app.models import RolePreset
from app.schemas.role_preset import ROLE_MD_SCHEMA, RolePresetCreate

_FRONTMATTER = re.compile(r"\A---[ \t]*\n(?P<meta>.*?)\n---[ \t]*(?:\n|\Z)(?P<body>.*)\Z", re.DOTALL)
_FIELDS = ("key", "label", "role", "default_name", "tagline", "tags", "accent")


class RoleMdError(ValueError):
    """The supplied .role.md text does not match the muse.role/v1 schema."""


def parse_role_md(text: str) -> RolePresetCreate:
    """Parse a .role.md document into the existing role-preset DTO."""
    match = _FRONTMATTER.match(text.lstrip("\ufeff").replace("\r\n", "\n"))
    if match is None:
        raise RoleMdError("缺少合法的 .role.md frontmatter")
    try:
        meta = yaml.safe_load(match.group("meta")) or {}
    except yaml.YAMLError as exc:
        raise RoleMdError("frontmatter YAML 无法解析") from exc
    if not isinstance(meta, dict):
        raise RoleMdError("frontmatter 必须是对象")
    if meta.get("schema") != ROLE_MD_SCHEMA:
        raise RoleMdError(f"schema 必须为 {ROLE_MD_SCHEMA}")
    body = match.group("body").strip("\n")
    if not body.strip():
        raise RoleMdError("正文不能为空")
    payload = {field: meta.get(field) for field in _FIELDS if field in meta}
    payload["prompt"] = body
    try:
        return RolePresetCreate.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        message = str(first.get("msg", "字段无效"))
        raise RoleMdError(f"角色卡字段校验失败：{message}") from exc


def export_role_md(preset: RolePreset) -> str:
    """Serialize a role preset into the canonical muse.role/v1 document."""
    meta = {
        "schema": ROLE_MD_SCHEMA,
        "key": preset.key,
        "label": preset.label,
        "role": preset.role,
        "default_name": preset.default_name,
        "tagline": preset.tagline,
        "tags": list(preset.tags),
        "accent": preset.accent,
    }
    frontmatter = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{frontmatter}\n---\n\n{(preset.prompt or '').rstrip()}\n"
