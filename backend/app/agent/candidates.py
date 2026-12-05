"""Step 1 of the scheduling-proposal agent (docs/SCHEDULING_AGENT_PLAN.md): the facts the model sees for one
activity date, every shift at once (R-3, R-4).

The payload is board-shaped (R-7) and holds short ids only (m1, y1, t1): no names, UUIDs or contact details
(R-13). The short-id map stays on the server. Short ids are numbered in UUID order, so their order carries no
meaning the model could mistake for a ranking. Read-only; only the date's managers and admins (manages_day).
Other managers (youth manager, day managers of other days) get 403; anyone else 404 (Adi, 2026-11-03)."""
import uuid
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.access.policies import manages_day
from app.accounts.models import User
from app.core.errors import forbidden, not_found
from app.core.timeutil import local_today
from app.days.models import ActivityDay
from app.mentoring.service import progress_for
from app.scheduling import participation
from app.scheduling.models import AmbulanceSlot
from app.scheduling.pool import ordered, people, shift_pools
from app.scheduling.service import current_draft, day_shifts, get_day

PREFIX = {"mentor": "m", "youth": "y", "trainee": "t"}


@dataclass
class DayCandidates:
    payload: dict                 # what the model sees
    ids: dict[str, uuid.UUID]     # short id -> user id, server-side only
    slots: dict[str, uuid.UUID]   # short ambulance key (a1, a2) -> slot_key, server-side only


def require_agent_access(actor: Actor, day: ActivityDay) -> None:
    """Agent data and actions: the date's managers and admins. Other managers 403, anyone else 404 (D-85)."""
    if not manages_day(actor, day):
        raise forbidden() if actor.is_youth_manager or actor.is_day_manager else not_found()


def get_day_candidates(db: Session, actor: Actor, day_id: uuid.UUID, now: datetime) -> DayCandidates:
    day = get_day(db, day_id)
    require_agent_access(actor, day)
    shifts = day_shifts(db, day.id)
    pools = shift_pools(db, day, shifts)
    # Ambulances as the manager sees them on the board: the working draft, else the live publication.
    draft = current_draft(db, day.id)
    shown_id = draft.id if draft else day.latest_published_version_id
    slots = list(db.scalars(select(AmbulanceSlot).where(AmbulanceSlot.version_id == shown_id)
                            .order_by(AmbulanceSlot.ordinal))) if shown_id else []

    wanted = {u for p in pools.values() for u in p} | {sl.operator_user_id for sl in slots if sl.operator_user_id}
    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(wanted), User.status == "active"))}
    info = {uid: p for uid, p in people(db, set(users)).items() if p.level in PREFIX}  # current level (R-5)

    ids: dict[str, uuid.UUID] = {}
    short: dict[uuid.UUID, str] = {}
    for level, prefix in PREFIX.items():
        for n, uid in enumerate(sorted((u for u, p in info.items() if p.level == level), key=str), start=1):
            ids[f"{prefix}{n}"], short[uid] = uid, f"{prefix}{n}"

    found = set(short)
    # Actual participation only: a published seat on a date that has not happened yet (before today) is a future
    # assignment, not a shift. Cancelled seats never count (participation type "seated" only).
    before = min(day.local_date, local_today(now))
    last = participation.last_shift_dates(db, found, before=before)
    boarded = participation.boarding_only(db, found, before=before)
    cancelled = participation.late_cancellations(db, found, before=before)
    scheduled_before = participation.ever_scheduled(db, found, before=before)
    progress = progress_for(db, [u for u, p in info.items() if p.level == "trainee"])

    def days_ago(items):
        return [{"days_ago": (day.local_date - d).days, "shift": kind} for d, kind in items]

    def person(uid: uuid.UUID) -> dict:
        p = info[uid]
        out = {"level": p.level,
               "days_since_last_shift": (day.local_date - last[uid]).days if uid in last else None,
               "boarding_only": days_ago(boarded.get(uid, [])),
               "late_cancellations": days_ago(cancelled.get(uid, [])),
               "alerts": []}
        no_rides = True
        if p.level == "trainee":
            ride = progress[uid]
            out["ride_count"] = ride["ride_count"]
            out["days_since_last_ride"] = ((day.local_date - date.fromisoformat(ride["last_ride_date"])).days
                                           if ride["last_ride_date"] else None)
            no_rides = ride["ride_count"] == 0 and ride["last_ride_date"] is None
        # The participation history is permanent, so "never scheduled before" is exact. Rides entered as
        # corrections (from before the system) also mean it is not a first shift.
        if uid not in scheduled_before and no_rides:
            out["alerts"].append("first_shift")
        return out

    def operator(sl: AmbulanceSlot) -> dict | None:
        if sl.operator_user_id is None:
            return None
        return {"id": short.get(sl.operator_user_id),
                "from": sl.operator_start.strftime("%H:%M") if sl.operator_start else None,
                "until": sl.operator_end.strftime("%H:%M") if sl.operator_end else None}

    # One key space for the whole date (a1, a2, ...), numbered shift by shift in board order.
    in_shift_order = [sl for s in shifts for sl in slots if sl.shift_id == s.id]
    slot_ids = {f"a{n}": sl.slot_key for n, sl in enumerate(in_shift_order, start=1)}
    slot_short = {v: k for k, v in slot_ids.items()}
    out_shifts = []
    for s in shifts:
        candidates = []
        for e in ordered(list(pools[s.id].values())):
            if e.user_id not in short:
                continue
            # Self-registered (or a trainee carried over from evening availability) wins over manager-added (D-20).
            c = {"id": short[e.user_id], "source": "self" if e.self_available or e.via_evening else "manager_added"}
            if e.arrival_time is not None:
                c["arrival"] = e.arrival_time.strftime("%H:%M")
            candidates.append(c)
        out_shifts.append({
            "kind": s.kind,
            "ambulances": [{"key": slot_short[sl.slot_key], "capacity": sl.capacity, "status": sl.status,
                            "operator": operator(sl)} for sl in slots if sl.shift_id == s.id],
            "candidates": candidates})

    payload = {"date": day.local_date.isoformat(), "day_kind": day.kind, "shifts": out_shifts,
               "people": {sid: person(ids[sid]) for sid in sorted(ids, key=short_sort)}}
    return DayCandidates(payload, ids, slot_ids)


def short_sort(sid: str) -> tuple:
    return "myt".index(sid[0]), int(sid[1:])
