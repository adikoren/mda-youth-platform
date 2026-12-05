"""volunteer-card notes and their Saturday shares (D-94)

Revision ID: 0006
Revises: 0005
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "card_notes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=True),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by_id", sa.Uuid(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archived_by_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_card_notes")),
        sa.CheckConstraint("kind IN ('guidance', 'sensitive')", name=op.f("ck_card_notes_kind")),
        sa.CheckConstraint("valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from",
                           name=op.f("ck_card_notes_valid_range")),
        sa.CheckConstraint("kind = 'guidance' OR (valid_from IS NULL AND valid_until IS NULL)",
                           name=op.f("ck_card_notes_dates_guidance_only")),
        sa.CheckConstraint("(archived_at IS NULL) = (archived_by_id IS NULL)", name=op.f("ck_card_notes_archive_complete")),
        sa.ForeignKeyConstraint(["subject_id"], ["users.id"], name=op.f("fk_card_notes_subject_id_users")),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_card_notes_created_by_id_users")),
        sa.ForeignKeyConstraint(["updated_by_id"], ["users.id"], name=op.f("fk_card_notes_updated_by_id_users")),
        sa.ForeignKeyConstraint(["archived_by_id"], ["users.id"], name=op.f("fk_card_notes_archived_by_id_users")),
    )
    op.create_index(op.f("ix_card_notes_subject_id"), "card_notes", ["subject_id"])
    op.create_table(
        "card_note_shares",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("note_id", sa.Uuid(), nullable=False),
        sa.Column("shared_with_id", sa.Uuid(), nullable=False),
        sa.Column("excerpt", sa.Text(), nullable=True),
        sa.Column("activity_day_id", sa.Uuid(), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("shared_by_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_card_note_shares")),
        sa.CheckConstraint("ends_at > starts_at", name=op.f("ck_card_note_shares_window")),
        sa.CheckConstraint("(revoked_at IS NULL) = (revoked_by_id IS NULL)",
                           name=op.f("ck_card_note_shares_revoke_complete")),
        sa.ForeignKeyConstraint(["note_id"], ["card_notes.id"], name=op.f("fk_card_note_shares_note_id_card_notes")),
        sa.ForeignKeyConstraint(["shared_with_id"], ["users.id"],
                                name=op.f("fk_card_note_shares_shared_with_id_users")),
        sa.ForeignKeyConstraint(["activity_day_id"], ["activity_days.id"],
                                name=op.f("fk_card_note_shares_activity_day_id_activity_days")),
        sa.ForeignKeyConstraint(["shared_by_id"], ["users.id"], name=op.f("fk_card_note_shares_shared_by_id_users")),
        sa.ForeignKeyConstraint(["revoked_by_id"], ["users.id"], name=op.f("fk_card_note_shares_revoked_by_id_users")),
    )
    op.create_index(op.f("ix_card_note_shares_note_id"), "card_note_shares", ["note_id"])
    op.create_index(op.f("ix_card_note_shares_shared_with_id"), "card_note_shares", ["shared_with_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_card_note_shares_shared_with_id"), table_name="card_note_shares")
    op.drop_index(op.f("ix_card_note_shares_note_id"), table_name="card_note_shares")
    op.drop_table("card_note_shares")
    op.drop_index(op.f("ix_card_notes_subject_id"), table_name="card_notes")
    op.drop_table("card_notes")
