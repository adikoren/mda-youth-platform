"""Creating and running a scheduling proposal. The manager's explicit "Generate proposal" (POST
/api/manage/days/{id}/proposals) stores a queued row and the state of the draft at that moment; the worker
(run_next_queued) builds it. Nothing here touches the draft.

Approved flow (D-92, D-93): kind "fill", built by app/agent/fill.py: vacancies only; when candidates compete, the
agent (app/agent/selection.py: Claude through LangGraph) orders them and code fills the places. The earlier LLM flow (kind "full": graph.run_graph, order → crews →
validate) is retired: run_proposal is kept for reference and its pure tests, and a queued "full" proposal now fails
with "retired"."""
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
                   now: datetime, kind: str = "fill") -> ScheduleProposal:
    """Only ever called from the manager's explicit action: nothing creates proposals automatically (R-17)."""
    day = get_day(db, day_id)
    require_agent_access(actor, day)
    draft = current_draft(db, day.id)
    proposal = ScheduleProposal(
        activity_day_id=day.id, kind=kind, status="queued", created_by_id=actor.user_id, created_at=now,
        base_published_version_id=day.latest_published_version_id,
        draft_id_at_start=draft.id if draft else None,
        draft_edit_count_at_start=draft.edit_count if draft else None,
        manager_instructions=(instructions or "").strip() or None, prompt_versions={}, attempts=0)
    db.add(proposal)
    db.flush()
    # Minimized metadata only: never the instructions text (D-85).
    record(db, actor_id=actor.user_id, action="proposal_start", object_type="activity_day", object_id=day.id,
           now=now, meta={"proposal": str(proposal.id)})
    db.commit()
    return proposal


def run_fill(db: Session, proposal_id: uuid.UUID, now: datetime, llm_factory=None) -> ScheduleProposal:
    """Build a fill proposal (D-92, D-93) as the manager who asked: their scope, their view. The model is called only
    when candidates compete for places; `candidates` and `id_map` keep exactly what it received."""
    from app.agent.fill import build_plan, open_choices
    proposal = db.get(ScheduleProposal, proposal_id)
    actor = load_actor(db, proposal.created_by_id, now)
    proposal.status = "running"
    proposal.model = None
    proposal.prompt_versions = {}
    db.commit()
    try:
        day = get_day(db, proposal.activity_day_id)
        payload, fp, agent = build_plan(db, actor, day, now, llm_factory, proposal.manager_instructions)
    except AppError as e:
        db.rollback()
        proposal = db.get(ScheduleProposal, proposal_id)
        _fail(proposal, e.code, getattr(e, "message", ""), now)
        db.commit()
        return proposal
    proposal.payload = payload
    proposal.fingerprint = fp
    if agent is not None:
        proposal.candidates = agent["request"]   # exactly what reached the model (short ids)
        proposal.id_map = {"people": agent["id_map"]}
        proposal.model = agent.get("model")
        proposal.prompt_versions = {"select": agent["prompt"]} if agent.get("model") else {}
    proposal.validation = {"ok": True, "errors": [], "warnings": payload["warnings"],
                           "open_choices": open_choices(payload)}
    proposal.attempts = (agent or {}).get("attempts", 1) or 1
    proposal.status = "ready"
    proposal.finished_at = now
    db.commit()
    return proposal


def run_proposal(db: Session, proposal_id: uuid.UUID, llm: LLM, now: datetime) -> ScheduleProposal:
    """Retired LLM flow (kind "full", D-87/D-89). Not reachable from the API or the worker since D-92."""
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
        run_fill(db, proposal.id, now, llm_factory)
        return proposal.id
    # Retired kinds (the LLM "full" flow, the never-built "replacement"): fail cleanly, call nothing.
    _fail(proposal, "retired", proposal.kind, now)
    db.commit()
    return proposal.id
