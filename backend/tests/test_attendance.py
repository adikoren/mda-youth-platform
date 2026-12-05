"""Confirmed attendance and the 60-day operational retention (D-97).

A published seat is the starting point of the review, never attendance. Only the date's manager confirms, after
the shift. Only confirmed attendance feeds the last confirmed participation, which survives the purge in the
volunteer summary; a correction by the home-day manager or an admin is never undone by recalculation or purge.
Synthetic users only (tests.conftest.world)."""
import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.accounts.models import VolunteerParticipation
from app.agent.models import ScheduleProposal
from app.audit.models import AuditEvent
from app.cards.models import CardNote, CardNoteShare
from app.days.models import ActivityDay, Shift
from app.mentoring.models import Ride
from app.mentoring.service import progress_for
from app.registration.models import (Invitation, ManagerAddedParticipant, QueueOrder, Registration,
                                     RegistrationChoice, RegistrationRequest)
from app.scheduling.models import (AmbulanceSlot, Assignment, BoardingEntry, ScheduleVersion, ShiftAttendance,
                                   ShiftPairException)
from app.scheduling.retention import PURGED_META, RETENTION, purge_expired
from tests.conftest import Client, at
from tests.helpers import assign, board, publish, register, shift
from tests.test_agent_candidates import PUB, NEXT, by_uid, candidates, mgr, publish_thu, register_next
from tests.test_journal import NEXT_THU, SAT, THU, new_ride

AFTER_PURGE = at("2026-12-20", "12:00")    # THU (15.10) + 60 days has passed


def admin():
    return Client("admin@x.test")


def review(c, shift_id):
    r = c.get(f"/api/manage/shifts/{shift_id}/attendance")
    assert r.status_code == 200, r.text
    return r.json()


def confirm(c, shift_id, entries, revision=0):
    return c.post(f"/api/manage/shifts/{shift_id}/attendance", {"expected_revision": revision, "entries": entries})


def everyone(world, data, **status):
    """Entries for every listed person: attended unless named in status (key -> status)."""
    by_id = {world.uid(k): v for k, v in status.items()}
    return [{"user_id": p["user_id"], "status": by_id.get(p["user_id"], "attended")} for p in data["scheduled"]]


def card(world, key, client=None):
    r = (client or admin()).get(f"/api/people/{world.uid(key)}")
    assert r.status_code == 200, r.text
    return r.json()


def correct(c, world, key, value, reason="נבדק מול יומן התחנה"):
    return c.post(f"/api/people/{world.uid(key)}/participation-correction",
                  {"last_participation": value, "reason": reason})


@pytest.fixture
def thu(world, clock):
    """THU evening published: mentor, youth and trainee seated, trainee2 on the boarding order only. Clock: NEXT."""
    clock.set(PUB)
    ev = publish_thu(world, crew=("thu_mentor", "thu_youth", "thu_trainee"), boarding=("thu_trainee2",))
    clock.set(NEXT)
    return ev["id"]


# ---------- the review and the one-action confirmation ----------

def test_review_starts_from_the_published_schedule_and_is_pending(world, thu):
    data = review(mgr(), thu)
    assert data["state"] == "pending" and data["revision"] == 0 and data["confirmed_at"] is None
    roles = {p["user_id"]: (p["role"], p["status"]) for p in data["scheduled"]}
    assert roles == {world.uid("thu_mentor"): ("seat", None), world.uid("thu_youth"): ("seat", None),
                     world.uid("thu_trainee"): ("seat", None), world.uid("thu_trainee2"): ("boarding", None)}
    assert data["purge_at"].startswith("2026-12-14")


def test_pending_attendance_is_never_inferred(world, thu, db):
    # Published and the date has passed, but nobody confirmed: not attended, not absent.
    for key in ("thu_mentor", "thu_youth"):
        c = card(world, key)
        assert c["last_confirmed_participation"] is None and c["attendance_pending"] == 1
    register_next(world, "thu_mentor")
    _, person = by_uid(world, candidates(world), "thu_mentor")
    assert person["days_since_last_shift"] is None and person["attendance_pending"] == 1
    assert db.scalar(select(func.count()).select_from(ShiftAttendance)) == 0


