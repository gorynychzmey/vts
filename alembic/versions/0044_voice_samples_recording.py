"""a voice sample names the recording it came from (vts-pfdy)

Adds `voice_samples.source_recording_id UUID NULL REFERENCES recordings(id)
ON DELETE SET NULL`. Runs of a recording come and go, so a fragment is named by
its recording; the link goes NULL only when the recording itself is deleted,
and the sample stays in the person's profile.

Backfill: every sample whose run is still there takes that run's recording
(`tasks.recording_id`). Samples whose run is already gone (`source_task_id` is
NULL) have no recoverable source and stay NULL.

Indexed (`ix_voice_samples_source_recording_id`): deleting a recording sets
its samples' link to NULL, and the registry joins on it.

Downgrade drops the index and the column; nothing else is touched.

Revision ID: 0044_voice_samples_recording
Revises: 0043_recordings_archived_at
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0044_voice_samples_recording"
down_revision = "0043_recordings_archived_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "voice_samples",
        sa.Column(
            "source_recording_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("recordings.id", ondelete="SET NULL", name="voice_samples_source_recording_id_fkey"),
            nullable=True,
        ),
    )
    filled = op.get_bind().execute(sa.text(
        "UPDATE voice_samples vs SET source_recording_id = t.recording_id "
        "FROM tasks t WHERE t.id = vs.source_task_id AND t.recording_id IS NOT NULL"
    )).rowcount
    print(f"0044: {filled} voice sample(s) linked to their recording")
    op.create_index(
        "ix_voice_samples_source_recording_id", "voice_samples", ["source_recording_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_voice_samples_source_recording_id", table_name="voice_samples")
    op.drop_column("voice_samples", "source_recording_id")
