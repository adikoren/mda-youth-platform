"""Attendance confirmation (D-97). After a shift ends, the date's manager (the day manager; the Saturday manager on
Saturday; admin as the audited override) reviews the people on the published schedule, marks exceptions
(no-shows, replacements) and confirms everyone in one action.

- The published schedule is the starting point of the review, never attendance by itself. A shift with no
  confirmation is pending: not attended, not absent.
- Only confirmed attended rows feed the last confirmed participation (app.scheduling.participation).
- The confirmation lists every person: everyone on the current published schedule, plus everyone already recorded
  as scheduled (so a later republication can never silently drop or rewrite a confirmed person). People not on
  the schedule may be added only as attending replacements.
- A repeated identical confirmation changes nothing (no revision, no audit, no recorded_at change). A changed one
  needs the revision the manager saw; each row's recorded_at moves only when that row changes.
- Confirmation is possible until the date's schedule is purged (60 days, D-64). Then nothing is inferred."""
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.access.policies import manages_day, require_manage_day
from app.accounts.models import User
from app.audit.service import record
from app.core.errors import bad_request, conflict, not_found
from app.core.timeutil import local_today, local_weekday
from app.days.models import ActivityDay, Shift
from app.scheduling.models import ScheduleVersion, ShiftAttendance
from app.scheduling.participation import scheduled_rows
from app.scheduling.pool import people
from app.scheduling.retention import RETENTION

ROLE_ORDER = {"operator": 0, "seat": 1, "boarding": 2}


def _shift_and_day(db: Session, shift_id: uuid.UUID, lock: bool = False) -> tuple[Shift, ActivityDay]:
    q = select(Shift).where(Shift.id == shift_id)
    shift = db.scalar(q.with_for_update() if lock else q)
    if shift is None:
        raise not_found("shift_not_found", "המשמרת לא נמצאה")
    return shift, db.get(ActivityDay, shift.activity_day_id)


def purge_at(db: Session, day_id: uuid.UUID) -> datetime | None:
    last_end = db.scalar(select(func.max(Shift.ends_at)).where(Shift.activity_day_id == day_id))
    return last_end + RETENTION if last_end else None


def _state(db: Session, shift: Shift, day: ActivityDay, now: datetime) -> str:
    if now < shift.ends_at:
        return "not_ended"
    version = db.get(ScheduleVersion, day.latest_published_version_id) if day.latest_published_version_id else None
    if version is None:
        return "not_published"
    if version.purged_at is not None:
        return "purged"
    return "confirmed" if shift.attendance_confirmed_at is not None else "pending"


def _scheduled(db: Session, shift: Shift) -> dict[uuid.UUID, str]:
    return {uid: role for uid, _, _, _, role in scheduled_rows(db, None, shift_ids={shift.id})}


def review(db: Session, actor: Actor, shift_id: uuid.UUID, now: datetime) -> dict:
    shift, day = _shift_and_day(db, shift_id)
    require_manage_day(actor, day)
    state = _state(db, shift, day, now)
    scheduled = _scheduled(db, shift) if state in ("pending", "confirmed") else {}
    rows = {r.user_id: r for r in db.scalars(select(ShiftAttendance).where(ShiftAttendance.shift_id == shift.id))}
    info = people(db, set(scheduled) | set(rows) | {r.replaces_user_id for r in rows.values() if r.replaces_user_id})
    confirmer = db.get(User, shift.attendance_confirmed_by_id) if shift.attendance_confirmed_by_id else None

    def person(uid):
        p = info.get(uid)
        return {"user_id": str(uid), "full_name": p.full_name if p else "", "level": p.level if p else None}

    listed = []
    for uid in sorted(set(scheduled) | {u for u, r in rows.items() if r.scheduled},
                      key=lambda u: (ROLE_ORDER.get(scheduled.get(u), 3), info[u].full_name if u in info else "")):
        r = rows.get(uid)
        listed.append({**person(uid), "role": scheduled.get(uid),
                       "status": r.status if r else None,
                       # Recorded at confirmation but no longer on the published schedule (a later republication).
                       "removed_since_confirmation": r is not None and uid not in scheduled,
                       # On the published schedule now but not part of the confirmation yet.
                       "added_since_confirmation": state == "confirmed" and r is None})
    replacements = [{**person(uid), "replaces_user_id": str(r.replaces_user_id) if r.replaces_user_id else None}
                    for uid, r in rows.items() if not r.scheduled]
    until = purge_at(db, day.id)
    return {"shift": {"id": str(shift.id), "kind": shift.kind, "date": day.local_date.isoformat(),
                      "day_id": str(day.id), "ends_at": shift.ends_at.isoformat()},
            "state": state, "revision": shift.attendance_revision,
            "confirmed_at": shift.attendance_confirmed_at.isoformat() if shift.attendance_confirmed_at else None,
            "confirmed_by": confirmer.full_name if confirmer else None,
            "purge_at": until.isoformat() if until else None,
            "scheduled": listed, "replacements": replacements}


