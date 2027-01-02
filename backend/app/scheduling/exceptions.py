"""Double-shift rules and their explicit exception approvals (D-91).

Two pairs of shifts on one date may not be combined for the same volunteer (every level, not only trainees)
unless the responsible manager approved it for that volunteer, that date and that pair:

    reinforcement_evening   reinforcement + evening, on any date that has both (Sunday-Thursday in practice)
    morning_evening         morning + evening on Saturday

Only the manager of that weekday may approve: the day manager for Sunday-Friday, the Saturday manager for
Saturday (permanent or temporary appointment). An admin without that weekday's scope may not approve.
Publishing a schedule is never an approval: publication re-checks every combination and refuses an unapproved
one. Revoking an approval keeps the row and makes the combination blocked again."""
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.access.policies import require_manage_day
from app.accounts.models import User
from app.audit.service import record
from app.core.errors import bad_request, conflict, forbidden, not_found
from app.core.timeutil import SATURDAY, local_weekday
from app.days.models import ActivityDay, Shift
from app.scheduling.models import Assignment, ShiftPairException

PAIR_TEXT = {
    "reinforcement_evening": "שיבוץ גם בתגבור וגם בערב באותו יום דורש אישור חריגה של מנהל/ת היום",
    "morning_evening": "שיבוץ גם בבוקר וגם בערב בשבת דורש אישור חריגה של מנהל/ת השבת",
}


def pair_of(day: ActivityDay, kind_a: str, kind_b: str) -> str | None:
    """The restricted pair formed by two shift kinds on this date, or None when the combination is free."""
    kinds = {kind_a, kind_b}
    if kinds == {"reinforcement", "evening"}:
        return "reinforcement_evening"
    if kinds == {"morning", "evening"} and local_weekday(day.local_date) == SATURDAY:
        return "morning_evening"
    return None


def pair_kinds(pair: str) -> tuple[str, str]:
    return ("reinforcement", "evening") if pair == "reinforcement_evening" else ("morning", "evening")


def approved_pairs(db: Session, day_id: uuid.UUID) -> set[tuple[uuid.UUID, str]]:
    """(user_id, pair) for every active approval on the date."""
    return set(db.execute(select(ShiftPairException.user_id, ShiftPairException.pair).where(
        ShiftPairException.activity_day_id == day_id, ShiftPairException.revoked_at.is_(None))).all())


def is_approved(db: Session, day_id: uuid.UUID, user_id: uuid.UUID, pair: str) -> bool:
    return (user_id, pair) in approved_pairs(db, day_id)


def check_double_shift(db: Session, day: ActivityDay, version_id: uuid.UUID, shift: Shift, user_id: uuid.UUID) -> None:
    """HARD BLOCK at assignment time: refuse a seat that would combine a restricted pair without an approval."""
    rows = db.execute(select(Shift.kind).join(Assignment, Assignment.shift_id == Shift.id).where(
        Assignment.version_id == version_id, Assignment.user_id == user_id, Shift.activity_day_id == day.id,
        Shift.id != shift.id)).all()
    for (other_kind,) in rows:
        pair = pair_of(day, shift.kind, other_kind)
        if pair and not is_approved(db, day.id, user_id, pair):
            raise conflict("double_shift_needs_approval", PAIR_TEXT[pair], {"pair": pair, "user_id": str(user_id)})


def unapproved_combinations(db: Session, day: ActivityDay, version_id: uuid.UUID) -> list[tuple[uuid.UUID, str]]:
    """Every (user_id, pair) seated in both shifts of a restricted pair in this version without an approval."""
    kinds_by_user: dict[uuid.UUID, set[str]] = {}
    for user_id, kind in db.execute(select(Assignment.user_id, Shift.kind).join(Shift, Shift.id == Assignment.shift_id)
                                    .where(Assignment.version_id == version_id)).all():
        kinds_by_user.setdefault(user_id, set()).add(kind)
    approved = approved_pairs(db, day.id)
    out = []
    for user_id, kinds in kinds_by_user.items():
        for pair in ("reinforcement_evening", "morning_evening"):
            a, b = pair_kinds(pair)
            if {a, b} <= kinds and pair_of(day, a, b) == pair and (user_id, pair) not in approved:
                out.append((user_id, pair))
    return sorted(out, key=lambda x: (str(x[0]), x[1]))


