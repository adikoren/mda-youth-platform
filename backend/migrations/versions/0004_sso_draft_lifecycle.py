"""Corrective migration for Google sign-in drafts: one draft per Google identity, no consumed-draft rows

Revision ID: 0004
Revises: 0003

Why this exists: 0003 was merged into develop in its first form. Databases that applied that form (for example the
disposable e2e database) must not be recreated, so the lifecycle change is a new, forward-only revision instead of an
edit to 0003. 0003 now matches its merged content exactly.

Upgrade: consumed drafts are deleted (a completed registration keeps no draft: its name and address already live on the
account). If several live drafts exist for one Google identity, only the newest is kept, then a unique constraint on
(provider, subject) enforces one draft per identity. The used_at column is no longer used and is dropped.

Downgrade: refused while any account has no password, for the same reason as 0003. Consumed drafts are not restored.
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM sso_signups WHERE used_at IS NOT NULL")
    op.execute(
        "DELETE FROM sso_signups a USING sso_signups b "
        "WHERE a.provider = b.provider AND a.subject = b.subject AND a.created_at < b.created_at"
    )
    op.drop_column("sso_signups", "used_at")
    op.create_unique_constraint("uq_sso_signups_identity", "sso_signups", ["provider", "subject"])
    op.create_index("ix_sso_signups_expires_at", "sso_signups", ["expires_at"])


def downgrade() -> None:
    bind = op.get_bind()
    without_password = bind.execute(sa.text("SELECT count(*) FROM users WHERE password_hash IS NULL")).scalar_one()
    if without_password:
        raise RuntimeError(
            f"Downgrade refused: {without_password} account(s) have no password (they sign in with Google only). "
            "Restoring NOT NULL would require deleting them or setting passwords for them, which this migration "
            "never does. Roll forward instead; see docs/DEPLOYMENT.md (migration history and rollback)."
        )
    op.drop_index("ix_sso_signups_expires_at", table_name="sso_signups")
    op.drop_constraint("uq_sso_signups_identity", "sso_signups", type_="unique")
    op.add_column("sso_signups", sa.Column("used_at", sa.DateTime(timezone=True), nullable=True))
