"""OpenRouter as the agent's model (MDA_AGENT_MODE=openrouter), tested with a mocked HTTP layer: no network call, no
key. Checked: the request sent (strict JSON schema, providers that honour it, no personal data in headers), parsing,
every failure mapped to the same AgentError codes as Claude, the mode switch, and the D-103 workflow running end to
end through the adapter."""
import json

import httpx
import pytest

from app.agent.llm import AgentError, OpenRouterLLM, get_llm
from app.agent.workflow import BOARDING_SCHEMA, SCHEDULE_SCHEMA
from app.core.config import get_settings

SCHEMA = {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"], "additionalProperties": False}


def reply(content, model="nvidia/nemotron-3.5-super-vl:free", finish="stop", usage=None, status=200, **extra):
    body = {"id": "gen-1", "model": model, "choices": [{"message": {"role": "assistant", "content": content},
                                                         "finish_reason": finish}],
            "usage": usage or {"prompt_tokens": 120, "completion_tokens": 30}, **extra}
    return httpx.Response(status, json=body)


def llm_with(handler, model="nvidia/nemotron-3.5-super-vl:free"):
    return OpenRouterLLM(model, "sk-or-test-not-a-key", "https://openrouter.ai/api/v1",
                         transport=httpx.MockTransport(handler))


def test_the_request_asks_for_a_strict_schema_from_providers_that_support_it():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"], seen["headers"], seen["body"] = str(request.url), request.headers, json.loads(request.content)
        return reply('{"x": 1}')
    llm = llm_with(handler)
    assert llm.json("system text", "user text", SCHEMA) == {"x": 1}
    assert seen["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert seen["headers"]["authorization"] == "Bearer sk-or-test-not-a-key"
    body = seen["body"]
    assert body["model"] == "nvidia/nemotron-3.5-super-vl:free"
    assert body["messages"] == [{"role": "system", "content": "system text"}, {"role": "user", "content": "user text"}]
    assert body["response_format"] == {"type": "json_schema", "json_schema": {"name": "answer", "strict": True,
                                                                             "schema": SCHEMA}}
    assert body["provider"] == {"require_parameters": True}
    # Only a generic client name: nothing about the user or the project.
    assert seen["headers"]["x-title"] == "scheduling-agent-test" and "http-referer" not in seen["headers"]


def test_each_call_records_model_tokens_and_latency_but_no_text():
    llm = llm_with(lambda r: reply('{"x": 2}', model="nvidia/nemotron-3.5-super-vl"))
    llm.json("s", "secret prompt", SCHEMA)
    call = llm.calls[0]
    assert call["ok"] and call["model"] == "nvidia/nemotron-3.5-super-vl" and call["stop_reason"] == "stop"
    assert call["input_tokens"] == 120 and call["output_tokens"] == 30 and isinstance(call["ms"], int)
    assert "secret prompt" not in json.dumps(llm.calls)


def test_a_fenced_answer_is_read_and_anything_but_an_object_is_refused():
    assert llm_with(lambda r: reply('```json\n{"x": 3}\n```')).json("s", "u", SCHEMA) == {"x": 3}
    for content in ("not json", "[1, 2]", "```\n```"):
        with pytest.raises(AgentError) as e:
            llm_with(lambda r, c=content: reply(c)).json("s", "u", SCHEMA)
        assert e.value.code in ("bad_json", "no_answer")


@pytest.mark.parametrize("response, code", [
    (httpx.Response(429, json={"error": {"code": 429}}), "rate_limited"),
    (httpx.Response(402, json={"error": {"code": 402, "message": "credits"}}), "api_error"),
    (httpx.Response(503, text="upstream down"), "api_error"),
    (httpx.Response(200, json={"error": {"code": 429, "message": "provider rate limited"}}), "rate_limited"),
    (httpx.Response(200, json={"error": {"code": 502, "message": "provider error"}}), "api_error"),
    (httpx.Response(200, json={"choices": []}), "no_answer"),
    (reply('{"x": 1', finish="length"), "truncated"),
    (httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": None, "refusal": "no"},
                                                          "finish_reason": "stop"}]}), "refused"),
    (reply(""), "no_answer"),
])
def test_failures_map_to_the_same_codes_as_claude(response, code):
    with pytest.raises(AgentError) as e:
        llm_with(lambda r: response).json("s", "u", SCHEMA)
    assert e.value.code == code


def test_network_failures_are_api_unreachable():
    def boom(request):
        raise httpx.ConnectError("no route")

    def slow(request):
        raise httpx.ReadTimeout("too slow")
    for handler in (boom, slow):
        llm = llm_with(handler)
        with pytest.raises(AgentError) as e:
            llm.json("s", "u", SCHEMA)
        assert e.value.code == "api_unreachable" and llm.calls[0]["ok"] is False


