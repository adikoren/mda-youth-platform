"""Remember Me: session lifetime stored on the server, and the choice carried through Google sign-in

Revision ID: 0005
Revises: 0004

Existing sessions are NOT changed. They keep their original policy (30 days of inactivity, no absolute end): expires_at
stays NULL for every row that exists before this migration, and remember is false for them. The new lifetimes apply
only to sessions created by a login after the upgrade.

Downgrade drops the three columns (and the revision above it is the only step it undoes). Every session then falls back to the original policy: nothing is deleted or
revoked, but sessions created under Remember Me after the upgrade are kept for 30 days of inactivity instead of 12
hours. That is a weaker policy, not data loss, so the downgrade is a rollback path, not a routine step.
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # No backfill: existing rows get remember = false and expires_at = NULL, i.e. the original policy.
    op.add_column("sessions", sa.Column("remember", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("sessions", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("oauth_states", sa.Column("remember", sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    op.drop_column("oauth_states", "remember")
    op.drop_column("sessions", "expires_at")
    op.drop_column("sessions", "remember")
