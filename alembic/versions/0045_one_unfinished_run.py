"""at most one unfinished run per recording (vts-6ybt)

Adds the partial unique index `uq_tasks_one_unfinished_run` on
`tasks(recording_id)` for runs that are not done: queued, running, waiting,
paused, awaiting_input or failed. A second run of a recording is refused by the
database, so two runs can never write into the same artifact directory.

The status list mirrors `PROCESSING_STATUSES` in `vts/services/task_status.py`;
it is written out here because a migration must not change when the code does.
`tests/test_one_unfinished_run.py` keeps the two equal.

Existing data: a recording that already has two or more unfinished runs would
make the index fail to build. The migration then raises, naming the recordings,
and changes nothing; nothing is deleted or merged on the way.

Downgrade drops the index.

Revision ID: 0045_one_unfinished_run
Revises: 0044_voice_samples_recording
"""
import sqlalchemy as sa
from alembic import op

revision = "0045_one_unfinished_run"
down_revision = "0044_voice_samples_recording"
branch_labels = None
depends_on = None

INDEX = "uq_tasks_one_unfinished_run"
UNFINISHED_STATUSES = ("queued", "running", "waiting", "paused", "awaiting_input", "failed")
_IN_LIST = ", ".join(f"'{s}'" for s in UNFINISHED_STATUSES)


def upgrade() -> None:
    dupes = op.get_bind().execute(sa.text(
        "SELECT recording_id, count(*) AS runs FROM tasks "
        f"WHERE recording_id IS NOT NULL AND status IN ({_IN_LIST}) "
        "GROUP BY recording_id HAVING count(*) > 1 ORDER BY recording_id"
    )).all()
    if dupes:
        listing = ", ".join(f"{r.recording_id} ({r.runs} runs)" for r in dupes)
        raise RuntimeError(
            f"0045: {len(dupes)} recording(s) have more than one unfinished run "
            f"({', '.join(UNFINISHED_STATUSES)}): {listing}. Finish, cancel or delete "
            "all but one run of each, then run the migration again."
        )
    op.create_index(
        INDEX, "tasks", ["recording_id"], unique=True,
        postgresql_where=sa.text(f"recording_id IS NOT NULL AND status IN ({_IN_LIST})"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="tasks")
