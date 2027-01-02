"""Operational retention (D-64, extended by D-97): 60 days after a date's last shift ends, its operational rows are
deleted in one transaction, once per date (activity_days.retention_purged_at).

First, inside the same transaction, the approved minimal professional statistic is kept: each confirmed attendee's
date is folded into the volunteer summary (participation.fold_attendance; idempotent, never undoes a correction).

Deleted for the date: schedule versions' slots, assignments, cancellations and boarding entries; availability
attention; confirmed attendance rows; agent proposals and all their revisions (input snapshots, id maps,
explanations, circumstances and feedback) and the saved state of their review runs (LangGraph checkpoints, D-103); registrations and their choices, registration requests, waiting order,
invitations, manager-added participants and the date's double-shift approvals.

Kept: the date and its shifts (with the attendance confirmation stamp), the version headers (marked purged_at, so
the date keeps its publication link), the volunteer summary, mentoring cases, assessments, summaries, progress
corrections and personal notes, card notes and their shares, notifications, and the audit log.

Audit log: scheduling-related entries older than 60 days lose their object id and payload (which could rebuild
assignments or registrations); action, object type, actor and time stay. Other audit entries are unchanged."""
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from app.days.models import ActivityDay, Shift

RETENTION = timedelta(days=60)  # "two months" after the last shift of the date ends

# Audit actions whose payload or object id describes a schedule, registration or proposal of a date.
SCHEDULING_AUDIT_ACTIONS = (
    "draft_assign", "draft_move", "draft_unassign", "draft_boarding", "draft_slot_add", "draft_slot_capacity",
    "draft_slot_cancel", "draft_slot_restore", "draft_slot_operator", "participant_add", "participant_remove",
    "invite", "invitation_confirm", "queue_order", "attention_resolve", "publish", "volunteer_cancel",
    "registration_save", "registration_request", "registration_request_approved", "registration_request_rejected",
    "shift_exception_approve", "shift_exception_revoke", "proposal_start", "proposal_choose", "proposal_apply",
    "proposal_discard", "attendance_confirm",
)
PURGED_META = {"retention_purged": True}


def expired_day_ids(db: Session, now: datetime) -> list[uuid.UUID]:
    cutoff = now - RETENTION
    return list(db.scalars(
        select(ActivityDay.id)
        .join(Shift, Shift.activity_day_id == ActivityDay.id)
        .where(ActivityDay.retention_purged_at.is_(None))
        .group_by(ActivityDay.id)
        .having(func.max(Shift.ends_at) < cutoff)))


def strip_old_audit(db: Session, now: datetime) -> int:
    from app.audit.models import AuditEvent
    return db.execute(update(AuditEvent).where(
        AuditEvent.action.in_(SCHEDULING_AUDIT_ACTIONS), AuditEvent.created_at < now - RETENTION,
        or_(AuditEvent.object_id.is_not(None), AuditEvent.meta != PURGED_META),
    ).values(object_id=None, meta=PURGED_META)).rowcount