def test_bulk_confirmation_with_a_no_show_and_a_replacement(world, thu, db):
    c = mgr()
    entries = everyone(world, review(c, thu), thu_youth="absent")
    entries.append({"user_id": world.uid("mon_vol"), "status": "attended", "replaces_user_id": world.uid("thu_youth")})
    r = confirm(c, thu, entries)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["changed"] and data["state"] == "confirmed" and data["revision"] == 1
    assert data["replacements"] == [{"user_id": world.uid("mon_vol"), "full_name": "mon.vol", "level": "youth",
                                     "replaces_user_id": world.uid("thu_youth")}]
    assert card(world, "thu_mentor")["last_confirmed_participation"] == THU
    assert card(world, "thu_trainee2")["last_confirmed_participation"] == THU   # on the boarding order and came
    assert card(world, "thu_youth")["last_confirmed_participation"] is None     # no-show
    assert card(world, "mon_vol")["last_confirmed_participation"] == THU        # replacement
    assert card(world, "thu_mentor")["attendance_pending"] == 0
    audit = db.scalars(select(AuditEvent).where(AuditEvent.action == "attendance_confirm")).all()
    assert len(audit) == 1 and audit[0].actor_user_id == world.users["thu_mgr"].id
    assert audit[0].meta["absent"] == 1 and audit[0].meta["replacements"] == 1


def test_confirmation_must_cover_everyone_and_replacements_are_checked(world, thu):
    c = mgr()
    entries = everyone(world, review(c, thu))
    r = confirm(c, thu, entries[1:])
    assert r.status_code == 400 and r.json()["code"] == "attendance_incomplete"
    r = confirm(c, thu, entries + [{"user_id": world.uid("mon_vol"), "status": "absent"}])
    assert r.json()["code"] == "replacement_absent"
    # A replacement may only stand in for someone marked absent.
    r = confirm(c, thu, entries + [{"user_id": world.uid("mon_vol"), "status": "attended",
                                    "replaces_user_id": world.uid("thu_youth")}])
    assert r.json()["code"] == "bad_replacement"
    r = confirm(c, thu, entries + [{"user_id": world.uid("pending"), "status": "attended"}])
    assert r.json()["code"] == "not_a_volunteer"
    r = confirm(c, thu, [dict(e, replaces_user_id=world.uid("thu_mentor")) if e["user_id"] == world.uid("thu_youth")
                         else e for e in entries])
    assert r.json()["code"] == "bad_replacement"
    assert review(c, thu)["state"] == "pending"   # nothing was written


def test_cannot_confirm_before_the_shift_ends(world, clock):
    clock.set(PUB)
    ev = publish_thu(world)
    clock.set(at(THU, "22:00"))  # the evening ends at 23:00
    r = confirm(mgr(), ev["id"], [])
    assert r.status_code == 409 and r.json()["code"] == "shift_not_ended"
    assert review(mgr(), ev["id"])["state"] == "not_ended"


def test_repeated_confirmation_changes_nothing_and_counts_once(world, thu, db, clock):
    c = mgr()
    entries = everyone(world, review(c, thu))
    assert confirm(c, thu, entries).json()["revision"] == 1
    first = {r.user_id: r.recorded_at for r in db.scalars(select(ShiftAttendance))}
    clock.set(NEXT + timedelta(hours=1))
    again = confirm(c, thu, entries)          # a retry with the revision seen before the first save
    assert again.status_code == 200 and again.json()["changed"] is False and again.json()["revision"] == 1
    db.expire_all()
    assert {r.user_id: r.recorded_at for r in db.scalars(select(ShiftAttendance))} == first
    assert db.scalar(select(func.count()).select_from(ShiftAttendance)) == 4
    assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "attendance_confirm")) == 1
    # A changed confirmation needs the current revision.
    changed = everyone(world, review(c, thu), thu_youth="absent")
    assert confirm(c, thu, changed, revision=0).json()["code"] == "stale_attendance"
    assert confirm(c, thu, changed, revision=1).json()["revision"] == 2
    db.expire_all()
    rows = {r.user_id: r.recorded_at for r in db.scalars(select(ShiftAttendance))}
    assert rows[world.users["thu_youth"].id] > first[world.users["thu_youth"].id]       # only the changed row moved
    assert rows[world.users["thu_mentor"].id] == first[world.users["thu_mentor"].id]


