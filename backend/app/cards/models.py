"""Volunteer-card notes (D-94).

card_notes        one note on a volunteer's card, of one of two kinds:
                    guidance   practical scheduling/mentoring guidance ("prefer an experienced mentor"), optional
                               validity dates; active guidance may reach the scheduling model
                    sensitive  personal background; never reaches the scheduling model
card_note_shares  a sensitive note (or a chosen excerpt of it) shared with one Saturday manager, for one Saturday or a
                  defined period; revocable; expires by itself. Sharing with a person never authorizes the model.

Mentor feedback is not stored here: it is the journal's existing mentoring summary (mentoring_summaries), shown on the
card under "הערה של חונך" with the journal's own permissions."""
import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.types import check_in, tstz, uuid_pk

NOTE_KINDS = ("guidance", "sensitive")


class CardNote(Base):
    __tablename__ = "card_notes"
    __table_args__ = (
        CheckConstraint(check_in("kind", NOTE_KINDS), name="kind"),
        CheckConstraint("valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from", name="valid_range"),
        CheckConstraint("kind = 'guidance' OR (valid_from IS NULL AND valid_until IS NULL)", name="dates_guidance_only"),
        CheckConstraint("(archived_at IS NULL) = (archived_by_id IS NULL)", name="archive_complete"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = tstz()
    updated_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = tstz()
    archived_at: Mapped[datetime | None] = tstz(nullable=True)
    archived_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class CardNoteShare(Base):
    __tablename__ = "card_note_shares"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="window"),
        CheckConstraint("(revoked_at IS NULL) = (revoked_by_id IS NULL)", name="revoke_complete"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    note_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("card_notes.id"), index=True)
    shared_with_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    excerpt: Mapped[str | None] = mapped_column(Text)  # null = the whole note
    activity_day_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("activity_days.id"))  # one Saturday
    starts_at: Mapped[datetime] = tstz()
    ends_at: Mapped[datetime] = tstz()
    shared_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = tstz()
    revoked_at: Mapped[datetime | None] = tstz(nullable=True)
    revoked_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
