"""Admin role preset endpoints."""

import json

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.models import RolePreset
from app.routes.deps import require_admin
from app.schemas.common import Data, DeletedOut, Page
from app.schemas.role_preset import (
    ROLE_MD_SCHEMA,
    RolePresetApplyRequest,
    RolePresetCreate,
    RolePresetImport,
    RolePresetMdOut,
    RolePresetOut,
    RolePresetUpdate,
)
from app.services import role_apply_service
from app.services.role_md_service import RoleMdError, export_role_md, parse_role_md

router = APIRouter(prefix="/api/role-presets", tags=["role-presets"], dependencies=[Depends(require_admin)])


def _get_preset(db: Session, preset_id: int) -> RolePreset:
    preset = db.get(RolePreset, preset_id)
    if preset is None:
        raise NotFoundError("角色卡不存在")
    return preset


def _ensure_key_free(db: Session, key: str, exclude_id: int | None = None) -> None:
    statement = select(RolePreset.id).where(RolePreset.key == key)
    if exclude_id is not None:
        statement = statement.where(RolePreset.id != exclude_id)
    if db.scalar(statement) is not None:
        raise ConflictError("角色卡 key 已存在")


@router.get("", response_model=Data[Page[RolePresetOut]])
def list_presets(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    """List reusable role cards."""
    total = int(db.scalar(select(func.count()).select_from(RolePreset)) or 0)
    statement = select(RolePreset).order_by(RolePreset.id.asc()).offset((page - 1) * page_size).limit(page_size)
    items = [RolePresetOut.model_validate(preset) for preset in db.scalars(statement).all()]
    return {"data": {"items": items, "total": total, "page": page, "page_size": page_size}}


@router.post("", response_model=Data[RolePresetOut], status_code=201)
def create_preset(payload: RolePresetCreate, db: Session = Depends(get_db)) -> dict:
    """Create a role card."""
    _ensure_key_free(db, payload.key)
    preset = RolePreset(
        key=payload.key, label=payload.label, role=payload.role,
        default_name=payload.default_name, tagline=payload.tagline,
        tags_json=json.dumps(payload.tags, ensure_ascii=False), accent=payload.accent, prompt=payload.prompt,
    )
    db.add(preset)
    db.commit()
    db.refresh(preset)
    return {"data": RolePresetOut.model_validate(preset)}


@router.post("/import", response_model=Data[RolePresetOut], status_code=201)
def import_preset(payload: RolePresetImport, db: Session = Depends(get_db)) -> dict:
    """Create a role card from a .role.md document."""
    try:
        parsed = parse_role_md(payload.markdown)
    except RoleMdError as exc:
        raise AppError(str(exc)) from exc
    return create_preset(parsed, db)


@router.post("/apply", response_model=Data[dict])
def apply_preset(payload: RolePresetApplyRequest, db: Session = Depends(get_db)) -> dict:
    """Apply one role card to multiple direct Muse agents, with rollback."""
    return {"data": role_apply_service.apply_role_to_agents(
        db, payload.agent_ids, label=payload.label, role=payload.role,
        prompt=payload.prompt, tagline=payload.tagline, vibe=payload.vibe,
        backup_before_burn=payload.backup_before_burn,
    )}


@router.get("/{preset_id}/export", response_model=Data[RolePresetMdOut])
def export_preset(preset_id: int, db: Session = Depends(get_db)) -> dict:
    """Export a role card as a portable .role.md document."""
    preset = _get_preset(db, preset_id)
    return {"data": {"schema": ROLE_MD_SCHEMA, "filename": f"{preset.key}.role.md", "content": export_role_md(preset)}}


@router.put("/{preset_id}", response_model=Data[RolePresetOut])
def update_preset(preset_id: int, payload: RolePresetUpdate, db: Session = Depends(get_db)) -> dict:
    """Patch a role card."""
    preset = _get_preset(db, preset_id)
    patch = payload.model_dump(exclude_unset=True)
    if "key" in patch:
        _ensure_key_free(db, patch["key"], preset_id)
    if "tags" in patch:
        patch["tags_json"] = json.dumps(patch.pop("tags"), ensure_ascii=False)
    for key, value in patch.items():
        setattr(preset, key, value)
    db.commit()
    db.refresh(preset)
    return {"data": RolePresetOut.model_validate(preset)}


@router.delete("/{preset_id}", response_model=Data[DeletedOut])
def delete_preset(preset_id: int, db: Session = Depends(get_db)) -> dict:
    """Delete a role card."""
    db.delete(_get_preset(db, preset_id))
    db.commit()
    return {"data": DeletedOut(id=preset_id)}
