"""Proposal versions, locks, repairs and publication (D-96): one-run feedback that never becomes card guidance, locks
that are never silently dropped, local repair that leaves unrelated seats alone, a broader change only when local
repair cannot fix a crew, stale and superseded versions refused at apply, the published schedule unchanged until the
manager publishes, notifications only on publication and never twice, and the whole manager flow end to end."""
import json
import uuid

import pytest
from sqlalchemy import func, select

from app.agent.models import ScheduleProposal
from app.agent.proposals import run_next_queued
from app.cards.models import CardNote
from app.notifications.models import OutboxMessage
from tests.conftest import Client, at
from tests.helpers import assign, board, publish, register, shift
from tests.test_agent_selection import FakeModel, answer, amb, reason, sid

NEXT = at("2026-10-19", "21:00")   # Monday
THU = "2026-10-22"


def mgr():
    return Client("thu.mgr@x.test")


def reg(world, key, **choices):
    assert register(Client(world.users[key].email), world.day(THU), **choices).status_code == 200


def capacities(c, b, kind, caps):
    for sl, n in zip(shift(b, kind)["slots"], caps):
        assert c.patch(f"/api/manage/slots/{sl['slot_key']}", {"capacity": n}).status_code == 200


def run(db, fake=None):
    assert run_next_queued(db, NEXT, **({"llm_factory": lambda: fake} if fake else {})) is not None


def get(c, pid):
    r = c.get(f"/api/manage/proposals/{pid}")
    assert r.status_code == 200, r.text
    return r.json()


def generate(c, world, db, fake=None, circumstances=None):
    r = c.post(f"/api/manage/days/{world.day(THU)}/proposals", {"circumstances": circumstances} if circumstances else None)
    assert r.status_code == 202, r.text
    run(db, fake)
    return get(c, r.json()["id"])


def repair(c, world, db, fake=None, **body):
    r = c.post(f"/api/manage/days/{world.day(THU)}/repairs", body)
    assert r.status_code == 202, r.text
    run(db, fake)
    return get(c, r.json()["id"])


def revise(c, db, p, fake=None, **body):
    r = c.post(f"/api/manage/proposals/{p['id']}/revise", body)
    assert r.status_code == 202, r.text
    run(db, fake)
    return get(c, r.json()["id"])


def crew(c, world, kind="evening"):
    b = c.get(f"/api/manage/days/{world.day(THU)}/board").json()
    return {sl["slot_key"]: sorted(x["user_id"] for x in sl["crew"]) for sl in shift(b, kind)["slots"]}


def placements(p, kind="evening"):
    return {x["user_id"]: x for x in next(s for s in p["proposal"]["shifts"] if s["kind"] == kind)["placements"]}


def ops(p, op):
    return [c for c in p["proposal"]["changes"] if c["op"] == op]


def outbox(db):
    db.expire_all()
    return db.scalar(select(func.count()).select_from(OutboxMessage).where(
        OutboxMessage.event_type != "volunteer_cancelled"))


@pytest.fixture
def thursday(world, clock):
    clock.set(NEXT)
    for key in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"):
        reg(world, key, evening=True)
    b = board(mgr(), world.day(THU))
    capacities(mgr(), b, "reinforcement", [0, 0, 0])
    return b


# ---------------- versions: feedback, locks, diff ----------------

