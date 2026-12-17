"""the recording keeps the input of its runs (vts-6ybt)

`recordings.options` held only the order (0041). A multi-file upload's run
input (`source_files`, `source_files_order`, `source_files_kind`) lived only
in its tasks' options, so once every run of such a recording was deleted, a
new run would join nothing and transcribe one part. The application now keeps
these keys in the recording's options as well; this backfills them.

Backfill: for each recording, from the newest run (created_at, then id) whose
options carry any of the keys with a value other than null, through `tasks.recording_id` or the
recording's `source_task_id`. Only these keys are written; the rest of
`recordings.options` stays as it was (NULL becomes an object holding just
them). Nothing is deleted.

The keys are written out here on purpose: a migration must not change
meaning when the application's own list does.

Downgrade changes nothing: after an upgrade the copies may be the only ones
left (runs deleted since), and the older code ignores the extra keys.

Revision ID: 0045b_recordings_run_input
Revises: 0045_one_unfinished_run
"""
import json

import sqlalchemy as sa
from alembic import op

revision = "0045b_recordings_run_input"
down_revision = "0045_one_unfinished_run"
branch_labels = None
depends_on = None

_RUN_INPUT_KEYS = ("source_files", "source_files_order", "source_files_kind")


def upgrade() -> None:
    bind = op.get_bind()
    # A key holding JSON null is no input (`-> key` is then 'null', not SQL
    # NULL; jsonb_typeof of an absent key is SQL NULL, which is not true).
    has_input = " OR ".join(
        f"jsonb_typeof(t.options::jsonb -> '{key}') <> 'null'" for key in _RUN_INPUT_KEYS
    )
    rows = bind.execute(sa.text(
        "SELECT r.id AS id, r.options::jsonb AS options, ("
        "  SELECT t.options::jsonb FROM tasks t "
        "  WHERE (t.recording_id = r.id OR t.id = r.source_task_id) AND (" + has_input + ") "
        "  ORDER BY t.created_at DESC, t.id DESC LIMIT 1"
        ") AS run_options FROM recordings r"
    )).mappings().all()
    written = 0
    for row in rows:
        run_options = row["run_options"]
        if not isinstance(run_options, dict):
            continue
        options = dict(row["options"]) if isinstance(row["options"], dict) else {}
        for key in _RUN_INPUT_KEYS:
            if run_options.get(key) is not None:
                options[key] = run_options[key]
        bind.execute(
            sa.text("UPDATE recordings SET options = CAST(:o AS json) WHERE id = :id"),
            {"o": json.dumps(options), "id": row["id"]},
        )
        written += 1
    print(f"0045b: {written} recording(s) given the input of their runs")


def downgrade() -> None:
    pass
