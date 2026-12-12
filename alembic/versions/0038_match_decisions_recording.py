"""speaker bindings belong to the recording (vts-0ze3)

Adds `match_decisions.recording_id` (FK to `recordings`, ON DELETE CASCADE)
with an index on `(recording_id, user_id)` (recording first: the FK cascade
and every reader look up by recording). A decision used to reach its
recording only through `source_task_id`, which is SET NULL when the task is
deleted, so a recording that outlived its task lost every speaker name.
Deleting the recording deletes its decisions, the same rule as its transcript
chunks. `source_task_id` is unchanged.

Backfill: every decision whose task still has a recording gets that recording.
Rows already orphaned (`source_task_id IS NULL`, their task deleted before this
revision) cannot be attributed to any recording and stay NULL; so do decisions
of a task that has no recording.

Downgrade drops the index and the column; the rows stay.

Revision ID: 0038_match_decisions_recording
Revises: 0037_tags
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0038_match_decisions_recording"
down_revision = "0037_tags"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "match_decisions",
        sa.Column(
            "recording_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "recordings.id", ondelete="CASCADE",
                name="match_decisions_recording_id_fkey",
            ),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_match_decisions_recording_user",
        "match_decisions", ["recording_id", "user_id"],
    )
    op.execute(
        "UPDATE match_decisions md SET recording_id = r.id "
        "FROM recordings r "
        "WHERE r.source_task_id = md.source_task_id AND md.recording_id IS NULL"
    )


def downgrade() -> None:
    op.drop_index("ix_match_decisions_recording_user", table_name="match_decisions")
    op.drop_column("match_decisions", "recording_id")