def test_a_revision_keeps_versions_locks_and_one_run_feedback(world, db, thursday):
    c = mgr()
    capacities(c, thursday, "evening", [2, 0])     # 2 places, 4 candidates: competition
    m1, y1 = sid(db, world, THU, "thu_mentor"), sid(db, world, THU, "thu_youth")
    t1 = sid(db, world, THU, "thu_trainee")
    v1 = generate(c, world, db, FakeModel(lambda req: answer(req, {"evening": {m1: amb(req), y1: amb(req)}})))
    mentor_seat = placements(v1)[world.uid("thu_mentor")]
    feedback = "Prefer a trainee instead of the youth volunteer this time"
    fake = FakeModel(lambda req: answer(req, {"evening": {}}, boarding=[t1]))
    v2 = revise(c, db, v1, fake, feedback=feedback,
                locks=[{"user_id": world.uid("thu_mentor"), "shift": "evening", "slot_key": mentor_seat["slot_key"]}])
    assert v2["revision"] == 2 and v2["parent_id"] == v1["id"] and v2["feedback"] == feedback
    assert get(c, v1["id"])["status"] == "superseded"
    req = fake.requests[0]
    assert feedback in fake.raw[0] and req["previous_version"]["seats"]["evening"][m1]
    assert sid(db, world, THU, "thu_mentor") in req["shifts"][0]["ambulances"][0]["seated"]  # the lock is fixed
    assert m1 not in req["shifts"][0]["candidates"]
    assert placements(v2)[world.uid("thu_mentor")]["source"] == "locked"
    assert world.uid("thu_trainee") in placements(v2) and world.uid("thu_youth") not in placements(v2)
    diff = c.get(f"/api/manage/proposals/{v2['id']}/diff").json()
    assert {(x["op"], x["user_id"]) for x in diff["removed"]} >= {("add", world.uid("thu_youth"))}
    assert {(x["op"], x["user_id"]) for x in diff["added"]} >= {("add", world.uid("thu_trainee")),
                                                                ("boarding_add", world.uid("thu_trainee"))}
    assert db.scalar(select(func.count()).select_from(CardNote)) == 0   # feedback never becomes card guidance
    assert c.post(f"/api/manage/proposals/{v1['id']}/apply").json()["code"] == "proposal_superseded"
    assert c.post(f"/api/manage/proposals/{v2['id']}/apply").json()["seats_added"] == 2


def test_a_lock_that_no_longer_holds_is_a_conflict_not_dropped_silently(world, db, thursday):
    c = mgr()
    v1 = generate(c, world, db)
    seat = placements(v1)[world.uid("thu_youth")]
    r = c.post(f"/api/manage/proposals/{v1['id']}/revise",
               {"locks": [{"user_id": world.uid("thu_youth"), "shift": "evening", "slot_key": seat["slot_key"]}]})
    assert r.status_code == 202
    reg(world, "thu_youth", evening=False)          # withdraws before the revision is built
    run(db)
    v2 = get(c, r.json()["id"])
    assert [x["code"] for x in v2["proposal"]["conflicts"]] == ["lock_invalid"]
    assert world.uid("thu_youth") not in placements(v2)
    assert any(e["decision"] == "conflict" and e["subject"] == world.uid("thu_youth")
               for e in v2["proposal"]["explanations"])


def test_only_seats_of_the_current_version_can_be_locked(world, db, thursday):
    c = mgr()
    v1 = generate(c, world, db)
    r = c.post(f"/api/manage/proposals/{v1['id']}/revise",
               {"locks": [{"user_id": world.uid("mon_vol"), "shift": "evening", "slot_key": str(uuid.uuid4())}]})
    assert r.status_code == 400 and r.json()["code"] == "bad_lock"


def test_a_stale_version_is_refused_and_nothing_is_written(world, db, thursday):
    c = mgr()
    v1 = generate(c, world, db)
    reg(world, "thu_trainee2", evening=False)
    before = crew(c, world)
    r = c.post(f"/api/manage/proposals/{v1['id']}/apply")
    assert r.status_code == 409 and r.json()["code"] == "proposal_stale"
    assert crew(c, world) == before


# ---------------- repair: local first ----------------

