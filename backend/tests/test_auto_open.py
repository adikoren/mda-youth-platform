"""Automatic creation of dates whose registration window is open (D-85): the worker creates missing
dates from the configured templates, at the configured local time, without touching existing dates."""
import threading
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.core.db import session_factory
from app.core.timeutil import local_weekday, to_local
from app.days import service as days
from app.days.auto_open import candidate_dates, due_dates, ensure_open_dates
from app.days.models import ActivityDay, RegistrationTemplate, Shift
from app.notifications import worker
from app.notifications.models import OutboxMessage
from tests.conftest import Client, at, make_user

UTC = timezone.utc


@pytest.fixture
def base(db, clock):
    """Templates and people, but no activity dates at all (nobody ran "generate dates")."""
    now = clock.now()
    days.get_station(db)
    days.ensure_templates(db, now)
    users = {
        "admin": make_user(db, "admin@x.test", "mentor", None, now, roles=("admin",)),
        "thu_trainee": make_user(db, "thu.trainee@x.test", "trainee", 4, now),
        "thu_youth": make_user(db, "thu.youth@x.test", "youth", 4, now),
        "mon_vol": make_user(db, "mon.vol@x.test", "youth", 1, now),
    }
    db.commit()
    return users


def day_on(db, d: str) -> ActivityDay | None:
    db.expire_all()
    return db.scalar(select(ActivityDay).where(ActivityDay.local_date == date.fromisoformat(d)))


def run(db, when: datetime) -> list[date]:
    with session_factory()() as s:
        return ensure_open_dates(s, when)


def fmt(instant: datetime) -> str:
    return to_local(instant).strftime("%a %d %H:%M")


# Approved templates (DESIGN_REVIEW §2): open 5 days before 20:00 (Wednesday: Friday 14:00), close 2 days
# before 18:00. Activity dates in the week of Sunday 1 Nov 2026 (after the DST change on 25 Oct).
OPENINGS = {
    "2026-11-01": "Tue 27 20:00",  # Sunday, opens the preceding Tuesday (week boundary)
    "2026-11-02": "Wed 28 20:00",
    "2026-11-03": "Thu 29 20:00",
    "2026-11-04": "Fri 30 14:00",  # Wednesday: Friday 14:00
    "2026-11-05": "Sat 31 20:00",
    "2026-11-06": "Sun 01 20:00",
    "2026-11-07": "Mon 02 20:00",
}


def test_every_weekday_opens_exactly_at_its_configured_time(base, db):
    for d, opening in OPENINGS.items():
        tpl = db.scalar(select(RegistrationTemplate).where(
            RegistrationTemplate.weekday == local_weekday(date.fromisoformat(d)), RegistrationTemplate.valid_to.is_(None)))
        opens, _, _ = days.compute_timing(tpl, date.fromisoformat(d))
        assert fmt(opens) == opening, d
        assert date.fromisoformat(d) not in run(db, opens - timedelta(seconds=1))
        assert day_on(db, d) is None, f"{d} created before its opening time"
        assert date.fromisoformat(d) in run(db, opens)
        assert day_on(db, d) is not None


def test_candidate_window_is_bounded_and_covers_every_due_date(base, db):
    templates = list(db.scalars(select(RegistrationTemplate).where(RegistrationTemplate.valid_to.is_(None))))
    today = date(2026, 10, 29)
    cands = candidate_dates(templates, today)
    assert cands[0] == today + timedelta(days=2) and cands[-1] == today + timedelta(days=5)  # close 2, open 5
    # Brute force over a wide range at many instants: every due date is inside the scanned range.
    for hour in range(0, 24 * 8, 5):
        now = at("2026-10-29", "00:00") + timedelta(hours=hour)
        due = {d for d, _, _ in due_dates(templates, now)}
        brute = set()
        for k in range(-10, 30):
            d = to_local(now).date() + timedelta(days=k)
            tpl = next(t for t in templates if t.weekday == local_weekday(d))
            o, c, _ = days.compute_timing(tpl, d)
            if o <= now < c:
                brute.add(d)
        assert due == brute, now


