"""Volunteer-card notes: access rules, writes, sharing (D-94). Every read and write goes through here; the router and
the scheduling-model context (scheduling_guidance) use the same rules.

Who may do what (the volunteer's "relevant day manager" is the manager of their current home day, D-27):

                               guidance (scheduling)            sensitive (personal)
  relevant day manager, admin  read, write, archive             read, write, archive, share, revoke
  Saturday manager             read, while the volunteer is     only what was shared with them, while the share is
                               a candidate of an upcoming       active (not revoked, inside its window) and they
                               Saturday they manage             still manage Saturday
  anyone else, the volunteer   nothing (the notes do not exist for them)

Sensitive notes never reach the scheduling model, whatever was shared with whom. Guidance is free text: it informs the
model and the manager, it never authorizes bypassing a rule. Audit rows carry ids only, never note text."""
import uuid
from datetime import date, datetime

from sqlalchemy import extract, or_, select
from sqlalchemy.orm import Session

from app.access.context import Actor, load_actor
from app.access.journal import home_weekday, journal_access
from app.accounts.models import User
from app.audit.service import record
from app.cards.models import CardNote, CardNoteShare
from app.core.errors import bad_request, conflict, forbidden, not_found
from app.core.timeutil import SATURDAY, local_dt, local_midnight_after, local_today, local_weekday
from app.days.models import ActivityDay, Shift

MAX_TEXT = 2000
NOTE_NOT_FOUND = "ההערה לא נמצאה"


# ---------------- access ----------------

def is_relevant_manager(actor: Actor, home: int | None) -> bool:
    return actor.is_active and (actor.is_admin or (home is not None and home in actor.managed_weekdays))


def _upcoming_saturdays(db: Session, today: date, limit: int = 8) -> list[ActivityDay]:
    return list(db.scalars(select(ActivityDay).where(ActivityDay.local_date >= today,
                                                     extract("dow", ActivityDay.local_date) == 6)
                           .order_by(ActivityDay.local_date).limit(limit)))


def saturday_candidate(db: Session, actor: Actor, subject_id: uuid.UUID, now: datetime) -> bool:
    """The actor manages Saturday and the volunteer is in a shift pool of an upcoming Saturday."""
    from app.scheduling.pool import shift_pools
    if not actor.is_active or SATURDAY not in actor.managed_weekdays:
        return False
    for day in _upcoming_saturdays(db, local_today(now)):
        shifts = list(db.scalars(select(Shift).where(Shift.activity_day_id == day.id)))
        if any(subject_id in pool for pool in shift_pools(db, day, shifts).values()):
            return True
    return False


def can_read_guidance(db: Session, actor: Actor, subject_id: uuid.UUID, now: datetime) -> bool:
    return is_relevant_manager(actor, home_weekday(db, subject_id)) or saturday_candidate(db, actor, subject_id, now)


def _share_active(share: CardNoteShare, now: datetime) -> bool:
    return share.revoked_at is None and share.starts_at <= now < share.ends_at


def _require_writer(db: Session, actor: Actor, subject_id: uuid.UUID) -> None:
    if not is_relevant_manager(actor, home_weekday(db, subject_id)):
        # Managers may know the volunteer exists (profile rules); everyone else must not learn about notes.
        raise forbidden("card_note_scope", "רק מנהל/ת היום של המתנדב/ת או מנהל/ת מערכת") \
            if (actor.is_day_manager or actor.is_youth_manager) else not_found("card_not_found", NOTE_NOT_FOUND)


def _note_for_writer(db: Session, actor: Actor, note_id: uuid.UUID) -> CardNote:
    note = db.get(CardNote, note_id)
    if note is None or not is_relevant_manager(actor, home_weekday(db, note.subject_id)):
        raise not_found("card_note_not_found", NOTE_NOT_FOUND)  # never reveal that a note exists
    return note


# ---------------- validation ----------------

