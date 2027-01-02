"""The "Generate proposal" flow as one LangGraph workflow with the manager in the loop (D-103).

    START
      │
      ▼
    eligible ──────── code: who registered (or was added by the manager) and may be placed: active, level,
      │               double-shift approvals; free places; locks (seats the manager kept) re-checked
      ▼
    soft_context ──── code: the soft facts for the model (confirmed participation, cases, waiting on the boarding order,
      │               card guidance, circumstances) and the manager's marks and comments from earlier rounds
      ◇ ──────────── nothing to decide ─────────────────────────────────────────────┐
      ├─ evening trainees to order ─▶ boarding_order (LLM) ◀─┐ errors, < 3 tries      │
      │                                  │ ────────────────────┘                     │
      │                                  │ failed ───────────────────────────────────┤
      ▼                                  ▼                                            │
    schedule (LLM) ◀── errors, < 3 tries ─ validate (code) ── ok / failed ──▶ save_version (code)
      └────────────────────────────────────▶ validate                                 │
                                                                                      ▼
                                                                             manager_review (human: interrupt)
                                                                               │ approve        │ reject + marks
                                                                               ▼                │ round < 3 → eligible
                                                                             apply_to_draft     │ round = 3 → END
                                                                               │ ok → END       ▼ (manager finishes)
                                                                               └ error → manager_review

- The model never decides a rule: code computes eligibility, capacity, locks, approvals and validates every answer
  (hard rules, the boarding order being followed, coverage, every claim in every reason).
- The evening trainees are ordered by the first LLM node; the second seats everyone, trainees included, in any
  ambulance but only in boarding-order order (a trainee is never seated while an earlier one waits).
- If the model is switched off, fails or never passes validation, save_version falls back to the code engine
  (app.agent.fill.fill_free_places): contested places stay open for the manager, the rest is placed mechanically.
  The manager still reviews.
- The manager's marks are data for the next round: a kept seat becomes a lock, a rejected seat (that person in that
  ambulance) or a rejected boarding entry is excluded and checked, and the comment goes to the model.
- The graph state lives in Postgres (langgraph-checkpoint-postgres, thread = the run's id), so the pause for the
  manager survives between the worker (which runs the model nodes) and the API (which takes the decision).
- Approval writes the version into the draft (app.agent.apply, revalidated, all or nothing). Publication stays a
  separate action. After three rejections the loop ends; the last version stays for the manager to finish by hand.
"""
import json
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from sqlalchemy.orm import Session

from app.agent.explain import AGENT_CODES, agent_explanation, check_claims, rule
from app.agent.llm import AgentError
from app.agent.pipeline import message
from app.agent.validate import MAX_ATTEMPTS

MAX_ROUNDS = 3
PROMPTS = Path(__file__).parent / "prompts"
BOARDING_PROMPT, SCHEDULE_PROMPT = "boarding_v1", "schedule_v1"


