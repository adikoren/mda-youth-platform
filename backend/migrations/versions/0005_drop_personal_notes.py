"""Drop personal notes: private summaries are removed from the product and their stored data is deleted (D-104).

Revision ID: 0005
Revises: 0004

Destructive. Before this runs on any shared or production database, take and verify a full backup (D-82). The audit
records about notes are not touched: they hold action, object id and time, never the note text.

Downgrade recreates the empty table with its original columns and index. Deleted notes are not restored.
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("personal_notes")


def downgrade() -> None:
    op.create_table(
        "personal_notes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("author_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("shift_id", sa.Uuid(), sa.ForeignKey("shifts.id"), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("shared", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_personal_notes_author_id", "personal_notes", ["author_id"])