def _text(value: str | None, field: str = "content") -> str:
    v = (value or "").strip()
    if not v:
        raise bad_request(f"{field}_required", "יש לכתוב טקסט")
    if len(v) > MAX_TEXT:
        raise bad_request(f"{field}_too_long", f"עד {MAX_TEXT} תווים")
    return v


def _dates(kind: str, valid_from: date | None, valid_until: date | None) -> tuple[date | None, date | None]:
    if kind != "guidance" and (valid_from or valid_until):
        raise bad_request("dates_guidance_only", "תאריכי תוקף מתאימים רק להנחיות שיבוץ")
    if valid_from and valid_until and valid_until < valid_from:
        raise bad_request("bad_validity", "תאריך הסיום לפני תאריך ההתחלה")
    return valid_from, valid_until


def guidance_active(note: CardNote, on: date) -> bool:
    return (note.kind == "guidance" and note.archived_at is None
            and (note.valid_from is None or note.valid_from <= on)
            and (note.valid_until is None or on <= note.valid_until))


# ---------------- writes ----------------

def create_note(db: Session, actor: Actor, subject_id: uuid.UUID, kind: str, content: str,
                valid_from: date | None, valid_until: date | None, guidance: dict | None,
                now: datetime) -> list[CardNote]:
    """One note; for a sensitive note optionally a separate practical guidance note from the same form. The two rows
    are not linked, so the guidance never points back to the sensitive background."""
    if db.get(User, subject_id) is None:
        raise not_found("card_not_found", NOTE_NOT_FOUND)
    _require_writer(db, actor, subject_id)
    if kind not in ("guidance", "sensitive"):
        raise bad_request("bad_kind", "סוג הערה לא מוכר")
    if guidance and kind != "sensitive":
        raise bad_request("guidance_with_sensitive_only", "הנחיית שיבוץ נפרדת מתאימה להערה אישית בלבד")
    rows = [(kind, _text(content), *_dates(kind, valid_from, valid_until))]
    if guidance:
        rows.append(("guidance", _text(guidance.get("content"), "guidance"),
                     *_dates("guidance", guidance.get("valid_from"), guidance.get("valid_until"))))
    out = []
    for k, text, vf, vu in rows:
        note = CardNote(subject_id=subject_id, kind=k, content=text, valid_from=vf, valid_until=vu, version=1,
                        created_by_id=actor.user_id, created_at=now, updated_by_id=actor.user_id, updated_at=now)
        db.add(note)
        db.flush()
        record(db, actor_id=actor.user_id, action="card_note_create", object_type="card_note", object_id=note.id,
               now=now, meta={"subject": str(subject_id), "kind": k})
        out.append(note)
    db.commit()
    return out


def update_note(db: Session, actor: Actor, note_id: uuid.UUID, version: int, content: str | None,
                valid_from: date | None, valid_until: date | None, clear_dates: bool, now: datetime) -> CardNote:
    note = _note_for_writer(db, actor, note_id)
    if note.archived_at is not None:
        raise conflict("card_note_archived", "ההערה הועברה לארכיון")
    if version != note.version:
        raise conflict("card_note_version", "ההערה עודכנה בינתיים. יש לרענן")
    if content is not None:
        note.content = _text(content)
    if clear_dates:
        note.valid_from = note.valid_until = None
    if valid_from is not None or valid_until is not None:
        note.valid_from, note.valid_until = _dates(note.kind, valid_from or note.valid_from,
                                                   valid_until or note.valid_until)
    note.version += 1
    note.updated_by_id, note.updated_at = actor.user_id, now
    record(db, actor_id=actor.user_id, action="card_note_update", object_type="card_note", object_id=note.id,
           now=now, meta={"subject": str(note.subject_id), "kind": note.kind})
    db.commit()
    return note


