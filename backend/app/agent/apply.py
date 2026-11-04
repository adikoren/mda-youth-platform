"""Applying a proposal to the working draft (agent plan R-11): one transaction under the day lock, all or nothing.

The draft's seats and boarding order are replaced by the proposal's, through the same non-committing draft
services the board uses, so every hard rule runs again. If the draft or the live publication changed since the
proposal was built, the manager must confirm replacing those edits. Applying never publishes."""
import uuid
from datetime import datetime

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.agent.candidates import require_agent_access
from app.agent.models import ScheduleProposal
from app.audit.service import record
from app.core.errors import conflict, not_found
from app.days.models import ActivityDay
from app.scheduling.models import Assignment
from app.scheduling.pool import shift_pools
from app.scheduling.service import (
    _assign_locked,
    _begin_edit,
    _draft_slot,
    _seat_trainees_from_boarding,
    _set_boarding_locked,
    current_draft,
    day_shifts,
    lock_day,
)


def get_proposal(db: Session, actor: Actor, proposal_id: uuid.UUID) -> ScheduleProposal:
    proposal = db.get(ScheduleProposal, proposal_id)
    if proposal is None:
        raise not_found("proposal_not_found", "ההצעה לא נמצאה")
    require_agent_access(actor, db.get(ActivityDay, proposal.activity_day_id))
    return proposal


def draft_changed_since(db: Session, proposal: ScheduleProposal) -> bool:
    """True if the manager edited the draft, or a new version was published, after the proposal started."""
    day = db.get(ActivityDay, proposal.activity_day_id)
    if day.latest_published_version_id != proposal.base_published_version_id:
        return True
    draft = current_draft(db, day.id)
    if draft is None or draft.edit_count == 0:
        return False
    return (draft.id, draft.edit_count) != (proposal.draft_id_at_start, proposal.draft_edit_count_at_start)


def apply_proposal(db: Session, actor: Actor, proposal_id: uuid.UUID, replace_edits: bool, now: datetime) -> dict:
    proposal = get_proposal(db, actor, proposal_id)
    day = lock_day(db, proposal.activity_day_id)
    db.refresh(proposal, with_for_update=True)
    if proposal.status == "applied":
        raise conflict("proposal_applied", "ההצעה כבר הוחלה על הטיוטה")
    if proposal.status != "ready" or proposal.kind != "full":
        raise conflict("proposal_not_ready", "אפשר להחיל רק הצעה מוכנה")
    changed = draft_changed_since(db, proposal)
    if changed and not replace_edits:
        raise conflict("draft_changed", "הטיוטה השתנתה מאז שההצעה נבנתה. להחליף את השינויים בהצעה?")

    people = {k: uuid.UUID(v) for k, v in proposal.id_map["people"].items()}
    slot_keys = {k: uuid.UUID(v) for k, v in proposal.id_map["ambulances"].items()}
    shifts = {s.kind: s for s in day_shifts(db, day.id)}
    try:
        _, draft = _begin_edit(db, actor, day.id, now)
        # Only people still in the shift's pool: someone who withdrew since must not come back as manager-added.
        pools = shift_pools(db, day, list(shifts.values()))
        for ps in proposal.payload["shifts"]:
            pool = pools[shifts[ps["kind"]].id]
            for amb in ps["ambulances"]:
                for sid in amb["members"]:
                    if people[sid] not in pool:
                        raise conflict("candidate_left", "מתנדב/ת מההצעה כבר אינו/ה ברשימת המועמדים. יש לבנות הצעה חדשה")
        db.execute(delete(Assignment).where(Assignment.version_id == draft.id))
        db.flush()
        seats = 0
        for ps in proposal.payload["shifts"]:
            for amb in ps["ambulances"]:
                slot = _draft_slot(db, draft, slot_keys[amb["key"]])
                for sid in amb["members"]:
                    _assign_locked(db, actor, day, draft, slot, people[sid], now)
                    seats += 1
        boarding = [(people[e["id"]], shifts[e["shift"]].id) for e in proposal.payload.get("boarding_order", [])]
        _set_boarding_locked(db, day, draft, boarding)
        # D-88: trainee seats always follow the boarding order (the proposal's trainee seats are rebuilt from it).
        trainee_seats = _seat_trainees_from_boarding(db, actor, day, draft, now)
        proposal.status, proposal.applied_at, proposal.applied_by_id = "applied", now, actor.user_id
        record(db, actor_id=actor.user_id, action="proposal_apply", object_type="schedule_version",
               object_id=draft.id, now=now, meta={"proposal": str(proposal.id), "seats": seats,
                                                   "boarding": len(boarding),
                                                   "trainee_seats": trainee_seats, "replaced_edits": changed})
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"applied": True, "draft_id": str(draft.id), "edit_count": draft.edit_count}
