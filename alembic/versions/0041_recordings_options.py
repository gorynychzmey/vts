"""the recording keeps the options of its current results (vts-6ybt)

Adds `recordings.options JSON NULL`: the order (language, stages, prompts,
delivery) of the run whose results are current. A reprocess dialog pre-fills
from it. The state a run accumulates (detected language, prompt results, source
file bookkeeping) is not part of it.

Backfill: from the run the recording currently points at
(`recordings.source_task_id`); a recording that points at none but has runs
takes its newest run. A recording with no run keeps NULL. Nothing is deleted.

The kept keys are written out here on purpose: a migration must not change
meaning when the application's own list does.

Downgrade drops the column.

Revision ID: 0041_recordings_options
Revises: 0040_asr_segments_recording
"""
import json

import sqlalchemy as sa
from alembic import op

revision = "0041_recordings_options"
down_revision = "0040_asr_segments_recording"
branch_labels = None
depends_on = None

_ORDER_KEYS = (
    "language", "audio_only", "transcript", "diarize",
    "speaker_no_manual_stop", "prompts", "delivery",
)


def upgrade() -> None:
    bind = op.get_bind()
    op.add_column("recordings", sa.Column("options", sa.JSON(), nullable=True))

    # COALESCE over two scalar subqueries: the pointed-at run first, else the
    # newest run (created_at, then id as the tie-break). Deterministic, unlike
    # a UNION ALL ... LIMIT 1 without ORDER BY.
    rows = bind.execute(sa.text(
        "SELECT r.id AS id, COALESCE("
        "  (SELECT t.options::jsonb FROM tasks t WHERE t.id = r.source_task_id),"
        "  (SELECT t.options::jsonb FROM tasks t WHERE t.recording_id = r.id "
        "   ORDER BY t.created_at DESC, t.id DESC LIMIT 1)"
        ") AS options "
        "FROM recordings r WHERE EXISTS ("
        "  SELECT 1 FROM tasks t WHERE t.id = r.source_task_id OR t.recording_id = r.id)"
    )).mappings().all()
    written = 0
    for row in rows:
        options = row["options"] if isinstance(row["options"], dict) else {}
        snapshot = {k: options[k] for k in _ORDER_KEYS if k in options}
        bind.execute(
            sa.text("UPDATE recordings SET options = CAST(:o AS json) WHERE id = :id"),
            {"o": json.dumps(snapshot), "id": row["id"]},
        )
        written += 1
    print(f"0041: {written} recording(s) given the options of their current run")


def downgrade() -> None:
    op.drop_column("recordings", "options")
