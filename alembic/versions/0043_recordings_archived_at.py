"""archive is a recording action (vts-6ybt)

Adds `recordings.archived_at TIMESTAMPTZ NULL`: when the recording was
archived, its media freed and its text kept. NULL means not archived.

Backfill: a recording counts as archived when the run it stands for is. That
run is the one it points at (`source_task_id`), else its newest run
(created_at, then id as the tie-break, as in 0042). It is resolved once, and
both its status and its `updated_at` are read from that one row, so the
timestamp never comes from a different run than the status.

Downgrade drops the column. The runs keep their `archived` status, so an
upgrade derives the same values again. Nothing is deleted.

Revision ID: 0043_recordings_archived_at
Revises: 0042_recordings_seen_at
"""
import sqlalchemy as sa
from alembic import op

revision = "0043_recordings_archived_at"
down_revision = "0042_recordings_seen_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    op.add_column(
        "recordings", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True)
    )
    archived = bind.execute(sa.text(
        "UPDATE recordings r SET archived_at = t.updated_at "
        "FROM tasks t "
        "WHERE t.id = COALESCE("
        "  (SELECT p.id FROM tasks p WHERE p.id = r.source_task_id),"
        "  (SELECT n.id FROM tasks n WHERE n.recording_id = r.id "
        "   ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
        ") AND t.status = 'archived'"
    )).rowcount
    print(f"0043: {archived} recording(s) marked as archived")


def downgrade() -> None:
    op.drop_column("recordings", "archived_at")
