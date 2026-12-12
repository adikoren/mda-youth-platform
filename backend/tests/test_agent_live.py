"""Optional real-Claude checks with entirely synthetic data (D-95). Skipped unless both ANTHROPIC_API_KEY and
MDA_AGENT_LIVE=1 are set; never part of the normal suite and never changes MDA_AGENT_MODE. The scenario tests run the
real pipeline (synthetic test world, isolated _test database, the code checks of explanations and hard rules) with the
real model passed in directly.

Run (key loaded from a private file, never typed on the command line):
    set -a; . ~/mda-local-data/anthropic.env; set +a
    MDA_AGENT_LIVE=1 MDA_AGENT_LIVE_REPORT=/tmp/agent-live.json python -m pytest tests/test_agent_live.py -p no:warnings -s

The report has, per scenario: the model the API reported, calls, attempts, latency, token usage, whether the API call
succeeded, whether the proposal passed every check, and scheduling-quality notes. Never prompts, answers or the key.

Everything below is invented: short ids, facts, guidance and circumstances. No real volunteer is involved. Note that in
real use, short ids are not anonymization of free text: guidance and circumstances written by managers can still
contain identifying words, which is why the real-data decision is still open."""
import json
import os
import time

import pytest

from app.agent.llm import ClaudeLLM
from app.agent.selection import outcome_of, run_selection, validate_answer
from app.core.config import get_settings

PROVIDER = os.environ.get("MDA_AGENT_LIVE_PROVIDER", "claude")   # "claude" or "openrouter"
_KEY = os.environ.get("MDA_OPENROUTER_API_KEY") if PROVIDER == "openrouter" else os.environ.get("ANTHROPIC_API_KEY")
pytestmark = pytest.mark.skipif(not (_KEY and os.environ.get("MDA_AGENT_LIVE") == "1"),
                                reason="live model check: set MDA_AGENT_LIVE=1 and ANTHROPIC_API_KEY "
                                       "(or MDA_AGENT_LIVE_PROVIDER=openrouter and MDA_OPENROUTER_API_KEY)")

SYNTHETIC = {
    "date": "2030-01-10", "saturday": False,
    "circumstances": "Ambulance a2 leaves the station at 21:00.",
    "shifts": [{
        "kind": "evening", "trainees_go_to_boarding_order": True,
        "ambulances": [{"key": "a1", "capacity": 3, "free": 3, "operator": None, "operator_from": None, "seated": []},
                       {"key": "a2", "capacity": 2, "free": 2, "operator": None, "operator_from": None, "seated": []}],
        "candidates": ["m1", "m2", "y1", "y2", "y3", "t1", "t2"],
        "boarding_order_existing": [], "trainee_ambulance_order": ["a1", "a2"]}],
    "people": {
        "m1": {"level": "mentor", "last_participation_days_ago": 30, "boarding_only": [], "late_cancellations": [],
               "registered": {"evening": "self"}, "arrival": {}, "guidance": []},
        "m2": {"level": "mentor", "last_participation_days_ago": 4, "boarding_only": [], "late_cancellations": [],
               "registered": {"evening": "self"}, "arrival": {}, "guidance": []},
        "y1": {"level": "youth", "last_participation_days_ago": 21, "boarding_only": [], "late_cancellations": [],
               "registered": {"evening": "self"}, "arrival": {}, "guidance": []},
        "y2": {"level": "youth", "last_participation_days_ago": "unknown", "boarding_only": [],
               "late_cancellations": [], "attendance_pending": 0, "registered": {"evening": "self"}, "arrival": {},
               "guidance": []},
        "y3": {"level": "youth", "last_participation_days_ago": 2, "boarding_only": [], "late_cancellations": [],
               "registered": {"evening": "manager_added"}, "arrival": {"evening": "17:30"},
               "guidance": []},
        "t1": {"level": "trainee", "last_participation_days_ago": 14, "ride_count": 3, "days_since_last_ride": 14,
               "boarding_only": [{"days_ago": 7, "shift": "evening"}], "late_cancellations": [],
               "registered": {"evening": "self"}, "arrival": {},
               "guidance": [{"ref": "g1", "text": "Prefer an experienced mentor in the same ambulance."}]},
        "t2": {"level": "trainee", "last_participation_days_ago": 6, "ride_count": 9, "days_since_last_ride": 6,
               "boarding_only": [], "late_cancellations": [], "attendance_pending": 0, "registered": {"evening": "self"},
               "arrival": {}, "guidance": []},
    },
    "approved_both_shifts": [],
}


def test_real_claude_builds_a_checked_proposal_from_synthetic_data():
    llm = _llm()
    result = run_selection(llm, SYNTHETIC)
    assert result.ok, result.errors
    assert validate_answer(SYNTHETIC, result.answer) == []
    out = outcome_of(SYNTHETIC, result.answer)
    seated = out["seated"]["evening"]
    assert len(seated) == 5                                  # 5 places, 7 candidates: every place filled
    print("attempts:", result.attempts, "seated:", seated, "boarding:", out["boarding"])


