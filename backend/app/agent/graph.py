"""The scheduling-proposal agent as a LangGraph graph (Steps 3–5 of docs/SCHEDULING_AGENT_PLAN.md).

    START → order ──(ok)──────────→ crews → validate ──(ok)──────────→ END  ready
              ↑ └─(errors, <3 tries)┘        ↑   └─(hard errors, <3 tries)┘
              └─(errors, 3 tries) → order_failed (raises)       (3 tries) → END  failed

order     Step 3: rank the evening/reinforcement trainee candidates; code checks the answer (check_order).
crews     Step 4: seats and the final boarding order, given the order and the previous hard errors.
validate  Step 5: the hard rules in code (validate_proposal). Hard errors go back to crews.

The graph only decides; it touches no database. The candidates (Step 1) come in, a proposal comes out, and the
manager still applies it to the draft and publishes by hand. Model calls go through app.agent.llm (the official
Anthropic SDK); LangGraph only runs the flow."""
from dataclasses import dataclass
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.agent.llm import LLM, AgentError
from app.agent.pipeline import (
    CREWS_PROMPT,
    CREWS_SCHEMA,
    ORDER_PROMPT,
    ORDER_SCHEMA,
    boarding_trainees,
    check_order,
    message,
    prompt,
)
from app.agent.validate import MAX_ATTEMPTS, validate_proposal


class ProposalState(TypedDict, total=False):
    candidates: dict           # the Step 1 payload (short ids only)
    instructions: str | None   # the manager's circumstances for this run
    order: list[dict] | None   # Step 3 result, sorted by rank
    order_errors: list[dict]
    order_attempts: int
    proposal: dict | None      # Step 4 result
    errors: list[dict]         # hard errors of the last proposal, sent back to crews
    validation: dict
    attempts: int


@dataclass
class GraphResult:
    status: str                # "ready" or "failed"
    proposal: dict | None
    validation: dict
    attempts: int              # crews tries
    order_attempts: int


def build_graph(llm: LLM):
    def order(state: ProposalState) -> dict:
        trainees = boarding_trainees(state["candidates"])
        if not trainees:
            return {"order": [], "order_errors": []}
        errors = state.get("order_errors") or []
        answer = llm.json(prompt(ORDER_PROMPT), message(
            candidates=state["candidates"], trainees_to_order=trainees, manager_notes=state.get("instructions"),
            **({"errors_in_your_previous_answer": errors} if errors else {})), ORDER_SCHEMA)
        attempts = state.get("order_attempts", 0) + 1
        errors = check_order(trainees, answer)
        if errors:
            return {"order_attempts": attempts, "order_errors": errors}
        ranked = sorted(answer["order"], key=lambda i: (i["rank"], trainees.index(i["id"])))
        return {"order_attempts": attempts, "order_errors": [], "order": ranked}

    def after_order(state: ProposalState) -> str:
        if state.get("order") is not None:
            return "crews"
        return "order" if state.get("order_attempts", 0) < MAX_ATTEMPTS else "order_failed"

    def order_failed(state: ProposalState) -> dict:
        raise AgentError("order_failed", "; ".join(e["detail"] for e in state.get("order_errors", [])))

    def crews(state: ProposalState) -> dict:
        errors = [{"code": e["code"], "detail": e["detail"]} for e in state.get("errors") or []]
        answer = llm.json(prompt(CREWS_PROMPT), message(
            candidates=state["candidates"], boarding_order=state["order"], manager_notes=state.get("instructions"),
            **({"errors_in_your_previous_answer": errors} if errors else {})), CREWS_SCHEMA)
        if isinstance(answer, dict):
            answer["trainee_order"] = state["order"]  # the manager sees the reason for every trainee
        return {"proposal": answer, "attempts": state.get("attempts", 0) + 1}

    def validate(state: ProposalState) -> dict:
        v = validate_proposal(state["candidates"], state["proposal"])
        return {"validation": v.as_dict(), "errors": v.errors}

    def after_validate(state: ProposalState) -> str:
        if state["validation"]["ok"] or state["attempts"] >= MAX_ATTEMPTS:
            return END
        return "crews"

    g = StateGraph(ProposalState)
    g.add_node("order", order)
    g.add_node("order_failed", order_failed)
    g.add_node("crews", crews)
    g.add_node("validate", validate)
    g.add_edge(START, "order")
    g.add_conditional_edges("order", after_order, ["order", "crews", "order_failed"])
    g.add_edge("crews", "validate")
    g.add_conditional_edges("validate", after_validate, ["crews", END])
    return g.compile()


def run_graph(llm: LLM, candidates: dict, instructions: str | None) -> GraphResult:
    """Build one proposal. Raises AgentError when the model fails (refusal, API error, order never valid)."""
    final = build_graph(llm).invoke({"candidates": candidates, "instructions": instructions})
    return GraphResult(status="ready" if final["validation"]["ok"] else "failed", proposal=final.get("proposal"),
                       validation=final["validation"], attempts=final.get("attempts", 0),
                       order_attempts=final.get("order_attempts", 0))
