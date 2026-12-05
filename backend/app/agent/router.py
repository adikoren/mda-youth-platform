"""Scheduling-proposal API (docs/SCHEDULING_AGENT_PLAN.md, D-92, D-93). Same scope as the date's draft: the date's
managers and admins; other managers 403, everyone else 404 (D-85).

POST /days/{id}/proposals        the manager's explicit "Generate proposal"; queued, built by the worker
GET  /days/{id}/proposals        this date's proposals, newest first
GET  /proposals/{id}             one proposal, with names, pending choices and whether it is out of date
POST /proposals/{id}/choices     the manager's own selection for one contested shift (replaces the agent's)
POST /proposals/{id}/apply       additive, all or nothing, never publishes; 409 when anything changed
POST /proposals/{id}/discard"""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.access.dependencies import get_active_actor, now_dep
from app.agent import apply as apply_service
from app.agent.candidates import get_day_candidates, require_agent_access
from app.agent.fill import FINGERPRINT_TEXT, open_choices
from app.agent.models import ScheduleProposal
from app.agent.proposals import start_proposal
from app.core.db import get_db
from app.scheduling.service import get_day

router = APIRouter(prefix="/api/manage", tags=["agent"])


@router.get("/days/{day_id}/agent/candidates")
def day_candidates(day_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
                   now: datetime = Depends(now_dep)):
    """The Step 1 facts for this date (short ids only). For review and debugging."""
    return get_day_candidates(db, actor, day_id, now).payload


def proposal_out(db: Session, p: ScheduleProposal, detail: bool = True) -> dict:
    out = {"id": str(p.id), "kind": p.kind, "status": p.status, "created_at": p.created_at.isoformat(),
           "finished_at": p.finished_at.isoformat() if p.finished_at else None,
           "applied_at": p.applied_at.isoformat() if p.applied_at else None,
           "errors": (p.validation or {}).get("errors", []) if p.status == "failed" else []}
    if p.kind == "fill" and p.status == "ready" and p.payload:
        changed = apply_service.staleness(db, p)
        out["stale"] = bool(changed)
        out["changed"] = [{"part": c, "message": FINGERPRINT_TEXT[c]} for c in changed]
        out["open_choices"] = open_choices(p.payload)
        out["circumstances"] = p.manager_instructions
    if detail:
        out["proposal"] = p.payload
    return out


class GenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # This run's circumstances: information for the agent and the manager, never a rule or an approval.
    circumstances: str | None = Field(None, max_length=2000)


@router.post("/days/{day_id}/proposals", status_code=202)
def generate(day_id: uuid.UUID, body: GenerateIn | None = None, actor: Actor = Depends(get_active_actor),
             db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    """The explicit "Generate proposal" action. Nothing else creates proposals (R-17)."""
    p = start_proposal(db, actor, day_id, body.circumstances if body else None, now)
    return proposal_out(db, p, detail=False)


@router.get("/days/{day_id}/proposals")
def list_proposals(day_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db)):
    require_agent_access(actor, get_day(db, day_id))
    rows = db.scalars(select(ScheduleProposal).where(ScheduleProposal.activity_day_id == day_id)
                      .order_by(ScheduleProposal.created_at.desc()).limit(20))
    return {"items": [proposal_out(db, p, detail=False) for p in rows]}


@router.get("/proposals/{proposal_id}")
def get_one(proposal_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db)):
    return proposal_out(db, apply_service.get_proposal(db, actor, proposal_id))


class ChoiceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shift: str = Field(pattern="^(morning|evening)$")
    user_ids: list[uuid.UUID] = Field(max_length=50)


@router.post("/proposals/{proposal_id}/choices")
def choose(proposal_id: uuid.UUID, body: ChoiceIn, actor: Actor = Depends(get_active_actor),
           db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    p = apply_service.choose_for_proposal(db, actor, proposal_id, body.shift, body.user_ids, now)
    return proposal_out(db, p)


@router.post("/proposals/{proposal_id}/apply")
def apply(proposal_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
          now: datetime = Depends(now_dep)):
    return apply_service.apply_proposal(db, actor, proposal_id, now)


@router.post("/proposals/{proposal_id}/discard")
def discard(proposal_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
            now: datetime = Depends(now_dep)):
    return proposal_out(db, apply_service.discard_proposal(db, actor, proposal_id, now), detail=False)