def test_the_mode_switch(monkeypatch):
    def settings(**env):
        for k in ("MDA_AGENT_MODE", "MDA_OPENROUTER_API_KEY", "MDA_OPENROUTER_MODEL"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
    try:
        settings(MDA_AGENT_MODE="openrouter")
        with pytest.raises(AgentError) as e:
            get_llm()
        assert e.value.code == "agent_off" and "MDA_OPENROUTER_API_KEY" in e.value.detail
        settings(MDA_AGENT_MODE="openrouter", MDA_OPENROUTER_API_KEY="sk-or-test-not-a-key")
        llm = get_llm()
        assert isinstance(llm, OpenRouterLLM) and llm.model == "nvidia/nemotron-3.5-super-vl:free"
        settings(MDA_AGENT_MODE="openrouter", MDA_OPENROUTER_API_KEY="k", MDA_OPENROUTER_MODEL="meta/muse-ember-1.1:free")
        assert get_llm().model == "meta/muse-ember-1.1:free"
        settings()
        with pytest.raises(AgentError):
            get_llm()                       # off by default
    finally:
        settings()


# ---------------- the D-103 workflow end to end through the adapter ----------------

def test_the_review_workflow_runs_through_the_openrouter_adapter(world, db, clock):
    """Both LLM nodes go through OpenRouterLLM over a mocked transport that answers like a model would, from the
    request it receives (the scripted policies of tests/test_agent_workflow.py)."""
    from tests.test_agent_workflow import (THU, FakeModel, amb, answer, capacities, get, mgr, order_answer, placed,
                                           reg, sid)
    from tests.helpers import board
    from tests.test_agent_workflow import NEXT
    from app.agent.proposals import run_next_queued
    clock.set(NEXT)
    for key in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"):
        reg(world, key, THU, evening=True)
    c = mgr()
    b = board(c, world.day(THU))
    capacities(c, b, "reinforcement", [0, 0, 0])
    capacities(c, b, "evening", [2, 1])
    m1, y1, t1, t2 = (sid(db, world, THU, k) for k in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"))
    script = FakeModel(lambda req: answer(req, {"evening": {m1: amb(req), t1: amb(req), y1: amb(req, i=1)}}),
                       order=lambda req: order_answer(req, [t1, t2]))
    schemas = []

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        schema = body["response_format"]["json_schema"]["schema"]
        known = BOARDING_SCHEMA if schema == BOARDING_SCHEMA else SCHEDULE_SCHEMA
        schemas.append("boarding" if known is BOARDING_SCHEMA else "schedule")
        content = script.json(body["messages"][0]["content"], body["messages"][1]["content"], known)
        return reply(json.dumps(content, ensure_ascii=False))
    llm = llm_with(handler)
    r = c.post(f"/api/manage/days/{world.day(THU)}/proposals", {"circumstances": "Synthetic test"})
    assert r.status_code == 202, r.text
    assert run_next_queued(db, NEXT, llm_factory=lambda: llm) is not None
    p = get(c, r.json()["id"])
    assert schemas == ["boarding", "schedule"]
    assert p["proposal"]["agent"]["status"] == "ok" and p["review"]["waiting"]
    assert placed(p) == {world.uid(k) for k in ("thu_mentor", "thu_trainee", "thu_youth")}
    assert p["proposal"]["agent"].get("model") == "nvidia/nemotron-3.5-super-vl:free"
    assert len(llm.calls) == 2 and all(x["ok"] for x in llm.calls)
    assert c.post(f"/api/manage/proposals/{p['id']}/review", {"decision": "approve"}).status_code == 200


def test_a_rate_limited_free_model_leaves_a_usable_proposal_for_review(world, db, clock):
    from tests.test_agent_workflow import THU, NEXT, capacities, get, mgr, of, reg
    from tests.helpers import board
    from app.agent.proposals import run_next_queued
    clock.set(NEXT)
    for key in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"):
        reg(world, key, THU, evening=True)
    c = mgr()
    b = board(c, world.day(THU))
    capacities(c, b, "reinforcement", [0, 0, 0])
    capacities(c, b, "evening", [1, 1])
    llm = llm_with(lambda r: httpx.Response(429, json={"error": {"code": 429, "message": "free-models-per-day"}}))
    r = c.post(f"/api/manage/days/{world.day(THU)}/proposals", None)
    assert run_next_queued(db, NEXT, llm_factory=lambda: llm) is not None
    p = get(c, r.json()["id"])
    assert p["status"] == "ready" and p["proposal"]["agent"]["code"] == "rate_limited"
    assert of(p)["unfilled_reason"] == "agent_unavailable" and p["review"]["waiting"]
