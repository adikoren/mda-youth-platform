import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.types import check_in, tstz, uuid_pk

# "fill" (D-92/D-93/D-95) and "repair" (D-96) are the approved flows; "full" and "replacement" are retired.
PROPOSAL_KINDS = ("full", "replacement", "fill", "repair")
# "superseded": a newer version (revision) of the same proposal exists; it can no longer be applied.
PROPOSAL_STATUSES = ("queued", "running", "ready", "failed", "applied", "discarded", "superseded")


class ScheduleProposal(Base):
    """A scheduling proposal for one activity date (agent plan Step 5). It never changes the draft by itself: only
    a manager's apply writes it, all or nothing, through the draft services. payload and validation use the short
    ids the model saw; id_map turns them back into user ids and slot keys and is never sent to the model."""

    __tablename__ = "schedule_proposals"
    __table_args__ = (
        CheckConstraint(check_in("kind", PROPOSAL_KINDS), name="kind"),
        CheckConstraint(check_in("status", PROPOSAL_STATUSES), name="status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    activity_day_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("activity_days.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="full")
    status: Mapped[str] = mapped_column(String(16), default="queued")
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = tstz()
    finished_at: Mapped[datetime | None] = tstz(nullable=True)
    # What the draft looked like when the proposal started: apply asks before replacing later edits.
    base_published_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("schedule_versions.id"))
    draft_id_at_start: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("schedule_versions.id"))
    draft_edit_count_at_start: Mapped[int | None] = mapped_column(Integer)
    manager_instructions: Mapped[str | None] = mapped_column(Text)  # this run only, never a card note
    model: Mapped[str | None] = mapped_column(String(64))
    prompt_versions: Mapped[dict] = mapped_column(JSONB, default=dict)
    candidates: Mapped[dict | None] = mapped_column(JSONB)   # the Step 1 payload the model saw
    # Fill proposals: everything the plan depended on (seats, boarding, pools, ambulances, approvals) for the target
    # shifts and their paired shifts. Apply recomputes it and refuses when anything changed (D-92).
    fingerprint: Mapped[dict | None] = mapped_column(JSONB)
    id_map: Mapped[dict | None] = mapped_column(JSONB)       # {"people": {short: user id}, "ambulances": {short: slot key}}
    payload: Mapped[dict | None] = mapped_column(JSONB)      # the proposal (short ids)
    validation: Mapped[dict | None] = mapped_column(JSONB)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    applied_at: Mapped[datetime | None] = tstz(nullable=True)
    applied_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    # Versions (D-96): a revision points at the version it revises; feedback is for that one run only and never
    # becomes card guidance; locks are seats/entries that must not move; scope limits a repair.
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("schedule_proposals.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    feedback: Mapped[str | None] = mapped_column(Text)
    locks: Mapped[list | None] = mapped_column(JSONB)
    scope: Mapped[dict | None] = mapped_column(JSONB)
    # D-103: the LangGraph run (checkpoint thread) this version belongs to, and the manager's review of it
    # ({"decision": approve|reject, "marks": [...], "comment", "round", "final"}). Purged with the proposal.
    thread_id: Mapped[str | None] = mapped_column(String(64), index=True)
    review: Mapped[dict | None] = mapped_column(JSONB)
