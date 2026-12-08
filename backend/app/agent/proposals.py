"""Creating, revising and running scheduling proposals (D-92, D-93, D-95, D-96). Nothing here touches the draft.

- "Generate proposal" (kind "fill"): free places only, every existing seat and boarding entry kept.
- "Repair" (kind "repair"): may propose removing invalid seats and a broader move, within the requested shifts.
- A revision is a new version of a proposal (parent_id, revision + 1) built from the manager's feedback (this run only,
  never stored on a card) and locks (seats or boarding entries that must not move). The previous version becomes
  "superseded" and can no longer be applied. The manager's own choice for a shift is also a new version.
Both kinds are built by the worker (run_next_queued). The model is called only when people compete for places or card
guidance asks for pairing; `candidates` and `id_map` keep exactly what it received. The earlier full-LLM flow (kind
"full", graph.run_graph) is retired: run_proposal is kept for its pure tests, and a queued "full" proposal fails with
"retired"."""
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access.context import Actor, load_actor
from app.agent.candidates import get_day_candidates, require_agent_access
from app.agent.llm import LLM, AgentError, get_llm
from app.agent.models import ScheduleProposal
from app.agent.graph import run_graph
from app.agent.pipeline import PROMPT_VERSIONS
from app.audit.service import record
from app.core.errors import AppError
from app.scheduling.service import current_draft, get_day


def start_proposal(db: Session, actor: Actor, day_id: uuid.UUID, instructions: str | None,
                   now: datetime, kind: str = "fill", locks: list | None = None, scope: dict | None = None,
                   feedback: str | None = None, parent: ScheduleProposal | None = None) -> ScheduleProposal:
    """Only ever called from the manager's explicit actions: nothing creates proposals automatically (R-17)."""
    day = get_day(db, day_id)
    require_agent_access(actor, day)
    draft = current_draft(db, day.id)
    proposal = ScheduleProposal(
        activity_day_id=day.id, kind=kind, status="queued", created_by_id=actor.user_id, created_at=now,
        base_published_version_id=day.latest_published_version_id,
        draft_id_at_start=draft.id if draft else None,
        draft_edit_count_at_start=draft.edit_count if draft else None,
        manager_instructions=(instructions or "").strip() or None, prompt_versions={}, attempts=0,
        locks=locks or [], scope=scope, feedback=(feedback or "").strip() or None,
        parent_id=parent.id if parent else None, revision=(parent.revision + 1) if parent else 1)
    db.add(proposal)
    db.flush()
    # Minimized metadata only: never the circumstances or feedback text (D-99).
    record(db, actor_id=actor.user_id, action="proposal_start", object_type="activity_day", object_id=day.id,
           now=now, meta={"proposal": str(proposal.id), "kind": kind, "revision": proposal.revision,
                          "parent": str(parent.id) if parent else None, "locks": len(locks or [])})
    db.commit()
    return proposal


def revise(db: Session, actor: Actor, proposal_id: uuid.UUID, feedback: str | None, locks: list[dict],
           now: datetime) -> ScheduleProposal:
    """A new version of a ready proposal, from the manager's feedback (this run only) and locks. The old version is
    kept (superseded) so the two can be compared."""
    from app.agent.apply import get_proposal
    from app.core.errors import bad_request, conflict
    parent = get_proposal(db, actor, proposal_id)
    if parent.status != "ready" or parent.kind not in ("fill", "repair"):
        raise conflict("proposal_not_ready", "אפשר לבקש גרסה חדשה רק להצעה מוכנה שעוד לא הוחלה")
    if parent.kind == "fill":
        valid = {(p["user_id"], s["kind"], p["slot_key"]) for s in parent.payload["shifts"] for p in s["placements"]}
        valid_b = {b["user_id"] for b in parent.payload.get("boarding_additions", [])}
    else:  # a repair locks existing seats (and entries) of the date
        valid = {(u, s["kind"], c["slot_key"]) for s in parent.payload["shifts"] for c in s["crews"] for u in c["before"]}
        valid_b = {e["user_id"] for e in parent.payload.get("boarding", [])}
    for lk in locks:
        ok = lk.get("user_id") in valid_b if lk.get("boarding") else \
            (lk.get("user_id"), lk.get("shift"), lk.get("slot_key")) in valid
        if not ok:
            raise bad_request("bad_lock", "אפשר לנעול רק שיבוץ שמופיע בגרסה הנוכחית")
    child = start_proposal(db, actor, parent.activity_day_id, parent.manager_instructions, now, kind=parent.kind,
                           locks=locks, scope=parent.scope, feedback=feedback, parent=parent)
    parent = db.get(ScheduleProposal, parent.id)
    parent.status = "superseded"
    db.commit()
    return child


