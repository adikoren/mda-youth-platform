"""Regression: a volunteer who cancelled their own published assignment must not be reported again by a later
publication (the cancellation is history; it is not a manager change).

Rules used (D-62): a publication notifies people only for real changes to the schedule. A person who is not in
the live schedule of the previous publication cannot be 'unassigned' by a later one.
"""
from sqlalchemy import select

from app.notifications.models import OutboxMessage
from tests.conftest import Client, at
from tests.helpers import assign, board, publish, register, shift
from tests.test_cancellation import BEFORE_PUBLICATION, THU, cancel, evening_row, publish_with


def _events(db, version_id: str, user_id) -> list[str]:
    db.expire_all()
    rows = db.scalars(select(OutboxMessage).where(
        OutboxMessage.dedup_key.like(f"publication:{version_id}:%"),
        OutboxMessage.recipient_user_id == user_id)).all()
    return sorted(m.event_type for m in rows)


def test_unrelated_republication_does_not_report_self_cancelled_volunteer(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_youth", "thu_trainee"])  # youth assigned; trainee registered and waiting
    youth, trainee = world.uid("thu_youth"), world.uid("thu_trainee")

    r = cancel(Client("thu.youth@x.test"), evening_row(db).id)
    assert r.status_code == 200 and r.json()["published_cancelled"] is True, r.text

    mgr = Client("thu.mgr@x.test")
    ev = shift(board(mgr, world.day(THU)), "evening")
    free = [s for s in ev["slots"] if not s.get("assigned_user_id")]
    assert assign(mgr, free[0]["slot_key"], str(trainee)).status_code in (200, 201)
    pub = publish(mgr, world.day(THU))
    assert pub.status_code == 200, pub.text
    version = pub.json()["published_version_id"]

    assert _events(db, version, youth) == []           # cancelled volunteer: nothing
    assert _events(db, version, trainee) == ["assigned"]  # the real change still reaches its recipient


def test_manager_removal_still_notifies_unassigned(world, db, clock):
    # Control: the fix must not hide genuine removals.
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_youth"])
    youth = world.uid("thu_youth")
    mgr = Client("thu.mgr@x.test")
    board(mgr, world.day(THU))
    assert mgr.post(f"/api/manage/shifts/{evening_row(db).id}/unassign", {"user_id": str(youth)}).status_code == 200
    pub = publish(mgr, world.day(THU))
    assert pub.status_code == 200, pub.text
    assert _events(db, pub.json()["published_version_id"], youth) == ["unassigned"]


def test_cancelled_volunteer_reassigned_by_manager_is_assigned_not_unassigned(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_youth", "thu_trainee"])
    youth = world.uid("thu_youth")
    assert cancel(Client("thu.youth@x.test"), evening_row(db).id).status_code == 200
    mgr = Client("thu.mgr@x.test")
    ev = shift(board(mgr, world.day(THU)), "evening")
    free = [s for s in ev["slots"] if not s.get("assigned_user_id")]
    assert assign(mgr, free[0]["slot_key"], str(youth)).status_code in (200, 201)
    pub = publish(mgr, world.day(THU))
    assert pub.status_code == 200, pub.text
    assert _events(db, pub.json()["published_version_id"], youth) == ["assigned"]


def test_republication_without_any_edit_is_refused(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_youth"])
    cancel(Client("thu.youth@x.test"), evening_row(db).id)
    mgr = Client("thu.mgr@x.test")
    board(mgr, world.day(THU))
    pub = publish(mgr, world.day(THU))
    assert pub.status_code == 409 and pub.json()["code"] == "nothing_to_publish", pub.text


def test_crewmate_of_a_self_cancelled_volunteer_is_told_the_crew_changed(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    for key in ("thu_youth", "thu_mentor", "thu_trainee"):
        assert register(Client(world.users[key].email), world.day(THU), evening=True).status_code == 200
    mgr = Client("thu.mgr@x.test")
    ambulance = shift(board(mgr, world.day(THU)), "evening")["slots"][0]["slot_key"]
    youth, mentor, trainee = (world.uid(k) for k in ("thu_youth", "thu_mentor", "thu_trainee"))
    assert assign(mgr, ambulance, str(youth)).status_code in (200, 201)
    assert assign(mgr, ambulance, str(mentor)).status_code in (200, 201)
    assert publish(mgr, world.day(THU)).status_code == 200

    assert cancel(Client("thu.youth@x.test"), evening_row(db).id).status_code == 200
    ev = shift(board(mgr, world.day(THU)), "evening")
    other = [s for s in ev["slots"] if s["slot_key"] != ambulance][0]
    assert assign(mgr, other["slot_key"], str(trainee)).status_code in (200, 201)
    pub = publish(mgr, world.day(THU))
    assert pub.status_code == 200, pub.text
    version = pub.json()["published_version_id"]

    assert _events(db, version, mentor) == ["schedule_changed"]
    assert _events(db, version, youth) == []
