"""Automatic creation of activity dates whose registration window is open (D-85).

The configured per-weekday registration templates are the only schedule. On every worker pass:

  1. Candidate dates are derived from the templates and the local (Asia/Jerusalem) date of `now`.
     A date d is due when  opens_at(d) <= now < closes_at(d), where
         opens_at(d)  = local(d - open_days_before,  open_time)
         closes_at(d) = local(d - close_days_before, close_time).
     opens_at(d) <= now implies d - open_days_before <= today, so d <= today + max(open_days_before).
     now < closes_at(d) implies d - close_days_before >= today, so d >= today + min(close_days_before).
     Scanning [today + min close offset, today + max open offset] therefore cannot miss a due date and
     is bounded (templates allow at most 14 days, so at most 15 dates are checked per pass).
  2. Every candidate is evaluated with its own weekday's template and exact timestamps.
  3. A due date that does not exist yet is created through the normal `create_day` service:
     - Sunday–Friday: the approved default shift types (D-67: evening only). Morning and reinforcement
       are never added or opened here; that stays a manager action.
     - Saturday: morning and evening (Adi's decision, 2026-11-28, D-86). Saturday morning is open for
       registration by the existing rule (D-46: Saturday morning is always open).

Existing dates are never touched: their saved timing (including manual overrides), shift types,
registrations and schedules keep controlling registration. Dates whose window already closed are not
backfilled, and dates removed by retention are in the past, so they are never candidates again.
Publication stays manual.

Concurrency: one transaction-scoped PostgreSQL advisory lock serialises passes (two workers, or a worker
and a manual run). Each date is created in its own savepoint, so a race with the admin "generate dates"
action (unique constraint on station/date) only skips that date."""
import logging
from datetime import date, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit.service import record
from app.core.timeutil import SATURDAY, local_today, local_weekday
from app.days.models import ActivityDay, RegistrationTemplate
from app.days.service import DEFAULT_SHIFT_KINDS, compute_timing, create_day, get_station

log = logging.getLogger("mda.auto_open")

# Arbitrary constant identifying this job's advisory lock.
AUTO_OPEN_LOCK_KEY = 72_210_085


def auto_shift_kinds(d: date) -> tuple[str, ...]:
    """Shift types for an automatically created date (D-85, D-86)."""
    return ("morning", "evening") if local_weekday(d) == SATURDAY else DEFAULT_SHIFT_KINDS


def candidate_dates(templates: list[RegistrationTemplate], today: date) -> list[date]:
    if not templates:
        return []
    lo = min(t.close_days_before for t in templates)
    hi = max(t.open_days_before for t in templates)
    return [today + timedelta(days=i) for i in range(lo, hi + 1)]


def due_dates(templates: list[RegistrationTemplate], now: datetime) -> list[tuple[date, datetime, datetime]]:
    """Dates whose registration window, computed from the current template, contains `now`."""
    by_weekday = {t.weekday: t for t in templates}
    out = []
    for d in candidate_dates(templates, local_today(now)):
        tpl = by_weekday.get(local_weekday(d))
        if tpl is None:
            continue  # no template for this weekday: nothing is opened automatically
        opens, closes, _ = compute_timing(tpl, d)
        if opens <= now < closes:
            out.append((d, opens, closes))
    return out


def ensure_open_dates(db: Session, now: datetime) -> list[date]:
    """Create missing due dates. Commits; returns the dates created in this pass."""
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": AUTO_OPEN_LOCK_KEY})
    templates = list(db.scalars(select(RegistrationTemplate).where(RegistrationTemplate.valid_to.is_(None))))
    due = due_dates(templates, now)
    if not due:
        db.commit()
        return []
    station = get_station(db)
    existing = set(db.scalars(select(ActivityDay.local_date).where(
        ActivityDay.station_id == station.id, ActivityDay.local_date.in_([d for d, _, _ in due]))))
    created: list[date] = []
    for d, opens, closes in due:
        if d in existing:
            continue  # saved timing, overrides and shifts of an existing date are left exactly as they are
        try:
            with db.begin_nested():
                day = create_day(db, d, now, shift_kinds=auto_shift_kinds(d))
                record(db, actor_id=None, action="day_auto_create", object_type="activity_day",
                       object_id=day.id, now=now,
                       meta={"date": d.isoformat(), "opens": opens.isoformat(), "closes": closes.isoformat(),
                             "shifts": list(auto_shift_kinds(d))})
            created.append(d)
            log.info("auto-created activity date %s (weekday %s, kind %s); registration %s .. %s",
                     d.isoformat(), local_weekday(d), day.kind, opens.isoformat(), closes.isoformat())
        except IntegrityError:
            log.info("activity date %s was created concurrently; skipped", d.isoformat())
    db.commit()
    return created