def choose_version(db: Session, actor: Actor, proposal_id: uuid.UUID, kind: str, user_ids: list[uuid.UUID],
                   now: datetime) -> ScheduleProposal:
    """The manager's own selection for one shift, as a new ready version (code only, every hard rule checked)."""
    from app.agent.apply import get_proposal
    from app.agent.fill import choose, fingerprint, load_state, open_choices
    from app.core.errors import conflict
    from app.scheduling.service import lock_day
    parent = get_proposal(db, actor, proposal_id)
    day = lock_day(db, parent.activity_day_id)
    db.refresh(parent, with_for_update=True)
    if parent.kind != "fill" or parent.status != "ready":
        raise conflict("proposal_not_ready", "אפשר לבחור רק בהצעה מוכנה שעוד לא הוחלה")
    from app.agent.apply import stale_conflict, staleness
    parts = staleness(db, parent)
    if parts:  # a choice never refreshes a stale proposal: the manager builds a new one
        raise stale_conflict(parts)
    payload = choose(db, parent.payload, day, kind, user_ids, parent.locks or [])
    child = ScheduleProposal(
        activity_day_id=day.id, kind="fill", status="ready", created_by_id=actor.user_id, created_at=now,
        finished_at=now, base_published_version_id=parent.base_published_version_id,
        draft_id_at_start=parent.draft_id_at_start, draft_edit_count_at_start=parent.draft_edit_count_at_start,
        manager_instructions=parent.manager_instructions, prompt_versions={}, attempts=0, payload=payload,
        fingerprint=fingerprint(load_state(db, day)), parent_id=parent.id, revision=parent.revision + 1,
        locks=parent.locks or [], feedback=None,
        validation={"ok": True, "errors": [], "warnings": payload["warnings"], "open_choices": open_choices(payload)})
    db.add(child)
    parent.status = "superseded"
    db.flush()
    record(db, actor_id=actor.user_id, action="proposal_choose", object_type="activity_day", object_id=day.id,
           now=now, meta={"proposal": str(child.id), "parent": str(parent.id), "shift": kind, "chosen": len(user_ids)})
    db.commit()
    return child


def run_build(db: Session, proposal_id: uuid.UUID, now: datetime, llm_factory=None) -> ScheduleProposal:
    """Build a fill or repair proposal as the manager who asked: their scope, their view."""
    from app.agent.fill import build_plan, open_choices
    from app.agent.repair import build_repair
    proposal = db.get(ScheduleProposal, proposal_id)
    actor = load_actor(db, proposal.created_by_id, now)
    proposal.status = "running"
    proposal.model = None
    proposal.prompt_versions = {}
    db.commit()
    previous = None
    if proposal.parent_id:
        parent = db.get(ScheduleProposal, proposal.parent_id)
        if parent and parent.payload:
            previous = {"placements": {s["kind"]: s["placements"] for s in parent.payload["shifts"]},
                        "boarding_additions": parent.payload.get("boarding_additions", [])}
    try:
        day = get_day(db, proposal.activity_day_id)
        if proposal.kind == "repair":
            payload, fp, agent = build_repair(db, actor, day, now, proposal.scope, proposal.locks or [], llm_factory,
                                              proposal.manager_instructions, proposal.feedback)
        else:
            payload, fp, agent = build_plan(db, actor, day, now, llm_factory, proposal.manager_instructions,
                                            proposal.feedback, proposal.locks or [], previous)
    except AppError as e:
        db.rollback()
        proposal = db.get(ScheduleProposal, proposal_id)
        _fail(proposal, e.code, getattr(e, "message", ""), now)
        db.commit()
        return proposal
    proposal.payload = payload
    proposal.fingerprint = fp
    if agent is not None:
        proposal.candidates = agent["request"]   # exactly what reached (or would have reached) the model
        proposal.id_map = {"people": agent["id_map"], "ambulances": agent["slot_map"],
                           "guidance": agent["guidance_map"]}
        proposal.model = agent.get("model")
        proposal.prompt_versions = {"select": agent["prompt"]} if agent.get("model") else {}
    proposal.validation = {"ok": True, "errors": [], "warnings": payload["warnings"],
                           "open_choices": open_choices(payload)}
    proposal.attempts = (agent or {}).get("attempts", 1) or 1
    proposal.status = "ready"
    proposal.finished_at = now
    db.commit()
    return proposal


run_fill = run_build  # kept name


