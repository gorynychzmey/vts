"""The edit lock of the reprocess dialog (vts-6ybt, Stage 3b).

When the dialog edits an unfinished run in place, it holds a lock on the run
and renews it with a heartbeat every `HEARTBEAT_EVERY`. A lock that is not
renewed expires after `EDIT_LOCK_TTL`, so a closed tab never strands a run:

- A queued run is not dequeued while it is locked (`Repo.dequeue_task`), and
  goes back to the queue by itself once the lock expires.
- A running or waiting run keeps running; the worker turns the lock into a
  pause between steps (`paused_for_edit`), never in the middle of one.
- A run paused for the dialog stays paused when the lock expires: the user
  sees Resume in Processing. Closing the dialog without changes queues it
  again (`release(changed=False)`).

The token is a random UUID known to the lock's holder only: the page makes it,
or the server does and returns it. It is never logged and never part of
another endpoint's answer.

Every function reads the run afresh under its row lock (`Repo.lock_task`), so
what it decides holds until the caller's commit.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from vts.db.models import Task, TaskStatus, utcnow
from vts.db.repo import Repo
from vts.services.redis_bus import AnnouncedRun, announce_status
from vts.services.reprocess import (
    PendingEdit,
    ReprocessRefused,
    RunBeingDeleted,
    expected_options,
    is_being_deleted,
    order_fingerprint,
    run_position,
    unfinished_run_guard,
)
from vts.services.recording_meta import ORDER_OPTION_KEYS
from vts.services.reprocess_stages import Stage

EDIT_LOCK_TTL = timedelta(seconds=120)
HEARTBEAT_EVERY = timedelta(seconds=30)

# The unfinished statuses: the run the dialog can edit in place.
EDITABLE_STATUSES = frozenset({
    TaskStatus.queued,
    TaskStatus.running,
    TaskStatus.waiting,
    TaskStatus.paused,
    TaskStatus.awaiting_input,
    TaskStatus.failed,
})

EditMode = Literal["queued", "paused", "running"]


class BeingEdited(ReprocessRefused):
    """Another dialog holds a lock that has not expired."""

    def __init__(self) -> None:
        super().__init__(409, "being_edited")


class LockLost(ReprocessRefused):
    """The token is not the run's lock, or the lock has expired."""

    def __init__(self) -> None:
        super().__init__(409, "lock_lost")


class NotEditable(ReprocessRefused):
    """The run is finished: there is nothing to edit in place."""

    def __init__(self) -> None:
        super().__init__(409, "not_editable")


class RunGone(ReprocessRefused):
    """The run was deleted between the caller's read and the lock."""

    def __init__(self) -> None:
        super().__init__(404, "Task not found")


@dataclass(frozen=True)
class EditLock:
    token: uuid.UUID
    expires_at: datetime
    mode: EditMode
    # What the dialog shows (`EditLockOut`): the settings the run will have,
    # their fingerprint, what an edit still waiting asked for, and where the
    # run stands.
    options: dict
    base: str
    pending: PendingEdit | None
    position: Stage | None


def current_time() -> datetime:
    """The time the endpoints judge locks by; one place for tests to set it."""
    return utcnow()


def _mode(status: TaskStatus) -> EditMode:
    if status == TaskStatus.queued:
        return "queued"
    if status in (TaskStatus.running, TaskStatus.waiting):
        return "running"
    return "paused"


def _holds(task: Task, token: uuid.UUID) -> bool:
    return task.edit_lock_token is not None and task.edit_lock_token == token


async def _locked(session: AsyncSession, task: Task) -> Task:
    locked = await Repo(session).lock_task(task.id)
    if locked is None:
        raise RunGone()
    return locked


