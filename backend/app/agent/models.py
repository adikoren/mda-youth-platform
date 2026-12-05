import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.types import check_in, tstz, uuid_pk

PROPOSAL_KINDS = ("full", "replacement", "fill")  # "fill" is the approved flow (D-92); the others are retired
PROPOSAL_STATUSES = ("queued", "running", "ready", "failed", "applied", "discarded")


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
