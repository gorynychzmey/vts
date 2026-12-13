"""a task is one run of a recording (vts-6ybt)

Adds `tasks.recording_id` (FK to `recordings`, ON DELETE CASCADE) with an
index on `(recording_id, created_at)`: a recording lists its runs newest first.
A recording used to have exactly one task, reached through
`recordings.source_task_id`; now it may be processed many times, and each run
carries the recording it belongs to. Deleting the recording deletes its runs.
`recordings.source_task_id` is unchanged and keeps meaning "the run whose
results are current"; its partial unique index stays.

Backfill: every task that has a recording gets it. A legacy task that never
had one stays NULL; a recording whose task was already deleted has no run.

Downgrade drops the index and the column; the rows stay.

Revision ID: 0039_tasks_recording
Revises: 0038_match_decisions_recording
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0039_tasks_recording"
down_revision = "0038_match_decisions_recording"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column(
            "recording_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "recordings.id", ondelete="CASCADE",
                name="tasks_recording_id_fkey",
            ),
            nullable=True,
        ),
    )
    op.create_index("ix_tasks_recording", "tasks", ["recording_id", "created_at"])
    op.execute(
        "UPDATE tasks t SET recording_id = r.id "
        "FROM recordings r WHERE r.source_task_id = t.id"
    )


def downgrade() -> None:
    op.drop_index("ix_tasks_recording", table_name="tasks")
    op.drop_column("tasks", "recording_id")
