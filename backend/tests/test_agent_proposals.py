"""Scheduling-proposal agent, Step 5 (docs/SCHEDULING_AGENT_PLAN.md): hard rules in code, and an all-or-nothing
apply to the working draft that never publishes. Retries live in the LangGraph flow (tests/test_agent_graph.py).
The model is a fake here."""
import copy
import json

import pytest
from sqlalchemy import select

from app.access.context import load_actor
from app.agent.apply import apply_proposal
from app.agent.models import ScheduleProposal
from app.agent.proposals import run_proposal, start_proposal
from app.agent.pipeline import ORDER_SCHEMA
from app.agent.validate import validate_proposal
from app.audit.models import AuditEvent
from app.core.errors import AppError
from tests.conftest import Client, at
from tests.helpers import assign, board, register, shift
from tests.test_journal import NEXT_THU

NEXT = at("2026-10-19", "21:00")

# ---------------- validate_proposal (pure) ----------------

CANDIDATES = {
    "date": "2026-10-22", "day_kind": "regular",
    "shifts": [
        {"kind": "morning", "ambulances": [{"key": "a1", "capacity": 3, "status": "active", "operator": None}],
         "candidates": [{"id": "m1", "source": "manager_added"}]},
        {"kind": "reinforcement", "ambulances": [{"key": "a2", "capacity": 3, "status": "active", "operator": None}],
         "candidates": [{"id": "t1", "source": "self"}, {"id": "t2", "source": "self"}]},
        {"kind": "evening",
         "ambulances": [{"key": "a3", "capacity": 3, "status": "active", "operator": None},
                        {"key": "a4", "capacity": 3, "status": "cancelled", "operator": None}],
         "candidates": [{"id": c, "source": "self"} for c in ("m1", "y1", "t1", "t2")]},
    ],
    "people": {"m1": {"level": "mentor"}, "y1": {"level": "youth"}, "t1": {"level": "trainee"},
               "t2": {"level": "trainee"}, "t3": {"level": "trainee"}},  # t3 is a candidate nowhere
}

GOOD = {
    "shifts": [{"kind": "evening", "ambulances": [{"key": "a3", "members": ["m1", "y1", "t1"], "reason": "r"}]}],
    "boarding_order": [{"id": "t1", "shift": "evening", "reason": "r"}, {"id": "t2", "shift": "evening", "reason": "r"}],
    "notes_for_manager": [],
}


def with_(**changes):
    p = copy.deepcopy(GOOD)
    p.update(changes)
    return p


def evening(*ambulances):
    return [{"kind": "evening", "ambulances": [{"key": k, "members": m, "reason": "r"} for k, m in ambulances]}]


def codes(v):
    return [e["code"] for e in v.errors]


def test_valid_proposal_has_no_errors_or_warnings():
    v = validate_proposal(CANDIDATES, GOOD)
    assert v.ok and v.errors == [] and v.warnings == []


@pytest.mark.parametrize("proposal, code", [
    ({"boarding_order": []}, "malformed"),
    (with_(shifts=[{"kind": "night", "ambulances": []}]), "unknown_shift"),
    (with_(shifts=evening(("a3", ["m1"])) * 2), "duplicate_shift"),
    (with_(shifts=evening(("a2", ["m1"]))), "unknown_ambulance"),          # a2 belongs to reinforcement
    (with_(shifts=evening(("a4", ["m1"]))), "cancelled_ambulance"),
    (with_(shifts=evening(("a3", ["x9"]))), "unknown_person"),
    (with_(shifts=evening(("a3", ["m1", "t3"]))), "not_candidate"),         # only the manager adds non-registrants
    (with_(shifts=evening(("a3", ["m1", "t1", "t1"]))), "twice_in_shift"),
    (with_(shifts=evening(("a3", ["m1", "t1"])) + [
        {"kind": "reinforcement", "ambulances": [{"key": "a2", "members": ["t1"], "reason": "r"}]}]),
     "trainee_reinforcement_evening"),
    (with_(boarding_order=[{"id": "t1", "shift": "evening"}, {"id": "t1", "shift": "reinforcement"}]),
     "boarding_duplicate"),
    (with_(boarding_order=[{"id": "y1", "shift": "evening"}]), "boarding_not_trainee"),
    (with_(boarding_order=[{"id": "t1", "shift": "morning"}]), "boarding_shift"),
    (with_(boarding_order=[{"id": "t3", "shift": "evening"}]), "not_candidate"),
])
def test_each_hard_rule_blocks(proposal, code):
    v = validate_proposal(CANDIDATES, proposal)
    assert not v.ok and code in codes(v), v.errors
    assert all(e["detail"] and e["message"] for e in v.errors)  # English for the model, Hebrew for the manager