def test_republication_never_rewrites_confirmed_attendance(world, thu, db):
    c = mgr()
    assert confirm(c, thu, everyone(world, review(c, thu))).status_code == 200
    # The schedule is republished afterwards without the youth volunteer.
    board(c, world.day(THU))
    assert c.post(f"/api/manage/shifts/{thu}/unassign", {"user_id": world.uid("thu_youth")}).status_code == 200
    assert publish(c, world.day(THU)).status_code == 200
    data = review(c, thu)
    youth = next(p for p in data["scheduled"] if p["user_id"] == world.uid("thu_youth"))
    assert youth["status"] == "attended" and youth["removed_since_confirmation"] and youth["role"] is None
    assert card(world, "thu_youth")["last_confirmed_participation"] == THU
    # A new confirmation must still name the person: dropping them is never silent.
    without = [e for e in everyone(world, data) if e["user_id"] != world.uid("thu_youth")]
    assert confirm(c, thu, without, revision=1).json()["code"] == "attendance_incomplete"


# ---------- permissions ----------

def test_only_the_dates_manager_confirms_including_saturday_scope(world, thu, clock):
    entries = everyone(world, review(mgr(), thu))
    assert confirm(Client("sat.mgr@x.test"), thu, entries).status_code == 404       # manages Saturday only
    assert confirm(Client("youthmgr@x.test"), thu, entries).status_code == 403      # knows the date, not its manager
    assert confirm(Client("thu.mentor@x.test"), thu, entries).status_code == 404    # volunteer
    assert Client("thu.mentor@x.test").get("/api/manage/attendance/pending").status_code in (403, 404) or \
        Client("thu.mentor@x.test").get("/api/manage/attendance/pending").json() == []
    assert confirm(admin(), thu, entries).status_code == 200                           # audited override

    # Saturday: the Saturday manager confirms; the Thursday manager cannot.
    clock.set(at("2026-10-14", "21:00"))
    assert register(Client("thu.youth@x.test"), world.day(SAT), morning=True).status_code == 200
    s = Client("sat.mgr@x.test")
    morning = shift(board(s, world.day(SAT)), "morning")
    assert assign(s, morning["slots"][0]["slot_key"], world.uid("thu_youth")).status_code == 201
    assert publish(s, world.day(SAT)).status_code == 200
    clock.set(NEXT)
    sat_entries = everyone(world, review(s, morning["id"]))
    assert confirm(mgr(), morning["id"], sat_entries).status_code == 404   # manages Thursday only
    assert [p["kind"] for p in s.get("/api/manage/attendance/pending").json()] == ["morning"]
    assert confirm(s, morning["id"], sat_entries).status_code == 200
    assert card(world, "thu_youth")["last_confirmed_participation"] == SAT


# ---------- pending list and purge ----------

def test_pending_confirmations_are_listed_until_the_purge_and_never_inferred(world, thu, db, clock):
    pending = mgr().get("/api/manage/attendance/pending").json()
    assert [(p["date"], p["kind"], p["scheduled"]) for p in pending] == [(THU, "evening", 4)]
    assert pending[0]["days_left"] == 56   # purged 14.12 at 23:00
    assert Client("sat.mgr@x.test").get("/api/manage/attendance/pending").json() == []
    result = purge_expired(db, AFTER_PURGE)
    assert result["days"] >= 1 and result["attendance_unconfirmed_shifts"] >= 1
    clock.set(AFTER_PURGE)
    assert mgr().get("/api/manage/attendance/pending").json() == []
    assert confirm(mgr(), thu, []).json()["code"] == "attendance_expired"
    assert card(world, "thu_mentor")["last_confirmed_participation"] is None       # never inferred
    assert db.scalar(select(func.count()).select_from(VolunteerParticipation)) == 0


