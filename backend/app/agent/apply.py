"""Applying a proposal to the working draft (D-92, D-95, D-96): all or nothing, never publishes.

A fill proposal only adds seats to free places and appends trainees to the boarding order. A repair may also remove
invalid seats and boarding entries and move a mentor (the broader change), exactly as listed in its diff. Apply never
runs the D-88 rebuild: trainee seats are written as the proposal shows them (computed with the D-88 rule for free
places), so nobody is re-seated out of sight. An explicit boarding-order change by the manager still rebuilds under
D-88, as before.

Before writing, everything the proposal depended on is checked again under the day lock: the manager's scope, the
seats (so locked seats are exactly as they were), registrations and pools, ambulances, the boarding order, people's
level and status, and the exception approvals (the fingerprint, app/agent/fill.py). Any difference is a 409 for
review; nothing is written. Each new seat goes through the board's own rules (_assign_locked, including the
double-shift check), and one failure rolls back the whole apply. The published version is never touched: changes
reach volunteers only when the manager publishes (with the notifications of D-62)."""
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.agent.candidates import require_agent_access
from app.agent.fill import FINGERPRINT_TEXT, changed_parts, fingerprint, load_state
from app.agent.models import ScheduleProposal
from app.audit.service import record
from app.core.errors import AppError, conflict, not_found
from app.days.models import ActivityDay
from app.scheduling.models import Assignment, BoardingEntry
from app.scheduling.service import _assign_locked, _begin_edit, _draft_slot, _set_boarding_locked, lock_day

APPLICABLE = ("fill", "repair")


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
    if proposal.status == "superseded":
        raise conflict("proposal_superseded", "יש גרסה חדשה יותר של ההצעה. יש להחיל אותה")
    if proposal.kind not in APPLICABLE:
        raise conflict("proposal_retired", "סוג ההצעה הזה הוחלף. יש לבנות הצעה חדשה")
    if proposal.status != "ready":
        raise conflict("proposal_not_ready", "אפשר להחיל רק הצעה מוכנה")
    parts = staleness(db, proposal)
    if parts:
        raise stale_conflict(parts)

    changes = proposal.payload.get("changes", [])
    locked = {(lk["user_id"], lk.get("shift")) for lk in proposal.payload.get("locks") or [] if not lk.get("boarding")}
    for c in changes:
        if c["op"] in ("remove", "move") and (c["user_id"], c["shift"]) in locked:
            raise conflict("lock_violated", "ההצעה משנה שיבוץ נעול. יש לבנות הצעה חדשה")
    shift_ids = {s["kind"]: uuid.UUID(s["shift_id"]) for s in proposal.payload["shifts"]}
    counts = {"added": 0, "removed": 0, "moved": 0, "boarding_added": 0, "boarding_removed": 0}
    try:
        _, draft = _begin_edit(db, actor, day.id, now)

        def seat_of(c):
            return db.scalar(select(Assignment).where(Assignment.version_id == draft.id,
                                                      Assignment.shift_id == shift_ids[c["shift"]],
                                                      Assignment.user_id == uuid.UUID(c["user_id"])))

        for c in [c for c in changes if c["op"] == "remove"]:
            a = seat_of(c)
            if a is None:
                raise stale_conflict(["seats"])
            db.delete(a)
            counts["removed"] += 1
        db.flush()
        for c in [c for c in changes if c["op"] == "move"]:
            a = seat_of(c)
            target = _draft_slot(db, draft, uuid.UUID(c["to_slot_key"]))
            if a is None or target.shift_id != shift_ids[c["shift"]] or target.status != "active":
                raise stale_conflict(["seats"])
            a.slot_id = target.id
            counts["moved"] += 1
        removed = {c["user_id"] for c in changes if c["op"] == "boarding_remove"}
        added = sorted((c for c in changes if c["op"] == "boarding_add"), key=lambda c: c["position"])
        if removed or added:
            entries = [(e.user_id, e.shift_id) for e in db.scalars(
                select(BoardingEntry).where(BoardingEntry.version_id == draft.id).order_by(BoardingEntry.position))
                if str(e.user_id) not in removed]
            entries += [(uuid.UUID(c["user_id"]), shift_ids["evening"]) for c in added]
            # The boarding-order rules without the D-88 rebuild: the proposal's seats are written as shown.
            _set_boarding_locked(db, day, draft, entries)
            counts["boarding_added"], counts["boarding_removed"] = len(added), len(removed)
        for c in [c for c in changes if c["op"] == "add"]:
            slot = _draft_slot(db, draft, uuid.UUID(c["slot_key"]))
            if slot.shift_id != shift_ids[c["shift"]]:
                raise conflict("proposal_stale", "האמבולנס שייך כעת למשמרת אחרת. יש לבנות הצעה חדשה",
                               {"changed": ["ambulances"]})
            _assign_locked(db, actor, day, draft, slot, uuid.UUID(c["user_id"]), now)
            counts["added"] += 1
        proposal.status, proposal.applied_at, proposal.applied_by_id = "applied", now, actor.user_id
        record(db, actor_id=actor.user_id, action="proposal_apply", object_type="schedule_version",
               object_id=draft.id, now=now, meta={"proposal": str(proposal.id), "kind": proposal.kind,
                                                   "seats": counts["added"], **counts})
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"applied": True, "seats_added": counts["added"], **counts, "draft_id": str(draft.id),
            "edit_count": draft.edit_count}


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