def confirm(db: Session, actor: Actor, shift_id: uuid.UUID, entries: list[dict], expected_revision: int,
            now: datetime) -> dict:
    """entries: [{user_id, status: attended|absent, replaces_user_id?}] for every listed person (see module doc)."""
    shift, day = _shift_and_day(db, shift_id, lock=True)
    require_manage_day(actor, day)
    state = _state(db, shift, day, now)
    if state == "not_ended":
        raise conflict("shift_not_ended", "אפשר לאשר נוכחות רק אחרי סיום המשמרת")
    if state == "not_published":
        raise conflict("not_published", "אין סידור מפורסם למשמרת זו")
    if state == "purged":
        raise conflict("attendance_expired", "הסידור של התאריך נמחק (60 יום). אי אפשר לאשר נוכחות בדיעבד")

    scheduled = _scheduled(db, shift)
    rows = {r.user_id: r for r in db.scalars(select(ShiftAttendance).where(ShiftAttendance.shift_id == shift.id))}
    was_scheduled = set(scheduled) | {u for u, r in rows.items() if r.scheduled}

    wanted: dict[uuid.UUID, tuple[str, uuid.UUID | None]] = {}
    for e in entries:
        try:
            uid = uuid.UUID(str(e["user_id"]))
            rep = uuid.UUID(str(e["replaces_user_id"])) if e.get("replaces_user_id") else None
        except (KeyError, ValueError):
            raise bad_request("bad_entry", "רשומת נוכחות לא תקינה")
        status = e.get("status")
        if status not in ("attended", "absent"):
            raise bad_request("bad_status", "סטטוס נוכחות לא תקין")
        if uid in wanted:
            raise bad_request("duplicate_person", "אותו אדם מופיע פעמיים")
        wanted[uid] = (status, rep)
    missing = was_scheduled - set(wanted)
    if missing:
        raise bad_request("attendance_incomplete", f"יש לסמן נוכחות לכל המשובצים (חסרים {len(missing)})")
    newcomers = set(wanted) - was_scheduled
    if newcomers:
        info = people(db, newcomers)
        active = set(db.scalars(select(User.id).where(User.id.in_(newcomers), User.status == "active")))
        for uid in newcomers:
            status, rep = wanted[uid]
            if status != "attended":
                raise bad_request("replacement_absent", "מחליף/ה שלא היה/תה בסידור נרשם/ת רק כנוכח/ת")
            if uid not in active or uid not in info or info[uid].level is None:
                raise bad_request("not_a_volunteer", "אפשר להוסיף רק מתנדב/ת פעיל/ה")
            if rep is not None and (rep not in was_scheduled or wanted.get(rep, ("",))[0] != "absent"):
                raise bad_request("bad_replacement", "אפשר להחליף רק מישהו מהסידור שסומן כלא הגיע")
    for uid in was_scheduled:
        if wanted[uid][1] is not None:
            raise bad_request("bad_replacement", "רק מי שלא היה בסידור יכול להיות מחליף")

    # What would change.
    changes = []
    for uid, (status, rep) in wanted.items():
        r = rows.get(uid)
        if r is None or r.status != status or r.replaces_user_id != rep:
            changes.append(uid)
    removed = [uid for uid in rows if uid not in wanted]  # only replacements can be removed (checked above)
    if shift.attendance_confirmed_at is not None and not changes and not removed:
        db.rollback()
        return {"changed": False, **review(db, actor, shift.id, now)}  # a repeated confirmation: nothing to do
    if expected_revision != shift.attendance_revision:
        raise conflict("stale_attendance", "הנוכחות עודכנה בינתיים. יש לרענן ולבדוק שוב",
                       {"revision": shift.attendance_revision})

    for uid in removed:
        db.delete(rows[uid])
    for uid in changes:
        status, rep = wanted[uid]
        r = rows.get(uid)
        if r is None:
            db.add(ShiftAttendance(shift_id=shift.id, user_id=uid, status=status, scheduled=uid in was_scheduled,
                                   replaces_user_id=rep, recorded_by_id=actor.user_id, recorded_at=now))
        else:
            r.status, r.replaces_user_id, r.recorded_by_id, r.recorded_at = status, rep, actor.user_id, now
    first = shift.attendance_confirmed_at is None
    shift.attendance_confirmed_at, shift.attendance_confirmed_by_id = now, actor.user_id
    shift.attendance_revision += 1
    counts = {"attended": sum(1 for s, _ in wanted.values() if s == "attended"),
              "absent": sum(1 for s, _ in wanted.values() if s == "absent"),
              "replacements": len(newcomers)}
    record(db, actor_id=actor.user_id, action="attendance_confirm", object_type="shift", object_id=shift.id, now=now,
           meta={"revision": shift.attendance_revision, "first": first, "changed": [str(u) for u in changes],
                 "removed": [str(u) for u in removed], **counts})
    db.commit()
    return {"changed": True, **review(db, actor, shift.id, now)}


def pending_for(db: Session, actor: Actor, now: datetime) -> list[dict]:
    """Ended shifts of dates the actor manages, with people on the published schedule and no confirmation yet,
    oldest first, with the date the schedule (and the chance to confirm) is purged."""
    q = (select(Shift, ActivityDay)
         .join(ActivityDay, ActivityDay.id == Shift.activity_day_id)
         .join(ScheduleVersion, ScheduleVersion.id == ActivityDay.latest_published_version_id)
         .where(Shift.ends_at <= now, Shift.attendance_confirmed_at.is_(None), ScheduleVersion.purged_at.is_(None),
                ActivityDay.local_date >= local_today(now) - RETENTION - timedelta(days=2))
         .order_by(ActivityDay.local_date, Shift.starts_at))
    out = []
    for shift, day in db.execute(q).all():
        if not manages_day(actor, day):
            continue
        n = len(_scheduled(db, shift))
        if n == 0:
            continue
        until = purge_at(db, day.id)
        out.append({"shift_id": str(shift.id), "day_id": str(day.id), "date": day.local_date.isoformat(),
                    "weekday": local_weekday(day.local_date), "kind": shift.kind, "scheduled": n,
                    "purge_at": until.isoformat() if until else None,
                    "days_left": max((until - now).days, 0) if until else None})
    return out
