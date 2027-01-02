"""The single-call selection engine (D-93, D-95), now used by Repair only, and its shared test helpers.
Generate is a LangGraph workflow since D-103: tests/test_agent_workflow.py.
Original scope: who takes the free places and why, with grounded, checked reasons.
The model is a scripted fake; no network call is ever made. Checked: no level priority is imposed, claims are verified
against the run's facts (gaps, numbers, unknown facts), mentor–trainee pairing is checked against where trainees
actually land (D-88), every candidate is covered, places are not left free, Saturday coordination and approvals,
last actual participation, active guidance only, sensitive notes never reach the model, explanations are redacted per
viewer, and a model that never passes leaves a usable partial proposal."""
import copy
import json
import re
import uuid

import pytest
from sqlalchemy import select

from app.access.context import load_actor
from app.agent.candidates import get_day_candidates
from app.agent.explain import check_claims
from app.agent.models import ScheduleProposal
from app.agent.proposals import run_next_queued
from app.agent.selection import SELECT_SCHEMA, land_trainees
from app.days.models import Shift
from app.scheduling.models import AssignmentCancellation, ScheduleVersion, ShiftAttendance
from tests.conftest import Client, at
from tests.helpers import assign, board, register, shift

NEXT = at("2026-10-19", "21:00")   # Monday
THU, SAT = "2026-10-22", "2026-10-24"
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def reason(codes=("insufficient_evidence",), facts=(), text="", uncertain=False):
    return {"codes": list(codes), "facts": list(facts), "text": text, "uncertain": uncertain}


def answer(req, seats=None, boarding=(), reasons=None, notes=()):
    """A complete answer: `seats` {kind: {sid: ambulance key}}, `boarding` evening trainees in order; everyone else
    of each shift is left out. `reasons` {(kind, sid): reason} overrides the default reason."""
    seats, reasons = seats or {}, reasons or {}
    out = {"shifts": [], "boarding_order": [], "notes_for_manager": list(notes)}
    for s in req["shifts"]:
        k = s["kind"]
        mine = seats.get(k, {})
        out["shifts"].append({
            "kind": k,
            "seats": [{"id": i, "ambulance": a, "reason": reasons.get((k, i), reason())} for i, a in mine.items()],
            "not_assigned": [{"id": i, "reason": reasons.get((k, i), reason())} for i in s["candidates"]
                             if i not in mine and not (k == "evening" and i in boarding)]})
    out["boarding_order"] = [{"id": i, "reason": reasons.get(("evening", i), reason())} for i in boarding]
    return out


class FakeModel:
    """`policy(req)` returns an answer; `bad` answers (or callables) come first."""

    model = "fake-select"

    def __init__(self, policy=None, bad=()):
        self.policy = policy or (lambda req: answer(req))
        self.bad = list(bad)
        self.requests, self.raw = [], []

    def json(self, system, user, schema):
        assert schema is SELECT_SCHEMA
        self.raw.append(system + user)
        req = json.loads(user.split("\n\n<manager_notes>")[0])
        self.requests.append(req)
        if self.bad:
            nxt = self.bad.pop(0)
            return copy.deepcopy(nxt(req) if callable(nxt) else nxt)
        return copy.deepcopy(self.policy(req))


def mgr():
    return Client("thu.mgr@x.test")


def sat_mgr():
    return Client("sat.mgr@x.test")


def reg(world, key, day, **choices):
    assert register(Client(world.users[key].email), world.day(day), **choices).status_code == 200


def capacities(c, b, kind, caps):
    for sl, n in zip(shift(b, kind)["slots"], caps):
        assert c.patch(f"/api/manage/slots/{sl['slot_key']}", {"capacity": n}).status_code == 200


def generate(c, world, day, db, fake, circumstances=None):
    r = c.post(f"/api/manage/days/{world.day(day)}/proposals",
               {"circumstances": circumstances} if circumstances else None)
    assert r.status_code == 202, r.text
    assert run_next_queued(db, NEXT, llm_factory=lambda: fake) is not None
    got = c.get(f"/api/manage/proposals/{r.json()['id']}")
    assert got.status_code == 200, got.text
    return got.json()


def of(p, kind="evening"):
    return next(s for s in p["proposal"]["shifts"] if s["kind"] == kind)