def test_last_confirmed_participation_survives_the_purge(world, thu, db, clock):
    c = mgr()
    assert confirm(c, thu, everyone(world, review(c, thu), thu_youth="absent")).status_code == 200
    result = purge_expired(db, AFTER_PURGE)
    assert result["volunteers_updated"] == 3 and result["attendance"] == 4
    assert db.scalar(select(func.count()).select_from(ShiftAttendance)) == 0
    assert db.scalar(select(func.count()).select_from(Assignment)) == 0
    clock.set(AFTER_PURGE)
    assert card(world, "thu_mentor")["last_confirmed_participation"] == THU
    assert card(world, "thu_youth")["last_confirmed_participation"] is None
    # The summary holds a date only: nothing about the shift, crew or ambulance.
    row = db.get(VolunteerParticipation, world.users["thu_mentor"].id)
    assert row.carried_date == date.fromisoformat(THU) and row.corrected_at is None
    assert purge_expired(db, AFTER_PURGE)["days"] == 0      # idempotent
    db.expire_all()
    assert db.get(VolunteerParticipation, world.users["thu_mentor"].id).carried_date == date.fromisoformat(THU)
    assert db.get(Shift, uuid.UUID(thu)).attendance_confirmed_at is not None    # the stamp stays with the shift


# ---------- corrections ----------

def test_correction_before_the_purge_wins_and_the_purge_does_not_undo_it(world, thu, db, clock):
    c = mgr()
    assert confirm(c, thu, everyone(world, review(c, thu))).status_code == 200
    clock.set(NEXT + timedelta(hours=1))
    r = correct(c, world, "thu_mentor", "2026-10-01")
    assert r.status_code == 200, r.text
    got = card(world, "thu_mentor", client=c)
    assert got["last_confirmed_participation"] == "2026-10-01"
    assert got["participation_correction"]["reason"] == "נבדק מול יומן התחנה"
    assert got["participation_correction"]["by"] == "thu.mgr"
    purge_expired(db, AFTER_PURGE)
    clock.set(AFTER_PURGE)
    assert card(world, "thu_mentor")["last_confirmed_participation"] == "2026-10-01"
    assert card(world, "thu_youth")["last_confirmed_participation"] == THU      # not corrected: folded in
    audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "participation_correction"))
    assert audit.meta == {"from": THU, "to": "2026-10-01"} and audit.object_id == world.uid("thu_mentor")


def test_correction_after_the_purge_and_later_attendance_moves_it_forward(world, thu, db, clock):
    c = mgr()
    assert confirm(c, thu, everyone(world, review(c, thu))).status_code == 200
    nxt = shift(board(c, world.day(NEXT_THU)), "evening")          # NEXT_THU (22.10) published, not yet happened
    assert assign(c, nxt["slots"][0]["slot_key"], world.uid("thu_mentor")).status_code == 201
    assert publish(c, world.day(NEXT_THU)).status_code == 200
    later = at("2026-12-15", "12:00")                                # THU purged, NEXT_THU still retained
    assert purge_expired(db, later)["days"] >= 1
    clock.set(later)
    c = mgr()  # a fresh session: sessions last 30 days
    # After the purge nothing links the volunteer to a managed date any more; the home-day manager still sees the
    # card (D-98) and may correct it.
    assert c.get(f"/api/people/{world.uid('thu_youth')}").status_code == 200
    assert correct(c, world, "thu_youth", None, "הגיע/ה רק לתדריך").status_code == 200
    assert card(world, "thu_youth")["last_confirmed_participation"] is None
    assert correct(admin(), world, "thu_mentor", "2026-09-30").status_code == 200
    assert card(world, "thu_mentor")["last_confirmed_participation"] == "2026-09-30"
    # Attendance confirmed after the correction moves the date forward again.
    clock.set(later + timedelta(minutes=5))
    assert confirm(c, nxt["id"], everyone(world, review(c, nxt["id"]))).status_code == 200
    assert card(world, "thu_mentor")["last_confirmed_participation"] == NEXT_THU
    purge_expired(db, at("2027-01-30", "12:00"))
    clock.set(at("2027-01-30", "12:00"))
    assert card(world, "thu_mentor")["last_confirmed_participation"] == NEXT_THU


