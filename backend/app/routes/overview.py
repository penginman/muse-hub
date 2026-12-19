"""Admin-only endpoints for the global command deck (overview page)."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User
from app.routes.deps import require_admin
from app.schemas.common import Data
from app.schemas.overview import OverviewOut
from app.services import overview_service, rules_service


class GlobalRulesIn(BaseModel):
    content: str
    version: int | None = None


router = APIRouter(
    prefix="/api/overview",
    tags=["overview"],
    dependencies=[Depends(require_admin)],
)


@router.get("", response_model=Data[OverviewOut])
def get_overview(db: Session = Depends(get_db)) -> dict:
    """Return one read-only snapshot for the overview page."""
    return {"data": overview_service.get_overview(db)}


@router.get("/global-rules", response_model=Data[dict])
def get_global_rules(db: Session = Depends(get_db)) -> dict:
    """Global-rules editor payload: editable layer 2 + read-only baseline.

    data: {content, updated_by, updated_at, system_baseline,
    fingerprints: {system, global, project}, max_length}
    """
    return {"data": rules_service.global_rules_dict(db)}


@router.put("/global-rules", response_model=Data[dict])
def put_global_rules(
    payload: GlobalRulesIn,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    """Admin replaces the global layer; empty/oversized content is a 422."""
    rules_service.update_global_rules(
        db, payload.content, f"admin:{admin.username}", payload.version)
    return {"data": rules_service.global_rules_dict(db)}
