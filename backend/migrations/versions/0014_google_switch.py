"""Switch an account from password to Google sign-in: switch offers and the password-disabled marker

Revision ID: 0014
Revises: 0013

Upgrade: adds users.password_disabled_at (set when an account has switched to Google-only sign-in) and the table of
switch offers. Existing accounts are unchanged: the column starts empty.

Downgrade: refused while any account has no password, checked before anything is changed. Accounts that switched have
no password; downgrading would drop the switch markers and cannot restore a password, so the same rule as 0003/0004
applies. The check comes first on purpose: an earlier downgrade step that changed tables and was then refused would
leave the schema half-changed. Roll forward instead; see docs/DEPLOYMENT.md (migration history and rollback).
"""
import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("password_disabled_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "google_switch_offers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_google_switch_offers")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_google_switch_offers_token_hash")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_google_switch_offers_user_id_users")),
    )
    op.create_index(op.f("ix_google_switch_offers_user_id"), "google_switch_offers", ["user_id"])
    op.create_index("ix_google_switch_offers_expires_at", "google_switch_offers", ["expires_at"])


def downgrade() -> None:
    bind = op.get_bind()
    without_password = bind.execute(sa.text("SELECT count(*) FROM users WHERE password_hash IS NULL")).scalar_one()
    if without_password:
        raise RuntimeError(
            f"Downgrade refused: {without_password} account(s) have no password (they sign in with Google only). "
            "Restoring NOT NULL would require deleting them or setting passwords for them, which this migration "
            "never does. Roll forward instead; see docs/DEPLOYMENT.md (migration history and rollback)."
        )
    op.drop_index("ix_google_switch_offers_expires_at", table_name="google_switch_offers")
    op.drop_index(op.f("ix_google_switch_offers_user_id"), table_name="google_switch_offers")
    op.drop_table("google_switch_offers")
    op.drop_column("users", "password_disabled_at")