async def acquire(
    session: AsyncSession, bus: Any, task: Task, *, now: datetime, token: uuid.UUID | None = None,
) -> EditLock:
    """Lock the run for a dialog. The caller commits.

    Raises RunBeingDeleted (409 `being_deleted`) for a run whose delete was
    requested, NotEditable (409 `not_editable`) for a finished one, and
    BeingEdited (409 `being_edited`) while another lock has not expired; an
    expired lock is taken over. `token` is the lock's, made by the caller (a
    page that goes away before the answer can still release the lock it asked
    for); without one it is made here. The token of the lock held already
    renews that lock: the same request sent again. Nothing but the lock
    changes: a running run keeps running (the worker pauses it between steps),
    and the mode tells the dialog which of the three it is editing. The answer
    also says what the dialog shows, an edit that still waits for the worker
    included: nothing else shows that one. `bus` is unused: taking a lock
    announces nothing.
    """
    del bus
    locked = await _locked(session, task)
    if is_being_deleted(locked):
        raise RunBeingDeleted()
    if locked.status not in EDITABLE_STATUSES:
        raise NotEditable()
    if (
        locked.edit_lock_token is not None
        and locked.edit_lock_until is not None
        and locked.edit_lock_until > now
        and locked.edit_lock_token != token
    ):
        raise BeingEdited()
    token = token or uuid.uuid4()
    expires_at = now + EDIT_LOCK_TTL
    locked.edit_lock_token = token
    locked.edit_lock_until = expires_at
    await session.flush()
    expected = expected_options(locked)
    return EditLock(
        token=token, expires_at=expires_at, mode=_mode(locked.status),
        options={key: expected[key] for key in ORDER_OPTION_KEYS if key in expected},
        base=order_fingerprint(expected),
        pending=PendingEdit.of(locked),
        position=run_position(locked),
    )


async def heartbeat(session: AsyncSession, task: Task, token: uuid.UUID, *, now: datetime) -> datetime:
    """Renew the lock for another `EDIT_LOCK_TTL` from `now`; returns the new
    expiry. The caller commits. A wrong token, or a lock that has already
    expired, raises LockLost (409 `lock_lost`): an expired lock may have been
    taken over, and the run may have been dequeued meanwhile."""
    locked = await _locked(session, task)
    if not _holds(locked, token) or locked.edit_lock_until is None or locked.edit_lock_until <= now:
        raise LockLost()
    expires_at = now + EDIT_LOCK_TTL
    # One UPDATE that sets `updated_at` to itself: the column's `onupdate`
    # would otherwise stamp it every 30 s, and the task list sorts by it.
    await session.execute(
        update(Task)
        .where(Task.id == locked.id)
        .values(edit_lock_until=expires_at, updated_at=Task.updated_at)
        .execution_options(synchronize_session=False)
    )
    set_committed_value(locked, "edit_lock_until", expires_at)
    return expires_at


async def release(
    session: AsyncSession, bus: Any, task: Task, token: uuid.UUID, *, changed: bool,
    notify: bool = True,
) -> None:
    """Clear the dialog's lock, and COMMIT.

    The token must be the run's lock (LockLost otherwise, and the lock stays);
    an own lock that has expired but that nobody took over is released all
    the same. `paused_for_edit` is cleared either way. With `changed=False`, a
    run the worker paused for the dialog is queued again: after the commit
    the pause flag is cleared, the worker is woken and `queued` announced.
    A run the user paused, or whose delete was requested, stays paused. A run
    that is queued after the commit wakes the worker too: the lock kept it
    from being dequeued.

    It commits because the wakeup must follow the commit: before it, the
    worker's dequeue skips the still-locked row and the wakeup is lost. With
    `changed=True` nothing is announced; the edit queues the run itself.
    `notify=False` leaves the wakeup to a caller with work to do after the
    commit and before it (`reprocess.apply_edit`).
    """
    locked = await _locked(session, task)
    if not _holds(locked, token):
        raise LockLost()
    unpause = (
        not changed
        and locked.paused_for_edit
        and locked.status == TaskStatus.paused
        and not is_being_deleted(locked)
    )
    # Read before the commit, which may expire the row.
    run_id, announced = locked.id, AnnouncedRun.of(locked)
    locked.edit_lock_token = None
    locked.edit_lock_until = None
    locked.paused_for_edit = False
    if unpause:
        # Paused is already unfinished, so this cannot add a second
        # unfinished run; guarded so a violation reads as 409, not 500.
        async with unfinished_run_guard(session):
            await Repo(session).set_task_status(locked, TaskStatus.queued)
    queued = unpause or locked.status == TaskStatus.queued
    async with unfinished_run_guard(session):
        await session.commit()
    if unpause:
        # After the commit: a pause flag left on the run would make the worker
        # park it again, but cleared before, a failed commit would leave the
        # run paused with its flag gone.
        await bus.clear_pause_request(run_id)
    if queued and notify:
        # A queued run the lock kept from the worker may be taken now.
        await bus.notify_queued()
    if unpause:
        await announce_status(
            bus, announced, TaskStatus.queued.value, action="releasing the edit lock",
        )