def test_local_repair_replaces_only_the_invalid_seat(world, db, thursday):
    c = mgr()
    ev = shift(thursday, "evening")
    first, second = ev["slots"][0]["slot_key"], ev["slots"][1]["slot_key"]
    capacities(c, thursday, "evening", [2, 2])
    reg(world, "thu_mgr", evening=True)
    assert assign(c, first, world.uid("thu_mentor")).status_code == 201
    assert assign(c, first, world.uid("thu_youth")).status_code == 201
    assert assign(c, second, world.uid("thu_mgr")).status_code == 201       # every crew has a mentor
    assert assign(c, second, world.uid("thu_trainee")).status_code == 201
    reg(world, "thu_youth", evening=False)            # cancelled registration: the seat is no longer valid
    assert c.post(f"/api/manage/shifts/{ev['id']}/participants", {"user_id": world.uid("mon_vol")}).status_code == 201
    before = crew(c, world)
    y_mon = sid(db, world, THU, "mon_vol")
    # One freed place, two candidates (mon_vol, thu_trainee2): the agent chooses, only for that place.
    fake = FakeModel(lambda req: answer(req, {"evening": {y_mon: amb(req)}}))
    p = repair(c, world, db, fake)
    assert [(x["user_id"], x["reason"]) for x in ops(p, "remove")] == [(world.uid("thu_youth"), "removed_not_in_pool")]
    assert {x["user_id"] for x in ops(p, "add")} == {world.uid("mon_vol")}
    assert [a["free"] for a in fake.requests[0]["shifts"][0]["ambulances"]] == [1, 0]
    assert ops(p, "move") == [] and p["proposal"]["repair"]["broader"] == 0
    assert crew(c, world) == before                     # nothing applied yet
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").status_code == 200
    after = crew(c, world)
    assert world.uid("thu_youth") not in after[first] and world.uid("thu_mentor") in after[first]
    assert world.uid("thu_trainee") in after[second]    # unrelated seats untouched
    assert world.uid("mon_vol") in {u for us in after.values() for u in us}


def test_a_locked_invalid_seat_is_flagged_not_removed(world, db, thursday):
    c = mgr()
    ev = shift(thursday, "evening")
    first = ev["slots"][0]["slot_key"]
    assert assign(c, first, world.uid("thu_youth")).status_code == 201
    reg(world, "thu_youth", evening=False)
    p = repair(c, world, db, locks=[{"user_id": world.uid("thu_youth"), "shift": "evening", "slot_key": first}])
    assert ops(p, "remove") == []
    assert [x["code"] for x in p["proposal"]["conflicts"]] == ["lock_invalid"]
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").status_code == 200
    assert world.uid("thu_youth") in crew(c, world)[first]   # never silently unlocked


def test_broader_change_only_when_local_repair_cannot_fix_the_crew(world, db, thursday):
    c = mgr()
    ev = shift(thursday, "evening")
    first, second = ev["slots"][0]["slot_key"], ev["slots"][1]["slot_key"]
    reg(world, "thu_mgr", evening=True)                 # a second mentor
    assert assign(c, first, world.uid("thu_trainee")).status_code == 201
    assert assign(c, second, world.uid("thu_mentor")).status_code == 201
    assert assign(c, second, world.uid("thu_mgr")).status_code == 201
    reg(world, "thu_youth", evening=False)
    reg(world, "thu_trainee2", evening=False)           # nobody else is available: local repair cannot help
    p = repair(c, world, db)
    moves = ops(p, "move")
    assert len(moves) == 1 and moves[0]["scope"] == "broader" and moves[0]["to_slot_key"] == first
    e = next(x for x in p["proposal"]["explanations"] if x["decision"] == "moved")
    assert e["codes"] == ["moved_for_mentor"] and e["limitation"]
    after_first = next(cw for cw in p["proposal"]["shifts"][0]["crews"] if cw["slot_key"] == first)["after"]
    assert world.uid("thu_trainee") in after_first and len(after_first) == 2
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").json()["moved"] == 1
    # With both mentors locked there is no broader fix, and the repair says why.
    moved = moves[0]["user_id"]
    locks = [{"user_id": moved, "shift": "evening", "slot_key": first},
             {"user_id": world.uid("thu_mentor") if moved != world.uid("thu_mentor") else world.uid("thu_mgr"),
              "shift": "evening", "slot_key": second}]
    assert c.post(f"/api/manage/shifts/{ev['id']}/move", {"user_id": moved, "to_slot_key": second}).status_code == 200
    q = repair(c, world, db, locks=[{**lk, "slot_key": second} for lk in locks])
    assert ops(q, "move") == []
    assert any(x["codes"] == ["no_broader_fix"] and x["limitation"] for x in q["proposal"]["explanations"])


