"""The agent's part of a proposal (D-93, D-95), as a LangGraph graph:

    START → propose ──→ check ──(ok)──────────────→ END   answer accepted
               ↑          └──(errors, under 3 tries)┘
                          └──(3 tries)──────────────→ END   not accepted: the caller keeps the places open

propose  one Claude call (app.agent.llm, structured JSON, prompt select_v3): for each shift in scope, which
         candidates take which free places (per ambulance, so mentor–trainee pairing is possible), a reason for every
         person seated and every person left out, and the order of new boarding-order entries for evening trainees.
check    code (`validate_answer`): hard constraints, coverage, completeness, and every factual claim in the reasons
         (app.agent.explain.check_claims). Errors go back to the model.

What code decides, never the model:
- eligibility, capacity, ambulances, double-shift approvals, existing and locked seats;
- evening trainee seats: trainees are not seated by the model; they are appended to the boarding order and take the
  first free place in D-88 order (regular evening ambulances by number, then ambulances with an operating volunteer
  by start time). Existing boarding entries without a seat come first, in their order (`land_trainees`).
Nothing ranks people by level: whether a free place goes to a mentor, a youth volunteer or (through the boarding
order) a trainee is the model's reasoned choice, checked for completeness and facts."""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agent.explain import AGENT_CODES, check_claims
from app.agent.llm import LLM
from app.agent.pipeline import message
from app.agent.validate import MAX_ATTEMPTS

PROMPTS = Path(__file__).parent / "prompts"
SELECT_PROMPT = "select_v3"


