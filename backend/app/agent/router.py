"""Scheduling-proposal agent API (docs/SCHEDULING_AGENT_PLAN.md). Same scope as the date's draft."""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.access.dependencies import get_active_actor, now_dep
from app.agent.candidates import get_day_candidates
from app.core.db import get_db

router = APIRouter(prefix="/api/manage", tags=["agent"])


@router.get("/days/{day_id}/agent/candidates")
def day_candidates(day_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
                   now: datetime = Depends(now_dep)):
    """Exactly what the model would see for this date (short ids only). For review and debugging."""
    return get_day_candidates(db, actor, day_id, now).payload