def test_correction_permissions_and_validation(world, thu, clock):
    assert correct(Client("sat.mgr@x.test"), world, "thu_mentor", "2026-10-01").status_code in (403, 404)
    assert correct(Client("youthmgr@x.test"), world, "thu_mentor", "2026-10-01").status_code == 403
    assert correct(Client("thu.mentor@x.test"), world, "thu_mentor", "2026-10-01").status_code == 403  # self
    assert correct(mgr(), world, "thu_mentor", "2026-10-01", reason="  ").json()["code"] == "reason_required"
    assert correct(mgr(), world, "thu_mentor", "2026-12-31").json()["code"] == "future_date"
    assert correct(mgr(), world, "mon_vol", "2026-10-01").status_code in (403, 404)  # not their home day
    assert card(world, "thu_mentor", client=mgr())["can_correct_participation"] is True
    assert card(world, "thu_mentor", client=Client("youthmgr@x.test"))["can_correct_participation"] is False
    own = Client("thu.mentor@x.test").get(f"/api/people/{world.uid('thu_mentor')}").json()
    assert "last_confirmed_participation" not in own and "participation_correction" not in own


# ---------- mentoring statistics are untouched ----------

def test_case_counts_and_corrections_are_unchanged_by_attendance_and_purge(world, db, clock):
    clock.set(PUB)
    ev = publish_thu(world, crew=("thu_mentor", "thu_trainee"))
    clock.set(at(THU, "18:00"))
    rid, r = new_ride(Client("thu.trainee@x.test"), world, shift_id=ev["id"], description="סחרחורת")
    assert r.status_code == 201, r.text
    clock.set(NEXT)
    assert mgr().post(f"/api/journal/trainees/{world.uid('thu_trainee')}/corrections",
                      {"count_delta": 2, "reason": "מקרים מלפני המערכת"}).status_code == 201
    uid = world.users["thu_trainee"].id
    before = progress_for(db, [uid])[uid]
    assert before["ride_count"] == 3
    c = mgr()
    assert confirm(c, ev["id"], everyone(world, review(c, ev["id"]))).status_code == 200
    assert progress_for(db, [uid])[uid] == before
    purge_expired(db, AFTER_PURGE)
    db.expire_all()
    assert progress_for(db, [uid])[uid] == before
    assert db.get(Ride, uuid.UUID(rid)) is not None
    clock.set(AFTER_PURGE)
    assert card(world, "thu_trainee")["progress"] == before


# ---------- complete operational cleanup ----------

