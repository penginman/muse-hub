"""Admin interaction card endpoints."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models import User
from app.realtime.hub import manager
from app.routes.deps import require_admin
from app.schemas.common import Data, Page
from app.schemas.interaction import InteractionOut, InteractionRespond, InteractionStatus
from app.services import interaction_service

router = APIRouter(prefix="/api/interactions", tags=["interactions"], dependencies=[Depends(require_admin)])


@router.get("", response_model=Data[Page[InteractionOut]])
def list_interactions(
    status: InteractionStatus | None = Query(default=None),
    channel_id: int | None = Query(default=None, gt=0),
    task_id: int | None = Query(default=None, gt=0),
    run_id: int | None = Query(default=None, gt=0),
    thread_id: int | None = Query(default=None, gt=0),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    """List pending or historical interaction cards (read-only; expiry is a background sweep)."""
    items, total = interaction_service.list_interactions(
        db, page, page_size, status, channel_id, task_id, run_id, thread_id,
    )
    cards = [InteractionOut.model_validate(interaction_service.interaction_to_dict(item)) for item in items]
    return {"data": {"items": cards, "total": total, "page": page, "page_size": page_size}}


@router.post("/{interaction_id}/respond", response_model=Data[InteractionOut])
async def respond_interaction(
    interaction_id: int,
    payload: InteractionRespond,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> dict:
    """Approve, reject or continue a pending card and notify subscribers."""
    interaction = interaction_service.respond_interaction(db, interaction_id, payload, user)
    data = InteractionOut.model_validate(interaction_service.interaction_to_dict(interaction))
    await manager.broadcast(
        interaction.channel_id,
        "interaction.resolved",
        {"interaction_id": interaction.id, "status": interaction.status, "action": payload.action,
         "agent_id": interaction.agent_id, "task_id": interaction.task_id,
         "run_id": interaction.run_id, "thread_id": interaction.thread_id,
         "decision_note": interaction.decision_note},
    )
    return {"data": data}
