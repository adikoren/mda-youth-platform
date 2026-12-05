"""shift-pair exception approvals; fill proposals (D-91, D-92)

Revision ID: 0007
Revises: 0006
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shift_pair_exceptions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("activity_day_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("pair", sa.String(32), nullable=False),
        sa.Column("approved_by_id", sa.Uuid(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shift_pair_exceptions")),
        sa.CheckConstraint("pair IN ('reinforcement_evening', 'morning_evening')",
                           name=op.f("ck_shift_pair_exceptions_pair")),
        sa.ForeignKeyConstraint(["activity_day_id"], ["activity_days.id"],
                                name=op.f("fk_shift_pair_exceptions_activity_day_id_activity_days")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_shift_pair_exceptions_user_id_users")),
        sa.ForeignKeyConstraint(["approved_by_id"], ["users.id"],
                                name=op.f("fk_shift_pair_exceptions_approved_by_id_users")),
        sa.ForeignKeyConstraint(["revoked_by_id"], ["users.id"],
                                name=op.f("fk_shift_pair_exceptions_revoked_by_id_users")),
    )
    op.create_index(op.f("ix_shift_pair_exceptions_activity_day_id"), "shift_pair_exceptions", ["activity_day_id"])
    op.create_index("uq_shift_pair_exception_active", "shift_pair_exceptions", ["activity_day_id", "user_id", "pair"],
                    unique=True, postgresql_where=sa.text("revoked_at IS NULL"))

    # Fill proposals (D-92): a new kind, and the fingerprint of everything the proposal depended on.
    op.drop_constraint(op.f("ck_schedule_proposals_kind"), "schedule_proposals", type_="check")
    op.create_check_constraint(op.f("ck_schedule_proposals_kind"), "schedule_proposals",
                               "kind IN ('full', 'replacement', 'fill')")
    op.add_column("schedule_proposals", sa.Column("fingerprint", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("schedule_proposals", "fingerprint")
    op.drop_constraint(op.f("ck_schedule_proposals_kind"), "schedule_proposals", type_="check")
    op.create_check_constraint(op.f("ck_schedule_proposals_kind"), "schedule_proposals",
                               "kind IN ('full', 'replacement')")
    op.drop_index("uq_shift_pair_exception_active", table_name="shift_pair_exceptions")
    op.drop_index(op.f("ix_shift_pair_exceptions_activity_day_id"), table_name="shift_pair_exceptions")
    op.drop_table("shift_pair_exceptions")
