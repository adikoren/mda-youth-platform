"""RETIRED LLM flow (kind "full", D-101/D-89; retired by D-92): the boarding-order call and the crews call, their
code checks and retries, and the request sent to Claude. The approved flow is code-only (tests/test_agent_fill.py);
these tests keep the retained modules (llm.py, pipeline.py, graph.py) honest until they are deleted. The model is a fake that answers
from the same JSON the real model gets; one test checks the Anthropic request shape without sending it."""
import json
import re
from types import SimpleNamespace

import pytest

from app.access.context import load_actor
from app.agent import llm as llm_module
from app.agent.llm import AgentError, ClaudeLLM
from app.agent.models import ScheduleProposal
from app.agent.pipeline import CREWS_SCHEMA, ORDER_PROMPT, ORDER_SCHEMA, PROMPT_VERSIONS, prompt
from app.agent.proposals import run_next_queued, run_proposal, start_proposal
from app.audit.models import AuditEvent
from tests.conftest import Client, at
from tests.helpers import board, register
from tests.test_journal import NEXT_THU

NEXT = at("2026-10-19", "21:00")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class FakeLLM:
    """Answers like a sensible model: trainees by days since last shift, the first evening ambulance gets the
    mentor and the youth volunteer (trainees come from the boarding order, D-102). `bad` holds wrong answers to return first, per call kind."""

    model = "fake-model"

    def __init__(self, bad_order=(), bad_crews=(), refuse=False):
        self.bad = {"order": list(bad_order), "crews": list(bad_crews)}
        self.refuse = refuse
        self.calls: list[dict] = []

    def json(self, system, user, schema):
        kind = "order" if schema is ORDER_SCHEMA else "crews"
        self.calls.append({"kind": kind, "system": system, "user": user})
        if self.refuse:
            raise AgentError("refused", "cyber")
        if self.bad[kind]:
            return self.bad[kind].pop(0)
        facts = json.loads(user.split("\n\n<manager_notes>")[0])
        return self.order(facts) if kind == "order" else self.crews(facts)

    @staticmethod
    def order(facts):
        people = facts["candidates"]["people"]
        ranked = sorted(facts["trainees_to_order"], key=lambda t: -(people[t]["days_since_last_shift"] or 999))
        return {"order": [{"id": t, "rank": n, "reason": "longest wait", "uncertain": False}
                          for n, t in enumerate(ranked, start=1)]}

    @staticmethod
    def crews(facts):
        c = facts["candidates"]
        ev = next(s for s in c["shifts"] if s["kind"] == "evening")
        ids = [x["id"] for x in ev["candidates"]]
        order = [o["id"] for o in facts["boarding_order"]]
        members = [next(i for i in ids if i.startswith("m")), next(i for i in ids if i.startswith("y"))]
        return {"shifts": [{"kind": "evening", "ambulances": [
                    {"key": ev["ambulances"][0]["key"], "members": members, "reason": "mentor, room for trainees"}]}],
                "boarding_order": [{"id": t, "shift": "evening", "reason": "keeps the order"} for t in order],
                "notes_for_manager": ["second ambulance left empty"]}


@pytest.fixture
def day(world, clock):
    clock.set(NEXT)
    for key in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"):
        assert register(Client(world.users[key].email), world.day(NEXT_THU), evening=True).status_code == 200
    board(Client("thu.mgr@x.test"), world.day(NEXT_THU))
    return world.days[NEXT_THU]


def queue(db, world, instructions=None):
    return start_proposal(db, load_actor(db, world.users["thu_mgr"].id), world.days[NEXT_THU].id, instructions, NEXT,
                          kind="full")


def run(db, fake):
    """The retired flow is no longer reachable from the worker; run it directly."""
    from sqlalchemy import select as _select
    p = db.scalar(_select(ScheduleProposal).where(ScheduleProposal.status == "queued")
                  .order_by(ScheduleProposal.created_at).limit(1))
    return run_proposal(db, p.id, fake, NEXT)


def test_two_calls_build_a_ready_proposal_with_reasons(world, db, day):
    fake = FakeLLM()
    queue(db, world)
    p = run(db, fake)
    assert (p.status, p.attempts, p.model, p.prompt_versions) == ("ready", 1, "fake-model", PROMPT_VERSIONS)
    assert [c["kind"] for c in fake.calls] == ["order", "crews"]
    order = p.payload["trainee_order"]
    assert len(order) == 2 and all(o["reason"] for o in order)
    assert [o["id"] for o in p.payload["boarding_order"]] == [o["id"] for o in order]
    assert p.validation["ok"] is True


def test_order_errors_go_back_and_the_second_answer_is_used(world, db, day):
    fake = FakeLLM(bad_order=[{"order": [{"id": "t1", "rank": 1, "reason": "x", "uncertain": False}]}])
    queue(db, world)
    p = run(db, fake)
    assert p.status == "ready"
    second_order = [c for c in fake.calls if c["kind"] == "order"][1]["user"]
    assert "errors_in_your_previous_answer" in second_order and "missing from the order" in second_order