def test_repair_scope_keeps_other_people(world, db, thursday):
    c = mgr()
    ev = shift(thursday, "evening")
    first = ev["slots"][0]["slot_key"]
    for k in ("thu_youth", "thu_trainee"):
        assert assign(c, first, world.uid(k)).status_code == 201
    reg(world, "thu_youth", evening=False)
    reg(world, "thu_trainee", evening=False)
    p = repair(c, world, db, user_ids=[world.uid("thu_trainee")])
    assert [x["user_id"] for x in ops(p, "remove")] == [world.uid("thu_trainee")]


# ---------------- after publication ----------------

def test_repair_after_publication_changes_nothing_until_the_manager_publishes(world, db, thursday):
    c = mgr()
    ev = shift(thursday, "evening")
    first = ev["slots"][0]["slot_key"]
    for k in ("thu_mentor", "thu_youth"):
        assert assign(c, first, world.uid(k)).status_code == 201
    assert publish(c, world.day(THU)).status_code == 200
    published = Client("thu.mentor@x.test").get(f"/api/schedule/{world.day(THU)}").json()
    sent_at_first_publication = outbox(db)
    assert Client("thu.youth@x.test").post(f"/api/shifts/{ev['id']}/cancel", {}).json()["published_cancelled"] is True
    c = mgr()
    board(c, world.day(THU))
    assert c.post(f"/api/manage/shifts/{ev['id']}/participants", {"user_id": world.uid("mon_vol")}).status_code == 201
    p = repair(c, world, db)
    assert {x["user_id"] for x in ops(p, "add")} >= {world.uid("mon_vol")}
    before_apply = outbox(db)
    assert before_apply >= sent_at_first_publication
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").status_code == 200
    # Applied to the draft only: the published schedule is the same, and nobody was notified.
    assert Client("thu.mentor@x.test").get(f"/api/schedule/{world.day(THU)}").json()["revision"] == published["revision"]
    assert outbox(db) == before_apply
    r = publish(c, world.day(THU))
    assert r.status_code == 200
    db.expire_all()
    rows = db.scalars(select(OutboxMessage).where(OutboxMessage.dedup_key.like(f"publication:%"))).all()
    newest = max(int((m.payload or {}).get("revision", 0)) for m in rows)
    mine = {m.recipient_user_id: m.event_type for m in rows if (m.payload or {}).get("revision") == newest}
    assert mine[world.users["mon_vol"].id] == "assigned"           # the person the repair added
    # Retrying the same publication's notifications adds nothing (dedup per version and person).
    from app.days.models import ActivityDay
    from app.scheduling import service
    day = db.get(ActivityDay, world.days[THU].id)
    shifts = {s.id: s for s in service.day_shifts(db, day.id)}
    versions = sorted({m.dedup_key.split(":")[1] for m in rows})
    count = outbox(db)
    from app.scheduling.models import ScheduleVersion
    newest_version = db.get(ScheduleVersion, day.latest_published_version_id)
    previous = [v for v in versions if v != str(newest_version.id)]
    service._publication_notifications(db, day, shifts, uuid.UUID(previous[0]) if previous else None, newest_version, NEXT)
    db.commit()
    assert outbox(db) == count


# ---------------- the whole manager flow ----------------