# ---------------- approvals ----------------

def can_approve(actor: Actor, day: ActivityDay) -> bool:
    """Only the manager of that weekday (Saturday manager on Saturday). Admin role alone is not enough."""
    return actor.is_active and local_weekday(day.local_date) in actor.managed_weekdays


def _require_approver(actor: Actor, day: ActivityDay) -> None:
    require_manage_day(actor, day)  # 404/403 for people outside the date, exactly like the board
    if not can_approve(actor, day):
        raise forbidden("exception_scope", "רק מנהל/ת היום (או מנהל/ת השבת בשבת) יכול/ה לאשר חריגה")


def list_exceptions(db: Session, actor: Actor, day: ActivityDay) -> list[dict]:
    require_manage_day(actor, day)
    rows = db.scalars(select(ShiftPairException).where(ShiftPairException.activity_day_id == day.id)
                      .order_by(ShiftPairException.approved_at))
    return [as_dict(e) for e in rows]


def as_dict(e: ShiftPairException) -> dict:
    return {"id": str(e.id), "user_id": str(e.user_id), "pair": e.pair, "approved_by": str(e.approved_by_id),
            "approved_at": e.approved_at.isoformat(), "active": e.revoked_at is None,
            "revoked_at": e.revoked_at.isoformat() if e.revoked_at else None}


def approve(db: Session, actor: Actor, day_id: uuid.UUID, user_id: uuid.UUID, pair: str,
            now: datetime) -> tuple[ShiftPairException, bool]:
    """Approve one volunteer for one restricted pair on one date. Idempotent: an existing active approval is
    returned unchanged (created=False)."""
    day = db.scalar(select(ActivityDay).where(ActivityDay.id == day_id).with_for_update())
    if day is None:
        raise not_found("day_not_found", "היום לא נמצא")
    _require_approver(actor, day)
    a, b = pair_kinds(pair) if pair in PAIR_TEXT else (None, None)
    if a is None or pair_of(day, a, b) != pair:
        raise bad_request("pair_not_restricted", "השילוב הזה אינו דורש אישור בתאריך זה")
    kinds = set(db.scalars(select(Shift.kind).where(Shift.activity_day_id == day.id)))
    if not {a, b} <= kinds:
        raise bad_request("pair_not_on_day", "אין בתאריך זה את שתי המשמרות")
    user = db.get(User, user_id)
    if user is None or user.status != "active":
        raise not_found("user_not_found", "המתנדב לא נמצא או אינו פעיל")
    existing = db.scalar(select(ShiftPairException).where(
        ShiftPairException.activity_day_id == day.id, ShiftPairException.user_id == user_id,
        ShiftPairException.pair == pair, ShiftPairException.revoked_at.is_(None)))
    if existing is not None:
        return existing, False
    e = ShiftPairException(activity_day_id=day.id, user_id=user_id, pair=pair, approved_by_id=actor.user_id,
                           approved_at=now)
    db.add(e)
    db.flush()
    record(db, actor_id=actor.user_id, action="shift_exception_approve", object_type="activity_day", object_id=day.id,
           now=now, meta={"exception": str(e.id), "user": str(user_id), "pair": pair})
    db.commit()
    return e, True


def revoke(db: Session, actor: Actor, exception_id: uuid.UUID, now: datetime) -> ShiftPairException:
    e = db.get(ShiftPairException, exception_id)
    if e is None:
        raise not_found("exception_not_found", "האישור לא נמצא")
    day = db.scalar(select(ActivityDay).where(ActivityDay.id == e.activity_day_id).with_for_update())
    _require_approver(actor, day)
    db.refresh(e, with_for_update=True)
    if e.revoked_at is not None:
        return e
    e.revoked_at, e.revoked_by_id = now, actor.user_id
    record(db, actor_id=actor.user_id, action="shift_exception_revoke", object_type="activity_day", object_id=day.id,
           now=now, meta={"exception": str(e.id), "user": str(e.user_id), "pair": e.pair})
    db.commit()
    return e
