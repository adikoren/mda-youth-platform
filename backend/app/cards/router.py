"""Volunteer-card notes API (D-94). Access rules live in app.cards.service.

GET  /api/people/{id}/card                notes, shares and mentor feedback this reader may see
GET  /api/people/{id}/card/share-targets  the current Saturday managers and upcoming Saturdays
POST /api/people/{id}/card/notes          a guidance or sensitive note (a sensitive note may carry a separate guidance)
PUT  /api/card-notes/{id}                 edit (optimistic version)
POST /api/card-notes/{id}/archive
POST /api/card-notes/{id}/shares          share a sensitive note or an excerpt with the Saturday manager
POST /api/card-note-shares/{id}/revoke"""
import uuid
from datetime import date, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.access.dependencies import get_active_actor, now_dep
from app.cards import service
from app.core.db import get_db

router = APIRouter(prefix="/api", tags=["cards"])


class GuidanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(max_length=4000)
    valid_from: date | None = None
    valid_until: date | None = None


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(pattern="^(guidance|sensitive)$")
    content: str = Field(max_length=4000)
    valid_from: date | None = None
    valid_until: date | None = None
    # From the sensitive-note form: a practical instruction for scheduling, stored as its own guidance note.
    scheduling_guidance: GuidanceIn | None = None


class NoteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int
    content: str | None = Field(None, max_length=4000)
    valid_from: date | None = None
    valid_until: date | None = None
    clear_dates: bool = False


class ShareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shared_with_id: uuid.UUID
    excerpt: str | None = Field(None, max_length=4000)
    activity_day_id: uuid.UUID | None = None   # one Saturday
    starts_on: date | None = None              # or a period
    ends_on: date | None = None


@router.get("/people/{user_id}/card")
def card(user_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
         now: datetime = Depends(now_dep)):
    return service.card_view(db, actor, user_id, now)


@router.get("/people/{user_id}/card/share-targets")
def share_targets(user_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
                  now: datetime = Depends(now_dep)):
    from app.core.timeutil import local_today
    items = service.saturday_managers(db, actor, user_id, now)
    saturdays = [{"id": str(d.id), "date": d.local_date.isoformat()}
                 for d in service._upcoming_saturdays(db, local_today(now))]
    return {"items": items, "saturdays": saturdays}


@router.post("/people/{user_id}/card/notes", status_code=201)
def create(user_id: uuid.UUID, body: NoteIn, actor: Actor = Depends(get_active_actor),
           db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    notes = service.create_note(db, actor, user_id, body.kind, body.content, body.valid_from, body.valid_until,
                                body.scheduling_guidance.model_dump() if body.scheduling_guidance else None, now)
    return {"ids": [str(n.id) for n in notes]}


@router.put("/card-notes/{note_id}")
def update(note_id: uuid.UUID, body: NoteUpdate, actor: Actor = Depends(get_active_actor),
           db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    n = service.update_note(db, actor, note_id, body.version, body.content, body.valid_from, body.valid_until,
                            body.clear_dates, now)
    return {"id": str(n.id), "version": n.version}


@router.post("/card-notes/{note_id}/archive")
def archive(note_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
            now: datetime = Depends(now_dep)):
    service.archive_note(db, actor, note_id, now)
    return {"ok": True}


@router.post("/card-notes/{note_id}/shares", status_code=201)
def share(note_id: uuid.UUID, body: ShareIn, actor: Actor = Depends(get_active_actor),
          db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    s = service.share_note(db, actor, note_id, body.shared_with_id, body.excerpt, body.activity_day_id,
                           body.starts_on, body.ends_on, now)
    return {"id": str(s.id), "ends_at": s.ends_at.isoformat()}


@router.post("/card-note-shares/{share_id}/revoke")
def revoke(share_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
           now: datetime = Depends(now_dep)):
    service.revoke_share(db, actor, share_id, now)
    return {"ok": True}
