"""Scheduling-proposal API (docs/SCHEDULING_AGENT_PLAN.md, D-92, D-93, D-95, D-96). Same scope as the date's draft:
the date's managers and admins; other managers 403, everyone else 404 (D-85).

POST /days/{id}/proposals        "Generate proposal" (free places only); queued, built by the worker
POST /days/{id}/repairs          "Repair" (may change existing seats within the scope); queued, built by the worker
GET  /days/{id}/proposals        this date's proposals and versions, newest first
GET  /proposals/{id}             one version: names, explanations (redacted for this viewer), diff, staleness
GET  /proposals/{id}/diff        what changed against the previous version
POST /proposals/{id}/revise      a new version from feedback (this run only) and locks; the old one is superseded
POST /proposals/{id}/choices     the manager's own selection for one shift, as a new version
POST /proposals/{id}/apply       all or nothing, revalidated, never publishes; 409 when anything changed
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
from app.agent.explain import AGENT_CODES, RULE_CODES, redact_for_viewer
from app.agent.fill import FINGERPRINT_TEXT, open_choices
from app.agent.models import ScheduleProposal
from app.agent.proposals import choose_version, revise, start_proposal
from app.core.db import get_db
from app.scheduling.service import get_day

router = APIRouter(prefix="/api/manage", tags=["agent"])


@router.get("/days/{day_id}/agent/candidates")
def day_candidates(day_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
                   now: datetime = Depends(now_dep)):
    """The Step 1 facts for this date (short ids only). For review and debugging."""
    return get_day_candidates(db, actor, day_id, now).payload


def _change_key(c: dict) -> tuple:
    return (c["op"], c["user_id"], c["shift"], c.get("slot_key"), c.get("from_slot_key"), c.get("to_slot_key"))


def version_diff(parent: dict | None, child: dict | None) -> dict:
    a = {_change_key(c): c for c in (parent or {}).get("changes", [])}
    b = {_change_key(c): c for c in (child or {}).get("changes", [])}
    return {"added": [b[k] for k in b if k not in a], "removed": [a[k] for k in a if k not in b],
            "boarding_before": (parent or {}).get("boarding_after", []),
            "boarding_after": (child or {}).get("boarding_after", [])}


def proposal_out(db: Session, p: ScheduleProposal, actor: Actor | None = None, now: datetime | None = None,
                 detail: bool = True) -> dict:
    out = {"id": str(p.id), "kind": p.kind, "status": p.status, "created_at": p.created_at.isoformat(),
           "finished_at": p.finished_at.isoformat() if p.finished_at else None,
           "applied_at": p.applied_at.isoformat() if p.applied_at else None,
           "revision": p.revision, "parent_id": str(p.parent_id) if p.parent_id else None,
           "circumstances": p.manager_instructions, "feedback": p.feedback, "locks": p.locks or [],
           "errors": (p.validation or {}).get("errors", []) if p.status == "failed" else []}
    if p.kind in ("fill", "repair") and p.status == "ready" and p.payload:
        changed = apply_service.staleness(db, p)
        out["stale"] = bool(changed)
        out["changed"] = [{"part": c, "message": FINGERPRINT_TEXT[c]} for c in changed]
        out["open_choices"] = open_choices(p.payload)
    if detail and p.payload is not None:
        payload = dict(p.payload)
        if actor is not None and payload.get("explanations"):
            from app.cards.service import can_read_guidance
            cache: dict[str, bool] = {}

            def may(uid: str) -> bool:
                if uid not in cache:
                    cache[uid] = can_read_guidance(db, actor, uuid.UUID(uid), now)
                return cache[uid]

            payload["explanations"] = redact_for_viewer(payload["explanations"], may)
        out["proposal"] = payload
        out["reason_labels"] = {**RULE_CODES, **AGENT_CODES}
        if p.parent_id:
            parent = db.get(ScheduleProposal, p.parent_id)
            out["diff_from_parent"] = version_diff(parent.payload if parent else None, p.payload)
    elif detail:
        out["proposal"] = None
    return out


class GenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # This run's circumstances: information for the agent and the manager, never a rule or an approval.
    circumstances: str | None = Field(None, max_length=2000)


class LockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: uuid.UUID
    shift: str = Field(pattern="^(morning|evening)$")
    slot_key: uuid.UUID | None = None
    boarding: bool = False


class RepairIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    circumstances: str | None = Field(None, max_length=2000)
    shifts: list[str] | None = Field(None, max_length=2)
    user_ids: list[uuid.UUID] | None = Field(None, max_length=50)
    locks: list[LockIn] = Field(default_factory=list, max_length=100)


class ReviseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feedback: str | None = Field(None, max_length=2000)
    locks: list[LockIn] = Field(default_factory=list, max_length=100)


def _locks(items: list[LockIn]) -> list[dict]:
    return [{"user_id": str(x.user_id), "shift": x.shift, **({"slot_key": str(x.slot_key)} if x.slot_key else {}),
             **({"boarding": True} if x.boarding else {})} for x in items]


@router.post("/days/{day_id}/proposals", status_code=202)
def generate(day_id: uuid.UUID, body: GenerateIn | None = None, actor: Actor = Depends(get_active_actor),
             db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    """The explicit "Generate proposal" action. Nothing else creates proposals (R-17)."""
    p = start_proposal(db, actor, day_id, body.circumstances if body else None, now)
    return proposal_out(db, p, detail=False)


@router.post("/days/{day_id}/repairs", status_code=202)
def repair(day_id: uuid.UUID, body: RepairIn, actor: Actor = Depends(get_active_actor),
           db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    """The explicit "Repair" action: may propose changes to existing seats within the scope; applies nothing."""
    from app.core.errors import bad_request
    if body.shifts and any(k not in ("morning", "evening") for k in body.shifts):
        raise bad_request("repair_scope", "אפשר לתקן משמרת בוקר או ערב")
    scope = {"shifts": body.shifts or [], "user_ids": [str(u) for u in body.user_ids or []]}
    p = start_proposal(db, actor, day_id, body.circumstances, now, kind="repair", locks=_locks(body.locks), scope=scope)
    return proposal_out(db, p, detail=False)


@router.get("/days/{day_id}/proposals")
def list_proposals(day_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db)):
    require_agent_access(actor, get_day(db, day_id))
    rows = db.scalars(select(ScheduleProposal).where(ScheduleProposal.activity_day_id == day_id)
                      .order_by(ScheduleProposal.created_at.desc()).limit(30))
    return {"items": [proposal_out(db, p, detail=False) for p in rows]}


@router.get("/proposals/{proposal_id}")
def get_one(proposal_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
            now: datetime = Depends(now_dep)):
    return proposal_out(db, apply_service.get_proposal(db, actor, proposal_id), actor, now)


@router.get("/proposals/{proposal_id}/diff")
def diff(proposal_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db)):
    p = apply_service.get_proposal(db, actor, proposal_id)
    parent = db.get(ScheduleProposal, p.parent_id) if p.parent_id else None
    return {"id": str(p.id), "parent_id": str(parent.id) if parent else None,
            **version_diff(parent.payload if parent else None, p.payload)}


@router.post("/proposals/{proposal_id}/revise", status_code=202)
def revise_one(proposal_id: uuid.UUID, body: ReviseIn, actor: Actor = Depends(get_active_actor),
               db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    return proposal_out(db, revise(db, actor, proposal_id, body.feedback, _locks(body.locks), now), detail=False)


class ChoiceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shift: str = Field(pattern="^(morning|evening)$")
    user_ids: list[uuid.UUID] = Field(max_length=50)


@router.post("/proposals/{proposal_id}/choices")
def choose(proposal_id: uuid.UUID, body: ChoiceIn, actor: Actor = Depends(get_active_actor),
           db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    p = choose_version(db, actor, proposal_id, body.shift, body.user_ids, now)
    return proposal_out(db, p, actor, now)


@router.post("/proposals/{proposal_id}/apply")
def apply(proposal_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
          now: datetime = Depends(now_dep)):
    return apply_service.apply_proposal(db, actor, proposal_id, now)


@router.post("/proposals/{proposal_id}/discard")
def discard(proposal_id: uuid.UUID, actor: Actor = Depends(get_active_actor), db: Session = Depends(get_db),
            now: datetime = Depends(now_dep)):
    return proposal_out(db, apply_service.discard_proposal(db, actor, proposal_id, now), detail=False)