def run_proposal(db: Session, proposal_id: uuid.UUID, llm: LLM, now: datetime) -> ScheduleProposal:
    """Retired LLM flow (kind "full", D-101/D-89). Not reachable from the API or the worker since D-92."""
    """Build and validate the proposal as the manager who asked (their scope, their view), through the LangGraph
    flow (app/agent/graph.py)."""
    proposal = db.get(ScheduleProposal, proposal_id)
    actor = load_actor(db, proposal.created_by_id, now)
    proposal.status = "running"
    proposal.model = llm.model
    proposal.prompt_versions = PROMPT_VERSIONS
    db.commit()
    try:
        candidates = get_day_candidates(db, actor, proposal.activity_day_id, now)
        proposal.candidates = candidates.payload
        proposal.id_map = {"people": {k: str(v) for k, v in candidates.ids.items()},
                           "ambulances": {k: str(v) for k, v in candidates.slots.items()}}
        result = run_graph(llm, candidates.payload, proposal.manager_instructions)
    except (AgentError, AppError) as e:
        db.rollback()
        proposal = db.get(ScheduleProposal, proposal_id)
        _fail(proposal, e.code, getattr(e, "detail", ""), now)
        db.commit()
        return proposal
    proposal.payload = result.proposal
    proposal.validation = result.validation
    proposal.attempts = result.attempts
    proposal.status = result.status
    proposal.finished_at = now
    db.commit()
    return proposal


# Hebrew for the manager; the English detail stays for debugging. Nothing from the notes or the prompt is stored.
FAILURE_TEXT = {
    "agent_off": "הסוכן אינו מופעל בשרת",
    "refused": "המודל סירב לבנות הצעה לתאריך הזה",
    "order_failed": "לא התקבל סדר עלייה תקין גם אחרי שלושה ניסיונות",
    "timed_out": "בניית ההצעה נעצרה באמצע. אפשר לנסות שוב",
    "retired": "סוג ההצעה הזה הוחלף. יש לבנות הצעה חדשה",
}


def _fail(proposal: ScheduleProposal, code: str, detail: str, now: datetime) -> None:
    proposal.status, proposal.finished_at = "failed", now
    proposal.validation = {"ok": False, "warnings": [], "errors": [{
        "code": code, "detail": detail, "message": FAILURE_TEXT.get(code, "לא ניתן היה לבנות הצעה. אפשר לנסות שוב")}]}


STALE_AFTER = timedelta(minutes=15)


def run_next_queued(db: Session, now: datetime, llm_factory=get_llm) -> uuid.UUID | None:
    """One worker pass: fail proposals stuck in "running" (the worker stopped mid-run), then claim the oldest
    queued proposal (SKIP LOCKED, so two workers never take the same one) and build it. Returns its id."""
    for stuck in db.scalars(select(ScheduleProposal).where(ScheduleProposal.status == "running",
                                                            ScheduleProposal.created_at < now - STALE_AFTER)):
        _fail(stuck, "timed_out", "", now)
    db.commit()
    proposal = db.scalar(select(ScheduleProposal).where(ScheduleProposal.status == "queued")
                         .order_by(ScheduleProposal.created_at).limit(1).with_for_update(skip_locked=True))
    if proposal is None:
        db.rollback()
        return None
    if proposal.kind == "fill":
        run_workflow(db, proposal, now, llm_factory)
        return proposal.id
    if proposal.kind == "repair":
        run_build(db, proposal.id, now, llm_factory)
        return proposal.id
    # Retired kinds (the LLM "full" flow, the never-built "replacement"): fail cleanly, call nothing.
    _fail(proposal, "retired", proposal.kind, now)
    db.commit()
    return proposal.id


# ---------------- D-103: "Generate proposal" as a LangGraph workflow with the manager's review ----------------

def _previous(payload: dict | None) -> dict | None:
    if not payload:
        return None
    return {"placements": {s["kind"]: s["placements"] for s in payload["shifts"]},
            "boarding_additions": payload.get("boarding_additions", [])}


def run_workflow(db: Session, proposal: ScheduleProposal, now: datetime, llm_factory=get_llm) -> None:
    """Worker: round 1 starts the run; a later round resumes it with the manager's rejection and marks. The run
    pauses again at the manager's review (or ends). Any error fails this version cleanly; nothing stays "running"."""
    from app.agent import workflow
    pid = proposal.id
    try:
        if proposal.parent_id and proposal.thread_id:
            parent = db.get(ScheduleProposal, proposal.parent_id)
            decision = {**(parent.review or {}), "next_proposal_id": str(pid), "previous": _previous(parent.payload)}
            proposal.status = "running"
            db.commit()
            workflow.resume_run(db, proposal.thread_id, decision, now, llm_factory)
        else:
            workflow.start_run(db, proposal, now, llm_factory)
    except AppError as e:
        db.rollback()
        _fail(db.get(ScheduleProposal, pid), e.code, getattr(e, "message", ""), now)
        db.commit()
        return
    except Exception as e:  # noqa: BLE001  never leave a version "running"
        db.rollback()
        _fail(db.get(ScheduleProposal, pid), "workflow_error", type(e).__name__, now)
        db.commit()
        raise
    db.expire_all()
    p = db.get(ScheduleProposal, pid)
    if p.status == "running":
        _fail(p, "workflow_error", "the run ended without a version", now)
        db.commit()


