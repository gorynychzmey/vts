"""a recording is New until its owner opens it (vts-6ybt)

Adds `recordings.seen_at TIMESTAMPTZ NULL`: when the owner first opened the
recording. NULL means New.

Two backfills, in this order:
1. List the finished recordings that are not yet listed: `listed_at` becomes
   `COALESCE(updated_at, created_at)` where it is NULL and either the
   recording's state is `complete` or the run it points at (else its newest
   run) has status `completed` or `archived`. A download-only run finishes
   with no text, and the library now lists those.
2. `seen_at = listed_at` for every listed recording, so what was already in
   the library does not arrive as New.

Unlisted recordings keep a NULL `seen_at`: they arrive as New when they finish.

Downgrade drops only `seen_at`. The listing backfill stays, because
downgrading never hides a recording. Nothing is deleted. A downgrade then
upgrade re-derives `seen_at = listed_at`, so recordings New at the downgrade
come back seen.

Revision ID: 0042_recordings_seen_at
Revises: 0041_recordings_options
"""
import sqlalchemy as sa
from alembic import op

revision = "0042_recordings_seen_at"
down_revision = "0041_recordings_options"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    op.add_column(
        "recordings", sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True)
    )

    # The run a recording stands for: the one it points at, else its newest
    # (created_at, then id as the tie-break; deterministic).
    listed = bind.execute(sa.text(
        "UPDATE recordings r SET listed_at = COALESCE(r.updated_at, r.created_at) "
        "WHERE r.listed_at IS NULL AND ("
        "  r.state = 'complete' OR COALESCE("
        "    (SELECT t.status FROM tasks t WHERE t.id = r.source_task_id),"
        "    (SELECT t.status FROM tasks t WHERE t.recording_id = r.id "
        "     ORDER BY t.created_at DESC, t.id DESC LIMIT 1)"
        "  ) IN ('completed', 'archived'))"
    )).rowcount
    seen = bind.execute(sa.text(
        "UPDATE recordings SET seen_at = listed_at WHERE listed_at IS NOT NULL"
    )).rowcount
    print(f"0042: {listed} recording(s) newly listed, {seen} marked as seen")


def downgrade() -> None:
    op.drop_column("recordings", "seen_at")