def test_purge_removes_every_operational_row_and_strips_old_scheduling_audit(world, db, clock):
    clock.set(PUB)
    assert register(Client("thu.youth@x.test"), world.day(THU), evening=True).status_code == 200
    ev = publish_thu(world, crew=("thu_mentor", "thu_trainee"), boarding=("thu_trainee2",))
    c = mgr()
    assert c.post(f"/api/manage/shifts/{ev['id']}/participants", {"user_id": world.uid("mon_vol")}).status_code == 201
    assert c.post(f"/api/manage/days/{world.day(THU)}/invitations",
                  {"user_id": world.uid("mon_trainee")}).status_code == 201
    day = world.days[THU]
    db.add(QueueOrder(shift_id=uuid.UUID(ev["id"]), user_id=world.users["thu_youth"].id, rank=1.0, updated_at=PUB))
    db.add(RegistrationRequest(id=uuid.uuid4(), user_id=world.users["mon_vol"].id, activity_day_id=day.id,
                               shift_id=uuid.UUID(ev["id"]), message="אפשר להצטרף?", created_at=PUB))
    db.add(ShiftPairException(activity_day_id=day.id, user_id=world.users["thu_trainee"].id,
                              pair="reinforcement_evening", approved_by_id=world.users["thu_mgr"].id, approved_at=PUB))
    parent = ScheduleProposal(activity_day_id=day.id, kind="fill", status="superseded",
                              created_by_id=world.users["thu_mgr"].id, created_at=PUB,
                              manager_instructions="נסיבות", feedback="משוב", candidates={"people": {"m1": {}}},
                              id_map={"people": {"m1": str(world.users["thu_mentor"].id)}},
                              payload={"explanations": [{"text": "הסבר"}]})
    db.add(parent)
    db.flush()
    db.add(ScheduleProposal(activity_day_id=day.id, kind="fill", status="ready", parent_id=parent.id, revision=2,
                            created_by_id=world.users["thu_mgr"].id, created_at=PUB, feedback="משוב 2",
                            candidates={}, id_map={}, payload={}))
    # Mentoring and card data on the same date must survive.
    m = world.users["thu_mgr"].id
    note = CardNote(subject_id=world.users["thu_trainee"].id, kind="guidance", content="להצמיד חונך מנוסה",
                    created_by_id=m, created_at=PUB, updated_by_id=m, updated_at=PUB)
    db.add(note)
    db.flush()
    db.add(CardNoteShare(note_id=note.id, shared_with_id=world.users["sat_mgr"].id, activity_day_id=day.id,
                         starts_at=PUB, ends_at=PUB + timedelta(days=5), shared_by_id=m, created_at=PUB))
    # Audit: an old scheduling entry, a recent one, and an unrelated old one.
    old = AFTER_PURGE - RETENTION - timedelta(days=1)
    db.add(AuditEvent(actor_user_id=world.users["thu_mgr"].id, action="draft_assign", object_type="schedule_version",
                      object_id=str(uuid.uuid4()), meta={"user": world.uid("thu_mentor"), "slot_key": "x"},
                      created_at=old))
    db.add(AuditEvent(actor_user_id=world.users["thu_mgr"].id, action="draft_assign", object_type="schedule_version",
                      object_id="recent", meta={"user": world.uid("thu_mentor")}, created_at=AFTER_PURGE))
    db.add(AuditEvent(actor_user_id=world.users["thu_mgr"].id, action="level_change", object_type="user",
                      object_id=world.uid("thu_youth"), meta={"level": "youth"}, created_at=old))
    db.commit()

    def count(model, *where):
        db.expire_all()
        return db.scalar(select(func.count()).select_from(model).where(*where))

    assert count(BoardingEntry) > 0 and count(Registration) > 0 and count(Invitation) > 0
    result = purge_expired(db, AFTER_PURGE)
    assert result["proposals"] == 2
    shifts = select(Shift.id).where(Shift.activity_day_id == day.id)
    assert count(ScheduleProposal) == 0
    assert count(BoardingEntry) == 0 and count(Assignment) == 0 and count(AmbulanceSlot) == 0
    assert count(Registration, Registration.activity_day_id == day.id) == 0
    assert count(RegistrationChoice, RegistrationChoice.shift_id.in_(shifts)) == 0
    assert count(RegistrationRequest) == 0 and count(Invitation, Invitation.activity_day_id == day.id) == 0
    assert count(QueueOrder) == 0 and count(ShiftPairException) == 0
    assert count(ManagerAddedParticipant, ManagerAddedParticipant.shift_id.in_(shifts)) == 0
    assert count(ShiftAttendance) == 0
    # Kept: the date, its shifts, version headers, card notes and their share.
    assert count(Shift, Shift.activity_day_id == day.id) > 0
    assert count(ScheduleVersion, ScheduleVersion.activity_day_id == day.id) > 0
    assert count(CardNote) == 1 and count(CardNoteShare) == 1
    assert db.get(ActivityDay, day.id).retention_purged_at is not None
    # Audit: old scheduling payloads stripped; recent and unrelated entries unchanged.
    stripped = db.scalars(select(AuditEvent).where(AuditEvent.action == "draft_assign",
                                                   AuditEvent.created_at == old)).one()
    assert stripped.meta == PURGED_META and stripped.object_id is None
    assert stripped.actor_user_id == world.users["thu_mgr"].id
    assert db.scalars(select(AuditEvent).where(AuditEvent.object_id == "recent")).one().meta == \
        {"user": world.uid("thu_mentor")}
    unrelated = db.scalars(select(AuditEvent).where(AuditEvent.action == "level_change",
                                                    AuditEvent.created_at == old)).one()
    assert unrelated.meta == {"level": "youth"} and unrelated.object_id == world.uid("thu_youth")
    assert purge_expired(db, AFTER_PURGE)["audit_stripped"] == 0      # idempotent


def test_day_manager_always_sees_home_day_volunteers_cards(world, clock):
    """D-98: no registration or seat is needed for the home-day manager; other managers' scope is unchanged."""
    clock.set(NEXT)
    url = f"/api/people/{world.uid('thu_youth')}"
    got = mgr().get(url)
    assert got.status_code == 200 and "last_confirmed_participation" in got.json()
    assert Client("sat.mgr@x.test").get(url).status_code == 404           # not their home day, no shared date
    assert mgr().get(f"/api/people/{world.uid('mon_vol')}").status_code == 404   # another day's volunteer
    assert Client("thu.trainee@x.test").get(url).status_code == 404       # volunteers: unchanged
