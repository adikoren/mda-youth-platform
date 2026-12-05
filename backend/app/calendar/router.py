"""GET /api/me/calendar (bounded month data) and GET /api/me/shifts (complete upcoming list).

Read-only. The subject is always the authenticated, active actor; no parameter selects another person.
"""
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.access.dependencies import get_active_actor, now_dep
from app.calendar import service
from app.calendar.schemas import CalendarOut, UpcomingOut
from app.core.db import get_db

router = APIRouter(prefix="/api/me", tags=["calendar"])


@router.get("/calendar", response_model=CalendarOut)
def calendar(from_: str | None = Query(None, alias="from"), to: str | None = Query(None),
             actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
             now: datetime = Depends(now_dep)):
    start, end = service.parse_range(from_, to, now)
    body = service.personal_calendar(db, actor, start, end, now)
    return {**body, "server_now": now, "from": start.isoformat(), "to": end.isoformat()}


@router.get("/shifts", response_model=UpcomingOut)
def upcoming(actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
             now: datetime = Depends(now_dep)):
    return {**service.upcoming_shifts(db, actor, now), "server_now": now}
