"""Shared read model for the volunteer home: the monthly calendar and the upcoming list.

Both views come from one function, `shift_states`, so they cannot disagree. Rules are not defined here:
  - registration windows and per-shift rights: registration/service.py (window_state, shift_state,
    self_service_rights);
  - live assignments and boarding places: scheduling/liveness.py (only the officially published version);
  - which dates a volunteer may see: access/queries.py (registerable_days);
  - links: access/policies.py (the same policies the existing screens use).
"""
import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.access.policies import can_see_open_registration, can_view_published_schedule, manages_day
from app.access.queries import registerable_days
from app.core.errors import bad_request
from app.core.timeutil import WEEKDAY_NAMES_HE, local_today, local_weekday
from app.days.models import ActivityDay, Shift
from app.registration.models import Registration, RegistrationChoice
from app.registration.service import self_service_rights, shift_state, window_state
from app.scheduling.liveness import live_assignment, live_boarding
from app.scheduling.models import AmbulanceSlot, Assignment, BoardingEntry, ScheduleVersion

MAX_SPAN_DAYS = 62


# ---------- date selection ----------

def _month_end(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def parse_range(raw_from: str | None, raw_to: str | None, now: datetime) -> tuple[date, date]:
    """Local dates from the query string. Defaults: the current local month. Span at most 62 days."""
    today = local_today(now)
    try:
        start = date.fromisoformat(raw_from) if raw_from else today.replace(day=1)
        end = date.fromisoformat(raw_to) if raw_to else _month_end(start)
    except (ValueError, OverflowError):
        raise bad_request("calendar_range_invalid", "התאריכים שנבחרו לא תקינים")
    if start > end or (end - start).days + 1 > MAX_SPAN_DAYS:
        raise bad_request("calendar_range_invalid", "טווח התאריכים לא תקין")
    return start, end


def relevant_days(db: Session, actor: Actor, now: datetime, start: date | None = None,
                  end: date | None = None) -> list[ActivityDay]:
    """Existing activity dates the actor may see: eligibility (registerable_days), a live assignment or boarding
    place in the published version, or any registration of their own. Admin: every date (registerable_days)."""
    if not actor.is_active:
        return []
    relevant = or_(
        registerable_days(actor, now),
        exists().where(Assignment.version_id == ActivityDay.latest_published_version_id,
                       Assignment.user_id == actor.user_id, live_assignment()),
        exists().where(BoardingEntry.version_id == ActivityDay.latest_published_version_id,
                       BoardingEntry.user_id == actor.user_id, live_boarding(BoardingEntry)),
        exists().where(Registration.activity_day_id == ActivityDay.id, Registration.user_id == actor.user_id),
    )
    q = select(ActivityDay).where(relevant)
    if start is not None:
        q = q.where(ActivityDay.local_date >= start)
    if end is not None:
        q = q.where(ActivityDay.local_date <= end)
    return list(db.scalars(q.order_by(ActivityDay.local_date)))


# ---------- shared state ----------

def _usable(choice: dict | None) -> bool:
    """A registration answer that still counts: yes, and not cancelled by the volunteer."""
    return choice is not None and choice["available"] and choice["cancelled_at"] is None


def shift_states(db: Session, actor: Actor, days: list[ActivityDay], now: datetime) -> dict[uuid.UUID, dict]:
    """One pass over the rows of the given dates. Returns {activity_day_id: day view}."""
    if not days:
        return {}
    ids = [d.id for d in days]
    shifts_by_day: dict[uuid.UUID, list[Shift]] = {d.id: [] for d in days}
    for s in db.scalars(select(Shift).where(Shift.activity_day_id.in_(ids)).order_by(Shift.starts_at)):
        shifts_by_day[s.activity_day_id].append(s)

    choices: dict[uuid.UUID, dict] = {}
    for (c,) in db.execute(
        select(RegistrationChoice)
        .join(Registration, Registration.id == RegistrationChoice.registration_id)
        .where(Registration.user_id == actor.user_id, Registration.activity_day_id.in_(ids))
    ).all():
        choices[c.shift_id] = {"available": c.available, "cancelled_at": c.cancelled_at,
                               "arrival_time": c.arrival_time, "is_late": bool(c.is_late)}

    assignments: dict[uuid.UUID, int] = {}
    for shift_id, ordinal in db.execute(
        select(Assignment.shift_id, AmbulanceSlot.ordinal)
        .join(AmbulanceSlot, AmbulanceSlot.id == Assignment.slot_id)
        .join(ActivityDay, ActivityDay.latest_published_version_id == Assignment.version_id)
        .where(ActivityDay.id.in_(ids), Assignment.user_id == actor.user_id, live_assignment())
    ).all():
        assignments[shift_id] = ordinal

    boarded: set[uuid.UUID] = set(db.scalars(
        select(BoardingEntry.shift_id)
        .join(ActivityDay, ActivityDay.latest_published_version_id == BoardingEntry.version_id)
        .where(ActivityDay.id.in_(ids), BoardingEntry.user_id == actor.user_id, live_boarding(BoardingEntry))
    ))

    versions = [d.latest_published_version_id for d in days if d.latest_published_version_id is not None]
    version_info = {v.id: v for v in db.scalars(select(ScheduleVersion).where(ScheduleVersion.id.in_(versions)))} \
        if versions else {}

    out: dict[uuid.UUID, dict] = {}
    for d in days:
        out[d.id] = _day_view(db, actor, d, shifts_by_day[d.id], choices, assignments, boarded, version_info, now)
    return out


def _day_view(db, actor, d: ActivityDay, shifts, choices, assignments, boarded, version_info, now) -> dict:
    version = version_info.get(d.latest_published_version_id) if d.latest_published_version_id else None
    published = version is not None
    purged = bool(version and version.purged_at is not None)
    window = window_state(d, now)

    shift_views = []
    for s in shifts:
        state = shift_state(s, now)
        rights = self_service_rights(d, s, now)
        ch = choices.get(s.id)
        shift_views.append({
            "shift_id": s.id,
            "kind": s.kind,
            "state": state,
            "starts_at": s.starts_at,
            "ends_at": s.ends_at,
            "arrival_at": s.arrival_at,
            "self_selectable": s.self_selectable,
            "can_answer": rights["direct"],
            "can_request": rights["request"],
            "registration": None if ch is None else {
                "available": ch["available"], "cancelled_at": ch["cancelled_at"],
                "arrival_time": ch["arrival_time"].strftime("%H:%M") if ch["arrival_time"] else None,
                "is_late": ch["is_late"]},
            "assignment": None if s.id not in assignments else {"ambulance": assignments[s.id]},
            "boarding": s.id in boarded,
            # Same rule as the existing cancel action (cancellations.py next_assignment): before the start only.
            "can_cancel": state == "before" and (s.id in assignments or s.id in boarded),
            "usable": _usable(ch),
        })

    any_open = any(v["self_selectable"] and v["state"] == "before" for v in shift_views)
    lifecycle = cell_lifecycle(published=published, purged=purged, window=window, any_open=any_open)
    personal = personal_status(published=published, purged=purged, shifts=shift_views)
    links = {
        "register": can_see_open_registration(db, actor, d, now),
        "schedule": can_view_published_schedule(db, actor, d, now),
        "manage": manages_day(actor, d),
    }
    return {
        "activity_day_id": d.id,
        "date": d.local_date,
        "weekday": local_weekday(d.local_date),
        "weekday_name": WEEKDAY_NAMES_HE[local_weekday(d.local_date)],
        "kind": d.kind,
        "lifecycle": lifecycle,
        "personal": personal,
        "publication": {"published": published, "purged": purged,
                        "revision": version.revision if version else None},
        "window": window,
        "opens_at": d.registration_opens_at,
        "closes_at": d.registration_closes_at,
        "links": links,
        "shifts": shift_views,
    }


# ---------- status rules (pure) ----------

def cell_lifecycle(*, published: bool, purged: bool, window: str, any_open: bool) -> str:
    """Calendar cell background (review §9.1). Publication takes precedence over the window."""
    if published:
        return "published_archived" if purged else "published"
    if window == "not_open":
        return "not_open"
    if window == "open":
        return "open" if any_open else "none"
    if window == "closed_late_allowed":
        return "closed_awaiting"
    if window == "ended":
        return "ended_unpublished"
    return "none"


def personal_status(*, published: bool, purged: bool, shifts: list[dict]) -> str:
    """The volunteer's own status on the date (review §9.3). Purged dates never read as 'not assigned'."""
    if purged:
        return "outcome_unavailable"
    if any(s["assignment"] is not None or s["boarding"] for s in shifts):
        return "assigned"
    if any(s["usable"] for s in shifts):
        return "registered_not_assigned" if published else "registered_pending"
    return "none"


def upcoming_status(*, day: dict, shift: dict) -> str | None:
    """Upcoming list rules (review §10.2). None means the shift is not listed."""
    if shift["state"] == "ended" or day["publication"]["purged"]:
        return None
    if shift["assignment"] is not None or shift["boarding"]:
        return "in_progress" if shift["state"] == "started" else "assigned"
    if day["publication"]["published"] or not shift["usable"] or shift["state"] != "before":
        return None
    if day["window"] == "open":
        return "registration_open"
    if day["window"] == "closed_late_allowed":
        return "awaiting_assignment"
    return None


# ---------- views ----------

def _public_day(view: dict) -> dict:
    """Shape returned to the client: no Python objects, only the fields the contract names."""
    return {
        "activity_day_id": str(view["activity_day_id"]),
        "date": view["date"].isoformat(),
        "weekday": view["weekday"],
        "weekday_name": view["weekday_name"],
        "kind": view["kind"],
        "lifecycle": view["lifecycle"],
        "personal": view["personal"],
        "publication": view["publication"],
        "window": view["window"],
        "opens_at": view["opens_at"],
        "closes_at": view["closes_at"],
        "links": view["links"],
        "shifts": [{
            "shift_id": str(s["shift_id"]),
            "kind": s["kind"],
            "state": s["state"],
            "starts_at": s["starts_at"],
            "ends_at": s["ends_at"],
            "arrival_at": s["arrival_at"],
            "self_selectable": s["self_selectable"],
            "can_answer": s["can_answer"],
            "can_request": s["can_request"],
            "registration": s["registration"],
            "assignment": s["assignment"],
            "boarding": s["boarding"],
            "can_cancel": s["can_cancel"],
        } for s in view["shifts"]],
    }


def personal_calendar(db: Session, actor: Actor, start: date, end: date, now: datetime) -> dict:
    days = relevant_days(db, actor, now, start, end)
    views = shift_states(db, actor, days, now)
    return {
        "scope": "all_dates" if actor.is_admin else "personal",
        "days": [_public_day(views[d.id]) for d in days],
    }


def upcoming_shifts(db: Session, actor: Actor, now: datetime) -> dict:
    """Every upcoming item for the actor. No month bound: the candidates are the actor's own rows and the
    existing activity dates from today on."""
    days = relevant_days(db, actor, now, start=local_today(now))
    views = shift_states(db, actor, days, now)
    items = []
    for d in days:
        view = views[d.id]
        for s in view["shifts"]:
            status = upcoming_status(day=view, shift=s)
            if status is None:
                continue
            items.append({
                "shift_id": str(s["shift_id"]),
                "activity_day_id": str(view["activity_day_id"]),
                "date": view["date"].isoformat(),
                "weekday": view["weekday"],
                "weekday_name": view["weekday_name"],
                "shift_kind": s["kind"],
                "status": status,
                "starts_at": s["starts_at"],
                "ends_at": s["ends_at"],
                "arrival_at": s["arrival_at"],
                "ambulance": s["assignment"]["ambulance"] if s["assignment"] else None,
                "arrival_time": s["registration"]["arrival_time"] if s["registration"] else None,
                "cancellable": s["can_cancel"],
                "links": {"schedule": view["links"]["schedule"], "register": view["links"]["register"]},
            })
    items.sort(key=lambda i: i["starts_at"])
    return {"items": items}
