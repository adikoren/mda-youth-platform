"""scheduling proposals (agent plan Step 5)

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
        "schedule_proposals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("activity_day_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_by_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("base_published_version_id", sa.Uuid(), nullable=True),
        sa.Column("draft_id_at_start", sa.Uuid(), nullable=True),
        sa.Column("draft_edit_count_at_start", sa.Integer(), nullable=True),
        sa.Column("manager_instructions", sa.Text(), nullable=True),
        sa.Column("model", sa.String(64), nullable=True),
        sa.Column("prompt_versions", postgresql.JSONB(), nullable=False),
        sa.Column("candidates", postgresql.JSONB(), nullable=True),
        sa.Column("id_map", postgresql.JSONB(), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=True),
        sa.Column("validation", postgresql.JSONB(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_by_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schedule_proposals")),
        sa.CheckConstraint("kind IN ('full', 'replacement')", name=op.f("ck_schedule_proposals_kind")),
        sa.CheckConstraint("status IN ('queued', 'running', 'ready', 'failed', 'applied', 'discarded')",
                           name=op.f("ck_schedule_proposals_status")),
        sa.ForeignKeyConstraint(["activity_day_id"], ["activity_days.id"],
                                name=op.f("fk_schedule_proposals_activity_day_id_activity_days")),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_schedule_proposals_created_by_id_users")),
        sa.ForeignKeyConstraint(["base_published_version_id"], ["schedule_versions.id"],
                                name=op.f("fk_schedule_proposals_base_published_version_id_schedule_versions")),
        sa.ForeignKeyConstraint(["draft_id_at_start"], ["schedule_versions.id"],
                                name=op.f("fk_schedule_proposals_draft_id_at_start_schedule_versions")),
        sa.ForeignKeyConstraint(["applied_by_id"], ["users.id"], name=op.f("fk_schedule_proposals_applied_by_id_users")),
    )
    op.create_index(op.f("ix_schedule_proposals_activity_day_id"), "schedule_proposals", ["activity_day_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_schedule_proposals_activity_day_id"), table_name="schedule_proposals")
    op.drop_table("schedule_proposals")
