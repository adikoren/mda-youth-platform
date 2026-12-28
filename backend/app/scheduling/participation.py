"""Participation facts (D-97), the one reader shared by the volunteer card and the scheduling agent.

Long term (survives the 60-day purge):
  last confirmed participation = the later of
    - accounts.VolunteerParticipation.carried_date (dates folded in by the purge, or a manager's correction), and
    - the latest attended date in the retained confirmed attendance (scheduling.ShiftAttendance),
  where attendance recorded before the latest correction never counts, so a correction is not undone by a
  recalculation or by the purge. A published seat, a boarding-order place and a pending (unconfirmed) shift are
  never participation.

Last 60 days only (read from the retained schedule, gone after the purge):
  pending attendance, boarding-only places and late cancellations.

Trainee case counts (מספר מקרים) stay in the mentoring journal (app.mentoring.service.progress_for)."""
import uuid
from datetime import date, datetime

from sqlalchemy import and_, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.accounts.models import VolunteerParticipation as VP
from app.core.errors import bad_request, forbidden, not_found
from app.core.timeutil import local_today
from app.days.models import ActivityDay, Shift
from app.scheduling.liveness import live_assignment, live_boarding
from app.scheduling.models import (AmbulanceSlot, Assignment, AssignmentCancellation, BoardingEntry, ScheduleVersion,
                                   ShiftAttendance)


# ---------- last confirmed participation ----------

def _attended(db: Session, user_ids: set[uuid.UUID], shift_ids: list[uuid.UUID] | None = None):
    """(user, date, recorded_at) of retained attended rows."""
    q = (select(ShiftAttendance.user_id, ActivityDay.local_date, ShiftAttendance.recorded_at)
         .join(Shift, Shift.id == ShiftAttendance.shift_id)
         .join(ActivityDay, ActivityDay.id == Shift.activity_day_id)
         .where(ShiftAttendance.status == "attended"))
    if user_ids is not None:
        q = q.where(ShiftAttendance.user_id.in_(user_ids))
    if shift_ids is not None:
        q = q.where(ShiftAttendance.shift_id.in_(shift_ids))
    return db.execute(q).all()


def summaries(db: Session, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, VP]:
    if not user_ids:
        return {}
    return {r.user_id: r for r in db.scalars(select(VP).where(VP.user_id.in_(user_ids)))}


def _counts(r: VP | None, recorded_at: datetime) -> bool:
    """Attendance confirmed before the latest correction never counts: the correction wins."""
    return r is None or r.corrected_at is None or recorded_at > r.corrected_at


def last_confirmed(db: Session, user_ids: set[uuid.UUID], before: date | None = None) -> dict[uuid.UUID, date]:
    """Last confirmed participation per person (only people who have one). `before` limits to earlier dates."""
    if not user_ids:
        return {}
    rows = summaries(db, user_ids)
    out: dict[uuid.UUID, date] = {}
    for uid, r in rows.items():
        if r.carried_date is not None and (before is None or r.carried_date < before):
            out[uid] = r.carried_date
    for uid, d, recorded_at in _attended(db, user_ids):
        if not _counts(rows.get(uid), recorded_at) or (before is not None and d >= before):
            continue
        if uid not in out or d > out[uid]:
            out[uid] = d
    return out


def fold_attendance(db: Session, shift_ids: list[uuid.UUID], now: datetime) -> int:
    """Called by the purge, in its transaction, before the attendance rows are deleted: keeps each attendee's
    latest eligible date in the volunteer summary. Idempotent (GREATEST), and attendance recorded before a
    correction is skipped, so the purge never undoes a correction. Returns the number of people updated."""
    if not shift_ids:
        return 0
    attended = _attended(db, None, shift_ids)
    rows = summaries(db, {u for u, _, _ in attended})
    latest: dict[uuid.UUID, date] = {}
    for uid, d, recorded_at in attended:
        if _counts(rows.get(uid), recorded_at) and (uid not in latest or d > latest[uid]):
            latest[uid] = d
    for uid, d in latest.items():
        stmt = insert(VP).values(user_id=uid, carried_date=d, updated_at=now)
        db.execute(stmt.on_conflict_do_update(
            index_elements=["user_id"],
            set_={"carried_date": func.greatest(VP.carried_date, stmt.excluded.carried_date), "updated_at": now}))
    return len(latest)