def test_at_opening_the_date_exists_with_default_shifts_and_members_can_register(base, db, clock):
    thursday = "2026-10-22"  # opens Sat 17 Oct 20:00
    trainee = Client("thu.trainee@x.test")
    clock.set(at("2026-10-17", "19:59"))
    worker.run_once(clock.now())
    assert day_on(db, thursday) is None
    assert all(r["date"] != thursday for r in trainee.get("/api/registrations").json())

    clock.set(at("2026-10-17", "20:00"))
    summary = worker.run_once(clock.now())
    assert summary["dates_created"] >= 1
    day = day_on(db, thursday)
    shifts = list(db.scalars(select(Shift).where(Shift.activity_day_id == day.id)))
    # Default types only (D-67): evening. No morning or reinforcement is created or opened automatically.
    assert [(s.kind, s.self_selectable) for s in shifts] == [("evening", True)]  # Thursday: evening only
    assert (fmt(day.registration_opens_at), fmt(day.registration_closes_at)) == ("Sat 17 20:00", "Tue 20 18:00")
    listed = [r for r in trainee.get("/api/registrations").json() if r["date"] == thursday]
    assert len(listed) == 1
    reg = trainee.get(f"/api/registrations/{day.id}").json()
    evening = next(s for s in reg["shifts"] if s["kind"] == "evening")
    r = trainee.put(f"/api/registrations/{day.id}", {"choices": [{"shift_id": evening["shift_id"], "available": True}]})
    assert r.status_code == 200, r.text
    # A Monday volunteer is not eligible for Thursday (home-day rules unchanged).
    assert Client("mon.vol@x.test").get(f"/api/registrations/{day.id}").status_code == 404


def test_repeated_runs_are_idempotent_including_notifications(base, db, clock):
    t = at("2026-10-17", "20:00")
    for _ in range(3):
        worker.run_once(t)
        worker.run_once(t + timedelta(minutes=1))
    assert db.scalar(select(func.count()).select_from(ActivityDay).where(
        ActivityDay.local_date == date(2026, 10, 22))) == 1
    day = day_on(db, "2026-10-22")
    assert db.scalar(select(func.count()).select_from(Shift).where(Shift.activity_day_id == day.id)) == 1
    opened = list(db.scalars(select(OutboxMessage).where(OutboxMessage.event_type == "registration_opened",
                                                         OutboxMessage.payload["date"].astext == "2026-10-22")))
    # Exactly one opening message per eligible Thursday member, however many passes ran.
    assert sorted(m.recipient_user_id for m in opened) == sorted([base["thu_trainee"].id, base["thu_youth"].id])


def test_concurrent_runs_create_each_date_once(base, db):
    t = at("2026-10-17", "20:00")
    barrier, errors = threading.Barrier(4), []

    def go():
        try:
            barrier.wait()
            run(db, t)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(4)]
    [th.start() for th in threads]
    [th.join() for th in threads]
    assert errors == []
    counts = db.execute(select(ActivityDay.local_date, func.count()).group_by(ActivityDay.local_date)).all()
    assert counts and all(n == 1 for _, n in counts)
    assert db.scalar(select(func.count()).select_from(Shift)) == len(counts)


def test_restart_catches_up_open_windows_but_never_backfills_closed_ones(base, db):
    # Worker was down from Thu 15 Oct to Mon 19 Oct 12:00. Due now: dates whose window is still open.
    created = set(run(db, at("2026-10-19", "12:00")))
    # Thu 22 opened Sat 17 20:00 and closes Tue 20 18:00: still open -> created (catch-up).
    assert date(2026, 10, 22) in created
    # Tue 20 opened Thu 15 20:00 but closed Sun 18 18:00: already closed -> NOT created.
    assert date(2026, 10, 20) not in created and day_on(db, "2026-10-20") is None
    # Nothing in the past is created.
    assert all(d > date(2026, 10, 19) for d in created)
    # Every created date really has an open window at that instant.
    for d in created:
        day = day_on(db, d.isoformat())
        assert day.registration_opens_at <= at("2026-10-19", "12:00") < day.registration_closes_at


def test_existing_dates_and_manual_overrides_are_never_changed(base, db, clock):
    now = clock.now()
    # Created in advance by a manager, as a holiday with morning, and with a later manual opening time.
    d = date(2026, 10, 22)
    day = days.create_day(db, d, now, kind="holiday", shift_kinds=("morning", "evening"))
    days.change_timing(db, day, at("2026-10-19", "08:00"), None, None, base["admin"].id, now)
    db.commit()
    before = (day.kind, day.registration_opens_at, day.registration_closes_at, day.publish_target_at, day.row_version)
    shifts_before = sorted((s.kind, s.self_selectable, s.starts_at) for s in
                           db.scalars(select(Shift).where(Shift.activity_day_id == day.id)))

    # The template says 22 Oct opened at Sat 17 20:00, but the saved override (Mon 19 08:00) wins.
    worker.run_once(at("2026-10-18", "12:00"))
    db.expire_all()
    day = day_on(db, "2026-10-22")
    assert (day.kind, day.registration_opens_at, day.registration_closes_at, day.publish_target_at, day.row_version) == before
    assert sorted((s.kind, s.self_selectable, s.starts_at) for s in
                  db.scalars(select(Shift).where(Shift.activity_day_id == day.id))) == shifts_before
    reg = Client("thu.trainee@x.test").get(f"/api/registrations/{day.id}").json()
    assert reg["window"] == "not_open"  # the saved timing still controls registration


