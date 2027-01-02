"""The LangGraph flow of the scheduling-proposal agent (app/agent/graph.py), without a database: order → crews →
validate, with code checks and at most 3 tries per step. The model is a scripted fake."""
import copy
import json

import pytest

from app.agent.graph import build_graph, run_graph
from app.agent.llm import AgentError
from app.agent.pipeline import ORDER_SCHEMA
from tests.test_agent_proposals import CANDIDATES, GOOD

ORDER_OK = {"order": [{"id": "t2", "rank": 1, "reason": "waited longest", "uncertain": False},
                      {"id": "t1", "rank": 2, "reason": "rode last week", "uncertain": True}]}
CREWS_OK = copy.deepcopy(GOOD)
CREWS_BAD = {"shifts": [{"kind": "evening", "ambulances": [{"key": "a99", "members": ["m1"], "reason": "r"}]}],
             "boarding_order": [], "notes_for_manager": []}


class Scripted:
    """Returns the scripted answers in turn for each call kind; records what it was sent."""

    model = "scripted"

    def __init__(self, order=(), crews=(), error=None):
        self.answers = {"order": list(order), "crews": list(crews)}
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def json(self, system, user, schema):
        kind = "order" if schema is ORDER_SCHEMA else "crews"
        self.calls.append((kind, json.loads(user.split("\n\n<manager_notes>")[0])))
        if self.error:
            raise self.error
        return copy.deepcopy(self.answers[kind].pop(0))

    def kinds(self):
        return [k for k, _ in self.calls]


def test_the_graph_has_the_planned_shape():
    nodes = set(build_graph(Scripted()).get_graph().nodes)
    assert {"order", "order_failed", "crews", "validate"} <= nodes


def test_ready_on_the_first_try_with_the_order_attached():
    llm = Scripted(order=[ORDER_OK], crews=[CREWS_OK])
    r = run_graph(llm, CANDIDATES, None)
    assert (r.status, r.attempts, r.order_attempts) == ("ready", 1, 1)
    assert [o["id"] for o in r.proposal["trainee_order"]] == ["t2", "t1"]  # sorted by rank
    assert llm.kinds() == ["order", "crews"]
    assert llm.calls[1][1]["boarding_order"] == r.proposal["trainee_order"]


def test_order_errors_go_back_then_the_good_answer_is_used():
    missing = {"order": [{"id": "t1", "rank": 1, "reason": "x", "uncertain": False}]}
    llm = Scripted(order=[missing, ORDER_OK], crews=[CREWS_OK])
    r = run_graph(llm, CANDIDATES, None)
    assert (r.status, r.order_attempts) == ("ready", 2)
    sent_back = llm.calls[1][1]["errors_in_your_previous_answer"]
    assert [e["code"] for e in sent_back] == ["missing_trainee"]


def test_order_that_stays_wrong_raises_after_three_tries():
    wrong = {"order": [{"id": "t9", "rank": 1, "reason": "", "uncertain": False}]}
    llm = Scripted(order=[wrong] * 3)
    with pytest.raises(AgentError) as e:
        run_graph(llm, CANDIDATES, None)
    assert e.value.code == "order_failed" and "t9" in e.value.detail
    assert llm.kinds() == ["order"] * 3


def test_crews_hard_errors_go_back_and_the_order_is_decided_once():
    llm = Scripted(order=[ORDER_OK], crews=[CREWS_BAD, CREWS_OK])
    r = run_graph(llm, CANDIDATES, None)
    assert (r.status, r.attempts) == ("ready", 2)
    assert llm.kinds() == ["order", "crews", "crews"]
    assert [e["code"] for e in llm.calls[2][1]["errors_in_your_previous_answer"]] == ["unknown_ambulance"]


def test_crews_that_stay_wrong_end_as_failed_after_three_tries():
    llm = Scripted(order=[ORDER_OK], crews=[CREWS_BAD] * 3)
    r = run_graph(llm, CANDIDATES, None)
    assert (r.status, r.attempts) == ("failed", 3)
    assert r.validation["ok"] is False and r.validation["errors"][0]["code"] == "unknown_ambulance"


def test_no_trainees_means_no_order_call():
    no_trainees = copy.deepcopy(CANDIDATES)
    for s in no_trainees["shifts"]:
        s["candidates"] = [c for c in s["candidates"] if not c["id"].startswith("t")]
    crews = {"shifts": [{"kind": "evening", "ambulances": [{"key": "a3", "members": ["m1", "y1"], "reason": "r"}]}],
             "boarding_order": [], "notes_for_manager": []}
    llm = Scripted(crews=[crews])
    r = run_graph(llm, no_trainees, None)
    assert r.status == "ready" and llm.kinds() == ["crews"] and r.proposal["trainee_order"] == []


def test_a_model_failure_stops_the_graph_with_its_code():
    with pytest.raises(AgentError) as e:
        run_graph(Scripted(error=AgentError("refused", "cyber")), CANDIDATES, None)
    assert e.value.code == "refused"
