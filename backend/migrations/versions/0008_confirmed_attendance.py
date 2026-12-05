"""confirmed attendance (D-97): per-shift attendance confirmed by the date's manager, and one row per volunteer for
the last confirmed participation that outlives the 60-day schedule retention

Revision ID: 0008
Revises: 0007

The per-date published-seat history of 0003 (volunteer_participation, one row per person per shift) is replaced:
a published seat is not attendance, so none of it is carried into the new summary. Forward-only change on top of
0003 (no earlier migration is rewritten, because the deployed revision of other databases is not verified).
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index(op.f("ix_volunteer_participation_user_id"), table_name="volunteer_participation")
    op.drop_table("volunteer_participation")

    op.add_column("shifts", sa.Column("attendance_confirmed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("shifts", sa.Column("attendance_confirmed_by_id", sa.Uuid(), nullable=True))
    op.add_column("shifts", sa.Column("attendance_revision", sa.Integer(), nullable=False, server_default="0"))
    op.create_foreign_key(op.f("fk_shifts_attendance_confirmed_by_id_users"), "shifts", "users",
                          ["attendance_confirmed_by_id"], ["id"])

    op.add_column("activity_days", sa.Column("retention_purged_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "shift_attendance",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("shift_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("scheduled", sa.Boolean(), nullable=False),
        sa.Column("replaces_user_id", sa.Uuid(), nullable=True),
        sa.Column("recorded_by_id", sa.Uuid(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shift_attendance")),
        sa.UniqueConstraint("shift_id", "user_id", name=op.f("uq_shift_attendance_shift_id_user_id")),
        sa.CheckConstraint("status IN ('attended', 'absent')", name=op.f("ck_shift_attendance_status")),
        sa.CheckConstraint("scheduled OR status = 'attended'", name=op.f("ck_shift_attendance_replacement_attended")),
        sa.CheckConstraint("replaces_user_id IS NULL OR NOT scheduled",
                           name=op.f("ck_shift_attendance_replaces_only_replacement")),
        sa.ForeignKeyConstraint(["shift_id"], ["shifts.id"], name=op.f("fk_shift_attendance_shift_id_shifts")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_shift_attendance_user_id_users")),
        sa.ForeignKeyConstraint(["replaces_user_id"], ["users.id"],
                                name=op.f("fk_shift_attendance_replaces_user_id_users")),
        sa.ForeignKeyConstraint(["recorded_by_id"], ["users.id"], name=op.f("fk_shift_attendance_recorded_by_id_users")),
    )
    op.create_index(op.f("ix_shift_attendance_user_id"), "shift_attendance", ["user_id"])

    op.create_table(
        "volunteer_participation",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("carried_date", sa.Date(), nullable=True),
        sa.Column("corrected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("corrected_by_id", sa.Uuid(), nullable=True),
        sa.Column("correction_reason", sa.String(300), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_volunteer_participation")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_volunteer_participation_user_id_users")),
        sa.ForeignKeyConstraint(["corrected_by_id"], ["users.id"],
                                name=op.f("fk_volunteer_participation_corrected_by_id_users")),
        sa.CheckConstraint("(corrected_at IS NULL) = (correction_reason IS NULL)",
                           name=op.f("ck_volunteer_participation_correction_has_reason")),
    )


def downgrade() -> None:
    op.drop_table("volunteer_participation")
    op.drop_index(op.f("ix_shift_attendance_user_id"), table_name="shift_attendance")
    op.drop_table("shift_attendance")
    op.drop_column("activity_days", "retention_purged_at")
    op.drop_constraint(op.f("fk_shifts_attendance_confirmed_by_id_users"), "shifts", type_="foreignkey")
    op.drop_column("shifts", "attendance_revision")
    op.drop_column("shifts", "attendance_confirmed_by_id")
    op.drop_column("shifts", "attendance_confirmed_at")
    # The 0003 table comes back empty: its per-date published-seat rows are not recoverable from the new data.
    op.create_table(
        "volunteer_participation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("activity_day_id", sa.Uuid(), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("shift_id", sa.Uuid(), nullable=False),
        sa.Column("shift_kind", sa.String(16), nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_volunteer_participation")),
        sa.UniqueConstraint("activity_day_id", "shift_id", "user_id",
                            name=op.f("uq_volunteer_participation_activity_day_id_shift_id_user_id")),
        sa.CheckConstraint("type IN ('seated', 'boarding_only', 'late_cancelled')",
                           name=op.f("ck_volunteer_participation_type")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_volunteer_participation_user_id_users")),
        sa.ForeignKeyConstraint(["activity_day_id"], ["activity_days.id"],
                                name=op.f("fk_volunteer_participation_activity_day_id_activity_days")),
        sa.ForeignKeyConstraint(["shift_id"], ["shifts.id"], name=op.f("fk_volunteer_participation_shift_id_shifts")),
        sa.ForeignKeyConstraint(["version_id"], ["schedule_versions.id"],
                                name=op.f("fk_volunteer_participation_version_id_schedule_versions")),
    )
    op.create_index(op.f("ix_volunteer_participation_user_id"), "volunteer_participation", ["user_id"])