def test_template_edits_apply_to_dates_created_afterwards(base, db, clock):
    admin = Client("admin@x.test")
    assert admin.put("/api/templates/4", {"open_time": "19:00"}).status_code == 200  # Thursday dates
    assert date(2026, 10, 22) not in run(db, at("2026-10-17", "18:59"))
    assert date(2026, 10, 22) in run(db, at("2026-10-17", "19:00"))


def test_daylight_saving_transitions(base, db):
    # Autumn: DST ends Sun 25 Oct 2026 02:00. Friday 30 Oct opens Sun 25 20:00 IST = 18:00 UTC.
    assert date(2026, 10, 30) not in run(db, datetime(2026, 10, 25, 17, 59, tzinfo=UTC))
    assert date(2026, 10, 30) in run(db, datetime(2026, 10, 25, 18, 0, tzinfo=UTC))
    # Thursday 29 Oct opened Sat 24 20:00 IDT = 17:00 UTC (before the change).
    tpl = db.scalar(select(RegistrationTemplate).where(RegistrationTemplate.weekday == 4,
                                                       RegistrationTemplate.valid_to.is_(None)))
    assert days.compute_timing(tpl, date(2026, 10, 29))[0] == datetime(2026, 10, 24, 17, 0, tzinfo=UTC)
    # Spring: DST starts Fri 26 Mar 2027 02:00. Wednesday 31 Mar opens Fri 26 14:00 IDT = 11:00 UTC.
    days.ensure_templates(db, datetime(2027, 3, 1, tzinfo=UTC))
    assert date(2027, 3, 31) not in run(db, datetime(2027, 3, 26, 10, 59, tzinfo=UTC))
    assert date(2027, 3, 31) in run(db, datetime(2027, 3, 26, 11, 0, tzinfo=UTC))


def test_saturday_gets_open_morning_and_evening_other_days_evening_only(base, db):
    run(db, at("2026-10-12", "20:00"))  # Saturday 17 opens Mon 12 20:00
    sat = day_on(db, "2026-10-17")
    assert sat.kind == "saturday"
    shifts = sorted((s.kind, s.self_selectable) for s in db.scalars(select(Shift).where(Shift.activity_day_id == sat.id)))
    # D-86: Saturday morning is created automatically and is open (D-46), like evening.
    assert shifts == [("evening", True), ("morning", True)]
    # Any active volunteer may register for both Saturday shifts.
    reg = Client("mon.vol@x.test").get(f"/api/registrations/{sat.id}").json()
    assert sorted(s["kind"] for s in reg["shifts"]) == ["evening", "morning"]
    # Friday (a special day too) stays evening only: morning there is a manager action (D-46, D-67).
    run(db, at("2026-10-11", "20:00"))  # Friday 16 opens Sun 11 20:00
    fri = day_on(db, "2026-10-16")
    assert fri.kind == "friday"
    assert [s.kind for s in db.scalars(select(Shift).where(Shift.activity_day_id == fri.id))] == ["evening"]


def test_existing_saturday_without_morning_is_not_changed(base, db, clock):
    sat = days.create_day(db, date(2026, 10, 17), clock.now())  # created in advance, evening only
    db.commit()
    run(db, at("2026-10-13", "12:00"))
    assert [s.kind for s in db.scalars(select(Shift).where(Shift.activity_day_id == sat.id))] == ["evening"]


def test_missing_template_for_a_weekday_opens_nothing_for_it(base, db, clock):
    tpl = db.scalar(select(RegistrationTemplate).where(RegistrationTemplate.weekday == 4,
                                                       RegistrationTemplate.valid_to.is_(None)))
    tpl.valid_to = clock.now()
    db.commit()
    assert date(2026, 10, 22) not in run(db, at("2026-10-17", "20:00"))


def test_creation_failure_does_not_stop_the_rest_of_the_worker_pass(base, db, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(worker, "ensure_open_dates", boom)
    summary = worker.run_once(at("2026-10-17", "20:00"))
    assert summary["dates_created"] == 0 and "simulated" in summary