# ---------- manual correction ----------

def can_correct(actor, home_weekday: int | None) -> bool:
    """Admin, or a day manager of the volunteer's home day (D-97)."""
    if not actor.is_active:
        return False
    return actor.is_admin or (home_weekday is not None and home_weekday in actor.managed_weekdays)


def correct(db: Session, actor, user_id: uuid.UUID, value: date | None, reason: str, now: datetime) -> dict:
    """A manager sets the last confirmed participation (or clears it) with a reason. Retained attendance recorded
    before this moment stops counting; attendance confirmed later can move the date forward again. An earlier
    date is not recovered by this: the audit log keeps what was set, by whom and when."""
    from app.accounts.models import User
    from app.audit.service import record
    from app.scheduling.pool import people
    if db.get(User, user_id) is None:
        raise not_found("profile_not_found", "הפרופיל לא נמצא")
    home = people(db, {user_id})[user_id].home_weekday
    if not can_correct(actor, home):
        raise forbidden("not_allowed", "רק מנהל/ת היום הקבוע של המתנדב/ת או אדמין יכולים לתקן")
    reason = (reason or "").strip()
    if not reason:
        raise bad_request("reason_required", "יש לכתוב סיבה לתיקון")
    if len(reason) > 300:
        raise bad_request("reason_too_long", "הסיבה ארוכה מדי (עד 300 תווים)")
    if value is not None and value > local_today(now):
        raise bad_request("future_date", "אי אפשר לקבוע תאריך עתידי")
    previous = last_confirmed(db, {user_id}).get(user_id)
    stmt = insert(VP).values(user_id=user_id, carried_date=value, corrected_at=now, corrected_by_id=actor.user_id,
                             correction_reason=reason, updated_at=now)
    db.execute(stmt.on_conflict_do_update(
        index_elements=["user_id"],
        set_={"carried_date": value, "corrected_at": now, "corrected_by_id": actor.user_id,
              "correction_reason": reason, "updated_at": now}))
    record(db, actor_id=actor.user_id, action="participation_correction", object_type="user", object_id=user_id,
           now=now, meta={"from": previous.isoformat() if previous else None,
                          "to": value.isoformat() if value else None})
    db.commit()
    return {"last_confirmed_participation": value.isoformat() if value else None}


# ---------- last 60 days (retained schedule only) ----------