def archive_note(db: Session, actor: Actor, note_id: uuid.UUID, now: datetime) -> CardNote:
    """Archiving ends the note and every share of it. The row is kept for the record."""
    note = _note_for_writer(db, actor, note_id)
    if note.archived_at is None:
        note.archived_at, note.archived_by_id = now, actor.user_id
        for s in db.scalars(select(CardNoteShare).where(CardNoteShare.note_id == note.id,
                                                        CardNoteShare.revoked_at.is_(None))):
            s.revoked_at, s.revoked_by_id = now, actor.user_id
        record(db, actor_id=actor.user_id, action="card_note_archive", object_type="card_note", object_id=note.id,
               now=now, meta={"subject": str(note.subject_id), "kind": note.kind})
        db.commit()
    return note


# ---------------- sharing (sensitive notes, with a Saturday manager) ----------------

def share_note(db: Session, actor: Actor, note_id: uuid.UUID, shared_with_id: uuid.UUID, excerpt: str | None,
               activity_day_id: uuid.UUID | None, starts_on: date | None, ends_on: date | None,
               now: datetime) -> CardNoteShare:
    note = _note_for_writer(db, actor, note_id)
    if note.kind != "sensitive":
        raise bad_request("share_sensitive_only", "שיתוף מיועד להערות אישיות בלבד")
    if note.archived_at is not None:
        raise conflict("card_note_archived", "ההערה הועברה לארכיון")
    grantee = load_actor(db, shared_with_id, now) if db.get(User, shared_with_id) else None
    if grantee is None or not grantee.is_active or SATURDAY not in grantee.managed_weekdays:
        raise bad_request("not_saturday_manager", "אפשר לשתף רק עם מנהל/ת השבת")
    if grantee.user_id == actor.user_id:
        raise bad_request("share_with_self", "אין צורך לשתף עם עצמך")
    if excerpt is not None:
        excerpt = _text(excerpt, "excerpt")
        if excerpt not in note.content:
            raise bad_request("excerpt_not_in_note", "הקטע לשיתוף חייב להיות חלק מטקסט ההערה")
    today = local_today(now)
    if activity_day_id is not None:
        if starts_on or ends_on:
            raise bad_request("share_window", "יש לבחור שבת אחת או תקופה, לא את שניהם")
        day = db.get(ActivityDay, activity_day_id)
        if day is None or local_weekday(day.local_date) != SATURDAY or day.local_date < today:
            raise bad_request("share_saturday", "יש לבחור שבת קרובה")
        starts_at, ends_at = now, local_midnight_after(day.local_date)
    else:
        if starts_on is None or ends_on is None:
            raise bad_request("share_window", "יש לבחור שבת או תקופה עם תאריך סיום")
        if ends_on < starts_on or ends_on < today:
            raise bad_request("share_window", "תקופת השיתוף אינה תקינה")
        starts_at = max(now, local_dt(starts_on, datetime.min.time()))
        ends_at = local_midnight_after(ends_on)
    share = CardNoteShare(note_id=note.id, shared_with_id=grantee.user_id, excerpt=excerpt,
                          activity_day_id=activity_day_id, starts_at=starts_at, ends_at=ends_at,
                          shared_by_id=actor.user_id, created_at=now)
    db.add(share)
    db.flush()
    record(db, actor_id=actor.user_id, action="card_note_share", object_type="card_note", object_id=note.id, now=now,
           meta={"share": str(share.id), "with": str(grantee.user_id), "excerpt": excerpt is not None,
                 "starts_at": starts_at.isoformat(), "ends_at": ends_at.isoformat()})
    db.commit()
    return share


def revoke_share(db: Session, actor: Actor, share_id: uuid.UUID, now: datetime) -> CardNoteShare:
    share = db.get(CardNoteShare, share_id)
    if share is None:
        raise not_found("card_note_not_found", NOTE_NOT_FOUND)
    _note_for_writer(db, actor, share.note_id)
    if share.revoked_at is None:
        share.revoked_at, share.revoked_by_id = now, actor.user_id
        record(db, actor_id=actor.user_id, action="card_note_share_revoke", object_type="card_note",
               object_id=share.note_id, now=now, meta={"share": str(share.id)})
        db.commit()
    return share


# ---------------- reads ----------------