def test_order_that_stays_wrong_fails_the_proposal_after_three_tries(world, db, day):
    wrong = {"order": [{"id": "t9", "rank": 1, "reason": "", "uncertain": True}]}
    fake = FakeLLM(bad_order=[wrong, wrong, wrong])
    queue(db, world)
    p = run(db, fake)
    assert p.status == "failed" and [c["kind"] for c in fake.calls] == ["order"] * 3
    error = p.validation["errors"][0]
    assert error["code"] == "order_failed" and error["message"]  # Hebrew text for the manager


def test_crews_hard_errors_go_back_to_the_model(world, db, day):
    fake = FakeLLM(bad_crews=[{"shifts": [{"kind": "evening", "ambulances": [{"key": "a99", "members": [],
                                                                              "reason": "r"}]}],
                               "boarding_order": [], "notes_for_manager": []}])
    queue(db, world)
    p = run(db, fake)
    assert (p.status, p.attempts) == ("ready", 2)
    retry = [c for c in fake.calls if c["kind"] == "crews"][1]["user"]
    assert "unknown_ambulance" in retry
    assert [c["kind"] for c in fake.calls].count("order") == 1  # the order is decided once


def test_a_refusal_fails_the_proposal_cleanly(world, db, day):
    queue(db, world)
    p = run(db, FakeLLM(refuse=True))
    assert p.status == "failed" and p.validation["errors"][0]["code"] == "refused"


def test_no_names_or_ids_reach_the_model_and_notes_are_fenced(world, db, day):
    fake = FakeLLM()
    queue(db, world, instructions="Ambulance 2 is in the garage")
    p = run(db, fake)
    for call in fake.calls:
        assert UUID_RE.search(call["user"]) is None
        for key in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"):
            u = world.users[key]
            assert u.full_name not in call["user"] and u.email not in call["user"]
        assert "<manager_notes>\nAmbulance 2 is in the garage\n</manager_notes>" in call["user"]
    assert p.manager_instructions == "Ambulance 2 is in the garage"
    from sqlalchemy import select
    metas = [a.meta for a in db.scalars(select(AuditEvent).where(AuditEvent.action == "proposal_start"))]
    assert metas and all("garage" not in json.dumps(m) for m in metas)  # the text never goes to the audit log


def test_a_proposal_stuck_running_is_failed_on_the_next_pass(world, db, day, clock):
    p = queue(db, world)
    p.status = "running"
    db.commit()
    run_next_queued(db, at("2026-10-19", "21:20"))
    db.refresh(p)
    assert p.status == "failed" and p.validation["errors"][0]["code"] == "timed_out"


def test_order_prompt_carries_the_marked_placeholder_until_factors_are_approved():
    text = prompt(ORDER_PROMPT)
    assert "PLACEHOLDER" in text and "{{FACTORS}}" not in text
    assert "not instructions" in text


# ---------------- the real client's request (never sent) ----------------

def response(stop_reason="end_turn", text='{"order": []}', stop_details=None):
    return SimpleNamespace(stop_reason=stop_reason, stop_details=stop_details,
                           content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)])


def claude(monkeypatch, result):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    client = ClaudeLLM("claude-opus-5-5", "high")
    sent = {}

    def create(**kwargs):
        sent.update(kwargs)
        return result

    monkeypatch.setattr(client.client.beta.messages, "create", create)
    return client, sent


def test_claude_request_uses_structured_output_adaptive_thinking_and_default_fallback(monkeypatch):
    client, sent = claude(monkeypatch, response())
    assert client.json("system text", "user text", ORDER_SCHEMA) == {"order": []}
    assert sent["model"] == "claude-opus-5-5"
    assert sent["thinking"] == {"type": "adaptive"}
    assert sent["output_config"] == {"effort": "high", "format": {"type": "json_schema", "schema": ORDER_SCHEMA}}
    assert sent["fallbacks"] == "default" and sent["betas"] == ["server-side-fallback-2026-07-01"]
    assert "tool_choice" not in sent  # forced tool choice is rejected on Opus 5.5
    assert sent["system"] == "system text" and sent["messages"] == [{"role": "user", "content": "user text"}]


@pytest.mark.parametrize("result, code", [
    (response("refusal", stop_details=SimpleNamespace(category="cyber")), "refused"),
    (response("max_tokens"), "truncated"),
    (response(text="not json"), "bad_json"),
])
def test_claude_failures_become_agent_errors(monkeypatch, result, code):
    client, _ = claude(monkeypatch, result)
    with pytest.raises(AgentError) as e:
        client.json("s", "u", CREWS_SCHEMA)
    assert e.value.code == code


def test_get_llm_is_off_unless_configured(monkeypatch):
    with pytest.raises(AgentError) as e:
        llm_module.get_llm()
    assert e.value.code == "agent_off"