def purge_expired(db: Session, now: datetime) -> dict:
    """Idempotent: a date already purged is skipped, and the audit step only touches entries not yet stripped.
    The immutability trigger is bypassed only inside this transaction (set_config with is_local = true)."""
    from app.agent.models import ScheduleProposal
    from app.registration.models import (AvailabilityAttention, Invitation, ManagerAddedParticipant, QueueOrder,
                                         Registration, RegistrationChoice, RegistrationRequest)
    from app.scheduling.models import (AmbulanceSlot, Assignment, AssignmentCancellation, BoardingEntry,
                                       ScheduleVersion, ShiftAttendance, ShiftPairException)
    from app.scheduling.participation import fold_attendance

    out = {"days": 0, "versions": 0, "assignments": 0, "slots": 0, "cancellations": 0, "boarding": 0,
           "attention": 0, "attendance": 0, "attendance_unconfirmed_shifts": 0, "volunteers_updated": 0,
           "proposals": 0, "review_state_rows": 0, "registrations": 0, "registration_requests": 0, "queue": 0, "invitations": 0,
           "manager_added": 0, "exceptions": 0, "audit_stripped": 0}
    day_ids = expired_day_ids(db, now)
    if day_ids:
        db.execute(text("SELECT set_config('mda.purge', 'on', true)"))
        shift_ids = list(db.scalars(select(Shift.id).where(Shift.activity_day_id.in_(day_ids))))
        version_ids = list(db.scalars(select(ScheduleVersion.id).where(
            ScheduleVersion.activity_day_id.in_(day_ids), ScheduleVersion.purged_at.is_(None))))

        # 1. Keep the professional statistic before its source rows go. Unconfirmed shifts stay unknown.
        out["volunteers_updated"] = fold_attendance(db, shift_ids, now)
        out["attendance_unconfirmed_shifts"] = db.scalar(
            select(func.count()).select_from(Shift).join(ActivityDay, ActivityDay.id == Shift.activity_day_id)
            .where(Shift.id.in_(shift_ids), Shift.attendance_confirmed_at.is_(None),
                   ActivityDay.latest_published_version_id.is_not(None)))
        out["attendance"] = db.execute(delete(ShiftAttendance).where(ShiftAttendance.shift_id.in_(shift_ids))).rowcount

        # 2. Agent proposals and every revision of them (one statement, so the parent links go together), and the
        #    saved graph state of their review runs (D-103: the snapshots hold the model request and the comments).
        from app.agent.workflow import delete_threads
        threads = [t for t in db.scalars(select(ScheduleProposal.thread_id).where(
            ScheduleProposal.activity_day_id.in_(day_ids), ScheduleProposal.thread_id.is_not(None)).distinct())]
        out["review_state_rows"] = delete_threads(db, threads)
        out["proposals"] = db.execute(delete(ScheduleProposal).where(
            ScheduleProposal.activity_day_id.in_(day_ids))).rowcount

        # 3. The schedule itself.
        out["attention"] = db.execute(delete(AvailabilityAttention).where(or_(
            AvailabilityAttention.published_version_id.in_(version_ids),
            AvailabilityAttention.shift_id.in_(shift_ids)))).rowcount
        out["cancellations"] = db.execute(delete(AssignmentCancellation).where(
            AssignmentCancellation.version_id.in_(version_ids))).rowcount
        out["boarding"] = db.execute(delete(BoardingEntry).where(BoardingEntry.version_id.in_(version_ids))).rowcount
        out["assignments"] = db.execute(delete(Assignment).where(Assignment.version_id.in_(version_ids))).rowcount
        out["slots"] = db.execute(delete(AmbulanceSlot).where(AmbulanceSlot.version_id.in_(version_ids))).rowcount
        if version_ids:
            db.execute(update(ScheduleVersion).where(ScheduleVersion.id.in_(version_ids)).values(purged_at=now))
        out["versions"] = len(version_ids)

        # 4. Registration data of the date.
        reg_ids = select(Registration.id).where(Registration.activity_day_id.in_(day_ids))
        db.execute(delete(RegistrationChoice).where(or_(RegistrationChoice.registration_id.in_(reg_ids),
                                                        RegistrationChoice.shift_id.in_(shift_ids))))
        out["registrations"] = db.execute(delete(Registration).where(
            Registration.activity_day_id.in_(day_ids))).rowcount
        out["registration_requests"] = db.execute(delete(RegistrationRequest).where(
            RegistrationRequest.activity_day_id.in_(day_ids))).rowcount
        out["queue"] = db.execute(delete(QueueOrder).where(QueueOrder.shift_id.in_(shift_ids))).rowcount
        out["invitations"] = db.execute(delete(Invitation).where(Invitation.activity_day_id.in_(day_ids))).rowcount
        out["manager_added"] = db.execute(delete(ManagerAddedParticipant).where(
            ManagerAddedParticipant.shift_id.in_(shift_ids))).rowcount
        out["exceptions"] = db.execute(delete(ShiftPairException).where(
            ShiftPairException.activity_day_id.in_(day_ids))).rowcount

        db.execute(update(ActivityDay).where(ActivityDay.id.in_(day_ids)).values(retention_purged_at=now))
        out["days"] = len(day_ids)

    out["audit_stripped"] = strip_old_audit(db, now)
    if out["days"] or out["audit_stripped"]:
        db.commit()
    else:
        db.rollback()
    return out