def _obj(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


REASON = _obj({"codes": {"type": "array", "items": {"type": "string", "enum": sorted(AGENT_CODES)}},
               "facts": {"type": "array", "items": {"type": "string"}},
               "text": {"type": "string"}, "uncertain": {"type": "boolean"}})

SELECT_SCHEMA = _obj({
    "shifts": {"type": "array", "items": _obj({
        "kind": {"type": "string", "enum": ["morning", "evening"]},
        "seats": {"type": "array", "items": _obj({"id": {"type": "string"}, "ambulance": {"type": "string"},
                                                  "reason": REASON})},
        "not_assigned": {"type": "array", "items": _obj({"id": {"type": "string"}, "reason": REASON})}})},
    "boarding_order": {"type": "array", "items": _obj({"id": {"type": "string"}, "reason": REASON})},
    "notes_for_manager": {"type": "array", "items": {"type": "string"}},
})


def prompt() -> str:
    return (PROMPTS / f"{SELECT_PROMPT}.md").read_text(encoding="utf-8")


# ---------------- deterministic parts ----------------

def land_trainees(shift_req: dict, new_seats: dict[str, list[str]], order: list[str]) -> tuple[dict[str, str], dict[str, int]]:
    """D-88 for the free places only: down `order` (existing unseated boarding entries first, then new ones), each
    trainee takes the first ambulance in D-88 order with a free place. Returns ({sid: ambulance}, free per ambulance)."""
    free = {a["key"]: a["free"] - len(new_seats.get(a["key"], [])) for a in shift_req["ambulances"]}
    landed: dict[str, str] = {}
    for sid in order:
        key = next((k for k in shift_req.get("trainee_ambulance_order", []) if free.get(k, 0) > 0), None)
        if key is None:
            continue
        landed[sid] = key
        free[key] -= 1
    return landed, free


def outcome_of(request: dict, answer: dict) -> dict:
    """What the answer leads to, computed by code (used for the checks and for the proposal)."""
    seated: dict[str, dict[str, str]] = {}
    existing: dict[str, dict[str, str]] = {}
    left_out: dict[str, list[str]] = {}
    free_after: dict[str, int] = {}
    new_order = [b["id"] for b in answer.get("boarding_order", [])]
    landed_all: dict[str, str] = {}
    by_kind = {s.get("kind"): s for s in answer.get("shifts", [])}
    for s in request["shifts"]:
        kind = s["kind"]
        got = by_kind.get(kind, {})
        seats: dict[str, list[str]] = {}
        seated[kind] = {}
        for seat in got.get("seats", []):
            seats.setdefault(seat["ambulance"], []).append(seat["id"])
            seated[kind][seat["id"]] = seat["ambulance"]
        existing[kind] = {sid: a["key"] for a in s["ambulances"] for sid in a["seated"]}
        if s.get("trainees_go_to_boarding_order"):
            order = [sid for sid in s.get("boarding_order_existing", []) if sid in s["candidates"]] + \
                [sid for sid in new_order if sid in s["candidates"]]
            landed, free = land_trainees(s, seats, order)
            seated[kind].update(landed)
            landed_all.update(landed)
        else:
            free = {a["key"]: a["free"] - len(seats.get(a["key"], [])) for a in s["ambulances"]}
        free_after[kind] = sum(max(0, v) for v in free.values())
        left_out[kind] = [sid for sid in s["candidates"] if sid not in seated[kind]
                          and not (s.get("trainees_go_to_boarding_order") and sid in new_order)]
    return {"seated": seated, "existing": existing, "left_out": left_out, "free_after": free_after,
            "boarding": new_order, "landed": landed_all}


def validate_answer(request: dict, answer: dict) -> list[dict]:
    """Hard constraints, coverage and completeness, then the facts behind every reason."""
    if not isinstance(answer, dict) or not isinstance(answer.get("shifts"), list):
        return [{"code": "malformed", "detail": "The answer must have a 'shifts' list."}]
    errors = []

    def err(code, detail):
        errors.append({"code": code, "detail": detail})

    level = {sid: p["level"] for sid, p in request["people"].items()}
    both_ok = set(request.get("approved_both_shifts", []))
    wanted = {s["kind"]: s for s in request["shifts"]}
    got = {}
    for s in answer["shifts"]:
        kind = s.get("kind")
        if kind not in wanted:
            err("unknown_shift", f"Shift {kind!r} was not asked for.")
        elif kind in got:
            err("duplicate_shift", f"Shift {kind} appears twice.")
        else:
            got[kind] = s
    for kind in wanted:
        if kind not in got:
            err("missing_shift", f"Shift {kind} is missing; answer every shift you were given.")
    if errors:
        return errors

    seat_kinds: dict[str, list[str]] = {}
    new_order = [b.get("id") for b in answer.get("boarding_order", [])]
    for kind, s in wanted.items():
        cands = set(s["candidates"])
        boarding_shift = s.get("trainees_go_to_boarding_order", False)
        free = {a["key"]: a["free"] for a in s["ambulances"]}
        mentioned: list[str] = []
        for seat in got[kind].get("seats", []):
            sid, key = seat.get("id"), seat.get("ambulance")
            mentioned.append(sid)
            if sid not in cands:
                err("not_a_candidate", f"{sid!r} is not a candidate to seat in {kind}. Seat only the given ids.")
                continue
            if key not in free:
                err("unknown_ambulance", f"Ambulance {key!r} is not an active ambulance of {kind}.")
                continue
            if boarding_shift and level.get(sid) == "trainee":
                err("trainee_seat", f"{sid} is a trainee: in {kind} trainees go on the boarding order, not into a seat.")
                continue
            free[key] -= 1
            seat_kinds.setdefault(sid, []).append(kind)
        for key, n in free.items():
            if n < 0:
                err("over_capacity", f"Ambulance {key} in {kind} gets {-n} more people than its free places.")
        for item in got[kind].get("not_assigned", []):
            mentioned.append(item.get("id"))
            if item.get("id") not in cands:
                err("not_a_candidate", f"{item.get('id')!r} is not a candidate of {kind}.")
        if boarding_shift:
            mentioned += [sid for sid in new_order if sid in cands]
        for sid in sorted(cands):
            n = mentioned.count(sid)
            if n == 0:
                err("missing_candidate", f"{sid} is missing from {kind}: seat them, leave them out with a reason"
                                         + (", or put them on the boarding order." if boarding_shift else "."))
            elif n > 1:
                err("duplicate_candidate", f"{sid} appears more than once in {kind}.")
    for sid, kinds in seat_kinds.items():
        if len(kinds) > 1 and sid not in both_ok:
            err("two_shifts", f"{sid} is seated in both Saturday shifts without the Saturday manager's approval.")
    evening = next((s for s in request["shifts"] if s.get("trainees_go_to_boarding_order")), None)
    existing_order = set(evening.get("boarding_order_existing", [])) if evening else set()
    for sid in new_order:
        if evening is None or sid not in evening["candidates"] or level.get(sid) != "trainee":
            err("boarding_not_allowed", f"{sid!r} cannot go on the boarding order: evening trainee candidates only.")
        elif sid in existing_order:
            err("boarding_existing", f"{sid} is already on the boarding order; it is kept as it is.")
    if len(set(new_order)) != len(new_order):
        err("boarding_duplicate", "The boarding order lists someone twice.")
    if errors:
        return errors

    out = outcome_of(request, answer)
    for kind, s in wanted.items():
        if out["free_after"][kind] <= 0:
            continue
        could = [sid for sid in out["left_out"][kind]
                 if not any(sid in out["seated"][k] for k in out["seated"] if k != kind) or sid in both_ok]
        if could:
            err("vacancy_left_open", f"{out['free_after'][kind]} place(s) stay free in {kind} while "
                                     f"{', '.join(could)} are left out. Fill the places.")
    items = []
    for kind in wanted:
        for seat in got[kind].get("seats", []):
            items.append({"subject": seat["id"], "shift": kind, "decision": "assigned", "ambulance": seat["ambulance"],
                          "reason": seat.get("reason")})
        for item in got[kind].get("not_assigned", []):
            items.append({"subject": item["id"], "shift": kind, "decision": "not_assigned", "reason": item.get("reason")})
    for b in answer.get("boarding_order", []):
        items.append({"subject": b["id"], "shift": "evening", "decision": "boarding",
                      "ambulance": out["landed"].get(b["id"]), "reason": b.get("reason")})
    errors += check_claims(request, out, items)
    return errors


# ---------------- the graph ----------------

class SelectState(TypedDict, total=False):
    request: dict
    answer: dict | None
    errors: list[dict]
    attempts: int


@dataclass
class SelectionResult:
    ok: bool
    answer: dict | None
    attempts: int
    errors: list[dict] = field(default_factory=list)


def build_graph(llm: LLM, validator: Callable[[dict, dict], list[dict]] = validate_answer):
    def propose(state: SelectState) -> dict:
        errors = state.get("errors") or []
        request = dict(state["request"])
        notes = request.pop("circumstances", None)
        feedback = request.pop("manager_feedback", None)
        text_notes = "\n".join(x for x in (f"Circumstances (cite as 'circumstances'): {notes}" if notes else None,
                                           f"Feedback on the previous version, for this run only: {feedback}"
                                           if feedback else None) if x)
        if notes:
            request["circumstances_given"] = True
        answer = llm.json(prompt(), message(**request, manager_notes=text_notes or None,
                                            **({"errors_in_your_previous_answer": errors} if errors else {})),
                          SELECT_SCHEMA)
        return {"answer": answer, "attempts": state.get("attempts", 0) + 1}

    def check(state: SelectState) -> dict:
        return {"errors": validator(state["request"], state["answer"])}

    def after_check(state: SelectState) -> str:
        if not state["errors"] or state["attempts"] >= MAX_ATTEMPTS:
            return END
        return "propose"

    g = StateGraph(SelectState)
    g.add_node("propose", propose)
    g.add_node("check", check)
    g.add_edge(START, "propose")
    g.add_edge("propose", "check")
    g.add_conditional_edges("check", after_check, ["propose", END])
    return g.compile()


def run_selection(llm: LLM, request: dict) -> SelectionResult:
    """Raises AgentError when the model itself fails (switched off, refusal, API error)."""
    final = build_graph(llm).invoke({"request": request})
    errors = final.get("errors") or []
    return SelectionResult(ok=not errors, answer=final.get("answer") if not errors else None,
                           attempts=final.get("attempts", 0), errors=errors)
