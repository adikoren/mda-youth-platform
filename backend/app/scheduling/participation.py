"""Permanent participation history (D-85, agent plan R-8, R-9). Shared by the volunteer card and the
scheduling-proposal agent. Stored in volunteer_participation, which retention (D-64) never deletes.

seated          = a live seat (not cancelled by the volunteer) in an active ambulance of the date's latest
                  published version. Any shift kind. This is a "shift".
boarding_only   = on the published boarding order (סדר עלייה) with no live seat that date. Not a shift.
late_cancelled  = the volunteer cancelled a published seat or boarding place (D-61). Not a shift.

Written at publication (the date's rows are rebuilt from the new version; people removed from it drop out, and
earlier cancellations stay unless the person is scheduled again for that shift) and at a post-publication
cancellation."""
import uuid
from datetime import date, datetime

from sqlalchemy import and_, delete, exists, func, select, true, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.days.models import ActivityDay, Shift
from app.scheduling.liveness import live_assignment, live_boarding
from app.scheduling.models import AmbulanceSlot, Assignment, BoardingEntry, VolunteerParticipation as VP


def _seated(a=Assignment):
    """SQL condition: a live assignment in an active ambulance."""
    return and_(live_assignment(a), exists().where(AmbulanceSlot.id == a.slot_id, AmbulanceSlot.status == "active"))


# ---------- writes ----------

def record_publication(db: Session, day: ActivityDay, version_id: uuid.UUID, now: datetime) -> None:
    """Rebuild the date's rows from its newly published version. Called inside publish(), under the day lock."""
    kinds = dict(db.execute(select(Shift.id, Shift.kind).where(Shift.activity_day_id == day.id)).all())
    rows: dict[tuple[uuid.UUID, uuid.UUID], str] = {}
    for shift_id, user_id in db.execute(select(Assignment.shift_id, Assignment.user_id)
                                        .where(Assignment.version_id == version_id, _seated())).all():
        rows[(shift_id, user_id)] = "seated"
    seated_people = {u for _, u in rows}
    for shift_id, user_id in db.execute(select(BoardingEntry.shift_id, BoardingEntry.user_id)
                                        .where(BoardingEntry.version_id == version_id,
                                               live_boarding(BoardingEntry))).all():
        if user_id not in seated_people:
            rows[(shift_id, user_id)] = "boarding_only"
    # Seats and boarding places come only from the new version; a cancellation recorded earlier stays as history
    # unless the person is scheduled for that shift again.
    db.execute(delete(VP).where(VP.activity_day_id == day.id, VP.type != "late_cancelled"))
    if rows:
        db.execute(delete(VP).where(VP.activity_day_id == day.id, VP.type == "late_cancelled",
                                    tuple_(VP.shift_id, VP.user_id).in_(list(rows))))
        db.execute(insert(VP).values([
            {"id": uuid.uuid4(), "user_id": u, "activity_day_id": day.id, "local_date": day.local_date,
             "shift_id": s, "shift_kind": kinds[s], "type": t, "version_id": version_id, "updated_at": now}
            for (s, u), t in rows.items()]))


def record_cancellation(db: Session, day: ActivityDay, shift: Shift, version_id: uuid.UUID, user_id: uuid.UUID,
                        now: datetime) -> None:
    """A volunteer cancelled their published seat or boarding place: the row becomes late_cancelled."""
    stmt = insert(VP).values(id=uuid.uuid4(), user_id=user_id, activity_day_id=day.id, local_date=day.local_date,
                             shift_id=shift.id, shift_kind=shift.kind, type="late_cancelled",
                             version_id=version_id, updated_at=now)
    db.execute(stmt.on_conflict_do_update(
        index_elements=["activity_day_id", "shift_id", "user_id"],
        set_={"type": "late_cancelled", "version_id": version_id, "updated_at": now}))


# ---------- reads ----------

def _before(before: date | None):
    return VP.local_date < before if before is not None else true()


def last_shift_dates(db: Session, user_ids: set[uuid.UUID], before: date | None = None) -> dict[uuid.UUID, date]:
    if not user_ids:
        return {}
    return dict(db.execute(select(VP.user_id, func.max(VP.local_date))
                           .where(VP.user_id.in_(user_ids), VP.type == "seated", _before(before))
                           .group_by(VP.user_id)).all())


def ever_scheduled(db: Session, user_ids: set[uuid.UUID], before: date | None = None) -> set[uuid.UUID]:
    """People with any participation row (seated, boarding only or cancelled) before the date."""
    if not user_ids:
        return set()
    return set(db.scalars(select(VP.user_id).where(VP.user_id.in_(user_ids), _before(before)).distinct()))


def _recent(db: Session, kind: str, user_ids: set[uuid.UUID], before: date | None,
            limit: int) -> dict[uuid.UUID, list[tuple[date, str]]]:
    """Most recent first: (date, shift kind) rows of one type."""
    if not user_ids:
        return {}
    out: dict[uuid.UUID, list[tuple[date, str]]] = {}
    for user_id, d, shift_kind in db.execute(
            select(VP.user_id, VP.local_date, VP.shift_kind)
            .where(VP.user_id.in_(user_ids), VP.type == kind, _before(before))
            .order_by(VP.local_date.desc())).all():
        items = out.setdefault(user_id, [])
        if len(items) < limit:
            items.append((d, shift_kind))
    return out


def boarding_only(db: Session, user_ids: set[uuid.UUID], before: date | None = None,
                  limit: int = 5) -> dict[uuid.UUID, list[tuple[date, str]]]:
    return _recent(db, "boarding_only", user_ids, before, limit)


def late_cancellations(db: Session, user_ids: set[uuid.UUID], before: date | None = None,
                       limit: int = 5) -> dict[uuid.UUID, list[tuple[date, str]]]:
    return _recent(db, "late_cancelled", user_ids, before, limit)
