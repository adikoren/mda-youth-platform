"""RETIRED LLM flow (D-100/D-102; retired by D-92): validate_proposal, the code check of a model-built proposal. Kept
while app/agent/validate.py stays in the repository. The approved flow's apply, choices and revalidation are tested
in tests/test_agent_fill.py."""
import copy

import pytest

from app.agent.validate import boarding_seats, validate_proposal
from app.scheduling.views import capacity_warning


# ---------------- validate_proposal (pure) ----------------

CANDIDATES = {
    "date": "2026-10-22", "day_kind": "regular",
    "shifts": [
        {"kind": "morning", "ambulances": [{"key": "a1", "capacity": 3, "status": "active", "operator": None}],
         "candidates": [{"id": "m1", "source": "manager_added"}, {"id": "t1", "source": "self"}]},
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
    "shifts": [{"kind": "evening", "ambulances": [{"key": "a3", "members": ["m1"], "reason": "r"}]}],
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
    (with_(shifts=evening(("a3", ["m1", "y1", "y1"]))), "twice_in_shift"),
    (with_(shifts=evening(("a3", ["m1", "t1"]))), "trainee_seat_in_boarding_shift"),
    (with_(shifts=[{"kind": "reinforcement", "ambulances": [{"key": "a2", "members": ["t1"], "reason": "r"}]}]),
     "trainee_seat_in_boarding_shift"),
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


def test_morning_trainees_are_seated_directly():
    p = with_(shifts=[{"kind": "morning", "ambulances": [{"key": "a1", "members": ["m1", "t1"], "reason": "r"}]}])
    assert validate_proposal(CANDIDATES, p).ok


def test_trainee_seats_preview_follows_the_boarding_order():
    # a3 keeps two free places after the mentor: both trainees ride there.
    assert validate_proposal(CANDIDATES, GOOD).trainee_seats == {"a3": ["t1", "t2"]}
    # One free place: the second trainee goes on to reinforcement (D-70 order; a4 is cancelled).
    p = with_(shifts=evening(("a3", ["m1", "y1"])))
    assert boarding_seats(CANDIDATES, p) == {"a3": ["t1"], "a2": ["t2"]}
    # Evening full: the order continues in reinforcement; a trainee who is a candidate nowhere free gets no seat.
    p = with_(shifts=evening(("a3", ["m1", "y1"])), boarding_order=[{"id": "t2", "shift": "evening"}])
    assert boarding_seats(CANDIDATES, p) == {"a3": ["t2"]}


def test_evening_ambulances_with_an_operator_come_after_regular_ones():
    c = copy.deepcopy(CANDIDATES)
    ev = next(s for s in c["shifts"] if s["kind"] == "evening")
    ev["ambulances"] = [{"key": "a3", "capacity": 2, "status": "active", "operator": {"id": "m1", "from": "19:00"}},
                        {"key": "a4", "capacity": 2, "status": "active", "operator": None}]
    p = with_(shifts=[], boarding_order=[{"id": "t1", "shift": "evening"}])
    assert boarding_seats(c, p) == {"a4": ["t1"]}


def test_soft_warnings_never_block():
    small = copy.deepcopy(CANDIDATES)
    next(s for s in small["shifts"] if s["kind"] == "evening")["ambulances"][0]["capacity"] = 1
    v = validate_proposal(small, with_(shifts=evening(("a3", ["m1", "y1"]))))
    assert v.ok
    # a3 is over capacity, so both trainees go to reinforcement a2, which has no mentor.
    assert {w["code"] for w in v.warnings} == {"over_capacity", "trainee_without_mentor"}
    assert capacity_warning(1, 2) in [w["message"] for w in v.warnings]
    assert v.trainee_seats == {"a2": ["t1", "t2"]}
    v = validate_proposal(CANDIDATES, with_(shifts=evening(("a3", ["y1"]))))
    assert v.ok and [w["code"] for w in v.warnings] == ["trainee_without_mentor"]
    morning = [{"kind": "morning", "ambulances": [{"key": "a1", "members": ["t1"], "reason": "r"}]}]
    v = validate_proposal(CANDIDATES, with_(shifts=morning + evening(("a3", ["m1"]))))
    assert v.ok and [w["code"] for w in v.warnings] == ["trainee_without_mentor"]