def test_boarding_in_one_shift_and_seat_in_the_other_is_the_same_hard_block():
    p = with_(shifts=evening(("a3", ["m1", "t1"])), boarding_order=[{"id": "t1", "shift": "reinforcement"}])
    assert "trainee_reinforcement_evening" in codes(validate_proposal(CANDIDATES, p))


def test_soft_warnings_never_block():
    p = with_(shifts=evening(("a3", ["y1", "t1", "t2", "m1"])), boarding_order=[{"id": "t1", "shift": "evening"}])
    v = validate_proposal(CANDIDATES, p)
    assert v.ok
    assert {w["code"] for w in v.warnings} == {"over_capacity", "seated_not_in_boarding"}
    assert "הוגדרו 3 מקומות, אך משובצים 4 מתנדבים" in [w["message"] for w in v.warnings]
    v = validate_proposal(CANDIDATES, with_(shifts=evening(("a3", ["y1", "t1"]))))
    assert v.ok and [w["code"] for w in v.warnings] == ["trainee_without_mentor"]


# ---------------- apply to the draft (database) ----------------

def mgr():
    return Client("thu.mgr@x.test")


@pytest.fixture
def day(world, clock):
    """NEXT_THU with a mentor, a youth volunteer and two trainees available for evening; the draft is open."""
    clock.set(NEXT)
    for key in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"):
        assert register(Client(world.users[key].email), world.day(NEXT_THU), evening=True).status_code == 200
    board(mgr(), world.day(NEXT_THU))
    return world.days[NEXT_THU]


def fake_crews(candidates, errors):
    """Mentor, youth and the first trainee in the first evening ambulance; both trainees on the boarding order."""
    ev = next(s for s in candidates["shifts"] if s["kind"] == "evening")
    by_level = {}
    for c in ev["candidates"]:
        by_level.setdefault(candidates["people"][c["id"]]["level"], []).append(c["id"])
    trainees = sorted(by_level["trainee"])
    return {"shifts": [{"kind": "evening", "ambulances": [
                {"key": ev["ambulances"][0]["key"], "members": [by_level["mentor"][0], by_level["youth"][0], trainees[0]],
                 "reason": "test"}]}],
            "boarding_order": [{"id": t, "shift": "evening", "reason": "test"} for t in trainees],
            "notes_for_manager": []}


class FakeModel:
    """Answers the order call with the trainees in id order and the crews call with `crews`."""

    model = "fake-model"

    def __init__(self, crews):
        self.crews = crews

    def json(self, system, user, schema):
        facts = json.loads(user.split("\n\n<manager_notes>")[0])
        if schema is ORDER_SCHEMA:
            return {"order": [{"id": t, "rank": n, "reason": "test", "uncertain": False}
                              for n, t in enumerate(facts["trainees_to_order"], start=1)]}
        return self.crews(facts["candidates"], facts.get("errors_in_your_previous_answer", []))


def ready_proposal(db, world, crews=fake_crews):
    actor = load_actor(db, world.users["thu_mgr"].id)
    p = start_proposal(db, actor, world.days[NEXT_THU].id, "  ", NEXT)
    return run_proposal(db, p.id, FakeModel(crews), NEXT)


def apply(db, world, proposal, replace=False, who="thu_mgr"):
    return apply_proposal(db, load_actor(db, world.users[who].id), proposal.id, replace, NEXT)


def evening_board(world):
    b = mgr().get(f"/api/manage/days/{world.day(NEXT_THU)}/board").json()
    crew = {sl["slot_key"]: sorted(p["user_id"] for p in sl["crew"]) for sl in shift(b, "evening")["slots"]}
    return b, crew


def seated_uid(proposal, index):
    sid = proposal.payload["shifts"][0]["ambulances"][0]["members"][index]
    return proposal.id_map["people"][sid]


def test_run_stores_a_ready_proposal_without_touching_the_draft(world, db, day):
    before = evening_board(world)
    p = ready_proposal(db, world)
    assert (p.status, p.attempts, p.validation["ok"]) == ("ready", 1, True)
    assert p.manager_instructions is None  # blank circumstances are not stored
    assert set(p.id_map["people"]) == set(p.candidates["people"])
    assert evening_board(world) == before