# ---------------- scenarios through the real pipeline (synthetic test world) ----------------

from app.agent.proposals import run_next_queued  # noqa: E402
from app.cards.models import CardNote  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from tests.conftest import Client  # noqa: E402
from tests.helpers import board, register, shift  # noqa: E402
from tests.test_agent_candidates import NEXT  # noqa: E402
from tests.test_agent_selection import SAT, THU  # noqa: E402  (22.10 and 24.10, open for registration)

REPORT: dict = {}


def _llm(model=None):
    s = get_settings()
    if PROVIDER == "openrouter":
        from app.agent.llm import OpenRouterLLM
        return OpenRouterLLM(model or s.openrouter_model, _KEY, s.openrouter_base_url, s.openrouter_timeout_seconds)
    return ClaudeLLM(model or s.agent_model, s.agent_effort)


def _record(name, llm, p, started, **extra):
    calls = llm.calls
    ok_calls = [c for c in calls if c.get("ok")]
    agent = p["proposal"].get("agent") or {}
    REPORT[name] = {
        "model_reported": sorted({c["model"] for c in ok_calls if c.get("model")}),
        "calls": len(calls), "api_ok": bool(ok_calls) and all(c.get("ok") for c in calls),
        "agent_status": agent.get("status"), "agent_code": agent.get("code"), "attempts": agent.get("attempts"),
        "wall_ms": round((time.monotonic() - started) * 1000), "model_ms": sum(c["ms"] for c in calls),
        "input_tokens": sum(c.get("input_tokens") or 0 for c in ok_calls),
        "output_tokens": sum(c.get("output_tokens") or 0 for c in ok_calls),
        "stop_reasons": [c.get("stop_reason") or c.get("error") for c in calls], **extra}
    path = os.environ.get("MDA_AGENT_LIVE_REPORT")
    if path:
        with open(path, "w") as f:
            json.dump(REPORT, f, ensure_ascii=False, indent=2)
    print(name, json.dumps(REPORT[name], ensure_ascii=False))


def _generate(c, day_id, db, llm, path="proposals", body=None):
    r = c.post(f"/api/manage/days/{day_id}/{path}", body or {})
    assert r.status_code == 202, r.text
    assert run_next_queued(db, NEXT, llm_factory=lambda: llm) is not None
    got = c.get(f"/api/manage/proposals/{r.json()['id']}")
    assert got.status_code == 200, got.text
    return got.json()


def _hard_rules(p, approved_both=()):
    """Checks that hold for any proposal: capacity, only eligible people placed, one Saturday shift unless approved,
    every explanation from the fixed catalogues. Returns the placed user ids per shift."""
    from app.agent.explain import AGENT_CODES, RULE_CODES
    placed = {}
    for s in p["proposal"]["shifts"]:
        for crew in s["crews"]:
            assert len(crew["after"]) <= crew["capacity"] or crew["status"] != "active", crew
        ids = {x["user_id"] for x in s["placements"]}
        assert ids <= set(s["eligible"]) | {x["user_id"] for x in s["placements"] if x["source"] == "locked"}
        placed[s["kind"]] = ids
    if {"morning", "evening"} <= set(placed):
        both = placed["morning"] & placed["evening"]
        assert both <= set(approved_both), both
    for e in p["proposal"]["explanations"]:
        assert set(e["codes"]) <= set(AGENT_CODES) | set(RULE_CODES), e["codes"]
        if e["source"] == "agent":
            assert e["codes"], e
    return placed


def _mgr():
    return Client("thu.mgr@x.test")


def _caps(c, b, kind, caps):
    for sl, n in zip(shift(b, kind)["slots"], caps):
        assert c.patch(f"/api/manage/slots/{sl['slot_key']}", {"capacity": n}).status_code == 200


@pytest.fixture
def live_thursday(world, clock):
    clock.set(NEXT)
    for key in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"):
        assert register(Client(world.users[key].email), world.day(THU), evening=True).status_code == 200
    b = board(_mgr(), world.day(THU))
    assert _mgr().post(f"/api/manage/shifts/{shift(b, 'evening')['id']}/participants",
                       {"user_id": world.uid("mon_vol")}).status_code == 201
    _caps(_mgr(), b, "reinforcement", [0, 0, 0])
    return b


def test_live_configured_model_is_valid():
    llm = _llm()
    if PROVIDER == "openrouter":
        import httpx
        ids = {m["id"] for m in httpx.get(get_settings().openrouter_base_url + "/models", timeout=30).json()["data"]}
        REPORT["model_check"] = {"provider": "openrouter", "configured": llm.model, "listed": llm.model in ids}
        assert llm.model in ids
        return
    info = llm.client.models.retrieve(llm.model)
    REPORT["model_check"] = {"configured": llm.model, "api_id": info.id}
    assert info.id == llm.model


