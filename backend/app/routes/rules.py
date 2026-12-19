"""Admin global-rules editor contract used by the overview frontend (#19).

GET /api/rules/global -> data {content, version, updated_by, updated_at, ...}
PUT /api/rules/global {content, version} -> same shape, version bumped;
a stale version is a 409 so the editor keeps its draft instead of
silently overwriting a supervisor's newer save.  The system baseline is
read-only extra data, never editable through this contract.
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User
from app.routes.deps import require_admin
from app.schemas.common import Data
from app.services import rules_service

router = APIRouter(
    prefix="/api/rules",
    tags=["rules"],
    dependencies=[Depends(require_admin)],
)


class GlobalRulesIn(BaseModel):
    content: str
    version: int | None = None


@router.get("/global", response_model=Data[dict])
def get_global_rules(db: Session = Depends(get_db)) -> dict:
    return {"data": rules_service.global_rules_dict(db)}


@router.put("/global", response_model=Data[dict])
def put_global_rules(
    payload: GlobalRulesIn,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    rules_service.update_global_rules(
        db, payload.content, f"admin:{admin.username}", payload.version)
    return {"data": rules_service.global_rules_dict(db)}