def _obj(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


REASON = _obj({"codes": {"type": "array", "items": {"type": "string", "enum": sorted(AGENT_CODES)}},
               "facts": {"type": "array", "items": {"type": "string"}},
               "text": {"type": "string"}, "uncertain": {"type": "boolean"}})
BOARDING_SCHEMA = _obj({"order": {"type": "array", "items": _obj({"id": {"type": "string"}, "reason": REASON})},
                        "notes_for_manager": {"type": "array", "items": {"type": "string"}}})
SCHEDULE_SCHEMA = _obj({
    "shifts": {"type": "array", "items": _obj({
        "kind": {"type": "string", "enum": ["morning", "evening"]},
        "seats": {"type": "array", "items": _obj({"id": {"type": "string"}, "ambulance": {"type": "string"},
                                                  "reason": REASON})},
        "not_assigned": {"type": "array", "items": _obj({"id": {"type": "string"}, "reason": REASON})}})},
    "notes_for_manager": {"type": "array", "items": {"type": "string"}},
})


def _prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8")


# ---------------- state and run context ----------------

class ReviewState(TypedDict, total=False):
    # the run
    day_id: str
    actor_id: str
    proposal_id: str            # the version this round writes into
    round: int
    circumstances: str | None
    # the manager's marks, carried from round to round
    locks: list[dict]           # kept seats / boarding entries (become locks)
    rejected: list[dict]        # [{"user_id", "shift", "slot_key"} | {"user_id", "shift": "evening", "boarding": True}]
    comments: list[str]
    previous: dict | None       # the previous version's placements (context for the model)
    # step 1 (code)
    step1: dict
    fingerprint: dict
    # step 2 (code)
    request: dict
    id_map: dict
    slot_map: dict
    guidance_map: dict
    route: str                  # "boarding" | "schedule" | "nothing"
    # the model steps
    boarding: list[dict] | None
    boarding_notes: list[str]
    boarding_errors: list[dict]
    boarding_attempts: int
    answer: dict | None
    errors: list[dict]
    attempts: int
    model: str | None
    agent_failed: dict | None   # {"code", "detail"} when the model could not give a valid answer
    # the review
    decision: dict | None
    apply_error: dict | None
    finished: str | None        # "approved" | "rounds_exhausted"
    applied: dict | None        # what apply_to_draft wrote (seats added, boarding entries...)


@dataclass
class RunContext:
    db: Session
    now: datetime
    llm_factory: Callable | None = None


# ---------------- deterministic checks ----------------

def _structure_errors(request: dict, answer: dict) -> tuple[list[dict], dict]:
    if not isinstance(answer, dict) or not isinstance(answer.get("shifts"), list):
        return [{"code": "malformed", "detail": "The answer must have a 'shifts' list."}], {}
    errors, got = [], {}
    wanted = {s["kind"] for s in request["shifts"]}
    for s in answer["shifts"]:
        kind = s.get("kind")
        if kind not in wanted:
            errors.append({"code": "unknown_shift", "detail": f"Shift {kind!r} was not asked for."})
        elif kind in got:
            errors.append({"code": "duplicate_shift", "detail": f"Shift {kind} appears twice."})
        else:
            got[kind] = s
    for kind in wanted - set(got):
        errors.append({"code": "missing_shift", "detail": f"Shift {kind} is missing; answer every shift you were given."})
    return errors, got


def schedule_outcome(request: dict, answer: dict) -> dict:
    """What a schedule answer leads to, computed by code (for the checks and the claims)."""
    by_kind = {s.get("kind"): s for s in answer.get("shifts", [])}
    seated, existing, left_out, free_after = {}, {}, {}, {}
    order: list[str] = []
    for s in request["shifts"]:
        kind = s["kind"]
        seated[kind] = {seat["id"]: seat["ambulance"] for seat in by_kind.get(kind, {}).get("seats", [])}
        existing[kind] = {sid: a["key"] for a in s["ambulances"] for sid in a["seated"]}
        waiting = set(s.get("boarding_order", [])) - set(seated[kind])
        if kind == "evening":
            order = list(s.get("boarding_order", []))
        left_out[kind] = [sid for sid in s["candidates"] if sid not in seated[kind] and sid not in waiting]
        free = {a["key"]: a["free"] for a in s["ambulances"]}
        for key in seated[kind].values():
            free[key] = free.get(key, 0) - 1
        free_after[kind] = sum(max(0, v) for v in free.values())
    return {"seated": seated, "existing": existing, "left_out": left_out, "free_after": free_after,
            "boarding": order, "landed": {}}


def validate_schedule(request: dict, answer: dict) -> list[dict]:
    """Hard rules, the boarding order, the manager's rejections, coverage, then every claim in every reason."""
    errors, got = _structure_errors(request, answer)
    if errors:
        return errors

    def err(code, detail):
        errors.append({"code": code, "detail": detail})

    level = {sid: p["level"] for sid, p in request["people"].items()}
    both_ok = set(request.get("approved_both_shifts", []))
    review = request.get("manager_review", {})
    rejected = {(r["id"], r["shift"], r["ambulance"]) for r in review.get("rejected_seats", [])}
    seat_kinds: dict[str, list[str]] = {}
    for s in request["shifts"]:
        kind = s["kind"]
        cands = set(s["candidates"])
        order = s.get("boarding_order", []) if kind == "evening" else []
        free = {a["key"]: a["free"] for a in s["ambulances"]}
        seated_here: set[str] = set()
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
            if (sid, kind, key) in rejected:
                err("rejected_by_manager", f"The manager rejected {sid} in ambulance {key} ({kind}). Choose otherwise.")
            if kind == "evening" and level.get(sid) == "trainee" and sid not in order:
                err("trainee_not_on_order", f"{sid} is an evening trainee who is not on the boarding order.")
            free[key] -= 1
            seated_here.add(sid)
            seat_kinds.setdefault(sid, []).append(kind)
        for key, n in free.items():
            if n < 0:
                err("over_capacity", f"Ambulance {key} in {kind} gets {-n} more people than its free places.")
        for item in got[kind].get("not_assigned", []):
            mentioned.append(item.get("id"))
            if item.get("id") not in cands:
                err("not_a_candidate", f"{item.get('id')!r} is not a candidate of {kind}.")
        waiting = [sid for sid in order if sid in cands and sid not in seated_here]
        for sid in sorted(cands):
            n = mentioned.count(sid)
            if n == 0 and sid not in waiting:
                err("missing_candidate", f"{sid} is missing from {kind}: seat them or leave them out with a reason.")
            elif n > 1:
                err("duplicate_candidate", f"{sid} appears more than once in {kind}.")
        # The boarding order is followed: the trainees seated are exactly a prefix of the order.
        seated_order = [i for i, sid in enumerate(order) if sid in seated_here]
        if seated_order and max(seated_order) + 1 != len(seated_order):
            skipped = [sid for sid in order[:max(seated_order)] if sid not in seated_here]
            err("boarding_order_skipped", f"{', '.join(skipped)} wait(s) while a trainee later in the boarding order "
                                          f"is seated in {kind}. Follow the boarding order.")
    for sid, kinds in seat_kinds.items():
        if len(kinds) > 1 and sid not in both_ok:
            err("two_shifts", f"{sid} is seated in both Saturday shifts without the Saturday manager's approval.")
    if errors:
        return errors
    out = schedule_outcome(request, answer)
    for s in request["shifts"]:
        kind = s["kind"]
        if out["free_after"][kind] <= 0:
            continue
        waiting = [sid for sid in s.get("boarding_order", []) if sid in s["candidates"]
                   and sid not in out["seated"][kind]]
        could = [sid for sid in out["left_out"][kind] + waiting
                 if not any(sid in out["seated"][k] for k in out["seated"] if k != kind) or sid in both_ok]
        if could:
            err("vacancy_left_open", f"{out['free_after'][kind]} place(s) stay free in {kind} while "
                                     f"{', '.join(could)} could take them. Fill the places.")
    items = []
    for kind, s in got.items():
        for seat in s.get("seats", []):
            items.append({"subject": seat["id"], "shift": kind, "decision": "assigned", "ambulance": seat["ambulance"],
                          "reason": seat.get("reason")})
        for item in s.get("not_assigned", []):
            items.append({"subject": item["id"], "shift": kind, "decision": "not_assigned", "reason": item.get("reason")})
    return errors + check_claims(request, out, items)


def validate_boarding(request: dict, to_order: list[str], fixed: list[str], answer: dict) -> list[dict]:
    """Every trainee to order exactly once, nobody else; then the claims of every reason."""
    if not isinstance(answer, dict) or not isinstance(answer.get("order"), list):
        return [{"code": "malformed", "detail": "The answer must have an 'order' list."}]
    errors = []
    ids = [o.get("id") for o in answer["order"]]
    for sid in ids:
        if sid not in to_order:
            errors.append({"code": "not_to_order", "detail": f"{sid!r} is not one of trainees_to_order."})
    for sid in to_order:
        n = ids.count(sid)
        if n == 0:
            errors.append({"code": "missing_trainee", "detail": f"{sid} is missing from the order."})
        elif n > 1:
            errors.append({"code": "duplicate_trainee", "detail": f"{sid} appears more than once."})
    if errors:
        return errors
    outcome = {"seated": {}, "existing": {}, "left_out": {}, "free_after": {}, "boarding": fixed + ids, "landed": {}}
    items = [{"subject": o["id"], "shift": "evening", "decision": "boarding", "ambulance": None,
              "reason": o.get("reason")} for o in answer["order"]]
    return check_claims(request, outcome, items)


# ---------------- nodes ----------------

def _load(ctx: RunContext, state: ReviewState):
    from app.access.context import load_actor
    from app.agent.fill import load_state, target_kinds
    from app.scheduling.service import get_day
    day = get_day(ctx.db, uuid.UUID(state["day_id"]))
    actor = load_actor(ctx.db, uuid.UUID(state["actor_id"]), ctx.now)
    st = load_state(ctx.db, day)
    kinds = [k for k in target_kinds(day) if k in st.shifts]
    return day, actor, st, kinds


def eligible_node(state: ReviewState, runtime: Runtime[RunContext]) -> dict:
    """Code: the registered (or manager-added) people who may be placed, free places and the kept seats (locks)."""
    from app.agent.candidates import require_agent_access
    from app.agent.fill import eligibility_and_locks, fingerprint, free_places
    from app.core.errors import bad_request
    ctx = runtime.context
    day, actor, st, kinds = _load(ctx, state)
    require_agent_access(actor, day)
    if "evening" not in kinds:
        raise bad_request("no_evening_shift", "אין משמרת ערב בתאריך זה")
    eligible, excluded, explanations, conflicts, pinned, boarding_pins = eligibility_and_locks(
        st, kinds, state.get("locks") or [])
    free = {k: free_places(st, st.shifts[k], pinned[k]) for k in kinds}
    waiting = [u for u, k, _ in st.boarding if k == "evening" and u in eligible.get("evening", [])]
    step1 = {
        "kinds": kinds,
        "eligible": {k: [str(u) for u in v] for k, v in eligible.items()},
        "excluded": excluded, "explanations": explanations, "conflicts": conflicts,
        "pinned": {k: [[str(u), str(s)] for u, s in v] for k, v in pinned.items()},
        "boarding_pins": [str(u) for u in boarding_pins],
        "waiting": [str(u) for u in waiting],
        "free": {k: {str(s): n for s, n in v.items()} for k, v in free.items()},
    }
    return {"step1": step1, "fingerprint": fingerprint(st), "boarding": None, "boarding_errors": [],
            "boarding_attempts": 0, "answer": None, "errors": [], "attempts": 0, "agent_failed": None}


def soft_context_node(state: ReviewState, runtime: Runtime[RunContext]) -> dict:
    """Code: everything soft the model weighs (confirmed participation, cases, waiting, guidance, circumstances) and
    the manager's marks and comments from earlier rounds, in short ids."""
    from app.agent.fill import model_request
    from app.cards.service import scheduling_guidance
    ctx = runtime.context
    day, actor, st, _ = _load(ctx, state)
    s1 = state["step1"]
    kinds = s1["kinds"]
    eligible = {k: [uuid.UUID(u) for u in v] for k, v in s1["eligible"].items()}
    pinned = {k: [(uuid.UUID(u), uuid.UUID(s)) for u, s in v] for k, v in s1["pinned"].items()}
    free = {k: {uuid.UUID(s): n for s, n in v.items()} for k, v in s1["free"].items()}
    boarding_pins = [uuid.UUID(u) for u in s1["boarding_pins"]]
    waiting = [uuid.UUID(u) for u in s1["waiting"]] + boarding_pins
    scope = {u for k in kinds for u in eligible[k]} | set(boarding_pins) | \
        {u for k in kinds for users in st.seats[st.shifts[k].id].values() for u in users}
    guidance = scheduling_guidance(ctx.db, actor, day, scope, ctx.now)
    comments = state.get("comments") or []
    request, id_map, slot_map, gmap = model_request(
        ctx.db, actor, day, st, kinds, eligible, free, pinned, waiting, guidance, ctx.now,
        state.get("circumstances"), comments[-1] if comments else None, state.get("previous"))
    short = {str(u): sid for sid, u in id_map.items()}
    slot_short = {str(v): k for k, v in slot_map.items()}
    rejected = state.get("rejected") or []
    request["manager_review"] = {
        "round": state.get("round", 1), "max_rounds": MAX_ROUNDS,
        "kept_seats": [{"id": short[l["user_id"]], "shift": l["shift"], "ambulance": slot_short.get(l.get("slot_key"))}
                       for l in state.get("locks") or [] if not l.get("boarding") and l["user_id"] in short],
        "kept_boarding": [short[l["user_id"]] for l in state.get("locks") or []
                          if l.get("boarding") and l["user_id"] in short],
        "rejected_seats": [{"id": short[r["user_id"]], "shift": r["shift"], "ambulance": slot_short[r["slot_key"]]}
                           for r in rejected if not r.get("boarding") and r["user_id"] in short
                           and r.get("slot_key") in slot_short],
        "rejected_boarding": [short[r["user_id"]] for r in rejected if r.get("boarding") and r["user_id"] in short],
        "comments": comments}
    evening = next((s for s in request["shifts"] if s["kind"] == "evening"), None)
    to_order = []
    if evening is not None:
        evening["trainees_go_to_boarding_order"] = False
        evening["boarding_order"] = list(evening.get("boarding_order_existing", []))
        # Kept (locked) boarding entries are on the order and may be seated, like the existing waiting entries.
        pins = [short[u] for u in s1["boarding_pins"] if u in short]
        evening["candidates"] = sorted(set(evening["candidates"]) | set(pins), key=lambda x: ("myt".index(x[0]),
                                                                                              int(x[1:])))
        fixed = set(evening["boarding_order"])
        rejected_b = set(request["manager_review"]["rejected_boarding"])
        to_order = [sid for sid in evening["candidates"] if request["people"][sid]["level"] == "trainee"
                    and sid not in fixed and sid not in rejected_b]
    anyone = any(s["candidates"] for s in request["shifts"])
    places = any(a["free"] > 0 for s in request["shifts"] for a in s["ambulances"])
    route = "nothing" if not (anyone and places) else ("boarding" if to_order else "schedule")
    return {"request": request, "id_map": {k: str(v) for k, v in id_map.items()},
            "slot_map": {k: str(v) for k, v in slot_map.items()}, "guidance_map": gmap, "route": route}


def _llm(ctx: RunContext):
    if ctx.llm_factory is None:
        raise AgentError("agent_off")
    llm = ctx.llm_factory()
    if llm is None:
        raise AgentError("agent_off")
    return llm


def _boarding_inputs(request: dict):
    evening = next(s for s in request["shifts"] if s["kind"] == "evening")
    fixed = list(evening.get("boarding_order_existing", []))
    rejected_b = set(request["manager_review"]["rejected_boarding"])
    to_order = [sid for sid in evening["candidates"] if request["people"][sid]["level"] == "trainee"
                and sid not in fixed and sid not in rejected_b]
    return fixed, to_order


def boarding_order_node(state: ReviewState, runtime: Runtime[RunContext]) -> dict:
    """LLM: the order of the evening trainees (סדר עלייה), with a checked reason for each."""
    request = state["request"]
    fixed, to_order = _boarding_inputs(request)
    attempts = state.get("boarding_attempts", 0) + 1
    try:
        llm = _llm(runtime.context)
        errors = state.get("boarding_errors") or []
        payload = {k: v for k, v in request.items() if k not in ("circumstances", "manager_feedback")}
        notes = _notes(request)
        answer = llm.json(_prompt(BOARDING_PROMPT), message(
            **payload, boarding_order_fixed=fixed, trainees_to_order=to_order, manager_notes=notes,
            **({"errors_in_your_previous_answer": errors} if errors else {})), BOARDING_SCHEMA)
    except AgentError as e:
        return {"boarding_attempts": attempts, "agent_failed": {"code": e.code, "detail": e.detail}}
    errors = validate_boarding(request, to_order, fixed, answer)
    if errors:
        return {"boarding_attempts": attempts, "boarding_errors": errors, "model": llm.model}
    return {"boarding_attempts": attempts, "boarding_errors": [], "boarding": answer["order"], "model": llm.model,
            "boarding_notes": answer.get("notes_for_manager", [])}


def _notes(request: dict) -> str | None:
    parts = []
    if request.get("circumstances"):
        parts.append(f"Circumstances (cite as 'circumstances'): {request['circumstances']}")
    for i, c in enumerate(request.get("manager_review", {}).get("comments", []), start=1):
        parts.append(f"Manager's comment after round {i}, information for this run only: {c}")
    return "\n".join(parts) or None


def schedule_node(state: ReviewState, runtime: Runtime[RunContext]) -> dict:
    """LLM: who takes which free place in which ambulance (evening trainees in boarding-order order), with reasons."""
    request = json.loads(json.dumps(state["request"]))
    evening = next((s for s in request["shifts"] if s["kind"] == "evening"), None)
    if evening is not None:
        evening["boarding_order"] = list(evening.get("boarding_order_existing", [])) + \
            [b["id"] for b in state.get("boarding") or []]
    try:
        llm = _llm(runtime.context)
        errors = state.get("errors") or []
        payload = {k: v for k, v in request.items() if k not in ("circumstances", "manager_feedback")}
        if request.get("circumstances"):
            payload["circumstances_given"] = True
        answer = llm.json(_prompt(SCHEDULE_PROMPT), message(
            **payload, manager_notes=_notes(request),
            **({"errors_in_your_previous_answer": errors} if errors else {})), SCHEDULE_SCHEMA)
    except AgentError as e:
        return {"request": request, "attempts": state.get("attempts", 0) + 1,
                "agent_failed": {"code": e.code, "detail": e.detail}}
    return {"request": request, "answer": answer, "attempts": state.get("attempts", 0) + 1, "model": llm.model}


def validate_node(state: ReviewState) -> dict:
    """Code: every hard rule and every claim. Errors go back to the schedule node."""
    if state.get("agent_failed"):
        return {}
    errors = validate_schedule(state["request"], state["answer"])
    if errors and state.get("attempts", 0) >= MAX_ATTEMPTS:
        return {"errors": errors, "agent_failed": {"code": "invalid_answer", "detail": "; ".join(
            e["detail"] for e in errors[:5])}}
    return {"errors": errors}


def save_version_node(state: ReviewState, runtime: Runtime[RunContext]) -> dict:
    """Code: turn the checked answer (or the fallback) into a proposal version the manager can review."""
    from app.agent.fill import AGENT_TEXT, assemble, fill_free_places, open_choices
    from app.agent.models import ScheduleProposal
    ctx = runtime.context
    day, actor, st, kinds = _load(ctx, state)
    agent_record = {"request": state.get("request"), "id_map": state.get("id_map") or {},
                    "slot_map": state.get("slot_map") or {}, "guidance_map": state.get("guidance_map") or {},
                    "prompt": f"{BOARDING_PROMPT}+{SCHEDULE_PROMPT}", "model": state.get("model"),
                    "attempts": state.get("attempts", 0), "boarding_attempts": state.get("boarding_attempts", 0)}
    failed = state.get("agent_failed")
    comments = state.get("comments") or []
    if state.get("route") == "nothing" or failed or not state.get("answer"):
        filled = fill_free_places(ctx.db, actor, day, st, kinds, ctx.now, None, state.get("circumstances"),
                                  comments[-1] if comments else None, state.get("locks") or [], state.get("previous"),
                                  state.get("rejected") or [])
        if failed:
            filled.agent = {**agent_record, "status": "failed", "code": failed["code"],
                            "message": AGENT_TEXT.get(failed["code"], AGENT_TEXT["refused"]),
                            "errors": state.get("errors") or state.get("boarding_errors") or []}
        else:
            filled.agent = {**agent_record, "status": "not_needed"}
    else:
        filled = _filled_from_answer(state, st, kinds)
        filled.agent = {**agent_record, "status": "ok",
                        "notes_for_manager": (state.get("boarding_notes") or []) +
                        (state["answer"].get("notes_for_manager") or [])}
    payload = assemble(ctx.db, actor, day, st, kinds, filled, ctx.now, kind="fill")
    payload["locks"] = state.get("locks") or []
    payload["review"] = {"round": state.get("round", 1), "max_rounds": MAX_ROUNDS,
                         "rejected": state.get("rejected") or [], "comments": comments}
    p = ctx.db.get(ScheduleProposal, uuid.UUID(state["proposal_id"]))
    p.payload = payload
    p.fingerprint = state["fingerprint"]
    agent = filled.agent or {}
    if agent.get("request"):
        p.candidates = agent["request"]
        p.id_map = {"people": agent["id_map"], "ambulances": agent["slot_map"], "guidance": agent["guidance_map"]}
    p.model = agent.get("model")
    p.prompt_versions = {"boarding": BOARDING_PROMPT, "schedule": SCHEDULE_PROMPT} if agent.get("model") else {}
    p.validation = {"ok": True, "errors": [], "warnings": payload["warnings"], "open_choices": open_choices(payload)}
    p.attempts = max(1, agent.get("attempts") or 1)
    p.locks = state.get("locks") or []
    p.status = "ready"
    p.finished_at = ctx.now
    ctx.db.commit()
    return {"decision": None, "apply_error": None}


def _filled_from_answer(state: ReviewState, st, kinds):
    """Placements, boarding additions and explanations from a checked answer."""
    from app.agent.fill import Filled
    s1 = state["step1"]
    request, answer = state["request"], state["answer"]
    id_map = {k: uuid.UUID(v) for k, v in state["id_map"].items()}
    slot_map = {k: uuid.UUID(v) for k, v in state["slot_map"].items()}
    explanations = list(s1["explanations"])
    placements = {k: [{"slot_key": s, "user_id": u, "source": "locked"} for u, s in s1["pinned"].get(k, [])]
                  for k in kinds}
    seat_of: dict[str, str] = {}
    for s in answer["shifts"]:
        k = s["kind"]
        for seat in s["seats"]:
            uid, key = str(id_map[seat["id"]]), str(slot_map[seat["ambulance"]])
            placements[k].append({"slot_key": key, "user_id": uid, "source": "agent"})
            if k == "evening":
                seat_of[seat["id"]] = seat["ambulance"]
            explanations.append(agent_explanation(request, {"subject": seat["id"], "shift": k, "decision": "assigned",
                                                            "ambulance": seat["ambulance"], "reason": seat["reason"]},
                                                  {k2: v for k2, v in id_map.items()}, slot_map))
        for item in s["not_assigned"]:
            explanations.append(agent_explanation(request, {"subject": item["id"], "shift": k,
                                                            "decision": "not_assigned", "reason": item["reason"]},
                                                  id_map, slot_map))
    # The boarding order: kept (locked) entries first, then the LLM's order. Each entry keeps its own reason.
    new_order = s1["boarding_pins"] + [str(id_map[b["id"]]) for b in state.get("boarding") or []]
    evening = next((x for x in request["shifts"] if x["kind"] == "evening"), None)
    full = (evening or {}).get("boarding_order", [])
    for b in state.get("boarding") or []:
        explanations.append(agent_explanation(request, {"subject": b["id"], "shift": "evening", "decision": "boarding",
                                                        "ambulance": seat_of.get(b["id"]), "reason": b["reason"]},
                                              id_map, slot_map))
    positions = {sid: i for i, sid in enumerate(full, start=1)}
    for sid in full:
        if sid not in seat_of and sid in id_map:
            explanations.append(rule(id_map[sid], "evening", "boarding", ["boarding_waiting"],
                                     facts=[{"ref": "boarding_position", "label": "מקום בסדר העלייה",
                                             "value": positions[sid]}]))
    unfilled, unfilled_reason = {}, {}
    for k in kinds:
        taken: dict[str, int] = {}
        for p in placements[k]:
            if p["source"] != "locked":
                taken[p["slot_key"]] = taken.get(p["slot_key"], 0) + 1
        unfilled[k] = [{"slot_key": key, "places": n - taken.get(key, 0)}
                       for key, n in s1["free"][k].items() if n - taken.get(key, 0) > 0]
        unfilled_reason[k] = "no_candidates" if unfilled[k] else None
        if unfilled[k]:
            explanations.append(rule(None, k, "vacancy", ["vacancy_no_candidates"],
                                     facts=[{"ref": "free_places", "label": "מקומות פנויים",
                                             "value": sum(x["places"] for x in unfilled[k])}]))
    excluded = s1["excluded"]
    eligible = {k: [uuid.UUID(u) for u in v] for k, v in s1["eligible"].items()}
    return Filled(placements, [{"user_id": u, "shift": "evening"} for u in new_order], explanations, unfilled,
                  unfilled_reason, excluded, eligible, s1["conflicts"], None)


def manager_review_node(state: ReviewState) -> dict:
    """Human in the loop: the graph pauses here until the manager approves or rejects this version."""
    decision = interrupt({"proposal_id": state["proposal_id"], "round": state.get("round", 1),
                          "apply_error": state.get("apply_error")})
    if decision.get("decision") == "approve":
        return {"decision": decision, "apply_error": None}
    # Reject: the marks become data for the next round.
    locks = [l for l in state.get("locks") or [] if not any(_same(l, m) for m in decision.get("marks", [])
                                                           if m.get("mark") == "reject")]
    rejected = list(state.get("rejected") or [])
    for m in decision.get("marks", []):
        ref = {"user_id": m["user_id"], "shift": m["shift"]}
        ref.update({"boarding": True} if m.get("boarding") else {"slot_key": m.get("slot_key")})
        if m.get("mark") == "keep" and not any(_same(l, ref) for l in locks):
            locks.append(ref)
        elif m.get("mark") == "reject" and not any(_same(r, ref) for r in rejected):
            rejected.append(ref)
    comments = list(state.get("comments") or [])
    if decision.get("comment"):
        comments.append(decision["comment"])
    out = {"decision": decision, "locks": locks, "rejected": rejected, "comments": comments}
    if state.get("round", 1) < MAX_ROUNDS and decision.get("next_proposal_id"):
        out.update(round=state.get("round", 1) + 1, proposal_id=decision["next_proposal_id"],
                   previous=decision.get("previous"))
    else:
        out["finished"] = "rounds_exhausted"
    return out


def _same(a: dict, b: dict) -> bool:
    return a["user_id"] == b["user_id"] and a.get("shift") == b.get("shift") and \
        bool(a.get("boarding")) == bool(b.get("boarding")) and (a.get("boarding") or a.get("slot_key") == b.get("slot_key"))


def apply_node(state: ReviewState, runtime: Runtime[RunContext]) -> dict:
    """Code: the approved version goes into the draft (revalidated, all or nothing). Publishing stays separate."""
    from app.access.context import load_actor
    from app.agent.apply import apply_proposal
    from app.core.errors import AppError
    ctx = runtime.context
    approver = uuid.UUID(state["decision"].get("by") or state["actor_id"])
    actor = load_actor(ctx.db, approver, ctx.now)
    try:
        result = apply_proposal(ctx.db, actor, uuid.UUID(state["proposal_id"]), ctx.now)
    except AppError as e:
        ctx.db.rollback()
        return {"apply_error": {"code": e.code, "message": getattr(e, "message", "")}, "decision": None}
    return {"finished": "approved", "apply_error": None, "applied": dict(result or {})}


# ---------------- edges ----------------

def after_context(state: ReviewState) -> str:
    return {"nothing": "save_version", "boarding": "boarding_order", "schedule": "schedule"}[state["route"]]


def after_boarding(state: ReviewState) -> str:
    if state.get("agent_failed"):
        return "save_version"
    if state.get("boarding") is not None:
        return "schedule"
    if state.get("boarding_attempts", 0) >= MAX_ATTEMPTS:
        return "boarding_failed"
    return "boarding_order"


def boarding_failed_node(state: ReviewState) -> dict:
    errors = state.get("boarding_errors") or []
    return {"agent_failed": {"code": "invalid_answer", "detail": "; ".join(e["detail"] for e in errors[:5])}}


def after_schedule(state: ReviewState) -> str:
    return "save_version" if state.get("agent_failed") else "validate"


def after_validate(state: ReviewState) -> str:
    if state.get("agent_failed") or not state.get("errors"):
        return "save_version"
    return "schedule"


def after_review(state: ReviewState) -> str:
    if (state.get("decision") or {}).get("decision") == "approve":
        return "apply_to_draft"
    if state.get("finished") == "rounds_exhausted":
        return END
    return "eligible"


def after_apply(state: ReviewState) -> str:
    return END if state.get("finished") == "approved" else "manager_review"


def build_graph(checkpointer=None):
    g = StateGraph(ReviewState, context_schema=RunContext)
    g.add_node("eligible", eligible_node)
    g.add_node("soft_context", soft_context_node)
    g.add_node("boarding_order", boarding_order_node)
    g.add_node("boarding_failed", boarding_failed_node)
    g.add_node("schedule", schedule_node)
    g.add_node("validate", validate_node)
    g.add_node("save_version", save_version_node)
    g.add_node("manager_review", manager_review_node)
    g.add_node("apply_to_draft", apply_node)
    g.add_edge(START, "eligible")
    g.add_edge("eligible", "soft_context")
    g.add_conditional_edges("soft_context", after_context, ["boarding_order", "schedule", "save_version"])
    g.add_conditional_edges("boarding_order", after_boarding,
                            ["boarding_order", "schedule", "boarding_failed", "save_version"])
    g.add_edge("boarding_failed", "save_version")
    g.add_conditional_edges("schedule", after_schedule, ["validate", "save_version"])
    g.add_conditional_edges("validate", after_validate, ["schedule", "save_version"])
    g.add_edge("save_version", "manager_review")
    g.add_conditional_edges("manager_review", after_review, ["apply_to_draft", "eligible", END])
    g.add_conditional_edges("apply_to_draft", after_apply, [END, "manager_review"])
    return g.compile(checkpointer=checkpointer)


# ---------------- running and resuming (durable) ----------------

@contextmanager
def checkpointer(db: Session):
    """A Postgres checkpointer on the same database as the app (its own connection, autocommit, as the library
    requires). The tables come from migration 0011."""
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    url = db.get_bind().url.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(url, autocommit=True, prepare_threshold=0, row_factory=dict_row) as conn:
        yield PostgresSaver(conn)


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


def start_run(db: Session, proposal, now: datetime, llm_factory=None) -> None:
    """Round 1: run from START until the graph pauses for the manager (or ends)."""
    proposal.thread_id = proposal.thread_id or str(proposal.id)
    proposal.status = "running"
    db.commit()
    with checkpointer(db) as cp:
        build_graph(cp).invoke({"day_id": str(proposal.activity_day_id), "actor_id": str(proposal.created_by_id),
                                "proposal_id": str(proposal.id), "round": 1,
                                "circumstances": proposal.manager_instructions, "locks": [], "rejected": [],
                                "comments": [], "previous": None},
                               _config(proposal.thread_id), context=RunContext(db, now, llm_factory))


def resume_run(db: Session, thread_id: str, decision: dict, now: datetime, llm_factory=None) -> dict:
    """Continue a paused run with the manager's decision. Returns the final graph state values."""
    with checkpointer(db) as cp:
        graph = build_graph(cp)
        graph.invoke(Command(resume=decision), _config(thread_id), context=RunContext(db, now, llm_factory))
        snapshot = graph.get_state(_config(thread_id))
        return {"values": snapshot.values, "waiting": bool(snapshot.next)}


def waiting_for_review(db: Session, thread_id: str) -> dict | None:
    """The pause the run is waiting at, or None if it is not waiting for the manager."""
    with checkpointer(db) as cp:
        snapshot = build_graph(cp).get_state(_config(thread_id))
    if not snapshot.next or "manager_review" not in snapshot.next:
        return None
    return {"round": snapshot.values.get("round", 1), "proposal_id": snapshot.values.get("proposal_id"),
            "apply_error": snapshot.values.get("apply_error")}


def delete_threads(db: Session, thread_ids: list[str]) -> int:
    """Retention (D-97): delete the saved graph state of these runs (snapshots hold the model request)."""
    from sqlalchemy import text
    if not thread_ids:
        return 0
    n = 0
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        n += db.execute(text(f"DELETE FROM {table} WHERE thread_id = ANY(:ids)"), {"ids": thread_ids}).rowcount
    return n