def saturday_managers(db: Session, actor: Actor, subject_id: uuid.UUID, now: datetime) -> list[dict]:
    """Who a sensitive note about this volunteer may be shared with: the current Saturday managers (permanent scope or
    a temporary appointment valid now). Only for someone who may share it."""
    from app.accounts.models import ManagerDayScope, TemporaryDayManagerAppointment
    _require_writer(db, actor, subject_id)
    permanent = select(ManagerDayScope.user_id).where(ManagerDayScope.weekday == SATURDAY,
                                                      ManagerDayScope.valid_to.is_(None))
    temporary = select(TemporaryDayManagerAppointment.user_id).where(
        TemporaryDayManagerAppointment.weekday == SATURDAY, TemporaryDayManagerAppointment.revoked_at.is_(None),
        TemporaryDayManagerAppointment.starts_at <= now, TemporaryDayManagerAppointment.ends_at > now)
    rows = db.execute(select(User.id, User.full_name).where(User.status == "active",
                                                            or_(User.id.in_(permanent), User.id.in_(temporary)),
                                                            User.id != actor.user_id)
                      .order_by(User.full_name)).all()
    return [{"id": str(i), "name": n} for i, n in rows]


def _names(db: Session, ids: set) -> dict:
    ids = {i for i in ids if i}
    return dict(db.execute(select(User.id, User.full_name).where(User.id.in_(ids))).all()) if ids else {}


def _person(names: dict, uid) -> dict | None:
    return {"id": str(uid), "name": names.get(uid, "")} if uid else None


def _share_status(s: CardNoteShare, now: datetime) -> str:
    if s.revoked_at is not None:
        return "revoked"
    if now >= s.ends_at:
        return "expired"
    return "active" if now >= s.starts_at else "scheduled"


