"""the edit lock of the reprocess dialog (vts-6ybt, Stage 3b)

Four columns on `tasks`:

- `edit_lock_until`, `edit_lock_token`: the lock a dialog holds on an
  unfinished run while it edits the run in place. The worker does not dequeue
  a queued run whose lock has not expired.
- `paused_for_edit`: the worker paused the run between steps for the dialog;
  closing the dialog without changes queues it again.
- `pending_edit`: a change made while a step was running, applied at the next
  step boundary.

All four start empty (false), so existing runs are unaffected. Downgrade drops
them: they hold only the state of open dialogs, which the older code has no
use for.

Revision ID: 0046_task_edit_lock
Revises: 0045b_recordings_run_input
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0046_task_edit_lock"
down_revision = "0045b_recordings_run_input"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("edit_lock_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("tasks", sa.Column("edit_lock_token", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column(
        "tasks",
        sa.Column("paused_for_edit", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("tasks", sa.Column("pending_edit", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("tasks", "pending_edit")
    op.drop_column("tasks", "paused_for_edit")
    op.drop_column("tasks", "edit_lock_token")
    op.drop_column("tasks", "edit_lock_until")
