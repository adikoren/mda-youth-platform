"""SSO registration: accounts without a password, and one pending sign-up draft per Google identity

Revision ID: 0003
Revises: 0002

Not deployed yet when this was written, so the revision was edited in place rather than followed by a new one.
Once a release has run this migration, it is never edited again: later changes get a new, forward-only revision.

Rollback: this downgrade is refused while any account has no password (a Google-only account). Restoring NOT NULL
would mean deleting those accounts or inventing passwords for them, and this migration never does either. Roll
forward instead. See docs/DEPLOYMENT.md, "Migration 0003: rollback and recovery".
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # An account created through SSO has no password; it signs in only with its provider.
    op.alter_column("users", "password_hash", existing_type=sa.String(255), nullable=True)
    op.create_table(
        "sso_signups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("full_name", sa.String(120), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sso_signups")),
        # At most one draft per Google identity, at all times. A resume replaces the row (and its token).
        sa.UniqueConstraint("provider", "subject", name=op.f("uq_sso_signups_identity")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_sso_signups_token_hash")),
    )
    op.create_index(op.f("ix_sso_signups_expires_at"), "sso_signups", ["expires_at"])


def downgrade() -> None:
    # Checked before anything changes: the transaction also rolls back, but the message must say why.
    bind = op.get_bind()
    without_password = bind.execute(sa.text("SELECT count(*) FROM users WHERE password_hash IS NULL")).scalar_one()
    if without_password:
        raise RuntimeError(
            f"Downgrade refused: {without_password} account(s) have no password (they sign in with Google only). "
            "Restoring NOT NULL would require deleting them or setting passwords for them, which this migration "
            "never does. Roll forward instead; see docs/DEPLOYMENT.md (migration 0003: rollback and recovery)."
        )
    op.drop_index(op.f("ix_sso_signups_expires_at"), table_name="sso_signups")
    op.drop_table("sso_signups")  # drafts only: they hold no account data, and the ExternalIdentity rows stay
    op.alter_column("users", "password_hash", existing_type=sa.String(255), nullable=False)