REVIEW_TEXT = {
    "not_in_review": "ההצעה הזו אינה חלק מסבב אישור של הסוכן",
    "not_waiting": "ההצעה אינה ממתינה לאישור (גרסה חדשה יותר או שהסבב הסתיים)",
    "bad_mark": "סימון לא תקין: אפשר לסמן רק שיבוצים והוספות לסדר העלייה שבהצעה",
}


def _marks_allowed(p: ScheduleProposal) -> set[tuple]:
    out = set()
    for s in (p.payload or {}).get("shifts", []):
        for pl in s["placements"]:
            out.add((pl["user_id"], s["kind"], pl["slot_key"], False))
    for b in (p.payload or {}).get("boarding_additions", []):
        out.add((b["user_id"], "evening", None, True))
    return out


def review_proposal(db: Session, actor: Actor, proposal_id: uuid.UUID, decision: str, marks: list[dict],
                    comment: str | None, now: datetime, llm_factory=get_llm) -> ScheduleProposal:
    """The manager's decision on the version a run is waiting on (the graph's manager_review node).
    approve: the run resumes and applies the version to the draft (revalidated; publishing stays separate).
    reject:  the marks (keep -> lock, reject -> excluded) and the comment are data for the next round, built by the
             worker as a new version. After the third rejection the run ends and this version stays for the manager to
             finish by hand (manual choice or the board)."""
    from app.agent import workflow
    from app.agent.apply import get_proposal, stale_conflict, staleness
    from app.core.errors import bad_request, conflict
    p = get_proposal(db, actor, proposal_id)
    if not p.thread_id:
        raise conflict("not_in_review", REVIEW_TEXT["not_in_review"])
    waiting = workflow.waiting_for_review(db, p.thread_id)
    if p.status != "ready" or not waiting or waiting["proposal_id"] != str(p.id):
        raise conflict("not_waiting", REVIEW_TEXT["not_waiting"])
    round_ = waiting["round"]
    base = {"decision": decision, "round": round_, "by": str(actor.user_id), "at": now.isoformat()}
    if decision == "approve":
        parts = staleness(db, p)
        if parts:
            raise stale_conflict(parts)
        p.review = base
        db.commit()
        out = workflow.resume_run(db, p.thread_id, {"decision": "approve", "by": str(actor.user_id)}, now, llm_factory)
        db.expire_all()
        err = out["values"].get("apply_error")
        if err:
            p = db.get(ScheduleProposal, proposal_id)
            p.review = None
            db.commit()
            raise conflict(err["code"], err.get("message") or "ההחלה נכשלה")
        p = db.get(ScheduleProposal, proposal_id)
        p.review = {**base, "applied": out["values"].get("applied") or {}}
        record(db, actor_id=actor.user_id, action="proposal_review", object_type="activity_day",
               object_id=p.activity_day_id, now=now, meta={"proposal": str(p.id), "decision": "approve", "round": round_})
        db.commit()
        return p

    allowed = _marks_allowed(p)
    clean = []
    for m in marks:
        key = (m["user_id"], m["shift"], None if m.get("boarding") else m.get("slot_key"), bool(m.get("boarding")))
        if m.get("mark") not in ("keep", "reject") or key not in allowed:
            raise bad_request("bad_mark", REVIEW_TEXT["bad_mark"])
        clean.append({k: m[k] for k in ("user_id", "shift", "mark") } | (
            {"boarding": True} if m.get("boarding") else {"slot_key": m.get("slot_key")}))
    review = {**base, "marks": clean, "comment": (comment or "").strip() or None}
    record(db, actor_id=actor.user_id, action="proposal_review", object_type="activity_day",
           object_id=p.activity_day_id, now=now, meta={"proposal": str(p.id), "decision": "reject", "round": round_,
                                                     "marks": len(clean)})
    if round_ < workflow.MAX_ROUNDS:
        child = ScheduleProposal(
            activity_day_id=p.activity_day_id, kind="fill", status="queued", created_by_id=p.created_by_id,
            created_at=now, base_published_version_id=p.base_published_version_id,
            draft_id_at_start=p.draft_id_at_start, draft_edit_count_at_start=p.draft_edit_count_at_start,
            manager_instructions=p.manager_instructions, prompt_versions={}, attempts=0, parent_id=p.id,
            revision=p.revision + 1, feedback=review["comment"], thread_id=p.thread_id)
        p.status = "superseded"
        p.review = review
        db.add(child)
        db.commit()
        return child
    p.review = {**review, "final": True}
    db.commit()
    workflow.resume_run(db, p.thread_id, review, now, llm_factory)
    db.expire_all()
    return db.get(ScheduleProposal, proposal_id)
