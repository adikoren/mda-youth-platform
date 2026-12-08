"""review workflow (D-103): LangGraph checkpoint tables for the manager-review pause, and the proposal's graph run and
review record

Revision ID: 0011
Revises: 0010

The checkpoint tables are those of langgraph-checkpoint-postgres 3.2.1 (PostgresSaver.MIGRATIONS, frozen here so a
later library upgrade cannot change this migration). The library's own version table is filled to match, so its
setup() would be a no-op. Indexes are created without CONCURRENTLY (inside the migration transaction; the tables are
new and empty).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

CHECKPOINT_SQL = [
    """CREATE TABLE IF NOT EXISTS checkpoint_migrations (
    v INTEGER PRIMARY KEY
)""",
    """CREATE TABLE IF NOT EXISTS checkpoints (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    parent_checkpoint_id TEXT,
    type TEXT,
    checkpoint JSONB NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}',
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
)""",
    """CREATE TABLE IF NOT EXISTS checkpoint_blobs (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL,
    version TEXT NOT NULL,
    type TEXT NOT NULL,
    blob BYTEA,
    PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
)""",
    """CREATE TABLE IF NOT EXISTS checkpoint_writes (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    channel TEXT NOT NULL,
    type TEXT,
    blob BYTEA NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
)""",
    "ALTER TABLE checkpoint_blobs ALTER COLUMN blob DROP not null",
    "SELECT 1",
    "CREATE INDEX IF NOT EXISTS checkpoints_thread_id_idx ON checkpoints(thread_id)",
    "CREATE INDEX IF NOT EXISTS checkpoint_blobs_thread_id_idx ON checkpoint_blobs(thread_id)",
    "CREATE INDEX IF NOT EXISTS checkpoint_writes_thread_id_idx ON checkpoint_writes(thread_id)",
    "ALTER TABLE checkpoint_writes ADD COLUMN IF NOT EXISTS task_path TEXT NOT NULL DEFAULT ''",
]


def upgrade() -> None:
    for statement in CHECKPOINT_SQL:
        op.execute(statement)
    op.execute("INSERT INTO checkpoint_migrations (v) SELECT generate_series(0, %d) ON CONFLICT DO NOTHING"
               % (len(CHECKPOINT_SQL) - 1))
    op.add_column("schedule_proposals", sa.Column("thread_id", sa.String(64), nullable=True))
    op.add_column("schedule_proposals", sa.Column("review", postgresql.JSONB(), nullable=True))
    op.create_index(op.f("ix_schedule_proposals_thread_id"), "schedule_proposals", ["thread_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_schedule_proposals_thread_id"), table_name="schedule_proposals")
    op.drop_column("schedule_proposals", "review")
    op.drop_column("schedule_proposals", "thread_id")
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints", "checkpoint_migrations"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
