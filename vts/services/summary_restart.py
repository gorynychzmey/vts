"""Resetting a task back to a fresh full-summary run.

Two callers need exactly this sequence: the API endpoint, for a task nobody is
holding (completed / failed / paused), and the worker's reap hook, for a task
it has just released. They used to carry a line-by-line copy each, and the two
copies had already drifted in the one place it matters — the order of the DB
mutation and the irreversible file deletion. Living here, one function, both
get the safe order and neither can drift again (vts-gouq).

This module sits in ``services`` rather than ``api/_helpers`` on purpose: the
worker has no business importing the API layer to reach it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from vts.api._helpers.artifact_store import _reset_summary_artifacts, _reset_summary_steps
from vts.db.models import Task, TaskStatus
from vts.db.repo import Repo
from vts.services.reprocess import on_rerun_retry, unfinished_run_guard
from vts.services.prompt_results import (
    downgrade_all_result_entries,
    remove_finalize_result_files,
)

logger = logging.getLogger(__name__)

# Statuses in which a WorkerPool coroutine is actually holding the task, i.e.
# the task is in `WorkerPool._active` and `reap` will eventually see it. Only
# for these is a restart deferred to the worker; anything else must be reset
# synchronously, or the deferred reset would never run.
#
# `waiting` belongs here because it is a *running* task that lost its GPU slot
# (running->waiting->running, see pipeline/context.py mark_waiting): the
# coroutine is alive and still writing artefacts, so it races exactly like
# `running` does.
#
# `paused` deliberately does NOT belong here. A paused task has been removed
# from `_active`, so nothing would ever reap it and run the deferred reset —
# and with no worker holding it there is no race to defer around anyway.
WORKER_HELD_STATUSES = (TaskStatus.running, TaskStatus.waiting)


async def _remove_after_commit(remove: Any, arg: Any, task_id: Any) -> None:
    """Delete a restart's old files, after the commit that queued the task.

    The commit is the point of no return: the DB already says "queued", so a
    failed removal only leaves stale files for the re-run to overwrite. It is
    logged, not raised — raising would report a failure for a restart that
    happened. Both restarts follow this one policy.
    """
    try:
        await asyncio.to_thread(remove, arg)
    except Exception:
        logger.warning(
            "summary restart: removing old summary files of task %s failed",
            task_id, exc_info=True,
        )


async def reset_task_for_summary_restart(repo: Repo, task: Task) -> None:
    """Re-queue ``task`` for a full summary re-run: DB first, files after.

    The order is the point. ``_reset_summary_artifacts`` deletes files and
    cannot be undone, while everything before the commit can — so a commit that
    fails after the files were already gone would roll the task back to
    ``completed`` with a recording ``summary_path`` pointing at a file that no longer
    exists, and the UI would 404 on it. That is the same defect class as
    vts-b6l. Committing first inverts the worst case into a self-healing one: a
    task sitting in ``queued`` with stale files that the next run overwrites
    anyway.

    This commits the session itself rather than leaving it to the caller: the
    ordering only holds if the commit and the deletion stay together, and both
    callers previously got that wrong in their own copy.
    """
    # A failed rerun gets its own results back first, as on Retry (vts-6ybt).
    await on_rerun_retry(repo.session, task)
    # The restart is the user's latest word: an edit the dialog left pending
    # for a worker no longer applies (vts-6ybt).
    task.pending_edit = None
    _reset_summary_steps(task)
    recording = await repo.recording_for_task(task.id)
    if recording is not None:
        await repo.set_task_prompt_results(
            task, downgrade_all_result_entries(recording.prompt_results)
        )
    await repo.set_task_content(task, summary_path=None, redacted_path=None)
    await repo.set_task_summary_progress(task, 0, 0)
    # Re-queuing an older run while a newer one of the recording is unfinished
    # is refused by the database: RunInProgress, before any file is touched.
    async with unfinished_run_guard(repo.session):
        await repo.set_task_status(task, TaskStatus.queued)
        await repo.session.commit()
    # Committed: from here on the DB says "queued", so losing the process
    # mid-deletion leaves stale files for the next run to overwrite rather
    # than a completed task whose artefacts are gone.
    await _remove_after_commit(_reset_summary_artifacts, task, task.id)


class SummaryRestartRefused(Exception):
    """The task is in a state that cannot restart its final summary."""


async def restart_final_with_prompts(
    repo: Repo, task: Task, prompts: list[dict[str, str]], bus: Any
) -> str:
    """Re-run every prompt of ``task`` with the given set, all at once.

    What the web UI's "restart the final summary" dialog does, and what the
    MCP summary view's regenerate does (vts-vtma.8): swap ``options.prompts``,
    clear ALL existing finalize results, rebuild the finalize tail and queue
    the task. Returns "queued". Raises SummaryRestartRefused for a task that
    cannot restart its final summary (still running, failed before the
    summary, ...), and RunInProgress while a newer run of the recording is
    unfinished.

    ``prompts`` are refs: [{"source": "system"|"user", "id": ...}], non-empty.

    Same order as ``reset_task_for_summary_restart``: DB first, files after
    the commit (vts-my36).
    """
    from vts.api._helpers.artifact_store import _rebuild_finalize_tail
    from vts.api._helpers.serialization import can_restart_final_summary_task
    if not prompts:
        raise ValueError("prompts must not be empty")
    if not can_restart_final_summary_task(task):
        raise SummaryRestartRefused(f"cannot_restart_final:{task.status.value}")
    new_refs = [{"source": p["source"], "id": p["id"]} for p in prompts]
    # A failed rerun gets its own results back first, as on Retry (vts-6ybt).
    await on_rerun_retry(repo.session, task)
    artifact_dir = task.artifact_dir
    task.pending_edit = None
    await repo.set_task_prompt_results(task, [])
    new_options = dict(task.options or {})
    new_options["prompts"] = new_refs
    task.options = new_options
    await _rebuild_finalize_tail(repo, task, new_options)
    await repo.set_task_content(task, summary_path=None)
    await repo.set_task_summary_progress(task, 0, 0)
    async with unfinished_run_guard(repo.session):
        await repo.set_task_status(task, TaskStatus.queued)
        await repo.session.commit()
    # Committed: the DB says "queued" with an empty result index.
    await _remove_after_commit(remove_finalize_result_files, artifact_dir, task.id)
    await bus.notify_queued()
    return "queued"