def test_apply_writes_seats_and_boarding_order_and_never_publishes(world, db, day):
    p = ready_proposal(db, world)
    result = apply(db, world, p)
    assert result["applied"] is True
    b, crew = evening_board(world)
    seated = sorted(seated_uid(p, i) for i in range(3))
    assert seated in crew.values()
    assert [e["user_id"] for e in b["boarding"]] == [p.id_map["people"][e["id"]] for e in p.payload["boarding_order"]]
    assert b["published"] is None and b["draft"]["dirty"] is True
    db.refresh(p)
    assert p.status == "applied" and p.applied_by_id == world.users["thu_mgr"].id
    audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "proposal_apply"))
    assert audit.meta["seats"] == 3 and audit.meta["boarding"] == 2


def test_apply_twice_is_refused(world, db, day):
    p = ready_proposal(db, world)
    apply(db, world, p)
    with pytest.raises(AppError) as e:
        apply(db, world, p)
    assert e.value.code == "proposal_applied"


def test_failed_proposal_cannot_be_applied(world, db, day):
    p = ready_proposal(db, world, crews=lambda c, e: {"shifts": [{"kind": "night", "ambulances": []}]})
    assert (p.status, p.attempts) == ("failed", 3)
    with pytest.raises(AppError) as e:
        apply(db, world, p)
    assert e.value.code == "proposal_not_ready"


def test_draft_edits_after_the_proposal_need_confirmation_then_are_replaced(world, db, day):
    p = ready_proposal(db, world)
    ev = shift(mgr().get(f"/api/manage/days/{world.day(NEXT_THU)}/board").json(), "evening")
    manual_slot = ev["slots"][1]["slot_key"]
    assert assign(mgr(), manual_slot, world.uid("thu_trainee2")).status_code == 201  # a manual edit afterwards
    with pytest.raises(AppError) as e:
        apply(db, world, p)
    assert e.value.code == "draft_changed" and e.value.status == 409
    assert evening_board(world)[1][manual_slot] == [world.uid("thu_trainee2")]  # untouched
    apply(db, world, p, replace=True)
    # D-88: trainee seats now follow the proposal's boarding order, not the hand-placed seat.
    b, crew = evening_board(world)
    order = [e["user_id"] for e in b["boarding"]]
    first = shift(b, "evening")["slots"][0]["slot_key"]
    assert order[0] in crew[first] and order[1] not in crew[first]


def test_apply_is_all_or_nothing(world, db, day):
    p = ready_proposal(db, world)
    c = mgr()
    ev = shift(c.get(f"/api/manage/days/{world.day(NEXT_THU)}/board").json(), "evening")
    other = ev["slots"][1]["slot_key"]
    assert assign(c, other, world.uid("thu_trainee2")).status_code == 201
    # The ambulance the proposal uses is cancelled meanwhile: the seats there fail, so nothing may change.
    target = p.id_map["ambulances"][p.payload["shifts"][0]["ambulances"][0]["key"]]
    assert c.post(f"/api/manage/slots/{target}/cancel").status_code == 200
    before = evening_board(world)
    with pytest.raises(AppError) as e:
        apply(db, world, p, replace=True)
    assert e.value.code == "slot_cancelled"
    assert evening_board(world) == before  # the manual seat was not deleted, no boarding order was written
    db.refresh(p)
    assert p.status == "ready"


def test_a_candidate_who_withdrew_is_not_brought_back(world, db, day):
    p = ready_proposal(db, world)
    trainee = seated_uid(p, 2)
    key = next(k for k, u in world.users.items() if str(u.id) == trainee)
    ev_id = shift(mgr().get(f"/api/manage/days/{world.day(NEXT_THU)}/board").json(), "evening")["id"]
    assert Client(world.users[key].email).post(f"/api/shifts/{ev_id}/cancel", {}).json()["withdrawn"] is True
    with pytest.raises(AppError) as e:
        apply(db, world, p, replace=True)
    assert e.value.code == "candidate_left"
    assert all(trainee not in crew for crew in evening_board(world)[1].values())


def test_apply_follows_agent_access(world, db, day):
    p = ready_proposal(db, world)
    for who, status in (("sat_mgr", 403), ("youthmgr", 403), ("thu_trainee", 404)):
        with pytest.raises(AppError) as e:
            apply(db, world, p, who=who)
        assert e.value.status == status
    assert db.get(ScheduleProposal, p.id).status == "ready"
