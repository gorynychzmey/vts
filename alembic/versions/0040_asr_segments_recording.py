"""ASR segments belong to the recording (vts-6ybt)

Adds `asr_segments.recording_id` (FK to `recordings`, ON DELETE CASCADE),
backfilled from `tasks.recording_id`. The segments are keyed by
`(recording_id, segment_index)` from now on; a second run of the recording
overwrites the row for the same index. `task_id` stays as provenance (the run
that wrote the row): nullable and ON DELETE SET NULL, so deleting a run keeps
the recording's segments.

Rows whose task has no recording (legacy tasks older than the recordings
table that were never given one) keep their task_id and a NULL recording_id.
Nothing is deleted; the readers, all keyed on a recording, do not see them.
Their count is printed.

`(task_id, segment_index)` is no longer unique: identity is the recording's
index now, and a task belongs to one recording, so the old key adds nothing.
`(task_id)` keeps a plain index for per-run progress and for the FK's
SET NULL on task deletion; `(recording_id, start_sec)` replaces
`(task_id, start_sec)`.

The upgrade refuses, rather than drops rows, if two runs of one recording
hold the same index.

Downgrade: a row whose run was deleted goes back to the recording's current
run (`recordings.source_task_id`), else to its newest run (`tasks.recording_id`);
if the recording has no run left, the downgrade refuses rather than delete the
row, since `task_id` was NOT NULL before.

Revision ID: 0040_asr_segments_recording
Revises: 0039_tasks_recording
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0040_asr_segments_recording"
down_revision = "0039_tasks_recording"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    op.add_column(
        "asr_segments",
        sa.Column(
            "recording_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "recordings.id", ondelete="CASCADE",
                name="asr_segments_recording_id_fkey",
            ),
            nullable=True,
        ),
    )
    op.execute(
        "UPDATE asr_segments a SET recording_id = t.recording_id "
        "FROM tasks t WHERE t.id = a.task_id"
    )
    duplicates = bind.execute(sa.text(
        "SELECT count(*) FROM (SELECT 1 FROM asr_segments "
        "WHERE recording_id IS NOT NULL "
        "GROUP BY recording_id, segment_index HAVING count(*) > 1) d"
    )).scalar_one()
    if duplicates:
        raise RuntimeError(
            f"{duplicates} (recording, segment_index) pair(s) share a segment_index "
            "across runs of one recording; resolve them by hand, nothing was changed"
        )
    legacy = bind.execute(sa.text(
        "SELECT count(*) FROM asr_segments WHERE recording_id IS NULL"
    )).scalar_one()
    print(
        f"0040: {legacy} asr segment(s) belong to a task without a recording; "
        "kept with recording_id NULL"
    )

    op.drop_constraint("uq_asr_segments_task_segment", "asr_segments", type_="unique")
    op.drop_index("ix_asr_segments_task_start", table_name="asr_segments")
    op.create_unique_constraint(
        "uq_asr_segments_recording_segment", "asr_segments", ["recording_id", "segment_index"]
    )
    op.create_index(
        "ix_asr_segments_recording_start", "asr_segments", ["recording_id", "start_sec"]
    )
    op.create_index("ix_asr_segments_task", "asr_segments", ["task_id"])

    op.drop_constraint("asr_segments_task_id_fkey", "asr_segments", type_="foreignkey")
    op.alter_column("asr_segments", "task_id", nullable=True)
    op.create_foreign_key(
        "asr_segments_task_id_fkey", "asr_segments", "tasks",
        ["task_id"], ["id"], ondelete="SET NULL",
    )


def downgrade() -> None:
    bind = op.get_bind()
    op.execute(
        "UPDATE asr_segments a SET task_id = r.source_task_id "
        "FROM recordings r WHERE a.task_id IS NULL AND r.id = a.recording_id"
    )
    # The current run was deleted too (pointer NULL): any run of the recording
    # will do, since segment indexes are unique per recording; the newest one.
    op.execute(
        "UPDATE asr_segments a SET task_id = ("
        "SELECT t.id FROM tasks t WHERE t.recording_id = a.recording_id "
        "ORDER BY t.created_at DESC, t.id DESC LIMIT 1) "
        "WHERE a.task_id IS NULL AND a.recording_id IS NOT NULL"
    )
    stranded = bind.execute(sa.text(
        "SELECT count(*) FROM asr_segments WHERE task_id IS NULL"
    )).scalar_one()
    if stranded:
        raise RuntimeError(
            f"{stranded} asr segment(s) have no task to return to (their run is "
            "deleted and their recording has no run left); task_id cannot become "
            "NOT NULL again without deleting them, so nothing was changed"
        )

    op.drop_constraint("asr_segments_task_id_fkey", "asr_segments", type_="foreignkey")
    op.alter_column("asr_segments", "task_id", nullable=False)
    op.create_foreign_key(
        "asr_segments_task_id_fkey", "asr_segments", "tasks",
        ["task_id"], ["id"], ondelete="CASCADE",
    )

    op.drop_index("ix_asr_segments_task", table_name="asr_segments")
    op.drop_index("ix_asr_segments_recording_start", table_name="asr_segments")
    op.drop_constraint("uq_asr_segments_recording_segment", "asr_segments", type_="unique")
    op.create_index("ix_asr_segments_task_start", "asr_segments", ["task_id", "start_sec"])
    op.create_unique_constraint(
        "uq_asr_segments_task_segment", "asr_segments", ["task_id", "segment_index"]
    )
    op.drop_column("asr_segments", "recording_id")
