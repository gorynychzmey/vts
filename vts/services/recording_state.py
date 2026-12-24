"""Recording completeness state and its mapping from task status (vts-lzad).

A recording owns its result and says on its own whether that result is whole.
The task status cannot say it: `archived` follows both a finished and a failed
run. These helpers are pure so the status-change wiring and the migration
backfills (`vts.services.recording_backfill`) share one rule.
"""
from __future__ import annotations

from vts.db.models import RecordingState, TaskStatus
from vts.services.task_progress import selected_prompt_refs

_STATUS_TO_STATE: dict[TaskStatus, RecordingState | None] = {
    TaskStatus.completed: RecordingState.complete,
    TaskStatus.failed: RecordingState.incomplete,
    TaskStatus.canceled: RecordingState.incomplete,
    TaskStatus.queued: RecordingState.processing,
    TaskStatus.running: RecordingState.processing,
    # No transition of their own: the recording keeps whatever it had.
    TaskStatus.paused: None,
    TaskStatus.waiting: None,
    TaskStatus.awaiting_input: None,
    TaskStatus.archived: None,
}


# A rerun's lifecycle writes its markers into the run's options (vts-6ybt):
# `partial_version`, `base_restored`, `rerun_completed`, `delete_requested`.
# They are only ever written on a freshly locked row (`Repo.merge_task_options`),
# and a writer holding an older copy of the options never writes them back.
# `edit_id` is the last edit in place that was applied to the run, a rerun or
# not (`reprocess.apply_edit`); it is in no API answer.
EDIT_ID_KEY = "edit_id"


def was_started_from_a_version(options: object) -> bool:
    """Whether a run with these options is a reprocessing run, completed or
    not; `is_rerun_options` is only about one that has not completed."""
    return isinstance(options, dict) and bool(options.get("base_version"))


def is_rerun_options(options: object) -> bool:
    """Whether a run with these options is a reprocessing run that has not
    completed (vts-6ybt): one started from a version of its recording's
    results, which a failure or a delete takes the recording back to.

    A completed rerun is an ordinary run from then on: its results are the
    recording's, and queuing it again (naming voices, a Retry)
    must not restore anything. It keeps `base_version`, which "Send again"
    reads.
    """
    return (
        isinstance(options, dict)
        and bool(options.get("base_version"))
        and not options.get("rerun_completed")
    )


def is_parked_rerun_options(options: object) -> bool:
    """Whether a run with these options is a failed rerun whose recording
    shows its base version again (vts-6ybt). Such a run is not the
    recording's current run until a Retry brings its results back."""
    return is_rerun_options(options) and bool(options.get("base_restored"))  # type: ignore[union-attr]


def state_for_status(status: TaskStatus) -> RecordingState | None:
    """State a task status moves its recording to; None means leave it unchanged."""
    return _STATUS_TO_STATE[TaskStatus(status)]


def archived_is_complete(
    *,
    transcript_path: str | None,
    summary_path: str | None,
    prompt_results: list | None,
    options: dict,
) -> bool:
    """Archiving is silent about success, so judge by what the task requested.

    Every requested prompt needs a result. The built-in system summary is
    recorded in `summary_path`; every other prompt only in the prompt-result
    index. A task that requested nothing is judged by its transcript.
    """
    refs = selected_prompt_refs(options)
    if not refs:
        return bool(transcript_path)
    done = {
        (str(e.get("source")), str(e.get("id")))
        for e in (prompt_results if isinstance(prompt_results, list) else [])
        if isinstance(e, dict) and e.get("status") == "completed"
    }
    for ref in refs:
        key = (ref["source"], ref["id"])
        if key == ("system", "summary"):
            if not summary_path:
                return False
        elif key not in done:
            return False
    return True


def initial_state(
    status: TaskStatus,
    *,
    transcript_path: str | None,
    summary_path: str | None,
    prompt_results: list | None,
    options: dict,
) -> RecordingState:
    """State for a recording that has none yet.

    Judged from the task's status, what it requested (`options`), and the
    recording's own content: its paths and prompt-result index.
    """
    mapped = state_for_status(status)
    if mapped is not None:
        return mapped
    if TaskStatus(status) is TaskStatus.archived:
        if archived_is_complete(
            transcript_path=transcript_path,
            summary_path=summary_path,
            prompt_results=prompt_results,
            options=options,
        ):
            return RecordingState.complete
        return RecordingState.incomplete
    return RecordingState.processing  # paused / waiting / awaiting_input


def state_after_deleting_run(
    *,
    was_active: bool,
    is_newest: bool,
    deleted_is_pointer: bool,
    pointer_status: TaskStatus | None,
    archived_complete: bool,
) -> RecordingState | None:
    """State a recording takes when its newest, still-active run is deleted.

    A finished run, or one that is not the newest, changes nothing: deleting
    history says nothing about the results the recording holds. An active
    newest run is what kept the recording `processing`, so once it goes the
    recording follows the run its results came from (`source_task_id`, the
    "pointer"): completed means `complete`, failed or canceled `incomplete`,
    archived is judged by `archived_complete` (whether the recording holds what
    that run asked for). With no such run (the pointer is the deleted run
    itself, or NULL) nothing vouches for the results: `incomplete`.
    None means unchanged.
    """
    if not was_active or not is_newest:
        return None
    if deleted_is_pointer or pointer_status is None:
        return RecordingState.incomplete
    status = TaskStatus(pointer_status)
    if status is TaskStatus.completed:
        return RecordingState.complete
    if status in (TaskStatus.failed, TaskStatus.canceled):
        return RecordingState.incomplete
    if status is TaskStatus.archived:
        return RecordingState.complete if archived_complete else RecordingState.incomplete
    return None