def test_live_competing_candidates_then_revision_with_feedback_and_a_lock(world, db, live_thursday):
    c = _mgr()
    _caps(c, live_thursday, "evening", [2, 0])     # 2 places, 3 mentors/youth + 2 trainees: competition
    llm, started = _llm(), time.monotonic()
    v1 = _generate(c, world.day(THU), db, llm, body={"circumstances": "Synthetic test: a quiet evening is expected."})
    placed = _hard_rules(v1)
    useful = v1["proposal"]["agent"].get("status") == "ok" and len(placed["evening"]) == 2
    _record("competing_candidates", llm, v1, started, useful=useful, placed=len(placed["evening"]),
            uncertain=sum(1 for e in v1["proposal"]["explanations"] if e.get("uncertain")))
    assert v1["status"] == "ready"
    # Revision: lock one seat and ask for a change in words.
    seat = next(x for x in of_evening(v1)["placements"] if x["source"] != "boarding")
    llm2, started = _llm(), time.monotonic()
    r = c.post(f"/api/manage/proposals/{v1['id']}/revise",
               {"feedback": "Synthetic test: prefer giving a trainee the second place this time.",
                "locks": [{"user_id": seat["user_id"], "shift": "evening", "slot_key": seat["slot_key"]}]})
    assert r.status_code == 202, r.text
    assert run_next_queued(db, NEXT, llm_factory=lambda: llm2) is not None
    v2 = c.get(f"/api/manage/proposals/{r.json()['id']}").json()
    placed2 = _hard_rules(v2)
    locked = next(x for x in of_evening(v2)["placements"] if x["user_id"] == seat["user_id"])
    assert locked["source"] == "locked" and locked["slot_key"] == seat["slot_key"]
    assert db.scalar(select(func.count()).select_from(CardNote)) == 0       # feedback never becomes card guidance
    trainee_got_place = any(x["source"] == "boarding" for x in of_evening(v2)["placements"])
    _record("revision_feedback_lock", llm2, v2, started, lock_held=True, followed_feedback=trainee_got_place,
            useful=v2["proposal"]["agent"].get("status") == "ok" and len(placed2["evening"]) == 2)


def of_evening(p):
    return next(s for s in p["proposal"]["shifts"] if s["kind"] == "evening")


def test_live_guidance_affects_mentor_trainee_pairing(world, db, live_thursday):
    c = _mgr()
    _caps(c, live_thursday, "evening", [2, 2])
    assert c.post(f"/api/people/{world.uid('thu_trainee')}/card/notes",
                  {"kind": "guidance", "content": "Synthetic guidance: prefer an experienced mentor in the same "
                                                  "ambulance."}).status_code == 201
    llm, started = _llm(), time.monotonic()
    p = _generate(c, world.day(THU), db, llm)
    _hard_rules(p)
    crews = of_evening(p)["crews"]
    trainee_amb = next((cr for cr in crews if world.uid("thu_trainee") in cr["after"]), None)
    paired = bool(trainee_amb and world.uid("thu_mentor") in trainee_amb["after"])
    pairing_claimed = any("mentor_pairing" in e["codes"] for e in p["proposal"]["explanations"])
    _record("guidance_pairing", llm, p, started, paired=paired, pairing_claimed=pairing_claimed,
            useful=p["proposal"]["agent"].get("status") == "ok" and paired)
    assert p["status"] == "ready"


def test_live_coordinated_saturday_shifts(world, db, clock):
    clock.set(NEXT)
    for key, ch in (("thu_youth", {"morning": True}), ("thu_mentor", {"evening": True}),
                    ("mon_vol", {"morning": True, "evening": True}), ("thu_trainee", {"morning": True})):
        assert register(Client(world.users[key].email), world.day(SAT), **ch).status_code == 200
    s = Client("sat.mgr@x.test")
    b = board(s, world.day(SAT))
    _caps(s, b, "morning", [1, 0])
    _caps(s, b, "evening", [2, 0])
    llm, started = _llm(), time.monotonic()
    p = _generate(s, world.day(SAT), db, llm)
    placed = _hard_rules(p)            # no one in both shifts without an approval
    _record("saturday_coordinated", llm, p, started, morning=len(placed.get("morning", ())),
            evening=len(placed.get("evening", ())),
            useful=p["proposal"]["agent"].get("status") == "ok" and len(placed.get("morning", ())) == 1
            and len(placed.get("evening", ())) == 2)
    assert p["status"] == "ready"


def test_live_model_failure_leaves_a_usable_partial_proposal(world, db, live_thursday):
    """An unknown model id makes the API refuse (no tokens used): the places stay open with the reason, nothing breaks."""
    c = _mgr()
    _caps(c, live_thursday, "evening", [2, 0])
    llm, started = _llm("claude-synthetic-test-unknown-model"), time.monotonic()
    p = _generate(c, world.day(THU), db, llm)
    assert p["status"] == "ready"
    assert of_evening(p)["unfilled_reason"] == "agent_unavailable"
    assert p["proposal"]["agent"]["code"] in ("api_error", "agent_off", "api_unreachable")
    _record("model_failure", llm, p, started, handled=True)