def placed(p, kind="evening"):
    return {x["user_id"] for x in of(p, kind)["placements"]}


def stored(db, p) -> ScheduleProposal:
    db.expire_all()
    return db.get(ScheduleProposal, uuid.UUID(p["id"]))


def sid(db, world, day, key, who="thu_mgr"):
    """The short id the model sees for a person (short ids follow UUID order, stable within a test)."""
    facts = get_day_candidates(db, load_actor(db, world.users[who].id), world.days[day].id, NEXT)
    return next(s for s, u in facts.ids.items() if u == world.users[key].id)


def explanations(p, uid, decision=None):
    return [e for e in p["proposal"]["explanations"] if e["subject"] == uid
            and (decision is None or e["decision"] == decision)]


def crew(c, world, day, kind="evening"):
    b = c.get(f"/api/manage/days/{world.day(day)}/board").json()
    return {sl["slot_key"]: sorted(x["user_id"] for x in sl["crew"]) for sl in shift(b, kind)["slots"]}


def participation(db, world, who, day, typ="attended"):
    d = world.days[day]
    sh = db.scalar(select(Shift).where(Shift.activity_day_id == d.id, Shift.kind == "evening"))
    version = db.scalar(select(ScheduleVersion.id).where(ScheduleVersion.activity_day_id == world.days[THU].id))
    # D-97: only confirmed attendance is participation; a late cancellation is a cancellation row.
    if typ == "attended":
        db.add(ShiftAttendance(shift_id=sh.id, user_id=world.uid(who), status="attended", scheduled=True,
                               recorded_by_id=world.uid("thu_mgr"), recorded_at=NEXT))
    else:
        db.add(AssignmentCancellation(version_id=version, shift_id=sh.id, user_id=world.uid(who), cancelled_at=NEXT))
    db.commit()


@pytest.fixture
def thursday(world, clock):
    """Evening: thu_mentor, thu_youth, thu_trainee, thu_trainee2 registered; mon_vol (youth) added by the manager.
    Two evening ambulances; reinforcement places closed so D-88 never seats trainees there."""
    clock.set(NEXT)
    for key in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"):
        reg(world, key, THU, evening=True)
    b = board(mgr(), world.day(THU))
    assert mgr().post(f"/api/manage/shifts/{shift(b, 'evening')['id']}/participants",
                      {"user_id": world.uid("mon_vol")}).status_code == 201
    capacities(mgr(), b, "reinforcement", [0, 0, 0])
    return b


def amb(req, kind="evening", i=0):
    return next(s for s in req["shifts"] if s["kind"] == kind)["ambulances"][i]["key"]


# The tests that drove "Generate proposal" through this single-call engine moved to tests/test_agent_workflow.py
# (D-103: Generate is now a LangGraph workflow with a boarding-order node, a schedule node and the manager's review).
# This engine (select_v3, run_selection) still serves Repair; its helpers below are used by tests/test_agent_repair.py.


# ---------------- pure parts ----------------

def test_land_trainees_takes_the_first_free_place_in_d88_order():
    s = {"ambulances": [{"key": "a1", "free": 1}, {"key": "a2", "free": 2}], "trainee_ambulance_order": ["a1", "a2"]}
    landed, free = land_trainees(s, {"a1": ["m1"]}, ["t2", "t1", "t3", "t4"])
    assert landed == {"t2": "a2", "t1": "a2"} and free == {"a1": 0, "a2": 0}


def test_check_claims_reads_the_facts():
    req = {"people": {"t1": {"level": "trainee", "ride_count": 5, "boarding_only": []},
                      "t2": {"level": "trainee", "ride_count": 2, "boarding_only": [{"days_ago": 7}]}}}
    out = {"seated": {"evening": {}}, "existing": {}, "left_out": {"evening": []}, "boarding": ["t1", "t2"],
           "free_after": {"evening": 0}}
    items = [{"subject": "t1", "shift": "evening", "decision": "boarding",
              "reason": reason(["fewer_rides"], ["people.t1.ride_count"], "5 נסיעות")},
             {"subject": "t2", "shift": "evening", "decision": "boarding",
              "reason": reason(["waited_on_boarding"], ["people.t2.boarding_only"], "חיכה 7 ימים")}]
    assert [e["code"] for e in check_claims(req, out, items)] == ["claim_false"]  # t1 has more rides than t2 after