def scheduled_rows(db: Session, user_ids: set[uuid.UUID] | None, before: date | None = None,
                   shift_ids: set[uuid.UUID] | None = None):
    """(user, shift, date, kind, role) on each retained date's latest published version: live seats in active
    ambulances, operating volunteers of active ambulances, then boarding-order places. A person appears once per
    shift (seat or operator wins over a boarding place)."""
    cond = [ActivityDay.latest_published_version_id.is_not(None), ScheduleVersion.purged_at.is_(None)]
    if before is not None:
        cond.append(ActivityDay.local_date < before)
    if shift_ids is not None:
        cond.append(Shift.id.in_(shift_ids))
    base = (select(ActivityDay.local_date, Shift.kind, Shift.id)
            .join(Shift, Shift.activity_day_id == ActivityDay.id)
            .join(ScheduleVersion, ScheduleVersion.id == ActivityDay.latest_published_version_id)
            .where(*cond))

    def who(col):
        return [col.in_(user_ids)] if user_ids is not None else []

    seats = db.execute(base.add_columns(Assignment.user_id)
                       .join(Assignment, and_(Assignment.version_id == ActivityDay.latest_published_version_id,
                                              Assignment.shift_id == Shift.id))
                       .join(AmbulanceSlot, and_(AmbulanceSlot.id == Assignment.slot_id,
                                                 AmbulanceSlot.status == "active"))
                       .where(*who(Assignment.user_id), live_assignment(Assignment))).all()
    operators = db.execute(base.add_columns(AmbulanceSlot.operator_user_id)
                           .join(AmbulanceSlot, and_(AmbulanceSlot.version_id == ActivityDay.latest_published_version_id,
                                                     AmbulanceSlot.shift_id == Shift.id,
                                                     AmbulanceSlot.status == "active"))
                           .where(AmbulanceSlot.operator_user_id.is_not(None),
                                  *who(AmbulanceSlot.operator_user_id))).all()
    boarding = db.execute(base.add_columns(BoardingEntry.user_id)
                          .join(BoardingEntry, and_(BoardingEntry.version_id == ActivityDay.latest_published_version_id,
                                                    BoardingEntry.shift_id == Shift.id))
                          .where(*who(BoardingEntry.user_id), live_boarding(BoardingEntry))).all()
    out, seen = [], set()
    for role, rows in (("seat", seats), ("operator", operators), ("boarding", boarding)):
        for d, kind, shift_id, uid in rows:
            if (uid, shift_id) not in seen:
                seen.add((uid, shift_id))
                out.append((uid, shift_id, d, kind, role))
    return out


def boarding_only(db: Session, user_ids: set[uuid.UUID], before: date | None = None,
                  limit: int = 5) -> dict[uuid.UUID, list[tuple[date, str]]]:
    """On the published boarding order with no seat that date. Not a shift, not attendance."""
    if not user_ids:
        return {}
    rows = scheduled_rows(db, user_ids, before)
    seated = {(u, d) for u, _, d, _, role in rows if role in ("seat", "operator")}
    out: dict[uuid.UUID, list[tuple[date, str]]] = {}
    for uid, _, d, kind, role in sorted(rows, key=lambda r: r[2], reverse=True):
        if role == "boarding" and (uid, d) not in seated and len(out.setdefault(uid, [])) < limit:
            out[uid].append((d, kind))
    return {u: v for u, v in out.items() if v}


def late_cancellations(db: Session, user_ids: set[uuid.UUID], before: date | None = None,
                       limit: int = 5) -> dict[uuid.UUID, list[tuple[date, str]]]:
    """The volunteer cancelled a published seat or boarding place (D-61), most recent first."""
    if not user_ids:
        return {}
    q = (select(AssignmentCancellation.user_id, ActivityDay.local_date, Shift.kind).distinct()
         .join(Shift, Shift.id == AssignmentCancellation.shift_id)
         .join(ActivityDay, ActivityDay.id == Shift.activity_day_id)
         .where(AssignmentCancellation.user_id.in_(user_ids)))
    if before is not None:
        q = q.where(ActivityDay.local_date < before)
    out: dict[uuid.UUID, list[tuple[date, str]]] = {}
    for uid, d, kind in sorted(db.execute(q).all(), key=lambda r: r[1], reverse=True):
        if len(out.setdefault(uid, [])) < limit:
            out[uid].append((d, kind))
    return out


def pending_attendance(db: Session, user_ids: set[uuid.UUID], now: datetime,
                       before: date | None = None) -> dict[uuid.UUID, int]:
    """Shifts that ended, where the person was on the published schedule and attendance is not confirmed yet.
    Pending is unknown: neither attended nor absent."""
    if not user_ids:
        return {}
    rows = scheduled_rows(db, user_ids, before)
    if not rows:
        return {}
    pending = set(db.scalars(select(Shift.id).where(Shift.id.in_({r[1] for r in rows}),
                                                     Shift.attendance_confirmed_at.is_(None), Shift.ends_at <= now)))
    out: dict[uuid.UUID, int] = {}
    for uid, shift_id, *_ in rows:
        if shift_id in pending:
            out[uid] = out.get(uid, 0) + 1
    return out
