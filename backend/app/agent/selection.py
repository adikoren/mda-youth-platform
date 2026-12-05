"""The agent's choice between competing candidates (D-93), as a LangGraph graph:

    START → rank ──→ check ──(ok)──────────────→ END   ranking accepted
              ↑        └──(errors, under 3 tries)┘
                       └──(3 tries)──────────────→ END   not accepted: the caller returns a partial proposal

rank    one Claude call (app.agent.llm, structured JSON): for every contested shift, an ordering of that shift's
        eligible candidates with a short reason each, and on Saturday a preferred shift for each person who could
        go to either. The model never sees names, user ids, sensitive notes or mentor feedback.
check   code: each ordering is exactly the given candidates, each once, each with a reason; each preference names
        exactly the given people and a shift they can go to. Errors go back to the model.

The model only orders people. Who actually gets a seat is decided in code by `allocate`: the shift's free places,
the D-70 level order inside an ambulance (mentor → youth → trainee), trainees already on the manager's boarding order
first in that order, then the model's ordering. So capacity, eligibility, double-shift approvals and existing seats
can never be overridden by the model or by the manager's free text."""
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.agent.llm import LLM
from app.agent.pipeline import message
from app.agent.validate import MAX_ATTEMPTS

PROMPTS = Path(__file__).parent / "prompts"
SELECT_PROMPT = "select_v1"
LEVELS = ("mentor", "youth", "trainee")


def _obj(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


SELECT_SCHEMA = _obj({
    "shifts": {"type": "array", "items": _obj({
        "kind": {"type": "string", "enum": ["morning", "evening"]},
        "ranking": {"type": "array", "items": _obj({
            "id": {"type": "string"}, "reason": {"type": "string"}, "uncertain": {"type": "boolean"}})}})},
    "shift_preference": {"type": "array", "items": _obj({
        "id": {"type": "string"}, "shift": {"type": "string", "enum": ["morning", "evening"]},
        "reason": {"type": "string"}})},
    "notes_for_manager": {"type": "array", "items": {"type": "string"}},
})


def prompt() -> str:
    return (PROMPTS / f"{SELECT_PROMPT}.md").read_text(encoding="utf-8")


def check_answer(request: dict, answer: dict) -> list[dict]:
    """Code checks of the model's answer against the request (short ids)."""
    if not isinstance(answer, dict) or not isinstance(answer.get("shifts"), list):
        return [{"code": "malformed", "detail": "The answer must have a 'shifts' list."}]
    errors = []
    wanted = {s["kind"]: s["rank"] for s in request["shifts"]}
    got = {}
    for s in answer["shifts"]:
        kind = s.get("kind")
        if kind not in wanted:
            errors.append({"code": "unknown_shift", "detail": f"Shift {kind!r} was not asked for."})
        elif kind in got:
            errors.append({"code": "duplicate_shift", "detail": f"Shift {kind} appears twice."})
        else:
            got[kind] = s.get("ranking") or []
    for kind, ids in wanted.items():
        if kind not in got:
            errors.append({"code": "missing_shift", "detail": f"Shift {kind} has no ranking."})
            continue
        ranked = [r.get("id") for r in got[kind]]
        for sid in sorted(set(ranked) - set(ids), key=str):
            errors.append({"code": "not_a_candidate",
                           "detail": f"{sid!r} is not an eligible candidate to rank for {kind}. Rank only the given ids."})
        for sid in ids:
            if ranked.count(sid) == 0:
                errors.append({"code": "missing_candidate", "detail": f"{sid} is missing from the {kind} ranking."})
            elif ranked.count(sid) > 1:
                errors.append({"code": "duplicate_candidate", "detail": f"{sid} appears more than once in {kind}."})
        for r in got[kind]:
            if not str(r.get("reason") or "").strip():
                errors.append({"code": "missing_reason", "detail": f"{r.get('id')} in {kind} has no reason."})
    flexible = set(request.get("may_go_to_either_shift", []))
    prefs = answer.get("shift_preference") or []
    named = [p.get("id") for p in prefs]
    for sid in sorted(set(named) - flexible, key=str):
        errors.append({"code": "not_flexible", "detail": f"{sid!r} is not one of the people who may go to either shift."})
    for sid in sorted(flexible):
        if named.count(sid) != 1:
            errors.append({"code": "missing_preference", "detail": f"{sid} needs exactly one shift preference."})
    return errors


class SelectState(TypedDict, total=False):
    request: dict
    instructions: str | None
    answer: dict | None
    errors: list[dict]
    attempts: int


@dataclass
class SelectionResult:
    ok: bool
    answer: dict | None
    attempts: int
    errors: list[dict] = field(default_factory=list)


def build_graph(llm: LLM):
    def rank(state: SelectState) -> dict:
        errors = state.get("errors") or []
        answer = llm.json(prompt(), message(
            **state["request"], manager_notes=state.get("instructions"),
            **({"errors_in_your_previous_answer": errors} if errors else {})), SELECT_SCHEMA)
        return {"answer": answer, "attempts": state.get("attempts", 0) + 1}

    def check(state: SelectState) -> dict:
        return {"errors": check_answer(state["request"], state["answer"])}

    def after_check(state: SelectState) -> str:
        if not state["errors"] or state["attempts"] >= MAX_ATTEMPTS:
            return END
        return "rank"

    g = StateGraph(SelectState)
    g.add_node("rank", rank)
    g.add_node("check", check)
    g.add_edge(START, "rank")
    g.add_edge("rank", "check")
    g.add_conditional_edges("check", after_check, ["rank", END])
    return g.compile()


def run_selection(llm: LLM, request: dict, instructions: str | None) -> SelectionResult:
    """Raises AgentError when the model itself fails (switched off, refusal, API error)."""
    final = build_graph(llm).invoke({"request": request, "instructions": instructions})
    errors = final.get("errors") or []
    return SelectionResult(ok=not errors, answer=final.get("answer") if not errors else None,
                           attempts=final.get("attempts", 0), errors=errors)


# ---------------- allocation: code decides who gets a seat ----------------

def allocate(kinds: list[str], free: dict[str, int], level: dict[str, str], order: dict[str, list[str]],
             fixed_trainees: dict[str, list[str]], flexible: set[str], preference: dict[str, str],
             both_ok: set[str]) -> dict[str, list[str]]:
    """Seats per shift. `order[kind]` is the model's ordering of the shift's eligible candidates (fixed boarding-order
    trainees excluded); `fixed_trainees[kind]` are trainees already on the manager's boarding order, in its order.
    Level by level (D-70: mentor, youth, trainee), every shift takes its candidates in order while it has free
    places. A person who could go to either Saturday shift is offered to their preferred shift first and to the other
    one only if places are still free there; without an approval they get one shift at most."""
    seats: dict[str, list[str]] = {k: [] for k in kinds}
    left = dict(free)
    taken: set[str] = set()

    def queue(kind: str, lvl: str) -> list[str]:
        fixed = [u for u in fixed_trainees.get(kind, []) if lvl == "trainee"]
        return fixed + [u for u in order.get(kind, []) if level.get(u) == lvl and u not in fixed]

    for lvl in LEVELS:
        for preferred_pass in (True, False):
            for kind in kinds:
                for u in queue(kind, lvl):
                    if left[kind] <= 0:
                        break
                    if u in seats[kind] or (u in taken and u not in both_ok):
                        continue
                    if preferred_pass and u in flexible and preference.get(u, kind) != kind:
                        continue
                    seats[kind].append(u)
                    left[kind] -= 1
                    taken.add(u)
    return seats