def card_view(db: Session, actor: Actor, subject_id: uuid.UUID, now: datetime) -> dict:
    """The notes part of a volunteer's card, filtered for this reader. 404 when there is nothing they may see and
    they may not see the profile either."""
    from app.access.policies import can_view_profile
    from app.mentoring.models import MentoringSummary
    if db.get(User, subject_id) is None:
        raise not_found("card_not_found", NOTE_NOT_FOUND)
    home = home_weekday(db, subject_id)
    writer = is_relevant_manager(actor, home)
    read_guidance = writer or saturday_candidate(db, actor, subject_id, now)
    today = local_today(now)
    notes = list(db.scalars(select(CardNote).where(CardNote.subject_id == subject_id, CardNote.archived_at.is_(None))
                            .order_by(CardNote.updated_at.desc())))
    shares = list(db.scalars(select(CardNoteShare).where(CardNoteShare.note_id.in_([n.id for n in notes]))
                             .order_by(CardNoteShare.created_at.desc()))) if notes else []
    mine = [s for s in shares if s.shared_with_id == actor.user_id and _share_active(s, now)
            and SATURDAY in actor.managed_weekdays]

    acc = journal_access(db, actor, subject_id, now)
    summaries = []
    if acc.can_read_journal:
        rows = db.execute(select(MentoringSummary, Shift, ActivityDay)
                          .join(Shift, Shift.id == MentoringSummary.shift_id)
                          .join(ActivityDay, ActivityDay.id == Shift.activity_day_id)
                          .where(MentoringSummary.trainee_id == subject_id)
                          .order_by(ActivityDay.local_date.desc()).limit(20)).all()
        summaries = [(s, sh, d) for s, sh, d in rows if acc.can_read_summary(sh.id)
                     and (s.strengths or s.improvements or s.strengths_none or s.improvements_none)]

    if not (writer or read_guidance or mine or summaries or can_view_profile(db, actor, subject_id)):
        raise not_found("card_not_found", NOTE_NOT_FOUND)
    names = _names(db, {n.created_by_id for n in notes} | {n.updated_by_id for n in notes}
                   | {s.shared_with_id for s in shares} | {s.shared_by_id for s in shares}
                   | {s.updated_by_id for s, _, _ in summaries})
    share_days = dict(db.execute(select(ActivityDay.id, ActivityDay.local_date).where(
        ActivityDay.id.in_({s.activity_day_id for s in shares if s.activity_day_id}))).all()) if shares else {}

    def note_out(n: CardNote) -> dict:
        out = {"id": str(n.id), "kind": n.kind, "content": n.content, "version": n.version,
               "created_by": _person(names, n.created_by_id), "created_at": n.created_at.isoformat(),
               "updated_by": _person(names, n.updated_by_id), "updated_at": n.updated_at.isoformat()}
        if n.kind == "guidance":
            out.update(valid_from=n.valid_from.isoformat() if n.valid_from else None,
                       valid_until=n.valid_until.isoformat() if n.valid_until else None,
                       active=guidance_active(n, today))
        else:
            out["shares"] = [{
                "id": str(s.id), "shared_with": _person(names, s.shared_with_id),
                "shared_by": _person(names, s.shared_by_id), "excerpt": s.excerpt,
                "saturday": share_days[s.activity_day_id].isoformat() if s.activity_day_id else None,
                "starts_at": s.starts_at.isoformat(), "ends_at": s.ends_at.isoformat(),
                "created_at": s.created_at.isoformat(), "status": _share_status(s, now)}
                for s in shares if s.note_id == n.id]
        return out

    by_id = {n.id: n for n in notes}
    return {
        "can_write": writer,
        "guidance": [note_out(n) for n in notes if n.kind == "guidance"] if read_guidance else [],
        "sensitive": [note_out(n) for n in notes if n.kind == "sensitive"] if writer else [],
        "shared_with_me": [{"share_id": str(s.id), "text": s.excerpt or by_id[s.note_id].content,
                            "is_excerpt": s.excerpt is not None, "shared_by": _person(names, s.shared_by_id),
                            "ends_at": s.ends_at.isoformat()} for s in mine] if not writer else [],
        # Existing mentor feedback (the journal's shift summary), with the journal's own permissions.
        "mentor_feedback": [{"shift_id": str(sh.id), "date": d.local_date.isoformat(), "shift": sh.kind,
                             "strengths": None if s.strengths_none else s.strengths,
                             "improvements": None if s.improvements_none else s.improvements,
                             "strengths_none": s.strengths_none, "improvements_none": s.improvements_none,
                             "by": _person(names, s.updated_by_id), "updated_at": s.updated_at.isoformat()}
                            for s, sh, d in summaries],
    }


def scheduling_guidance(db: Session, actor: Actor, day: ActivityDay, subject_ids: set[uuid.UUID],
                        now: datetime) -> dict[uuid.UUID, list[dict]]:
    """Active guidance for the scheduling model ({"id": note id, "text"}), for the volunteers this actor may read
    guidance of, active on the date being scheduled. Guidance only: sensitive notes and their shares are never read
    here."""
    if not subject_ids:
        return {}
    out: dict[uuid.UUID, list[dict]] = {}
    rows = db.scalars(select(CardNote).where(CardNote.subject_id.in_(subject_ids), CardNote.kind == "guidance",
                                             CardNote.archived_at.is_(None),
                                             or_(CardNote.valid_from.is_(None), CardNote.valid_from <= day.local_date),
                                             or_(CardNote.valid_until.is_(None),
                                                 CardNote.valid_until >= day.local_date))
                      .order_by(CardNote.updated_at.desc()))
    saturday_scope = local_weekday(day.local_date) == SATURDAY and SATURDAY in actor.managed_weekdays
    allowed: dict[uuid.UUID, bool] = {}
    for n in rows:
        if n.subject_id not in allowed:
            # The subjects are this date's candidates, so the Saturday manager's Saturday rule applies directly.
            allowed[n.subject_id] = (is_relevant_manager(actor, home_weekday(db, n.subject_id))
                                     or (saturday_scope and day.local_date >= local_today(now)))
        if allowed[n.subject_id] and guidance_active(n, day.local_date):
            out.setdefault(n.subject_id, []).append({"id": str(n.id), "text": n.content})
    return out
