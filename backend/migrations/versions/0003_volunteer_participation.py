"""permanent volunteer participation history, backfilled from retained published schedules

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

# Same rules as app.scheduling.participation.record_publication, over every date's latest published version
# whose rows retention has not deleted yet. Seats first, then boarding-only places, then cancellations (any
# version of the date), which never replace a seat in the latest version.
_LIVE = """NOT EXISTS (SELECT 1 FROM assignment_cancellations c
                       WHERE c.version_id = {t}.version_id AND c.shift_id = {t}.shift_id AND c.user_id = {t}.user_id)"""
_SEAT = f"""SELECT 1 FROM assignments a2 JOIN ambulance_slots sl2 ON sl2.id = a2.slot_id AND sl2.status = 'active'
            WHERE a2.version_id = b.version_id AND a2.user_id = b.user_id AND {_LIVE.format(t="a2")}"""
_INSERT = """INSERT INTO volunteer_participation
             (id, user_id, activity_day_id, local_date, shift_id, shift_kind, type, version_id, updated_at)"""

BACKFILL = [
    f"""{_INSERT}
        SELECT gen_random_uuid(), a.user_id, d.id, d.local_date, a.shift_id, s.kind, 'seated', a.version_id, now()
        FROM assignments a
        JOIN activity_days d ON d.latest_published_version_id = a.version_id
        JOIN shifts s ON s.id = a.shift_id
        JOIN ambulance_slots sl ON sl.id = a.slot_id AND sl.status = 'active'
        WHERE {_LIVE.format(t="a")}""",
    f"""{_INSERT}
        SELECT gen_random_uuid(), b.user_id, d.id, d.local_date, b.shift_id, s.kind, 'boarding_only', b.version_id, now()
        FROM boarding_entries b
        JOIN activity_days d ON d.latest_published_version_id = b.version_id
        JOIN shifts s ON s.id = b.shift_id
        WHERE {_LIVE.format(t="b")} AND NOT EXISTS ({_SEAT})
        ON CONFLICT DO NOTHING""",
    f"""{_INSERT}
        SELECT gen_random_uuid(), c.user_id, d.id, d.local_date, c.shift_id, s.kind, 'late_cancelled', c.version_id, now()
        FROM assignment_cancellations c
        JOIN schedule_versions v ON v.id = c.version_id
        JOIN activity_days d ON d.id = v.activity_day_id
        JOIN shifts s ON s.id = c.shift_id
        ON CONFLICT DO NOTHING""",
]


def upgrade() -> None:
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
    for statement in BACKFILL:
        op.execute(statement)


def downgrade() -> None:
    op.drop_index(op.f("ix_volunteer_participation_user_id"), table_name="volunteer_participation")
    op.drop_table("volunteer_participation")
