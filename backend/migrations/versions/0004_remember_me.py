"""Remember Me: session lifetime stored on the server, and the choice carried through Google sign-in

Revision ID: 0004
Revises: 0003

Roll-forward first. Downgrade only drops these three columns: no account, identity or session row is deleted, but
sessions created with Remember Me lose their absolute end, so they fall back to the idle timeout alone until they
expire. Existing sessions are backfilled as Remember Me sessions ending 30 days after they were created, which keeps
them signed in as before, apart from the 30-day absolute limit.
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("remember", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    op.add_column("sessions", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    # Exactly 720 hours: a day-based interval drifts by an hour across a daylight-saving change.
    op.execute("UPDATE sessions SET expires_at = created_at + INTERVAL '720 hours' WHERE expires_at IS NULL")
    op.add_column("oauth_states", sa.Column("remember", sa.Boolean(), nullable=False, server_default=sa.text("false")))


def downgrade() -> None:
    op.drop_column("oauth_states", "remember")
    op.drop_column("sessions", "expires_at")
    op.drop_column("sessions", "remember")