def test_generate_review_refine_apply_publish(world, db, thursday):
    c = mgr()
    capacities(c, thursday, "evening", [2, 1])        # 3 places, 4 candidates
    m1, y1, t1, t2 = (sid(db, world, THU, k) for k in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"))
    first = lambda req: answer(req, {"evening": {m1: amb(req), y1: amb(req)}}, boarding=[t2])
    v1 = generate(c, world, db, FakeModel(first), circumstances="One ambulance leaves at 22:00")
    assert v1["status"] == "ready" and v1["circumstances"] == "One ambulance leaves at 22:00"
    assert all(e["source"] in ("agent", "rule") for e in v1["proposal"]["explanations"])
    seat = placements(v1)[world.uid("thu_mentor")]
    second = lambda req: answer(req, {"evening": {y1: amb(req, i=1)}}, boarding=[t1])
    v2 = revise(c, db, v1, FakeModel(second), feedback="Take thu_trainee, not thu_trainee2",
                locks=[{"user_id": world.uid("thu_mentor"), "shift": "evening", "slot_key": seat["slot_key"]}])
    assert set(placements(v2)) == {world.uid("thu_mentor"), world.uid("thu_youth"), world.uid("thu_trainee")}
    assert outbox(db) == 0
    assert c.post(f"/api/manage/proposals/{v2['id']}/apply").json()["seats_added"] == 3
    assert outbox(db) == 0                            # apply never notifies
    assert Client("thu.youth@x.test").get(f"/api/schedule/{world.day(THU)}").status_code == 404  # not published
    assert publish(c, world.day(THU)).status_code == 200
    assert outbox(db) > 0
    got = Client("thu.trainee@x.test").get(f"/api/schedule/{world.day(THU)}")
    assert got.status_code == 200
    assert world.uid("thu_trainee") in json.dumps(got.json())
    # Publication is not attendance (D-97): nothing is recorded until the manager confirms after the shift.
    assert c.get(f"/api/people/{world.uid('thu_trainee')}").json()["last_confirmed_participation"] is None


def test_a_manager_choice_keeps_locks_and_is_refused_on_a_stale_proposal(world, db, thursday):
    """The manager's own selection (the panel's "בחירה ידנית") is a new version: locked seats stay, a locked person
    is not part of the choice, and a choice never refreshes a stale proposal."""
    c = mgr()
    capacities(c, thursday, "evening", [2, 0])     # 2 places, competition
    m1, y1 = sid(db, world, THU, "thu_mentor"), sid(db, world, THU, "thu_youth")
    v1 = generate(c, world, db, FakeModel(lambda req: answer(req, {"evening": {m1: amb(req), y1: amb(req)}})))
    mentor_seat = placements(v1)[world.uid("thu_mentor")]
    v2 = revise(c, db, v1, FakeModel(lambda req: answer(req, {"evening": {y1: amb(req)}})),
                locks=[{"user_id": world.uid("thu_mentor"), "shift": "evening", "slot_key": mentor_seat["slot_key"]}])
    url = f"/api/manage/proposals/{v2['id']}/choices"
    r = c.post(url, {"shift": "evening", "user_ids": [world.uid("thu_mentor")]})
    assert r.status_code == 400 and r.json()["code"] == "locked_seat"
    r = c.post(url, {"shift": "evening", "user_ids": [world.uid("thu_trainee")]})   # a trainee instead of the youth
    assert r.status_code == 200, r.text
    v3 = get(c, r.json()["id"])
    assert v3["revision"] == 3 and get(c, v2["id"])["status"] == "superseded"
    got = placements(v3)
    assert got[world.uid("thu_mentor")]["source"] == "locked"
    assert got[world.uid("thu_trainee")]["source"] == "boarding" and world.uid("thu_youth") not in got
    assert ("boarding_add", world.uid("thu_trainee")) in {(x["op"], x["user_id"]) for x in v3["proposal"]["changes"]}
    # The data changes: the next choice is refused as stale, not silently refreshed.
    capacities(c, thursday, "evening", [3, 0])
    r = c.post(f"/api/manage/proposals/{v3['id']}/choices", {"shift": "evening", "user_ids": [world.uid("thu_youth")]})
    assert r.status_code == 409 and r.json()["code"] == "proposal_stale"
