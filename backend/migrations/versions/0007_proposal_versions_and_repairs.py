"""proposal versions, locks, one-run feedback and repairs (D-95, D-96)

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
    op.add_column("schedule_proposals", sa.Column("parent_id", sa.Uuid(), nullable=True))
    op.add_column("schedule_proposals", sa.Column("revision", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("schedule_proposals", sa.Column("feedback", sa.Text(), nullable=True))
    op.add_column("schedule_proposals", sa.Column("locks", postgresql.JSONB(), nullable=True))
    op.add_column("schedule_proposals", sa.Column("scope", postgresql.JSONB(), nullable=True))
    op.create_foreign_key(op.f("fk_schedule_proposals_parent_id_schedule_proposals"), "schedule_proposals",
                          "schedule_proposals", ["parent_id"], ["id"])
    op.create_index(op.f("ix_schedule_proposals_parent_id"), "schedule_proposals", ["parent_id"])
    op.drop_constraint(op.f("ck_schedule_proposals_kind"), "schedule_proposals", type_="check")
    op.create_check_constraint(op.f("ck_schedule_proposals_kind"), "schedule_proposals",
                               "kind IN ('full', 'replacement', 'fill', 'repair')")
    op.drop_constraint(op.f("ck_schedule_proposals_status"), "schedule_proposals", type_="check")
    op.create_check_constraint(op.f("ck_schedule_proposals_status"), "schedule_proposals",
                               "status IN ('queued', 'running', 'ready', 'failed', 'applied', 'discarded', 'superseded')")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_schedule_proposals_status"), "schedule_proposals", type_="check")
    op.create_check_constraint(op.f("ck_schedule_proposals_status"), "schedule_proposals",
                               "status IN ('queued', 'running', 'ready', 'failed', 'applied', 'discarded')")
    op.drop_constraint(op.f("ck_schedule_proposals_kind"), "schedule_proposals", type_="check")
    op.create_check_constraint(op.f("ck_schedule_proposals_kind"), "schedule_proposals",
                               "kind IN ('full', 'replacement', 'fill')")
    op.drop_index(op.f("ix_schedule_proposals_parent_id"), table_name="schedule_proposals")
    op.drop_constraint(op.f("fk_schedule_proposals_parent_id_schedule_proposals"), "schedule_proposals",
                       type_="foreignkey")
    for col in ("scope", "locks", "feedback", "revision", "parent_id"):
        op.drop_column("schedule_proposals", col)
