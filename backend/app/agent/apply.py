"""Applying a fill proposal to the working draft (D-92): additive, all or nothing, never publishes.

Apply only adds the proposal's placements (fills and the manager's choices) to free places. It never deletes or
moves a seat, never touches the boarding order, and never triggers the D-88 boarding-order rebuild, so existing
trainee seats stay where they are. (An explicit boarding-order change by the manager still rebuilds trainee seats
under D-88, as before.)

Before writing, everything the proposal depended on is checked again under the day lock: the manager's scope,
the seats, registrations and pools, ambulances, the boarding order, people's level and status, and the exception
approvals (the fingerprint, app/agent/fill.py). Any difference is a 409 for review; nothing is written. Each seat
then goes through the board's own rules (_assign_locked, including the double-shift check), and one failure
rolls back the whole apply."""
import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.access.context import Actor
from app.agent.candidates import require_agent_access
from app.agent.fill import FINGERPRINT_TEXT, changed_parts, fingerprint, load_state, pending_choices
from app.agent.models import ScheduleProposal
from app.audit.service import record
from app.core.errors import AppError, conflict, not_found
from app.days.models import ActivityDay
from app.scheduling.service import _assign_locked, _begin_edit, _draft_slot, lock_day


def get_proposal(db: Session, actor: Actor, proposal_id: uuid.UUID) -> ScheduleProposal:
    proposal = db.get(ScheduleProposal, proposal_id)
    if proposal is None:
        raise not_found("proposal_not_found", "ההצעה לא נמצאה")
    require_agent_access(actor, db.get(ActivityDay, proposal.activity_day_id))
    return proposal


def staleness(db: Session, proposal: ScheduleProposal) -> list[str]:
    """The parts of the date that changed since the proposal was built (empty = still current)."""
    day = db.get(ActivityDay, proposal.activity_day_id)
    return changed_parts(proposal.fingerprint, fingerprint(load_state(db, day)))


def stale_conflict(parts: list[str]) -> AppError:
    names = ", ".join(FINGERPRINT_TEXT[p] for p in parts)
    return conflict("proposal_stale", f"הנתונים השתנו מאז שההצעה נבנתה ({names}). יש לבנות הצעה חדשה ולבדוק אותה",
                    {"changed": parts})


def apply_proposal(db: Session, actor: Actor, proposal_id: uuid.UUID, now: datetime) -> dict:
    proposal = get_proposal(db, actor, proposal_id)
    day = lock_day(db, proposal.activity_day_id)
    require_agent_access(actor, day)  # permissions are checked again under the lock
    db.refresh(proposal, with_for_update=True)
    if proposal.status == "applied":
        raise conflict("proposal_applied", "ההצעה כבר הוחלה על הטיוטה")
    if proposal.kind != "fill":
        raise conflict("proposal_retired", "סוג ההצעה הזה הוחלף. יש לבנות הצעה חדשה")
    if proposal.status != "ready":
        raise conflict("proposal_not_ready", "אפשר להחיל רק הצעה מוכנה")
    pending = pending_choices(proposal.payload)
    if pending:
        raise conflict("choices_pending", "יש לבחור מתנדבים למקומות שיש עליהם תחרות לפני ההחלה", {"shifts": pending})
    parts = staleness(db, proposal)
    if parts:
        raise stale_conflict(parts)

    placements = [(s["shift_id"], p) for s in proposal.payload["shifts"] for p in s["placements"]]
    seats = 0
    try:
        _, draft = _begin_edit(db, actor, day.id, now)
        for shift_id, p in placements:
            slot = _draft_slot(db, draft, uuid.UUID(p["slot_key"]))
            if str(slot.shift_id) != shift_id:
                raise conflict("proposal_stale", "האמבולנס שייך כעת למשמרת אחרת. יש לבנות הצעה חדשה", {"changed": ["ambulances"]})
            _assign_locked(db, actor, day, draft, slot, uuid.UUID(p["user_id"]), now)
            seats += 1
        proposal.status, proposal.applied_at, proposal.applied_by_id = "applied", now, actor.user_id
        record(db, actor_id=actor.user_id, action="proposal_apply", object_type="schedule_version",
               object_id=draft.id, now=now, meta={"proposal": str(proposal.id), "seats": seats})
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"applied": True, "seats_added": seats, "draft_id": str(draft.id), "edit_count": draft.edit_count}


def discard_proposal(db: Session, actor: Actor, proposal_id: uuid.UUID, now: datetime) -> ScheduleProposal:
    proposal = get_proposal(db, actor, proposal_id)
    if proposal.status == "applied":
        raise conflict("proposal_applied", "ההצעה כבר הוחלה על הטיוטה")
    if proposal.status != "discarded":
        proposal.status, proposal.finished_at = "discarded", proposal.finished_at or now
        record(db, actor_id=actor.user_id, action="proposal_discard", object_type="activity_day",
               object_id=proposal.activity_day_id, now=now, meta={"proposal": str(proposal.id)})
        db.commit()
    return proposal


def choose_for_proposal(db: Session, actor: Actor, proposal_id: uuid.UUID, kind: str, user_ids: list[uuid.UUID],
                        now: datetime) -> ScheduleProposal:
    """The manager's selection for one contested shift (D-92). Stored on the proposal; nothing is written to the
    draft until apply."""
    from sqlalchemy.orm.attributes import flag_modified

    from app.agent.fill import choose
    proposal = get_proposal(db, actor, proposal_id)
    day = lock_day(db, proposal.activity_day_id)
    db.refresh(proposal, with_for_update=True)
    if proposal.kind != "fill" or proposal.status != "ready":
        raise conflict("proposal_not_ready", "אפשר לבחור רק בהצעה מוכנה שעוד לא הוחלה")
    proposal.payload = choose(db, proposal.payload, day, kind, user_ids)
    flag_modified(proposal, "payload")
    proposal.validation = {**(proposal.validation or {}), "warnings": proposal.payload["warnings"],
                           "pending_choices": pending_choices(proposal.payload)}
    flag_modified(proposal, "validation")
    record(db, actor_id=actor.user_id, action="proposal_choose", object_type="activity_day", object_id=day.id,
           now=now, meta={"proposal": str(proposal.id), "shift": kind, "chosen": len(user_ids)})
    db.commit()
    return proposal
